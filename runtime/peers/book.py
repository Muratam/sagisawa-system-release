"""統括どうしの依頼と返信の記録。送る前と受け取った後に保存し、つながるたびに残りを送り直す。

接続のスレッドと操作ループの両方が使う。ロックは最も外側で取り、会話や Events のロックを持ったまま呼ばない。
"""
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from threading import RLock
from typing import cast
from uuid import uuid4

from runtime.events import Events
from runtime.steps import now

from .link import Frame, encode
from .wire import MAX

LIMIT = 100  # 相手ごとの、終わっていない依頼の数の上限
_ROOM = MAX - 1024  # 電文のうち、封と種類の分を除いた上限
_ANSWER = 150_000  # 電文に載らない返答を切り詰める文字数。どの文字でも上限に収まる。
_FINAL = ("replied", "failed")


class TooLarge(ValueError):
    """一つの電文に載らない本文。"""


@dataclass(frozen=True)
class Sent:
    """こちらの統括からの依頼。"""
    id: str
    peer: str
    sender: str  # 送った統括の会話
    text: str
    at: str
    # waiting は相手に届いたと確かめていない。arrived は相手のホストが保存した。accepted は相手の表の統括の履歴に載った。
    # replied は返事が来た。failed は返事を得られないと分かった。cancelled は送る前に取り消した。
    state: str = "waiting"
    tried: bool = False  # 送り始めたので、届いたかもしれない。
    conversation: str = ""  # 受け付けた相手の会話と発言
    message: int = 0
    answer: str = ""
    returned: str = ""  # 返事を載せたこちらの会話
    about: str = ""  # 続きを伝える、元の依頼の番号


@dataclass(frozen=True)
class Received:
    """相手の統括からの依頼。"""
    id: str
    peer: str
    sender: str
    text: str
    at: str  # 相手の時計
    received_at: str
    state: str = "arrived"  # 以後は Sent と同じ。accepted と終わりだけがある。
    conversation: str = ""  # 受け付けたこちらの会話と発言
    message: int = 0
    attempts: int = 0  # 統括に渡した回数
    cut: bool = False  # 前に渡したときは、AI の処理の途中で途切れた。
    answer: str = ""
    step: int = 0  # 相手に伝えることが変わるたびに増える番号と、相手が保存した番号
    noted: int = 0
    about: str = ""


def _valid(frame: Frame, **kinds: type) -> bool:
    """項目の過不足と型を確かめる。"""
    return frame.keys() == kinds.keys() and all(
        type(frame[name]) is kind and not (kind is str and "\0" in cast(str, frame[name])) for name, kind in kinds.items())


def _match(pattern: str, value: object) -> bool:
    return re.fullmatch(pattern, cast(str, value)) is not None


class Book:
    """Link の Channel。相手の電文でできるのは、ここの記録を進めることだけ。"""

    def __init__(self, events: Events) -> None:
        self.lock = RLock()
        self.changed: Callable[[str], None] = lambda _: None  # 相手に送るものができたら、名前と一緒に呼ぶ。
        self._events = events
        self._sent = {saved["id"]: Sent(**saved) for saved in events.load("peer_sent")}
        self._received = {(saved["peer"], saved["id"]): Received(**saved) for saved in events.load("peer_received")}
        self._peers = {saved["name"]: saved for saved in events.load("peer")}  # 接続の時刻と on・off

    def _mark(self, name: str, **changes: object) -> None:
        """ロックを取ってから呼ぶ。"""
        found = {**self._peers.get(name, {}), "name": name, **changes}
        self._events.put("peer", name, found)
        self._peers[name] = found

    def met(self, name: str, connected: bool) -> None:
        with self.lock, self._events.settle():
            if connected:
                self._mark(name, connected_at=now(), disconnected_at=None, told=False)
            else:
                self._mark(name, disconnected_at=now())

    def switch(self, names: Iterable[str], off: bool) -> None:
        """こちらの on・off を残す。"""
        with self.lock, self._events.batch():
            for name in names:
                self._mark(name, off=off)

    def told(self, name: str, off: bool) -> None:
        """相手が off にしていると、相手から聞いたか。"""
        with self.lock, self._events.settle():
            if bool(self._peers.get(name, {}).get("told")) != off:
                self._mark(name, told=off)

    def off(self, name: str) -> str | None:
        """接続を off にしている側。どちらでもなければ None。両方なら、直せるこちらを先に示す。"""
        found = self._peers.get(name, {})
        return "self" if found.get("off") else "peer" if found.get("told") else None

    def times(self, name: str) -> dict[str, object]:
        """最後につながった時刻と切れた時刻。切れたのを見届けていなければ null。"""
        found = self._peers.get(name, {})
        return {key: found.get(key) for key in ("connected_at", "disconnected_at")}

    def save(self, record: Sent | Received) -> None:
        with self.lock:
            if isinstance(record, Sent):
                self._events.put("peer_sent", record.id, asdict(record))
                self._sent[record.id] = record
            else:
                self._events.put("peer_received", f"{record.peer}/{record.id}", asdict(record))
                self._received[record.peer, record.id] = record

    def add(self, peer: str, sender: str, text: str, about: str = "") -> Sent:
        """保存だけをして戻る。"""
        if about and self.first(peer, about) is None:
            raise ValueError(f"about_request_id には {peer} とやり取りした依頼の番号を指定してください")
        record = Sent(uuid4().hex, peer, sender, text, now(), about=about)
        if len(encode(self._request(record))) > _ROOM:
            raise TooLarge("別のホストへの本文は、約 1 MiB までです")
        with self.lock:
            if sum(r.peer == peer and r.state in ("waiting", "arrived", "accepted") for r in self._sent.values()) >= LIMIT:
                raise ValueError(f"{peer} への終わっていない依頼が {LIMIT} 件あります")
            self.save(record)
        self.changed(peer)
        return record

    def first(self, peer: str, identifier: str) -> Sent | Received | None:
        """この相手との、どちらかから送った依頼。"""
        with self.lock:
            sent = self._sent.get(identifier)
            return sent if sent is not None and sent.peer == peer else self._received.get((peer, identifier))

    def arrival(self, peer: str, identifier: str) -> Received | None:
        with self.lock:
            return self._received.get((peer, identifier))

    def cancel(self, identifier: str) -> Sent:
        with self.lock:
            record = self._sent[identifier]
            if record.state != "waiting" or record.tried:
                raise ValueError("相手に送り始めたため、取り消せません")
            self.save(replace(record, state="cancelled"))
            return self._sent[identifier]

    def settle(self, record: Received, state: str, answer: str) -> None:
        """こちらの統括の返答か、得られなかった理由を、相手に返すものとして残す。"""
        done = replace(record, state=state, answer=answer, step=record.step + 1)
        if len(encode(self._report(done))) > _ROOM:
            done = replace(done, answer=f"{answer[:_ANSWER]}\n（長いため、ここから先を省きました。全文は、相手のホストの "
                                        f"{record.conversation} の発言 {record.message} の返答にあります）")
        self.save(done)
        self.changed(record.peer)

    def sent(self) -> list[Sent]:
        with self.lock:
            return list(self._sent.values())

    def received(self) -> list[Received]:
        with self.lock:
            return list(self._received.values())

    @staticmethod
    def _request(record: Sent) -> Frame:
        return dict(type="request", id=record.id, sender=record.sender, text=record.text, at=record.at,
                    about=record.about)

    @staticmethod
    def _report(record: Received) -> Frame:
        return dict(type="state", id=record.id, step=record.step, state=record.state,
                    conversation=record.conversation, message=record.message, answer=record.answer)

    def next(self, peer: str, sent: set[object]) -> Frame | None:
        with self.lock:
            for request in self._sent.values():
                if request.peer == peer and request.state == "waiting" and request.id not in sent:
                    if not request.tried:  # 送ってから残すと、届いた依頼を取り消せてしまう。
                        self.save(replace(request, tried=True))
                    sent.add(request.id)
                    return self._request(request)
            for record in self._received.values():
                # 途切れて渡し直しを待つ間（arrived）は、相手に伝える変化がない。
                if (record.peer == peer and record.state != "arrived" and record.step > record.noted
                        and (record.id, record.step) not in sent):
                    sent.add((record.id, record.step))
                    return self._report(record)
        return None

    def receive(self, peer: str, frame: Frame) -> Frame | None:
        """番号は送り手が決めるため、必ず相手の名前と組にして探す。番号も読めない電文には答えようがないので、捨てる。"""
        kind, identifier = frame.pop("type", None), frame.get("id")
        if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier):
            return None
        with self.lock:
            if kind == "request":
                reason = self._arrive(peer, identifier, frame)
                return dict(type="refused", id=identifier, reason=reason) if reason else dict(type="arrived", id=identifier)
            if kind == "state":
                return self._advance(peer, identifier, frame)
            record = self._sent.get(identifier)
            if kind in ("arrived", "refused") and record is not None and record.peer == peer and record.state == "waiting":
                reason = str(frame.get("reason")).replace("\0", "")[:200]
                self.save(replace(record, state="arrived") if kind == "arrived" else replace(
                    record, state="failed", answer=f"相手のホストが受け取りませんでした（{reason}）。処理は始まっていません。"))
            found, step = self._received.get((peer, identifier)), frame.get("step")
            if kind == "noted" and found is not None and type(step) is int and found.noted < step <= found.step:
                self.save(replace(found, noted=step))
        return None

    def _arrive(self, peer: str, identifier: str, frame: Frame) -> str:
        """保存する。受け取れなければ理由を返し、送り直しを終わらせる。"""
        if (peer, identifier) in self._received:  # 二度目は、保存したことだけを答え直す。
            return ""
        if not _valid(frame, id=str, sender=str, text=str, at=str, about=str) or not (
                _match("SV[1-9][0-9]{0,9}", frame["sender"]) and _match("[0-9T:.+Z-]{1,40}", frame["at"])
                and _match("([0-9a-f]{32})?", frame["about"]) and cast(str, frame["text"]).strip()):
            return "依頼の形が違います。両方の鷺沢システムの版を確かめてください"
        if sum(r.peer == peer and r.state not in _FINAL for r in self._received.values()) >= LIMIT:
            return f"まだ答えていない依頼が {LIMIT} 件あります"
        self.save(Received(identifier, peer, cast(str, frame["sender"]), cast(str, frame["text"]), cast(str, frame["at"]),
                           now(), about=cast(str, frame["about"])))
        return ""

    def _advance(self, peer: str, identifier: str, frame: Frame) -> Frame | None:
        record, step = self._sent.get(identifier), frame.get("step")
        if type(step) is not int:
            return None
        if record is not None and record.peer == peer and record.state in ("waiting", "arrived", "accepted"):
            if (_valid(frame, id=str, step=int, state=str, conversation=str, message=int, answer=str)
                    and frame["state"] in ("accepted", *_FINAL)
                    and _match("(SV[1-9][0-9]{0,9})?", frame["conversation"])):
                record = replace(record, state=str(frame["state"]), conversation=cast(str, frame["conversation"]),
                                 message=cast(int, frame["message"]), answer=cast(str, frame["answer"]))
            else:
                record = replace(record, state="failed", answer="相手の返事の形が違い、読めませんでした。途中まで処理した可能性が"
                                 "あります。両方の鷺沢システムの版を確かめてください。")
            self.save(record)
        return dict(type="noted", id=identifier, step=step)
