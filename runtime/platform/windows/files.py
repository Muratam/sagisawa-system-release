"""ファイルとフォルダの権限・場所・名前・リンク。"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import ctypes
import msvcrt
import os
import re
from ctypes import Structure, byref, c_byte, c_ushort, c_void_p, sizeof
from ctypes.wintypes import BOOL, DWORD
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from tempfile import TemporaryDirectory
from typing import Any

import _winapi

from .native import (
    CloseHandle, ConvertStringSecurity, CreateFile, GetAce, GetFinalPath, GetNamedSecurityInfo, LocalFree,
)
from .processes import me, sid

_linkable = False


def unlinkable() -> str:
    """シンボリックリンクを作れない理由と直し方。作れれば空。作れると分かった後は試さない。"""
    global _linkable
    if not _linkable:
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            try:
                Path(folder, "link").symlink_to(Path(folder, "target"))
            except OSError:
                return ("この OS ユーザーはシンボリックリンクを作れません。Windows の設定の「システム」→「開発者向け」で"
                        "開発者モードを有効にし、ランタイムを起動し直してください")
        _linkable = True
    return ""


def link_folder(link: Path, target: Path) -> None:
    """開発者モードを必要としないジャンクションを作る。"""
    _winapi.CreateJunction(str(target), str(link))


def link_target(path: Path) -> Path:
    return Path(str(path.readlink()).removeprefix("\\\\?\\"))


_SYSTEM = {"S-1-5-18", "S-1-5-32-544"}  # SYSTEM と Administrators。Linux の root と同じく、いつでも読み書きできる。
_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_WRITE = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000


def _others(path: Path, mask: int) -> bool:
    """この OS ユーザー・SYSTEM・Administrators のほかに、mask のどれかを許しているか。"""
    holder, rules, security = c_void_p(), c_void_p(), c_void_p()
    if code := GetNamedSecurityInfo(str(path), 1, 0x1 | 0x4, byref(holder), None, byref(rules), None, byref(security)):
        raise ctypes.WinError(code)
    try:
        trusted = {me(), _INSTALLER, *_SYSTEM}
        if not rules.value or sid(holder) not in trusted:  # 規則がなければ誰でも使え、持ち主は規則を変えられる。
            return True
        trusted |= {"S-1-3-4", "S-1-3-0"}  # 持ち主と、これから作る人。どちらも、上で確かめた人に限られる。
        for index in range(c_ushort.from_address(rules.value + 4).value):
            rule = c_void_p()
            GetAce(rules, index, byref(rule))
            at = rule.value or 0
            if (c_byte.from_address(at).value in (0, 9) and DWORD.from_address(at + 4).value & mask
                    and sid(c_void_p(at + 8)) not in trusted):
                return True
        return False
    finally:
        LocalFree(security)


def private(path: Path) -> bool:
    return S_ISREG(path.stat().st_mode) and not _others(path, 0xFFFFFFFF)


def secluded(folder: Path) -> bool:
    return folder.is_dir() and not _others(folder, 0xFFFFFFFF)


def owned(path: Path) -> bool:
    """ほかの OS ユーザーは、起動時に guard で確かめた保存先に入れない。管理者として動かしても、作るファイルはこの OS ユーザーが読める。"""
    return True


class _Attributes(Structure):  # SECURITY_ATTRIBUTES
    _fields_ = [("size", DWORD), ("security", c_void_p), ("inherit", BOOL)]


def create_private(path: Path) -> int:
    """フォルダの権限を受け継がず、初めからこの OS ユーザー・SYSTEM・Administrators だけにして作る。"""
    security = c_void_p()
    ConvertStringSecurity(f"D:P(A;;FA;;;{me()})(A;;FA;;;SY)(A;;FA;;;BA)", 1, byref(security), None)
    try:
        attributes = _Attributes(sizeof(_Attributes), security, False)
        handle = _open(path, 0x40000000, 0x80, byref(attributes), 1)  # GENERIC_WRITE、CREATE_NEW
    finally:
        LocalFree(security)
    return msvcrt.open_osfhandle(handle, os.O_WRONLY)


def guard(data: Path, *folders: Path) -> None:
    """C ドライブの直下などに作ったフォルダは、既定ではほかの OS ユーザーも書き換えられる。"""
    how = "この OS ユーザー・SYSTEM・Administrators だけに権限を絞ってください"
    if _others(data, 0xFFFFFFFF):
        raise OSError(f"保存先を、ほかの OS ユーザーが使えます。{how}")
    for folder in folders:
        if _others(folder, _WRITE):
            raise OSError(f"コード・設定・env のフォルダのどれかを、ほかの OS ユーザーが書き換えられます。{how}: {folder}")


def linked(path: Path) -> bool:
    """シンボリックリンクかジャンクションか。"""
    return bool(path.lstat().st_file_attributes & 0x400)


def open_file(path: str | Path, *, follow: bool) -> int:
    flags = os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT
    if follow:
        return os.open(path, flags)
    handle = _open(Path(path), 0x80000000, 0x00200000)  # GENERIC_READ、FILE_FLAG_OPEN_REPARSE_POINT
    opened = msvcrt.open_osfhandle(handle, flags)
    if os.fstat(opened).st_file_attributes & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
        os.close(opened)
        raise OSError("リンクは開けません")
    return opened


def _open(path: Path, access: int, flags: int, security: Any = None, how: int = 3) -> int:
    handle = CreateFile(_long(path), access, 0x7, security, how, flags, None)  # 3 は OPEN_EXISTING
    if handle == c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def _long(path: Path) -> str:
    """260 字を超えるパスも開ける書き方。"""
    text = str(path.absolute())
    return text if text.startswith("\\\\") else f"\\\\?\\{text}"


def open_beneath(root: Path, *names: str) -> int:
    path = root.resolve().joinpath(*names)
    opened = open_file(path, follow=False)
    if not S_ISREG(os.fstat(opened).st_mode) or Path(location(opened)) != path:  # 途中がリンク
        os.close(opened)
        raise FileNotFoundError
    return opened


def real(path: str | Path) -> str:
    return os.path.realpath(path, strict=True)


def fold(path: str) -> str:
    return os.path.normcase(path)


def location(file: int) -> str:
    text = ctypes.create_unicode_buffer(32768)
    GetFinalPath(msvcrt.get_osfhandle(file), text, len(text), 0)
    found = text.value
    return "\\" + found[7:] if found.startswith("\\\\?\\UNC\\") else found.removeprefix("\\\\?\\")


def local(path: str) -> bool:
    """この PC のドライブの中か。割り当てたネットワークドライブは、実体の場所が UNC になる。"""
    return re.match(r"[A-Za-z]:\\", path) is not None


def nameable(name: str) -> bool:
    """パスの 1 段として使える名前か。: は別のストリーム、~1 のような短い名前は inspect が断る。"""
    return name not in ("", ".", "..") and storable(name) == name and not re.search(r"[/\\\x00-\x1f\ud800-\udfff]", name) and len(name) <= 255


def kind(found: os.stat_result) -> str:
    """ジャンクション・マウントポイント・クラウドの置き場も、再解析ポイントなのでリンクとして扱う。"""
    if found.st_file_attributes & 0x400:
        return "link"
    return "dir" if S_ISDIR(found.st_mode) else "file" if S_ISREG(found.st_mode) else "other"


def _examine(path: str, flags: int) -> tuple[int, int, os.stat_result]:
    """属性だけを読む形で開く。中身を読む許可も、ほかのプロセスとの共有の制限も要らない。"""
    opened = msvcrt.open_osfhandle(_open(Path(path), 0x80, 0x02000000 | flags), os.O_RDONLY)  # READ_ATTRIBUTES、BACKUP_SEMANTICS
    try:
        found = os.fstat(opened)
        if not flags or os.path.normcase(location(opened)) == os.path.normcase(path):
            return found.st_dev, found.st_ino, found
    finally:
        os.close(opened)
    raise FileNotFoundError(2, "場所が違います")


def mark(path: str) -> tuple[int, int]:
    """リンクをたどった先の、実体の番号。"""
    return _examine(path, 0)[:2]


def inspect(parent: int | None, path: str) -> os.stat_result:
    """リンクをたどらずに調べる。短い名前や、途中の段のリンクのせいで、本当の場所が path と違えば、ない場合と同じに断る。"""
    return _examine(path, 0x00200000)[2]  # OPEN_REPARSE_POINT


def descend(parent: int | None, path: str, *, folder: bool) -> int:
    """リンクをたどらずに開く。

    _open の共有の指定で、開いたもの自身への書き込み・削除・名前の変更は妨げない。ただし NTFS は、開いている間、そのファイルを含む
    フォルダの名前の変更と、そのファイルを置き換える名前の変更を断ることがある。すぐに閉じ、相手がやり直せば通るようにする。
    """
    if folder:
        return msvcrt.open_osfhandle(_open(Path(path), 0x81, 0x02200000), os.O_RDONLY)  # LIST_DIRECTORY、BACKUP_SEMANTICS
    return open_file(path, follow=False)


def entries(folder: int, path: str) -> list[tuple[str, os.stat_result]]:
    """フォルダの中の名前と、リンクをたどらない情報。番号とリンクの数は入らない。folder が今も path にあるかは、呼び出し側が後で確かめる。"""
    with os.scandir(_long(Path(path))) as items:
        return [(item.name, item.stat(follow_symlinks=False)) for item in items]


def readable(parent: int, path: str, *, folder: bool) -> bool:
    """OS が読ませるか。一覧では調べず、開くときに分かる。"""
    return True


def sync_folder(folder: Path) -> None:
    """フォルダを確定させる操作はない。名前の変更は NTFS の記録で守られる。"""


_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])\s*(\.|$)", re.IGNORECASE)


def storable(name: str) -> str:
    """Windows で名前に使えない文字と、機器を指す名前を置き換える。: は別のストリーム、末尾の . と空白は消える。"""
    name = re.sub(r'[<>:"|?*]', "_", name)
    name = re.sub(r"[. ]+$", lambda found: "_" * len(found[0]), name)
    return f"_{name}" if _RESERVED.match(name) else name


def rename_new(path: Path, target: Path) -> None:
    """Windows の rename は上書きしない。先に空のファイルを作ると、ほかのプロセスが開いたときに、置き換えも削除もできずに残る。"""
    path.rename(target)


def occupied(tree: Path) -> bool:
    """作業場所として使われているフォルダは、削除の許可を求めて開くと断られる。"""
    for folder, _, _ in os.walk(_long(tree)):
        try:
            CloseHandle(_open(Path(folder), 0x10000, 0x02200000))  # DELETE、BACKUP_SEMANTICS と OPEN_REPARSE_POINT
        except OSError as error:
            if error.winerror == 32:  # ERROR_SHARING_VIOLATION
                return True
    return False
