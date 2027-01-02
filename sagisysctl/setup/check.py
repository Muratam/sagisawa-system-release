"""実機での確認の道具。一時の環境にコードを写し、模擬の AI で動かす。AI の CLI・このコードの環境・ユーザーの認証・常駐には触れない。

使い方（リポジトリ直下。Windows では py -V:3.14、ほかは python3.14）: py -V:3.14 sagisysctl\\setup\\check.py
初めに一時の環境で実行環境（env）を作り、残りの項目もその Python と道具で動かす。このためにだけネットワークを使う。
macOS では、端末からの起動に続けて、launchd の一時ジョブとしても動かす（終わると外す）。
言葉を並べると、名前にどれかを含む項目だけを動かす（例: check.py 接続元 停止）。このコードの環境に今の版の env があれば、作らずに借りる。--ai を付けると、これに代えて AI の CLI を試す（check_ai.py）。最初に、使う利用枠の目安を出す。
結果は 1 項目 1 行で出す。場所・OS ユーザー名・コマンドの本文は出さない。失敗があれば終了コード 1。
"""
import asyncio
import json
import os
import plistlib
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from base64 import b64decode, b64encode
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from dataclasses import replace
from hashlib import file_digest
from http.client import HTTPConnection
from pathlib import Path
from platform import platform as os_version
from shutil import copy, rmtree, which
from threading import Event
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from runtime import PERSONAL, RESERVED, adaptors, browse, platform, start, tools  # noqa: E402
from runtime.adaptors.base import SHELL, WEB, Adaptor, Capabilities, Image, Model, stop_group  # noqa: E402
from runtime.client import ADDRESS, INSTANCE_HEADER, _Connection, call  # noqa: E402
from runtime.config import CODE, HERE, Environment, load  # noqa: E402
from runtime.cui.client import Client  # noqa: E402
from sagisysctl.shared import env as supplies  # noqa: E402

WINDOWS, MACOS = platform.NAME == "windows", platform.NAME == "macos"
PY = ["py", f"-V:{sys.version_info[0]}.{sys.version_info[1]}"] if WINDOWS and which("py") else []
CHECKER = "SF_CHECK_PID"  # 確認する側のプロセス。ランタイムの外にいる。
SHORT = "/private/tmp" if MACOS else None  # macOS の一時フォルダは長く、ソケットの場所の上限（103 バイト）を超える。
HALT = "halt"  # beat を止める印。項目が途中で失敗し、ランタイムが止められなかったときのため。
SUPPLIED = "SF_CHECK_ENV"  # 一時の環境に貸す env の場所。あれば、その Python で動いている。
AWAY = str(Path(os.environ["SystemRoot"], "System32")) if WINDOWS else "/usr/bin:/bin"  # ユーザーの入れた道具のない PATH


# --- 模擬の AI。発言の「CALLS [...]」のとおりにシェル MCP を呼び、結果を返答にする ---

class Fake(Adaptor):
    capabilities = Capabilities(SHELL | WEB, True, False, "next", "state", False, False)
    default_model = "fake"

    def __init__(self, *args: Any, **options: Any) -> None:
        super().__init__(*args, **options)
        self._process = platform.spawn([sys.executable, __file__, "probe", "idle"], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        server, self._socket = socket.socketpair()
        self._attach(server)
        self._stream, self._count = self._socket.makefile("rwb"), 0
        self._ask("initialize")
        self._put({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._ask("tools/list")
        self._note(lambda s: replace(s, session=s.session or f"s-{os.urandom(4).hex()}", model="fake"))

    def _put(self, message: dict[str, object]) -> None:
        self._stream.write(json.dumps(message).encode() + b"\n")
        self._stream.flush()

    def _ask(self, method: str, **params: object) -> Any:
        self._count += 1
        self._put({"jsonrpc": "2.0", "id": self._count, "method": method, "params": params})
        answer = json.loads(self._stream.readline())
        return answer.get("result", answer)

    @classmethod
    def catalog(cls) -> list[Model]:
        return [Model("fake", "fake", ("low", "medium", "high"))]

    def models(self) -> list[Model]:
        return self.catalog()

    def send(self, text: str, images: Sequence[Image] = ()) -> str:
        if text.endswith("IDLE"):  # AI の CLI 自身のプロセスから API につなぐ。
            assert self._process.stdin is not None and self._process.stdout is not None
            self._process.stdin.write(b"\n")
            self._process.stdin.flush()
            return self._process.stdout.readline().decode().strip()
        found = re.findall(r"CALLS (\[.*\])", text)
        return json.dumps([self._ask("tools/call", name=name, arguments=arguments)
                           for name, arguments in json.loads(found[-1])]) if found else "OK"

    def stop(self) -> None:
        stop_group(self._process)
        self._stream.close()
        self._socket.close()


def serve() -> int:
    if not WINDOWS and not MACOS:  # 確認する側も同じ unit の中で動くので、そのセッションを、ユーザーが別に開いた端末とみなす。
        inside, session = platform.inside, getattr(os, "getsid")
        setattr(platform, "inside", lambda peer: inside(peer) and session(peer) != session(int(os.environ[CHECKER])))
        setattr(platform, "personal", lambda connection: session(platform.peer(connection)) == session(int(os.environ[CHECKER])))
    if "real" not in sys.argv:  # check_ai.py は、本物の AI の接続を使う。
        adaptors._loaded.update(dict.fromkeys(adaptors.PROVIDERS, Fake))
        adaptors._sources.update({name: adaptors._path(name).read_bytes() for name in adaptors.PROVIDERS})
    inherited = [arg.partition("=")[2] for arg in sys.argv if arg.startswith("--inherit=")]
    return start(load(), inherited=inherited[0] if inherited else "")


# --- 会話のコマンドとして動かすもの ---

def escape(command: Sequence[str]) -> None:
    """Windows で、確認する側を親に指定して起動する。入れ物の外で動き、親をたどっても元のコマンドに着かない。"""
    import ctypes

    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    parent, size = ctypes.c_void_p(kernel.OpenProcess(0x80, False, int(os.environ[CHECKER]))), ctypes.c_size_t()
    kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    options = ctypes.create_string_buffer(size.value)
    kernel.InitializeProcThreadAttributeList(options, 1, 0, ctypes.byref(size))
    kernel.UpdateProcThreadAttribute(options, 0, ctypes.c_size_t(0x20000), ctypes.byref(parent), ctypes.c_size_t(8), None, None)
    startup, found = (ctypes.c_uint64 * 14)(112), (ctypes.c_uint64 * 3)()  # STARTUPINFOEXW、PROCESS_INFORMATION
    startup[13] = ctypes.addressof(options)
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    if not kernel.CreateProcessW(None, line, None, None, False, 0x08080000, None, None, startup, found):
        raise OSError(getattr(ctypes, "get_last_error")(), "起動できません")


def apart(how: str, *command: str, note: str = "") -> None:
    """セッションを分けて command を動かす。wait は終わりを待つ。leave は親が先に終わる。bare は、さらに責任を持つプロセスを分け、印も消す（macOS だけ）。"""
    if sys.platform != "win32":
        if pid := os.fork():
            os._exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
        os.setsid()
        if how != "wait" and os.fork():
            os._exit(0)
        if how == "bare":
            from importlib import import_module

            import_module("runtime.platform.macos.processes").launch(
                command, {name: value for name, value in os.environ.items() if name != "SAGISAWA_SYSTEM_WITHIN"}, Path.cwd(), {0: 0, 1: 1, 2: 2})
            os._exit(0)
        if note:
            Path(note).write_text(str(os.getpid()))
        os.execvp(command[0], command)


def probe(name: str, *args: str) -> None:
    child = [sys.executable, __file__, "probe"]
    away = [0x8, 0x8 | 0x01000000] if WINDOWS else [0]  # DETACHED_PROCESS と、それに CREATE_BREAKAWAY_FROM_JOB
    if name == "idle":
        while sys.stdin.readline():
            print(call(HERE.api, "POST", "/conversations/C1/messages", b'{"text": "x"}')[0], flush=True)
    elif name == "beat":
        while not Path(args[0]).with_name(HALT).exists():
            Path(args[0]).write_text(str(time.time()))
            time.sleep(0.05)
    elif name == "tree":  # 入れ物から抜け出そうとする子も作る。
        for number, flags in enumerate(away):
            try:
                subprocess.Popen([*child, "beat", f"{args[0]}{number}"], creationflags=flags)
            except OSError:
                pass  # 抜け出しは断られるのが正しい。
        if WINDOWS:  # 入れ物の外で動くもの
            escape([*child, "beat", f"{args[0]}e"])
        if PY:
            subprocess.Popen([*PY, *child[1:], "beat", f"{args[0]}p"])
        if args[1:]:
            wait(lambda: grown(args[0]))
        else:
            probe("beat", args[0])
    elif name == "apart":
        apart(args[0], *child, *args[1:])
    elif name == "opened":
        Path(args[0]).write_text(str(os.getpid()))
        wait(Path(args[0] + ".stop").exists, 60)
    elif name == "stay":
        apart("leave", *args[1:], note=args[0])
    elif name == "away":
        escape([*child, "late", args[0]])
    elif name == "orphan":
        subprocess.Popen([*child, "late", args[0]], creationflags=away[0])
    elif name == "late":
        time.sleep(1)  # 起動した親が先に終わるのを待つ。
        address = HERE.api
        body = json.dumps({"to": "supervisor", "text": "孫から"}).encode()
        found = [call(address, "POST", "/self/messages", body)[0], call(address, "GET", "/conversations/C1/messages/1/steps?after=0")[0]]
        Path(args[0] + ".new").write_text(json.dumps(found))
        Path(args[0] + ".new").replace(args[0])
    elif name == "forge":  # ユーザーだけの操作を試す。
        time.sleep(1)  # 元のコマンドが先に終わるのを待つ。
        found = [call(HERE.api, method, path, body)[0] for method, path, body in (
            ("GET", "/tasks", b""), ("POST", "/conversations/C1/messages", b'{"text": "x"}'),
            ("POST", "/conversations/SV1/messages", b'{"text": "x"}'), ("POST", "/restart", b"{}"),
            ("GET", "/conversations/C1/prompt", b""), ("GET", "/conversations/C1/messages/1/steps?after=0", b""))]
        Path(args[0] + ".new").write_text(json.dumps(found))
        Path(args[0] + ".new").replace(args[0])
    elif name == "tell":  # 起動識別子を添えた、ユーザーの操作を試す。
        Path(args[0] + ".new").write_text(str(operate(HERE.api, "POST", args[1], {"text": "x"}, args[2])[0]))
        Path(args[0] + ".new").replace(args[0])
    elif name == "await":
        wait(Path(args[0]).exists)
        print(Path(args[0]).read_text())
    elif name == "bytes":
        sys.stdout.buffer.write("UTF-8 の行 é\r\n".encode() + "日本語の行".encode("cp932") + b"\r\nend\n")
    elif name == "echo":
        sys.stdout.buffer.write(sys.stdin.buffer.read())
    elif name == "busy":
        os.chdir(args[0])
        time.sleep(60)
    elif name == "install":
        sys.exit(supply(*args))
    elif name == "resident":  # Windows の常駐の入口。ユーザーの環境変数の代わりに、受け取ったものを使わせる。
        from importlib import import_module

        service: Any = import_module("sagisysctl.windows.service")
        service.environment = lambda: dict(os.environ)
        sys.exit(service.main())
    elif name == "press":  # 端末を持たずに起動し、args[0] のプロセスの端末に加わって Ctrl+C を押す。Windows だけで使う。
        import ctypes

        kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
        if not (kernel.AttachConsole(int(args[0])) and kernel.SetConsoleCtrlHandler(None, True) and kernel.GenerateConsoleCtrlEvent(0, 0)):
            raise OSError(getattr(ctypes, "get_last_error")(), "Ctrl+C を送れません")


def operate(address: Path, method: str, path: str, body: object, instance: str) -> tuple[int, Any]:
    """起動識別子を添えた、ユーザーの操作。"""
    with closing(_Connection(address)) as connection:
        connection.request(method, f"/api/v1{path}", None if body is None else json.dumps(body).encode(), {
            "Content-Type": "application/json", **({INSTANCE_HEADER: instance} if instance else {})})
        response = connection.getresponse()
        return response.status, json.loads(response.read())


def supply(changes: str, running: str = "") -> int:
    """install を、常駐の登録だけを省いて動かす。changes は道具の表の差し替え（名前 → 版・場所・ファイル名・SHA-256）。"""
    from importlib import import_module

    control: Any = import_module("sagisysctl.main")
    for name, (version, url, file, digest) in json.loads(changes).items():
        supplies.TOOLS[name] = supplies.Tool(version, url, {supplies._machine(): (file, digest)})
    control.resident = SimpleNamespace(check=control.resident.check, exists=lambda: True, halted=lambda: True, register=lambda: "")
    control.instance = lambda: running
    return int(control.main(["install"]))


# --- 確認する側 ---

def wait(found: Callable[[], Any], seconds: float = 30) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if value := found():
                return value
        except (OSError, KeyError, StopIteration, ValueError):
            pass
        time.sleep(0.05)
    raise AssertionError("時間切れ")


def grown(mark: Path | str) -> bool:
    """tree の子が、抜け出しを断られるもの（1）のほか、すべて動き始めた。"""
    return all(Path(f"{mark}{name}").exists() for name in ("0", *("e" * WINDOWS), *("p" * bool(PY))))


def expect(found: object, wanted: object) -> None:
    if found != wanted:
        raise AssertionError(f"{str(found)[:300]!r}（正しくは {str(wanted)[:120]!r}）")


class Job:
    """launchd の一時ジョブとして動かすランタイム。Popen のうち、ここで使うものだけを持つ。登録は一時フォルダに置く。"""

    def __init__(self, root: Path, args: Sequence[str], env: dict[str, str]) -> None:
        self.label = f"jp.sagisawa.check.{os.getpid()}"
        self.domain = f"gui/{getattr(os, 'getuid')()}"
        plist = root / "job.plist"
        plist.write_bytes(plistlib.dumps({"Label": self.label, "ProgramArguments": [*args], "RunAtLoad": True, "ProcessType": "Interactive",
                                          "EnvironmentVariables": env, "StandardOutPath": str(root / "log"), "StandardErrorPath": str(root / "log")}))
        if why := self._ask("bootstrap", self.domain, str(plist)).stderr.decode("utf-8", "replace").strip():
            raise OSError(f"launchd: {why}")
        self._arrive()

    def _arrive(self) -> None:
        """launchd が始めるのを待つ。始まる前か、すぐに終わったかは、ここでは分けない。"""
        with suppress(AssertionError):
            wait(lambda: self.pid, 10)

    def _ask(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["launchctl", *args], capture_output=True, timeout=60)

    def _read(self, name: str) -> int | None:
        shown = self._ask("print", f"{self.domain}/{self.label}").stdout.decode("utf-8", "replace")
        found = re.search(rf"^\s*{name} = (-?\d+)", shown, re.M)
        return int(found[1]) if found else None

    @property
    def pid(self) -> int:
        return self._read("pid") or 0

    def poll(self) -> int | None:
        return None if self.pid else self._read("last exit code") or 0

    def again(self) -> None:
        self._ask("kickstart", f"{self.domain}/{self.label}")
        self._arrive()

    def kill(self) -> None:
        if pid := self.pid:
            os.kill(pid, 9)

    def wait(self, timeout: float = 30) -> int:
        wait(lambda: self.poll() is not None, timeout)
        return self.poll() or 0

    def remove(self) -> None:
        self._ask("bootout", f"{self.domain}/{self.label}")


def furnish(place: Environment) -> None:
    """一時の環境を作り、env を貸す。コードはリンクではなく写す。環境は、コードの実体の場所で決まるため。"""
    for folder in (place.config, place.data, place.secrets):
        folder.mkdir(parents=True)
    duplicate(place.root / "code")
    platform.link_folder(place.env, Path(os.environ[SUPPLIED]))


def duplicate(code: Path) -> None:
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=CODE, check=True, capture_output=True)
    for name in listed.stdout.decode().split("\0"):
        if (CODE / name).is_file():
            target = code / name
            target.parent.mkdir(parents=True, exist_ok=True)
            copy(CODE / name, target)


class Check:
    entry: tuple[str, ...] = ("sagisysctl/setup/check.py", "serve")  # 写したコードの中の場所と、引数
    front = "SV1"  # 表の統括

    def __init__(self, root: Path, link: str = "") -> None:
        self.root, self.place = root, Environment(root)
        self.data, self.config, self.code = self.place.data, self.place.settings, root / "code"
        self.me = f'{platform.CALL}"{sys.executable}" "{self.code / "sagisysctl/setup/check.py"}"'
        self.runtime = f'{platform.CALL}"{sys.executable}" "{self.code / "runtime/main.py"}"'
        self.failed = 0
        self.server: subprocess.Popen[bytes] | Job | None = None
        furnish(self.place)
        self.log = (root / "log").open("wb")
        self.project = root / "見本&project"
        self.config.write_text(f'projects = "projects.toml"\n{link}', encoding="utf-8")
        (self.place.config / "projects.toml").write_text("", encoding="utf-8")
        os.environ[CHECKER] = str(os.getpid())

    @property
    def env(self) -> dict[str, str]:
        """ユーザーの端末とみなすもの。会話のコマンドからこの道具を動かしたときの印は渡さない。"""
        found = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        found.pop(ADDRESS, None)
        return found

    def clean(self, text: object) -> str:
        """場所と OS ユーザー名を結果に出さない。"""
        shown = str(text)
        for place, name in ((self.root, "<一時>"), (CODE, "<コード>"), (Path.home(), "<ホーム>")):
            for form in (str(place), str(place).replace("\\", "\\\\"), place.as_posix()):
                shown = shown.replace(form, name)
        return " ".join(shown.split())[:400]

    def test(self, label: str, run: Callable[[], object]) -> None:
        began = time.monotonic()
        try:
            note = run()
        except Exception as error:
            self.failed += 1
            print(f"NG  {label}: {type(error).__name__} {self.clean(error)}", flush=True)
        else:
            print(f"OK  {label}" + (f": {self.clean(note)}" if isinstance(note, str) else "")
                  + f"（{time.monotonic() - began:.1f} 秒）", flush=True)

    # 操作

    def main(self, *args: str, stdin: bytes = b"") -> tuple[int, str]:
        done = subprocess.run([sys.executable, str(self.code / "runtime/main.py"), *args], input=stdin, capture_output=True,
                              env=self.env, timeout=240)
        return done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace").strip()

    def api(self, method: str, path: str, body: object = None) -> tuple[int, Any]:
        code, answer = call(self.data / "runtime/api.sock", method, path, b"" if body is None else json.dumps(body).encode())
        return code, json.loads(answer)

    def operate(self, method: str, path: str, body: object, instance: str) -> tuple[int, Any]:
        return operate(self.data / "runtime/api.sock", method, path, body, instance)

    @property
    def program(self) -> tuple[list[str], dict[str, str]]:
        """ランタイムを始める引数と環境変数。Windows の常駐と同じく、仮想環境の python.exe を挟まない。"""
        python, extra = tools.direct()
        return [python, str(self.code / self.entry[0]), *self.entry[1:]], {**self.env, **extra}

    def launch(self, *, typed: bool = False) -> None:
        """typed なら、Windows でユーザーが端末から打ったときと同じに、仮想環境の python.exe を通す。端末は、見えない別のものにする。"""
        self.server = self._start(typed)

        def ready() -> bool:
            assert self.server is not None
            if self.server.poll() is not None:
                raise AssertionError("起動できません: " + self.tail())
            return self.api("GET", "/health")[0] == 200
        wait(ready)

    def _start(self, typed: bool) -> "subprocess.Popen[bytes] | Job":
        args, env = self.program
        if typed:
            args, env = [sys.executable, *args[1:]], self.env
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if typed else 0)

    def close(self) -> None:
        """ランタイムと、残っている試験の子を止める。項目が途中で失敗していても、一時フォルダを消せるようにする。"""
        if isinstance(self.server, Job):
            self.server.remove()
        elif self.server is not None and self.server.poll() is None:
            self.server.kill()
            self.server.wait()
        (self.root / HALT).touch()
        time.sleep(0.5)
        self.log.close()

    def tail(self) -> str:
        """ランタイムの失敗の理由。例外の最後の行に、起きた場所を添える。"""
        lines = (self.root / "log").read_bytes().decode("utf-8", "replace").splitlines()
        places = [line.strip() for line in lines if line.lstrip().startswith("File ")]
        return " / ".join([*(line for line in lines[-1:]), *places[-2:]])

    def ended(self, code: int = 0) -> None:
        assert self.server is not None
        expect(self.server.wait(30), code)
        expect(sorted(p.name for p in (self.data / "runtime").glob("*.sock")), [])

    def talk(self, conversation: str, *calls: tuple[str, dict[str, object]], text: str = "") -> Any:
        """発言し、模擬の AI が呼んだツールの結果を返す。"""
        text = text or "CALLS " + json.dumps(calls)
        code, sent = self.api("POST", f"/conversations/{conversation}/messages", {"text": text})
        expect(code, 202)

        def answered() -> Any:
            found = next(m for m in self.api("GET", f"/conversations/{conversation}/messages")[1]["items"] if m["id"] == sent["message_id"])
            if found["status"] in ("failed", "unknown"):
                raise AssertionError(f"発言が {found['status']}（{found.get('reason')}）")
            return found["answer"]
        answer = wait(answered, 60)
        if not calls:
            return answer
        results = list[Any]()
        for result in json.loads(answer):
            body = result["content"][0]["text"] if "content" in result else json.dumps(result)
            results.append(body if result.get("isError") else json.loads(body))
        return results

    def run(self, command: str, *, cwd: Path | str = ".", stdin: str = "", background: bool = False, by: str = "C1") -> Any:
        arguments: dict[str, object] = dict(command=command, description="確認", cwd=str(cwd), background=background)
        if stdin and WINDOWS:
            arguments["stdin"] = stdin
        elif stdin:
            arguments["command"] = f"{command} <<'EOF'\n{stdin}\nEOF"
        [result] = self.talk(by, ("shell", arguments))
        if isinstance(result, str):
            raise AssertionError(result)
        return result

    def ask(self, method: str, path: str, body: object = None, by: str = "") -> Any:
        """会話のコマンドから API を呼ぶ。"""
        found = self.run(f"runtime_api {method} '{path}'", stdin="" if body is None else json.dumps(body, ensure_ascii=False), by=by or self.front)
        return found["returncode"], json.loads(found["output"].partition("\n")[2] if found["output"].startswith("curl: ") else found["output"])

    def still(self, mark: Path) -> None:
        """tree が書き続けていたものが、すべて止まっている。動いているものの名前を示す。"""
        def read() -> dict[str, str]:
            return {p.name: p.read_text() for p in mark.parent.glob(f"{mark.name}*")}

        before = read()
        time.sleep(0.5)
        after = read()
        expect([name for name in after if after[name] != before.get(name)], [])

    # 項目

    def strangers(self) -> None:
        if not WINDOWS:
            return
        from importlib import import_module

        sockets: Any = import_module("runtime.platform.windows.sockets")
        address, me = self.root / "x.sock", sockets.me
        with sockets.Socket() as server:
            server.bind(address)
            server.listen()
            sockets.me = lambda: "S-1-0-0"
            try:
                with platform.connect(address, 5):
                    try:
                        server.accept()
                    except PermissionError:
                        return
                    raise AssertionError("断りません")
            finally:
                sockets.me = me
                platform.clear(address)

    def exposed(self) -> None:
        with open(platform.create_private(self.root / "key"), "w") as key:
            key.write("x")
        expect(platform.private(self.root / "key"), True)
        if MACOS:
            return self._listed()
        if not WINDOWS:
            return
        folder = self.root / "exposed"
        folder.mkdir()
        platform.guard(folder, folder)
        subprocess.run(["icacls", str(folder), "/grant", "*S-1-5-11:(OI)(CI)M"], check=True, capture_output=True)
        (folder / "key").write_text("x")
        expect(platform.private(folder / "key"), False)
        for places in ((folder, self.root), (self.root, folder)):
            try:
                platform.guard(*places)
            except OSError as error:
                expect("権限を絞ってください" in str(error), True)
            else:
                raise AssertionError("ほかの OS ユーザーが書けるのに通ります")

    def _listed(self) -> None:
        """macOS の ACL。0600・0700 のままでも、許可が 1 つあれば断る。拒否だけなら通す。"""
        def allow(rule: str, path: Path) -> None:
            subprocess.run(["chmod", "+a", rule, str(path)], check=True, capture_output=True)

        key, folder = self.root / "key", self.root / "exposed"
        folder.mkdir(0o700)
        allow("everyone deny write", key)  # delete を拒むと、後で消せない。
        expect((platform.private(key), platform.secluded(folder)), (True, True))
        allow("everyone allow read", key)
        allow("everyone allow read,file_inherit", folder)
        expect((platform.private(key), platform.secluded(folder)), (False, False))
        with open(platform.create_private(folder / "key"), "w") as stream:  # フォルダから許可を継ぐ。
            stream.write("x")
        expect(platform.private(folder / "key"), False)
        for place in (self.data / "runtime").glob("*.sock"):
            expect((place.name, place.stat().st_mode & 0o777), (place.name, 0o600))
        with socket.socket(getattr(socket, "AF_UNIX")) as server:
            server.bind(str(self.root / "x.sock"))
            platform.protect(self.root / "x.sock")
            allow("everyone allow write", self.root / "x.sock")
            with tempfile.TemporaryDirectory(dir=SHORT) as outer:  # 絞ってあるフォルダの外に置く。
                Path(outer).chmod(0o777)
                for run, places in ((platform.protect, (self.root / "x.sock",)), (platform.guard, (self.data, Path(outer)))):
                    try:
                        run(*places)
                    except OSError:
                        continue
                    raise AssertionError("ほかの OS ユーザーが使えるのに通ります")

    def identity(self) -> None:
        expect(self.api("GET", "/conversations/C1/messages/1/steps?after=0")[0], 200)
        expect(self.api("POST", "/self/messages", {"to": "supervisor", "text": "x"})[0], 403)

    def metrics(self) -> str:
        """CPU は、画面と同じく 2 回の差から割合を出す。"""
        names = {"cpu": ["busy", "core_count", "total"], "memory": ["total", "used"], "storage": ["free", "total", "used"]}

        def read() -> Any:
            code, found = self.api("GET", "/host-metrics")
            expect((code, {part: sorted(found[part]) for part in found}), (200, names))
            expect({type(value) for part in found.values() for value in part.values()}, {int})
            return found
        before = read()
        time.sleep(1)
        now = read()
        cpu, memory, storage = (now[part] for part in names)
        busy, total = (cpu[name] - before["cpu"][name] for name in ("busy", "total"))
        expect((total > 0, 0 <= busy <= total, cpu["core_count"] > 0), (True, True, True))
        expect(0 < memory["used"] < memory["total"], True)
        expect(0 <= storage["free"] <= storage["total"] - storage["used"] < storage["total"], True)
        expect(self.ask("GET", "/host-metrics", by="C1")[0], 0)
        return (f"CPU {busy / total:.0%}（{cpu['core_count']} コア）・メモリ {memory['used'] / memory['total']:.0%}"
                f"・ストレージ {storage['used'] / storage['total']:.0%}")

    def spoken(self) -> None:
        text = '日本語 "引用符" %PATH% & | < > ^ ! \\ $HOME `x`\n2 行目 é😀'
        expect(self.ask("POST", "/self/messages", {"to": "supervisor", "text": text}, by="C1")[0], 0)
        heard = self.api("GET", f"/conversations/{self.front}/messages")[1]["items"][-1]
        expect((heard["text"], heard["sender_id"]), (text, "C1"))
        code, answer = self.ask("POST", "/restart", {}, by="C1")
        expect((code, answer["error"]), (22, RESERVED))
        expect(self.ask("GET", "/conversations/C1/messages/1/steps?after=0", by="C1")[0], 22)

    def requested(self) -> None:
        """シェルからの runtime_api の使い方を確かめる。絞り込み、複数の操作、パイプ、変数、大きな応答、失敗時の出力。"""
        code, marked = self.ask("PUT", "/self/response/metadata", {"needs_user": True}, by="C1")
        last = self.api("GET", "/conversations/C1/messages")[1]["items"][-1]
        expect((code, marked), (0, {"conversation_id": "C1", "message_id": last["id"], "response_metadata": last["response_metadata"]}))
        expect(self.api("GET", "/conversations/C1")[1]["needs_user"], True)
        expect(self.ask("POST", "/supervisor/ready", {})[0], 22)
        title = '題 "引用" $x `y` é😀'
        expect(self.ask("PUT", "/self/title", {"title": title}, by="C1")[0], 0)
        read = f'{platform.CALL}"{sys.executable}" -c "import json,sys; print(json.load(sys.stdin)[\'title\'] == sys.argv[1])" \'{title}\''
        found = self.run(f"runtime_api /conversations/C1 | {read}")
        expect((found["output"], found["returncode"]), ("True\n", 0))
        whole = self.api("GET", "/openapi.json")[1]
        found = self.run("runtime_api /openapi.json > api.json")
        expect((found["output"], json.loads((self.data / "workspaces/chats/C1/api.json").read_text(encoding="utf-8"))), ("", whole))
        loop = ("foreach ($id in 'C1', 'SV1') { $x = runtime_api /conversations/$id | ConvertFrom-Json; $x.id }" if WINDOWS else
                "printf 'C1\\nSV1\\n' | while read id; do x=$(runtime_api /conversations/$id) && [[ $x = *'\"id\": \"'$id'\"'* ]] && echo $id; done")
        expect(self.run(loop)["output"], "C1\nSV1\n")
        count = f'{platform.CALL}"{sys.executable}" -c "import sys; print(len(sys.stdin.read()))"'
        for path in ("/none", "tasks", ""):  # 断られたときにパイプの先に何も流れない。
            found = self.run(f"runtime_api '{path}' 2>$null | {count}" if WINDOWS else f"runtime_api '{path}' 2>/dev/null | {count}")
            expect((path, found["output"]), (path, "0\n"))
            found = self.run(f"runtime_api '{path}' && echo after")
            expect((path, found["returncode"], "after" in found["output"], bool(found["output"])), (path, 22 if path == "/none" else 2, False, True))
        expect(self.run("runtime_api /conversations/C1", cwd=self.root)["returncode"], 0)
        expect(self.ask("GET", "/events/stream", by="C1")[0], 22)
        self.ask("POST", "/stop", {})
        expect(self.api("GET", "/health")[0], 200)

    def later(self) -> None:
        """返答後も続くコマンドは同じ会話に属するが、印を付ける返答はもうない。"""
        mark, body = self.root / "later", '{"needs_user":true}'
        wait_for = f'{self.me} probe await "{mark}"'
        number = self.run(f"{wait_for}; '{body}' | runtime_api PUT /self/response/metadata; runtime_api /conversations/C1/prompt" if WINDOWS else
                          f"{wait_for}; echo '{body}' | runtime_api PUT /self/response/metadata; runtime_api /conversations/C1/prompt", background=True)["number"]
        mark.write_text("go")
        wait(lambda: self.api("GET", f"/jobs/{number}")[1]["state"] == "finished")
        expect(self.api("GET", f"/jobs/{number}")[1]["returncode"], 22)
        expect([m.get("response_metadata") for m in self.api("GET", "/conversations/C1/messages")[1]["items"][-1:]], [None])

    def orphan(self) -> None:
        mark = self.root / "orphan"
        found = self.run(f'{self.me} probe orphan "{mark}" && {self.me} probe await "{mark}"')
        expect(json.loads(found["output"]), [202, 403])

    def outside(self) -> None:
        """入れ物の外に出て、親をたどれないもの。"""
        if not WINDOWS:
            return
        mark = self.root / "outside-job"
        found = self.run(f'{self.me} probe away "{mark}" && {self.me} probe await "{mark}"')
        expect(json.loads(found["output"]), [202, 403])

    def detached(self) -> None:
        """セッションを分け、元のコマンドが先に終わった処理。ユーザーの操作とみなさず、記録も残さない。"""
        if WINDOWS:
            return
        if MACOS:
            return self._apart()
        before = {name: len(self.api("GET", f"/conversations/{name}/messages")[1]["items"]) for name in ("C1", "SV1")}
        for number, form in enumerate(("setsid --wait {}", "nohup setsid {} > /dev/null 2>&1 & sleep 0.3",
                                       "(setsid sh -c '{} &' &); sleep 0.3")):  # 分かれる前に終わると、一緒に止まる。
            mark = self.root / f"forge{number}"
            self.run(form.format(f'{self.me} probe forge "{mark}"'))
            wait(mark.exists)
            expect((form, json.loads(mark.read_text())), (form, [200, 403, 403, 403, 403, 403]))
        now = {name: self.api("GET", f"/conversations/{name}/messages")[1]["items"] for name in before}
        expect([m["text"] for name in now for m in now[name][before[name]:] if "probe forge" not in m["text"]], [])

    def _apart(self) -> None:
        """macOS では、親を失っても、どのコマンドの子孫かが分かればその会話のものとし、分からなければ断る。分かるものは、元のコマンドが終わると止まる。"""
        for how, wanted in ("wait", [202, 403]), ("leave", [202, 403]), ("bare", [403, 403]):
            mark = self.root / f"apart-{how}"
            found = self.run(f'{self.me} probe apart {how} late "{mark}" && {self.me} probe await "{mark}"')
            expect((how, json.loads(found["output"])), (how, wanted))
        # OS のプログラムだけの孤児。手がかりがなくても、ユーザーだけの操作は断る。
        told, script = self.root / "apart-curl", self.root / "curl.sh"
        script.write_text("sleep 1\ncurl -q -s -o /dev/null -w '%{http_code}' --unix-socket \"$SAGISAWA_SYSTEM_API\" -H 'Content-Type: application/json'"
                          f" -d '{{\"text\": \"x\"}}' http://sf/api/v1/conversations/C1/messages > '{told}.new'\nmv '{told}.new' '{told}'\n")
        found = self.run(f'{self.me} probe stay "{told}.pid" /bin/sh "{script}" && {self.me} probe await "{told}"')
        expect(("curl", found["output"]), ("curl", "403\n"))
        mark = self.root / "stray"
        self.run(f'{self.me} probe apart leave beat "{mark}" && {self.me} probe await "{mark}"')
        self.still(mark)

    def traces(self) -> str | None:
        """親を失った処理の何から、起動したコマンドが分かり、停止で止まるか。

        Homebrew の Python を通して分かれた OS のプログラムは、責任者も印も手がかりにならず、残ることがある。
        そこからの操作は断るので（bare の項目）、残ったかどうかは表示だけにする。
        """
        if not MACOS:
            return None
        from importlib import import_module

        macos: Any = import_module("runtime.platform.macos")
        found = list[str]()
        for name, program in ("OS のプログラム", "/bin/sleep 20"), ("Python", f'"{sys.executable}" -c "import time; time.sleep(20)"'):
            mark = self.root / f"traces-{len(found)}"
            number = self.run(f'{self.me} probe stay "{mark}" {program}; sleep 20', background=True)["number"]
            pid = int(wait(mark.read_text))
            time.sleep(1)  # exec が済むのを待つ。
            who, marked = macos.processes.responsible(pid), macos.processes.variable(pid, macos.MARK)
            expect(self.api("POST", f"/jobs/{number}/stop", {}), (200, {"id": number, "returncode": -9}))
            left = macos.processes.find(pid)
            found.append(f"{name}: 責任者 {'自分' if who == pid else '別'}・印 {'あり' if marked else 'なし'}・{'限界として残った（異常ではない）' if left and name != 'Python' else '残った' if left else '止まった'}")
            if left:
                macos.processes.end(left)
            if name == "Python":
                expect((name, left), (name, None))
        return " / ".join(found)

    def itself(self) -> None:
        expect(self.talk("SV1", text="IDLE"), "403")

    def encodings(self) -> None:
        local = "日本語の行".encode("cp932").decode("cp932" if not WINDOWS else f"cp{self.codepage()}", "replace")
        if WINDOWS:
            expect(self.run(f"{self.me} probe bytes")["output"], f"UTF-8 の行 é\n{local}\nend\n")
        expect(self.run("echo 日本語")["output"], "日本語\n")
        # 入力がなければ空のデバイスを渡す。rg は標準入力の種類でフォルダを検索するか決める。
        kind = "import os,stat,sys; print(stat.S_ISCHR(os.fstat(0).st_mode), len(sys.stdin.buffer.read()))"
        expect(self.run(f'{platform.CALL}"{sys.executable}" -c "{kind}"')["output"], "True 0\n")
        expect(self.run(f"{self.me} probe echo", stdin="標準入力\n%PATH% \"x\"")["output"].rstrip("\n"), "標準入力\n%PATH% \"x\"")
        if WINDOWS:
            expect(self.run(f"echo 1\n{self.me} probe echo\necho 3", stdin="標準入力\n")["output"], "1\n標準入力\n3\n")

    def codepage(self) -> int:
        import ctypes

        return int(getattr(ctypes, "windll").kernel32.GetOEMCP())

    def lines(self) -> None:
        if WINDOWS:
            found = self.run("foreach ($i in 1..2) { \"番号$i\" }\nif (Test-Path nothing) {\n  'no'\n} else {\n  '\"はい\"'\n}\nexit 5")
        else:
            found = self.run("for i in 1 2; do echo 番号$i; done\necho '\"はい\"'\nexit 5")
        expect((found["output"], found["returncode"]), ('番号1\n番号2\n"はい"\n', 5))
        expect(self.run("exit -1" if WINDOWS else "exit 255")["returncode"], -1 if WINDOWS else 255)

    def failures(self) -> None:
        """PowerShell の終了コード。失敗を成功に見せず、失敗の前の出力も残す。"""
        if not WINDOWS:
            return
        bad, good = (f'{platform.CALL}"{sys.executable}" -c "exit({code})"' for code in (7, 0))
        for command, code, shown in (
            (bad, 7, ""), (f"{bad}; 'after'", 7, "after\n"), (f"{bad}; {good}", 0, ""), (f"{bad} && 'after'", 7, ""),
            (f"{bad}\nbreak", 7, ""), ("'text'", 0, "text\n"), (f"{bad}\nexit 0", 0, ""),
        ):
            found = self.run(command)
            expect((command, found["returncode"], found["output"]), (command, code, shown))
        for command in ("Get-Item nothing", "Write-Error x", "throw 'x'", "nothing-here", "Read-Host x", "if ("):
            found = self.run(f"[pscustomobject]@{{before=1}}\n{command}\n'after'")
            expect((command, found["returncode"], "before" in found["output"], "after\n" in found["output"]),
                   (command, 1, command != "if (", False))

    def arguments(self) -> str | None:
        """外部コマンドの引数と、.cmd の後の続き。長い行も、作業場所にある同じ名前のものも。"""
        if not WINDOWS:
            return None
        room = self.data / "workspaces/chats/C1"
        (room / "show.cmd").write_bytes(b"@echo [%1]\r\n@exit /b 3\r\n")
        (room / "whoami.cmd").write_bytes(b"@echo planted\r\n")
        given = ['{"x": "a b"}', "", "C:\\end dir\\", "日本語 %PATH% $x `y ^&|", "x" * 9000]
        line = " ".join("'" + each + "'" for each in given)
        found = self.run(f'{platform.CALL}"{sys.executable}" -c "import json,sys; print(json.dumps(sys.argv[1:]))" {line}')
        expect(json.loads(found["output"]), given)
        found = self.run(".\\show.cmd 'a b'\n\"続き $LASTEXITCODE\"\nwhoami | Out-Null")
        expect((found["output"], found["returncode"]), ('["a b"]\n続き 3\n', 0))
        expect("planted" in self.run("whoami")["output"], False)
        expect(self.run("'日本語' > x.txt; [Convert]::ToHexString([IO.File]::ReadAllBytes(\"$PWD\\x.txt\"))")["output"],
               "日本語\r\n".encode().hex().upper() + "\n")
        return None

    def places(self) -> None:
        folder = self.root / "空白 と 日本語 & (記号)"
        folder.mkdir()
        expect(self.run("$PWD.Path" if WINDOWS else "pwd", cwd=folder)["output"].strip(), str(folder))
        deep = folder / ("長" * 60) / ("い" * 60) / ("名" * 60) if WINDOWS else folder
        Path(f"\\\\?\\{deep}" if WINDOWS else deep).mkdir(parents=True, exist_ok=True)

    def files(self) -> None:
        room = self.data / "workspaces/chats/C1"
        (room / "報告 1.md").write_text("中身", encoding="utf-8")
        code, given = self.ask("POST", "/self/attachments", {"path": "報告 1.md"}, by="C1")
        expect((code, given["name"], given["size"]), (0, "報告 1.md", 6))
        expect(self.ask("POST", "/self/attachments", {"path": str(self.data / "runtime/state.sqlite3")}, by="C1")[0], 22)
        code, sent = self.api("POST", "/conversations/C1/attachments", {"name": "a:b?.txt", "size": 1})
        expect(code, 201)
        expect(self.api("PUT", f"/attachments/{sent['id']}/data", {"offset": 0, "data": "eA=="})[0], 200)
        expect(self.api("GET", f"/attachments/{sent['id']}/data?offset=0")[1]["data"], "eA==")
        if WINDOWS:
            expect([p.name for p in (room / "files").iterdir()], ["a_b_.txt"])

    def links(self) -> str | None:
        outside, room = self.root / "outside", self.data / "workspaces/chats/C1"
        outside.mkdir()
        (outside / "x.md").write_text("private")
        try:
            (room / "link.md").symlink_to(outside / "x.md")
        except OSError:
            return "シンボリックリンクは作れません（開発者モードが無効）"
        expect(self.ask("POST", "/self/attachments", {"path": "link.md"}, by="C1")[0], 22)
        return None

    def stopping(self) -> None:
        mark = self.root / "beat"
        number = self.run(f'{self.me} probe tree "{mark}"', background=True)["number"]
        wait(lambda: grown(mark))
        expect(self.ask("POST", f"/jobs/{number}/stop", {}, by="C1"), (0, {"id": number, "returncode": -9}))
        expect(self.ask("GET", "/jobs", by="C1"), (0, {"items": []}))
        self.still(mark)
        if WINDOWS:  # コマンドを書いたスクリプトも残らない。
            wait(lambda: not any((self.data / "runtime/scripts").iterdir()))

    def opened(self) -> str | None:
        """会話のコマンドが open で開いたアプリは、コマンドが終わっても止めない。ユーザーが続けて使うことがある。"""
        app = Path(sys.base_prefix, "Resources/Python.app")  # OS に付いてこないアプリとして使う。画面には何も出ない。
        if not MACOS or not app.exists():
            return "Python.app がないため飛ばしました" if MACOS else None
        from importlib import import_module

        macos: Any = import_module("runtime.platform.macos")
        mark = self.root / "opened"
        try:
            self.run(f'open -g -n -a "{app}" --args "{Path(__file__).resolve()}" probe opened "{mark}" && {self.me} probe await "{mark}"')
            pid = int(mark.read_text())
            shown = "印 あり" if macos.processes.variable(pid, macos.MARK) else "印 なし"
            time.sleep(1)
            expect(macos.processes.find(pid) is not None, True)
            return shown
        finally:
            Path(f"{mark}.stop").write_text("")

    def leftover(self) -> None:
        mark = self.root / "left"
        expect(self.run(f'{self.me} probe tree "{mark}" once')["returncode"], 0)
        self.still(mark)

    def kept(self) -> None:
        """統括以外の会話のコマンドと、セッションを分けた処理からは、再起動も停止もできない。"""
        before = self.api("GET", "/status")[1]
        for command in ("restart", "stop"):
            line = f'{self.runtime} {command}'
            found = self.run(line)
            expect((found["returncode"], found["output"]), (1, f"{RESERVED}\n"))
            if not WINDOWS and not MACOS:  # macOS では、統括のコマンドまでたどれる。
                found = self.run(f"setsid --wait {line}", by=self.front)
                expect((found["returncode"], "確かめられない" in found["output"]), (1, True))
            expect(self.run(f'{self.runtime} status')["returncode"], 0)
        now = self.api("GET", "/status")[1]
        expect((now["instance"], now["restarting"]), (before["instance"], False))

    def managed(self) -> str | None:
        """管理コマンドを、別のフォルダから入口のスクリプトで呼ぶ。常駐は登録しない。"""
        if WINDOWS and not PY:
            return "py がないため飛ばしました"
        entry = self.code / "sagisysctl" / ("sagisysctl.cmd" if WINDOWS else "sagisysctl")

        def ask(*args: str) -> tuple[int, str]:
            done = subprocess.run([str(entry), *args], cwd=self.root, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, timeout=120)
            return done.returncode, done.stdout.decode("utf-8", "replace")
        code, text = ask()
        expect((code, "ランタイム: 動いている" in text, "登録がありません" in text), (1, True, True))
        expect(ask("reload")[0], 0)
        expect((ask("start")[0], ask("github", "auth")[0], ask("nothing")[0]), (1, 1, 2))
        found = self.run(f'{platform.CALL}"{entry}" install', by=self.front)
        expect((found["returncode"], "会話からは操作できません" in found["output"]), (1, True))
        return None

    def codes(self) -> None:
        """env の Python を使う管理コマンドが、どのシェルから呼んでも、終了コードをそのまま返す。"""
        entry = self.code / "sagisysctl" / ("sagisysctl.cmd" if WINDOWS else "sagisysctl")
        for operation, code in ("help", 0), ("start", 1), ("nothing", 2):  # start は、登録がないので失敗する。
            ways: dict[str, str | list[str]] = {"直接": [str(entry), operation]}
            if WINDOWS:
                ways["cmd"] = f'cmd /d /s /c ""{entry}" {operation}"'
                ways["PowerShell 5.1"] = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", f"& '{entry}' {operation}; exit $LASTEXITCODE"]
            else:
                ways["sh"] = ["sh", "-c", f"'{entry}' {operation}"]
            for way, line in ways.items():
                done = subprocess.run(line, cwd=self.root, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
                expect((operation, way, done.returncode), (operation, way, code))
                if operation == "start":
                    expect("登録がありません" in done.stderr.decode("utf-8", "replace"), True)  # env の Python で動いた。
            expect((operation, "会話", self.run(f'{platform.CALL}"{entry}" {operation}')["returncode"]), (operation, "会話", code))

    def helper(self) -> str | None:
        """偽の token を置き、gh のない PATH でも、git が作業コピーの中と外でそれだけを受け取る。ユーザーの認証と常駐には触れない。"""
        git = which("git")
        assert git
        project, token = self.root / "認証 repo", f"github_pat_{'x' * 30}"
        subprocess.run([git, "init", "-q", str(project)], check=True, capture_output=True)
        projects = self.place.config / "projects.toml"
        saved = projects.read_text(encoding="utf-8")
        projects.write_text(f"[projects.h]\npath = '{project}'\ndescription = 'x'\nguide = 'x'\n", encoding="utf-8")
        try:
            store = f"from sagisysctl.shared import github; github.store('x', 1, '{token}'); print(github.seal(), github.seal())"
            done = subprocess.run([sys.executable, "-c", store], cwd=self.code, env=self.env, capture_output=True, timeout=120)
            expect((done.returncode, done.stdout.decode().strip()), (0, "['h'] []"))
            done = subprocess.run([sys.executable, str(self.code / "sagisysctl/main.py"), "github", "auth"], env=self.env, capture_output=True, timeout=120)
            expect((done.returncode, done.stderr.decode("utf-8", "replace")), (0, ""))
        finally:
            projects.write_text(saved, encoding="utf-8")
        env = {name: value for name, value in self.env.items() if "ASKPASS" not in name.upper() and name.upper() != "PATH"}
        env |= {"PATH": AWAY, "GIT_TERMINAL_PROMPT": "0", "GH_NO_UPDATE_NOTIFIER": "1"}
        for place, extra in (project, dict[str, str]()), (self.data, {"GIT_CONFIG_GLOBAL": str(self.place.secrets / "gh/gitconfig")}):
            done = subprocess.run([git, "-C", str(place), "credential", "fill"], input=b"protocol=https\nhost=github.com\n\n",
                                  env=env | extra, capture_output=True, timeout=60)
            expect((place.name, f"password={token}" in done.stdout.decode("utf-8", "replace").split()), (place.name, True))
        return "gh も PATH にあります" if which("gh", path=AWAY) else None

    def equipped(self) -> str:
        """会話のコマンドで env の道具が先に見つかり、動く。"""
        shown = list[str]()
        for name, program in tools.PROGRAMS.items():
            if name == "node" or name == "powershell" and not WINDOWS:  # node は PATH に置かない。
                continue
            find = f"(Get-Command {program}).Source" if WINDOWS else f"command -v {program}"
            found = self.run(f"{find}\n{program} --version")
            where, version = found["output"].splitlines()[:2]
            expect((program, found["returncode"], Path(where).is_relative_to(self.place.env)), (program, 0, True))
            shown.append(version)
        return " / ".join(shown)

    def chat(self) -> None:
        """端末のチャットの接続と、パッケージがあること。画面は出さない。"""
        expect(self.main("cui"), (1, "鷺沢システム: cui は端末で実行してください"))

        async def read() -> tuple[str, int]:
            client = Client(self.place.api)
            async for event in client.events(0):
                return str((await client.get("/status"))["instance"]), int(event["id"])
            raise AssertionError("イベントが届きません")
        expect(asyncio.run(read()), (self.api("GET", "/status")[1]["instance"], 1))

    def reload(self) -> None:
        expect(self.main("reload")[0], 0)
        found = self.run(self.runtime + " reload")
        expect((found["returncode"], found["output"]), (1, f"{RESERVED}\n"))

    def launcher(self) -> str | None:
        """install manager の py は入れ物の外で動く。会話のコマンドからは断り、ユーザーの端末からは通す。"""
        if not PY:
            return "py がないため飛ばしました"
        reload = f'{" ".join(PY)} "{self.code / "runtime/main.py"}" reload'
        for command in (reload, f"Remove-Item Env:SAGISAWA_SYSTEM_WITHIN; {reload}"):  # 後のほうは、親をたどって見分ける。
            found = self.run(command)
            expect((found["returncode"], found["output"]), (1, f"{RESERVED}\n"))
        expect(subprocess.run([*PY, str(self.code / "runtime/main.py"), "reload"], capture_output=True, timeout=60).returncode, 0)
        return None

    def stream(self) -> None:
        """イベントの配信は、要求の処理が終わった後も同じ接続で続く。"""
        with platform.connect(self.data / "runtime/api.sock", 10) as client:
            client.sendall(b"GET /api/v1/events/stream?after=0 HTTP/1.0\r\n\r\n")
            found = b""

            def more(mark: bytes) -> None:
                nonlocal found
                while mark not in found:
                    data = client.recv(65536)
                    expect(bool(data), True)
                    found += data
            more(b"data: ")
            self.api("GET", "/health")
            more(b"keep-alive")

    def worktree(self) -> None:
        def git(*args: str, cwd: Path = self.root) -> None:
            subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.com", *args], cwd=cwd, check=True,
                           capture_output=True)
        origin = self.root / "origin"
        git("init", "-q", "-b", "main", str(origin))
        (origin / ".gitignore").write_text(".claude/worktrees/\n")
        git("add", ".", cwd=origin)
        git("commit", "-qm", "x", cwd=origin)
        git("clone", "-q", str(origin), str(self.project))
        (self.root / "config/projects.toml").write_text(
            f"[projects.p]\npath = '{self.project}'\ndescription = 'x'\nguide = 'x'\n", encoding="utf-8")
        expect(self.ask("POST", "/tasks", {"request": "x", "supervisor_id": "SV1"})[0], 0)
        work = {"places": [{"project": "p", "paths": []}], "after_task_ids": [], "branch": "T1-x"}
        expect(self.ask("PUT", "/tasks/T1/work", work)[0], 0)
        expect(self.ask("POST", "/tasks/T1/start", {})[0], 0)
        tree = self.project / ".claude/worktrees/T1-x"

        def settled() -> bool:
            return not self.api("GET", "/jobs")[1]["items"]
        wait(settled)
        expect((tree / ".gitignore").exists(), True)
        tmp = self.data / "tmp/T1"
        tmp.mkdir(parents=True, exist_ok=True)
        (tmp / "読み取り専用").write_text("x")
        (tmp / "読み取り専用").chmod(0o400)
        busy = self.run(f'{self.me} probe busy "{tree}"', background=True, by="SV1")["number"]
        time.sleep(1)
        expect(self.ask("POST", "/tasks/T1/cancel", {})[0], 0)
        code, answer = self.ask("POST", "/tasks/T1/cleanup", {"discard_ignored": False})
        expect((code, "使用中" in str(answer)), (22, True))
        expect(self.ask("POST", f"/jobs/{busy}/stop", {}, by="SV1")[1]["returncode"], -9)
        expect(self.ask("POST", "/tasks/T1/cleanup", {"discard_ignored": False})[0], 0)
        wait(lambda: not tree.exists() and not tmp.exists())

    def pid(self) -> int:
        found = re.search(r"PID (\d+)", self.main("status")[1])
        assert found
        return int(found[1])

    def restart(self) -> None:
        assert self.server is not None
        mark = self.root / "again"
        number = self.run(f'{self.me} probe tree "{mark}"', background=True)["number"]
        wait(lambda: grown(mark))
        before = self.api("GET", "/status")[1]["instance"]
        expect(self.main("restart"), (0, "再起動を予約しました"))
        wait(lambda: self.api("GET", "/status")[1]["instance"] != before)
        expect(self.server.poll(), None)
        self.still(mark)
        job = self.api("GET", f"/jobs/{number}")[1]
        expect((job["state"], job["stopped_by"], job["returncode"]), ("finished", "restart", -9))
        expect(self.run("echo again")["output"], "again\n")
        before = self.api("GET", "/status")[1]["instance"]  # 統括のコマンドからも予約できる。
        call = "shell", dict(command=self.runtime + " restart", description="確認", cwd=".", background=False)
        expect(self.api("POST", f"/conversations/{self.front}/messages", {"text": "CALLS " + json.dumps([call])})[0], 202)
        wait(lambda: self.api("GET", "/status")[1]["instance"] != before)
        wait(lambda: self.api("GET", "/supervisor")[1]["front_running"])
        before = self.api("GET", "/status")[1]["instance"]
        expect(self.ask("POST", "/restart"), (0, {"restarting": True}))  # 再起動の前に応答が届く。
        wait(lambda: self.api("GET", "/status")[1]["instance"] != before)
        wait(lambda: self.api("GET", "/supervisor")[1]["front_running"])

    def crash(self) -> None:
        assert self.server is not None
        mark = self.root / "crash"
        number = self.run(f'{self.me} probe tree "{mark}"', background=True)["number"]
        wait(lambda: grown(mark))
        self.server.kill()
        self.server.wait(10)
        self.launch()
        self.still(mark)  # 入れ物の中は同時に終わり、外に出たものは次の起動で止まる。
        expect(self.api("GET", f"/jobs/{number}")[1]["state"], "unknown")
        expect(self.run("echo back")["output"], "back\n")

    def interrupt(self) -> None:
        if WINDOWS:  # Ctrl+C は同じ端末のすべてに届く。この道具と呼び出し側を巻き込まないように、別の端末で動かす。
            expect(self.main("stop"), (0, "ランタイムを停止します"))
            self.ended()
            self.launch(typed=True)
        assert self.server is not None
        number = self.run(f'{self.me} probe tree "{self.root / "int"}"', background=True)["number"]
        wait(lambda: grown(self.root / "int"))
        if WINDOWS:  # 端末で押したときと同じく、python.exe・見張り役・ランタイムのすべてに届く。
            python, extra = tools.direct()  # python.exe を挟むと、本体に新しい端末が付き、相手の端末に加われない（3.14.12 まで）。
            done = subprocess.run([python, __file__, "probe", "press", str(self.server.pid)], env={**self.env, **extra}, timeout=30,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=0x8)  # DETACHED_PROCESS
            expect(("Ctrl+C を送る", done.returncode, done.stdout.decode("utf-8", "replace")[-200:]), ("Ctrl+C を送る", 0, ""))
        else:
            os.kill(self.server.pid, signal.SIGINT)
        code = self.server.wait(30)
        left = sorted(p.name for p in (self.data / "runtime").glob("*.sock"))
        self.still(self.root / "int")
        self.launch()
        job = self.api("GET", f"/jobs/{number}")[1]  # 後始末を終えずに終わると、次の起動で unknown になる。
        expect({"終了コード": code, "残ったソケット": left, "止めたコマンドの記録": (job["state"], job["returncode"])},
               {"終了コード": 0, "残ったソケット": [], "止めたコマンドの記録": ("finished", -9)})

    def logoff(self) -> None:
        if not WINDOWS:
            return
        import ctypes

        user, wanted, found = getattr(ctypes, "windll").user32, self.pid(), list[int]()

        def visit(window: int, _: int) -> bool:
            name, owner = ctypes.create_unicode_buffer(64), ctypes.c_ulong()
            user.GetClassNameW(ctypes.c_void_p(window), name, 64)
            user.GetWindowThreadProcessId(ctypes.c_void_p(window), ctypes.byref(owner))
            if name.value == "SagisawaSystemRuntime" and owner.value == wanted:
                found.append(window)
            return True
        user.EnumWindows(getattr(ctypes, "WINFUNCTYPE")(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(visit), None)
        expect((wanted > 0, len(found)), (True, 1))
        expect(user.SendMessageW(ctypes.c_void_p(found[0]), 0x11, 0, 0), 1)
        user.PostMessageW(ctypes.c_void_p(found[0]), 0x16, 1, 0)
        self.ended()
        self.launch()

    def stop(self) -> None:
        number = self.run(f'{self.me} probe beat "{self.root / "stop"}"', background=True)["number"]
        expect(self.main("stop"), (1, "実行中のコマンドがあるため、停止していません"))
        self.ask("POST", f"/jobs/{number}/stop", {}, by="C1")
        expect(self.main("stop"), (0, "ランタイムを停止します"))
        self.ended()
        expect(self.main("status"), (1, "鷺沢システム: ランタイムは起動していません"))

    def begin(self) -> None:
        expect(self.api("POST", "/conversations", {"role": "chat", "provider": "claude"})[0], 201)
        expect(self.talk("C1", text="こんにちは"), "OK")

    def japanese(self) -> None:
        self.launch()
        self.pid()
        expect(self.main("stop")[0], 0)
        self.ended()

    def twice(self) -> None:
        self.pid()
        args, env = self.program
        done = subprocess.run(args, env=env, capture_output=True, timeout=60)
        expect((done.returncode, "すでに起動しています".encode() in done.stderr
                or "すでに起動しています".encode("cp932") in done.stderr), (1, True))

    def keys(self, one: "Check", two: "Check") -> None:
        """共有鍵の操作はユーザーだけで、統括のコマンドも断る。値は出さない。"""
        ours, theirs = (check.root / "secrets/link/x.key" for check in (one, two))
        expect(one.main("link", "init")[0], 0)
        key = ours.read_bytes()
        expect((two.main("link", "join", stdin=b"x")[0], theirs.exists()), (1, False))
        expect((two.main("link", "join", stdin=key)[0], theirs.read_bytes().split()), (0, key.split()))
        for check in one, two:
            code, text = check.main("link", "check", "--wait")
            expect((code, "NG" in text), (0, False))
        expect(one.main("link", "init")[0], 0)
        unset = f"Remove-Item Env:{ADDRESS}; " if WINDOWS else f"unset {ADDRESS}; "
        for line in ("init", "join", "renew"):
            for command in (f"{one.runtime} link {line}", f"{unset}{one.runtime} link {line}"):  # 後のほうは、ランタイムが接続元から見分ける。
                found = one.run(command, by=one.front)
                expect((found["returncode"], PERSONAL in found["output"]), (1, True))
        expect(ours.read_bytes(), key)
        expect([one.run(f"{one.runtime} link {line}", by=one.front)["returncode"] for line in ("status", "check")], [0, 0])
        code, text = one.main("link", "renew")
        fresh = ours.read_bytes()
        expect((code, fresh != key, fresh.decode().strip() in text), (0, True, False))
        expect(two.main("link", "join", stdin=fresh)[0], 0)
        expect(two.main("link", "check", "--wait")[0], 0)

    def guarded(self) -> str:
        """閲覧の迂回・除外・設定の誤りのテスト。偽の秘密と一時フォルダだけを使う。Windows だけの項目も、ここで動く。"""
        done = subprocess.run([sys.executable, "-m", "unittest", "test.BrowseTest", "test.HostTest.test_browse"], cwd=CODE, capture_output=True, env=self.env, timeout=240)
        shown = done.stderr.decode("utf-8", "replace")
        if done.returncode:
            raise AssertionError(" / ".join(re.findall(r"^(?:FAIL|ERROR): .*|^\w*Error: .*", shown, re.M)[:6]) or shown[-300:])
        return " ".join(re.findall(r"^Ran \d+ tests", shown, re.M))

    def spellings(self) -> str | None:
        """大文字・小文字と、濁点の形（NFC・NFD）が違う書き方で、除外と登録の制限をすり抜けない。"""
        if not MACOS:
            return None
        if not Path(str(self.data).upper()).exists():
            return "大文字・小文字を区別するボリュームのため飛ばしました"
        place, (joined, split) = self.root / "Spell", ("\u304c", "\u304b\u3099")
        for folder in ("Closed", f"{split}1", f"{joined}2", "Open", f"{split}3"):
            (place / folder).mkdir(parents=True)
            (place / folder / "x").write_text("FAKE" if folder not in ("Open", f"{split}3") else "見える")
        (place / ".env").write_text("FAKE")
        spelled = self.beside("spelled", f"[files]\ns = '{str(place).lower()}'\nh = '{str(Path.home()).upper()}'\n"
                                         f"[files_policy]\nexclude = ['s:/closed', 's:/{joined}1', 's:/{split}2']\n")

        def ask(operation: str, path: str) -> Any:
            try:
                return browse.answer(operation, f"path={quote(path, safe='/:')}", spelled, visiting=False)
            except browse.Refused as error:
                return error.code
        roots = browse.answer("roots", "", spelled, visiting=False)["items"]
        assert isinstance(roots, list)
        expect([(root["name"], root["failure"] is None) for root in roots], [("sagisawa-system", True), ("s", True), ("h", False)])
        for name in ("closed", "Closed", "CLOSED", f"{joined}1", f"{split}1", f"{joined}2", f"{split}2", ".ENV", ".env"):
            expect((name, ask("stat", f"s:/{name}")["closed_reason"], ask("list", f"s:/{name}"), ask("read", f"s:/{name}")), (name, "protected", 403, 403))
            expect((name, [ask(operation, f"s:/{name}/{file}") for operation in ("list", "stat", "read") for file in ("x", "none")]), (name, [403] * 6))
        expect(sorted(item["closed_reason"] or "" for item in ask("list", "s:/")["items"]), ["", "", *["protected"] * 4])
        for name in ("Open", "OPEN", f"{joined}3", f"{split}3"):
            expect((name, ask("read", f"s:/{name}/x")["data"]), (name, "見える"))
        return None

    def beside(self, name: str, settings: str) -> Environment:
        """設定だけを変えて閲覧を試す、別の環境。"""
        place = Environment(self.root / name)
        for folder in (place.config, place.data, place.secrets):
            folder.mkdir(parents=True)
        place.settings.write_text(settings, encoding="utf-8")
        return place

    def shared(self) -> str:
        """休まず読み続けている間も、ほかのプロセスの書き込み・差し替え・削除と Git の操作が、やり直せば通る。

        Windows では、中を読んでいる一瞬は、フォルダの名前の変更やファイルの置き換えが断られることがある。やり直した数も示す。
        """
        place = self.root / "copy"
        place.mkdir()

        def git(*args: str) -> None:
            done = subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.com", "-c", "commit.gpgsign=false", *args], cwd=place,
                                  capture_output=True, timeout=60)
            if done.returncode:
                raise AssertionError(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace')}")

        reading = self.beside("reading", f"[files]\ncopy = '{place}'\n[files_policy]\nexclude = []\n")
        git("init", "-q")
        stop, found, again = Event(), [0], dict[str, int]()

        def insist(kind: str, change: Callable[[], object]) -> None:
            end = time.monotonic() + 5
            while True:
                try:
                    change()
                    return
                except (PermissionError, AssertionError):  # AssertionError は git の失敗
                    if time.monotonic() > end:
                        raise
                again[kind] = again.get(kind, 0) + 1
                time.sleep(0.01)

        def read() -> None:
            while not stop.is_set():
                for operation, path in (("read", "a.txt"), ("read", ".git/HEAD"), ("read", ".git/index"), ("list", ".git"), ("list", "sub"), ("read", "sub/b.txt")):
                    try:
                        browse.answer(operation, f"path=copy:/{path}", reading, visiting=False)
                        found[0] += 1
                    except browse.Refused:
                        pass  # 差し替えの途中は、断られてよい。

        with ThreadPoolExecutor(2) as pool:
            readers = [pool.submit(read) for _ in range(2)]
            try:
                for number in range(30):
                    insist("書き込み", lambda: (place / "sub").mkdir(exist_ok=True))
                    insist("書き込み", lambda: (place / "sub/b.txt").write_text(str(number)))
                    (place / "new").write_text(str(number) * 100_000)
                    insist("差し替え", lambda: os.replace(place / "new", place / "a.txt"))
                    insist("Git", lambda: git("add", "-A"))
                    insist("Git", lambda: git("commit", "-q", "--allow-empty", "-m", "x"))
                    insist("Git", lambda: git("checkout", "-q", "-B", f"b{number % 2}", "HEAD~1" if number else "HEAD"))
                    insist("フォルダの改名", lambda: (place / "sub").rename(place / "moved"))
                    insist("削除", lambda: rmtree(place / "moved"))
            finally:
                stop.set()
            for reader in readers:
                reader.result()
        expect(found[0] > 0, True)
        return f"書き換え 30 回の間に {found[0]} 回読みました。やり直し: " + ("・".join(f"{kind} {count} 回" for kind, count in again.items()) or "なし")

    def share(self) -> None:
        """閲覧に登録するフォルダと、登録の外へのリンク、保存先の中の会話と添付、偽の秘密。"""
        place = self.root / "shared"
        for path, data in {"空白 と&記号/日本語 #1.txt": "中身".encode(), "secrets/k": b"FAKE", "closed/x": b"FAKE", "sub/.env": b"FAKE",
                           "big.txt": "行\n".encode() * 400_000, "raw.bin": bytes(range(256)) * 5000,
                           "../outside/a.txt": b"a", "../outside/.env": b"FAKE", "../outside/.ssh/k": b"FAKE",
                           "../data/conversations/claude/s.jsonl": b"a", "../data/workspaces/chats/C99/files/up.txt": b"a",
                           "../data/conversations/codex/auth.json": b"FAKE", "../data/conversations/claude/sessions/1.key": b"FAKE",
                           "../data/workspaces/chats/C99/files/.env": b"FAKE"}.items():
            (place / path).parent.mkdir(parents=True, exist_ok=True)
            (place / path).write_bytes(data)
        for name, to in {"linked": self.root / "outside", "shut": self.root / "outside/.ssh", "back": place, "kit": self.place.env / "venv", "records": self.data}.items():
            platform.link_folder(place / name, to)
        with self.config.open("a", encoding="utf-8") as file:
            file.write(f"[files]\nshared = '{place}'\ndata = '{self.data}'\n")

    def browsed(self, check: "Check", other: "Check", name: str) -> None:
        """会話のコマンドとユーザーから、手元と相手の登録したフォルダを読む。保存した設定は、次の要求から効く。"""
        def get(operation: str, path: str = "", **options: object) -> tuple[int, Any]:
            query = "".join(f"&{key}={quote(str(value))}" for key, value in {**({"path": path} if path else {}), **options}.items())
            return check.api("GET", f"/files/{operation}?host={name}{query}")

        def shut(path: str) -> None:
            """あることは分かり、中身は見られない。中の名前は、あってもなくても同じに断る。"""
            expect((path, get("stat", path)[1].get("closed_reason")), (path, "protected"))
            refused = 403, {"error": "保護しているため、中身は見られません", "closed_reason": "protected"}
            for operation, inner in (("list", ""), ("read", ""), *((each, name) for each in ("list", "stat", "read") for name in ("/k", "/none"))):
                expect((path, operation, inner, get(operation, path + inner)), (path, operation, inner, refused))

        policy = '[files_policy]\nexclude = ["shared:/closed"]\n'
        saved = other.config.read_text(encoding="utf-8")
        expect(("exclude" in (get("roots")[1]["failure"] or ""), get("list", "shared:/")[0]), (True, 503))  # 除外を書くまでは、何も見せない。
        other.config.write_text(saved + policy, encoding="utf-8")
        expect(get("roots"), (200, {"failure": None, "items": [{"name": each, "failure": None} for each in ("sagisawa-system", "shared", "data")]}))
        expect([item["name"] for item in get("list", "shared:/")[1]["items"]], [
            "closed", "kit", "linked", "records", "secrets", "sub", "空白 と&記号", "back", "big.txt", "raw.bin", "shut"])
        expect([get("stat", f"shared:/{path}")[1]["closed_reason"] for path in ("linked", "kit", "records", "back", "shut")], [None, None, None, "link", "protected"])
        expect(get("read", "shared:/linked/a.txt")[1]["data"], "a")
        expect([(item["name"], item["closed_reason"]) for item in get("list", "sagisawa-system:/")[1]["items"] if item["name"] == "secrets"], [("secrets", "protected")])
        for path in ("sagisawa-system:/env/venv", "shared:/kit"):
            expect((path, "home" in get("read", f"{path}/pyvenv.cfg")[1]["data"]), (path, True))
        for top in ("sagisawa-system:/data", "data:", "shared:/records"):  # 直接でも、別の登録やリンクを経由しても、同じに見える。
            expect((top, [get("list", f"{top}/{path}")[0] for path in ("runtime", "runtime/outputs", "conversations", "workspaces/chats/C99/files")]), (top, [200] * 4))
            for path in ("conversations/claude/s.jsonl", "workspaces/chats/C99/files/up.txt"):
                expect((top, path, get("stat", f"{top}/{path}")[1]["closed_reason"], get("read", f"{top}/{path}")[1]["data"]), (top, path, None, "a"))
            for path in ("runtime/state.sqlite3", "conversations/codex/auth.json", "conversations/claude/sessions/1.key", "workspaces/chats/C99/files/.env"):
                shut(f"{top}/{path}")
            code, found = get("read", f"{top}/runtime/api.sock")
            expect((top, code, found["closed_reason"] in ("special", "link")), (top, 403, True))  # Windows のソケットは再解析ポイント
            expect((top, {item["closed_reason"] for item in get("list", f"{top}/runtime")[1]["items"] if "sqlite3" in item["name"]}), (top, {"protected"}))
        for path in ("shared:/secrets", "shared:/closed", "shared:/sub/.env", "shared:/linked/.env", "shared:/linked/.ssh", "shared:/shut", "sagisawa-system:/secrets"):
            shut(path)
        expect([get(operation, "shared:/none") for operation in ("list", "stat", "read")], [(404, {"error": "見つかりません"})] * 3)
        japanese = quote("shared:/空白 と&記号/日本語 #1.txt", safe="/:")
        for by in "C1", check.front:
            code, found = check.ask("GET", f"/files/read?host={name}&path={japanese}", by=by)
            expect((code, found["data"]), (0, "中身"))
        expect(check.ask("GET", f"/files/list?path=shared:/空白%20と%26記号&host={name}", by="C1")[1]["total"], 1)  # 日本語は、そのままでも読める。
        for file in ("big.txt", "raw.bin"):
            whole, at, version = b"", 0, ""
            while True:
                code, part = get("read", f"shared:/{file}", offset=at, limit=1 << 20, **({"version": version} if version else {}))
                expect(code, 200)
                whole += part["data"].encode() if part["encoding"] == "utf-8" else b64decode(part["data"])
                at, version = part["next_offset"], part["version"]
                if not part["more"]:
                    break
            expect(whole == (other.root / "shared" / file).read_bytes(), True)
        with (other.root / "shared/big.txt").open("ab") as body:
            body.write(b"+")
        code, part = get("read", "shared:/big.txt", offset=at - 1, version=get("stat", "shared:/raw.bin")[1]["version"])
        expect(code, 409)
        other.config.write_text(saved, encoding="utf-8")
        expect(get("list", "shared:/")[0], 503)
        other.config.write_text(saved + policy, encoding="utf-8")

    def operated(self, check: "Check", other: "Check", name: str) -> None:
        """ユーザーの操作は、許したものだけが、相手の起動識別子を添えたときだけ届く。会話からは書き込めない。"""
        ours, theirs = (each.api("GET", "/status")[1]["instance"] for each in (check, other))
        say, text = f"/conversations/C1/messages?host={name}", {"text": "ユーザーから"}
        before = other.api("GET", "/conversations/C1/messages")[1]["items"]
        expect(check.ask("POST", say, text, by="C1")[0], 22)
        for path, instance, code in ((say, "", 409), (say, ours, 409), (f"/restart?host={name}", theirs, 403), (f"/conversations/C1/stop?host={name}", theirs, 403),
                                     ("/conversations/C1/messages?host=none", theirs, 404), ("/conversations/C1/messages", theirs, 409)):
            found = check.operate("POST", path, text, instance)[0]
            expect((path, found), (path, code))
        expect(other.api("GET", "/conversations/C1/messages")[1]["items"], before)
        expect(check.operate("GET", f"/conversations/C1/prompt?host={name}", None, theirs)[0], 200)
        expect(other.ask("PUT", "/self/response/metadata", {"needs_user": True}, by="C1")[0], 0)
        near = check.api("GET", "/conversations/C1/messages")[1]["items"]
        expect([c["id"] for c in check.api("GET", f"/conversations?host={name}")[1]["items"] if c["needs_user"]], ["C1"])
        code, sent = check.operate("POST", say, text, theirs)
        expect((code, other.api("GET", "/conversations/C1")[1]["needs_user"]), (202, False))
        found = next(m for m in other.api("GET", "/conversations/C1/messages")[1]["items"] if m["id"] == sent["message_id"])
        expect((found["text"], found["source"], found["sender_id"]), (text["text"], "user", None))
        expect(check.api("GET", "/conversations/C1/messages")[1]["items"], near)

    def web(self, port: int, method: str, path: str, body: object = None, instance: str = "") -> tuple[int, Any]:
        """localhost の画面からの要求。"""
        name = f"localhost:{port}"
        with closing(HTTPConnection("127.0.0.1", port, timeout=60)) as connection:
            connection.request(method, f"/api{path}", None if body is None else json.dumps(body).encode(), {
                "Host": name, "Origin": f"http://{name}", "Content-Type": "application/json", **({INSTANCE_HEADER: instance} if instance else {})})
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    @contextmanager
    def serving(self) -> Iterator[Callable[..., tuple[int, Any]]]:
        """空いているポートで Web サーバーを動かす。"""
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        saved = self.config.read_text(encoding="utf-8")
        self.config.write_text(f"{saved}\n[web]\nport = {port}\n", encoding="utf-8")
        python, extra = tools.direct()
        process = subprocess.Popen([python, str(self.code / "runtime/web/server.py"), "--dist", str(self.root / "dist")],
                                   stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, env={**self.env, **extra})
        try:
            wait(lambda: self.web(port, "GET", "/health")[0] == 200)
            yield lambda *args: self.web(port, *args)
        finally:
            process.kill()
            process.wait()
            self.config.write_text(saved, encoding="utf-8")

    def served(self, web: Callable[..., tuple[int, Any]], other: "Check", name: str) -> None:
        """localhost の画面から、手元と別のホストを同じ操作で読み書きする。"""
        expect([each["name"] for each in web("GET", "/peers")[1]["items"]], [name])
        for check, base in (self, "/v1"), (other, f"/peers/{name}/v1"):
            instance = web("GET", f"{base}/status")[1]["instance"]
            expect(instance, check.api("GET", "/status")[1]["instance"])
            data = os.urandom(200_000)
            code, file = web("POST", f"{base}/conversations/C1/attachments", {"name": "図.bin", "size": len(data)}, instance)
            expect(code, 201)
            for at in range(0, len(data), 128 << 10):
                part = b64encode(data[at:at + (128 << 10)]).decode()
                expect(web("PUT", f"{base}/attachments/{file['id']}/data", {"offset": at, "data": part}, instance)[0], 200)
            code, sent = web("POST", f"{base}/conversations/C1/messages", {"text": "画面から", "file_ids": [file["id"]]}, instance)
            expect(code, 202)
            found = next(m for m in check.api("GET", "/conversations/C1/messages")[1]["items"] if m["id"] == sent["message_id"])
            expect((found["text"], found["source"], found["sender_id"]), ("画面から", "user", None))
            read = b""
            while len(read) < len(data):
                read += b64decode(web("GET", f"{base}/attachments/{file['id']}/data?offset={len(read)}", None, instance)[1]["data"])
            expect(read == data, True)
            expect(web("POST", f"{base}/conversations/C1/messages", {"text": "x"}, "0" * 32)[0], 409)

    def hosts(self) -> None:
        """link でつないだ 2 つのランタイムの、会話のコマンドからの互いの読み取りと、ユーザーによる相互の操作。"""
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        shared = "key = 'x.key'\n"
        pair = [Check(self.root / name, f"[link]\nname = '{name}'\n{text}{shared}{url}") for name, text, url in (
            ("one", f"listen = '127.0.0.1:{port}'\n[link.peers.two]\n", ""),
            ("two", "[link.peers.one]\n", f"url = 'ws://127.0.0.1:{port}/'\n"))]
        try:
            one, two = pair
            for check in pair:
                check.share()
                check.launch()
                check.begin()
            self.keys(one, two)
            for check, text in (one, "一つ目の発言"), (two, "二つ目の発言"):
                expect(check.talk("C1", text=text), "OK")
                wait(lambda: check.api("GET", "/peers")[1]["items"][0]["connected"])
            for check, other, name, text in (one, two, "two", "二つ目の発言"), (two, one, "one", "一つ目の発言"):
                def read(path: str, method: str = "GET", body: object = None) -> Any:
                    return check.ask(method, path, body, by="C1")

                code, found = read(f"/conversations/C1/messages?host={name}&message=2")
                expect((code, [(m["text"], m["source"], m["sender_id"]) for m in found["items"]]), (0, [(text, "user", None)]))
                expect(other.ask("POST", "/self/messages", {"to": "C1", "text": "進めて"})[0], 0)
                expect([(m["source"], m["sender_id"]) for m in read(f"/conversations/C1/messages?host={name}")[1]["items"]][-1], ("system", "SV1"))
                expect(read(f"/status?host={name}")[1]["instance"], other.api("GET", "/status")[1]["instance"])
                expect(sorted(read(f"/host-metrics?host={name}")[1]), ["cpu", "memory", "storage"])
                expect(read(f"/tasks?completed=false&host={name}"), (0, {"items": []}))
                expect(read(f"/tasks?host={name}&completed=true")[0], 22)  # 絞り込みも相手に届く。
                expect("登録" in read("/tasks?completed=false&host=none")[1]["error"], True)
                for path in ("/limits", "/conversations/C1/prompt", "/conversations/C1/attachments"):
                    expect((path, read(f"{path}?host={name}")), (path, (22, {"error": "別のホストからは読めない内容です"})))
                expect("書き込んで" in read(f"/self/title?host={name}", "PUT", {"title": "x"})[1]["error"], True)
                expect(other.api("GET", "/conversations/C1")[1]["title"], "こんにちは")
                self.operated(check, other, name)
                self.browsed(check, other, name)
                with check.serving() as web:
                    check.served(web, other, name)
                body = {"to": f"{name}:supervisor", "text": f"to {name}"}
                expect(read("/self/messages", "POST", body)[0], 22)
                code, sent = check.ask("POST", "/self/messages", body)
                expect((code, sent["peer"]), (0, name))
                wait(lambda: check.ask("GET", f"/peer-requests/{sent['id']}")[1]["answer"] == "OK")
                asked = next(m for m in other.api("GET", "/conversations/SV1/messages")[1]["items"] if (m.get("metadata") or {}).get("request_id") == sent["id"])
                expect((asked["text"], asked["metadata"]["kind"], asked["metadata"]["conversation_id"]), (body["text"], "peer_request", "SV1"))
                later = check.ask("POST", "/self/messages", {**body, "about_request_id": sent["id"]})[1]
                wait(lambda: check.ask("GET", f"/peer-requests/{later['id']}")[1]["answer"] == "OK")
                expect(other.api("GET", f"/peer-requests/{later['id']}")[1]["about_request_id"], sent["id"])
            with ThreadPoolExecutor(24) as pool:  # 双方から、上限の数まで同時に
                codes = [pool.submit(check.api, "GET", f"/conversations?host={name}") for _ in range(12)
                         for check, name in ((one, "two"), (two, "one"))]
                expect({code.result()[0] for code in codes}, {200})
            with one.serving() as web:
                expect(two.main("stop")[0], 0)
                two.ended()
                wait(lambda: one.api("GET", "/tasks?host=two")[0] == 503)
                away = "/peers/two/v1"  # 切れている間は、送っていないと分かる答えになる。
                expect([web("GET", f"{away}/status")[0], web("POST", f"{away}/conversations/C1/messages", {"text": "x"}, "0" * 32)[0], web("GET", "/v1/status")[0]],
                       [503, 424, 200])
            expect([one.api("GET", f"/files/roots{query}")[0] for query in ("?host=two", "")], [503, 200])
        finally:
            for check in pair:
                check.close()

    def all(self) -> None:
        try:
            self.test("起動と SQLite", self.launch)
            if self.server is None or self.server.poll() is not None:
                return
            for label, run in (
                ("status と二重起動の防止", self.twice), ("会話の起動", self.begin),
                ("接続元: ユーザーのコマンド", self.identity), ("ホストの計測", self.metrics), ("接続元: 会話のコマンドと拒否、日本語の送信", self.spoken),
                ("ランタイムの操作（runtime_api）", self.requested), ("返答が終わった後の runtime_api", self.later),
                ("接続元: 親が先に終わった子孫", self.orphan),
                ("接続元: 入れ物の外に出た子孫", self.outside), ("接続元: セッションを分けた子孫", self.detached),
                ("接続元: 孤児の手がかり", self.traces),
                ("接続元: AI の CLI 自身は断る", self.itself),
                ("ほかの OS ユーザーは断る（模擬）", self.strangers), ("書き換えられるフォルダは断る", self.exposed),
                ("文字コードと標準入力", self.encodings), ("複数行と終了コード", self.lines),
                ("失敗の終了コードと出力", self.failures), ("引数と .cmd", self.arguments), ("空白・日本語・長いパス", self.places),
                ("子孫ごと停止", self.stopping), ("停止: open で開いたアプリは止めない", self.opened), ("残した子の後始末", self.leftover), ("ファイルの受け渡し", self.files),
                ("リンクの先は渡さない", self.links), ("再読込", self.reload), ("管理コマンド", self.managed), ("管理コマンドの終了コード", self.codes), ("GitHub 認証の呼び出し", self.helper), ("実行環境: 会話のコマンドの道具", self.equipped), ("端末のチャットの接続", self.chat), ("会話からの再起動と停止は断る", self.kept),
                ("接続元: py で起動したもの", self.launcher), ("イベントの配信", self.stream), ("worktree の準備と片付け", self.worktree),
                ("再起動", self.restart), ("強制終了からの復旧", self.crash), ("Ctrl+C での終了", self.interrupt),
                ("ログオフでの終了（模擬）", self.logoff), ("停止", self.stop), ("閲覧の迂回と除外", self.guarded), ("閲覧: 大文字小文字と濁点の形", self.spellings), ("閲覧の間の書き込みと Git", self.shared),
                ("別のホストとの鍵・読み取り・閲覧・ユーザーの操作", self.hosts),
            ):
                if run == self.begin or chosen(label):
                    self.test(label, run)
        finally:
            self.close()


class Resident(Check):
    """常駐と同じ形。ランタイムだけの coalition で動き、確認する側はその外にいるので、ユーザーとの見分けを差し替えずに確かめる。"""

    def _start(self, typed: bool) -> Job:
        if isinstance(self.server, Job):
            self.server.again()
            return self.server
        args, env = self.program
        return Job(self.root, args, env)

    def sleeper(self) -> int:
        """親を失った OS のプログラムを残し、その PID を返す。"""
        mark = self.root / f"sleeper-{time.monotonic_ns()}"
        self.run(f'{self.me} probe stay "{mark}" /bin/sleep 60 && {self.me} probe await "{mark}"')
        return int(mark.read_text())

    def alive(self, pid: int) -> bool:
        from importlib import import_module

        macos: Any = import_module("runtime.platform.macos")
        return macos.processes.find(pid) is not None

    def swept(self, pid: int, before: bool) -> str:
        """残っていたものが止まったか。先に止まっていたら、ここで止まることは確かめられていないので、そう表示する。"""
        expect(("/bin/sleep の孤児が残っている", self.alive(pid)), ("/bin/sleep の孤児が残っている", False))
        return "OS のプログラムの孤児: " + ("直前まで残っていて、ここで止まった" if before else "先に止まっていた（ここで止まることは未確認）")

    def told(self) -> None:
        """host を付けた書き込みは、ユーザーの端末からは通り、会話のコマンドと、そこから分かれて親を失った処理からは断る。"""
        self.identity()
        instance = self.api("GET", "/status")[1]["instance"]
        say = "/conversations/C1/messages?host=me"
        expect(self.operate("POST", say, {"text": "x"}, instance)[0], 202)
        before = len(self.api("GET", "/conversations/C1/messages")[1]["items"])
        for how in "wait", "leave", "bare":
            mark = self.root / f"told-{how}"
            found = self.run(f'{self.me} probe apart {how} tell "{mark}" "{say}" {instance} && {self.me} probe await "{mark}"', by="SV1")
            expect((how, json.loads(found["output"])), (how, 403))
        expect(len(self.api("GET", "/conversations/C1/messages")[1]["items"]), before)
        expect(self.talk("C1", text="ユーザー"), "OK")

    def left(self) -> str:
        """強制終了の後に残った子孫を、どのコマンドのものか分からないものも含め、次の起動で止める。"""
        assert isinstance(self.server, Job)
        mark = self.root / "left"
        self.run(f'{self.me} probe tree "{mark}"', background=True)
        self.run(f'{self.me} probe apart bare beat "{mark}b" && {self.me} probe await "{mark}b"')
        wait(lambda: grown(mark))
        sleeper = self.sleeper()
        before = self.alive(sleeper)
        self.server.kill()
        self.server.wait()
        self.launch()
        self.still(mark)
        expect(self.main("status")[0], 0)
        return self.swept(sleeper, before)

    def finish(self) -> str:
        mark = self.root / "end"
        self.run(f'{self.me} probe apart bare beat "{mark}" && {self.me} probe await "{mark}"')
        sleeper = self.sleeper()
        before = self.alive(sleeper)
        expect(self.main("stop"), (0, "ランタイムを停止します"))
        self.ended()
        self.still(mark)
        return self.swept(sleeper, before)

    def all(self) -> None:
        try:
            self.test("常駐の形: 起動", self.launch)
            if self.server is None or self.server.poll() is not None:
                return
            for label, run in (
                ("常駐の形: 会話の起動", self.begin), ("常駐の形: ユーザーと会話のコマンドの見分け", self.told),
                ("常駐の形: セッションを分けた子孫", self.detached), ("常駐の形: AI の CLI 自身は断る", self.itself),
                ("常駐の形: 強制終了からの復旧", self.left), ("常駐の形: 再起動", self.restart), ("常駐の形: 停止", self.finish),
            ):
                if run == self.begin or chosen(label):
                    self.test(label, run)
        finally:
            self.close()


class Entry(Check):
    """本物の常駐の入口（service.py）。登録はせず、AI の CLI のない PATH で動かすので、統括は始まらない。"""

    @property
    def program(self) -> tuple[list[str], dict[str, str]]:
        service = self.data / "service"
        service.mkdir(exist_ok=True)
        (service / "state.json").write_text(json.dumps({"environment": {"PATH": AWAY, "LANG": "C.UTF-8"}}))
        given = {**self.env, "PATH": AWAY}
        if WINDOWS:
            # 入口は、見えない端末につないで Ctrl+C を送る。端末を持たない pythonw でないと、つなげない。
            return [str(Path(sys.executable).with_name("pythonw.exe")), str(self.code / "sagisysctl/setup/check.py"), "probe", "resident"], given
        return [sys.executable, "-B", str(self.code / "sagisysctl/shared/service.py")], given

    def said(self) -> str:
        """常駐の入口は、Windows ではログのファイルに書く。"""
        path = self.data / "service/logs/service.log" if WINDOWS else self.root / "log"
        return path.read_text(encoding="utf-8", errors="replace")

    def stand(self) -> str:
        done = subprocess.run([sys.executable, "-c", "from sagisysctl.shared import github; print(github.prepare(), github.prepare())"],
                              cwd=self.code, env=self.env, capture_output=True, timeout=60)
        expect((done.returncode, done.stdout.decode().split()), (0, ["True", "False"]))
        self.launch()
        before = self.api("GET", "/status")[1]["instance"]
        if WINDOWS or MACOS:  # Linux では、確認する側が常駐の外（別の cgroup）にいないので、ユーザーとみなされない。
            expect(self.main("restart"), (0, "再起動を予約しました"))
            wait(lambda: self.api("GET", "/status")[1]["instance"] not in ("", before))
        assert self.server is not None
        if WINDOWS:
            (self.data / "service/stopped").touch()
        else:
            os.kill(self.server.pid, signal.SIGINT)
        self.ended()
        expect("強制終了" in self.said(), False)
        return "起動・再起動・停止" if WINDOWS or MACOS else "起動・停止"

    def personal(self) -> str:
        """未登録の設定では、gh が OS の保管場所にあるユーザーの token を使わず、git にも作業コピーのユーザーの設定が効かない。値は出さない。"""
        shown = subprocess.run([sys.executable, "-c", "import json; from sagisysctl.shared import common; print(json.dumps(common.environment()))"],
                               cwd=self.code, env=self.env, capture_output=True, timeout=60, check=True)
        env, project = json.loads(shown.stdout), self.root / "repo"

        def git(*args: str, stdin: bytes = b"") -> tuple[int, str]:
            done = subprocess.run(["git", *args], input=stdin, env=env, capture_output=True, timeout=60)
            return done.returncode, done.stdout.decode("utf-8", "replace")

        gh = str(self.place.env / "gh" / supplies.TOOLS["gh"].version / tools.file("gh"))
        token = subprocess.run([gh, "auth", "token"], env=env, capture_output=True, timeout=60).stdout.decode().strip()
        expect(token == "unregistered", True)
        git("init", "-q", str(project))
        git("-C", str(project), "config", "credential.helper", "!echo username=x; echo password=PERSONAL")
        code, answer = git("-C", str(project), "credential", "fill", stdin=b"protocol=https\nhost=github.com\n\n")
        expect((code != 0, "password" in answer), (True, False))
        expect(git("-C", str(project), "commit", "-q", "--allow-empty", "-m", "x")[0], 0)
        return git("-C", str(project), "log", "--format=%ae")[1].strip()

    def all(self) -> None:
        try:
            for label, run in ("常駐の入口: 起動・再起動・停止", self.stand), ("常駐の入口: 未登録ならユーザーの GitHub 認証を使わない", self.personal):
                if chosen(label):
                    self.test(label, run)
        finally:
            self.close()


class Supplies(Check):
    """env の作成・修復・更新・失敗。自分の env だけを書き換える。"""

    def __init__(self, root: Path) -> None:
        self.root, self.place, self.failed = root, Environment(root), 0
        self.code = root / "code"
        duplicate(self.code)

    def install(self, code: int, wanted: str, changes: dict[str, tuple[str, str, str, str]] = {}, *, running: str = "", offline: bool = False) -> str:
        """offline なら、つなごうとすれば失敗するようにする。"""
        dead = dict.fromkeys(("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"), "http://127.0.0.1:9") if offline else {}
        done = subprocess.run([sys.executable, str(self.code / "sagisysctl/setup/check.py"), "probe", "install", json.dumps(changes), running],
                              env=self.env | dead, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
        shown = done.stdout.decode("utf-8", "replace")
        expect((done.returncode, wanted if wanted in shown and done.returncode == code else shown[-300:]), (code, wanted))
        return shown

    @property
    def listed(self) -> dict[str, dict[str, str]]:
        found = json.loads((self.place.env / "installed.json").read_text(encoding="utf-8"))
        assert isinstance(found, dict)
        return found

    def tool(self, name: str) -> Path:
        return self.place.env / name / self.listed[name]["version"] / tools.file(name)

    @property
    def python(self) -> Path:
        return self.place.env / tools.PYTHON.relative_to(tools.ENV)

    def works(self) -> None:
        """今の一覧にあるものが、すべて動く。"""
        for name in self.listed:
            args = [str(self.python), "-B", "-c", "import prompt_toolkit, rich, markdown_it"] if name == "venv" else [str(self.tool(name)), "--version"]
            expect((name, subprocess.run(args, capture_output=True, timeout=60).returncode), (name, 0))

    def fresh(self) -> str:
        """config も env もない所から。"""
        self.install(0, "空の設定ファイルを作りました")
        self.works()
        expect((self.place.settings.read_bytes(), (self.place.config / "projects.toml").exists()), (b"", False))
        size = sum(path.stat().st_size for path in self.place.env.rglob("*") if path.is_file() and not path.is_symlink())
        return f"{size >> 20} MiB・仮想環境の元: " + next(line for line in (self.place.env / "venv/pyvenv.cfg").read_text(encoding="utf-8").splitlines() if line.startswith("home"))

    def again(self) -> None:
        self.install(0, "何も変えていません", offline=True)

    def mended(self) -> None:
        """道具と仮想環境の中身が変わるか欠けるかしても、入れ直す。"""
        rg = self.tool("ripgrep")
        rg.write_bytes(rg.read_bytes()[:-1])
        next((self.place.env / "venv").rglob("rich/console.py")).unlink()
        held = self.install(1, "稼働中のため入れ替えていません", running="x")
        expect("ripgrep" in held, True)
        shown = self.install(0, "Python の仮想環境")
        expect("ripgrep" in shown, False)
        self.works()
        rmtree(self.tool("jq").parent)
        self.install(0, "jq")
        self.works()

    def refused(self) -> None:
        """取れないか、SHA-256 が違えば、前のまま使い続ける。"""
        before, jq = self.listed, self.tool("jq")
        for wanted, where, digest in ("取得できません", "http://127.0.0.1:9", "0" * 64), ("SHA-256", jq.parent.as_uri(), "0" * 64):
            self.install(1, wanted, {"jq": ("99", where, jq.name, digest)})
            expect(self.listed, before)
        listed = self.code / "runtime/cui/requirements.txt"
        saved = listed.read_bytes()
        listed.write_bytes(saved + b"rich==0.0.1 --hash=sha256:" + b"0" * 64 + b"\n")
        try:
            self.install(1, "仮想環境を作れません")
        finally:
            listed.write_bytes(saved)
        expect(self.listed, before)
        self.works()
        self.install(0, "何も変えていません", offline=True)

    def updated(self) -> None:
        """新しい版は前の版の隣に置く。前の版は、常駐の起動の前に消える。"""
        old = self.tool("jq")
        with old.open("rb") as file:
            digest = file_digest(file, "sha256").hexdigest()
        self.install(0, "jq 1.8", {"jq": ("1.8", old.parent.as_uri(), old.name, digest)}, running="x", offline=True)  # 「1.8.2」も 1.8 を含む。
        expect((self.tool("jq").parent.name, old.exists()), ("1.8", True))
        self.works()
        shown = self.evaluate("from sagisysctl.shared import env; print(env.lacking()); env.tidy(); print(env.lacking())")
        expect((shown.splitlines()[0], old.exists()), ("['jq 1.8 → 1.8.2']", False))
        self.install(0, "jq 1.8.2")
        self.works()

    def evaluate(self, code: str) -> str:
        """写したコードで code を動かした出力。"""
        done = subprocess.run([str(self.python), "-c", code], cwd=self.code, env=self.env | {"PYTHONUTF8": "1"},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1200)
        shown = done.stdout.decode("utf-8", "replace")
        if done.returncode:
            raise AssertionError(shown[-2000:].replace(str(self.root), ""))
        return shown

    def paged(self) -> None:
        self.evaluate("from sagisysctl.shared import webui; webui.verify()")

    def built(self) -> None:
        """失敗したビルドは、理由を返し、前の成果物を変えない。成功したビルドは、前の版の assets/ も残す。"""
        def build(kind: str) -> tuple[bool, str, dict[str, bytes]]:
            place, failure = json.loads(self.evaluate(f"import json; from sagisysctl.shared import webui; found = webui.build({kind!r}); print(json.dumps([str(found.place or ''), found.failure]))"))
            return bool(place), failure, {path.relative_to(place).as_posix(): path.read_bytes() for path in Path(place).rglob("*") if path.is_file()} if place else {}

        for kind, source, entry in ("web", "webui/elements/index.tsx", "index.html"), ("chrome", "webui/chrome/popup.tsx", "popup.js"):
            path = self.code / source
            saved = path.read_bytes()
            usable, failure, first = build(kind)
            expect((usable, failure, entry in first), (True, "", True))
            for broken, text, wanted in (path, saved + b"\n}", "ビルドできません"), (self.code / "webui/package-lock.json", b"{}", "取得できません"):
                before = broken.read_bytes()
                broken.write_bytes(text)
                usable, failure, found = build(kind)
                broken.write_bytes(before)
                expect((usable, wanted in failure, found == first), (True, True, True))
            path.write_bytes(saved + b"\nconsole.log(1);\n")
            usable, failure, second = build(kind)
            path.write_bytes(saved)
            expect((usable, failure, second == first), (True, "", False))
            if kind == "web":
                expect({name for name in first if name.startswith("assets/")} - second.keys(), set())

    @property
    def items(self) -> list[tuple[str, Callable[[], object]]]:
        """新しく作った env で、今回試すもの。"""
        found = (("実行環境: 2 回目は何も変えない", self.again), ("実行環境: 破損の修復と、稼働中の扱い", self.mended),
                 ("実行環境: 取得の失敗と SHA-256 の不一致", self.refused), ("実行環境: 版の更新", self.updated),
                 ("画面: 型検査・lint・ビルド", self.paged), ("画面: 切り替えと、失敗したビルド", self.built))
        return [] if "--ai" in sys.argv else [(label, run) for label, run in found if chosen(label)]

    def all(self) -> None:
        for label, run in self.items:
            self.test(label, run)


WORDS = [word for word in sys.argv[1:] if not word.startswith("--")]


def chosen(label: str) -> bool:
    """引数に言葉を並べたら、名前にどれかを含む項目だけを動かす。"""
    return not WORDS or any(word in label for word in WORDS)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(f"鷺沢システムの確認: {os_version()}"
          f" / Python {sys.version.split()[0]} / 文字コード {sys.stdout.encoding}", flush=True)
    if WINDOWS:
        import ctypes

        admin = bool(getattr(ctypes, "windll").shell32.IsUserAnAdmin())
        print("管理者の cmd です。「リンクの先は渡さない」は、普通の cmd では作れずに飛ばすことがあります。普段使う cmd でも確かめてください"
              if admin else "管理者ではない cmd です", flush=True)
    with tempfile.TemporaryDirectory(prefix="sf-env-", dir=SHORT, ignore_cleanup_errors=True) as folder:
        made = Supplies(Path(folder).resolve())
        given = not made.items and not supplies.lacking()
        if not given:
            made.test("実行環境: 新規", made.fresh)
            if made.failed:
                return conclude(made.failed)
        env = tools.ENV if given else made.place.env
        inner = subprocess.run([str(env / tools.PYTHON.relative_to(tools.ENV)), __file__, *sys.argv[1:]], env={**os.environ, SUPPLIED: str(env)})
        made.all()
    return conclude(made.failed + inner.returncode)


def examine() -> int:
    """env の Python で動く側。失敗した数を返す。"""
    if sys.argv[1:] == ["--ai"]:
        return converse()
    failed = 0
    for name in ("sf-check-", "sf-確認 "):  # 2 回目は、ソケットの場所に日本語と空白が入るときだけを見る。
        with tempfile.TemporaryDirectory(prefix=name, dir=SHORT, ignore_cleanup_errors=True) as folder:
            check = Check(Path(folder).resolve())
            if name.isascii():
                check.all()
            else:
                if chosen("日本語と空白の保存先"):
                    check.test("日本語と空白の保存先", check.japanese)
                if chosen("日本語と空白の場所の GitHub 認証"):
                    check.test("日本語と空白の場所の GitHub 認証", check.helper)
                check.close()
        check.test("後始末（一時の保存先が残らない）", lambda: expect(Path(folder).exists(), False))
        failed += check.failed
    if MACOS:
        with tempfile.TemporaryDirectory(prefix="sf-check-", dir=SHORT, ignore_cleanup_errors=True) as folder:
            check = Resident(Path(folder).resolve(), "[link]\nname = 'me'\n[link.peers.x]\nkey = 'x.key'\nurl = 'ws://127.0.0.1:9/'\n")
            check.all()
            failed += check.failed
    with tempfile.TemporaryDirectory(prefix="sf-check-", dir=SHORT, ignore_cleanup_errors=True) as folder:
        check = Entry(Path(folder).resolve())
        check.all()
        failed += check.failed
    return failed


def conclude(failed: int) -> int:
    print(f"結果: {'すべて OK' if not failed else f'NG {failed} 件'}", flush=True)
    return 1 if failed else 0


def converse() -> int:
    """前半に NG があれば、その AI の、利用枠を使う後半は始めない。"""
    from sagisysctl.setup import check_ai

    print(check_ai.COST, flush=True)
    failed = 0
    for kind in (check_ai.Claude, check_ai.Codex, check_ai.Antigravity):
        for part, login in ((check_ai.imitated, False), (check_ai.actual, True))[kind is check_ai.Antigravity:]:
            if why := check_ai.absent(kind, login=login):
                print(f"--  {kind.provider.capitalize()} を飛ばしました: {why}", flush=True)
                break
            with tempfile.TemporaryDirectory(prefix="sf-check-", dir=SHORT, ignore_cleanup_errors=True) as folder:
                if found := part(kind, Path(folder).resolve()):
                    failed += found
                    break
    return failed


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        sys.exit(serve())
    if sys.argv[1:2] == ["probe"]:
        probe(*sys.argv[2:])
        sys.exit()
    sys.exit(examine() if SUPPLIED in os.environ else main())
