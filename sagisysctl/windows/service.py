"""pythonw の常駐の入口。毎回このファイルを python service.py --runtime で読み直して見張り役とランタイムを動かす。

入口だけは標準ライブラリで動かす。自分が変わったら新しい入口に任せ、引き継ぎ先の異常終了も再試行する。
"""
import ctypes
import logging
import os
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tempfile import TemporaryFile
from threading import Thread

log = logging.getLogger("service")
AGAIN = 76
PAUSES = 10, 30, 60, 120, 300  # 続けて異常終了したときに待つ秒数。最後の値を繰り返す
STEADY = 600  # これだけ動き続けたら、待つ秒数を最初に戻す
CODE = Path(__file__).resolve().parents[2]
SERVICE = CODE.parent / "data/service"
STOPPED = SERVICE / "stopped"  # ユーザーが止めた印。ある間は動かさない。
PYTHON = CODE.parent / "env/venv/Scripts/python.exe"
WAKE = SERVICE / "wake"  # 始め直すのを待っているときに、すぐに進める印


def enclose() -> object:
    """自分と子孫を 1 つの入れ物（Job Object）に入れる。この処理が終わると、ランタイムも残らない。"""
    if sys.platform != "win32":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    job = kernel.CreateJobObjectW(None, None)
    limits = (ctypes.c_uint64 * 18)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    limits[2] = 0x2000  # KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(job, 9, limits, ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def environment() -> dict[str, str] | None:
    """今ログオンし直したときの環境変数（PATH など）を Windows がレジストリから読み出す。

    読めなければ None を返し、子にはこのプロセスの起動時の値を引き継がせる。
    """
    if sys.platform != "win32":
        return None
    kernel, security, profile = (ctypes.WinDLL(name) for name in ("kernel32", "advapi32", "userenv"))
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = profile.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
    security.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    profile.CreateEnvironmentBlock.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
    token, block = ctypes.c_void_p(), ctypes.c_void_p()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0xA, ctypes.byref(token)):  # TOKEN_QUERY、TOKEN_DUPLICATE
        return None
    made = profile.CreateEnvironmentBlock(ctypes.byref(block), token, False)
    kernel.CloseHandle(token)
    if not made:
        return None
    found, at = dict[str, str](), block.value or 0
    while line := ctypes.wstring_at(at):
        name, _, value = line.partition("=")
        found[name] = value
        at += (len(line) + 1) * ctypes.sizeof(ctypes.c_wchar)
    profile.DestroyEnvironmentBlock(block)
    return found


def interrupt(pid: int) -> None:
    """ランタイムの見えない端末に Ctrl+C を送る。実行中のコマンドも止めて、後始末をして終わる。"""
    if sys.platform != "win32":
        import signal

        os.kill(pid, signal.SIGINT)
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.AttachConsole(pid):
        log.warning("ランタイムの端末につなげません（%s）", ctypes.get_last_error())
        return
    kernel.SetConsoleCtrlHandler(None, True)
    kernel.GenerateConsoleCtrlEvent(0, 0)
    time.sleep(0.5)
    kernel.FreeConsole()
    kernel.SetConsoleCtrlHandler(None, False)


def force_stop(process: subprocess.Popen[bytes]) -> None:
    # Store 版の py で起動した子孫は Job Object の外にいることがある。親がいるうちにたどる。
    if sys.platform == "win32":
        taskkill = Path(os.environ["SystemRoot"], "System32", "taskkill.exe")
        try:
            subprocess.run([taskkill, "/PID", str(process.pid), "/T", "/F"], check=True, timeout=15, stdin=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except (OSError, subprocess.SubprocessError):
            log.warning("taskkill に失敗したので、見張り役を直接終了します")
    process.kill()


def serve() -> int:
    # 仮想環境の python.exe を挟まずに、その環境の本体を直に始める（理由は runtime/tools.py の direct）。
    python = Path(getattr(sys, "_base_executable")).with_name("python.exe")
    env = environment() or dict(os.environ)
    env.update(PYTHONUNBUFFERED="1", PYTHONUTF8="1", __PYVENV_LAUNCHER__=str(PYTHON))
    process = subprocess.Popen(
        [str(python), __file__, "--runtime"],
        cwd=SERVICE, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    log.info("ランタイムを始めました（PID %s）", process.pid)
    assert process.stdout is not None
    stream = process.stdout

    def pump() -> None:
        for line in stream:
            log.info("| %s", line.decode("utf-8", "replace").rstrip()[:2000])

    reader = Thread(target=pump, daemon=True)
    reader.start()
    forced = 0.0
    while process.poll() is None:
        time.sleep(1)
        if STOPPED.exists():
            if not forced:
                forced = time.monotonic()
                interrupt(process.pid)
            elif time.monotonic() - forced > 25:
                log.warning("終わらないので、強制終了します")
                force_stop(process)
                process.wait()
                break
    reader.join(5)  # 残った子孫がパイプを持っていても、待ち続けない
    log.info("ランタイムが終わりました（終了コード %s）", process.returncode)
    return process.returncode


def runtime() -> str | int | None:
    # 見張り役は同じスクリプトに --inherit を付けて起動する。両方で終了コードを読み替え、
    # 75 で見張り役だけがループするのを防いで入口まで戻す。
    sys.path[0] = str(CODE)
    if sys.argv[1] == "--runtime":
        del sys.argv[1]
        from sagisysctl.shared import common, env as supplies

        env = common.environment()
        os.environ.clear()
        os.environ.update(env)
        supplies.tidy()
    from runtime.main import main

    try:
        return main(sys.argv[1:])
    except SystemExit as end:
        return end.code


def handoff(handler: RotatingFileHandler) -> int:
    handler.close()  # Windows で子のログ切り替えを妨げない。追記用なので次の記録時に開き直す。
    with TemporaryFile() as output:
        code = subprocess.run([sys.executable, "-X", "utf8", __file__], cwd=SERVICE, env=environment(),
                              stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT).returncode
        if code and not STOPPED.exists():
            output.seek(max(0, output.seek(0, os.SEEK_END) - 4096))
            log.error("新しい入口が終わりました（終了コード %s）\n%s", code, output.read().decode("utf-8", "replace").rstrip())
        return code


def supervise(handler: RotatingFileHandler) -> int:
    _job = enclose()
    mine = Path(__file__).read_bytes()
    failures = 0
    while not STOPPED.exists():
        WAKE.unlink(missing_ok=True)
        started = time.monotonic()
        try:
            changed = Path(__file__).read_bytes() != mine
            code = handoff(handler) if changed else serve()
        except OSError:
            log.exception("起動できません")
            code = 1
        if STOPPED.exists() or code == 0:
            return 0
        if code == AGAIN and not changed:
            failures = 0
            continue
        if time.monotonic() - started > STEADY:
            failures = 0
        pause = PAUSES[min(failures, len(PAUSES) - 1)]
        failures += 1
        log.info("%s 秒後に始め直します", pause)
        until = time.monotonic() + pause
        while time.monotonic() < until and not WAKE.exists():
            if STOPPED.exists():
                return 0
            time.sleep(1)
    log.info("止めてあるので始めません（始めるのは sagisysctl start）")
    return 0


def main() -> int:
    logs = SERVICE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(logs / "service.log", maxBytes=1_000_000, backupCount=4, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        return supervise(handler)
    except Exception:
        log.exception("常駐の入口が止まりました")
        return 1


if __name__ == "__main__":
    if sys.argv[1:]:
        code = runtime()
        sys.exit(AGAIN if code == 75 else code)
    sys.exit(main())
