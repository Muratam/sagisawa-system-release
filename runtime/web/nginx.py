"""nginx 経由の入口。systemd から待ち受けのソケットを受け取り、nginx が確かめたユーザーだけを通す。Linux だけで使う。"""
import sys

assert sys.platform == "linux"  # 型の検査を、Linux のときだけにする。

import os
import pwd
import socket
import struct
from email.message import Message
from urllib.parse import unquote, urlsplit

from .gateway import Refused

USER = "www-data"  # 接続してよい OS ユーザー（nginx のワーカー）


def listen() -> list[socket.socket]:
    """systemd から受け取った待ち受けのソケット（sd_listen_fds と同じ約束）。"""
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise OSError("--systemd は、systemd のソケット起動で動かしてください（runtime/web/readme.md）")
    return [socket.socket(fileno=3)]


def _from_nginx(connection: socket.socket) -> bool:
    """接続してきたプロセスの OS ユーザーを、カーネルの情報で確かめる。"""
    _, user, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return bool(user == pwd.getpwnam(USER).pw_uid)


def _owner(headers: Message) -> bool:
    """関所が確かめたメールが、nginx の設定にあるユーザーのメールと同じか。どちらかが空か、1 つでなければ通さない。"""
    got, want = headers.get_all("X-Sagisawa-Email", []), headers.get_all("X-Sagisawa-Expected-Email", [])
    if len(got) != 1 or len(want) != 1:
        return False
    email = got[0].strip().lower()
    return bool(email) and email == unquote(want[0]).strip().lower()


def _restricted(headers: Message) -> bool:
    """見る役の表示か。前段のサイトが表示の切り替えに使うクッキー sagisawa_view が friend か public なら真。値を囲む引用符は外して比べる。"""
    for cookie in headers.get_all("Cookie", []):
        for part in cookie.split(";"):
            name, _, value = part.partition("=")
            if name.strip() == "sagisawa_view" and value.strip().removeprefix('"').removesuffix('"') in ("friend", "public"):
                return True
    return False


def _same_origin(headers: Message) -> bool:
    """画面と同じオリジンからの書き込みか。Sec-Fetch-Site があれば same-origin に限る。Origin があればホストとポートを Host と比べ、なければ Sec-Fetch-Site が要る。"""
    site, origin = headers.get("Sec-Fetch-Site"), headers.get("Origin")
    if site is not None and site != "same-origin":
        return False
    if origin is None:
        return site == "same-origin"
    try:
        sent = urlsplit(origin).netloc.lower()
    except ValueError:
        return False
    return bool(sent) and sent == (headers.get("Host") or "").strip().lower()


def check(connection: socket.socket, method: str, headers: Message) -> None:
    if not _from_nginx(connection) or not _owner(headers):
        raise Refused(403, "この画面を使えません")
    if _restricted(headers):
        raise Refused(403, "見る役では使えません")
    if method != "GET" and not _same_origin(headers):
        raise Refused(403, "画面と同じオリジンからの書き込みだけを受け付けます")
