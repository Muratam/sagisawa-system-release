"""本人の画面からの、Chrome と Windows アプリの操作の管理（/pc/）。

許可の判定・保存・期限・1 回限りの消費は、どれも操作先（拡張と操作プログラム）だけが行う。ここは、操作先が知らせた今の姿をメモリに持ち、変更を頼むだけ。
確認の中身やタブの題名は本人だけのもので、DB・イベント・ログに残さない。電文の形は、各接続（connection.py）の先頭と、shape.py が読む項目にある。
"""
from collections.abc import Callable, Mapping, Sequence
from threading import Lock
from typing import TYPE_CHECKING, Any

from runtime import platform
from runtime.chrome import Refused
from runtime.chrome.connection import Cut as ChromeCut
from runtime.chrome.connection import TooLarge
from runtime.computer_use.connection import Cut as ProgramCut

from .operations import LOOKUPS, WINDOWS
from .shape import Shape
from .texts import ERRORS

if TYPE_CHECKING:
    from runtime.chrome import Chrome
    from runtime.computer_use import ComputerUse

Answer = dict[str, Any]


def refused(reason: str, detail: str = "") -> Refused:
    """detail は、操作先が添えた理由の文。"""
    reason = reason if reason in ERRORS else "failed"
    code, text = ERRORS[reason]
    return Refused(code, {"error": f"{text}（{detail}）" if detail else text, "reason": reason})


def _ask(send: Callable[[], Answer]) -> Answer:
    """操作先の応答の中身。断られたか、届かなければ Refused"""
    try:
        answer = send()
    except (ChromeCut, ProgramCut) as cut:
        raise refused("unsure" if cut.sent else "away") from None
    except TimeoutError:
        raise refused("unsure") from None
    except TooLarge:
        raise refused("failed") from None
    if "error" in answer:
        raise refused(answer["error"], str((answer.get("more") or {}).get("detail") or ""))
    found: Answer = answer["result"]
    return found


class Pc:
    """応答を待つものは、操作ループの外で呼ぶ。status と revision は待たない。"""

    def __init__(self, shape: Shape, chrome: "Chrome", program: "ComputerUse") -> None:
        self.shape, self._chrome, self._program = shape, chrome, program
        self._lock = Lock()
        self._last = dict[str, Any]()
        self._revision = 0

    def _look(self) -> tuple[int, dict[str, Any]]:
        """今の姿と、その番号。変わったかは、読むたびに前に読んだものと比べて決める。"""
        with self._lock:
            desks, old = self._chrome.desks()
            profiles = [{"id": profile, "manageable": True, "version": desk.version, **desk.state} for profile, desk in sorted(desks.items()) if desk.state is not None]
            if old is not None:
                profiles.append({"id": None, "manageable": False, "version": old, "state": "connected", "detail": None, "missing_grants": [], "streams": [], "asks": [], "marks": {}})
            now = {"profiles": profiles, "program": self._program.status(), "shown": self._program.shown}
            if now != self._last:
                self._last, self._revision = now, self._revision + 1
            return self._revision, now

    @property
    def revision(self) -> int:
        return self._look()[0]

    def status(self) -> dict[str, object]:
        revision, now = self._look()
        profiles, shown = now["profiles"], now["shown"]
        return {
            "revision": revision,
            "chrome": {"supported": platform.CHROME, "profiles": [{name: value for name, value in each.items() if name not in ("asks", "marks")} for each in profiles]},
            "computer_use": {"state": now["program"]["state"], "reason": now["program"]["reason"], "manageable": shown is not None,
                             "back": shown and shown["back"], "streams": shown["streams"] if shown else {"count": 0, "seen_at": None}},
            "asks": [ask for each in (*profiles, *([shown] if shown else [])) for ask in each["asks"]]}

    def answer(self, identifier: str, revision: str, answer: str) -> None:
        """確認への回答。見せた内容かと、まだ答えられるかは、操作先が確かめる。"""
        place, _, number = identifier.partition("-")
        given = {"id": number, "revision": revision, "answer": answer}
        if place == WINDOWS:
            self._tell_program("answer", given)
        else:
            self._tell_chrome(place, "answer", given)

    # --- Chrome ---

    def _tell_chrome(self, profile: str, name: str, arguments: Mapping[str, object] = {}) -> Answer:
        return _ask(lambda: self._chrome.manage(profile, name, arguments))

    def switch_chrome(self, order: str, profile: str) -> None:
        self._tell_chrome(profile, order)

    def sites(self, profile: str) -> dict[str, object]:
        return self.shape.sites(self._tell_chrome(profile, "permissions"))

    def allow_site(self, profile: str, site: str, level: str | None) -> dict[str, object]:
        return self.shape.sites(self._tell_chrome(profile, "set_site", {"site": site, "level": level}))

    def allow_newcomer(self, profile: str, level: str) -> dict[str, object]:
        return self.shape.sites(self._tell_chrome(profile, "set_newcomer", {"level": level}))

    def allow_lookup(self, profile: str, name: str, choice: str) -> dict[str, object]:
        return self.shape.sites(self._tell_chrome(profile, "set_lookup", {"name": LOOKUPS[name], "choice": choice}))

    def tabs(self, profile: str) -> dict[str, object]:
        return self.shape.tabs(self._tell_chrome(profile, "tabs"))

    def assign_tabs(self, profile: str, tabs: Sequence[str], to: Mapping[str, str] | None) -> dict[str, object]:
        return self.shape.tabs(self._tell_chrome(profile, "assign", {"tabs": list(tabs), "to": to}))

    def stop_cast(self, profile: str, tab: str) -> None:
        self._tell_chrome(profile, "uncast", {"tab": tab})

    # --- 操作プログラム ---

    def _tell_program(self, name: str, arguments: Mapping[str, object] = {}) -> Answer:
        return _ask(lambda: self._program.manage(name, arguments))

    def switch_program(self, order: str) -> None:
        if self._program.status()["state"] in ("unsupported", "unassigned"):
            raise refused("away")
        _ask(lambda: self._program.choose("connected" if order == "connect" else "off"))

    def apps(self) -> dict[str, object]:
        return self._shape_apps(self._tell_program("permissions"))

    def allow_app(self, app: str, level: str | None) -> dict[str, object]:
        return self._shape_apps(self._tell_program("set_app", {"app": app, "level": level}))

    def allow_new_apps(self, level: str) -> dict[str, object]:
        return self._shape_apps(self._tell_program("set_newcomer", {"level": level}))

    def _shape_apps(self, found: Answer) -> dict[str, object]:
        return self.shape.apps(found, sorted(self._program.accepted))

    def windows(self) -> dict[str, object]:
        return self.shape.windows(self._tell_program("windows"))

    def assign_windows(self, windows: Sequence[str], to: Mapping[str, str] | None) -> dict[str, object]:
        return self.shape.windows(self._tell_program("assign", {"windows": list(windows), "to": to}))

    def order_back(self, order: str, given: Mapping[str, object]) -> None:
        """given は、quit に付く from。今の状態と合うかは、操作プログラムが確かめる。"""
        self._tell_program("back", {"order": order, **given})

    def stop_streams(self) -> None:
        self._tell_program("unstream")
