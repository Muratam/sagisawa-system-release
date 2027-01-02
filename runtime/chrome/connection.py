"""拡張との接続。拡張の電文は、Chrome が起動する native/host.py がそのままこのソケットに流す。

電文は Native Messaging と同じ形で、4 バイトの長さと JSON。
つなぐとき: 拡張から {"hello": 拡張の版, "profile", "stops"}。返事は {"hello": このホストの名前} か {"refused": "busy" か "stopped"}。stops と stopped は、前の版の緊急停止を引き継ぐためだけに使う（Past）
つないだ後: 拡張へ操作 {"id", "owner", "operation", "arguments", "act", "request"}。act は、履歴の番号（history.py）。0 なら控えない。request は、ユーザーに尋ねるときの番号（runtime/requests.py）。応答は {"id", "result"} か {"id", "error", "more"} で、控えた状況（note）を添える。ユーザーが止めるときは {"bye"}
ユーザーに尋ねていることか答えが変わったとき: 拡張から {"id": 0, "asks": [{"request", "owner", "result"}]}。番号のある依頼の全部で、つないだ直後にも届く。尋ねた分は、その操作の応答より先に届く。
配信（runtime/streaming/）: 拡張へ {"stream": {"from": 管理するホスト。手元なら空, "want"}}、拡張から {"id": 0, "stream": {"from", "have"}}。want は変わるたびと一定の間隔で、have は want を受けるたびと変わるたびに届く。
一覧などの取得の扱いが変わったときと、つないだ直後: 拡張から {"id": 0, "lookups": {"tabs"（全タブ一覧）・"history"（閲覧履歴）・"attach"（未割当のタブ）: {"choice": "deny"・"ask"・"always", "granted": Chrome の権限があるか}}}
管理用の接続（runtime/pc/）: 拡張から {"manage": 1, "version", "profile"}。profile は、拡張がプロファイルごとに決めた印で、hello にも付く。停止中も続く。
　返事は {"manage": {"name": このホストの名前, "receivers": true}}。receivers は、下の ask に答える版の印。その後は、拡張から {"id": 0, "state"}（変わるたびに全部）、
　拡張へ {"id", "manage": 名前, "arguments"}、応答は {"id", "result"} か {"id", "error", "more"}。この接続に操作は流れず、操作の接続に manage は流れない。
　拡張の画面でユーザーが担当を選ぶとき: 拡張から {"ask": 名前, "number", "arguments"}、返事は {"answer": number, "result"} か {"answer": number, "error": true}。名前と中身は receivers.py の answer にある。
"""
import json
import re
import socket
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, replace
from math import inf
from pathlib import Path
from socketserver import BaseRequestHandler, ThreadingMixIn
from struct import Struct
from threading import Lock, Thread
from time import monotonic
from typing import Any, cast

from runtime import platform

_SIZE = Struct("=I")
PROFILE = "[0-9a-f]{8}"  # 拡張がプロファイルごとに決める印
_MAX = 1024 * 1024  # Chrome が受け取る 1 通の上限。超えると接続ごと切られる。
_SEND, _ANSWER = 5, 30  # 書き込みと応答を待つ秒数。合わせて runtime_api の 60 秒より短くする。

_MANAGE = 12  # 管理の要求の応答を待つ秒数

Report = Callable[[Sequence[Mapping[str, Any]]], None]  # requests.py の report


@dataclass(frozen=True)
class Past:
    """起動をまたいで残すもの。

    asker は、最後に操作の接続をしたプロファイル。ユーザーに尋ねている依頼はその分だけなので、つながっていない間に止められたときに、依頼を終える。
    stops は、前の版にあった緊急停止の回数。そのとき動いていなかった Chrome は止まったことを知らないので、前に聞いた回数が違えば断り、停止にさせる。
    """
    asker: str = ""
    stops: int = 0


class Cut(Exception):
    """つながっていないか、応答の前に切れた。"""

    def __init__(self, state: str, *, sent: bool) -> None:
        super().__init__(state)
        self.state = state
        self.sent = sent


class TooLarge(Exception):
    """1 通の上限を超える操作。送っていない。"""


class Line:
    """拡張との 1 本の接続。要求に番号を付けて送り、応答を待つ。"""

    def __init__(self, connection: socket.socket) -> None:
        self._socket = connection
        self._sending, self._lock = Lock(), Lock()
        self._count = 0
        self._waiting = dict[int, Future[dict[str, Any]]]()
        self._over = ""  # 終わった後の状態

    def send(self, message: Mapping[str, object]) -> None:
        data = json.dumps(message).encode()
        if len(data) > _MAX:
            raise TooLarge
        with self._sending:
            try:
                self._socket.sendall(_SIZE.pack(len(data)) + data)
            except OSError:
                platform.hang_up(self._socket)  # 途中まで書いた電文の続きは送れない。
                raise

    def ask(self, message: Mapping[str, object], seconds: float) -> dict[str, Any]:
        """応答を待つ。切れたら Cut、時間内に届かなければ TimeoutError"""
        reply = Future[dict[str, Any]]()
        with self._lock:
            if self._over:
                raise Cut(self._over, sent=False)
            self._count += 1
            number = self._count
            self._waiting[number] = reply
        try:
            with suppress(OSError):  # 切れたことは、読む側が reply に伝える。
                self.send({"id": number, **message})
            return reply.result(max(0, seconds))
        finally:
            with self._lock:
                self._waiting.pop(number, None)

    def settle(self, message: dict[str, Any]) -> None:
        """応答が届いた。"""
        with self._lock:
            reply = self._waiting.pop(message["id"], None)
        if reply is not None:
            reply.set_result(message)

    def end(self, state: str) -> None:
        """切れた。待っている要求を、結果の分からない失敗にする。"""
        with self._lock:
            self._over = state
            waiting = list(self._waiting.values())
            self._waiting.clear()
        for reply in waiting:
            reply.set_exception(Cut(state, sent=True))

    def hang_up(self) -> None:
        platform.hang_up(self._socket)


@dataclass
class Desk:
    """管理用の接続をしている 1 つのプロファイル。"""
    version: str
    line: Line
    state: dict[str, Any] | None = None  # 拡張が最後に知らせた今の姿（read が直したもの）。まだなら None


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

    def __init__(self, name: str, past: Past, save: Callable[[Past], None], read: Callable[[str, dict[str, Any]], dict[str, Any]], report: Report) -> None:
        """read は、管理用の接続から届いた state を、プロファイルと合わせて受け取り、画面に渡す形に直す。"""
        self._name = name
        self._past, self._save = past, save
        self._read, self._report = read, report
        self.streamed: Callable[[dict[str, Any] | None], None] = lambda _: None  # 配信の電文を渡す。接続の状態が変わったら None
        self.asked: Callable[[str, dict[str, Any]], dict[str, object]] = lambda *_: {"error": True}  # 拡張の画面からの問い合わせに答える。
        self._server: _Server | None = None
        self._lock = Lock()
        self._line: Line | None = None  # 操作の接続
        self._state, self._version = "disconnected", ""
        self._profile = ""  # 操作の接続をしているプロファイル。前の版の拡張なら空
        self._lookups = cast(dict[str, Any] | None, None)
        self._desks = dict[str, Desk]()  # プロファイル → 管理用の接続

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
            lines = [*([self._line] if self._line else []), *(desk.line for desk in self._desks.values())]
        for line in lines:
            line.hang_up()
            line.end("disconnected")
        self._drop("disconnected")
        self._server.server_close()
        self._address.unlink(missing_ok=True)

    @property
    def state(self) -> tuple[str, str]:
        """接続の状態と、拡張の版。"""
        with self._lock:
            return self._state, self._version

    @property
    def lookups(self) -> dict[str, Any] | None:
        """拡張が最後に知らせた、一覧などの取得の扱い。つながっていないか、拡張が古ければ None。"""
        with self._lock:
            return self._lookups

    def desks(self) -> tuple[dict[str, Desk], str | None]:
        """管理用の接続をしているプロファイルと、操作の接続だけの前の版の拡張があればその版。"""
        with self._lock:
            old = self._version if self._line is not None and not self._profile else None
            return dict(self._desks), old

    def manage(self, profile: str, name: str, arguments: Mapping[str, object]) -> dict[str, Any]:
        """管理の要求の応答を待つ。停止中も送る。つながっていなければ Cut。"""
        with self._lock:
            desk = self._desks.get(profile)
        if desk is None:
            raise Cut("disconnected", sent=False)
        return desk.line.ask({"manage": name, "arguments": arguments}, _MANAGE)

    def tell(self, message: dict[str, object]) -> None:
        """応答のない電文を、操作の接続に送る。つながっていなければ送らない。書けなければ OSError"""
        with self._lock:
            line = self._line
        if line is not None:
            line.send(message)

    def ask(self, message: dict[str, object], due: float = inf) -> dict[str, Any]:
        """操作の応答を待つ。つながっていないか途中で切れたら Cut、時間内に届かなければ TimeoutError。"""
        with self._lock:
            if (line := self._line) is None:
                raise Cut(self._state, sent=False)
        return line.ask(message, min(_ANSWER, due - monotonic()))

    def attend(self, connection: socket.socket) -> None:
        """1 つの接続を、切れるまで受け持つ。"""
        connection.settimeout(_SEND)
        line = Line(connection)
        with suppress(OSError, EOFError, ValueError, LookupError, TypeError, AttributeError):
            first = _receive(connection)
            if "manage" in first:
                self._attend_desk(connection, line, str(first["version"]), first["profile"])
                return
            version, profile = str(first["hello"]), str(first.get("profile", ""))
            with self._lock:
                refused = "stopped" if first["stops"] not in (None, self._past.stops) else "busy" if self._line is not None else ""
                if not refused:
                    self._line, self._state, self._version, self._profile = line, "connected", version, profile
                    if profile != self._past.asker:
                        self._past = replace(self._past, asker=profile)
                        self._save(self._past)
            if refused:
                line.send({"refused": refused})
                return
            left = "disconnected"
            try:
                line.send({"hello": self._name})
                self.streamed(None)
                while "bye" not in (message := _receive(connection)):
                    if "asks" in message:
                        self._report(message["asks"])
                        continue
                    if "stream" in message:
                        self.streamed(message["stream"])
                        continue
                    if "lookups" in message:
                        with self._lock:
                            self._lookups = message["lookups"]
                        continue
                    line.settle(message)
                left = "off"
            finally:
                self._drop(left)

    def _attend_desk(self, connection: socket.socket, line: Line, version: str, profile: str) -> None:
        """管理用の接続を、切れるまで受け持つ。応答・state・担当の問い合わせのほかは読まないので、ここから操作は始まらない。"""
        if not re.fullmatch(PROFILE, profile):
            raise ValueError
        desk = Desk(version, line)
        with self._lock:
            line.send({"manage": {"name": self._name, "receivers": True}})
            old, self._desks[profile] = self._desks.get(profile), desk
        if old is not None:  # 拡張だけが、切れたことに先に気づいた。
            old.line.hang_up()
        try:
            while True:
                message = _receive(connection)
                if "ask" in message:
                    Thread(target=self._answer, args=(line, message), daemon=True).start()  # 別のホストを待つ間も、接続を読み続ける。
                elif not message["id"]:  # 番号のない電文は state だけ
                    desk.state = self._read(profile, message["state"])
                    if desk.state["state"] == "off":
                        self._settle(profile)
                else:
                    line.settle(message)
        finally:
            with self._lock:
                if self._desks.get(profile) is desk:
                    del self._desks[profile]
            line.end("disconnected")

    def _answer(self, line: Line, message: dict[str, Any]) -> None:
        with suppress(OSError):
            line.send({"answer": message["number"], **self.asked(message["ask"], message["arguments"])})

    def _settle(self, profile: str) -> None:
        """ユーザーがこのプロファイルを止めてある。最後に操作していたものなら、つながっていない理由を停止にし、尋ねていた依頼を終える。ランタイムが動いていない間に止めた分も、ここで伝わる。"""
        with self._lock:
            asker = self._past.asker
            if self._line is not None or asker not in ("", profile) or self._state == "off":
                return
            self._state = "off"
        if asker:  # まだ分からなければ、ほかのプロファイルの依頼かもしれないので残す。
            self._report([])
        self.streamed(None)

    def _drop(self, state: str) -> None:
        with self._lock:
            line, self._line, self._state, self._version, self._profile, self._lookups = self._line, None, state, "", "", None
        if line is not None:
            line.end(state)
        if state == "off":
            self._report([])
        self.streamed(None)
