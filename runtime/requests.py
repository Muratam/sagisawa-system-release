"""ユーザーの許可を待っている、Chrome と computer_use の依頼。ユーザーが Web UI（/pc/）か操作先で答えたら、依頼した会話に一度だけ知らせる。

台帳は、依頼した会話のあるホストが持つ。許可の判定・対象の照合・期限・消費は、操作先（拡張と操作プログラム）だけが行う。
操作先は、残っている依頼とユーザーの答えの全部を、変わるたびと、つながるたびに知らせる（report）。答えは、会話が結果を知るまで残っている。
台帳はその一覧に合わせるだけなので、同じ知らせが何度届いても、途中の知らせが抜けても、結果は変わらない。一覧にない依頼は、答えようがないか、
会話がもう結果を知っているので、知らせずに終える。依頼は番号ごとに独立していて、会話に届いた発言では終わらない。

別のホストの操作先とは、自分の依頼があるときだけ watch を送り、相手がその接続の間、一覧（state）を送り返す。古い版は知らない種類の電文で接続ごと
切るので、今の接続で番号を返したか、つながったときに GET /permission-requests を読めた相手（peers/desk.py）にだけ送る。
"""
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from threading import RLock
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

from .chrome.operations import LOOKUPS
from .computer_use.operations import NAME
from .events import Events
from .metadata import Permitted
from .notices import NOTIFIED
from .shape import rename
from .steps import now

if TYPE_CHECKING:
    from .conversations.manager import Conversations
    from .history import History
    from .peers.link import Frame

Feature = Literal["chrome", "computer_use"]
Result = Literal["allowed", "denied"]
Asks = dict[str, Result | None]  # 依頼の番号と、ユーザーの答え。まだなら None

_KIND = "requests"
_ID = re.compile("[0-9a-f]{32}")


@dataclass(frozen=True)
class Request:
    id: str
    conversation: str
    feature: Feature
    host: str  # 操作先のホスト。空なら手元
    target: str  # サイトかアプリの名前。どちらにも結び付かない取得なら Chrome か ComputerUse
    needs: str  # read・operate・act（重要操作の 1 回だけ）・upload（ファイルを渡す）・stream（タブの配信を始めるために、拡張のアイコンを押す）・tabs（全タブ一覧）・history（閲覧履歴）・apps（全アプリ一覧）・installed_apps（インストール済みアプリ一覧）・attach（未割当のタブかウインドウ）。tabs からは 1 回だけの取得
    action: str | None
    at: str
    result: Result | None = None  # 会話にまだ知らせていない、ユーザーの答え


def _asks(found: object) -> Asks:
    if not isinstance(found, dict) or not all(isinstance(each, str) and result in (None, "allowed", "denied") for each, result in found.items()):
        raise ValueError
    return found


class Requests:
    """Link の Channel も兼ねる。ロックは最も外側で取り、会話や Events のロックを持ったまま呼ばない。"""

    def __init__(self, events: Events, calls: "Conversations", name: str) -> None:
        """name は、このホストの名前。"""
        self.changed: Callable[[str], None] = lambda _: None  # 相手に送るものができたら、名前と一緒に呼ぶ。
        self._events, self._calls, self._name = events, calls, name
        self._lock = RLock()
        self._records = {each["id"]: Request(**each) for saved in events.load(_KIND) for each in saved["requests"]}
        self._ended = dict[str, str]()  # この起動の間に終わったものと、その会話
        self._busy = Counter[str]()  # 会話ごとの、応答を待っている操作の数
        self._added = Counter[str]()  # 操作先のホストごとの、台帳に載せた回数
        self._reported = dict[str, dict[str, Asks]]()  # 手元の操作先が最後に知らせた一覧。機能 → 会話のあるホスト（空なら手元）→ 依頼
        self._version = 0  # _reported が変わるたびに増える。
        self._able = set[str]()  # 今の接続で、この通信を知っていると分かった相手
        self._watching = set[str]()  # 今の接続で、一覧を求めた相手

    # --- 依頼した会話の側 ---

    @contextmanager
    def asking(self, chat: "History") -> Iterator[str]:
        """会話の 1 つの操作の間。答えを待つ操作は、その応答で結果を渡すので、終わるまで通知を送らない。

        渡すのは、ユーザーに尋ねることになったときに、操作先が付ける番号。前から尋ねていれば、前の番号のまま。
        """
        with self._lock:
            self._busy[chat.id] += 1
        try:
            yield uuid4().hex
        finally:
            with self._lock:
                self._busy[chat.id] -= 1

    def note(self, chat: "History", feature: Feature, host: str, operation: str, body: dict[str, Any]) -> dict[str, Any]:
        """操作の応答が許可待ちなら台帳に載せ、答えが自動で届くかを加えて返す。host は操作先で、手元なら空。"""
        if (reason := body.get("reason")) not in ("permission", "confirm"):
            return body
        error = body["error"]
        body = {**body, "notify": False, "error": f"{error}。回答は自動で届きません。許可したらこの会話で知らせるようユーザーに頼んでください"}
        identifier = body.pop("request_id", None)
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):  # 操作先が、答えを届けられない版
            return body
        needs = str(body.get("needs") or LOOKUPS.get(operation) or ("upload" if operation == "upload" else "act"))  # Chrome の 1 回だけの許可の断りには、needs がない。
        action = str(body["confirmation"]["name"]) or None if reason == "confirm" else None
        target = str(body.get("app") or NAME) if feature == "computer_use" else "Chrome" if operation in LOOKUPS else str(body["site"])
        with self._lock:
            old = self._records.get(identifier)
            if old and (old.conversation, old.feature, old.host) != (chat.id, feature, host):
                return body
            self._add(Request(identifier, chat.id, feature, host, target,
                              old.needs if old and old.needs == "operate" else needs, action, old.at if old else now()))
            if identifier not in self._records:
                return body
        self.changed(host)  # 別のホストなら、watch を送り直して、今の一覧を受け取る。
        return {**body, "error": f"{error}{NOTIFIED}", "request_id": identifier, "notify": True}

    def expect(self, identifier: str, conversation: str, feature: str, host: str, target: str, needs: str) -> None:
        """操作の応答によらず、操作先が先に尋ねた依頼を載せる。配信（runtime/streaming/）が使う。host は操作先で、手元なら空。"""
        with self._lock:
            self._add(Request(identifier, conversation, cast(Feature, feature), host, target, needs, None, now()))
        self.changed(host)

    def _add(self, record: Request) -> None:
        self._put(record)
        self._added[record.host] += 1
        self._able.add(record.host)
        if not record.host and record.feature in self._reported:  # 載せる前に答えが届いていることがある。
            self._follow("", record.feature, self._reported[record.feature].get("", {}))

    def _follow(self, host: str, feature: str, asks: Asks) -> None:
        for record in [each for each in self._records.values() if (each.host, each.feature) == (host, feature)]:
            if record.id not in asks:
                self._end(record)
            elif (result := asks[record.id]) not in (None, record.result):
                self._put(replace(record, result=result))

    def step(self) -> None:
        """操作ループから繰り返し呼ぶ。ユーザーが会話を終えていれば依頼を終え、答えは、返答が終わってから知らせる。

        ランタイムの再起動や休止で動いていないだけの会話の分は残す。
        """
        with self._lock:
            for record in list(self._records.values()):
                history = self._calls.history(record.conversation)
                if not history.running and (history.ending == "stopped" or not history.resumable):
                    self._end(record)
                elif record.result and not self._busy[history.id] and not history.pending():
                    self._tell(record, record.result)

    def _tell(self, record: Request, result: Result) -> None:
        metadata = Permitted(kind="permission", request=record.id, feature=record.feature, host=record.host or self._name, target=record.target,
                             needs=record.needs, action=record.action, result=result)
        with self._calls._lock, suppress(RuntimeError):  # まだ動いていなければ、次の機会を待つ。
            self._calls._target(record.conversation, http=True).submit(
                "", notification=True, metadata=metadata, attach=lambda _: self._end(record))

    def _put(self, record: Request) -> None:
        self._records[record.id] = record
        self._ended.pop(record.id, None)
        self._save(record.conversation)

    def _end(self, record: Request) -> None:
        del self._records[record.id]
        self._ended[record.id] = record.conversation
        self._save(record.conversation)

    def _save(self, conversation: str) -> None:
        with self._events.settle():
            self._events.put(_KIND, conversation, {"requests": [asdict(each) for each in self._records.values() if each.conversation == conversation]})
            self._events.emit("conversation.requests", conversation=conversation)

    # --- 一覧と取消 ---

    def _shown(self, record: Request) -> dict[str, object]:
        found = {**asdict(record), "host": record.host or self._name}
        del found["result"]
        result: dict[str, object] = rename(found, {"conversation": "conversation_id", "target": "target_name"})
        return result

    def listing(self) -> list[dict[str, object]]:
        """答えを待っているもの。古い順"""
        with self._lock:
            return [self._shown(each) for each in sorted(self._records.values(), key=lambda each: each.at) if not each.result]

    def owner(self, identifier: str) -> str:
        """依頼した会話。終わったものも含む。"""
        with self._lock:
            return self._ended.get(identifier) or self._records[identifier].conversation

    def cancel(self, identifier: str) -> dict[str, object]:
        """答えを会話に知らせないようにする。操作先の許可も、ほかの依頼も変えない。"""
        with self._lock:
            if identifier in self._ended:
                raise ValueError("この許可待ちはすでに終了しています")
            record = self._records[identifier]
            self._end(record)
            return self._shown(record)

    # --- 操作先の側 ---

    def report(self, feature: Feature, found: Sequence[Mapping[str, Any]]) -> None:
        """手元の拡張か操作プログラムに残っている依頼の全部。owner は依頼した会話（chrome.Owner の文字列）、result はユーザーの答えで、まだなら None。"""
        asks = dict[str, Asks]()
        for each in found:
            asks.setdefault(each["owner"].partition("/")[0], {})[each["request"]] = each["result"]
        with self._lock:
            self._reported[feature] = asks
            self._version += 1
            self._follow("", feature, asks.get("", {}))
            watching = list(self._watching)
        for peer in watching:
            self.changed(peer)

    # --- Link の Channel ---

    def met(self, peer: str) -> None:
        """つながったか、切れた。"""
        with self._lock:
            self._able.discard(peer)
            self._watching.discard(peer)

    def waits(self, peer: str) -> bool:
        """この相手の操作先で答えを待つ依頼があるか。"""
        with self._lock:
            return any(each.host == peer for each in self._records.values())

    def allow(self, peer: str) -> None:
        """相手がこの通信を知っている。"""
        with self._lock:
            self._able.add(peer)
        self.changed(peer)

    def next(self, peer: str, sent: set[object]) -> "Frame | None":
        with self._lock:
            mark = "watch", self._added[peer]
            if mark not in sent and peer in self._able and self.waits(peer):
                sent.add(mark)
                return dict(type="watch")
            mark = "state", self._version
            if mark not in sent and peer in self._watching:
                sent.add(mark)
                return self._state(peer)
        return None

    def _state(self, peer: str) -> "Frame":
        """知らせがまだ一度もない機能は載せない。再起動の直後に、依頼がなくなったと取り違えさせないため。"""
        return dict(type="state", asks={feature: asks.get(peer, {}) for feature, asks in self._reported.items()})

    def receive(self, peer: str, frame: "Frame") -> "Frame | None":
        with self._lock, suppress(KeyError, ValueError, AttributeError):
            if frame["type"] == "watch":
                self._watching.add(peer)
                return self._state(peer)
            if frame["type"] == "state":
                for feature, asks in cast(dict[str, object], frame["asks"]).items():
                    self._follow(peer, feature, _asks(asks))
        return None
