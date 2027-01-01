"""登録したフォルダの中を読むだけの処理（GET /files/roots・list・read・stat）。

環境のルートはいつも公開する。加える範囲と除く場所は、設定の [files] と [files_policy] を要求のたびに読んで、その場で決める。
動いている会話やタスクの状態は使わず、設定とパスだけから答える。
ランタイムは所有者の権限で動くので、見せてよいかは OS に任せられない。どの操作も _reach を通し、開いたものの本当の場所で決める。
リンクの行き先は、登録の外でも開く。除く場所かどうかは、行き先も _step が 1 段ずつ決める。
応答とエラーには、受け取った仮想パスのほかに場所を載せない。
除いた場所は、あることを一覧と stat で示し、中は開かない。その下を指す要求は、中を調べる前に断る。
"""
import base64
import codecs
import hashlib
import os
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import BoundedSemaphore
from typing import BinaryIO
from urllib.parse import unquote_to_bytes

from . import platform
from .config import Environment, load
from .toml import only

ROOT = "sagisawa-system"  # 環境のルートの登録名
UNIT = 256 << 10  # 1 回に読む既定の量。形式の判定と版の印にも、先頭のこの量を使う。
MAX_READ = 1 << 20
TAIL = 4096  # 追記かどうかを見分けるのに使う、元の末尾の量
PAGE, MAX_PAGE = 200, 1000
MAX_PATH = 4096
MAX_NUMBER = 2**63 - 1
SORTS = ("name", "size", "modified_at")
VERSION = r"[0-9]{1,19}\.-?[0-9]{1,20}\.[0-9a-f]{32}"
# あるのに読めない理由。応答の closed には鍵の方を載せる。
CLOSED = {
    "permission": "OS が読み取りを断りました", "link": "リンクの行き先を開けません", "hardlink": "ハードリンクのあるファイルは読めません",
    "special": "通常のファイルではありません", "name": "パスで指定できない名前です", "protected": "保護しているため、中身は見られません",
}
_GONE = "見つかりません"
_CHANGED = "読んでいる間か、前に読んだ後に、内容が変わりました。初めから読み直してください"
_BROKEN = "閲覧の設定に誤りがあります。GET /files/roots で理由を確かめてください"

# 手元と別のホストで席を分け、相手の要求が埋まっていても手元で読めるようにする。止まった読み取りは席に残り、ほかの API は待たせない。
_SEATS = {False: BoundedSemaphore(4), True: BoundedSemaphore(4)}
_PATIENCE = 5  # 席が空くのを待つ秒数


class Refused(Exception):
    """closed は、あるのに読めないときの理由の区分。"""

    def __init__(self, code: int, text: str, closed: str | None = None) -> None:
        super().__init__(text)
        self.code, self.closed = code, closed


def _shut(closed: str) -> Refused:
    return Refused(403, CLOSED[closed], closed)


# --- いつも除くもの ---

_HOME = (".ssh", ".gnupg", ".claude", ".codex", ".gemini", ".config", ".aws", ".docker", ".kube", ".pki", ".password-store")
_FOLDERS = {"secrets", ".ssh", ".gnupg", ".aws", ".kube", ".password-store", "user data"}  # user data は Chromium 系のプロファイル
_SAMPLES = {".env.example", ".env.sample", ".env.template"}
# 名前の全体か末尾で決める。token や key を含むだけの名前は、ソースにも多いので使わない。
_NAMES = re.compile(
    r"\.env|\.env\..*|.*\.env|\.envrc"
    r"|.*\.(key|pem|p12|pfx|ppk|jks|keystore|kdbx|gpg|age|asc|ovpn)|id_(rsa|dsa|ecdsa|ed25519).*|wg.*\.conf"
    r"|\.netrc|_netrc|\.pgpass|pgpass\.conf|\.npmrc|\.pypirc|\.htpasswd|\.git-credentials|\.vault_pass.*|token\.txt"
    r"|auth\.json|\.?credentials\.json|oauth_creds\.json|client_secret.*\.json|service-account.*\.json|antigravity-oauth-token.*"
    r"|logins\.json|login data.*|local state|cookies-journal"
    r"|.*\.tfstate(\..*)?|.*\.(sqlite3?|db)(-(wal|shm|journal))?", re.DOTALL)
_GIT = {"config", "config.worktree", "credentials"}  # URL にトークンが入り得る。
_PROFILE = re.compile(r"default|network|(guest )?profile( \d+)?")  # Chromium 系のプロファイルのうち、cookies のある場所


def _plain(name: str) -> str:
    return name.lower() if name.isascii() else unicodedata.normalize("NFKC", name).casefold()


def secret(path: str) -> bool:
    """最後の段が、いつも除く名前か。一覧・stat・read・途中の段・登録先のどれも、これだけで決める。前の段は、もう確かめてある。"""
    name = _plain(os.path.basename(path))
    return (name in _FOLDERS or name not in _SAMPLES and _NAMES.fullmatch(name) is not None
            or name in _GIT and any(_plain(each).endswith(".git") for each in Path(path).parent.parts)
            or name == "cookies" and _PROFILE.fullmatch(_plain(Path(path).parent.name)) is not None)


class _Fence:
    """除く場所。要求のたびに作り、場所の文字と、そのときの実体の番号の両方で見分ける。"""

    def __init__(self) -> None:
        self._places = set[str]()
        self._marks = set[tuple[int, int]]()

    def add(self, path: str, found: os.stat_result | None = None) -> None:
        """まだない場所も、後でできたときのために除く。found は、あると確かめたときの情報。調べ直すと、その間に改名されたものを見失う。"""
        self._places |= {platform.fold(path), platform.fold(os.path.realpath(path))}
        if found:
            self._marks.add((found.st_dev, found.st_ino))
            return
        with suppress(FileNotFoundError, NotADirectoryError):
            self._marks.add(platform.mark(path))

    def hides(self, path: str) -> bool:
        """本当の場所の文字で決める。上の段は、もう確かめてある。"""
        return platform.fold(path) in self._places or secret(path)

    def shuts(self, path: str, found: os.stat_result) -> bool:
        """そこにあるものを除いているか。"""
        return self.hides(path) or (found.st_dev, found.st_ino) in self._marks

    def covers(self, path: str) -> bool:
        """path か、その上のどれかを除いているか。"""
        return any(self.hides(str(each)) or platform.mark(str(each)) in self._marks for each in (Path(path), *Path(path).parents))


# --- 設定 ---

@dataclass(frozen=True)
class _Shelf:
    """使える範囲。failure があれば何も見せない。roots の値は、登録先の実体の場所か、その登録だけが使えない理由。"""
    fence: _Fence
    roots: dict[str, str | OSError]
    failure: str = ""


def _root(name: str, value: object) -> str:
    """登録先の実体の場所。誤りは OSError。"""
    if not name.strip() or name in (".", "..") or re.search(r"[/\\:\x00-\x1f\x7f]", name):
        raise OSError("登録名には空の名前、空白だけの名前、.、.. は使えません。/・逆斜線・:・制御文字も使えません")
    if not isinstance(value, str) or "\0" in value or not os.path.isabs(value) or ".." in Path(value).parts:
        raise OSError("登録先は、.. を含まない絶対パスの文字列で指定してください")
    try:
        real = platform.real(value)
        found = platform.kind(platform.inspect(None, real))
    except OSError:
        raise OSError("登録先のフォルダがないか、開けません") from None
    if found != "dir":
        raise OSError("登録先がフォルダではありません")
    if Path.home().resolve().is_relative_to(real) or not platform.local(real) or Path(real) == Path(Path(real).anchor):
        raise OSError("登録先が広すぎるか、使えない場所です。/・ホーム全体・OS の内部・ネットワークの先は指定できません")
    return real


def _split(path: str) -> tuple[str, list[str]]:
    """「登録名:/相対パス」の登録名と段。この OS で使えない形は ValueError。"""
    name, mark, rest = path.partition(":/")
    parts = rest.removesuffix("/").split("/") if rest else []
    if not name or not mark or len(path) > MAX_PATH or not all(map(platform.nameable, parts)):
        raise ValueError
    return name, parts


def _exclude(fence: _Fence, value: object, roots: dict[str, str | OSError]) -> None:
    """1 つの除外を足す。場所が 1 つに決まらなければ OSError。"""
    try:
        name, parts = _split(value if isinstance(value, str) else "")
    except ValueError:
        raise OSError("は「登録名:/相対パス」の形で指定してください") from None
    if name not in roots:
        raise OSError("の登録名が files にありません")
    path, found = roots[name], None
    if isinstance(path, OSError):
        raise OSError("の登録先を使えません")
    for part in parts:
        path = os.path.join(path, part)
        try:
            found = platform.inspect(None, path)
        except (FileNotFoundError, NotADirectoryError):
            raise OSError("の場所がありません") from None
        except OSError:
            raise OSError("の場所を調べられません") from None
        if platform.kind(found) == "link":
            raise OSError("の途中か末尾がリンクです。実体の場所を指定してください")
    fence.add(path, found)


def _shelf(place: Environment) -> _Shelf:
    """今の設定から範囲を決める。除く場所を決め切れなければ、登録どうしが重なっていても漏れないように、全部を閉じる。

    files に登録があれば exclude を必須にして、書き忘れたまま公開しない。
    前に読めた設定は使わない。除外を足そうとして書き誤ったときに、足す前の範囲が見え続けるため。
    """
    fence, roots = _Fence(), dict[str, str | OSError]()
    try:
        config = load(place)
        files = {} if config.files is None else config.files
        if not isinstance(files, dict):
            raise OSError("files はテーブルで指定してください")
        if ROOT in files:
            raise OSError(f"files に {ROOT} は書けません。環境のルートを指す決まった登録名です")
        policy = {"exclude": []} if config.files_policy is None and not files else config.files_policy
        if not isinstance(policy, dict) or "exclude" not in policy:
            raise OSError("files_policy の exclude が必要です。除く場所がなければ [] と書いてください")
        only(policy, ("exclude",), "files_policy.")
        if not isinstance(policy["exclude"], list):
            raise OSError("files_policy の exclude は、文字列の並びで指定してください")
        for name, value in {ROOT: str(place.root), **files}.items():
            try:
                roots[name] = _root(name, value)
            except OSError as error:
                roots[name] = error
        fence.add(str(place.secrets))
        for name in _HOME:
            fence.add(str(Path.home() / name))
        for number, value in enumerate(policy["exclude"], 1):
            try:
                _exclude(fence, value, roots)
            except OSError as error:
                raise OSError(f"files_policy.exclude の {number} 番目{error}") from None
        for name, found in roots.items():
            if isinstance(found, str) and fence.covers(found):
                roots[name] = OSError("登録先が、除く場所の中にあります")
    except OSError as error:
        return _Shelf(fence, roots, str(error) if error.errno is None else f"除く場所を調べられません（{error.strerror}）")
    except RuntimeError:
        return _Shelf(fence, roots, "ホームの場所が分かりません")
    return _Shelf(fence, roots)


# --- 開く ---

@dataclass(frozen=True)
class _Found:
    """求めた場所にあったもの。closed がなければ opened を開いてある。path は、リンクをたどった後の実体の場所。"""
    path: str
    status: os.stat_result
    kind: str
    closed: str | None
    opened: int = -1
    link: bool = False  # 求めた場所がリンクか。たどれなければ、path と status はリンク自身のもの
    trail: tuple[str, ...] = ()  # ここまでに通ったフォルダの実体の場所


def _same(one: os.stat_result, other: os.stat_result) -> bool:
    return (one.st_dev, one.st_ino) == (other.st_dev, other.st_ino)


def _step(fence: _Fence, parent: int | None, path: str) -> _Found:
    """1 段を、リンクをたどらずに開く。除いた場所は開かない。"""
    status = platform.inspect(parent, path)
    kind = platform.kind(status)
    if fence.shuts(path, status):
        return _Found(path, status, kind, "protected", link=kind == "link")
    if kind in ("link", "other"):
        return _Found(path, status, kind, "link" if kind == "link" else "special", link=kind == "link")
    if kind == "file" and status.st_nlink > 1:
        return _Found(path, status, kind, "hardlink")
    try:
        opened = platform.descend(parent, path, folder=kind == "dir")
    except PermissionError:
        return _Found(path, status, kind, "permission")
    try:
        after = os.fstat(opened)
        if not _same(status, after) or platform.kind(after) != kind or kind == "file" and after.st_nlink != 1:
            raise Refused(409, _CHANGED)
        _settled(fence, opened, path)
    except BaseException:
        os.close(opened)
        raise
    return _Found(path, after, kind, None, opened)


def _settled(fence: _Fence, opened: int, path: str) -> None:
    """開いたものが、今も求めた場所にあり、そこを除いていないか。"""
    real = platform.location(opened)
    if not os.fstat(opened).st_nlink:
        raise Refused(409, _CHANGED)  # 開いた後に、消されたか、別のものに替えられた。
    if platform.fold(real) != platform.fold(path) or fence.hides(real):
        raise Refused(404, _GONE)


def _walk(fence: _Fence, found: _Found, parts: Iterable[str], *, follow: bool) -> _Found:
    """found から 1 段ずつ進み、通り過ぎた段は閉じる。途中の段が読めなければ断り、最後の段は、読めない理由も返す。"""
    for part in parts:
        try:
            if found.closed:
                raise _shut(found.closed)
            if found.kind != "dir":
                raise Refused(404, _GONE)
            following = _step(fence, found.opened, os.path.join(found.path, part))
            if follow and following.closed == "link":
                following = _follow(fence, found, following)
        finally:
            if found.opened >= 0:
                os.close(found.opened)
        found = replace(following, trail=(*found.trail, found.path))
    return found


def _follow(fence: _Fence, folder: _Found, link: _Found) -> _Found:
    """folder の中のリンクの行き先を、ドライブなどのルートから開き直す。

    求めた行き先は手がかりにすぎず、開いてよいかは、ほかの段と同じに _step が決める。その間に差し替わったリンクは、たどらない。
    行き先が除いた場所かその中なら、中の有無によらず protected とし、行き先の種類などは返さない。ない場所と、通ってきたフォルダへ戻るものは、行き先を開けないリンクとして返す。
    見るのは最後の行き先だけで、除いた場所のリンクを経由しても、最後が除いていない場所なら開く。
    """
    link = replace(link, closed="link")
    real = Path(os.path.realpath(link.path))
    if platform.fold(str(real)) in map(platform.fold, (*folder.trail, folder.path)):
        return link
    try:
        found = _walk(fence, _step(fence, None, real.anchor), real.parts[1:], follow=False)
        if found.closed == "protected":
            raise _shut(found.closed)
    except PermissionError:
        return replace(link, closed="permission")
    except Refused as error:
        return replace(link, closed=error.closed) if error.closed in ("permission", "protected") else link
    except OSError:
        return link
    return replace(found, link=True)


@contextmanager
def _reach(shelf: _Shelf, name: str, parts: Sequence[str]) -> Iterator[_Found]:
    """登録先から進んだ先を、使う間だけ開いておく。"""
    root = shelf.roots.get(name)
    if root is None:
        raise Refused(404, _GONE)
    if isinstance(root, OSError):
        raise Refused(503, _BROKEN)
    found = _walk(shelf.fence, _step(shelf.fence, None, root), parts, follow=True)
    try:
        yield found
    finally:
        if found.opened >= 0:
            os.close(found.opened)


# --- 一覧 ---

def _when(status: os.stat_result) -> str | None:
    try:
        return datetime.fromtimestamp(status.st_mtime_ns / 1e9, UTC).isoformat(timespec="milliseconds")
    except (ValueError, OverflowError, OSError):
        return None


def _shown(name: str) -> str:
    return name.encode(errors="replace").decode()


def _natural(name: str) -> tuple[list[int | str], str]:
    """数字の並びを数として比べる（99 は 986 より前）。"""
    return [int(x) if i % 2 else x for i, x in enumerate(re.split("([0-9]+)", name.casefold()))], name


def _facts(found: _Found) -> dict[str, object]:
    return {"kind": found.kind, "is_link": found.link, "size": found.status.st_size if found.kind == "file" else None, "modified_at": _when(found.status)}


def _rows(fence: _Fence, folder: _Found) -> Iterator[tuple[str, _Found]]:
    """項目の名前と、並べるための情報。除いていないリンクは、行き先を開いて確かめる。"""
    for name, status in platform.entries(folder.opened, folder.path):
        path, kind = os.path.join(folder.path, name), platform.kind(status)
        found = _Found(path, status, kind, "protected" if fence.shuts(path, status) else None, link=kind == "link")
        if found.link and not found.closed:
            found = _follow(fence, folder, found)
            if found.opened >= 0:
                os.close(found.opened)
        yield name, found


def _row(folder: _Found, name: str, found: _Found) -> dict[str, object]:
    if not found.link:
        with suppress(OSError):  # 並べた後に消えたか、調べられない。並べたときの情報で答える。
            status = platform.inspect(folder.opened, found.path)
            found = replace(found, status=status, kind=platform.kind(status))
    kind, status, closed = found.kind, found.status, found.closed
    if closed != "protected" and (_shown(name) != name or not platform.nameable(name)):
        closed = "name"
    elif closed or found.link:
        pass
    elif kind in ("link", "other"):
        closed = "link" if kind == "link" else "special"
    elif kind == "file" and status.st_nlink > 1:
        closed = "hardlink"
    elif not platform.readable(folder.opened, found.path, folder=kind == "dir"):
        closed = "permission"
    return {"name": _shown(name), **_facts(found), "closed_reason": closed}


def _list(shelf: _Shelf, name: str, parts: list[str], options: dict[str, str]) -> dict[str, object]:
    offset, limit = _number(options, "offset", 0, MAX_NUMBER), _number(options, "limit", PAGE, MAX_PAGE, 1)
    sort, down, only = _choice(options, "sort", SORTS), _choice(options, "desc", _BOOL) == "true", _choice(options, "dirs_only", _BOOL) == "true"
    with _reach(shelf, name, parts) as folder:
        if folder.closed:
            raise _shut(folder.closed)
        if folder.kind != "dir":
            raise Refused(400, "フォルダではありません。中身は read で読んでください")
        rows = [row for row in _rows(shelf.fence, folder) if not only or row[1].kind in ("dir", "link")]
        rows.sort(key=lambda row: _natural(_shown(row[0])), reverse=down and sort == "name")
        if sort != "name":
            rows.sort(key=lambda row: row[1].status.st_size if sort == "size" else row[1].status.st_mtime_ns, reverse=down)
        rows.sort(key=lambda row: row[1].kind != "dir")
        items = [_row(folder, *row) for row in rows[offset:offset + limit]]
        _settled(shelf.fence, folder.opened, folder.path)  # 並べる間に、別のフォルダに替わっていないか。
    return {"total": len(rows), "offset": offset, "more": offset + limit < len(rows), "items": items}


# --- 中身 ---

def _media(head: bytes) -> str | None:
    for start, media in ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif")):
        if head.startswith(start):
            return media
    return "image/webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else None


def _format(head: bytes, *, whole: bool) -> tuple[str, str | None]:
    """名前は使わず、先頭だけで決める。形の崩れた文字が 1 割までなら、途中が文字化けしたログなどとみて text にする。"""
    if media := _media(head):
        return "image", media
    text = codecs.utf_8_decode(head, "replace", whole)[0]
    return "other" if "\0" in text or text.count("\ufffd") * 10 > len(text) else "text", None


def _take(body: BinaryIO, start: int, size: int) -> bytes:
    body.seek(start)
    data = body.read(size)
    if len(data) != size:
        raise Refused(409, _CHANGED)  # 読む間に縮んだ。
    return data


def _stamp(body: BinaryIO, status: os.stat_result, size: int) -> str:
    """大きさが size だったときの印。追記では変わらず、差し替えと書き直しではまず変わる。"""
    found = hashlib.blake2b(f"{status.st_dev}:{status.st_ino}:{size}:".encode(), digest_size=16)
    found.update(_take(body, 0, min(UNIT, size)))
    tail = min(TAIL, size)
    found.update(_take(body, size - tail, tail))
    return found.hexdigest()


def _follows(body: BinaryIO, status: os.stat_result, version: str) -> bool:
    """version のときと同じか、末尾に書き足しただけか。"""
    size, mtime, stamp = version.split(".")
    if status.st_size < int(size) or status.st_size == int(size) and status.st_mtime_ns != int(mtime):
        return False
    return _stamp(body, status, int(size)) == stamp


@contextmanager
def _content(found: _Found) -> Iterator[tuple[BinaryIO, dict[str, object]]]:
    """開いたものから読む。読み終えたときに、書き直されていれば断る。増えただけなら、増える前の分として正しい。"""
    status = found.status
    with os.fdopen(os.dup(found.opened), "rb") as body:
        kind, media = _format(_take(body, 0, min(UNIT, status.st_size)), whole=status.st_size <= UNIT)
        yield body, {"format": kind, "media": media,
                     "version": f"{status.st_size}.{status.st_mtime_ns}.{_stamp(body, status, status.st_size)}"}
        now = os.fstat(body.fileno())
        if now.st_size < status.st_size or now.st_size == status.st_size and now.st_mtime_ns != status.st_mtime_ns:
            raise Refused(409, _CHANGED)


def _stat(shelf: _Shelf, name: str, parts: list[str], options: dict[str, str]) -> dict[str, object]:
    with _reach(shelf, name, parts) as found:
        facts = {**_facts(found), "closed_reason": found.closed}
        if found.closed or found.kind != "file":
            return {**facts, "format": None, "media": None, "version": None}
        with _content(found) as (_, form):
            return {**facts, **form}


def _read(shelf: _Shelf, name: str, parts: list[str], options: dict[str, str]) -> dict[str, object]:
    offset, limit = _number(options, "offset", 0, MAX_NUMBER), _number(options, "limit", UNIT, MAX_READ, 1)
    version = options.get("version")
    if version is not None and not re.fullmatch(VERSION, version):
        raise Refused(400, "version には、前の応答の値をそのまま指定してください")
    with _reach(shelf, name, parts) as found:
        if found.closed:
            raise _shut(found.closed)
        if found.kind != "file":
            raise Refused(400, "フォルダです。中は list で読んでください")
        size = found.status.st_size
        with _content(found) as (body, form):
            if version is not None and not _follows(body, found.status, version):
                raise Refused(409, _CHANGED)
            if offset > size:
                raise Refused(400, "offset がファイルの大きさを超えています")
            data = _take(body, offset, min(limit, size - offset))
            if form["format"] == "text":  # 文字の途中で切らない。
                more = _take(body, offset + len(data), min(3, size - offset - len(data)))
                data += more[:next((i for i, byte in enumerate(more) if byte & 0xC0 != 0x80), len(more))]
        try:
            text, encoding = data.decode(), "utf-8"
        except UnicodeDecodeError:
            text, encoding = base64.b64encode(data).decode(), "base64"
        end = offset + len(data)
        return {"size": size, "modified_at": _when(found.status), **form, "offset": offset, "next_offset": end, "more": end < size,
                "encoding": encoding, "data": text}


# --- 受け口 ---

_BOOL = ("false", "true")
_Work = Callable[[_Shelf, str, list[str], dict[str, str]], dict[str, object]]
_WORKS: dict[str, tuple[_Work, frozenset[str]]] = {
    "list": (_list, frozenset({"offset", "limit", "sort", "desc", "dirs_only"})),
    "read": (_read, frozenset({"offset", "limit", "version"})),
    "stat": (_stat, frozenset()),
}


def _number(options: dict[str, str], name: str, default: int, most: int, least: int = 0) -> int:
    value = options.get(name, str(default))
    if not re.fullmatch("[0-9]{1,19}", value) or not least <= int(value) <= most:
        raise Refused(400, f"{name} は {least} 以上の整数で指定してください" + (f"（{most} まで）" if most != MAX_NUMBER else ""))
    return int(value)


def _choice(options: dict[str, str], name: str, choices: Sequence[str]) -> str:
    """省けば先頭。"""
    value = options.get(name, choices[0])
    if value not in choices:
        raise Refused(400, f"{name} は {'・'.join(choices)} のどれかで指定してください")
    return value


def _options(query: str, known: Iterable[str]) -> dict[str, str]:
    """HTTP の要求の行は 1 バイトを 1 文字にして届くので、元のバイトに戻してから UTF-8 として読む。+ は空白にしない。"""
    found = dict[str, str]()
    for part in query.split("&") if query else ():
        name, mark, value = part.partition("=")
        if not mark or name not in known or name in found:
            raise Refused(400, f"引数名に誤りか重複があります。指定できるのは {'・'.join(sorted(known))} です")
        try:
            found[name] = unquote_to_bytes(value.encode("latin-1")).decode()
        except UnicodeError:
            raise Refused(400, "引数を UTF-8 として読めません。% で符号化してください") from None
    return found


def failures(place: Environment) -> list[str]:
    """今の設定の誤り。全体の誤りか、使えない登録ごとの理由。"""
    shelf = _shelf(place)
    return [shelf.failure] if shelf.failure else [
        f"{name}: {found}" for name, found in shelf.roots.items() if isinstance(found, OSError)]


def _answer(operation: str, query: str, place: Environment | None) -> dict[str, object]:
    if operation == "roots":
        _options(query, ())
        shelf = _shelf(place) if place else _Shelf(_Fence(), {})
        return {"failure": shelf.failure or None,
                "items": [{"name": name, "failure": str(found) if isinstance(found, OSError) else None} for name, found in shelf.roots.items()]}
    work, known = _WORKS[operation]
    options = _options(query, known | {"path"})
    try:
        name, parts = _split(options.pop("path", ""))
    except ValueError:
        raise Refused(400, "path は「登録名:/相対パス」の形で指定してください。区切りは / で、.. などは使えません") from None
    if place is None:
        raise Refused(404, _GONE)
    shelf = _shelf(place)
    if shelf.failure:
        raise Refused(503, _BROKEN)
    try:
        return {"path": f"{name}:/{'/'.join(parts)}", **work(shelf, name, parts, options)}
    except (FileNotFoundError, NotADirectoryError):
        raise Refused(404, _GONE) from None
    except PermissionError:
        raise _shut("permission") from None
    except OSError:  # 文に場所が入り得るので、そのままは返さない。
        raise Refused(503, "ファイルを読めませんでした") from None


def answer(operation: str, query: str, place: Environment | None, *, visiting: bool) -> dict[str, object]:
    """operation は roots・list・read・stat。place がなければ何も公開しない。visiting は別のホストからの要求か。

    ディスクを待つので、操作ループの外で呼ぶ。断るときは Refused。
    """
    seats = _SEATS[visiting]
    if not seats.acquire(timeout=_PATIENCE):
        raise Refused(503, "ファイルの読み取りが混み合っています。少し待ってからやり直してください")
    try:
        return _answer(operation, query, place)
    finally:
        seats.release()
