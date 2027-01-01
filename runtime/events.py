from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from threading import Condition
from typing import Any, NamedTuple

from .steps import now
from .store import Store, StoreError


_ACTIVITY = frozenset({"conversation.asleep", "conversation.waking", "conversation.awake"})


class Trace(NamedTuple):
    """会話かタスクの最後の出来事。状態の記録にはないものだけを、番号と時刻で持つ。"""
    event: int = 0
    at: str | None = None
    revision: int = 0  # 休止と復帰を除いた最後のイベント
    started: int = 0  # 最後の起動か再開のイベント
    stopped: int = 0  # 最後の終了のイベント


def shown(event: Mapping[str, object]) -> dict[str, object]:
    """API に出す形。保存と内部では、参照先の名前に _id を付けない。"""
    return {f"{name}_id" if name in ("conversation", "message", "task", "job") else name: value for name, value in event.items()}


class Events:
    """状態の変化を保存と同時に知らせる。イベントには自由記述を渡さず、詳細への参照だけを載せる。"""

    def __init__(self, store: Store | None = None) -> None:
        self._changed = Condition()
        self._store = store
        # 時刻のない記録も同じ形で返す。
        self._items = [{**e, "at": e.get("at")} for e in store.events()] if store else []
        if [e["id"] for e in self._items] != list(range(1, len(self._items) + 1)):
            raise StoreError("記録のイベント番号が連続していません")
        self._traces = dict[str, Trace]()
        self._begun = dict[int, str | None]()  # 終わっていないコマンドが始まった時刻
        self._depth = 0
        self._trace(self._items)
        self._traced = len(self._items)
        self._closed = False

    def _trace(self, items: Iterable[dict[str, Any]]) -> None:
        for event in items:
            number, kind, at = event["id"], event["type"], event["at"]
            for name in (event["conversation"], event["task"]):
                if name is not None:
                    old = self._traces.get(name, Trace())
                    self._traces[name] = Trace(number, at or old.at, old.revision if kind in _ACTIVITY else number,
                                               number if kind == "conversation.started" else old.started,
                                               number if kind == "conversation.stopped" else old.stopped)
            if kind == "job.started":
                self._begun[event["job"]] = at
            elif kind in ("job.finished", "job.failed"):
                self._begun.pop(event["job"], None)

    def trace(self, name: str) -> Trace:
        """name は会話かタスクの番号"""
        with self._changed:
            return self._traces.get(name, Trace())

    def begun(self, job: int) -> str | None:
        with self._changed:
            return self._begun.get(job)

    def changed(self, after: int | None, limit: int) -> tuple[int, set[str] | None]:
        """最後のイベントの番号と、after の後に出来事のあった会話とタスク。after がないか、limit 件を超えて離れていれば None。"""
        self.check(after or 0)
        with self._changed:
            number = len(self._items)
            if after is None or number - after > limit:
                return number, None
            return number, {name for name, trace in self._traces.items() if trace.event > after}

    def load(self, kind: str) -> list[dict[str, Any]]:
        with self._changed:
            return self._store.load(kind) if self._store else []

    @contextmanager
    def batch(self) -> Iterator[None]:
        """中の put と emit をまとめて確定する。失敗したらどれも残さない。"""
        with self._changed:
            size = len(self._items)
            self._depth += 1
            try:
                with self._store.transaction() if self._store else nullcontext():
                    yield
            except BaseException:
                del self._items[size:]
                raise
            finally:
                self._depth -= 1
            if not self._depth:  # 確定した分だけを加える。
                self._trace(self._items[self._traced:])
                self._traced = len(self._items)
            self._changed.notify_all()

    @contextmanager
    def settle(self) -> Iterator[None]:
        """起きた後の事実を残す。保存に失敗しても後片付けは続け、操作ループが ensure_saved でランタイムを止める。"""
        try:
            with self.batch():
                yield
        except StoreError:
            pass

    def ensure_saved(self) -> None:
        if self._store:
            self._store.check()

    def put(self, kind: str, key: str, body: dict[str, object]) -> None:
        """再起動後に読み込む状態を置き換える。"""
        with self.batch():
            if self._store:
                self._store.put(kind, key, body)

    def emit(
        self, kind: str, *, conversation: str | None = None, message: int | None = None,
        task: str | None = None, job: int | None = None,
    ) -> int:
        with self.batch():
            number = len(self._items) + 1
            event = dict[str, object](id=number, type=kind, conversation=conversation,
                                      message=message, task=task, job=job, at=now())
            if self._store:
                self._store.append(number, event)
            self._items.append(event)
            return number

    def job_times(self, job: int) -> dict[str, str | None]:
        """ジョブのイベントの種類ごとの時刻。時刻のない記録は None。"""
        with self._changed:
            return {e["type"]: e["at"] for e in self._items if e["job"] == job}

    def last(self, kind: str, conversation: str | None) -> int:
        """会話（None なら会話に結び付かないもの）の、その種類の最後のイベントの番号。なければ 0。"""
        with self._changed:
            return next((e["id"] for e in reversed(self._items)
                         if e["type"] == kind and e["conversation"] == conversation), 0)

    def latest(self, kinds: frozenset[str]) -> int:
        """どれかの種類の最後のイベントの番号。なければ 0。"""
        with self._changed:
            return next((e["id"] for e in reversed(self._items) if e["type"] in kinds), 0)

    def check(self, cursor: int) -> None:
        with self._changed:
            if not 0 <= cursor <= len(self._items):
                raise ValueError("イベント番号が範囲外です")

    def after(self, cursor: int) -> list[dict[str, object]]:
        self.check(cursor)
        with self._changed:
            return self._items[cursor:]

    def wait(self, cursor: int) -> list[dict[str, object]] | None:
        with self._changed:
            self._changed.wait_for(lambda: self._closed or len(self._items) > cursor, timeout=2)
            return None if self._closed else self._items[cursor:cursor + 64]

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify_all()
