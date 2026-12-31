"""Linux での実装。呼び出し側の約束は __init__.py にある。"""
import sys

assert sys.platform == "linux"  # 型の検査を、Linux のときだけにする。

import os
import re
import select
import signal
import socket
import struct
import subprocess
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from shlex import quote

# macOS では違う処理になるもの。
from ..posix import Seat as Seat
from ..posix import addresses as addresses
from ..posix import control as control
from ..posix import create_command as create_command
from ..posix import exited as exited
from ..posix import private as private
from ..posix import protect as protect
from ..posix import remove_command as remove_command
from ..posix import secluded as secluded
from ..posix import shell as shell
from ..posix import spawn as spawn
from ..posix import stop_group as stop_group
from ..posix import storage

NAME = "linux"
CHROME = False
COMPUTER_USE = False
TRAITS = (NAME,)
SHELL_INTRO = "Bash でコマンドを実行する。"
SHELL_TIPS = ""
CLAUDE_DENY, CLAUDE_STRICT = tuple[str, ...](), False
CERTIFICATES = ""  # HTTPS の証明書は Python の既定だけでよい。
CODEX_VARIABLES = "HOME", "PATH", "LANG"
Peer = int  # 接続元の PID


def claude_login() -> str:
    return str(Path.home() / ".claude")


def policies(provider: str) -> list[str]:
    return []


def kill(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def identity(pid: int) -> str:
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        started = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (FileNotFoundError, ProcessLookupError):
        return ""
    return f"{pid} {started} {boot}"


def owner(pid: Peer, processes: Mapping[int, subprocess.Popen[bytes]]) -> int | None:
    try:
        session = os.getsid(pid)
    except ProcessLookupError:
        return None
    return next((number for number, process in processes.items() if process.pid == session), None)


def _group(process: object) -> str:
    return Path(f"/proc/{process}/cgroup").read_text().strip()


def inside(pid: Peer) -> bool:
    """同じ cgroup か、その中の処理か。コマンドの子孫は、セッションを分けても元のコマンドが終わっても残る。"""
    try:
        return f"{_group(pid)}/".startswith(f"{_group('self').rstrip('/')}/")
    except OSError:
        return True


# 会話のコマンドが自分では入れない場所。管理者が置いたサービスと、別のユーザーがログインして開いた端末（sudo -u でこのユーザーになる）。
# ランタイムのユーザーの下（user-<uid>.slice）は含めない。systemd-run --user で好きな unit を、自分に鍵を許して ssh localhost でログインの端末を作れる。
_ROOTED = re.compile(r"0::(/system\.slice/[^/]+\.service|/user\.slice/user-([0-9]+)\.slice/session-[^/]+\.scope)")
_CGROUPS = Path("/sys/fs/cgroup")
_SO_PEERPIDFD = 77  # Linux 6.5 から。socket モジュールにはまだない。


def _rooted(pid: Peer) -> bool:
    if (found := _ROOTED.fullmatch(group := _group(pid))) is None or f"{_group('self')}/".startswith(f"{group}/"):
        return False
    if found[2]:
        return int(found[2]) != os.geteuid()
    # root が動かすサービスには、会話のコマンドが中で動くものを頼める（crontab など）。ランタイムのユーザーだけで動くものに限る。
    for number in Path(f"{_CGROUPS}{found[1]}/cgroup.procs").read_text().split():
        with suppress(FileNotFoundError):  # 見る間に終わった。
            if Path(f"/proc/{number}").stat().st_uid != os.geteuid():
                return False
    return True


def personal(connection: socket.socket) -> bool:
    pid, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    try:
        process = connection.getsockopt(socket.SOL_SOCKET, _SO_PEERPIDFD)
    except OSError:
        return False
    try:
        watch = select.poll()
        watch.register(process, select.POLLIN)
        # 最後に、まだ終わっていないことを見る。途中で終わっていれば、読んだのは同じ番号の別のプロセスかもしれない。
        return uid == os.geteuid() and _rooted(pid) and not watch.poll(0)
    except OSError:
        return False
    finally:
        os.close(process)


def peer(connection: socket.socket) -> Peer:
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return int(struct.unpack("3i", credentials)[0])


def guard(data: Path, *folders: Path) -> None:
    """保存先はホームの中に置く前提で、確かめない。"""


def real(path: str | Path) -> str:
    return os.path.realpath(path, strict=True)


def fold(path: str) -> str:
    return path


def location(file: int) -> str:
    return os.readlink(f"/proc/self/fd/{file}")


def local(path: str) -> bool:
    return Path(path).parts[1:2] not in (("proc",), ("sys",), ("dev",), ("run",))


def occupied(tree: Path) -> bool:
    for process in Path("/proc").glob("[0-9]*/cwd"):
        try:
            place = Path(os.readlink(process))
        except OSError:
            continue  # 終了した、またはほかの利用者のプロセス。
        if place.resolve().is_relative_to(tree.resolve()):
            return True
    return False


def metrics() -> dict[str, dict[str, int]]:
    """CPU の累計の単位は 1/100 秒。"""
    with open("/proc/stat", encoding="ascii") as file:
        # user nice system idle iowait irq softirq steal。後ろの guest は user に含まれているので足さない。
        ticks = [int(x) for x in file.readline().split()[1:9]]
    with open("/proc/meminfo", encoding="ascii") as file:
        memory = {name: int(rest.split()[0]) << 10 for name, _, rest in (line.partition(":") for line in file)}
    return {
        "cpu": {"busy": sum(ticks) - ticks[3] - ticks[4], "total": sum(ticks), "cores": os.cpu_count() or 1},
        "memory": {"used": memory["MemTotal"] - memory["MemAvailable"], "total": memory["MemTotal"]},
        "storage": storage(),
    }


def remove_tmp_command(place: Path) -> str:
    path = quote(str(place))
    return f"""[ -d {path} ] && [ "$(realpath -e -- {path})" = {path} ] || {{ echo "消す場所がフォルダではありません" >&2; exit 1; }}
find {path} -xdev -type d ! -perm -700 -exec chmod u+rwx {{}} + 2>/dev/null
rm -rf --one-file-system -- {path} 2>/dev/null || {{ printf '消せないものが残っています: %s\\n' {path} >&2; exit 1; }}
"""
