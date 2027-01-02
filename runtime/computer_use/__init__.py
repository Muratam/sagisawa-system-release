"""Windows のアプリの操作（computer_use）。操作プログラムを動かし、会話を示して要求を渡す。

使える会話は、割り当て（commands.py）を、会話のあるホストの api/routes.py が照合して決める。別のホストの会話は、設定で受け付けるとした相手からだけ通す。
窓の担当とアプリの許可は、操作プログラムだけが決め、操作のたびに確かめる。ここでは持たない。ユーザーの画面からの管理（runtime/pc/）は、操作とは別の電文で届ける。
"""
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from runtime import platform
from runtime.events import Events
from runtime.owners import Owner, Refused
from runtime.peers.relay import Failed
from runtime.streaming.history import Untaken

from . import program
from .connection import Connection, Cut
from .doubts import Doubts
from .operations import CHANGES
from .texts import AFTER, ERRORS, LATE, LOST, NO_FRAME, REASONS
from .visitors import Read, Visitors

STATES = "connected", *REASONS
_HISTORY = "history", "take", "part", "drop"  # 配信の履歴の要求。別のホストから名前が届くので、ほかの操作は通さない。
_ANSWER = 45  # 応答を待つ秒数。操作プログラムの中の、1 つの要求の全体の期限（Desk.cs の Whole）より長く、runtime_api の 60 秒より短くする。


# 始めていない操作の、断った理由ごとの状況。拡張の acts.js の STATES と同じ語
_STATES = {**dict.fromkeys(("permission", "confirm", "leaving"), "asking"), **dict.fromkeys(("denied", "read_only", "declined", "disallowed", "secret"), "refused")}


def refusal(operation: str, code: int, text: str, reason: str, state: str, more: Mapping[str, object] = {}) -> Refused:
    """state は、始めていない（stopped）・済んだ（done）・不明（unknown）のどれか。読み取りは何も変えないので、いつも始めていないのと同じに扱う。"""
    if reason == "leaving":  # 閉じる頼みは届いていて、アプリがユーザーに尋ねている。
        pass
    elif operation in (*CHANGES, "batch"):
        text, code = text.removesuffix("。") + AFTER[state], 504 if state == "unknown" else code
    else:
        state = "stopped"
    return Refused(code, {"error": text, "reason": reason, "state": _STATES.get(reason, state) if state == "stopped" else state, **more})


class ComputerUse:
    def __init__(self, name: str, events: Events, accepted: frozenset[str], read: Read,
                 shape: Callable[[dict[str, Any]], dict[str, Any]], report: Callable[[Sequence[Mapping[str, Any]]], None]) -> None:
        """name は、トレイに出すこのホストの名前。accepted は、操作を受け付ける別のホスト。read は、その API を読む処理。

        shape は、操作プログラムが知らせた今の姿を画面に渡す形に直す処理（runtime/pc/shape.py）。report には、ユーザーに尋ねていることと答えを渡す。
        """
        def save(key: str, value: object) -> None:
            with events.settle():
                events.put("computer_use", key, {key: value})

        saved = {key: value for each in events.load("computer_use") for key, value in each.items()}
        self._connection = Connection(name, sorted(accepted), saved, save, shape, report)
        self.doubts = Doubts(events)
        self.accepted, self._visitors, self._report = accepted, Visitors(read), report
        for each in saved.get("asks", []):  # 相手とつながる前に、確認待ちを消させない。
            if (owner := Owner(*each["owner"].split("/"))).host:
                self._visitors.welcome(owner)
        self._unused = "unassigned" if platform.COMPUTER_USE else "unsupported"  # 操作プログラムを動かさない理由

    def start(self, address: Path, assigned: bool, running: Callable[[], Mapping[str, str]]) -> None:
        """assigned は、使える会話の割り当てが手元に 1 つでもあるか。running は、手元で動いている会話の番号と link。"""
        if not platform.COMPUTER_USE or not (assigned or self.accepted):
            self._report([])  # 操作プログラムを動かさないので、前に尋ねたことには、もう答えられない。
            return
        self._unused = ""

        def owners() -> dict[str, list[str]]:
            own, (present, known) = [Owner("", *each) for each in running().items()], self._visitors.look()
            return {"present": [str(each) for each in own + present], "known": [str(each) for each in own + known]}

        self._connection.start(address, program.locate(), owners)

    def close(self) -> None:
        self._connection.close()

    @property
    def streamed(self) -> Callable[[dict[str, Any] | None], None]:
        return self._connection.streamed

    @streamed.setter
    def streamed(self, hear: Callable[[dict[str, Any] | None], None]) -> None:
        self._connection.streamed = hear

    def barred(self, manager: str) -> str:
        """配信に使えない状態。使えるなら空。ユーザーが接続していなくても、合成には使える。"""
        return self._barred(manager) or self._connection.stage

    def tell(self, message: Mapping[str, object]) -> None:
        """配信の want を操作プログラムに渡す。応答はない。"""
        self._connection.tell(message)

    def frame(self, manager: str, stream: str) -> dict[str, Any]:
        """配信の今の 1 コマ（image・width・height）。応答を待つ。得られなければ Failed"""
        if barred := self.barred(manager):
            raise Failed(503, REASONS[barred])
        try:
            answer = self._connection.ask("frame", {"from": manager, "stream": stream}, _ANSWER, always=True)
        except (Cut, TimeoutError):
            raise Failed(504, NO_FRAME) from None
        if "error" in answer:
            raise Failed(404 if answer["error"] == "missing" else 502, NO_FRAME)
        found: dict[str, Any] = answer["result"]
        return found

    def history(self, manager: str, operation: str, arguments: Mapping[str, object], seconds: float) -> dict[str, Any]:
        """配信の履歴の要求（runtime/streaming/history.py）。得られなければ Untaken"""
        if operation not in _HISTORY or self.barred(manager):
            raise Untaken("away")
        try:
            answer = self._connection.request(operation, {**arguments, "from": manager}, seconds)
        except Cut:
            raise Untaken("away") from None
        except TimeoutError:
            raise Untaken("late") from None
        if "error" in answer:
            raise Untaken(answer["error"], answer["more"] or {})
        found: dict[str, Any] = answer["result"]
        return found

    def welcome(self, owner: Owner) -> None:
        """別のホストの会話が、窓の配信を頼んだ。"""
        self._visitors.welcome(owner)

    def _barred(self, visitor: str) -> str:
        """操作プログラムに渡さない理由。なければ空。visitor は、別のホストの会話なら、そのホスト。"""
        return "unaccepted" if visitor and visitor not in self.accepted and self._unused != "unsupported" else self._unused

    def status(self, visitor: str = "") -> dict[str, object]:
        state = self._barred(visitor) or self._connection.state
        found = self._connection.shown if state == "connected" else None
        return {"connected": state == "connected", "state": state, "reason": REASONS.get(state), "lookup": found and found["lookup"], "attach": found and found["attach"]}

    # --- ユーザーの画面からの管理（runtime/pc/） ---

    @property
    def shown(self) -> dict[str, Any] | None:
        """操作プログラムが最後に知らせた今の姿。動いていなければ None"""
        return None if self._unused else self._connection.shown

    def manage(self, name: str, arguments: Mapping[str, object]) -> dict[str, Any]:
        if self._unused:
            raise Cut(self._unused, sent=False)
        return self._connection.manage(name, arguments)

    def choose(self, choice: str) -> dict[str, Any]:
        return self._connection.choose(choice)

    # --- 会話からの操作 ---

    def ask(self, owner: Owner, who: str, operation: str, given: Mapping[str, object], request: str) -> Any:
        """応答を待つので、操作ループの外で呼ぶ。できなければ Refused。who は、許可の画面に出す会話の名前。request は、ユーザーに尋ねるときの番号。

        断るときは、state で操作の状況を伝える（refusal）。
        """
        def refuse(code: int, text: str, reason: str, state: str, more: Mapping[str, object] = {}) -> Refused:
            return refusal(operation, code, text, reason, state, more)

        if barred := self._barred(owner.host):
            raise refuse(503, REASONS[barred], barred, "stopped")
        if owner.host:
            self._visitors.welcome(owner)
        try:
            answer = self._connection.ask(operation, {"owner": str(owner), "who": who, "given": given, "request": request}, _ANSWER)
        except Cut as error:
            why = REASONS[error.state]
            raise refuse(503, f"{LOST}{why}" if error.sent else why, error.state, "unknown" if error.sent else "stopped") from None
        except TimeoutError:
            raise refuse(504, LATE, "failed", "unknown") from None
        if "error" in answer:
            reason = answer["error"]
            raise refuse(*ERRORS.get(reason, ERRORS["failed"]), reason, answer["state"], answer["more"])
        return answer["result"]
