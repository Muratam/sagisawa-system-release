"""macOS での実装。Linux と同じものは posix.py にある。呼び出し側の約束は docs/architecture.md の「OS ごとの違い」にある。"""
import sys

assert sys.platform == "darwin"  # 型の検査を、macOS のときだけにする。

import ctypes
import errno
import fcntl
import json
import os
import pwd
import select
import signal
import socket
import struct
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from ctypes import byref, c_char_p, c_int, c_uint, c_uint32, c_uint64, c_void_p
from functools import cache
from hashlib import sha256
from pathlib import Path
from shlex import quote
from time import monotonic, sleep
from typing import IO, Any, NamedTuple
from unicodedata import normalize
from uuid import uuid4
from weakref import WeakValueDictionary, finalize

from .. import posix
from . import processes
from .processes import Process, find, library, lineage

NAME = "macos"
TRAITS = (NAME, "linux")  # 指示文の linux の節は、bash で動かす OS のためのもの。
SHELL_INTRO = "Bash でコマンドを実行する。"
SHELL_TIPS = ("\n標準のコマンドは BSD 版で、sed -i や date -d などの書き方が GNU 版と違い、timeout と setsid はない。"
              "bash は 3.2 のことがあり、連想配列と mapfile は使えない。")
CLAUDE_DENY, CLAUDE_STRICT = tuple[str, ...](), False
CERTIFICATES = "/etc/ssl/cert.pem"  # python.org の Python は、別の操作をするまで証明書を持たないので、OS のものも使う。
CODEX_VARIABLES = "HOME", "PATH", "LANG", "TMPDIR"
CHROME = True  # Chrome との接続に対応しているか。偽なら待ち受けない。
COMPUTER_USE = False  # computer_use でアプリを操作できるか。


def claude_login() -> str:
    """空なら、普段のキーチェーンの項目を使う。~/.claude と書くと、その文字から決まる別の項目になる。"""
    return ""


def policies(provider: str) -> list[str]:
    """この Mac の管理者が置いた CLI の設定の場所。"""
    managed, me = Path("/Library/Managed Preferences"), pwd.getpwuid(os.geteuid()).pw_name
    if provider == "claude":
        folder, domain = Path("/Library/Application Support/ClaudeCode"), "com.anthropic.claudecode.plist"
        places = [folder / "managed-settings.json", folder / "managed-settings.d", folder / "managed-mcp.json"]
    elif provider == "codex":
        folder, domain = Path("/etc/codex"), "com.openai.codex.plist"
        places = [folder / "requirements.toml", folder / "config.toml", folder / "managed_config.toml"]
    else:
        return []
    return [str(path) for path in (*places, managed / domain, managed / me / domain) if os.path.lexists(path)]


def addresses() -> set[bytes]:
    """macOS の sockaddr は、先頭が長さで、次が種類。リンクローカルの 3・4 バイト目に入り得るゾーンの番号は消す。"""
    return {a[:2] + bytes(2) + a[4:] if len(a) == 16 and a[0] == 0xFE and a[1] & 0xC0 == 0x80 else a
            for a in posix.addresses(1)}


# --- プロセス ---

# 会話のコマンドに付ける印の環境変数。「<保存先の印>.<起動ごとの印>」を ; でつなぐ。別の保存先のランタイムの中で動くこともある。
# OS に付いてくるプログラムのものは読めない。そちらは、責任を持つプロセスで見分ける。
MARK = "SAGISAWA_SYSTEM_WITHIN"
_place = ""  # この保存先の印
# この OS の起動の間に、この保存先のランタイムが動いた coalition。強制終了の後も、残った子孫を本人と取り違えないように残す。
_homes = dict[int, "_Home"]()


class _Home(NamedTuple):
    born: int  # そこで最初に動いたランタイムの一意番号。子孫は、これより後にできている。
    direct: bool  # ランタイムが launchd の直接の子。端末から切り離して起動したときも真になる。中のものは、すべて本人とみなさない。
    alone: bool  # さらに、ランタイムより前からあるものがいない。中のものを、すべて止めてよい。


class _Child(subprocess.Popen[bytes]):
    def __init__(self, args: Sequence[str], **options: Any) -> None:
        super().__init__(args, start_new_session=True, **options)
        found = find(self.pid, ended=True)
        self.born = found.born if found else 0


# 会話のコマンドの親。コマンドが終わっても、終了コードを 9 番に書いてから止まったまま残り、kill で終わる。
# 孤児の責任者は、責任者が動いている間しか分からないため。trap の : は、中で動かすコマンドには受け継がれない。
_KEEPER = """trap : HUP INT TERM PIPE
exec 8>&2 2>/dev/null
"$0" -c "$1" 2>&8 8>&- 9>&-
echo $? >&9
while :; do kill -STOP $$; done"""


class _Command(_Child):
    """会話のコマンド。子孫が、セッションを分けて親を失っても、このプロセスを「責任を持つプロセス」として受け継ぐ。"""

    code: int | None = None  # コマンドの終了コード

    def __init__(self, args: Sequence[str], *, env: Mapping[str, str], **options: Any) -> None:
        self.mark = f"{_place}.{uuid4().hex}"
        env = {**env, MARK: ";".join(filter(None, (env.get(MARK), self.mark)))}
        self._done, self._write = os.pipe()
        finalize(self, os.close, self._done)
        try:
            super().__init__(["/bin/sh", "-c", _KEEPER, args[0], args[-1]], env=env, **options)
        finally:
            os.close(self._write)

    def _execute_child(self, args: Sequence[str], *rest: Any) -> None:
        """Popen の起動だけを差し替える。責任者を分ける指定は、posix_spawn からしかできない。引数の並びは 3.14 のもの。"""
        _, _, _, _, cwd, env, _, _, _, given, given_end, shown_end, shown, error_end, error = rest[:15]
        ready = fcntl.fcntl(self._write, fcntl.F_DUPFD_CLOEXEC, 10)
        try:
            self.pid = processes.launch(args, env, cwd, {0: given, 1: shown, 2: error, 9: ready})
            self._child_created = True
        finally:
            os.close(ready)
        self._close_pipe_fds(given, given_end, shown_end, shown, error_end, error)  # type: ignore[attr-defined]

    def finished(self) -> bool:
        if self.code is None and select.select([self._done], [], [], 0)[0]:
            if not (said := os.read(self._done, 16)):
                return True  # 終了コードを残さずに、このプロセスごと終わった。
            self.code = int(said)
        return self.code is not None

    def wait(self, timeout: float | None = None) -> int:
        found = super().wait(timeout)
        return found if self.code is None else self.code


def spawn(
    args: Sequence[str], *, stdin: int | IO[bytes], stdout: int | IO[bytes], stderr: int, cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    return _Child(args, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr)


def shell(command: str, cwd: Path, output: IO[bytes], stdin: str, env: Mapping[str, str]) -> subprocess.Popen[bytes]:
    process = posix.shell(command, cwd, output, stdin, env, start=_Command)
    assert isinstance(process, _Command)
    _commands[process.pid] = process
    return process


def exited(process: subprocess.Popen[bytes]) -> bool:
    return process.finished() if isinstance(process, _Command) else posix.exited(process)


def _marks(pid: int) -> list[str]:
    return processes.variable(pid, MARK).split(";")


def _sweep(root: int, leader: int, mark: str = "") -> None:
    """一意番号 root、PID が leader のプロセスの子孫と、mark の印を持つものを、見つからなくなるまで止める。root 自身は除く。

    open で開いた本人のアプリも印を受け継ぐ。止めないように、印を見るのはランタイムと同じ coalition の中だけにする。
    """
    known, deadline, here = {root}, monotonic() + 3, processes.coalition(os.getpid())
    while root and monotonic() < deadline:
        later = sorted((each for each in processes.mine() if each.born > root), key=lambda each: each.born)  # 親が先に並ぶ。
        found = list[Process]()
        for each in later:
            if (each.parent in known or leader in (processes.session(each.pid), processes.responsible(each.pid))
                    or mark and processes.coalition(each.pid) == here and mark in _marks(each.pid)):
                known.add(each.born)
                found.append(each)
        if not found:
            return
        for each in found:
            processes.end(each)
        sleep(0.005)


_commands = WeakValueDictionary[int, _Command]()  # 終了を回収するまで、番号は使い回されない。


def kill(pid: int) -> None:
    if (found := find(pid, ended=True)) is not None:
        command = _commands.get(pid)
        _sweep(found.born, pid, command.mark if command and command.born == found.born else "")  # 先に止めると、孤児の責任者が分からなくなる。
    with suppress(ProcessLookupError, PermissionError):  # 終わって回収を待つものだけのグループには、送れない。
        os.killpg(pid, signal.SIGKILL)


def stop_group(process: subprocess.Popen[bytes], leave: Callable[[], object] | None = None) -> None:
    if process.returncode is None and isinstance(process, _Child):
        with suppress(PermissionError):
            posix.stop_group(process)
        process.wait()
        _sweep(process.born, process.pid)


def identity(pid: int) -> str:
    found = find(pid, ended=True)
    return f"{pid} {found.born} {processes.boot()}" if found else ""


# --- 接続元の確認 ---

class Peer:
    """接続元のプロセス。process は、終わったか、確かめられなければ None。"""

    def __init__(self, pid: int, version: int) -> None:
        found = find(pid) if pid else None
        self.process = found if found and found.version == version else None


def peer(connection: socket.socket) -> Peer:
    try:
        token = connection.getsockopt(0, 6, 32)  # SOL_LOCAL、LOCAL_PEERTOKEN
    except OSError:  # 相手が先に終わった。
        return Peer(0, 0)
    _, user, _, _, _, pid, _, version = struct.unpack("5I3i", token)
    return Peer(pid, version) if user == os.geteuid() else Peer(0, 0)


def owner(peer: Peer, commands: Mapping[int, subprocess.Popen[bytes]]) -> int | None:
    """自分か、たどれる先祖のどれかが、コマンドの子孫と分かるもの。"""
    if peer.process is None:
        return None
    line = [peer.process, *lineage(peer.process)[0]]
    born, pids, marks = {each.born for each in line}, set[int](), set[str]()
    for each in line:
        pids |= {processes.session(each.pid), processes.responsible(each.pid)}
        marks |= {*_marks(each.pid)}
    return next((number for number, child in commands.items() if isinstance(child, _Command)
                 and (child.born in born or child.pid in pids or child.mark in marks)), None)


def inside(peer: Peer) -> bool:
    """外とみなすのは、別の coalition にいるものと、端末から起動したときに、ランタイムより前からあるもの（端末のアプリなど）まで
    ランタイムを通らずにたどれるものだけ。親が先に終わった子孫は launchd の子になるが、ランタイムより後にできている。
    """
    if peer.process is None or not (place := processes.coalition(peer.process.pid)):
        return True
    if (home := _homes.get(place)) is None:
        return False
    line, whole = lineage(peer.process)
    line = [peer.process, *line]
    return home.direct or not whole or line[-2:][0].born >= home.born or os.getpid() in [each.pid for each in line]


def personal(connection: socket.socket) -> bool:
    """見分けられる会話のコマンドと、調べられないもののほかは、本人とみなす。

    会話のコマンドが launchctl などに頼んで始めた処理も、本人として通る。本人の端末と見分ける方法がなく、受け入れている。
    """
    found = peer(connection)
    if found.process is None or inside(found):
        return False
    line = [found.process, *lineage(found.process)[0]]
    marked = any(mark.startswith(f"{_place}.") for each in line for mark in _marks(each.pid))  # open で開いたアプリも受け継ぐ。
    return not marked and peer(connection).process == found.process  # 途中で終わったか替わっていれば、印を読めていない。


# --- 起動と終了 ---

def _settle(runtime: Path) -> None:
    """今の coalition を控えてから、前回の起動の残りを止める。"""
    global _place
    _place = sha256(str(runtime).encode()).hexdigest()[:16]
    note = runtime / "coalitions.json"
    try:
        saved = json.loads(note.read_bytes())
    except (OSError, ValueError):
        saved = {}
    _homes.clear()
    if saved.get("boot") == processes.boot():
        _homes.update((int(home), _Home(*found)) for home, found in saved["homes"].items())
    if (me := find(os.getpid())) is None or not (home := processes.coalition(me.pid)):
        raise OSError("自分のプロセスを調べられないため、会話のコマンドと本人を見分けられません")
    line, whole = lineage(me)
    direct = whole and len(line) == 1
    first = not any(each.born < me.born and processes.coalition(each.pid) == home for each in processes.mine())
    _homes.setdefault(home, _Home(me.born, direct, direct and first))
    draft = note.with_suffix(".new")
    draft.write_text(json.dumps({"boot": processes.boot(), "homes": _homes}))
    os.replace(draft, note)
    _clear_out()


def _clear_out() -> None:
    """ランタイムだけの coalition に残ったものと、この保存先の印を持つものを、見つからなくなるまで止める。自分と先祖は除く。

    端末から起動したときの残りのうち、印を読めないものは、jobs の recover が親役からたどって止める。
    """
    me, deadline = find(os.getpid()), monotonic() + 3
    spared = {me.born, *(each.born for each in lineage(me)[0])} if me else set[int]()
    while me and monotonic() < deadline:
        found = list[Process]()
        for each in processes.mine():
            home = _homes.get(processes.coalition(each.pid))
            if (home and each.born > home.born and each.born not in spared
                    and (home.alone or any(mark.startswith(f"{_place}.") for mark in _marks(each.pid)))):
                found.append(each)
        if not found:
            return
        for each in found:
            processes.end(each)
        sleep(0.005)


class Seat(posix.Seat):
    kind = socket.SOCK_STREAM  # AF_UNIX に SEQPACKET がない。

    @staticmethod
    def protect(address: Path) -> None:
        protect(address)

    def __enter__(self) -> "Seat":
        super().__enter__()
        try:
            _settle(self._address.parent)
        except BaseException:
            super().__exit__()
            raise
        return self

    def __exit__(self, *error: object) -> None:
        _clear_out()
        super().__exit__(*error)


def control(address: Path) -> socket.socket:
    return posix.control(address, socket.SOCK_STREAM)


def _sheltered(place: Path) -> bool:
    """ほかの OS ユーザーが届かないか。上のどこかで絞ってあれば、中には届かない。"""
    return any(secluded(each) for each in (place, *place.parents))


def guard(data: Path, *folders: Path) -> None:
    """macOS のホームには、同じ Mac のほかのユーザーも入れることがある（staff グループ）。保存先とコードを、それ自身の権限で守る。"""
    if not _sheltered(data):
        raise OSError("保存先に、ほかの OS ユーザーが入れます。専用のフォルダに chmod -N と chmod 700 を実行し、本人だけに絞ってください")
    for folder in map(Path.resolve, folders):
        found = folder.stat()
        if not _sheltered(folder) and (found.st_uid not in (0, os.geteuid()) or found.st_mode & 0o022 or _shared(folder)):
            raise OSError(f"コード・設定・env のフォルダのどれかを、ほかの OS ユーザーが書き換えられます。chmod -N と chmod go-w で絞ってください: {folder}")
    if len(os.fsencode(data / "runtime/control.sock")) > 103:
        raise OSError("保存先の場所が長すぎます。ソケットの場所は UTF-8 で 103 バイトまでなので、環境のフォルダを短い場所に置いてください")


# --- ファイル ---

library.acl_get_file.argtypes, library.acl_get_file.restype = [c_char_p, c_int], c_void_p
library.acl_to_text.argtypes, library.acl_to_text.restype = [c_void_p, c_void_p], c_void_p
library.acl_free.argtypes = [c_void_p]


def _shared(path: Path) -> bool:
    """ACL で誰かに許しているか。0600 や 0700 でも、ACL があればほかのユーザーが使える。拒否だけの ACL は数えない。"""
    if not (rules := library.acl_get_file(os.fsencode(path), 0x100)):  # ACL_TYPE_EXTENDED
        if (code := ctypes.get_errno()) in (errno.ENOENT, errno.ENOTSUP):
            path.stat()  # パスがないときも同じ番号になる。
            return False
        raise OSError(code, os.strerror(code))
    text = library.acl_to_text(rules, None)
    try:
        return text is None or b":allow" in ctypes.string_at(text)
    finally:
        library.acl_free(text)
        library.acl_free(rules)


def protect(address: Path) -> None:
    posix.protect(address)
    if _shared(address):
        raise OSError("ソケットに、ほかの OS ユーザーへの許可（ACL）が付いています。保存先のフォルダに chmod -RN を実行してください")


def private(path: Path) -> bool:
    return posix.private(path) and not _shared(path)


def secluded(folder: Path) -> bool:
    return posix.secluded(folder) and not _shared(folder)


def location(file: int) -> str:
    """保存されている名前での場所。大文字・小文字や濁点の形が違う名前で開いても、同じ答えになる。"""
    return os.fsdecode(fcntl.fcntl(file, fcntl.F_GETPATH, bytes(1024)).partition(b"\0")[0])


def real(path: str | Path) -> str:
    opened = os.open(os.path.realpath(path, strict=True), os.O_RDONLY | os.O_NONBLOCK)
    try:
        return location(opened)
    finally:
        os.close(opened)


def fold(path: str) -> str:
    """APFS が同じ名前とみなす書き方をそろえる。大文字・小文字を区別するボリュームでも、除く側に広めに当たるだけで済む。"""
    return normalize("NFC", normalize("NFD", path).casefold())


def local(path: str) -> bool:
    """/Volumes は、ネットワークの先と見分けないため使えない。"""
    return fold("/".join(Path(path).parts[1:2])) not in ("dev", "system", "volumes", "network", "net")


def occupied(tree: Path) -> bool:
    top = fold(real(tree))
    return any(f"{fold(processes.folder(each.pid))}/".startswith(f"{top}/") for each in processes.mine())


# --- 計測 ---

library.mach_host_self.restype = c_uint
library.host_statistics.argtypes = library.host_statistics64.argtypes = [c_uint, c_int, c_void_p, c_void_p]


def metrics() -> dict[str, dict[str, int]]:
    """CPU の累計の単位は 1/100 秒。"""
    ticks, pages, host = (c_uint32 * 4)(), (c_uint32 * 64)(), _host()
    for ask, flavor, data in (library.host_statistics, 3, ticks), (library.host_statistics64, 4, pages):  # HOST_CPU_LOAD_INFO、HOST_VM_INFO64
        if ask(host, flavor, data, byref(c_uint32(len(data)))):
            raise OSError("ホストの計測を読めません")
    user, system, idle, nice = ticks
    total = processes.setting("hw.memsize", c_uint64()).value
    # アクティビティモニタの「使用済みメモリ」と同じ: アプリ（消せる分を除く）・確保済み・圧縮
    used = (pages[35] - pages[22] + pages[3] + pages[32]) * os.sysconf("SC_PAGE_SIZE")
    return {
        "cpu": {"busy": user + system + nice, "total": user + system + nice + idle, "cores": os.cpu_count() or 1},
        "memory": {"used": used, "total": total},
        "storage": posix.storage(),
    }


@cache
def _host() -> int:
    return int(library.mach_host_self())  # 呼ぶたびに参照が増えるので、1 回だけ取る。


# --- 作業場所のコマンド ---

_FETCH = posix.FETCH.replace(r"\tHEAD", "[[:space:]]HEAD")  # BSD 版の sed は \t を読まない。


def create_command(tree: Path, branch: str) -> str:
    return posix.create_command(tree, branch, _FETCH)


def remove_command(tree: Path, branch: str, *, discard_ignored: bool) -> str:
    return posix.remove_command(tree, branch, discard_ignored=discard_ignored, fetch=_FETCH)


def remove_tmp_command(place: Path) -> str:
    path, parent, name = (quote(str(each)) for each in (place, place.parent, place.name))
    return f"""[ -d {path} ] && [ ! -L {path} ] && [ "$(cd {parent} && pwd -P)"/{name} = {path} ] || {{ echo "消す場所がフォルダではありません" >&2; exit 1; }}
find {path} -xdev -type d ! -perm -700 -exec chmod u+rwx {{}} + 2>/dev/null
rm -rfx -- {path} 2>/dev/null || {{ printf '消せないものが残っています: %s\\n' {path} >&2; exit 1; }}
"""
