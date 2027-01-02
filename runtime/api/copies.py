"""つないだ別のホストとの間で、ファイルを 1 つ写す（POST /files/copy）。

写すのは、いつも保存する側。相手の GET /files/read を分けて読み、全部そろってから名前を付ける。receive では手元が、send では頼んだ相手が保存する。
元を読めるかは、ほかの閲覧と同じに browse.py が決める。場所は、どちら側でも、呼び出し元の会話とホストから places.py が決め、要求では選べない。
"""
import json
import os
import re
from base64 import b64decode
from collections.abc import Callable, Iterator
from errno import EDQUOT, ENOSPC
from functools import partial
from pathlib import Path
from shutil import disk_usage
from threading import BoundedSemaphore
from typing import cast
from urllib.parse import quote

from runtime import Control
from runtime.browse import ROOT
from runtime.history import History
from runtime.owners import Refused
from runtime.partners import ID as PARTNER
from runtime.peers.relay import Failed
from runtime.places import Places
from .base import Error, Guest, Waiting, encode
from .spec import BASE, COPY, TASK_ID
from .validation import parse

OLD = "{peer} はファイルのコピーに対応していないため、保存していません。{peer} の鷺沢システムを更新してください"
_UNIT = 512 << 10  # 1 度に読む大きさ（バイト）。大きいほど往復の遅い回線で速いが、ほかの操作を待たせる。
_SEATS = BoundedSemaphore(4)  # このホストに同時に保存する数。中継の同時の数（peers/relay.py）を使い切らず、ほかの閲覧を通す。

Read = Callable[[str], Callable[[], tuple[int, bytes]]]  # 相手の API の場所を渡すと要求を積み、応答を待つ処理を返す。


def _shown(places: Places, path: Path) -> str:
    """閲覧の API で使う「登録名:/相対パス」。配置はどのホストでも同じなので、相手の場所にも使う。"""
    return f"{ROOT}:/data/{path.relative_to(places.root).as_posix()}"


def _pieces(read: Read, source: str, room: Path, going: Callable[[], bool]) -> Iterator[bytes]:
    """元のファイルを順に読む。読む間に変わったか、頼んだ側が待つのをやめたら、そこで断る。"""
    offset, version = 0, None
    while True:
        try:
            code, data = read(f"{BASE}/files/read?path={quote(source, safe='')}&offset={offset}&limit={_UNIT}")()
        except Failed as error:
            raise Failed(503, f"{error}。保存していません") from None
        found = json.loads(data)
        if code != 200:
            raise Refused(code, found)
        if version is None and disk_usage(room).free < found["size"]:
            raise OSError(ENOSPC, os.strerror(ENOSPC))
        if found["version"] != (version := version or found["version"]):
            raise Failed(409, "コピー中に元のファイルが変わったため、保存していません。書き込みが終わってからやり直してください")
        yield found["data"].encode() if found["encoding"] == "utf-8" else b64decode(found["data"])
        offset = found["next_offset"]
        if not going():
            raise Failed(503, "依頼元が応答を待つのをやめたため、保存していません")
        if not found["more"]:
            return


def _save(control: Control, read: Read, source: Path, path: str, folder: Path, going: Callable[[], bool]) -> tuple[int, bytes]:
    """相手の source の中の path を、手元の folder の直下に写す。"""
    places, name = control.conversations.places, path.rpartition("/")[2]
    if {"", ".", ".."} & set(path.split("/")):
        raise Failed(400, "path は / 区切りの相対パスで指定してください（例 render/曲.wav）。先頭や末尾の /、連続する /、. と .. は使えません")
    if not _SEATS.acquire(blocking=False):
        raise Failed(503, f"{control.name} でコピーが混み合っているため、保存していません。少し待ってからやり直してください")
    try:
        kept = control.conversations.files.keep(folder, name, _pieces(read, f"{_shown(places, source)}/{path}", places.runtime, going))
        size = kept.stat().st_size
    except Refused as error:
        return error.code, encode(error.body)
    except ValueError as error:  # 保存先の途中がリンク
        raise Failed(409, str(error)) from None
    except OSError as error:
        full = error.errno in (ENOSPC, EDQUOT)
        raise Failed(507 if full else 503, f"{control.name} の空き容量が足りないため、保存していません" if full else f"{control.name} にファイルを保存できませんでした") from None
    finally:
        _SEATS.release()
    return 201, encode({"host": control.name, "original_name": name, "name": kept.name, "renamed": kept.name != name, "size": size,
                        "path": _shown(places, kept), "absolute_path": str(kept)})


def receive(control: Control, host: str, path: str, instance: str, sender: History | None) -> Waiting:
    """相手側の場所から、手元の作業場所へ。sender がなければユーザー"""
    places, role, number = control.conversations.places, sender.role if sender else "", sender.number if sender else ""
    return Waiting(partial(_save, control, lambda target: control.peers.read(host, target, instance, sender),
                           places.visitor(control.name, role, number), path, places.room(role, number), lambda: True))


def send(control: Control, host: str, path: str, instance: str, sender: History | None) -> Callable[[], tuple[int, bytes]]:
    """手元の作業場所から、相手側の場所へ。相手に取りに来てもらい、その結果を待つ処理を返す。"""
    places, role, number = control.conversations.places, sender.role if sender else "", sender.number if sender else ""
    wait = control.peers.copy(host, f"{BASE}{COPY}", instance, sender, encode({"number": number, "path": path}))

    def settle() -> tuple[int, bytes]:
        try:
            return wait()
        except Failed as error:
            if error.code not in (502, 504):  # 相手に届いていない。
                raise
            raise Failed(error.code, f"{error}。保存できたか分かりません。送り直す前に GET /files/list?host={host}&"
                                     f"path={_shown(places, places.visitor(control.name, role, number))} で保存先を確認してください") from None
    return settle


def fetch(control: Control, guest: Guest, data: bytes, going: Callable[[], bool]) -> Waiting:
    """相手の send を受けて、相手の作業場所からこちらへ取りに行く。guest のホストは認証済みの接続から、会話と役割は相手のランタイムが決めたもの"""
    body = cast(dict[str, str], parse(data, {"number": "text", "path": "string"}))
    shape = {"partner": PARTNER, "worker": TASK_ID["pattern"], "reviewer": TASK_ID["pattern"]}.get(guest.role, re.escape(guest.conversation))
    if not re.fullmatch(shape, body["number"]):
        raise Error(400, "コピー元の作業場所の識別子が役割に合いません")
    places = control.conversations.places
    return Waiting(partial(_save, control, lambda target: control.peers.read(guest.host, target, "", None),
                           places.room(guest.role, body["number"]), body["path"], places.visitor(guest.host, guest.role, body["number"]), going))
