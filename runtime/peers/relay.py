"""別のホストの HTTP API を呼ぶ要求と応答の中継。統括どうしの通信とは別の種類で、記録には残さない。

Relay は、対応付け・待ち時間・大きさ・同時の数だけを受け持つ共通の部分。誰の操作として何を通すかは、種類ごとに別のクラスが決める。
Home はユーザーの操作。送る側は、HTTP API が接続元をユーザーと確かめたもの（platform.personal）だけを載せる。受ける側は、共有鍵で確かめた相手が載せたものを
信じ、許した経路（api/spec.py の RELAYED）だけをユーザーの操作として扱う。会話のコマンドからの読み取りは remote.py、Chrome と computer_use の操作は drive.py。
"""
import json
import re
import socket
import zlib
from base64 import b64decode, b64encode
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from math import inf
from threading import Condition, Thread
from time import monotonic
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from .link import Frame
from .settings import Settings

if TYPE_CHECKING:
    from runtime import Control

BODY = 512 * 1024  # 要求の本文の上限（バイト）。大きな添付は、画面が分けて送る。
_ANSWER = 32 * 1024 * 1024  # 応答の上限（バイト。圧縮する前）
_PART = 192 * 1024  # 応答を分ける大きさ。統括の依頼は、この 1 通より長くは待たない。
_LIMIT = 12  # 相手ごとの、同時の要求の数
_READ, _WRITE = 8, 45  # 相手から何も届かないときに諦める秒数。読み取りも、相手が受け取った後は長い方で待つ。


class Failed(Exception):
    """相手の応答を得られなかった。文は、呼んだ側にそのまま返す。"""

    def __init__(self, code: int, text: str) -> None:
        super().__init__(text)
        self.code = code


@dataclass
class Call:
    """相手の応答を待つ要求。"""
    id: str
    peer: str
    undone: int  # 相手が処理していないときの状態コード
    at: float  # 最後に進んだ時刻
    limit: float  # そこから待つ秒数
    due: float  # 進んでいても諦める時刻
    sent: bool = False  # 送り始めたので、届いたかもしれない。
    code: int = 0
    data: bytearray = field(default_factory=bytearray)
    parts: int = 0
    unpack: "zlib._Decompress" = field(default_factory=zlib.decompressobj)
    failure: Failed | None = None
    over: bool = False

    def missed(self, text: str) -> Failed:
        """相手が処理していないと分かっている。"""
        return Failed(self.undone, text)


Work = Callable[["Control"], tuple[int, object]]  # 相手の要求の処理。操作ループの中で呼び、状態コードと JSON にする値を返す。


@dataclass(frozen=True)
class _Request:
    """相手から届き、操作ループを待つ要求。"""
    peer: str
    id: str
    work: Work


@dataclass
class _Answer:
    """相手に送っている途中の応答。"""
    id: str
    code: int
    data: bytes
    part: int = -1  # 最後に送った番号。負なら、まだ圧縮もしていない。


def _identified(frame: Frame) -> str:
    found = frame.get("id")
    return found if isinstance(found, str) and re.fullmatch("[0-9a-f]{32}", found) else ""


class Relay:
    """Link の Channel。next・receive・met は接続のスレッド、begin と wait は送る側の任意のスレッド、serve は操作ループから呼ぶ。

    begin は待たない。wait は応答まで戻らないので、操作ループからは呼ばない。双方のループが互いを待つと、どちらも進まなくなる。
    """
    name = ""  # 電文の channel
    refusal = ""  # 相手が受け付けないときの文。{peer} は相手の名前
    unsent = 424  # 書き込みを相手が処理していないときの状態コード。画面が文を入力欄に戻せるように、読み取りの 503 と分ける。

    def __init__(self, settings: Settings) -> None:
        self._moved = Condition()  # 以下のすべてを守るロックを兼ねる。
        self._linked = set[str]()
        self._calls = dict[str, Call]()
        self._outbox = {name: deque[Frame | _Answer]() for name in settings.peers}
        self._inbox = deque[_Request]()
        self._asked = {name: set[str]() for name in settings.peers}  # まだ応答を送り終えていない要求
        self.changed: Callable[[str], None] = lambda _: None  # 相手に送るものができたら、名前と一緒に呼ぶ。
        self.off: Callable[[str], str | None] = lambda _: None  # Book.off
        # 届いたことを操作ループに知らせる。見回りの間隔を待つと、返答の途中の表示が遅れる。
        self.bell, self._ring = socket.socketpair()

    def close(self) -> None:
        """接続を閉じた後に呼ぶ。待っている要求を残さない。"""
        with self._moved:
            self._linked.clear()
            for call in self._calls.values():
                if not call.over:
                    self._end(call, Failed(504, "応答を待つ間にランタイムが終わります") if call.sent else call.missed("ランタイムが終わります"))
        for end in (self.bell, self._ring):
            end.close()

    def _read(self, peer: str, frame: Frame) -> Work | None:
        """相手の要求の中身を確かめる。peer は認証済みの名前。形が合わなければ None で、処理せずに断る。"""
        raise NotImplementedError

    # --- 接続 ---

    def met(self, peer: str, connected: bool) -> None:
        """つながり直すと電文は続かないので、前の接続の分をすべて終わらせる。"""
        with self._moved:
            for call in self._calls.values():
                if call.peer == peer and not call.over:
                    self._end(call, Failed(504, f"{peer} との接続が途中で切れました") if call.sent
                              else call.missed(f"{peer} との接続が切れました"))
            self._outbox[peer].clear()
            self._asked[peer].clear()
            self._inbox = deque(request for request in self._inbox if request.peer != peer)
            (self._linked.add if connected else self._linked.discard)(peer)

    def _turned(self, peer: str, identifier: str) -> None:
        with self._moved:
            call = self._calls.get(identifier)
            if call is not None and call.peer == peer and not call.over:
                self._end(call, call.missed(self.refusal.format(peer=peer)))

    def _end(self, call: Call, failure: Failed | None = None) -> None:
        call.failure, call.over = failure, True
        self._moved.notify_all()

    def next(self, peer: str, sent: set[object]) -> Frame | None:
        with self._moved:
            if not self._outbox[peer]:
                return None
            item = self._outbox[peer].popleft()
            if isinstance(item, dict):
                if (call := self._calls.get(str(item["id"]))) is not None:
                    call.sent = True
                return item
        if item.part < 0:
            item.data = zlib.compress(item.data, 1)
        item.part += 1
        start = item.part * _PART
        last = start + _PART >= len(item.data)
        with self._moved:
            if item.id in self._asked[peer]:  # 圧縮する間に、つなぎ直したか、相手が諦めていなければ。
                if last:
                    self._asked[peer].discard(item.id)
                else:
                    self._outbox[peer].append(item)  # 大きな応答の途中に、ほかの応答を挟む。
        return dict(type="response", id=item.id, code=item.code, part=item.part, last=last,
                    data=b64encode(item.data[start:start + _PART]).decode())

    def receive(self, peer: str, frame: Frame) -> Frame | None:
        kind, identifier = frame.pop("type", None), _identified(frame)
        if not identifier:
            return None
        if kind == "request":
            return self._arrive(peer, identifier, frame)
        if kind == "refused":
            self._turned(peer, identifier)
        elif kind == "taken":
            with self._moved:
                if (call := self._calls.get(identifier)) is not None and call.peer == peer:
                    call.at, call.limit = monotonic(), _WRITE
        elif kind == "response":
            self._advance(peer, identifier, frame)
        elif kind == "cancel":
            with self._moved:
                self._asked[peer].discard(identifier)
                self._inbox = deque(r for r in self._inbox if (r.peer, r.id) != (peer, identifier))
        return None

    # --- 送る側 ---

    def begin(self, peer: str, method: str, *, due: float = inf, **fields: str) -> Call:
        """要求を積む。送れないと分かっていれば Failed。積んだ後は、必ず wait を呼ぶ。"""
        reading = method == "GET"
        call = Call(uuid4().hex, peer, 503 if reading else self.unsent, monotonic(), _READ if reading else _WRITE, due)
        with self._moved:
            if peer not in self._outbox:
                raise Failed(404, "この名前のホストは、設定にありません")
            if peer not in self._linked:
                side = self.off(peer)
                raise call.missed(f"{peer} につながっていません" + (
                    "（接続を off にしています）" if side == "self" else "（相手が接続を off にしています）" if side else ""))
            if sum(other.peer == peer for other in self._calls.values()) >= _LIMIT:
                raise call.missed(f"{peer} への操作が混み合っています")
            self._calls[call.id] = call
            self._outbox[peer].append(Frame(type="request", id=call.id, method=method, **fields))
        self.changed(peer)
        return call

    def wait(self, call: Call) -> tuple[int, bytes]:
        """相手の状態コードと JSON。得られなければ Failed。"""
        peer = call.peer
        with self._moved:
            try:
                while not call.over and (left := min(call.at + call.limit, call.due) - monotonic()) > 0:
                    self._moved.wait(left)
                if call.over:
                    if call.failure is not None:
                        raise call.failure
                    return call.code, bytes(call.data)
                if not call.sent:
                    self._outbox[peer] = deque(item for item in self._outbox[peer] if not (
                        isinstance(item, dict) and item["id"] == call.id))
                    raise self._silent(call)
                self._outbox[peer].append(Frame(type="cancel", id=call.id))
            finally:
                del self._calls[call.id]
        self.changed(peer)
        raise Failed(504, f"{peer} が応答しません")

    def _silent(self, call: Call) -> Failed:
        """送れないまま時間が切れた。"""
        return call.missed(f"{call.peer} が応答しません")

    def _advance(self, peer: str, identifier: str, frame: Frame) -> None:
        with self._moved:
            call = self._calls.get(identifier)
            if call is None or call.peer != peer or call.over:
                return
            code, data = frame.get("code"), frame.get("data")
            try:
                if (type(code) is not int or not 200 <= code < 600 or not isinstance(data, str)
                        or frame.get("part") != call.parts or type(frame.get("last")) is not bool):
                    raise ValueError
                call.data += call.unpack.decompress(b64decode(data, validate=True), _ANSWER + 1 - len(call.data))
                if len(call.data) > _ANSWER or frame["last"] and not call.unpack.eof:
                    raise ValueError
            except (ValueError, zlib.error):
                return self._end(call, Failed(502, f"{peer} の応答を読めません"))
            call.code, call.parts, call.at = code, call.parts + 1, monotonic()
            if frame["last"]:
                self._end(call)
            else:
                self._moved.notify_all()

    # --- 受ける側 ---

    def _arrive(self, peer: str, identifier: str, frame: Frame) -> Frame | None:
        refusal = Frame(type="refused", id=identifier)
        work = self._read(peer, frame)
        if work is None:
            return refusal
        with self._moved:
            if len(self._asked[peer]) >= 2 * _LIMIT or identifier in self._asked[peer]:
                return refusal
            self._asked[peer].add(identifier)
            self._inbox.append(_Request(peer, identifier, work))
        with suppress(OSError):  # 終わる途中
            self._ring.send(b"\0")
        # 操作ループは、AI の起動を待つ間は進まない。つながっていることを先に知らせ、切れたとみなされないようにする。
        return Frame(type="taken", id=identifier)

    def serve(self, control: "Control") -> None:
        """操作ループから、bell が鳴るたびに 1 件だけ処理する。手元の画面とコマンドの操作も、間に入れる。"""
        from runtime.api.base import Error, Waiting

        self.bell.recv(1)
        with self._moved:
            if not self._inbox:  # 待つ間に、切れたか取り消された。
                return
            request = self._inbox.popleft()
        try:
            code, result = request.work(control)
        except Error as error:
            code, result = error.code, {"error": str(error)}
        except Exception:
            code, result = 500, {"error": "Internal Server Error"}
        if isinstance(result, Waiting):  # ディスクか Chrome、操作プログラムを待つもの。操作ループの外で進める。
            Thread(target=lambda: self._respond(request, *result.answer()), daemon=True).start()
            return
        # 単独のサロゲートだけは、HTTP API と同じく JSON の \\uXXXX にする。
        data = json.dumps(result, ensure_ascii=False).encode(errors="backslashreplace")
        self._respond(request, code, data)

    def _respond(self, request: _Request, code: int, data: bytes) -> None:
        if len(data) > _ANSWER:
            code, data = 502, json.dumps({"error": "応答が大きすぎて、中継できません"}, ensure_ascii=False).encode()
        with self._moved:
            if request.id not in self._asked[request.peer]:
                return
            self._outbox[request.peer].append(_Answer(request.id, code, data))
        self.changed(request.peer)


class Home(Relay):
    name = "home"
    refusal = "{peer} は、別のホストからのユーザーの操作を受け付けていません（{peer} の鷺沢システムの版を確かめてください）"

    def ask(self, peer: str, method: str, target: str, instance: str, body: bytes) -> Call:
        """ユーザーと確かめた要求だけを渡す。"""
        if len(body) > BODY:
            raise Failed(413, f"別のホストに送る本文は {BODY >> 10} KiB までです")
        return self.begin(peer, method, target=target, instance=instance, body=b64encode(body).decode())

    def _read(self, peer: str, frame: Frame) -> Work | None:
        from runtime.api.routes import relayed

        values = [frame.get(name) for name in ("method", "target", "instance", "body")]
        if not all(isinstance(value, str) for value in values):
            return None
        method, target, instance, body = cast(list[str], values)
        try:
            data = b64decode(body, validate=True)
        except ValueError:
            return None
        return lambda control: relayed(control, method, target, data, instance)
