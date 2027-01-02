"""チャットとパートナーからの Chrome の操作。持ち主を決めて拡張に渡し、応答を待つ。

タブとグループの所有は、拡張の tabs.js だけが記録し、操作のたびに確かめる。ここでは持たない。
接続と停止は、拡張がプロファイルごとに覚える。ユーザーの画面からの管理（runtime/pc/）は、操作とは別の接続で届ける。
"""
from collections.abc import Callable, Mapping
from dataclasses import asdict
from math import inf
from pathlib import Path
from typing import Any

from runtime import platform
from runtime.events import Events
from runtime.owners import DRIVERS, Owner, Refused
from runtime.peers.relay import Failed

from .connection import Connection, Cut, Desk, Past, Report, TooLarge
from .history import Acts
from .texts import ERRORS, LARGE, LATE, LOST, REASONS

STATES = "connected", *REASONS
_LEAST = 0, 22  # 受け付ける拡張の最も古い版。知らない引数を黙って無視する拡張に、別の操作をさせない。ランタイムを更新してから、ユーザーが拡張を再読み込みするまでに起こる。


def current(version: str) -> bool:
    """版が分からなければ、古いとみなす。"""
    try:
        return tuple(int(part) for part in version.split(".")) >= _LEAST
    except ValueError:
        return False


class Chrome:
    def __init__(self, name: str, events: Events, read: Callable[[str, dict[str, Any]], dict[str, Any]], report: Report) -> None:
        """name は、拡張の画面に出すこのホストの名前。read は、拡張が知らせた今の姿を画面に渡す形に直す処理（runtime/pc/shape.py）。report には、ユーザーに尋ねていることと答えを渡す。"""
        def save(past: Past) -> None:
            with events.settle():
                events.put("chrome", "halt", asdict(past))  # halt は、前の版からの名前

        saved = {name: value for each in events.load("chrome") for name, value in each.items() if name != "stopped"}  # stopped は、前の版の緊急停止
        self.acts = Acts(events)
        self._connection = Connection(name, Past(**saved), save, read, report)

    def start(self, address: Path) -> None:
        if platform.CHROME:
            self._connection.start(address)

    def close(self) -> None:
        self._connection.close()

    def status(self) -> dict[str, object]:
        state, version = self._connection.state
        lookups = self._connection.lookups if current(version) else None  # 前の版は、項目が足りない。
        return {"connected": state == "connected", "state": state, "reason": REASONS.get(state), "extension": version or None,
                "roles": list(DRIVERS), "lookup": lookups and {"tab_list": lookups["tabs"], "history": lookups["history"]}, "attach": lookups and lookups["attach"]}

    # --- ユーザーの画面からの管理（runtime/pc/） ---

    def desks(self) -> tuple[dict[str, Desk], str | None]:
        return self._connection.desks()

    def manage(self, profile: str, name: str, arguments: Mapping[str, object]) -> dict[str, Any]:
        return self._connection.manage(profile, name, arguments)

    @property
    def asked(self) -> Callable[[str, dict[str, Any]], dict[str, object]]:
        return self._connection.asked

    @asked.setter
    def asked(self, answer: Callable[[str, dict[str, Any]], dict[str, object]]) -> None:
        self._connection.asked = answer

    # --- 配信 ---

    @property
    def streamed(self) -> Callable[[dict[str, Any] | None], None]:
        return self._connection.streamed

    @streamed.setter
    def streamed(self, hear: Callable[[dict[str, Any] | None], None]) -> None:
        self._connection.streamed = hear

    def streamable(self) -> str:
        """配信に使えない理由。使えるなら空"""
        state, version = self._connection.state
        return state if state != "connected" else "" if current(version) else "outdated"

    def tell(self, message: dict[str, object]) -> None:
        """配信の want を拡張に渡す。応答はない。"""
        self._connection.tell(message)

    def ask(self, owner: Owner, operation: str, arguments: Mapping[str, Any], due: float = inf, act: int = 0, request: str = "") -> Any:
        """拡張の応答を待つので、操作ループの外で呼ぶ。できなければ Failed で、拡張が断ったなら Refused。due は待つ期限（monotonic）。

        act は、呼び出した会話の履歴の番号。あれば、拡張が決めた状況を note に入れて返す。request は、ユーザーに尋ねるときの番号。
        """
        state, version = self._connection.state
        if state == "connected" and not current(version):
            code, text = ERRORS["unknown"]
            raise Refused(code, {"error": text, "reason": "unknown"})
        try:
            answer = self._connection.ask({"owner": str(owner), "operation": operation, "arguments": arguments, "act": act, "request": request}, due)
        except Cut as error:
            why = REASONS[error.state]
            raise Failed(504, f"{LOST}{why}") if error.sent else Failed(503, why) from None
        except TooLarge:
            raise Failed(413, LARGE) from None
        except TimeoutError:
            raise Failed(504, LATE) from None
        noted = {"note": answer["note"]} if "note" in answer else {}
        if "error" in answer:
            code, text = ERRORS.get(answer["error"], ERRORS["failed"])
            more = answer.get("more") or {}
            detail = more.pop("detail", "")
            raise Refused(code, {"error": f"{text}（{detail}）" if detail else text, "reason": answer["error"], **more, **noted})
        return {**answer["result"], **noted}
