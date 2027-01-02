"""配信の管理。名前と設定を持ち、取得・合成する各ホストのあるべき姿（want）を作り、届いた今の姿（have）をまとめる。

want と have は、ホストの中の機能（chrome は拡張、computer_use は操作プログラム）ごとに分ける。同じホストが、タブの取得と合成の両方を受け持つことがあるため。
送るのも受け取るのも、いつもその相手に関わる分の全部で、差分や取り消しはない。同じものが何度届いても、途中が抜けても、結果は変わらない。
AI の操作した所は、GET /streaming/events で見ている人がいる間だけ、want のソースの pointer で頼み、have のソースの pointer で受け取る。
SDP も want と have に載る。取得元の offer を合成側の want に、合成側の answer を取得元の want に写すだけで、中身は読まない。
履歴（history.py）は、全ソースを会話に見せてよい間だけ want の history で頼む。見せてよくなくなったら外し、相手は確保した区間も含めて全部消す。
読んでよくないページを開いたタブは、拡張が黒い絵と無音に替えて送り続けるので、会話に見せてよいまま。映したサイトの許可が後で取り消されたときは、履歴を始めからにする（have の revoked）。
設定と、ユーザーが止めたことは、変わるたびに記録（runtime/store.py の records）に全部を残し、起動時に戻す。視聴者と履歴は残さない。
配信とソースの番号も同じまま戻すので、取得・合成する側が動き続けていれば、止まらずに続く。起動し直していれば、印（pin）の違いで分かり、
タブは戻さず、窓は have で受け取ってあった材料（window）で同じ窓と確かめられたときだけ、取り直す。許可は、いつも取得する側が今のもので確かめる。
"""
import json
import sys
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from threading import Condition, Timer
from time import monotonic, time
from typing import Any
from uuid import uuid4

from runtime.events import Events
from runtime.owners import Refused
from runtime.peers.relay import Failed
from runtime.steps import now

from .events import LASTING, Mark, Pane, add
from .events import show as show_mark
from .history import Hold, Tape
from .settings import CHROME, COMPUTER_USE, NUMBERS, check, fill
from .texts import AWAY, BLACKOUT, CLOSING, CROWDED, HALTED, LARGE, LATE, MISSING, OLD_COMPOSITOR, REASONS, RESTARTED, UNKEPT, UNREADABLE, UNRECORDED, UNRESTORED, UNSHARED

Parts = dict[str, dict[str, Any]]  # 機能の名前 → want か have。機能が使えないときの have は {"down": 理由}
Change = Callable[[str], None]

_ANSWER = 10  # 視聴の answer を待つ秒数
_HOLD = 25  # 変化がないとき、GET /streaming/events を待たせる秒数。画面の中継（web/gateway.py）や runtime_api が諦めるより短くする。
_LEASE = 30  # 見る人がいなくなってから、操作した所を頼むのをやめるまでの秒数。次の待ち受けまでの間に、頼み直さない。
_MARKS = 64  # 配信ごとに覚える操作の数
_LABELS, _HOLDS = 16, 16  # 配信ごとに覚える時刻と、確保する区間の数。超えたら古い方から忘れる。
_SETTLE = 5  # PUT で、どのソースも準備中でなくなるのを待つ秒数


SDP = 16 * 1024  # SDP 1 件の上限（バイト）。Chrome では 5〜7 KB
_ROOM = 1_000_000  # ホスト間の 1 通に載せる量の上限（バイト）。通信の上限（peers/wire.py の MAX）より少し小さくする。
STOPPED = "stopped_by_user"
_KIND = "streaming"
_UNBOUND = "unbound"  # 番号をどのタブか窓に結び付けたか分からないまま起動し直したソースの pin。どの起動の印とも違うので、番号だけでは取らせない。
_AWAY = "peer", "disconnected", "off"  # つながれば戻る理由


# 見る相手。ユーザーなら None。会話なら、computer_use を割り当ててあるか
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
    number: int  # pin の起動での番号。窓では、操作プログラムが起動し直して取り直すと、今の番号に変わる。
    compositor: str
    asker: Asker
    pin: str | None = None  # 番号を結び付けた、取得する側の起動の印
    window: dict[str, Any] | None = None  # 起動し直しても同じ窓かを、操作プログラムが確かめる材料。中身は読まない。
    end: tuple[str, str] | None = None  # 次の PUT まで戻さないと決めた状態と理由。取得する側は起動し直すと忘れるので、ここで覚える。
    told: tuple[str, str] | None = None  # 会話の台帳に載せた、今の許可待ちの理由と対象の名前
    seen_at: str | None = None  # 会話が最後に見た時刻
    traced: int = 0  # 最後に受け取った操作の、取得する側の時刻

    @property
    def place(self) -> tuple[object, ...]:
        """同じ取得とみなす単位。タブの番号は会話ごとに付くので、会話も合わせる。"""
        owner = (self.asker.conversation, self.asker.link) if self.type == CHROME else ()
        return self.host, self.type, self.number, self.compositor, owner

    @property
    def wanted(self) -> bool:
        """want に載せるか。断られたタブは載せる。外すと、拡張が、まだ会話に届いていない答えも消す。同じ key では二度と始めない。"""
        return self.end is None or self.type == CHROME and self.end[0] == "denied"

    def saved(self) -> dict[str, Any]:
        return {**{name: getattr(self, name) for name in ("key", "host", "type", "number", "compositor", "pin", "window", "end")}, "asker": vars(self.asker)}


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
    marks: deque[Mark] = field(default_factory=lambda: deque[Mark](maxlen=_MARKS))
    last: Mark | None = None  # 最後の操作。そのソースが使えなくなったら None。marks に残る前の操作には戻さない。
    seen_at: str | None = None
    tape: Tape | None = None  # 録らせている履歴。録らせていなければ None
    labels: dict[str, float] = field(default_factory=dict)  # 会話が記録した時刻（Unix 時刻）
    stopped: bool = False  # ユーザーが合成するホストで止めた。破棄するまで戻さない。


@dataclass
class _Watch:
    """GET /streaming/events で見られている名前。配信がまだなくてもよい。"""
    waiting: int = 0
    left: float = 0  # 最後の 1 人がいなくなった時刻（monotonic）
    rev: int = 0
    view: dict[str, object] | None = None  # rev のときの姿
    mark: int = 0  # rev のときの、最後の操作の rev。同じ時刻に同じ所を続けて押すと、姿は変わらない。


class Manager:
    """どのスレッドからも呼べる。changed と waiting は、ロックを放してから呼ぶ。"""

    def __init__(self, reach: Callable[[str], str], events: Events, entitled: Callable[[Asker, str], bool]) -> None:
        """reach は、ホストに届くなら空、届かなければその理由（texts.py の REASONS のキー）を返す。entitled は、前の起動で頼んだ会話が、今もその種類のソースを頼めるか。"""
        self.changed: Change = lambda _: None  # want が変わったホストの名前を渡す。
        self.waiting: Callable[[str, str, str, str, str, Asker], None] = lambda *_: None  # 許可待ちになったソースの key・ホスト・種類・理由・対象の名前・会話を渡す。
        self.picture: Picture  # 合成するホストと配信の id を渡し、今の 1 コマを待つ。使い始める前に入れる。
        self._reach = reach
        self._moved = Condition()  # 以下を守るロックを兼ねる。
        self._streams = dict[str, _Stream]()
        self._sources = dict[str, _Source]()
        self._haves = dict[str, Parts]()
        self._fresh = set[str]()  # 今の接続で have を受け取ったホスト
        self._watches = dict[str, _Watch]()
        self._rev = 0
        self._lapse: Timer | None = None  # 見られなくなった名前を外す予定
        self._closing = False
        self._events = events
        self._saved = self._body()
        with self._change():  # 戻さないと決めたことも残す。
            for each in events.load(_KIND):
                self._restore(each, entitled)

    def _restore(self, found: dict[str, Any], entitled: Callable[[Asker, str], bool]) -> None:
        """前の起動の配信を戻す。読めない配信は、それだけを諦めてログに残す。"""
        for each in found["sources"]:
            with suppress(KeyError, TypeError, ValueError):
                source = _Source(**{**each, "asker": Asker(**each["asker"]), "pin": each["pin"] or _UNBOUND, "end": each["end"] and tuple(each["end"])})
                if source.end is None and not entitled(source.asker, source.type):
                    source.end = "unavailable", "asker"
                self._sources[source.key] = source
        for each in found["streams"]:
            try:
                check(each["settings"])
                settings, keys = fill(each["settings"]), each["keys"]
                if len(keys) != len(settings["windows"]) or not self._sources.keys() >= set(keys):
                    raise ValueError("ソースの記録がありません")
                self._streams[settings["name"]] = _Stream(each["id"], settings, keys, stopped=each["stopped"])
            except (KeyError, TypeError, ValueError) as error:
                print(UNRESTORED.format(name=(each.get("settings") or {}).get("name"), error=error), file=sys.stderr, flush=True)
        self._sweep()

    def _body(self) -> dict[str, object]:
        """記録に残す、今の全部"""
        return {"sources": [source.saved() for source in self._sources.values()],
                "streams": [{"id": stream.id, "settings": stream.settings, "keys": stream.keys, "stopped": stream.stopped} for stream in self._streams.values()]}

    def close(self) -> None:
        with self._moved:
            self._closing = True
            if self._lapse:
                self._lapse.cancel()
            self._moved.notify_all()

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
                found = window["capture"]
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

    # --- 履歴（history.py が使う） ---

    def tape(self, name: str, reader: Reader) -> tuple[Tape, dict[str, float]]:
        """今の履歴と、記録した時刻。見てはいけないか、録っていなければ Failed"""
        with self._moved:
            stream = self._admit(name, reader)
            if (state := self._recording(stream)) != "recording" or stream.tape is None:
                raise Failed(*{"off": (409, UNKEPT), "outdated": (503, OLD_COMPOSITOR)}.get(state, (409, UNRECORDED)))
            return stream.tape, dict(stream.labels)

    def still(self, name: str, tape: Tape, reader: Reader, *, seen: bool = False) -> None:
        """同じ履歴が続いていて、今も見てよいか。違えば Failed。seen なら、会話が見たことを残す。"""
        with self._change() if seen else self._moved:
            stream = self._admit(name, reader)
            if stream.tape is not tape:
                raise Failed(409, RESTARTED)
            if seen:
                self._see(stream)

    def mark(self, name: str, label: str, reader: Reader) -> float:
        at = time()
        self.tape(name, reader)
        with self._moved:
            labels = self._admit(name, reader).labels
            labels.pop(label, None)
            labels[label] = at
            while len(labels) > _LABELS:
                del labels[next(iter(labels))]
        return at

    def keep(self, name: str, tape: Tape, hold: Hold, reader: Reader) -> bool:
        """区間を確保させて、答えを待つ。範囲から外れたなどで確保できなければ偽"""
        due = monotonic() + _ANSWER
        with self._change():
            self.still(name, tape, reader)
            tape.holds[hold.id] = hold
            while len(tape.holds) > _HOLDS:
                del tape.holds[next(iter(tape.holds))]
        with self._moved:
            self._moved.wait_for(lambda: hold.held or tape.holds.get(hold.id) is not hold, max(0, due - monotonic()))
        with self._change():
            self.still(name, tape, reader)
            if not hold.held:
                tape.holds.pop(hold.id, None)
        return hold.held

    def expire(self) -> None:
        """期限の過ぎた区間を捨てさせる。"""
        with self._change():
            for stream in self._streams.values():
                if stream.tape:
                    stream.tape.holds = {key: hold for key, hold in stream.tape.holds.items() if hold.until > time()}

    def _record(self, stream: _Stream) -> None:
        """録ってよいかを今の様子に合わせる。録ってはいけない間の分と、もう許可を追えないソースの分を残さないよう、途切れたら始めからにする。"""
        settings = stream.settings
        able = settings["history_seconds"] and not stream.stopped and not self._down(settings["compositor"], COMPUTER_USE) and not self._blocked(stream, True)
        founds = [(key, self._found(self._sources[key].host, self._sources[key].type, key)) for key in stream.keys]
        basis = (*(settings[name] for name in ("width", "height", "fps")), frozenset((key, found.get("lapses"), found.get("revoked")) for key, found in founds)) if able else None
        if stream.tape is None or stream.tape.basis != basis:
            stream.tape = Tape(settings["compositor"], stream.id, basis) if able else None

    def _recording(self, stream: _Stream) -> str:
        if not stream.settings["history_seconds"]:
            return "off"
        state = self._output(stream)
        if state and "history" not in state:
            return "outdated"
        return "recording" if stream.tape and (state.get("history") or {}).get("id") == stream.tape.id else "waiting"

    def histories(self) -> list[tuple[str, int, str]]:
        """配信の名前と、履歴の秒数と状態"""
        with self._moved:
            return [(name, stream.settings["history_seconds"], self._recording(stream)) for name, stream in self._streams.items()]

    def listing(self) -> list[dict[str, Any]]:
        with self._moved:
            return [self._show(stream) for stream in self._streams.values()]

    def events(self, name: str, after: int | None) -> dict[str, object]:
        """after が今の rev と同じ間は待って、今の姿と、after より後の操作を返す。"""
        due = monotonic() + _HOLD
        with self._moved:
            if known := self._watches.get(name):
                known.waiting += 1
        if not known:
            with self._change():  # 取得する側に、操作した所を頼む。
                self._watches.setdefault(name, _Watch()).waiting += 1
        try:
            with self._moved:
                while True:
                    if self._closing:
                        raise Failed(503, CLOSING)
                    watch, until = self._look(name)
                    if watch.rev != after or (left := due - monotonic()) <= 0:
                        break
                    self._moved.wait(min(left, until - time()) if until else left)
                assert watch.view is not None
                stream = self._streams.get(name)
                panes = self._panes(stream) if stream else []
                actions = [show_mark(panes, mark) for mark in stream.marks if mark.action in LASTING and mark.rev > after] if stream and after is not None else []
                return {"rev": watch.rev, "server_time": now(), "name": name, **watch.view, "actions": [each for each in actions if each]}
        finally:
            with self._moved:
                watch = self._watches[name]
                watch.waiting -= 1
                watch.left = monotonic()
                self._plan()

    # --- 取得・合成するホストとのやり取り ---

    def wants(self, host: str) -> Parts:
        """そのホストに関わる分の全部。ユーザーが止めた配信は載せない。"""
        with self._moved:
            streams = [stream for stream in self._streams.values() if stream.settings["compositor"] == host and not stream.stopped]
            return {CHROME: {"sources": [self._describe(source, taking=True) for source in self._sources.values() if (source.type, source.host) == (CHROME, host) and source.wanted],
                             "streams": []},
                    COMPUTER_USE: {
                        "sources": [self._describe(source, taking=False) for source in self._sources.values() if source.compositor == host and source.wanted],
                        "streams": [{"id": stream.id, **{name: stream.settings[name] for name in ("name", "width", "height", "fps", "volume")}, "background": stream.settings["background_color"],
                                     "windows": [{"source": key, **{name: window[name] for name in ("rect", "z", "fit", "visible", "volume")}}
                                                 for key, window in zip(stream.keys, stream.settings["windows"], strict=True)],
                                     "viewers": [{"id": identifier, "offer": viewer.offer, "by": "user" if viewer.reader is None else "conversation"} for identifier, viewer in stream.viewers.items()],
                                     "history": stream.tape and {"id": stream.tape.id, "seconds": stream.settings["history_seconds"],
                                                                 "holds": [{"id": hold.id, "start": hold.start, "end": hold.end} for hold in stream.tape.holds.values()]},
                                     "ice": []} for stream in streams]}}

    def _describe(self, source: _Source, *, taking: bool) -> dict[str, Any]:
        """taking なら取得する側、違えば合成する側に渡す形"""
        using = [stream.settings for stream in self._streams.values() if source.key in stream.keys]
        chrome = source.type == CHROME
        return {"key": source.key, "type": source.type, "number": source.number, "pin": source.pin, "window": source.window, "asker": vars(source.asker),
                "video": {name: max(settings[name] for settings in using) for name in ("width", "height", "fps")},
                "offer": self._found(source.host, CHROME, source.key).get("offer") if chrome and not taking else None,
                "answer": self._found(source.compositor, COMPUTER_USE, source.key).get("answer") if taking else None, "ice": [], "seen_at": source.seen_at,
                "pointer": taking == chrome and any(settings["name"] in self._watches for settings in using)}

    def receive(self, host: str, haves: Parts) -> None:
        asks = list[tuple[str, str, str, str, str, Asker]]()
        with self._change():
            self._haves[host] = haves
            fresh = host in self._fresh
            self._fresh.add(host)
            for each in self._sources.values():  # つなぎ直しなどでまた許可待ちになったら、台帳に載せ直す。
                if each.host == host and not self._found(host, each.type, each.key).get("target"):
                    each.told = None
            for feature, state in ((feature, state) for feature, have in haves.items() for state in have.get("sources", ())):
                source = self._sources.get(state["key"])
                if source is None or (source.host, source.type) != (host, feature):
                    continue
                if state.get("window"):
                    source.number, source.pin, source.window = state["number"], state["pin"], state["window"]
                source.pin = source.pin or state["pin"]
                if state["status"] == "denied":
                    source.end = "denied", state["reason"]
                self._trace(source, state.get("pointer") or [], fresh)
                if state["status"] == "waiting" and state["target"] and source.told != (told := (state["reason"], state["target"])):
                    source.told = told
                    asks.append((source.key, source.host, source.type, *told, source.asker))
            for state in haves.get(COMPUTER_USE, {}).get("streams", ()):
                stream = next((each for each in self._streams.values() if each.id == state["id"]), None)
                if stream is None or stream.settings["compositor"] != host:
                    continue
                stream.stopped = stream.stopped or state.get("reason") == STOPPED
                if stream.tape and (kept := state.get("history") or {}).get("id") == stream.tape.id:
                    for each in kept["holds"]:
                        if (hold := stream.tape.holds.get(each["id"])) and each["status"] == "held":
                            hold.held, hold.start, hold.end = True, each["start"], each["end"]
                        else:
                            stream.tape.holds.pop(each["id"], None)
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
        """この中で変えたことに合わせて、見せてよくなくなった会話の視聴を切り、記録に残し、want が変わったホストに知らせる。"""
        changed = set[str]()
        try:
            with self._moved:
                before = {host: self.wants(host) for host in self._hosts()}
                try:
                    yield
                finally:
                    for stream in self._streams.values():
                        self._drop_marks(stream)
                        self._record(stream)
                        away = self._down(stream.settings["compositor"], COMPUTER_USE)  # 切れた先では、会話の視聴はもう切ってある（agent.py の parted）。
                        stream.viewers = {key: viewer for key, viewer in stream.viewers.items()
                                          if not stream.stopped and (viewer.reader is None or not away and not self._blocked(stream, viewer.reader))}
                    if (body := self._body()) != self._saved:
                        self._saved = body
                        with self._events.settle():
                            self._events.put(_KIND, "streams", body)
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
        """会話に見せられないソースを使っている windows の名前。ユーザーなら空。隠したものも、音は出るので含める。"""
        if reader is None:
            return []
        return [window["name"] for window, key in zip(stream.settings["windows"], stream.keys, strict=True)
                if not self._shareable(self._sources[key]) or not reader and window["capture"]["type"] == COMPUTER_USE]

    def _shareable(self, source: _Source) -> bool:
        """取得する側が、会話に見せてよいと今も答えているか。確かめられなければ偽"""
        return source.end is None and source.host in self._fresh and not self._down(source.host, source.type) and self._found(source.host, source.type, source.key).get("shareable") is True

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
        """取得する側がまだ配信していなければそちら、していれば合成する側の様子。running に理由があれば、取得する側が黒い絵と無音に替えている。"""
        if source.end:
            return *source.end, {}
        found: Mapping[str, Any] = {}
        blackout: str | None = None
        for host, feature in dict.fromkeys(((source.host, source.type), (source.compositor, COMPUTER_USE))):
            if reason := self._down(host, feature):
                return "disconnected" if reason in _AWAY else "unavailable", reason, {}
            found = self._found(host, feature, source.key)
            if (status := found.get("status", "starting")) != "running":
                return status, found.get("reason"), {}
            blackout = blackout or found.get("reason")
        return "running", blackout, found

    def _dead(self, source: _Source) -> bool:
        """放っておいても戻らない。次の PUT で、番号を結び付ける所と許可の確認からやり直す。"""
        status, reason, _ = self._state_of(source)
        return status == "denied" or status == "unavailable" and reason != "minimized"

    def _output(self, stream: _Stream) -> Mapping[str, Any]:
        """最後に届いた、合成する側の配信の今の姿"""
        return next((each for each in self._part(stream.settings["compositor"], COMPUTER_USE).get("streams", ()) if each["id"] == stream.id), {})

    def _state(self, stream: _Stream) -> tuple[str, str | None]:
        host = stream.settings["compositor"]
        if stream.stopped:
            return "failed", STOPPED
        if reason := self._down(host, COMPUTER_USE):
            return "disconnected" if reason in _AWAY else "failed", reason
        found = self._output(stream)
        return found.get("status", "starting"), found.get("reason")

    # --- 内部。GET /streaming/events ---

    def _next(self) -> int:
        """次の rev。ランタイムが起動し直しても戻らないように、時刻から決める。"""
        self._rev = max(self._rev + 1, int(time() * 1000))
        return self._rev

    def _look(self, name: str) -> tuple[_Watch, float | None]:
        """今の姿を見て、前に見たときと違えば rev を進める。見る人がいるときにだけ呼ぶ。2 つ目は、最後の操作が失効する Unix 時刻"""
        view, until = dict[str, object](status="absent", reason=None, width=None, height=None, windows=[], pointer=None), None
        last = 0
        if stream := self._streams.get(name):
            last = stream.last.rev if stream.last else 0
            (status, reason), panes = self._state(stream), self._panes(stream)
            mark = stream.last if stream.last and stream.last.until > time() * 1000 else None
            view = {"status": status, "reason": reason, "width": stream.settings["width"], "height": stream.settings["height"],
                    "windows": [pane.show() for pane in panes], "pointer": mark and show_mark(panes, mark)}
            until = mark.until / 1000 if mark else None
        watch = self._watches[name]
        if (view, last) != (watch.view, watch.mark):
            watch.view, watch.mark, watch.rev = view, last, self._next()
        return watch, until

    def _panes(self, stream: _Stream) -> list[Pane]:
        """奥から手前の順"""
        live = self._state(stream)[0] == "running"

        def pane(key: str, window: dict[str, Any]) -> Pane:
            status, _, found = self._state_of(self._sources[key])
            picture = (found["width"], found["height"]) if live and status == "running" and found.get("width") and found.get("height") else None
            return Pane(key, window, picture, (stream.settings["width"], stream.settings["height"]))

        return [pane(key, window) for key, window in sorted(zip(stream.keys, stream.settings["windows"], strict=True), key=lambda each: each[1]["z"])]

    def _trace(self, source: _Source, found: list[dict[str, Any]], fresh: bool) -> None:
        """取得する側から届いた最近の操作のうち、新しい分を覚える。fresh が偽なら、切れていた間のものでいつのことか分からないので、飛ばす。

        時刻は取得する側の時計なので、一番新しいものを今とみなして、このホストの時計に直す。
        """
        news = [each for each in found if each["at"] > source.traced]
        if not news:
            return
        source.traced = news[-1]["at"]
        late = int(time() * 1000) - source.traced
        for stream in self._streams.values():
            if fresh and source.key in stream.keys and stream.settings["name"] in self._watches:
                for each in news:
                    stream.last = Mark(self._next(), each["at"] + late, each["action"], source.key, each["x"], each["y"])
                    add(stream.marks, stream.last)

    def _drop_marks(self, stream: _Stream) -> None:
        """切断・許可のないページ・ユーザーの停止で使えなくなったソースの操作を忘れる。すぐに戻っても、前の操作をもう一度見せないため。最小化や、映像だけのつなぎ直し（media）では忘れない。"""
        if not stream.marks:
            return
        states = {key: self._state_of(self._sources[key]) for key in stream.keys}
        lost = {key for key, (status, reason, _) in states.items() if stream.stopped or status in ("disconnected", "waiting", "denied") and reason != "media" or status == "running" and reason}
        if lost:
            stream.marks = deque((mark for mark in stream.marks if mark.source not in lost), _MARKS)
            stream.last = None if stream.last and stream.last.source in lost else stream.last

    def _plan(self) -> None:
        """見る人のいなくなった名前を、_LEASE 秒後に外す。"""
        idle = [watch.left for watch in self._watches.values() if not watch.waiting]
        if idle and self._lapse is None and not self._closing:
            self._lapse = Timer(max(0, min(idle) + _LEASE - monotonic()), self._forget)
            self._lapse.daemon = True
            self._lapse.start()

    def _forget(self) -> None:
        with self._change():
            self._lapse = None
            self._watches = {name: watch for name, watch in self._watches.items() if watch.waiting or monotonic() - watch.left < _LEASE}
            self._plan()

    def _show(self, stream: _Stream) -> dict[str, Any]:
        def shown(window: dict[str, Any], key: str) -> dict[str, Any]:
            source = self._sources[key]
            status, reason, found = self._state_of(source)
            return {**window, "capture": {**window["capture"], NUMBERS[source.type]: source.number}, "shareable": self._shareable(source), "status": status, "reason": reason, "message": (BLACKOUT if status == "running" else REASONS.get(reason, REASONS["failed"])) if reason else None,
                    "width": found.get("width"), "height": found.get("height")}

        status, reason = self._state(stream)
        return {**stream.settings, "status": status, "reason": reason, "viewer_count": sum(viewer.connected for viewer in stream.viewers.values()) if status == "running" else 0,
                "shareable": not self._blocked(stream, True), "seen_at": stream.seen_at, "history": self._recording(stream),
                "windows": [shown(window, key) for window, key in zip(stream.settings["windows"], stream.keys, strict=True)]}
