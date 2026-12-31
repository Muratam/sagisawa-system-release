"""Windows のアプリの操作（computer_use）。操作プログラムを動かし、会話を示して要求を渡す。

使える会話は、割り当て（commands.py）を、会話のあるホストの api/routes.py が照合して決める。別のホストの会話は、設定で受け付けるとした相手からだけ通す。
窓の担当とアプリの許可は、操作プログラムだけが決め、操作のたびに確かめる。ここでは持たない。
"""
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from runtime import platform
from runtime.chrome import Owner, Refused
from runtime.events import Events

from . import program
from .connection import Connection, Cut
from .doubts import Doubts
from .operations import CHANGES
from .texts import AFTER, ERRORS, LATE, LOST, REASONS
from .visitors import Read, Visitors

STATES = "connected", *REASONS
_ANSWER = 45  # 応答を待つ秒数。操作プログラムの中の、1 つの要求の全体の期限（Desk.cs の Whole）より長く、runtime_api の 60 秒より短くする。


def refusal(operation: str, code: int, text: str, reason: str, state: str, more: Mapping[str, object] = {}) -> Refused:
    if operation not in (*CHANGES, "batch"):
        return Refused(code, {"error": text, "reason": reason, **more})
    return Refused(504 if state == "unknown" else code, {"error": text.removesuffix("。") + AFTER[state], "reason": reason, "state": state, **more})


class ComputerUse:
    def __init__(self, name: str, events: Events, accepted: frozenset[str], read: Read) -> None:
        """name は、トレイに出すこのホストの名前。accepted は、操作を受け付ける別のホスト。read は、その API を読む処理。"""
        def save(key: str, value: object) -> None:
            with events.settle():
                events.put("computer_use", key, {key: value})

        saved = {key: value for each in events.load("computer_use") for key, value in each.items()}
        self._connection = Connection(name, sorted(accepted), saved, save)
        self.doubts = Doubts(events)
        self._accepted, self._visitors = accepted, Visitors(read)
        self._unused = "unassigned" if platform.COMPUTER_USE else "unsupported"  # 操作プログラムを動かさない理由

    def start(self, address: Path, assigned: bool, running: Callable[[], Mapping[str, str]]) -> None:
        """assigned は、使える会話の割り当てが手元に 1 つでもあるか。running は、手元で動いている会話の番号と link。"""
        if not platform.COMPUTER_USE or not (assigned or self._accepted):
            return
        if (found := program.locate()) is None:
            self._unused = "unavailable"
            return
        self._unused = ""
        self._connection.start(address, found, lambda: [str(each) for each in (*(Owner("", *each) for each in running().items()), *self._visitors.present())])

    def close(self) -> None:
        self._connection.close()

    def _barred(self, visitor: str) -> str:
        """操作プログラムに渡さない理由。なければ空。visitor は、別のホストの会話なら、そのホスト。"""
        return "unaccepted" if visitor and visitor not in self._accepted and self._unused != "unsupported" else self._unused

    def status(self, visitor: str = "") -> dict[str, object]:
        state = self._barred(visitor) or self._connection.state
        return {"connected": state == "connected", "state": state, "reason": REASONS.get(state)}

    def ask(self, owner: Owner, who: str, operation: str, given: Mapping[str, object]) -> Any:
        """応答を待つので、操作ループの外で呼ぶ。できなければ Refused。who は、許可の画面に出す会話の名前。

        相手のアプリを変える操作では、断るときに state で、始めていない（stopped）・済んだ（done）・不明（unknown）を分ける。
        """
        def refuse(code: int, text: str, reason: str, state: str, more: Mapping[str, object] = {}) -> Refused:
            return refusal(operation, code, text, reason, state, more)

        if barred := self._barred(owner.host):
            raise refuse(503, REASONS[barred], barred, "stopped")
        if owner.host:
            self._visitors.welcome(owner)
        try:
            answer = self._connection.ask(operation, {"owner": str(owner), "who": who, "given": given}, _ANSWER)
        except Cut as error:
            why = REASONS[error.state]
            raise refuse(503, f"{LOST}{why}" if error.sent else why, error.state, "unknown" if error.sent else "stopped") from None
        except TimeoutError:
            raise refuse(504, LATE, "failed", "unknown") from None
        if "error" in answer:
            reason = answer["error"]
            raise refuse(*ERRORS.get(reason, ERRORS["failed"]), reason, answer["state"], answer["more"])
        return answer["result"]
