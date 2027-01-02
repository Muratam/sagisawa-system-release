"""別のホストの表の統括との窓口。届いた依頼と返事を、こちらの表の統括への通知として渡す。

相手の統括の電文から会話に届く道は、ここの submit だけ。ユーザーの発言や HTTP API の操作にはつながない。
"""
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from math import inf
from threading import Thread
from typing import TYPE_CHECKING, Any

from runtime.events import Events
from runtime.metadata import PeerAsked, PeerReplied

from .auth import read_key
from .book import Book, Received, Sent
from .chrome import Chrome
from .computer_use import ComputerUse
from .drive import Drive
from .link import Channel, Link, explain
from .media import Media
from .relay import Failed, Home, Relay
from .remote import Remote
from .settings import Settings
from .streaming import Streaming

if TYPE_CHECKING:
    from socket import socket

    from runtime import Control
    from runtime.api.base import Driver
    from runtime.conversations.manager import Conversations
    from runtime.conversations.session import Conversation
    from runtime.history import History
    from runtime.requests import Requests

_ATTEMPTS = 5  # 途切れた依頼を統括に渡す回数の上限
_REASONS = {"limit": "利用上限に達しました", "auth": "AI の認証に失敗しました",
            "interrupted": "返答が中断されました。指示があるまで、同じ依頼を送り直さないでください"}


def describe(listing: dict[str, Any]) -> list[str]:
    """GET /peers の応答を、相手ごとに 1 行の文にする。名前・時刻・数・理由だけで、本文は載せない。"""
    result = [f"通信できません: {listing['failure']}"] if listing["failure"] else []
    for peer in listing["items"]:
        state = ("接続中" if peer["connected"] else "off" if peer["off"] == "self" else "相手が off" if peer["off"]
                 else "切断" + (f"（{peer['failure']}）" if peer["failure"] else ""))
        result.append(f"{peer['name']} {state}・最後の接続 {peer['connected_at'] or 'なし'}・送信待ち {peer['waiting_count']}"
                      f"・返事待ち {peer['unanswered_count']}・対応中 {peer['received_count']}")
    return result


class Desk:
    def __init__(self, calls: "Conversations", requests: "Requests", settings: Settings | None, failure: str = "") -> None:
        """failure は設定の誤り。"""
        self._calls, self._requests = calls, requests
        self._name = settings.name if settings else None
        self._failure = failure
        self._peers = settings.peers if settings else {}
        self._book = Book(calls.tasks.events if settings else Events())  # 設定がなければ、記録も読まない。
        # ユーザーの操作と、会話のコマンドからの読み取りと、チャットとパートナーからの Chrome と computer_use の操作。どれも、つないだ相手のすべてと双方向に使う。
        self._home = Home(settings) if settings else None
        self._remote = Remote(settings) if settings else None
        self._drives: dict[str, Drive] = {kind.name: kind(settings, self._remote) for kind in (Chrome, ComputerUse)} if settings and self._remote else {}
        self._relays = [relay for relay in (self._home, self._remote, *self._drives.values()) if relay is not None]
        self.streaming = Streaming(self._remote) if self._remote else None
        self.media = Media() if settings else None
        self._link = self._create_link(settings) if settings else None
        calls.peer_names, calls.host, calls.book = tuple(self._peers), self._name or "", self._book

    def _create_link(self, settings: Settings) -> Link:
        channels = dict[str, Channel](supervisor=self._book, requests=self._requests)
        if self.streaming is not None:
            channels["streaming"] = self.streaming
        for relay in self._relays:
            channels[relay.name] = relay
        if self.media is not None:
            channels["media"] = self.media  # 大きなファイルを運ぶので、最後にする。
        link = Link(settings, channels, self)
        for relay in self._relays:
            relay.changed, relay.off = link.wake, self._book.off
        self._book.changed = self._requests.changed = link.wake
        if self.streaming is not None:
            self.streaming.changed = link.wake
        if self.media is not None:
            self.media.changed = link.wake
        return link

    # Link の Switches

    def off(self, peer: str) -> bool:
        return self._book.off(peer) == "self"

    def told(self, peer: str, off: bool) -> None:
        self._book.told(peer, off)

    def met(self, peer: str, connected: bool) -> None:
        self._book.met(peer, connected)
        self._requests.met(peer)
        for relay in self._relays:
            relay.met(peer, connected)
        if self.streaming is not None:
            self.streaming.met(peer, connected)
        if self.media is not None:
            self.media.met(peer, connected)
        if connected and self._requests.waits(peer):
            Thread(target=self._resume, args=(peer,), daemon=True).start()

    def _resume(self, peer: str) -> None:
        """前の接続から続く、ユーザーの許可を待つ依頼がある。相手が前の版に戻っていれば断るだけの読み取りで、版を確かめてから、答えを求める。"""
        assert self._remote is not None
        with suppress(Failed):
            if self._remote.wait(self._remote.read(peer, "/api/v1/permission-requests", "", None))[0] == 200:
                self._requests.allow(peer)

    def switch(self, names: list[str], off: bool) -> str:
        """相手との接続を on・off にする。断る理由を返し、断らなければ空。"""
        if self._link is None or not self._peers.keys() >= set(names):
            return self._failure or "ランタイムが、今の [link] の設定で動いていません。再起動で反映してください"
        self._book.switch(names, off)
        for name in names:
            self._link.turn(name)
        return ""

    def start(self) -> None:
        if self._link:
            self._link.start()

    def close(self) -> None:
        if self._link:
            self._link.close()
        for relay in self._relays:
            relay.close()

    @property
    def bells(self) -> "list[tuple[socket, Relay]]":
        """中継の要求が届くと読める。操作ループが待ち、読めた方の serve を呼ぶ。"""
        return [(relay.bell, relay) for relay in self._relays]

    def host(self, name: str) -> bool | None:
        """つなぐ相手の名前なら真、手元の名前なら偽、どちらでもなければ None。設定がなければ、どの名前も None。"""
        return True if name in self._peers else False if self._name is not None and name == self._name else None

    def read(self, peer: str, target: str, instance: str, sender: "History | None", due: float = inf) -> Callable[[], tuple[int, bytes]]:
        """相手の API を読む要求を積み、応答を待つ処理を返す。待つ処理は操作ループの外で呼ぶ。送れなければ Failed。due は待つ期限（monotonic）。"""
        if (remote := self._remote) is None:
            raise Failed(404, "この名前のホストは、設定にありません")
        call = remote.read(peer, target, instance, sender, due=due)
        return lambda: remote.wait(call)

    def copy(self, peer: str, target: str, instance: str, sender: "History | None", body: bytes) -> Callable[[], tuple[int, bytes]]:
        """相手にこちらのファイルを取りに来てもらう依頼を積む。戻り値と断り方は read と同じ。"""
        if (remote := self._remote) is None:
            raise Failed(404, "この名前のホストは、設定にありません")
        call = remote.copy(peer, target, instance, sender, body)
        return lambda: remote.wait(call)

    def operate(self, peer: str, method: str, target: str, instance: str, body: bytes) -> Callable[[], tuple[int, bytes]]:
        """相手へのユーザーの操作を積む。呼ぶ前に、接続元をユーザーと確かめておく。戻り値と断り方は read と同じ。"""
        if (home := self._home) is None:
            raise Failed(404, "この名前のホストは、設定にありません")
        call = home.ask(peer, method, target, instance, body)
        return lambda: home.wait(call)

    def drive(self, kind: str, peer: str, method: str, target: str, instance: str, driver: "Driver") -> Callable[[bytes, float, int, str], tuple[int, bytes]]:
        """相手の Chrome か computer_use（kind）の操作に、本文・期限・履歴の番号・確認依頼の番号を渡して応答を待つ処理。操作ループの外で呼ぶ。送れないことも、その Failed で分かる。"""
        if (relay := self._drives.get(kind)) is None:
            raise Failed(404, "この名前のホストは、設定にありません")
        return lambda body, due, act, request: relay.ask(peer, method, target, instance, body, driver, due, act, request)

    def _front(self, sender: "History") -> bool:
        return sender.http and sender.role == "supervisor" and sender.number == self._calls._front

    def send(self, sender: "History", to: str, text: str, about: str = "") -> dict[str, object]:
        """to は <相手>:supervisor。保存だけをして戻り、つながっていなければ、つながったときに送る。"""
        from runtime.conversations.manager import AccessDenied

        peer, _, role = to.partition(":")
        if self._failure:
            raise ValueError(f"別のホストとの通信の設定に誤りがあります。{self._failure}")
        if peer not in self._peers:
            raise KeyError(to)
        if role != "supervisor":
            raise AccessDenied(f"別のホストで送れる相手は、表の統括（{peer}:supervisor）だけです")
        if not self._front(sender):
            raise AccessDenied("別のホストに送れるのは表の統括だけです。表の統括に頼んでください")
        return self._summary(self._book.add(peer, sender.id, text, about))

    def cancel(self, sender: "History | None", identifier: str) -> dict[str, object]:
        from runtime.conversations.manager import AccessDenied

        if sender is not None and not self._front(sender):
            raise AccessDenied("取り消せるのは表の統括だけです")
        if any(r.id == identifier for r in self._book.received()):
            raise ValueError("受け取った依頼は取り消せません")
        return self._summary(self._book.cancel(identifier))

    def _summary(self, record: Sent | Received) -> dict[str, object]:
        sent = isinstance(record, Sent)
        return dict(id=record.id, peer=record.peer, direction="sent" if sent else "received", state=record.state,
                    sender_id=record.sender, at=record.at, conversation_id=record.conversation or None,
                    message_id=record.message or None, about_request_id=record.about or None)

    def _records(self) -> list[Sent | Received]:
        return [*self._book.sent(), *self._book.received()]

    def _open(self, record: Sent | Received) -> bool:
        """まだ済んでいないか。送った側は返事を統括に渡すまで、受けた側は返事が相手に保存されるまで。"""
        if isinstance(record, Sent):
            return record.state != "cancelled" and not record.returned
        return record.state in ("arrived", "accepted") or record.noted < record.step

    def requests(self) -> list[dict[str, object]]:
        """済んでいないもの。本文は載せない。"""
        return [self._summary(r) for r in self._records() if self._open(r)]

    def request(self, identifier: str) -> dict[str, object]:
        for record in self._records():
            if record.id == identifier:
                return {**self._summary(record), "text": record.text, "answer": record.answer or None}
        raise KeyError(identifier)

    def _keyless(self, name: str) -> str:
        """待つ側では、相手がつないでくるまで鍵を読まないので、先に確かめる。"""
        try:
            read_key(self._peers[name].key)
        except OSError as error:
            return explain(error)
        return ""

    def listing(self) -> dict[str, object]:
        return dict(name=self._name, failure=self._failure or (self._link and self._link.failure) or None,
                    items=self._states())

    def _states(self) -> list[dict[str, object]]:
        link = self._link
        if link is None:
            return []
        sent, received = self._book.sent(), self._book.received()
        return [dict(name=name, connected=state.connected and off is None, off=off, **self._book.times(name),
                     waiting_count=sum(r.peer == name and r.state == "waiting" for r in sent),
                     unanswered_count=sum(r.peer == name and r.state in ("arrived", "accepted") for r in sent),
                     received_count=sum(r.peer == name and r.state in ("arrived", "accepted") for r in received),
                     failure=None if state.connected or off else self._keyless(name) or state.failure or None)
                for name, state in link.states.items() for off in (self._book.off(name),)]

    def lines(self) -> list[str]:
        return describe(self.listing())

    def step(self) -> None:
        """操作ループから繰り返し呼ぶ。統括が動いていないか交代中なら、記録のまま次の機会を待つ。"""
        if self._link is None:
            return
        with self._book.lock:
            for received in self._book.received():
                if received.state == "accepted":
                    self._watch(received)
                elif received.state == "arrived" and received.peer in self._peers:
                    self._deliver(received)
            for sent in self._book.sent():
                if sent.state in ("replied", "failed") and not sent.returned:
                    self._return(sent)

    def _target(self) -> "Conversation":
        """今の表の統括。会話のロックを取ってから呼ぶ。交代中に渡すと、後任に任せるとだけ答えて終わることがある。"""
        if self._calls._handover is not None:
            raise RuntimeError("統括の交代中です")
        return self._calls._supervisor(self._calls._front, http=True)

    def _deliver(self, record: Received) -> None:
        metadata = PeerAsked(kind="peer_request", host=record.peer, conversation=record.sender, request=record.id)
        if record.cut:
            metadata["cut"] = {"conversation": record.conversation, "message": record.message}
        with self._calls._lock, suppress(RuntimeError):
            target = self._target()
            # 報告と同じ扱いにする。途切れた分はここで渡し直すので、交代の概要には載せない。
            target.submit(record.text, notification=True, metadata=metadata,
                          attach=lambda number: self._book.save(replace(
                              record, state="accepted", conversation=target.history.id, message=number,
                              attempts=record.attempts + 1, step=record.step + 1)))
            self._book.changed(record.peer)

    def _watch(self, record: Received) -> None:
        """渡した発言の結果を、保存された履歴から読む。再起動の前に終わっていた返答も、ここで返す。"""
        status, reason, answer, sent = self._calls.history(record.conversation).outcome(record.message)
        if status == "pending":
            return
        if status == "completed":
            self._book.settle(record, "replied", answer if answer.strip() else "（本文のない返答でした）")
        elif (status == "unknown" or reason == "closed") and record.attempts < _ATTEMPTS:
            self._book.save(replace(record, state="arrived", cut=record.cut or sent))
        else:
            self._book.settle(record, "failed", _REASONS.get(reason, "相手の統括が最後まで処理できませんでした")
                              + "。途中まで処理した可能性があります。")

    def _return(self, record: Sent) -> None:
        metadata = PeerReplied(kind="peer_reply", host=record.peer, request=record.id)
        if record.conversation:
            metadata["conversation"] = record.conversation
        if record.state != "replied":
            metadata["failed"] = True
        with self._calls._lock, suppress(RuntimeError):
            target = self._target()
            target.submit(record.answer, notification=True, metadata=metadata,
                          attach=lambda _: self._book.save(replace(record, returned=target.history.id)))
