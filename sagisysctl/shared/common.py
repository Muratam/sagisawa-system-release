"""3 OS に共通の、常駐の記録の置き場所と、外のコマンドの呼び方。"""
import json
import locale
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from shutil import which
from tempfile import TemporaryFile
from typing import Any

from runtime import platform, tools
from runtime.client import ADDRESS, call
from runtime.config import CODE as CODE, HERE as HERE
from runtime.github import UNSET as UNSET, certificates as certificates, token


class Fail(Exception):
    """ユーザーに伝える操作の失敗。"""


SERVICE = HERE.data / "service"
LOGS = SERVICE / "logs"
LOG = LOGS / "service.log"
STATE = SERVICE / "state.json"
ENTRY = Path(__file__).resolve().with_name("service.py")  # Linux と macOS の常駐の入口
WEB_ENTRY = ENTRY.with_name("web.py")  # Windows と macOS の、画面の Web サーバーの入口
WEB_LOG = LOGS / "web.log"
GH = HERE.github
# 常駐の名前。同じ PC に複数の環境を置いても重ならない。
NAME = f"sagisawa-system-{sha256(platform.fold(platform.real(HERE.root)).encode()).hexdigest()[:8]}"


# --- 状態 ---

def state() -> dict[str, Any]:
    try:
        found = json.loads(STATE.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(**values: object) -> bool:
    """変わったか。"""
    before = state()
    if (after := {**before, **values}) == before:
        return False
    write(STATE, json.dumps(after, ensure_ascii=False, indent=1).encode())
    return True


def write(path: Path, data: bytes) -> None:
    """この OS ユーザーだけが読めるファイルを、途中の中身を見せずに置き換える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(f"{path.name}.new")
    fresh.touch(0o600)
    fresh.write_bytes(data)
    for left in range(20, -1, -1):  # Windows では、ウイルス対策などが開いている間は断られる。
        try:
            os.replace(fresh, path)
            return
        except PermissionError:
            if not left:
                raise
            time.sleep(0.3)


def move(source: Path, target: Path) -> None:
    for left in range(20, -1, -1):  # Windows では、ウイルス対策などが開いている間は断られる。
        try:
            source.rename(target)
            return
        except PermissionError:
            if not left:
                raise
            time.sleep(0.5)


def swap(fresh: Path, folder: Path) -> None:
    """fresh を folder に置く。前のものがあれば fresh の隣に退け、できなければ戻す。"""
    old = fresh.with_name(f"{fresh.name}.old")
    if os.path.lexists(folder):
        move(folder, old)
    try:
        move(fresh, folder)
    except OSError:
        if os.path.lexists(old):
            move(old, folder)
        raise


def record() -> bool:
    """常駐に渡す PATH と LANG を、今の端末から控える。変わったか。"""
    path = os.pathsep.join(dict.fromkeys(place for place in tools.without(os.environ["PATH"]).split(os.pathsep) if os.path.isabs(place)))
    return remember(environment={"PATH": path, "LANG": os.environ.get("LANG") or ("en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8")})


def log(lines: int, path: Path = LOG) -> str:
    try:
        found = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "    （記録なし）"
    return "\n".join(f"    {line[:300]}" for line in found[-lines:])


def scrub(text: str) -> str:
    """そのまま貼って渡せるように、token とホームの場所を除く。"""
    text = re.sub(r"\b(github_pat_|gh[a-z]_)\w+", "(token)", text)
    for home in {str(Path.home()), Path.home().as_posix()}:
        text = re.sub(rf"{re.escape(home)}(?!\w)", "<ホーム>", text, flags=re.IGNORECASE)
    return text


def tail(text: str, lines: int = 6) -> str:
    """外のコマンドの出力の終わり。理由として添える。"""
    return "\n".join(f"    {line.strip()[:300]}" for line in text.strip().splitlines()[-lines:])


# --- 外のコマンド ---

def stored() -> str:
    """AI 用の gh の設定にある token。登録前は UNSET、読めなければ空。"""
    return token(HERE)


def registered() -> bool:
    """ユーザーが AI 用の token を登録したか。読めない設定は、登録前とみなして作り直さない。"""
    return (GH / "hosts.yml").exists() and stored() != UNSET


def environment() -> dict[str, str]:
    """AI 用の GitHub の認証だけを使わせる環境変数。登録前は、どの認証も使わせない。"""
    try:
        for name in ("hosts.yml", "gitconfig"):
            with (GH / name).open("rb"):
                pass
    except OSError:
        raise Fail("AI 用の GitHub の設定を読めません。ユーザーの認証には切り替えずに中止します。sagisysctl install を実行し、直らなければ sagisysctl github token で登録し直してください") from None
    dropped = {"GH_TOKEN", "GITHUB_TOKEN", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSH", "GIT_SSH_COMMAND",
               "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"}
    found = {key: value for key, value in os.environ.items() if key.upper() not in dropped}
    found.update(GH_CONFIG_DIR=str(GH), GIT_CONFIG_GLOBAL=str(GH / "gitconfig"), GCM_INTERACTIVE="never", GH_TELEMETRY="false")
    if not registered():  # 作業コピーの設定は登録まで替えないので、そこにユーザーの credential.helper があっても使わせない。
        found.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="")
    if sys.platform == "win32":
        found["NoDefaultCurrentDirectoryInExePath"] = "1"
    return found | {"PYTHONUTF8": "1", "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0", "GH_NO_UPDATE_NOTIFIER": "1"}


def program(name: str) -> str:
    if not (found := which(name)):
        raise Fail(f"{name} が見つかりません。入れてから、新しい端末を開いてやり直してください")
    return found


def run(args: Sequence[str], *, timeout: float, stdin: bytes = b"", env: Mapping[str, str] | None = None,
        stderr: int = subprocess.STDOUT, cwd: Path | None = None) -> tuple[int, str]:
    """終了コードと出力。出力はファイルで受け、残った子孫がパイプを持っていても待たない。"""
    with TemporaryFile() as output:
        try:
            code = subprocess.run(args, input=stdin, stdout=output, stderr=stderr, env=env, cwd=cwd, timeout=timeout,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
        except subprocess.TimeoutExpired:
            raise Fail(f"{Path(args[0]).stem} が {timeout:.0f} 秒で終わらなかったので止めました") from None
        output.seek(0)
        raw = output.read()
    try:
        return code, raw.decode("utf-8")
    except UnicodeDecodeError:
        return code, raw.decode(locale.getencoding(), "replace")


def git(place: Path, *args: str, check: bool = True) -> str:
    # 作業場所や版の値に Git の警告やトレースを混ぜない。
    stderr = subprocess.DEVNULL if args[0] == "rev-parse" else subprocess.STDOUT
    code, output = run([program("git"), "-C", str(place), *args], timeout=120, stderr=stderr)
    if code and check:
        raise Fail(f"git {args[0]} ができませんでした\n{tail(output)}")
    return output.strip() if not code else ""


def places() -> dict[str, Path]:
    """本体と、設定が Git で管理されていればその作業コピー。"""
    found = {"本体": CODE}
    if (root := git(HERE.config.resolve(), "rev-parse", "--show-toplevel", check=False)) and Path(root) != CODE:
        found["設定"] = Path(root)
    return found


# --- ランタイム ---

def instance() -> str:
    """動いているランタイムの起動識別子。停止中は空。"""
    try:
        code, output = call(HERE.api, "GET", "/status")
        return str(json.loads(output)["instance"]) if code == 200 else ""
    except (OSError, ValueError):
        return ""


def wait(ready: Callable[[], bool], seconds: float, every: float = 1) -> bool:
    deadline = time.monotonic() + seconds
    while not ready():
        if time.monotonic() >= deadline:
            return False
        time.sleep(every)
    return True


def privileged() -> bool:
    """root か、管理者として開いた端末か。"""
    if sys.platform == "win32":
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def inside() -> bool:
    """この環境の会話のコマンドとして動いているか。"""
    return os.environ.get(ADDRESS) == str(HERE.api)
