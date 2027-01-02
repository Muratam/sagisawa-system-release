"""結果が会話に届いていない操作の記録。同じ操作がもう一度届いたら、最初だけ止めて知らせる。ランタイムの再起動をまたいで効く。"""
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Lock
from typing import Any

from runtime.events import Events
from runtime.steps import now

_KIND = "computer_use/doubts"
_AGAIN = timedelta(minutes=10)  # 知らせる間
_LOOSE = {"window_id", "value", "text"}  # 比べないもの。窓の番号は操作プログラムの再起動で変わり、値と文は入力した中身なので残さない。
_ONCE = {"invoke", "open", "click", "drag", "key", "type"}  # 2 回行うと困ることがある操作


def _pick(given: Mapping[str, Any]) -> dict[str, Any]:
    return {name: [_pick(step) for step in value] if name == "steps" else value for name, value in given.items() if name not in _LOOSE}


class Doubts:
    def __init__(self, events: Events) -> None:
        self._events = events
        self._lock = Lock()
        self._found: dict[str, dict[str, str]] = {each["conversation"]: each["marks"] for each in events.load(_KIND)}  # 会話 → 操作の印 → 送った時刻

    def begin(self, conversation: str, host: str, operation: str, given: Mapping[str, Any]) -> str | None:
        """操作の印を返す。host は操作先で、手元なら空。結果を渡し終えるまで、届いていないものとして残す。2 回行っても困らない操作なら ""。同じ操作の結果がまだ届いていなければ None で、次は止めない。"""
        if operation not in _ONCE and not any(step["action"] in _ONCE for step in given.get("steps", ())):
            return ""
        mark = sha256(json.dumps([host, operation, _pick(given)], sort_keys=True).encode()).hexdigest()[:16]
        with self._lock:
            sent = self._found.get(conversation, {}).get(mark)
            repeated = sent is not None and datetime.fromisoformat(now()) - datetime.fromisoformat(sent) < _AGAIN
            self._put(conversation, mark, kept=not repeated)
        return None if repeated else mark

    def settle(self, conversation: str, mark: str) -> None:
        """していないか、済んだことが分かった。"""
        if mark:
            with self._lock:
                self._put(conversation, mark, kept=False)

    def miss(self, conversation: str, mark: str) -> None:
        """応答を、呼んだコマンドが受け取らなかった。"""
        if mark:
            with self._lock:
                self._put(conversation, mark, kept=True)

    def _put(self, conversation: str, mark: str, *, kept: bool) -> None:
        recent = datetime.fromisoformat(now()) - _AGAIN
        marks = {each: at for each, at in self._found.get(conversation, {}).items() if each != mark and datetime.fromisoformat(at) > recent}
        self._found[conversation] = marks | ({mark: now()} if kept else {})
        with self._events.settle():
            self._events.put(_KIND, conversation, {"conversation": conversation, "marks": self._found[conversation]})
