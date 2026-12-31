"""配信の管理。名前と設定を持ち、取得・合成する各ホストのあるべき姿（want）を作り、届いた今の姿（have）をまとめる。

want と have は、ホストの中の機能（chrome は拡張、computer_use は操作プログラム）ごとに分ける。同じホストが、タブの取得と合成の両方を受け持つことがあるため。
送るのも受け取るのも、いつもその相手に関わる分の全部で、差分や取り消しはない。同じものが何度届いても、途中が抜けても、結果は変わらない。
SDP も want と have に載る。取得元の offer を合成側の want に、合成側の answer を取得元の want に写すだけで、中身は読まない。
記録は残さない。ランタイムが起動し直すと空の want を送るので、前の配信は相手がすぐにやめる。
"""
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Condition
from time import monotonic
from typing import Any
from uuid import uuid4

from runtime.chrome import Refused
from runtime.peers.relay import Failed
from runtime.steps import now

from .settings import CHROME, COMPUTER_USE, NUMBERS
from .texts import AWAY, CROWDED, HALTED, LARGE, LATE, MISSING, REASONS, UNREADABLE, UNSHARED

Parts = dict[str, dict[str, Any]]  # 機能の名前 → want か have。機能が使えないときの have は {"down": 理由}
Change = Callable[[str], None]

_ANSWER = 10  # 視聴の answer を待つ秒数
_SETTLE = 5  # PUT で、どのソースも準備中でなくなるのを待つ秒数


SDP = 16 * 1024  # SDP 1 件の上限（バイト）。Chrome では 5〜7 KB
_ROOM = 1_000_000  # ホスト間の 1 通に載せる量の上限（バイト）。通信の上限（peers/wire.py の MAX）より少し小さくする。
STOPPED = "stopped_by_user"
_AWAY = "peer", "disconnected", "off", "stopped"  # つながれば戻る理由


# 見る相手。本人なら None。会話なら、computer_use を割り当ててあるか
Reader = bool | None
Picture = Callable[[str, str], dict[str, Any]]


@dataclass(frozen=True)
class Asker:
    """ソースを頼んだ会話。ホストは、受ける側が認証済みの接続から決める。"""
    conversation: str
    role: str
    link: str
    title: str


@dataclass
class _Source:
    key: str
    host: str
    type: str
    number: int
    compositor: str
    asker: Asker
    pin: str | None = None
    told: bool = False  # 今の許可待ちを、会話の台帳に載せた。
    seen_at: str | None = None  # 会話が最後に見た時刻

    @property
    def place(self) -> tuple[object, ...]:
        """同じ取得とみなす単位。タブの番号は会話ごとに付くので、会話も合わせる。"""
        owner = (self.asker.conversation, self.asker.link) if self.type == CHROME else ()
        return self.host, self.type, self.number, self.compositor, owner


@dataclass
class _Viewer:
    offer: str
    reader: Reader
    pin: str | None = None  # answer を返した合成側の起動の印
    answer: str | None = None
    connected: bool = False


@dataclass
class _Stream:
    id: str
    settings: dict[str, Any]
    keys: list[str]  # windows と同じ順の、ソースの key
    viewers: dict[str, _Viewer] = field(default_factory=dict)
    seen_at: str | None = None
    stopped: bool = False  # 本人が合成するホストで止めた。破棄するまで戻さない。操作プログラムは起動し直すと忘れるので、ここで覚える。


class Manager:
    """どのスレッドからも呼べる。changed と waiting は、ロックを放してから呼ぶ。"""

    def __init__(self, reach: Callable[[str], str]) -> None:
        """reach は、ホストに届くなら空、届かなければその理由（texts.py の REASONS のキー）を返す。"""
        self.changed: Change = lambda _: None  # want が変わったホストの名前を渡す。
        self.waiting: Callable[[str, str, str, str, Asker], None] = lambda *_: None  # 許可待ちになったソースの key・ホスト・種類・対象の名前・会話を渡す。
        self.picture: Picture  # 合成するホストと配信の id を渡し、今の 1 コマを待つ。使い始める前に入れる。
        self._reach = reach
        self._moved = Condition()  # 以下を守るロックを兼ねる。
        self._streams = dict[str, _Stream]()
        self._sources = dict[str, _Source]()
        self._haves = dict[str, Parts]()
        self._fresh = set[str]()  # 今の接続で have を受け取ったホスト

    # --- 操作 ---

    def put(self, settings: dict[str, Any], asker: Asker) -> None:
        """settings は、settings.py の fill が返したもの。"""
        with self._change():
            if (halted := self._streams.get(settings["name"])) and halted.stopped:
                raise Failed(409, HALTED)
            previous = dict(self._streams), dict(self._sources)
            counts = {host: self._weigh(host)[0] for host in self._hosts()}
            old = self._streams.get(settings["name"])
            known = {source.place: source for source in self._sources.values() if not self._dead(source)}
            keys = list[str]()
            for window in settings["windows"]:
                found = window["source"]
                fresh = _Source(uuid4().hex, found["host"], found["type"], found[NUMBERS[found["type"]]], settings["compositor"], asker)
                source = known.setdefault(fresh.place, fresh)
                self._sources[source.key] = source
                keys.append(source.key)
            before = (old.settings, old.keys) if old else None
            if old and old.settings["compositor"] == settings["compositor"] and self._state(old)[0] != "failed":
                old.settings, old.keys = settings, keys
            else:
                self._streams[settings["name"]] = _Stream(uuid4().hex, settings, keys)
            self._sweep()
            weights = {host: self._weigh(host) for host in self._hosts()}
            if any(size > _ROOM and count > counts.get(host, 0) for host, (count, size) in weights.items()):  # 増やさない変更と、減らす変更は断らない。
                self._streams, self._sources = previous
                if old and before:
                    old.settings, old.keys = before
                raise Failed(429, CROWDED)

    def destroy(self, name: str) -> None:
        with self._change():
            del self._streams[name]
            self._sweep()

    def settle(self, name: str) -> dict[str, Any]:
        """どのソースも準備中でなくなるか時間が過ぎるまで待って、今の様子を返す。なくなっていれば KeyError。"""
        due = monotonic() + _SETTLE
        with self._moved:
            while (found := self._show(self._streams[name])) and (left := due - monotonic()) > 0 and "starting" in (
                    found["status"], *(each["status"] for each in found["windows"])):
                self._moved.wait(left)
            return found

    def admit(self, name: str, reader: Reader) -> None:
        """見てよいか。配信がなければ Failed、会話に見せる条件を満たさなければ Refused"""
        with self._moved:
            self._admit(name, reader)

    def connect(self, name: str, offer: str, reader: Reader) -> str:
        """合成側の answer を待つ。"""
        if len(offer.encode()) > SDP:
            raise Failed(413, LARGE)
        identifier, viewer = uuid4().hex, _Viewer(offer, reader)
        with self._change():
            stream = self._admit(name, reader)
            if self._down(stream.settings["compositor"], COMPUTER_USE):
                raise Failed(503, AWAY)
            stream.viewers[identifier] = viewer
            if self._weigh(stream.settings["compositor"])[1] > _ROOM:
                del stream.viewers[identifier]
                raise Failed(429, CROWDED)
        due = monotonic() + _ANSWER
        with self._change():
            while viewer.answer is None and stream.viewers.get(identifier) is viewer and self._streams.get(name) is stream and (left := due - monotonic()) > 0:
                self._moved.wait(left)
            if viewer.answer is None:
                stream.viewers.pop(identifier, None)
            self._admit(name, reader)
            if viewer.answer is None:
                raise Failed(504, LATE)
            if reader is not None:
                self._see(stream)
            return viewer.answer

    def frame(self, name: str, reader: Reader) -> dict[str, Any]:
        """合成した映像の今の 1 コマ。待つ間に条件が崩れたら渡さない。"""
        with self._moved:
            stream = self._admit(name, reader)
            host = stream.settings["compositor"]
            if self._down(host, COMPUTER_USE):
                raise Failed(503, AWAY)
        found = self.picture(host, stream.id)
        with self._change():
            if self._admit(name, reader) is not stream:
                raise Failed(404, MISSING)
            self._see(stream)
        return found

    def listing(self) -> list[dict[str, Any]]:
        with self._moved:
            return [self._show(stream) for stream in self._streams.values()]

    # --- 取得・合成するホストとのやり取り ---

    def wants(self, host: str) -> Parts:
        """そのホストに関わる分の全部。本人が止めた配信は載せない。"""
        with self._moved:
            streams = [stream for stream in self._streams.values() if stream.settings["compositor"] == host and not stream.stopped]
            return {CHROME: {"sources": [self._describe(source, taking=True) for source in self._sources.values() if (source.type, source.host) == (CHROME, host)],
                             "streams": []},
                    COMPUTER_USE: {
                        "sources": [self._describe(source, taking=False) for source in self._sources.values() if source.compositor == host],
                        "streams": [{"id": stream.id, **{name: stream.settings[name] for name in ("name", "width", "height", "fps", "background", "volume")},
                                     "windows": [{"source": key, **{name: window[name] for name in ("rect", "z", "fit", "visible", "volume")}}
                                                 for key, window in zip(stream.keys, stream.settings["windows"], strict=True)],
                                     "viewers": [{"id": identifier, "offer": viewer.offer, "by": "user" if viewer.reader is None else "conversation"} for identifier, viewer in stream.viewers.items()],
                                     "ice": []} for stream in streams]}}

    def _describe(self, source: _Source, *, taking: bool) -> dict[str, Any]:
        """taking なら取得する側、違えば合成する側に渡す形"""
        using = [stream.settings for stream in self._streams.values() if source.key in stream.keys]
        chrome = source.type == CHROME
        return {"key": source.key, "type": source.type, "number": source.number, "pin": source.pin, "asker": vars(source.asker),
                "video": {name: max(settings[name] for settings in using) for name in ("width", "height", "fps")},
                "offer": self._found(source.host, CHROME, source.key).get("offer") if chrome and not taking else None,
                "answer": self._found(source.compositor, COMPUTER_USE, source.key).get("answer") if taking else None, "ice": [], "seen_at": source.seen_at}

    def receive(self, host: str, haves: Parts) -> None:
        asks = list[tuple[str, str, str, str, Asker]]()
        with self._change():
            self._haves[host] = haves
            self._fresh.add(host)
            for each in self._sources.values():  # つなぎ直しなどでまた許可待ちになったら、台帳に載せ直す。
                if each.host == host and self._found(host, each.type, each.key).get("status") != "waiting":
                    each.told = False
            for feature, state in ((feature, state) for feature, have in haves.items() for state in have.get("sources", ())):
                source = self._sources.get(state["key"])
                if source is None or (source.host, source.type) != (host, feature):
                    continue
                source.pin = source.pin or state["pin"]
                if state["status"] == "waiting" and state["target"] and not source.told:
                    source.told = True
                    asks.append((source.key, source.host, source.type, state["target"], source.asker))
            for state in haves.get(COMPUTER_USE, {}).get("streams", ()):
                stream = next((each for each in self._streams.values() if each.id == state["id"]), None)
                if stream is None or stream.settings["compositor"] != host:
                    continue
                stream.stopped = stream.stopped or state.get("reason") == STOPPED
                for each in state["viewers"]:
                    if (viewer := stream.viewers.get(each["id"])) is None:
                        continue
                    viewer.connected = each["status"] == "connected"
                    if each["status"] == "closed":
                        del stream.viewers[each["id"]]
                    elif viewer.answer is None and each["answer"]:
                        viewer.answer, viewer.pin = each["answer"], state["pin"]
                # 合成側が起動し直すと、前の視聴者の offer は使えない。視聴側がつなぎ直す。
                stream.viewers = {name: viewer for name, viewer in stream.viewers.items() if viewer.pin in (None, state["pin"])}
        for ask in asks:
            self.waiting(*ask)

    def met(self) -> None:
        """どこかのホストに届くかが変わった。"""
        with self._change():
            pass

    def parted(self, host: str) -> None:
        """切れたか、つながり直した。前に聞いた「会話に見せてよい」は、聞き直すまで使わない。"""
        with self._change():
            self._fresh.discard(host)

    @contextmanager
    def _change(self) -> Iterator[None]:
        """この中で変えたことに合わせて、見せてよくなくなった会話の視聴を切り、want が変わったホストに知らせる。"""
        changed = set[str]()
        try:
            with self._moved:
                before = {host: self.wants(host) for host in self._hosts()}
                try:
                    yield
                finally:
                    for stream in self._streams.values():
                        away = self._down(stream.settings["compositor"], COMPUTER_USE)  # 切れた先では、会話の視聴はもう切ってある（agent.py の parted）。
                        stream.viewers = {key: viewer for key, viewer in stream.viewers.items()
                                          if not stream.stopped and (viewer.reader is None or not away and not self._blocked(stream, viewer.reader))}
                    changed = {host for host in before.keys() | self._hosts() if self.wants(host) != before.get(host)}
                    self._moved.notify_all()
        finally:
            for host in changed:
                self.changed(host)

    # --- 内部。ロックを取ってから呼ぶ ---

    def _admit(self, name: str, reader: Reader) -> _Stream:
        if (stream := self._streams.get(name)) is None:
            raise Failed(404, MISSING)
        if stream.stopped:
            raise Failed(410, REASONS[STOPPED])
        if blocked := self._blocked(stream, reader):
            raise Refused(403, {"error": UNSHARED.format(names="・".join(blocked)) if reader else UNREADABLE.format(names="・".join(blocked)), "blocked": blocked})
        return stream

    def _blocked(self, stream: _Stream, reader: Reader) -> list[str]:
        """会話に見せられないソースを使っている windows の名前。本人なら空。隠したものも、音は出るので含める。"""
        if reader is None:
            return []
        return [window["name"] for window, key in zip(stream.settings["windows"], stream.keys, strict=True)
                if not self._shareable(self._sources[key]) or not reader and window["source"]["type"] == COMPUTER_USE]

    def _shareable(self, source: _Source) -> bool:
        """取得する側が、会話に見せてよいと今も答えているか。確かめられなければ偽"""
        return source.host in self._fresh and not self._down(source.host, source.type) and self._found(source.host, source.type, source.key).get("shareable") is True

    def _weigh(self, host: str) -> tuple[int, int]:
        """そのホストに関わる配信・ソース・視聴者の数と、want か have の大きさの見積もり（バイト）。これから届く SDP は、どれも上限の大きさとみなす。"""
        parts = self.wants(host)
        sources, streams = [each for part in parts.values() for each in part["sources"]], parts[COMPUTER_USE]["streams"]
        viewers = sum(len(stream["viewers"]) for stream in streams)
        texts = viewers + sum(each["type"] == CHROME for each in sources)
        return len(sources) + len(streams) + viewers, len(json.dumps(parts)) + texts * SDP * 11 // 10  # JSON にすると、改行の分が 1 割弱増える。

    def _see(self, stream: _Stream) -> None:
        stream.seen_at = now()
        for key in stream.keys:
            self._sources[key].seen_at = stream.seen_at

    def _hosts(self) -> set[str]:
        return {stream.settings["compositor"] for stream in self._streams.values()} | {source.host for source in self._sources.values()}

    def _sweep(self) -> None:
        used = {key for stream in self._streams.values() for key in stream.keys}
        self._sources = {key: source for key, source in self._sources.items() if key in used}

    def _part(self, host: str, feature: str) -> dict[str, Any]:
        return self._haves.get(host, {}).get(feature, {})

    def _down(self, host: str, feature: str) -> str:
        """その機能に届かない理由。届くなら空"""
        return self._reach(host) or str(self._part(host, feature).get("down", ""))

    def _found(self, host: str, feature: str, key: str) -> Mapping[str, Any]:
        """最後に届いた、ソースの今の姿"""
        return next((each for each in self._part(host, feature).get("sources", ()) if each["key"] == key), {})

    def _state_of(self, source: _Source) -> tuple[str, str | None, Mapping[str, Any]]:
        """取得する側がまだ配信していなければそちら、していれば合成する側の様子"""
        found: Mapping[str, Any] = {}
        for host, feature in dict.fromkeys(((source.host, source.type), (source.compositor, COMPUTER_USE))):
            if reason := self._down(host, feature):
                return "disconnected" if reason in _AWAY else "unavailable", reason, {}
            found = self._found(host, feature, source.key)
            if (status := found.get("status", "starting")) != "running":
                return status, found.get("reason"), {}
        return "running", None, found

    def _dead(self, source: _Source) -> bool:
        """放っておいても戻らない。次の PUT で、番号を結び付ける所と許可の確認からやり直す。"""
        status, reason, _ = self._state_of(source)
        return status == "denied" or status == "unavailable" and reason != "minimized"

    def _state(self, stream: _Stream) -> tuple[str, str | None]:
        host = stream.settings["compositor"]
        if stream.stopped:
            return "failed", STOPPED
        if reason := self._down(host, COMPUTER_USE):
            return "disconnected" if reason in _AWAY else "failed", reason
        found: Mapping[str, Any] = next((each for each in self._part(host, COMPUTER_USE).get("streams", ()) if each["id"] == stream.id), {})
        return found.get("status", "starting"), found.get("reason")

    def _show(self, stream: _Stream) -> dict[str, Any]:
        def shown(window: dict[str, Any], key: str) -> dict[str, Any]:
            status, reason, found = self._state_of(self._sources[key])
            return {**window, "shareable": self._shareable(self._sources[key]), "status": status, "reason": reason, "message": REASONS.get(reason, REASONS["failed"]) if reason else None,
                    "width": found.get("width"), "height": found.get("height")}

        status, reason = self._state(stream)
        return {**stream.settings, "status": status, "reason": reason, "viewers": sum(viewer.connected for viewer in stream.viewers.values()) if status == "running" else 0,
                "shareable": not self._blocked(stream, True), "seen_at": stream.seen_at,
                "windows": [shown(window, key) for window, key in zip(stream.settings["windows"], stream.keys, strict=True)]}
