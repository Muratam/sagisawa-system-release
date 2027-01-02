"""プロセスの起動と終了、子孫の追跡、接続元の見分け。"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import ctypes
import msvcrt
import os
import struct
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from ctypes import Structure, byref, c_byte, c_size_t, c_uint64, c_void_p, sizeof
from ctypes.wintypes import BOOL, DWORD, FILETIME, HANDLE, LARGE_INTEGER
from functools import cache, cached_property
from hashlib import sha256
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from typing import IO, Any
from uuid import uuid4
from weakref import WeakValueDictionary, finalize

from .native import (
    AssignProcessToJobObject, CloseHandle, ConvertSidToStringSid, CreateJobObject, GetProcessTimes,
    GetTokenInformation, IsProcessInJob, LocalFree, NtQueryInformationProcess, NtQuerySystemInformation,
    NtResumeProcess, OpenProcess, OpenProcessToken, PeekNamedPipe, QueryInformationJobObject, ReadProcessMemory,
    SetInformationJobObject, TerminateJobObject, TerminateProcess, WaitForSingleObject, kernel, number,
)

KILLED = -9  # Linux で SIGKILL を受けたときと同じ値にそろえる。


class _Limits(Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("times", LARGE_INTEGER * 2), ("flags", DWORD), ("sizes", c_size_t * 2), ("active", DWORD),
                ("affinity", c_size_t), ("classes", DWORD * 2), ("io", c_uint64 * 6), ("memory", c_size_t * 4)]


class _Counts(Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    _fields_ = [("times", LARGE_INTEGER * 4), ("faults", DWORD), ("total", DWORD), ("active", DWORD), ("terminated", DWORD)]


class _Job:
    """中で起動したものを、子孫まで逃がさない入れ物（Job Object）。閉じるか、持ち主が終わると、中も終わる。

    中から抜け出す許可（BREAKAWAY）は付けない。
    """

    def __init__(self) -> None:
        self.handle = CreateJobObject(None, None)
        limits = _Limits(flags=0x2000)  # KILL_ON_JOB_CLOSE
        SetInformationJobObject(self.handle, 9, byref(limits), sizeof(limits))

    def add(self, process: int) -> None:
        AssignProcessToJobObject(self.handle, process)

    def holds(self, process: int) -> bool:
        found = BOOL()
        IsProcessInJob(process, self.handle, byref(found))
        return bool(found.value)

    def kill(self) -> None:
        """止めた後にファイルを消せるように、すべて終わるのを待つ。"""
        TerminateJobObject(self.handle, KILLED & 0xFFFFFFFF)
        counts, deadline = _Counts(), monotonic() + 3
        while monotonic() < deadline:
            QueryInformationJobObject(self.handle, 1, byref(counts), sizeof(counts), None)
            if not counts.active:
                return
            sleep(0.005)


def _signed(code: int) -> int:
    """%ERRORLEVEL% と同じ、符号付きの終了コード。"""
    return code - (1 << 32) if code >= 1 << 31 else code


class Process(subprocess.Popen[bytes]):
    def __init__(self, args: str | Sequence[str], *, flags: int = 0, mark: str = "", **options: Any) -> None:
        self.job, self.mark = _Job(), mark
        finalize(self, CloseHandle, self.job.handle)
        # 入れ物に入れる前に子を作らせないよう、止めた状態で作る。
        super().__init__(args, creationflags=flags | 0x4, **options)
        try:
            self.job.add(self.handle)
            if NtResumeProcess(self.handle):
                raise OSError("プロセスを始められません")
        except BaseException:
            TerminateProcess(self.handle, 1)
            raise
        self.born = _born(self.handle)

    def end(self) -> None:
        """入れ物の中をすべて止めてから、外に出た子孫を止める。"""
        self.job.kill()
        sweep(self.mark, (self.pid, self.born))

    @property
    def handle(self) -> int:
        return int(self._handle)  # type: ignore[attr-defined]

    def wait(self, timeout: float | None = None) -> int:
        return _signed(super().wait(timeout))


# --- 入れ物の外に出た子孫 ---
#
# Store 形式のアプリ（install manager の py、winget など）は、実行エイリアスから始めると入れ物の外で動く。
# 起動するものに環境変数で印を付け、印か親子のつながりのどちらかで、コマンドの子孫と見分ける。

MARK = "SAGISAWA_SYSTEM_WITHIN"  # 「<保存先の印>.<起動ごとの印>」を ; でつなぐ。別の保存先のランタイムの中で動くこともある。
place = ""  # この保存先の印。再起動しても変わらないので、前回の起動の残りも見分けられる。
_Table = dict[int, tuple[int, int]]  # 番号 → 親の番号と、作られた時刻


def settle(runtime: Path) -> None:
    global place
    place = sha256(os.path.normcase(runtime.resolve()).encode()).hexdigest()[:16]


def _marked(env: Mapping[str, str] | None, mark: str) -> dict[str, str]:
    return {**(os.environ if env is None else env), MARK: ";".join(filter(None, (os.environ.get(MARK), mark)))}


def _processes() -> _Table:
    size, needed = 1 << 19, DWORD()
    while True:
        data = ctypes.create_string_buffer(size)
        if not (code := NtQuerySystemInformation(5, data, size, byref(needed))):  # SystemProcessInformation
            break
        if code & 0xFFFFFFFF != 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH
            raise OSError("プロセスの一覧を読めません")
        size = max(size * 2, needed.value)
    found, at = _Table(), 0
    while True:
        following, born = struct.unpack_from("<I28xq", data, at)
        pid, parent = struct.unpack_from("<QQ", data, at + 80)
        found[pid] = parent, born
        if not following:
            return found
        at += following


def _read(process: int, address: int, size: int) -> bytes:
    data = ctypes.create_string_buffer(size)
    ReadProcessMemory(process, address, data, size, None)
    return data.raw


def _marks(process: int) -> set[str]:
    """プロセスの環境変数にある印。読めなければ OSError。"""
    basic = ctypes.create_string_buffer(48)  # PROCESS_BASIC_INFORMATION
    if NtQueryInformationProcess(process, 0, basic, 48, None):
        raise OSError("プロセスの情報を読めません")
    [settings] = struct.unpack("<Q", _read(process, struct.unpack_from("<Q", basic, 8)[0] + 0x20, 8))
    [address], [size] = (struct.unpack("<Q", _read(process, settings + offset, 8)) for offset in (0x80, 0x3F0))
    if not 0 < size < 1 << 24:
        raise OSError("プロセスの環境変数を読めません")
    for line in _read(process, address, size).decode("utf-16-le", "replace").split("\0"):
        name, _, value = line.partition("=")
        if name.upper() == MARK:
            return set(value.split(";"))
    return set()


def _look(pid: int, born: int) -> set[str]:
    """pid の印。開けないもの（ほかの OS ユーザーやサービス）は、起動したものではないので空。"""
    try:
        handle = OpenProcess(_QUERY, False, pid)
    except OSError:
        return set()
    try:
        return _marks(handle) if _born(handle) == born else set()
    except OSError:  # 終わりかけ
        return set()
    finally:
        CloseHandle(handle)


def _ancestors(pid: int, table: _Table) -> dict[int, int]:
    """先祖の番号と、作られた時刻。親が先に終わって番号が使い回されていれば、そこまで。"""
    found = dict[int, int]()
    while pid in table:
        parent, born = table[pid]
        if parent not in table or parent in found or table[parent][1] > born:
            break
        found[parent] = table[parent][1]
        pid = parent
    return found


def _end(pid: int, born: int) -> bool:
    try:
        handle = OpenProcess(0x101001, False, pid)  # TERMINATE、QUERY_LIMITED_INFORMATION、SYNCHRONIZE
        try:
            if _born(handle) != born or not WaitForSingleObject(handle, 0):
                return False
            TerminateProcess(handle, KILLED & 0xFFFFFFFF)
            WaitForSingleObject(handle, 3000)  # 止めた後にファイルを消せるように待つ。
        finally:
            CloseHandle(handle)
    except OSError:
        return False
    return True


def sweep(mark: str, root: tuple[int, int] | None = None) -> None:
    """mark で始まる印を持つものと root の子孫を、見つからなくなるまで止める。自分と先祖は除く。

    root（番号と作られた時刻）があれば、それより前からあるプロセスの中は読まない。時計の合わせ直しは 10 秒まで見込む。
    """
    if not mark:
        return
    deadline = monotonic() + 3
    while monotonic() < deadline:
        table = _processes()
        spared = {os.getpid(), *_ancestors(os.getpid(), table)}
        found = dict([root] if root else [])
        since = root[1] - 10 ** 8 if root else 0
        for pid, (_, born) in table.items():
            if pid not in spared and born >= since and any(m.startswith(mark) for m in _look(pid, born)):
                found[pid] = born
        fresh = found
        while fresh:
            fresh = {pid: born for pid, (parent, born) in table.items()
                     if pid not in found and pid not in spared and parent in fresh and born >= fresh[parent]}
            found |= fresh
        if not [pid for pid, born in found.items() if (pid, born) != root and _end(pid, born)]:
            return


_spawned = WeakValueDictionary[int, Process]()  # 終了を待つ間はハンドルを持つため、番号は使い回されない。
_runtime: _Job | None = None  # ランタイムと、そこから起動したすべてが入る。閉じると自分も終わるため、終了まで持つ。


def enclose() -> None:
    global _runtime
    if _runtime is None:
        job = _Job()
        job.add(kernel.GetCurrentProcess())
        _runtime = job
        kernel.SetProcessShutdownParameters(0x300, 0)  # シャットダウンでは、見張り役（既定の 0x280）より先に終わる。


def spawn(
    args: str | Sequence[str], *, stdin: int | IO[bytes], stdout: int | IO[bytes], stderr: int, cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    # 見えないコンソールを別に持たせ、文字コードの変更と Ctrl+C を、ランタイムの端末と分ける。
    mark = f"{place}.{uuid4().hex}"
    process = Process(args, flags=subprocess.CREATE_NO_WINDOW, mark=mark, cwd=cwd, env=_marked(env, mark), stdin=stdin,
                       stdout=stdout, stderr=stderr)
    _spawned[process.pid] = process
    return process


def exited(process: subprocess.Popen[bytes]) -> bool:
    return process.poll() is not None


def kill(pid: int) -> None:
    process = _spawned.get(pid)
    if process is not None:
        process.end()
        return
    with suppress(OSError):  # 前回の起動の残り。ふつうはランタイムと一緒に終わっている。
        handle = OpenProcess(0x1, False, pid)
        try:
            TerminateProcess(handle, KILLED & 0xFFFFFFFF)
        finally:
            CloseHandle(handle)


def stop_group(process: subprocess.Popen[bytes], leave: Callable[[], object] | None = None) -> None:
    """SIGTERM に当たるものがない。leave で終わるように伝えられれば、記録を書き終えるのを最大 3 秒待ってから止める。"""
    if leave is not None and process.poll() is None:
        Thread(target=leave, daemon=True).start()  # 相手が読まないと、書き込みから戻らないことがある。
        with suppress(subprocess.TimeoutExpired):
            process.wait(3)
    kill(process.pid)
    process.wait()


def identity(pid: int) -> str:
    try:
        handle = OpenProcess(0x1000, False, pid)
    except OSError:
        return ""
    try:
        return f"{pid} {_born(handle)}"
    finally:
        CloseHandle(handle)


def _born(process: int) -> int:
    times = [FILETIME() for _ in range(4)]
    GetProcessTimes(process, *map(byref, times))
    return number(times[0])


def read_pipe(source: int, timeout: float) -> bytes | None:
    ready, deadline = DWORD(), monotonic() + timeout
    while True:
        try:
            PeekNamedPipe(msvcrt.get_osfhandle(source), None, 0, None, byref(ready), None)
        except OSError:
            return b""  # 書く側が閉じた。
        if ready.value:
            return os.read(source, 65536)
        if monotonic() >= deadline:
            return None
        sleep(0.01)


# --- 接続元の確認 ---

_QUERY = 0x410  # PROCESS_QUERY_INFORMATION、PROCESS_VM_READ


class Peer:
    """接続元のプロセス。接続の間はハンドルを持ち、番号が使い回されても取り違えない。"""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.handle = OpenProcess(_QUERY, False, pid)
        finalize(self, CloseHandle, self.handle)

    @cached_property
    def lineage(self) -> tuple[set[str], dict[int, int]]:
        """自分と先祖の印と、先祖。自分の印か一覧を読めなければ OSError。"""
        table = _processes()
        if self.pid not in table:
            raise OSError("接続元がすでに終わっています")
        found = _ancestors(self.pid, table)
        return _marks(self.handle).union(*(_look(*each) for each in found.items())), found


def sid(pointer: object) -> str:
    text = c_void_p()
    ConvertSidToStringSid(pointer, byref(text))
    try:
        return ctypes.wstring_at(text.value or 0)
    finally:
        LocalFree(text)


def user(process: int) -> str:
    token, size = HANDLE(), DWORD()
    OpenProcessToken(process, 0x8, byref(token))  # TOKEN_QUERY
    try:
        found = (c_byte * 256)()
        GetTokenInformation(token, 1, found, sizeof(found), byref(size))  # TokenUser
        return sid(c_void_p.from_buffer(found))
    finally:
        CloseHandle(token)


@cache
def me() -> str:
    return user(kernel.GetCurrentProcess())


def owner(peer: Peer, processes: Mapping[int, subprocess.Popen[bytes]]) -> int | None:
    """ランタイムが起動した処理なのに、どのコマンドか決まらなければ PermissionError にし、ユーザーの操作とはみなさない。"""
    commands = {number: process for number, process in processes.items() if isinstance(process, Process)}
    for number, process in commands.items():
        if process.job.holds(peer.handle):
            return number
    with suppress(OSError):
        marks, ancestors = peer.lineage
        for number, process in commands.items():
            if process.mark in marks or ancestors.get(process.pid) == process.born:
                return number
    if inside(peer):
        raise PermissionError("接続元のコマンドを確かめられません")
    return None


def inside(peer: Peer) -> bool:
    if _runtime is None or _runtime.holds(peer.handle):
        return True
    try:
        return any(mark.startswith(f"{place}.") for mark in peer.lineage[0])
    except OSError:
        return True
