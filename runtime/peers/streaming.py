"""配信（runtime/streaming/）の、ホスト間の通信。

電文は 2 種類で、どちらもその時点の全部を送る。want は管理するホストから、取得・合成するホストのあるべき姿。have はその逆向きで、今の姿。
変わるたびと、つながるたびに送る。溜まった分は最後の 1 通だけになる。映像と音声は通らない。
例外は会話に渡す 1 コマの画像で、frame で頼み、image で 1 回だけ返す。保存も送り直しもしない。
古い版は知らない種類の電文で接続ごと切るので、つながるたびに GET /streaming を読み、答えた相手にだけ送る。
"""
import sys
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from threading import Lock, Thread
from time import sleep
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from runtime.computer_use.texts import NO_FRAME
from runtime.streaming.texts import AWAY, LATE, TOO_LARGE

from .link import Frame, encode
from .relay import Failed
from .remote import Remote
from .wire import MAX

if TYPE_CHECKING:
    from runtime.streaming.agent import Agent
    from runtime.streaming.manager import Manager, Parts, Picture

_PICTURE = 10  # 1 コマの画像を待つ秒数
_LARGE = MAX - 4096  # 画像（base64）の上限。電文の残りの分を除く。
_AGAIN = 5  # 版を確かめられなかったとき、尋ね直すまでの秒数


class Streaming:
    """Link の Channel。manager と agent と picture は、使い始める前に入れる。"""
    manager: "Manager"
    agent: "Agent"
    picture: "Picture"  # 手元で合成している配信の 1 コマ。管理するホストと配信の id を渡す。

    def __init__(self, remote: Remote) -> None:
        self.changed: Callable[[str], None] = lambda _: None  # 相手に送るものができたら、名前と一緒に呼ぶ。
        self._remote = remote
        self._lock = Lock()
        self._linked = Counter[str]()  # 今の接続の番号。つながっていない相手は載せない。
        self._count = 0
        self._able = dict[str, bool]()  # 今の接続で確かめた、相手がこの通信を知っているか
        self._managing = set[str]()  # 今の接続で want を送ってきた相手
        self._outbox = dict[str, deque[Frame]]()  # 1 コマの要求と応答
        self._pictures = dict[str, tuple[str, Future[dict[str, Any]]]]()  # 要求の番号 → 相手と、待っている応答
        self._versions = Counter[tuple[str, str]]()  # 種類と相手ごとの、変わった回数

    def linked(self, peer: str) -> bool:
        with self._lock:
            return peer in self._linked

    def reach(self, peer: str) -> str:
        """相手に届くなら空、届かなければその理由"""
        with self._lock:
            able = self._able.get(peer) if peer in self._linked else None
        return "peer" if able is None else "" if able else "outdated"

    def met(self, peer: str, connected: bool) -> None:
        with self._lock:
            self._able.pop(peer, None)
            self._managing.discard(peer)
            self._linked.pop(peer, None)
            self._outbox[peer] = deque()
            lost = [reply for host, reply in self._pictures.values() if host == peer]
            if connected:
                self._count += 1
                self._linked[peer] = number = self._count
        for reply in lost:
            if not reply.done():
                reply.set_exception(Failed(504, AWAY))
        self.agent.parted(peer)
        self.manager.parted(peer)
        if connected:
            Thread(target=self._check, args=(peer, number), daemon=True).start()

    def _check(self, peer: str, number: int) -> None:
        while self._linked[peer] == number:
            with suppress(Failed):
                code = self._remote.wait(self._remote.read(peer, "/api/v1/streaming", "", None))[0]
                with self._lock:
                    if self._linked[peer] != number:
                        return
                    self._able[peer] = code == 200
                self.manager.met()
                self.changed(peer)
                return
            sleep(_AGAIN)

    def fetch(self, peer: str, stream: str) -> dict[str, Any]:
        """相手が合成している配信の 1 コマを待つ。"""
        identifier, reply = uuid4().hex, Future[dict[str, Any]]()
        with self._lock:
            if not self._able.get(peer):
                raise Failed(503, AWAY)
            self._pictures[identifier] = peer, reply
            self._outbox[peer].append(Frame(type="frame", id=identifier, stream=stream))
        self.changed(peer)
        try:
            return reply.result(_PICTURE)
        except TimeoutError:
            raise Failed(504, LATE) from None
        finally:
            with self._lock:
                del self._pictures[identifier]

    def _draw(self, peer: str, identifier: str, stream: str) -> None:
        try:
            found = self.picture(peer, stream)
            if len(found["image"]) > _LARGE:  # 送ると、通信の全体が切れる。
                raise Failed(502, NO_FRAME)
            frame = Frame(type="image", id=identifier, **found)
        except Failed as error:
            frame = Frame(type="image", id=identifier, error=str(error), code=error.code)
        with self._lock:
            self._outbox[peer].append(frame)
        self.changed(peer)

    def ordered(self, peer: str) -> None:
        self._mark("want", peer)

    def reported(self, peer: str) -> None:
        self._mark("have", peer)

    def _mark(self, kind: str, peer: str) -> None:
        with self._lock:
            self._versions[kind, peer] += 1
        self.changed(peer)

    def next(self, peer: str, sent: set[object]) -> Frame | None:
        with self._lock:
            waiting = [(kind, self._versions[kind, peer]) for kind, ready in (("want", self._able.get(peer)), ("have", peer in self._managing)) if ready]
        for mark in waiting:
            if mark not in sent:
                sent.add(mark)
                frame = Frame(type=mark[0], parts=self.manager.wants(peer) if mark[0] == "want" else self.agent.haves(peer))
                if len(encode(frame)) <= MAX - 1024:
                    return frame
                print(TOO_LARGE.format(peer=peer), file=sys.stderr, flush=True)  # 送ると接続ごと切れる。管理する側が数を抑えているので、拡張か操作プログラムの SDP が大きすぎるときだけ起こる。
        with self._lock:  # 1 コマの要求は、先に変わった want を追い越させない。
            return self._outbox[peer].popleft() if self._outbox.get(peer) else None

    def receive(self, peer: str, frame: Frame) -> Frame | None:
        with suppress(KeyError, TypeError, ValueError, AttributeError):
            if frame["type"] == "frame":
                Thread(target=self._draw, args=(peer, frame["id"], frame["stream"]), daemon=True).start()
                return None
            if frame["type"] == "image":
                with self._lock:
                    host, reply = self._pictures[str(frame["id"])]
                if host == peer and not reply.done():
                    if "error" in frame:
                        reply.set_exception(Failed(cast(int, frame["code"]), str(frame["error"])))
                    else:
                        reply.set_result({name: frame[name] for name in ("image", "width", "height")})
                return None
            parts = cast("Parts", frame["parts"])
            if frame["type"] == "want":
                with self._lock:
                    self._managing.add(peer)
                self.agent.accept(peer, parts)
            elif frame["type"] == "have":
                self.manager.receive(peer, parts)
        return None
