"""チャットとパートナーからの Chrome の操作。持ち主を決めて拡張に渡し、応答を待つ。

タブとグループの所有は、拡張の tabs.js だけが記録し、操作のたびに確かめる。ここでは持たない。
緊急停止は、どのプロファイルの拡張にも効くように、ここで記録する。
"""
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from math import inf
from pathlib import Path
from typing import Any

from runtime import platform
from runtime.events import Events
from runtime.peers.relay import Failed

from .connection import Connection, Cut, Halt, Receivers, Report, TooLarge
from .history import Acts
from .texts import ERRORS, LARGE, LATE, LOST, REASONS

STATES = "connected", *REASONS
DRIVERS = "chat", "partner"  # タブやページを操作できる役割


class Refused(Failed):
    """拡張が断った。body は呼んだ側に返す応答で、理由（reason）と、候補の要素などを含む。"""

    def __init__(self, code: int, body: dict[str, object]) -> None:
        super().__init__(code, str(body["error"]))
        self.body = body


@dataclass(frozen=True)
class Owner:
    """タブグループの持ち主。会話の番号は再利用され得るので、link も合わせる。呼び出し元の申告ではなく、ランタイムが調べたもので作る。"""
    host: str  # 会話のあるホスト。空なら手元
    conversation: str
    link: str

    def __str__(self) -> str:
        return f"{self.host}/{self.conversation}/{self.link}"

    def names(self, role: str, name: str) -> dict[str, str]:
        """本人に見せる名前。title はタブグループの題で、短くする。who は拡張の画面に出し、どの会話かを見分けられるようにする。name は会話の題名か、パートナーの名前。"""
        if role == "partner" and name:
            return {"title": name, "who": name}
        return {"title": self.conversation, "who": f"{f'{self.host}:' if self.host else ''}{self.conversation} {name}".strip()}


# 前からある操作に後で加えた引数と、それを知っている拡張の版。知らない拡張は黙って無視し、別の所を操作する。
# ランタイムを更新してから、本人が拡張を再読み込みするまでに起こる。拡張が知らない操作は、拡張が断るので要らない。
_STREAMS = 0, 9  # 配信を知っている拡張の版
_SINCE = {"frame": (0, 6), "x": (0, 5), "y": (0, 5), "scope": (0, 8)}


def _numbers(version: str) -> tuple[int, ...]:
    """版が分からなければ空で、どの版よりも古いとみなす。"""
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return ()


def _understood(version: str, arguments: Mapping[str, Any]) -> bool:
    """拡張が、使われている引数をすべて知っているか。batch は手順も見る。"""
    now = _numbers(version)
    return all(now >= since for each in (arguments, *arguments.get("steps", ())) for name, since in _SINCE.items() if name in each)


class Chrome:
    def __init__(self, name: str, events: Events, receivers: Receivers, report: Report) -> None:
        """name は、拡張の画面に出すこのホストの名前。receivers は、本人がタブを渡せる会話の一覧（receivers.py の listing）。report には、本人に尋ねていることと答えを渡す。"""
        def save(halt: Halt) -> None:
            with events.settle():
                events.put("chrome", "halt", asdict(halt))

        self._name = name
        saved = events.load("chrome")
        self.acts = Acts(events)
        self._connection = Connection(name, Halt(**saved[0]) if saved else Halt(), save, receivers, report)

    def start(self, address: Path) -> None:
        if platform.CHROME:
            self._connection.start(address)

    def close(self) -> None:
        self._connection.close()

    def status(self) -> dict[str, object]:
        state, version = self._connection.state
        return {"connected": state == "connected", "state": state, "reason": REASONS.get(state), "extension": version or None,
                "roles": list(DRIVERS), "lookups": self._connection.lookups}

    @property
    def streamed(self) -> Callable[[dict[str, Any] | None], None]:
        return self._connection.streamed

    @streamed.setter
    def streamed(self, hear: Callable[[dict[str, Any] | None], None]) -> None:
        self._connection.streamed = hear

    def streamable(self) -> str:
        """配信に使えない理由。使えるなら空"""
        state, version = self._connection.state
        return state if state != "connected" else "" if _numbers(version) >= _STREAMS else "outdated"

    def tell(self, message: dict[str, object]) -> None:
        """配信の want を拡張に渡す。応答はない。"""
        self._connection.tell(message)

    def holder(self, found: Mapping[str, str] | None, asker: Owner) -> dict[str, object] | None:
        """全タブ一覧の、タブの担当の会話。拡張が返した持ち主から、会話の識別子（link）を除いて、読める形にする。"""
        if found is None:
            return None
        owner = Owner(*found["owner"].split("/"))
        return {"host": owner.host or self._name, "conversation": owner.conversation, "name": found["who"], "self": owner == asker}

    def ask(self, owner: Owner, operation: str, arguments: Mapping[str, Any], due: float = inf, act: int = 0, request: str = "") -> Any:
        """拡張の応答を待つので、操作ループの外で呼ぶ。できなければ Failed で、拡張が断ったなら Refused。due は待つ期限（monotonic）。

        act は、呼び出した会話の履歴の番号。あれば、拡張が決めた状況を note に入れて返す。request は、本人に尋ねるときの番号。
        """
        state, version = self._connection.state
        if state == "connected" and not _understood(version, arguments):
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
