"""Linux と macOS で同じ処理。違うものは、それぞれの __init__.py に置く。呼び出し側の約束は docs/architecture.md の「OS ごとの違い」にある。"""
import sys

assert sys.platform != "win32"  # 型の検査を、Linux と macOS のときだけにする。

import ctypes
import fcntl
import os
import re
import select
import signal
import socket
import subprocess
from codecs import utf_8_decode
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from ctypes import POINTER, Structure, byref, c_char_p, c_uint, c_void_p, string_at
from pathlib import Path
from shlex import quote
from shutil import which
from socketserver import UnixStreamServer
from stat import S_ISDIR, S_ISLNK, S_ISREG
from tempfile import TemporaryFile
from time import monotonic, sleep
from typing import IO

KILLED = -signal.SIGKILL
STOPS = (signal.SIGINT, signal.SIGTERM)
UNQUOTABLE = re.compile(r'["$`\\\x00-\x1f]')
UNQUOTABLE_NAMES = "引用符・$・\\・制御文字"
CALL, SHELL_FIELDS = "", dict[str, str]()
LocalServer = UnixStreamServer


def spawn(
    args: Sequence[str], *, stdin: int | IO[bytes], stdout: int | IO[bytes], stderr: int, cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(args, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, start_new_session=True)


def program(name: str, *packed: str) -> str:
    if which(name) is None:
        raise FileNotFoundError(f"{name} が見つかりません。公式の方法で入れてください。入れても見つからなければ、"
                                f"{name} を呼べる端末で sagisysctl install と sagisysctl restart を順に実行してください")
    return name


def unlinkable() -> str:
    return ""


def link_folder(link: Path, target: Path) -> None:
    link.symlink_to(target, target_is_directory=True)


def link_target(path: Path) -> Path:
    return path.readlink()


def shell(
    command: str, cwd: Path, output: IO[bytes], stdin: str, env: Mapping[str, str],
    start: Callable[..., subprocess.Popen[bytes]] = spawn,
) -> subprocess.Popen[bytes]:
    # 先に読み終えた head などへ書いたコマンドは 141（SIGPIPE）になる。0 に直すと、&& の続きを飛ばしたことも隠れるため、そのまま返す。
    args = ["bash", "-o", "pipefail", "-c", command]
    if not stdin:
        return start(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, env=env)
    with TemporaryFile() as given:
        given.write(stdin.encode())
        given.seek(0)
        return start(args, cwd=cwd, stdin=given, stdout=output, stderr=subprocess.STDOUT, env=env)


def runnable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def forward(folder: Path, name: str, target: Path) -> None:
    """リンクだと、target が自分の隣のファイルを $0 から探せない。"""
    file = folder / name
    file.write_text(f'#!/bin/sh\nexec {quote(str(target))} "$@"\n', encoding="utf-8")
    file.chmod(0o755)


def exited(process: subprocess.Popen[bytes]) -> bool:
    return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def stop_group(process: subprocess.Popen[bytes], leave: Callable[[], object] | None = None) -> None:
    if process.returncode is not None:
        return  # 終了を回収した後は、番号が別のプロセスに使われている場合がある。
    deadline = monotonic() + 3
    with suppress(ProcessLookupError):  # グループに誰も残っていない。
        os.killpg(process.pid, signal.SIGTERM)
        while monotonic() < deadline:
            process.poll()
            os.killpg(process.pid, 0)
            sleep(0.02)
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def read_pipe(source: int, timeout: float) -> bytes | None:
    if not select.select([source], [], [], timeout)[0]:
        return None
    return os.read(source, 65536)


def protect(address: Path) -> None:
    address.chmod(0o600)


def private(path: Path) -> bool:
    found = path.stat()
    return S_ISREG(found.st_mode) and found.st_uid == os.geteuid() and not found.st_mode & 0o077


def secluded(folder: Path) -> bool:
    found = folder.stat()
    return S_ISDIR(found.st_mode) and found.st_uid == os.geteuid() and not found.st_mode & 0o077


class Seat:
    kind = socket.SOCK_SEQPACKET
    protect = staticmethod(protect)

    def __init__(self, address: Path, inherited: str) -> None:
        self._address = address
        self._listener: int | None = None
        # 再起動中も二重起動を防ぎ、届いた操作を待ち受けたままにする。
        if not inherited:
            self._lock = os.open(address.parent, os.O_RDONLY | os.O_DIRECTORY)
        else:
            self._lock, self._listener = map(int, inherited.split(","))

    def __enter__(self) -> "Seat":
        try:
            if not os.path.samefile(self._address.parent, self._lock):
                raise OSError("再起動前と保存先が異なります")
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise OSError("ランタイムはすでに起動しています") from error
        except BaseException:
            os.close(self._lock)
            raise
        return self

    def __exit__(self, *_: object) -> None:
        os.close(self._lock)

    @contextmanager
    def listen(self) -> Iterator[socket.socket]:
        with socket.socket(socket.AF_UNIX, self.kind, fileno=self._listener) as server:
            if self._listener is None:
                clear(self._address)  # ロックを取った後なら、異常終了時に残ったソケットを片付けられる。
                server.bind(str(self._address))
            elif server.getsockname() != str(self._address):
                raise OSError("再起動前とソケットが異なります")
            try:
                self.protect(self._address)  # 接続を受け付ける前に絞る。
                server.listen()
                yield server
            finally:
                self._address.unlink(missing_ok=True)

    def restart(self, server: socket.socket) -> None:
        os.set_inheritable(self._lock, True)
        server.set_inheritable(True)
        args = [arg for arg in sys.orig_argv[1:] if not arg.startswith("--inherit=")]  # -B なども含め、同じ形で起動し直す。
        os.execv(sys.executable, [sys.executable, *args, f"--inherit={self._lock},{server.fileno()}"])


def oversee(runtime: Path) -> int | None:
    return None  # 起動し直しは、同じプロセスのまま execv で行う。


def farewell(stop: Callable[[], None]) -> AbstractContextManager[None]:
    return nullcontext()  # ログアウトやシャットダウンも STOPS で届く。


def listen(address: Path) -> socket.socket:
    server = socket.socket(socket.AF_UNIX)
    try:
        server.bind(str(address))
        server.listen(1)
    except BaseException:
        server.close()
        raise
    return server


def connect(address: Path, timeout: float) -> socket.socket:
    client = socket.socket(socket.AF_UNIX)
    try:
        client.settimeout(timeout)
        client.connect(str(address))
    except BaseException:
        client.close()
        raise
    return client


def control(address: Path, kind: int = Seat.kind) -> socket.socket:
    client = socket.socket(socket.AF_UNIX, kind)
    try:
        client.settimeout(3)
        client.connect(str(address))
    except BaseException:
        client.close()
        raise
    return client


def clear(address: Path) -> None:
    if address.is_socket():
        address.unlink()


def hold(folder: Path) -> int:
    """folder を使うのを自分だけにする。閉じるまで続く。ほかが使っていれば BlockingIOError。"""
    lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(lock)
        raise
    return lock


def owned(path: Path) -> bool:
    return path.stat().st_uid == os.geteuid()


def create_private(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def take(connection: socket.socket) -> socket.socket:
    return connection.dup()


def hang_up(connection: socket.socket) -> None:
    with suppress(OSError):
        connection.shutdown(socket.SHUT_RDWR)


def linked(path: Path) -> bool:
    return path.is_symlink()


def storable(name: str) -> str:
    return name


def rename_new(path: Path, target: Path) -> None:
    """rename は既存のファイルを上書きするので、空のファイルを排他で作って名前を取り、それと置き換える。"""
    target.open("x").close()
    try:
        path.replace(target)
    except OSError:
        with suppress(OSError):
            target.unlink()
        raise


def open_file(path: str | Path, *, follow: bool) -> int:
    return os.open(path, os.O_RDONLY | os.O_NONBLOCK | (0 if follow else os.O_NOFOLLOW))


def open_beneath(root: Path, *names: str) -> int:
    opened = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    for name in names:
        kind = os.O_NONBLOCK if name == names[-1] else os.O_DIRECTORY
        try:
            following = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | kind, dir_fd=opened)
        finally:
            os.close(opened)
        opened = following
    if not S_ISREG(os.fstat(opened).st_mode):
        os.close(opened)
        raise FileNotFoundError
    return opened


def nameable(name: str) -> bool:
    """パスの 1 段として使える名前か。"""
    try:
        return name not in ("", ".", "..") and not {"/", "\0"} & set(name) and len(name.encode()) <= 255
    except UnicodeError:
        return False


def kind(found: os.stat_result) -> str:
    mode = found.st_mode
    return "dir" if S_ISDIR(mode) else "file" if S_ISREG(mode) else "link" if S_ISLNK(mode) else "other"


def mark(path: str) -> tuple[int, int]:
    """リンクをたどった先の、実体の番号。"""
    found = os.stat(path)
    return found.st_dev, found.st_ino


def inspect(parent: int | None, path: str) -> os.stat_result:
    """リンクをたどらずに調べる。parent は、開いてある親のフォルダ。あれば、path の途中の段を読み直さない。"""
    return os.lstat(path) if parent is None else os.stat(os.path.basename(path), dir_fd=parent, follow_symlinks=False)


def descend(parent: int | None, path: str, *, folder: bool) -> int:
    """リンクをたどらずに開く。parent は inspect と同じ。種類は、開く前と後に呼び出し側が確かめる。"""
    flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if folder else os.O_NONBLOCK)
    return os.open(path, flags) if parent is None else os.open(os.path.basename(path), flags, dir_fd=parent)


def entries(folder: int, path: str) -> list[tuple[str, os.stat_result]]:
    """開いてあるフォルダの中の名前と、リンクをたどらない情報。読む間に消えたものは除く。"""
    found = list[tuple[str, os.stat_result]]()
    with os.scandir(folder) as items:
        for item in items:
            with suppress(FileNotFoundError):
                found.append((item.name, item.stat(follow_symlinks=False)))
    return found


def readable(parent: int, path: str, *, folder: bool) -> bool:
    """OS が読ませるか。開かずに分かる範囲で答える。"""
    return os.access(os.path.basename(path), os.R_OK | (os.X_OK if folder else 0), dir_fd=parent)


def sync_folder(folder: Path) -> None:
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class _Interface(Structure):  # ifaddrs の、使うところまで
    pass


_Interface._fields_ = [("next", POINTER(_Interface)), ("name", c_char_p), ("flags", c_uint), ("address", c_void_p)]
_libc = ctypes.CDLL(None, use_errno=True)
_libc.getifaddrs.argtypes = [POINTER(POINTER(_Interface))]
_libc.freeifaddrs.argtypes, _libc.freeifaddrs.restype = [POINTER(_Interface)], None


def addresses(family: int = 0) -> set[bytes]:
    """family は、sockaddr の中で種類を表すバイトの位置。"""
    first, found = POINTER(_Interface)(), set[bytes]()
    if _libc.getifaddrs(byref(first)):
        raise OSError(error := ctypes.get_errno(), os.strerror(error))
    try:
        item = first
        while item:
            if place := item.contents.address:  # アドレスのないインターフェースもある。
                kind = string_at(place + family, 1)[0]
                if kind == socket.AF_INET:
                    found.add(string_at(place + 4, 4))
                elif kind == socket.AF_INET6:
                    found.add(string_at(place + 8, 16))
            item = item.contents.next
    finally:
        _libc.freeifaddrs(first)
    return found


def storage() -> dict[str, int]:
    disk = os.statvfs("/")
    return {"used": (disk.f_blocks - disk.f_bfree) * disk.f_frsize, "free": disk.f_bavail * disk.f_frsize,
            "total": disk.f_blocks * disk.f_frsize}


def decode(data: bytes, final: bool) -> tuple[str, int]:
    return utf_8_decode(data, "replace", final)


# origin/HEAD が未設定のコピーもあるため、既定枝はリモートに尋ねる。
FETCH = r"""set -euo pipefail
base=$(git ls-remote --symref origin HEAD | sed -n 's#^ref: refs/heads/\(.*\)\tHEAD$#\1#p')
[ -n "$base" ] || { echo "origin の既定枝が分かりません" >&2; exit 1; }
git fetch --quiet origin "+refs/heads/$base:refs/remotes/origin/$base"
"""


def create_command(tree: Path, branch: str, fetch: str = FETCH) -> str:
    path = quote(str(tree))
    return fetch + f"""git check-ignore -q {path} || {{ echo ".claude/worktrees/ を Git の管理から除外してください" >&2; exit 1; }}
git worktree add --no-track -b {quote(branch)} {path} "origin/$base"
"""


def remove_command(tree: Path, branch: str, *, discard_ignored: bool, fetch: str = FETCH) -> str:
    path, name = quote(str(tree)), quote(branch)
    ignored = "" if discard_ignored else " --ignored"
    return fetch + f"""[ "$(git -C {path} symbolic-ref --short HEAD)" = {name} ] || {{ echo "別の枝を使用中です" >&2; exit 1; }}
left=$(git -C {path} status --porcelain --untracked-files=all{ignored})
[ -z "$left" ] || {{ printf '残っているファイルがあります\\n%s\\n' "$left" >&2; exit 1; }}
git merge-base --is-ancestor {name} "origin/$base" || {{ echo "未マージのコミットがあります" >&2; exit 1; }}
git worktree remove {path}
git branch --quiet -D {name}
"""
