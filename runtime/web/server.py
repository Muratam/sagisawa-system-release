"""画面の配信と API の中継をする HTTP サーバー。ランタイムとは別のプロセスで、ランタイムが止まっていても動く。

起動の引数、経路、本人確認は readme.md。記録（標準エラー）には、決まった経路と状態コードだけを残す。
"""
import argparse
import json
import os
import re
import signal
import socket
import sys
from collections.abc import Callable, Sequence
from email.message import Message
from hashlib import sha256
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
from socketserver import BaseServer, TCPServer, ThreadingMixIn
from threading import BoundedSemaphore, Event
from typing import Any

if not __package__:  # ファイルとして実行すると、このフォルダが検索の先頭になる。
    sys.path[0] = str(Path(__file__).resolve().parents[2])

from runtime import platform
from runtime.config import web_port
from runtime.web import gateway, loopback
from runtime.web.gateway import Body, Refused, Write

type Check = Callable[[socket.socket, str, Message], None]

API = "api/"
OWN = "v1/"
AWAY = re.compile(rf"peers/({gateway.PEER})/v1/(.*)")  # 別のホスト
ENTRIES = {"": "index.html", "index.html": "index.html", "elements.js": "elements.js", "partner.js": "partner.js", "stream.js": "stream.js"}
ASSET = re.compile(r"assets/([A-Za-z0-9_-][A-Za-z0-9_.-]*)")
TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp",
    ".jpg": "image/jpeg", ".ico": "image/x-icon", ".woff2": "font/woff2", ".wasm": "application/wasm",
}
PACKABLE = ".html", ".js", ".css", ".json", ".svg", ".wasm"
MAX_BODY = 256 * 1024
MAX_AWAY = 12  # 別のホストを待つ要求。超えたらすぐ断り、手元の分（26）を残す。
SLOTS = BoundedSemaphore(26 + MAX_AWAY)  # 同時に処理する要求。超えた分はソケットの待ち列で待つ。
AWAYS = BoundedSemaphore(MAX_AWAY)
HEADERS = {
    "Vary": "Accept-Encoding",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
CLOSED = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
ANSWER = {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Content-Security-Policy": CLOSED}
# localhost の画面のもの。ポータルの中の部品には、ポータルのページの CSP が効く。
# unsafe-inline は Shadow DOM の <style> と Mermaid の SVG の中のスタイル、blob: は Mermaid の図と添付、data: は CSS の中の小さな画像。
PAGE = f"{CLOSED}; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'"


def takes_gzip(headers: Message) -> bool:
    """ブラウザが gzip を受け取れるか。"""
    for part in ",".join(headers.get_all("Accept-Encoding", [])).split(","):
        name, _, weight = part.partition(";")
        if name.strip().lower() == "gzip":
            return not re.fullmatch(r"\s*q\s*=\s*0(?:\.0*)?\s*", weight, re.IGNORECASE)
    return False


def known(method: str, route: str) -> bool:
    """通す API か。記録に残してよい経路の判定も兼ねる。"""
    if route in ("health", "peers"):
        return method == "GET"
    if away := AWAY.fullmatch(route):
        return gateway.rule_of(method, away[2]) is not None
    return route.startswith(OWN) and gateway.rule_of(method, route.removeprefix(OWN)) is not None


def parse(raw: bytes) -> Body:
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise Refused(400, "JSON の本文が正しくありません")
    return body


def load(dist: Path, *names: str) -> bytes:
    """成果物のファイル。dist はリンクでもよく、要求のたびにたどる。その下のリンクはたどらない。切り替わっても、開いたものを読み終える。"""
    with os.fdopen(platform.open_beneath(dist, *names), "rb") as file:
        return file.read()


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # nginx は本文をためてから送るので、途中で止まる接続は待たない。
    server: "Server"
    shown = ""  # 記録に残す経路
    gzip = False  # 大きな応答を圧縮して返す要求か

    def do_GET(self) -> None:
        self.server.waiting.discard(self.connection)
        path, _, query = self.path.partition("?")
        base = self.server.base
        place = path.removeprefix(base) if path.startswith(base) else "?"  # ? は、どの経路にも当たらない。
        route = place.removeprefix(API) if place.startswith(API) else None
        if route is not None and known(self.command, route):
            self.shown = base + API + AWAY.sub(r"peers/-/v1/\2", route)  # ホストの名前は要求が決めるので、記録に残さない。
        # 添付の中身（…/data）は、画像などがもう圧縮されているので除く。
        self.gzip = self.command == "GET" and not path.endswith("/data") and takes_gzip(self.headers)
        try:
            raw = self._read()
            if self.command == "GET" and route == "health":  # 見回り用。だれにでも同じ答えを返す。
                return self._reply(200, {"ok": True})
            self.server.check(self.connection, self.command, self.headers)
            if route is not None:
                self._answer(route, query, raw)
            elif self.command == "GET":
                self._show(place)
            else:
                raise Refused(404, "指定されたページまたはファイルが見つかりません")
        except Refused as error:
            self._reply(error.status, {"error": str(error)})

    do_POST = do_PUT = do_GET

    def _answer(self, route: str, query: str, raw: bytes | None) -> None:
        if not known(self.command, route):
            raise Refused(404, "指定された操作はこの画面からは使えません")
        body = None
        if self.command != "GET":
            if self.headers.get_content_type() != "application/json":
                raise Refused(415, "JSON だけを受け付けます")
            if raw is None:
                raise Refused(413, "本文が大きすぎます")
            body = parse(raw)
        if route == "peers":
            if query:
                raise Refused(400, "クエリが正しくありません")
            return self._reply(200, gateway.peers())
        if not (away := AWAY.fullmatch(route)):
            return gateway.relay(self.command, route.removeprefix(OWN), query, self.headers, body, self.gzip, self._start)
        if not AWAYS.acquire(blocking=False):
            raise Refused(503 if self.command == "GET" else 424, "別のホストへの操作が混み合っています。少し待ってからやり直してください")
        try:
            gateway.forward(away[1], self.command, away[2], query, self.headers, body, self.gzip, self._start)
        finally:
            AWAYS.release()

    def _show(self, place: str) -> None:
        """画面のファイル。決めた入口は毎回確かめさせ、名前にハッシュの付く assets は長く持たせる。"""
        entry, asset = ENTRIES.get(place), ASSET.fullmatch(place)
        name = entry or (asset[1] if asset else "")
        kind = Path(name).suffix
        if kind not in TYPES:
            raise Refused(404, "指定されたページまたはファイルが見つかりません")
        try:
            data = load(self.server.dist, *([entry] if entry else ["assets", name]))
        except OSError:
            raise Refused(503, "画面のファイルがありません") if entry else Refused(404, "指定されたページまたはファイルが見つかりません") from None
        headers = {"Content-Type": TYPES[kind], "Content-Security-Policy": PAGE, "ETag": f'W/"{sha256(data).hexdigest()[:32]}"',
                   "Cache-Control": "no-cache" if entry else "private, max-age=31536000, immutable"}
        if headers["ETag"] in re.split(r"\s*,\s*", self.headers.get("If-None-Match", "").strip()):
            self._start(304, None, headers=headers)
        else:
            self._send(200, data, headers, packable=kind in PACKABLE)

    def _read(self) -> bytes | None:
        """本文のバイト列。上限を超えたら捨てて None。読み残して閉じると、nginx に答えが届かないことがある。"""
        given = self.headers.get("Content-Length") or "0"
        if not (given.isascii() and given.isdigit()):
            raise Refused(400, "本文の長さが正しくありません")
        size = int(given)
        if size <= MAX_BODY:
            return self.rfile.read(size)
        while size > 0 and (part := self.rfile.read(min(size, 64 * 1024))):
            size -= len(part)
        return None

    def _reply(self, status: int, body: object) -> None:
        self._send(status, json.dumps(body, ensure_ascii=False).encode(), ANSWER)

    def _send(self, status: int, data: bytes, headers: dict[str, str], *, packable: bool = True) -> None:
        pack = self.gzip and packable and status == 200 and len(data) >= gateway.GZIP_MIN
        if pack:
            data = gateway.squeeze([data])
        self._start(status, len(data), pack, headers)(data)

    def _start(self, status: int, size: int | None, packed: bool = False, headers: dict[str, str] = ANSWER) -> Write:
        """見出しを送り、中身を書く関数を返す。size が None なら、中身がない。"""
        self.send_response(status)
        for name, value in {**HEADERS, **headers}.items():
            self.send_header(name, value)
        if packed:
            self.send_header("Content-Encoding", "gzip")
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.end_headers()
        return self.wfile.write

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """HTTP として読めない要求とほかのメソッド。標準の答えは要求の一部を含むので使わない。"""
        self.close_connection = True
        self._reply(int(code), {"error": "要求を受け付けられません"})

    def version_string(self) -> str:
        return "sagisawa-system"

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if not self.shown:
            if int(code) >= 400:
                print("-", int(code), file=sys.stderr, flush=True)
        elif int(code) != 200 or self.command != "GET":  # 画面が繰り返す読み取りは、失敗だけを残す。
            print(self.command, self.shown, int(code), file=sys.stderr, flush=True)

    def log_message(self, format: str, *args: object) -> None:
        pass  # 要求の中身を含むことがある。


class Server(ThreadingMixIn, TCPServer):
    """受け取った待ち受けのソケットで動く。止めるときは、処理中の要求を待つ。"""
    timeout = 1

    def __init__(self, listener: socket.socket, base: str, dist: Path, check: Check) -> None:
        BaseServer.__init__(self, listener.getsockname(), Handler)  # TCPServer のものは、使わない TCP のソケットを作る。
        self.socket, self.base, self.dist, self.check = listener, base, dist, check
        self.waiting = set[Any]()  # 要求がまだ届いていない接続。ブラウザは、使うか分からない接続を先に開いておく。

    def process_request(self, request: Any, client_address: Any) -> None:
        SLOTS.acquire()
        self.waiting.add(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.waiting.discard(request)
            SLOTS.release()

    def server_close(self) -> None:
        for request in list(self.waiting):
            try:
                request.shutdown(socket.SHUT_RD)
            except OSError:
                pass  # 先に閉じた。
        super().server_close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """例外の文には要求の中身が入ることがあるので、種類だけを残す。"""
        print("異常", type(sys.exception()).__name__, file=sys.stderr, flush=True)


def serve(servers: Sequence[Server]) -> None:
    """終了のシグナルまで動く。"""
    stopping = Event()
    for number in {*platform.STOPS, signal.SIGTERM}:
        signal.signal(number, lambda *_: stopping.set())
    with DefaultSelector() as poll:
        for server in servers:
            poll.register(server, EVENT_READ)
        while not stopping.is_set():
            for key, _ in poll.select(1):
                assert isinstance(key.fileobj, Server)
                key.fileobj.handle_request()
    for server in servers:
        server.server_close()


def local(dist: Path, base: str = "/") -> list[Server]:
    """localhost で待つサーバー。設定の誤りとポートの重複は OSError。"""
    return [Server(each, base, dist.absolute(), loopback.check) for each in loopback.listen(web_port())]


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="鷺沢システムの画面を配信し、API への要求を中継します。引数の説明は runtime/web/readme.md にあります。")
    parser.add_argument("--dist", type=Path, required=True, help="画面の成果物のフォルダ。なくても API は動く")
    parser.add_argument("--base", default="/", help="配置先のベースパス。/ で始めて / で終える（既定は /）")
    parser.add_argument("--systemd", action="store_true",
                        help="systemd から受け取ったソケットで待ち、nginx が確かめたユーザーだけを通す（Linux）。省くと、localhost の [web] port で待つ")
    args = parser.parse_args(arguments)
    if not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*", args.base):
        parser.error("--base は、/ で始めて / で終えてください")
    try:
        if args.systemd:
            if sys.platform != "linux":
                raise OSError("--systemd は Linux だけで使えます")
            from runtime.web import nginx

            servers = [Server(each, args.base, args.dist.absolute(), nginx.check) for each in nginx.listen()]
        else:
            servers = local(args.dist, args.base)
    except OSError as error:
        print(f"鷺沢システムの Web サーバー: {error}", file=sys.stderr)
        return 1
    serve(servers)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
