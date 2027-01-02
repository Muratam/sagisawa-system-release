"""会話ごとの、Chrome の操作の記録。呼び出した会話のあるホストに残すので、Chrome や相手のホストとの接続が切れていても読める。

入力した値・選択肢・ファイル名・URL の経路・ページの本文は残さない。応答を受け取れなかった操作の結果は、拡張の控え（extension/acts.js）で補う。
"""
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Lock
from typing import Any

from runtime.events import Events
from runtime.shape import rename
from runtime.steps import now

from .operations import TARGET

STATES = "running", "asking", "done", "refused", "stopped", "unknown"
_KEEP = 100  # 会話ごとに残す件数
_AGAIN = timedelta(minutes=10)  # 結果を伝えられなかった操作と同じものを、知らせる間
_LONG = 60  # 対象の名前の長さ
_PRESSES = {"click", "drag", "key", "upload", "download"}  # 2 回行うと困るもの


_SHAPE = {"number": "id", "job": "job_id", "tab": "tab_id", "tabs": "tab_ids", "target": "target_name", "steps": ("steps", {"target": "target_name"})}


@dataclass(frozen=True)
class Act:
    number: int
    host: str  # Chrome のあるホスト。空なら手元
    job: int | None
    started_at: str
    operation: str
    tab: int | None
    mark: str  # 対象の指定が同じかを比べる。入力した値は含めない。
    target: str = ""
    key: str = ""
    steps: list[dict[str, str]] = field(default_factory=list)
    state: str = "running"
    finished_at: str | None = None
    site: str = ""
    reason: str = ""
    step: int | None = None
    tabs: list[int] = field(default_factory=list)  # handover で渡した番号。前に残した記録にはない。
    unsure: bool = False  # 結果を、呼んだ側に伝えられていない。

    def shown(self) -> dict[str, object]:
        """API に出す形。保存の形は変えない。"""
        found = {name: None if value == "" else value for name, value in asdict(self).items() if name not in ("host", "mark", "unsure")}
        result: dict[str, object] = rename(found, _SHAPE)
        return result

    @property
    def acted(self) -> bool:
        """一部でも行ったか、行ったかもしれない。"""
        return self.state in ("running", "done", "unknown") or (self.step or 1) > 1


def _aim(given: Mapping[str, Any], operation: str) -> str:
    if operation == "dialog":  # text は、対象ではなく入れる文
        return ""
    found = next((str(given[name]) for name in ("name", "text", "label", "placeholder", "selector", "ref") if name in given), "")
    if not found and "x" in given:
        found = f"({given['x']}, {given.get('y')})"
    found = found if len(found) <= _LONG else found[:_LONG] + "…"
    if "tab_ids" in given:  # handover。to は会話の番号
        return str(given.get("to", ""))
    if "target_id" in given:  # attach
        return str(given["target_id"])
    return f"{found} → {_aim(to, operation)}" if isinstance(to := given.get("destination"), dict) else found


def _key(given: Mapping[str, Any]) -> str:
    """文字のキーは、入力した値なので残さない。"""
    key = str(given.get("key", ""))
    return key if len(key.rpartition("+")[2]) > 1 else ""


def _steps(given: Mapping[str, Any]) -> list[dict[str, Any]]:
    steps = given.get("steps")
    return [step for step in steps if isinstance(step, dict)] if isinstance(steps, list) else []


def _mark(given: Mapping[str, Any]) -> str:
    def pick(each: Mapping[str, Any]) -> list[object]:
        dialog = each.get("action") == "dialog"  # text は入力した値なので、比べない。
        return [each.get("action"), [each.get(name) for name in (*TARGET, "frame", "x", "y", "button", "count", "to", "destination", "id", "accept") if not (dialog and name == "text")], _key(each)]
    return sha256(json.dumps([pick(given), [pick(step) for step in _steps(given)]]).encode()).hexdigest()[:16]


def _presses(operation: str, given: Mapping[str, Any]) -> bool:
    if operation == "batch":
        return any(step.get("action") in _PRESSES for step in _steps(given))
    return operation in _PRESSES and "id" not in given  # id は、始まっているダウンロードの続き


class Acts:
    def __init__(self, events: Events) -> None:
        self._events = events
        self._lock = Lock()
        self._live = set[tuple[str, int]]()  # この起動で、まだ応答を待っている操作

    def _load(self, conversation: str) -> dict[int, Act]:
        """新しい順"""
        found = [Act(**saved) for saved in self._events.load(f"chrome/{conversation}")]
        return {act.number: act for act in sorted(found, key=lambda act: -act.number)}

    def _put(self, conversation: str, act: Act) -> Act:
        with self._events.settle():
            self._events.put(f"chrome/{conversation}", str(act.number % _KEEP), asdict(act))
        return act

    def begin(self, conversation: str, host: str, job: int | None, operation: str, given: Mapping[str, Any]) -> int:
        tab = given.get("tab_id")
        steps = [{"operation": str(step.get("action")), **{name: value for name, value in (("target", _aim(step, str(step.get("action")))), ("key", _key(step))) if value}} for step in _steps(given)]
        with self._lock:
            number = next(iter(self._load(conversation)), 0) + 1
            self._live.add((conversation, number))
            self._put(conversation, Act(number, host, job, now(), operation, tab if type(tab) is int else None, _mark(given), _aim(given, operation), _key(given), steps,
                                       tabs=[each for each in tabs if type(each) is int] if isinstance(tabs := given.get("tab_ids"), list) else []))
        return number

    def finish(self, conversation: str, number: int, code: int, reason: str, note: Mapping[str, Any] | None) -> str:
        """note は、拡張が決めた状況。なければ、拡張に届く前に断られたか、応答が途切れた。"""
        with self._lock:
            act = self._load(conversation)[number]
            state = str(note["state"]) if note else "done" if code == 200 else "unknown" if code in (502, 504) and reason != "unknown" else "stopped"  # 理由の unknown は、拡張が知らない操作なので始めていない。
            act = replace(self._fill(act, note or {}), state=state, reason=reason or str((note or {}).get("reason") or ""), finished_at=now(), unsure=state == "unknown")
            self._put(conversation, act)
        return state

    def leave(self, conversation: str, number: int) -> None:
        with self._lock:
            self._live.discard((conversation, number))

    def miss(self, conversation: str, number: int) -> None:
        """応答を、呼んだコマンドが受け取らなかった。"""
        with self._lock:
            if act := self._load(conversation).get(number):
                self._put(conversation, replace(act, unsure=True))

    def _fill(self, act: Act, note: Mapping[str, Any]) -> Act:
        return replace(act, target=str(note.get("target") or act.target), site=str(note.get("site") or act.site), step=note.get("step", act.step))

    def _lost(self, conversation: str, act: Act) -> bool:
        return act.state == "unknown" or act.state == "running" and (conversation, act.number) not in self._live

    def view(self, conversation: str, host: str, notes: Mapping[int, Mapping[str, Any]]) -> list[Act]:
        """新しい順。結果の分からないものは、拡張の控え（notes）で改める。"""
        with self._lock:
            found = list[Act]()
            for act in self._load(conversation).values():
                if act.host != host:
                    continue
                if self._lost(conversation, act):
                    note = notes.get(act.number, {})
                    state = str(note.get("state", "unknown"))
                    fresh = replace(self._fill(act, note), state=state, unsure=act.unsure or act.state == "running",
                                    reason=str(note.get("reason") or act.reason), finished_at=note.get("finished_at") or act.finished_at)
                    if fresh != act and state != "running":  # まだ実行中なら、後でまた確かめる。
                        self._put(conversation, fresh)
                    act = fresh
                found.append(act)
            return found

    def lost(self, conversation: str, host: str) -> bool:
        with self._lock:
            return any(self._lost(conversation, act) for act in self._load(conversation).values() if act.host == host)

    def doubt(self, conversation: str, host: str, operation: str, given: Mapping[str, Any]) -> int | None:
        """同じ操作の最後のものが、実行中か、結果を伝えられないまま残っていれば、その番号。"""
        if not _presses(operation, given):
            return None
        mark = _mark(given)
        with self._lock:
            for act in self._load(conversation).values():
                if (act.host, act.operation, act.tab, act.mark) == (host, operation, given.get("tab_id"), mark):
                    recent = datetime.fromisoformat(now()) - datetime.fromisoformat(act.finished_at or act.started_at) < _AGAIN
                    return act.number if recent and (act.unsure or act.state == "running") else None
        return None

    def told(self, conversation: str, number: int) -> None:
        """知らせたので、次は止めない。"""
        with self._lock:
            act = self._load(conversation)[number]  # 知らせる間に終わっていることがある。
            self._put(conversation, replace(act, unsure=False, state="unknown" if act.state == "running" else act.state))
