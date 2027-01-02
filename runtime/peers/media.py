"""配信の履歴（runtime/streaming/history.py）の取り出しを運ぶ、ホスト間の通信。

ask で頼み、answer で 1 回だけ返す。保存も送り直しもしない。ファイルは頼む側が小さく分けて頼むので、1 通は小さい。
種類の中で最後に送り、操作や依頼を先に通す。古い版は知らない種類の電文で接続ごと切るので、have に history を載せてきた相手にだけ頼む。
"""
from collections import defaultdict, deque
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from threading import Lock, Thread
from typing import Any, cast
from uuid import uuid4

from runtime.streaming.history import Ask, Untaken

from .link import Frame

_LONGEST = 50  # 操作プログラムを待つ秒数の上限


class Media:
    """Link の Channel。take は、使い始める前に入れる。"""
    take: Ask  # 手元の操作プログラムに頼む。1 つ目は管理するホストの名前

    def __init__(self) -> None:
        self.changed: Callable[[str], None] = lambda _: None  # 相手に送るものができたら、名前と一緒に呼ぶ。
        self._lock = Lock()
        self._linked = set[str]()
        self._outbox = defaultdict[str, deque[Frame]](deque)
        self._asked = dict[str, tuple[str, Future[dict[str, Any]]]]()  # 要求の番号 → 相手と、待っている応答

    def met(self, peer: str, connected: bool) -> None:
        """つながったか、切れた。前の接続の分は続かない。"""
        with self._lock:
            (self._linked.add if connected else self._linked.discard)(peer)
            self._outbox[peer].clear()
            lost = [reply for host, reply in self._asked.values() if host == peer]
        for reply in lost:
            if not reply.done():
                reply.set_exception(Untaken("away"))

    def ask(self, peer: str, operation: str, arguments: dict[str, Any], seconds: float) -> dict[str, Any]:
        identifier, reply = uuid4().hex, Future[dict[str, Any]]()
        with self._lock:
            if peer not in self._linked:
                raise Untaken("away")
            self._asked[identifier] = peer, reply
        self._send(peer, Frame(type="ask", id=identifier, operation=operation, arguments=arguments))
        try:
            return reply.result(seconds)
        except TimeoutError:
            raise Untaken("late") from None
        finally:
            with self._lock:
                del self._asked[identifier]

    def _send(self, peer: str, frame: Frame) -> None:
        with self._lock:
            self._outbox[peer].append(frame)
        self.changed(peer)

    def _answer(self, peer: str, identifier: str, operation: str, arguments: dict[str, Any]) -> None:
        try:
            frame = Frame(type="answer", id=identifier, result=self.take(peer, operation, arguments, _LONGEST))
        except Untaken as error:
            frame = Frame(type="answer", id=identifier, error=error.reason, more=error.more)
        self._send(peer, frame)

    def next(self, peer: str, sent: set[object]) -> Frame | None:
        with self._lock:
            return self._outbox[peer].popleft() if self._outbox[peer] else None

    def receive(self, peer: str, frame: Frame) -> Frame | None:
        with suppress(KeyError, TypeError, ValueError):
            if frame["type"] == "ask":
                Thread(target=self._answer, args=(peer, frame["id"], frame["operation"], frame["arguments"]), daemon=True).start()
            elif frame["type"] == "answer":
                with self._lock:
                    host, reply = self._asked[str(frame["id"])]
                if host == peer and not reply.done():
                    if "error" in frame:
                        reply.set_exception(Untaken(str(frame["error"]), cast(dict[str, Any], frame["more"])))
                    else:
                        reply.set_result(cast(dict[str, Any], frame["result"]))
        return None
