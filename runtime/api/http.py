import re
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from runtime import Control, platform
from runtime.client import INSTANCE_HEADER
from runtime.events import shown
from .base import Error, Stream, Waiting, encode
from .routes import STRAY, choose_host, dispatch, forward
from .validation import check_size


def _response(code: int, data: bytes) -> bytes:
    return (f"HTTP/1.0 {code} {BaseHTTPRequestHandler.responses.get(code, ('',))[0]}\r\nContent-Type: application/json\r\n"
            f"Cache-Control: no-store\r\nContent-Length: {len(data)}\r\n\r\n").encode() + data


class Server(platform.LocalServer):
    # 画面の同時取得を受け付けてから順番に処理する。
    request_queue_size = socket.SOMAXCONN

    def __init__(self, path: Path, control: Control) -> None:
        self.control = control
        self._streams = set[Thread]()
        self._waits = set[Thread]()
        self._closing = Event()
        super().__init__(str(path), Handler, bind_and_activate=False)

    def shutdown_request(self, request: socket.socket | tuple[bytes, socket.socket]) -> None:
        # SSE は platform.take で受け取った接続で送信を続けるため、共有する書き込み側を shutdown しない。
        assert isinstance(request, socket.socket)
        request.close()

    def stream(self, connection: socket.socket, cursor: int) -> None:
        self._streams = {t for t in self._streams if t.is_alive()}
        sender = platform.take(connection)
        thread = Thread(target=self._send, args=(sender, cursor))
        try:
            thread.start()
        except BaseException:
            sender.close()
            raise
        self._streams.add(thread)

    def _send(self, sender: socket.socket, cursor: int) -> None:
        with sender:
            try:
                while (batch := self.control.events.wait(cursor)) is not None:
                    if not batch:
                        sender.sendall(b": keep-alive\n\n")
                    for event in batch:
                        if self._closing.is_set():
                            return
                        cursor += 1
                        sender.sendall(b"id: %d\ndata: %b\n\n" % (cursor, encode(shown(event))))
            except OSError:
                pass  # 切断・送信タイムアウト。最後に読めた番号から再接続できる。

    def relay(self, connection: socket.socket, waiting: Waiting) -> None:
        """別のホストと Chrome の応答、ファイルの閲覧、配信の変化を、操作ループの外で待って返す。配信の変化のほかは、同時の数をそれぞれの側で限ってある。"""
        self._waits = {t for t in self._waits if t.is_alive()}
        sender = platform.take(connection)
        thread = Thread(target=self._relay, args=(sender, waiting), daemon=True)
        thread.start()
        self._waits.add(thread)

    def _relay(self, sender: socket.socket, waiting: Waiting) -> None:
        with sender:
            code, data = waiting.answer()
            try:
                sender.settimeout(30)  # 大きな応答を、呼んだ側が読み終えるまで
                sender.sendall(_response(code, data))
            except OSError:
                waiting.missed()

    def close_streams(self) -> None:
        self._closing.set()
        self.control.events.close()
        for thread in self._streams:
            thread.join()
        # 別のホストと Chrome との通信は先に閉じてあり、待っている分は断りの応答を返すだけ。
        due = monotonic() + 3
        for thread in self._waits:
            thread.join(max(0, due - monotonic()))


@contextmanager
def listen(path: Path, control: Control) -> Iterator[Server]:
    # runtime の排他ロック取得後。接続を許可する前に所有者専用にする。
    with Server(path, control) as server:
        platform.clear(path)
        server.server_bind()
        try:
            platform.protect(path)
            server.server_activate()
            yield server
        finally:
            server.close_streams()
            path.unlink(missing_ok=True)


class Handler(BaseHTTPRequestHandler):
    timeout = 2
    raw_requestline: bytes  # mypy が型を決められないので書く。

    def log_message(self, format: str, *args: object) -> None:
        pass

    def parse_request(self) -> bool:
        """符号化していない日本語を % で符号化する。標準の処理は、UTF-8 の途中の 0x85 と 0xA0（「全」や「ム」など）を空白とみなして行を切る。"""
        self.raw_requestline = re.sub(rb"[\x80-\xff]", lambda found: b"%%%02X" % found[0][0], self.raw_requestline)
        return super().parse_request()

    def _reply(self, code: int, result: object, allow: str = "") -> None:
        data = encode(result)
        self.send_response_only(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if allow:
            self.send_header("Allow", allow)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._reply(code, {"error": self.responses[code][0]})

    def _body(self) -> bytes:
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) > 1:
            raise Error(400, "本文の長さが不正です")
        length = lengths[0] if lengths else "0"
        if not re.fullmatch("[0-9]{1,10}", length):
            raise Error(400, "本文の長さが不正です")
        size = int(length)
        check_size(size)
        if size and self.headers.get_content_type() != "application/json":
            raise Error(415, "application/json を指定してください")
        data = self.rfile.read(size)
        if len(data) != size:
            raise Error(400, "本文が不足しています")
        return data

    def _handle(self) -> None:
        assert isinstance(self.server, Server)
        try:
            control = self.server.control
            body = self._body()  # 読み残して閉じると、書いている途中の相手に、断る理由が届かない。
            instances = self.headers.get_all(INSTANCE_HEADER, [])
            instance = instances[0] if instances else ""
            peer = platform.peer(self.connection)
            try:
                job = control.jobs.calling_job(peer)
                caller = job.origin if job else None
            except PermissionError as error:
                raise Error(403, str(error)) from None
            away, target, own = choose_host(control, self.command, self.path, instance, lambda: (
                job is None and not platform.inside(peer) and platform.personal(self.connection)))
            known = STRAY if caller is None and platform.inside(peer) else caller
            # 別のホストを使うなら、起動識別子もそのホストのもの。相手が確かめる。
            if len(instances) > 1 or instances and not away and instance != control.instance:
                raise Error(409, "ランタイムの起動識別子が一致しません")
            if away:
                code, result = forward(control, away, self.command, target, body, instance, known, own=own, job=job.number if job else None)
            else:
                code, result = dispatch(control, self.command, target, body, self.headers.get("Last-Event-ID"), known,
                                        calling_job=job.number if job and caller else None)
        except Error as error:
            self._reply(error.code, {"error": str(error)}, error.allow)
        except TimeoutError:
            self.send_error(408)
        except Exception:
            self.send_error(500)
        else:
            if isinstance(result, Stream):
                self.send_response_only(code)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.server.stream(self.connection, result.cursor)
            elif isinstance(result, Waiting):
                self.server.relay(self.connection, result)
            else:
                self._reply(code, result)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _handle
