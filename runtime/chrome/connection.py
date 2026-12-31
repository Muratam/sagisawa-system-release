"""拡張との接続。拡張の電文は、Chrome が起動する native/host.py がそのままこのソケットに流す。

電文は Native Messaging と同じ形で、4 バイトの長さと JSON。
つなぐとき: 拡張から {"hello": 拡張の版, "stops": 前に聞いた緊急停止の回数か null}。返事は {"hello": このホストの名前} か {"refused": "busy" か "stopped"}
つないだ後: 拡張へ操作 {"id", "owner", "operation", "arguments", "act"}。act は、履歴の番号（history.py）。0 なら控えない。応答は {"id", "result"} か {"id", "error", "more"} で、控えた状況（note）を添える。本人が切るときは {"bye"} か {"stop": true}
緊急停止だけの短い接続: 拡張から {"stop": true（止める）・false（解除）・null（尋ねる）}。つないでいる Chrome とは別に、いつでも受け付ける。
渡す先を尋ねるだけの短い接続: 拡張から {"receivers": 今グループのある会話 [{"owner", "title", "who"}]}。返事は {"receivers": [{"owner", "title", "who"}]}（receivers.py の listing）
ほかの最初の返事には、どれも {"stopped": 緊急停止中か, "stops": 緊急停止の回数} を添える。
"""
import json
import socket
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import asdict, dataclass
from math import inf
from pathlib import Path
from socketserver import BaseRequestHandler, ThreadingMixIn
from struct import Struct
from threading import Lock, Thread
from time import monotonic
from typing import Any

from runtime import platform

_SIZE = Struct("=I")
_MAX = 1024 * 1024  # Chrome が受け取る 1 通の上限。超えると接続ごと切られる。
_SEND, _ANSWER = 5, 30  # 書き込みと応答を待つ秒数。合わせて runtime_api の 60 秒より短くする。

Receivers = Callable[[list[dict[str, str]]], list[dict[str, str]]]  # receivers.py の listing


@dataclass(frozen=True)
class Halt:
    """緊急停止。回数は、止まっている間に気づかなかった Chrome が、解除の後に本人の「接続」なしで戻るのを断るため。"""
    stopped: bool = False
    stops: int = 0


class Cut(Exception):
    """つながっていないか、応答の前に切れた。"""

    def __init__(self, state: str, *, sent: bool) -> None:
        super().__init__(state)
        self.state = state
        self.sent = sent


class TooLarge(Exception):
    """1 通の上限を超える操作。送っていない。"""


def _read(connection: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        try:
            part = connection.recv(min(size - len(data), 65536))
        except TimeoutError:
            continue  # 時間を限るのは書き込みだけ。
        if not part:
            raise EOFError
        data += part
    return bytes(data)


def _receive(connection: socket.socket) -> dict[str, Any]:
    found = json.loads(_read(connection, *_SIZE.unpack(_read(connection, _SIZE.size))))
    if not isinstance(found, dict):
        raise ValueError
    return found


class _Server(ThreadingMixIn, platform.LocalServer):
    daemon_threads = True

    def __init__(self, address: Path, connection: "Connection") -> None:
        self._connection = connection
        super().__init__(str(address), BaseRequestHandler, bind_and_activate=False)

    def finish_request(self, request: Any, client_address: Any) -> None:
        self._connection.attend(request)


class Connection:
    """同時に 1 つの Chrome とだけつなぐ。後から来た方は断り、先の方が切れるまで待たせる。"""

    def __init__(self, name: str, halt: Halt, save: Callable[[Halt], None], receivers: Receivers) -> None:
        self._name = name
        self._halt, self._save = halt, save
        self._receivers = receivers
        self._server: _Server | None = None
        self._lock = Lock()
        self._sending = Lock()
        self._socket: socket.socket | None = None
        self._state, self._version = "disconnected", ""
        self._count = 0
        self._waiting = dict[int, Future[dict[str, Any]]]()

    def start(self, address: Path) -> None:
        """ランタイムの排他ロックを取った後に呼ぶ。"""
        server = _Server(address, self)
        platform.clear(address)
        server.server_bind()
        platform.protect(address)
        server.server_activate()
        self._address, self._server = address, server
        Thread(target=server.serve_forever, daemon=True).start()

    def close(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        with self._lock:
            if self._socket is not None:
                platform.hang_up(self._socket)
        self._drop("disconnected")
        self._server.server_close()
        self._address.unlink(missing_ok=True)

    @property
    def state(self) -> tuple[str, str]:
        """接続の状態と、拡張の版。"""
        with self._lock:
            return "stopped" if self._halt.stopped else self._state, self._version

    def _send(self, connection: socket.socket, message: dict[str, object]) -> None:
        data = json.dumps(message).encode()
        if len(data) > _MAX:
            raise TooLarge
        with self._sending:
            try:
                connection.sendall(_SIZE.pack(len(data)) + data)
            except OSError:
                platform.hang_up(connection)  # 途中まで書いた電文の続きは送れない。
                raise

    def ask(self, message: dict[str, object], due: float = inf) -> dict[str, Any]:
        """応答を待つ。つながっていないか途中で切れたら Cut、時間内に届かなければ TimeoutError。"""
        reply = Future[dict[str, Any]]()
        with self._lock:
            if self._halt.stopped or (connection := self._socket) is None:
                raise Cut("stopped" if self._halt.stopped else self._state, sent=False)
            self._count += 1
            number = self._count
            self._waiting[number] = reply
        try:
            with suppress(OSError):  # 切れたことは、読む側が reply に伝える。
                self._send(connection, {"id": number, **message})
            return reply.result(max(0, min(_ANSWER, due - monotonic())))
        finally:
            with self._lock:
                self._waiting.pop(number, None)

    def attend(self, connection: socket.socket) -> None:
        """1 つの接続を、切れるまで受け持つ。"""
        connection.settimeout(_SEND)
        with suppress(OSError, EOFError, ValueError, KeyError):
            first = _receive(connection)
            if "receivers" in first:
                self._send(connection, {"receivers": self._receivers(first["receivers"])})
                return
            if "stop" in first:
                if first["stop"] is not None:
                    self._switch(first["stop"] is True)
                self._send(connection, asdict(self._halt))
                return
            version = str(first["hello"])
            with self._lock:
                halt = self._halt
                refused = ("stopped" if halt.stopped or first["stops"] not in (None, halt.stops)
                           else "busy" if self._socket is not None else "")
                if not refused:
                    self._socket, self._state, self._version = connection, "connected", version
            if refused:
                self._send(connection, {"refused": refused, **asdict(halt)})
                return
            left = "disconnected"
            try:
                self._send(connection, {"hello": self._name, **asdict(halt)})
                while not {"bye", "stop"} & (message := _receive(connection)).keys():
                    with self._lock:
                        reply = self._waiting.pop(message["id"], None)
                    if reply is not None:
                        reply.set_result(message)
                left = "off"
                if "stop" in message:
                    self._switch(True)
            finally:
                self._drop(left)

    def _switch(self, stopped: bool) -> None:
        """緊急停止か、その解除。止めるときは、どの Chrome とつながっていても切る。待っている操作は _drop が失敗にする。"""
        with self._lock:
            if stopped != self._halt.stopped:
                self._halt = Halt(stopped, self._halt.stops + stopped)
                self._save(self._halt)
                self._state = "off"
            if stopped and self._socket is not None:
                platform.hang_up(self._socket)

    def _drop(self, state: str) -> None:
        with self._lock:
            self._socket, self._state, self._version = None, state, ""
            waiting = list(self._waiting.values())
            self._waiting.clear()
            state = "stopped" if self._halt.stopped else state
        for reply in waiting:
            reply.set_exception(Cut(state, sent=True))
