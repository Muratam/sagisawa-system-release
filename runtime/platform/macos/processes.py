"""プロセスの見分け。PID は使い回されるため、カーネルが起動ごとに付ける、使い回されない一意番号で扱う。

一意番号は exec では変わらず、後から作られたものほど大きい。
coalition は launchd のジョブごとの番号で、子孫が受け継ぐ。セッションを分けても変わらず、特権なしに別の coalition へは起動できない。
"""
import sys

assert sys.platform == "darwin"  # 型の検査を、macOS のときだけにする。

import ctypes
import os
import signal
import struct
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from ctypes import POINTER, byref, c_char_p, c_int, c_short, c_size_t, c_uint, c_uint32, c_uint64, c_void_p
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

library = ctypes.CDLL(None, use_errno=True)
library.proc_pidinfo.argtypes = [c_int, c_int, c_uint64, c_void_p, c_int]
library.proc_listpids.argtypes = [c_uint, c_uint, c_void_p, c_int]
library.sysctl.argtypes = [c_void_p, c_uint, c_void_p, POINTER(c_size_t), c_void_p, c_size_t]
library.sysctlbyname.argtypes = [c_char_p, c_void_p, POINTER(c_size_t), c_void_p, c_size_t]


class Process(NamedTuple):
    pid: int
    born: int  # 一意番号
    parent: int  # 作られたときか、最後に exec したときの親の一意番号
    version: int  # exec のたびに変わる版。接続元の証明（audit token）にも入る。


def _ask(pid: int, flavor: int, size: int, argument: int = 0) -> bytes:
    """終わったか、読む許可がなければ空。"""
    data = ctypes.create_string_buffer(size)
    return data.raw if library.proc_pidinfo(pid, flavor, argument, data, size) == size else b""


def find(pid: int, *, ended: bool = False) -> Process | None:
    """ended なら、終わったが回収されていないものも含める。"""
    data = _ask(pid, 17, 56, int(ended))  # PROC_PIDUNIQIDENTIFIERINFO
    return Process(pid, *struct.unpack_from("QQi", data, 16)) if data else None


def coalition(pid: int) -> int:
    """分からなければ 0。"""
    data = _ask(pid, 20, 40)  # PROC_PIDCOALITIONINFO
    return int(struct.unpack_from("Q", data)[0]) if data else 0


def parent(pid: int) -> int:
    """今の親の PID。元の親が先に終わっていれば launchd（1）。分からなければ 0。"""
    data = _ask(pid, 13, 64)  # PROC_PIDT_SHORTBSDINFO
    return int(struct.unpack_from("I", data, 4)[0]) if data else 0


def folder(pid: int) -> str:
    """作業場所。分からなければ空。"""
    data = _ask(pid, 9, 2352)  # PROC_PIDVNODEPATHINFO
    return os.fsdecode(data[152:1176].partition(b"\0")[0])


def mine() -> Iterator[Process]:
    """ランタイムの OS ユーザーのプロセス。"""
    size = 1 << 16
    while True:
        data = ctypes.create_string_buffer(size)
        used = library.proc_listpids(4, os.geteuid(), data, size)  # PROC_UID_ONLY
        if used < size:
            break
        size *= 2
    for pid, in struct.iter_unpack("i", data.raw[:max(used, 0) // 4 * 4]):
        if pid and (found := find(pid)) is not None:
            yield found


def lineage(process: Process) -> tuple[list[Process], bool]:
    """親を順にたどった先祖と、launchd まで途切れなかったか。

    親が先に終わると launchd の子に付け替わる。その後に exec していなければ、番号が合わずに途切れる。exec していれば launchd までつながるので、
    launchd の子というだけでは、launchd が起動したものとは限らない。
    """
    found = list[Process]()
    while process.pid != 1:
        above = find(parent(process.pid))
        if above is None or above.born != process.parent:
            return found, False
        found.append(above)
        process = above
    return found, True


def session(pid: int) -> int:
    """終わっていれば 0。"""
    try:
        return os.getsid(pid)
    except OSError:
        return 0


def responsible(pid: int) -> int:
    """責任を持つプロセス。launch で分けたプロセスの子孫なら、親を失っても、分けたプロセスが動いている間はその PID になる。

    自分を posix_spawn で置き換えるもの（Homebrew の Python など）は、親を失うと違う答えになることがある。
    """
    return int(library.responsibility_get_pid_responsible_for_pid(pid))


def launch(args: Sequence[str], env: Mapping[str, str], cwd: Path, files: Mapping[int, int]) -> int:
    """自分に責任を持つプロセスとして、新しいセッションで起動し、PID を返す。files は子での番号と、渡すファイル。ほかは渡さない。"""
    attributes, actions, pid = c_void_p(), c_void_p(), c_int()

    def ask(name: str, *arguments: Any) -> None:
        if code := library[name](*arguments):
            raise OSError(code, os.strerror(code), str(cwd))

    ask("posix_spawnattr_init", byref(attributes))
    ask("posix_spawn_file_actions_init", byref(actions))
    try:
        ask("responsibility_spawnattrs_setdisclaim", byref(attributes), 1)
        # Python が無視している SIGPIPE と SIGXFSZ を、元に戻して渡す。
        ask("posix_spawnattr_setsigdefault", byref(attributes), byref(c_uint32(1 << signal.SIGPIPE - 1 | 1 << signal.SIGXFSZ - 1)))
        ask("posix_spawnattr_setflags", byref(attributes), c_short(0x4 | 0x400 | 0x4000))  # SETSIGDEF、SETSID、CLOEXEC_DEFAULT
        ask("posix_spawn_file_actions_addchdir_np", byref(actions), os.fsencode(cwd))
        for number, file in files.items():
            ask("posix_spawn_file_actions_adddup2", byref(actions), file, number)
        ask("posix_spawn", byref(pid), os.fsencode(args[0]), byref(actions), byref(attributes), _strings(args),
            _strings([f"{name}={value}" for name, value in env.items()]))
    finally:
        library.posix_spawn_file_actions_destroy(byref(actions))
        library.posix_spawnattr_destroy(byref(attributes))
    return pid.value


def _strings(values: Sequence[str]) -> Any:
    return (c_char_p * (len(values) + 1))(*map(os.fsencode, values), None)


def variable(pid: int, name: str) -> str:
    """起動したときの環境変数。OS に付いてくるプログラム（/bin や /usr/bin）のものは読めず、空になる。"""
    names, size = (c_int * 3)(1, 49, pid), c_size_t(1 << 20)  # CTL_KERN、KERN_PROCARGS2。1 MB は引数と環境変数の上限
    data = ctypes.create_string_buffer(size.value)
    if library.sysctl(names, 3, data, byref(size), None, 0):
        return ""
    # 引数の数、実行ファイル、引数、環境変数の順に並ぶ。引数にも同じ形の文字を書けるため、数えて飛ばす。
    count, = struct.unpack_from("i", data)
    rest = data.raw[4:size.value].partition(b"\0")[2].lstrip(b"\0").split(b"\0")
    mark = name.encode() + b"="
    return next((os.fsdecode(each[len(mark):]) for each in rest[count:] if each.startswith(mark)), "")


def setting(name: str, value: Any) -> Any:
    """sysctl の値を value に読む。"""
    size = c_size_t(ctypes.sizeof(value))
    if library.sysctlbyname(name.encode(), byref(value), byref(size), None, 0):
        raise OSError(ctypes.get_errno(), f"{name} を読めません")
    return value


@cache
def boot() -> str:
    """OS の起動ごとの印。"""
    return bytes(setting("kern.bootsessionuuid", ctypes.create_string_buffer(64)).value).decode()


def end(process: Process) -> None:
    """番号が使い回されていないことを、止める直前に確かめる。"""
    if (now := find(process.pid)) is not None and now.born == process.born:
        with suppress(ProcessLookupError, PermissionError):
            os.kill(process.pid, signal.SIGKILL)
