"""取得・合成するホストの受け口。管理するホストから届いた want を、手元の拡張と操作プログラムに渡し、その have を返す。

管理するホストとつながっている間は、同じ want を _EVERY 秒ごとに渡し直す。拡張と操作プログラムは、want が届かなくなると自分で全部やめる。
後片付けの期限はそこにだけあり、ここでは切断や再起動を数えない。
"""
from collections.abc import Callable
from contextlib import suppress
from threading import Condition, Thread
from time import monotonic
from typing import Any, Protocol

from .manager import Parts

_EVERY = 20  # 渡し直す間隔（秒）
_NOTHING = dict[str, Any](sources=[], streams=[])  # 空の want と have


class Feature(Protocol):
    """手元の拡張か操作プログラム"""

    def down(self, manager: str) -> str:
        """使えない理由（texts.py の REASONS のキー）。使えるなら空。manager は管理するホストで、手元なら空"""

    def send(self, manager: str, want: dict[str, Any]) -> None:
        """渡す。書き込みを待つことがある。つながっていなければ、何もしない。"""


def _unwatched(want: dict[str, Any]) -> dict[str, Any]:
    """会話の視聴者と履歴を外した want"""
    return {**want, "streams": [{**each, "history": None, "viewers": [viewer for viewer in each["viewers"] if viewer["by"] == "user"]} for each in want["streams"]]}


class Agent:
    """管理するホストの名前は、手元なら空にする。accept・heard・moved・haves は、どのスレッドからも呼べ、待たない。"""

    def __init__(self, features: dict[str, Feature], live: Callable[[str], bool]) -> None:
        """live は、管理するホストと今つながっているか。"""
        self.changed: Callable[[str], None] = lambda _: None  # have が変わったかもしれない、管理するホストの名前を渡す。
        self._features, self._live = features, live
        self._moved = Condition()  # 以下を守るロックを兼ねる。
        self._wants = dict[str, Parts]()
        self._haves = dict[tuple[str, str], dict[str, Any]]()  # 管理するホストと機能ごとの、最後に届いた have
        self._lapses = dict[tuple[str, str], dict[str, int]]()  # ソースごとの、会話に見せてよくなくなった回数
        self._due = set[tuple[str, str]]()  # まだ渡していない want
        self._passing = set[tuple[str, str]]()  # 今渡している want
        self._closing = False
        self._thread = Thread(target=self._run, name="streaming", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        with self._moved:
            self._closing = True
            self._moved.notify_all()

    def accept(self, manager: str, wants: Parts) -> None:
        with self._moved:
            old, self._wants[manager] = self._wants.get(manager, {}), wants
            self._due |= {(manager, name) for name in self._features if wants.get(name, _NOTHING) != old.get(name, _NOTHING)}
            self._moved.notify_all()
        self.changed(manager)  # 使えない理由だけなら、すぐに返せる。

    def parted(self, manager: str) -> None:
        """管理するホストと切れた。会話に見せる条件が崩れても分からないので、会話の視聴だけをすぐに切り、履歴を消させる。"""
        with self._moved:
            if (wants := self._wants.get(manager)) is not None:
                self._wants[manager] = {name: _unwatched(want) for name, want in wants.items()}
                self._due |= {(manager, name) for name, want in wants.items() if name in self._features and want != self._wants[manager][name]}
                self._moved.notify_all()

    def settle(self, manager: str, feature: str, seconds: float) -> bool:
        """受け取った want を渡し終えるまで待つ。1 コマを、前の設定のまま描かせないため。"""
        with self._moved:
            return self._moved.wait_for(lambda: (manager, feature) not in self._due | self._passing, seconds)

    def heard(self, feature: str, manager: str, have: dict[str, Any]) -> None:
        """拡張か操作プログラムから have が届いた。"""
        with self._moved:
            if self._haves.get((manager, feature)) == have:
                return
            # 電文は溜まると最後の 1 通だけになるので、見せてよくなかった間があったことを、回数で残す（manager.py の _record）。
            old, lapses = self._haves.get((manager, feature), _NOTHING), self._lapses.get((manager, feature), {})
            shared = {each["key"] for each in old["sources"] if each.get("shareable") is True}
            now = {each["key"]: each.get("shareable") is True for each in have["sources"]}
            self._lapses[manager, feature] = {key: lapses.get(key, 0) + (key in shared and not able) for key, able in now.items()}
            self._haves[manager, feature] = have
        self.changed(manager)

    def moved(self, feature: str) -> None:
        """拡張か操作プログラムとの接続か、使えるかどうかが変わった。前に聞いた have は、もう当てにならない。"""
        with self._moved:
            for manager, wants in self._wants.items():
                self._haves.pop((manager, feature), None)
                self._lapses[manager, feature] = {key: count + 1 for key, count in self._lapses.get((manager, feature), {}).items()}
                if wants.get(feature, _NOTHING) != _NOTHING:
                    self._due.add((manager, feature))
            managers = list(self._wants)
            self._moved.notify_all()
        for manager in managers:
            self.changed(manager)

    def haves(self, manager: str) -> Parts:
        reasons = {name: feature.down(manager) for name, feature in self._features.items()}
        with self._moved:
            return {name: {"down": reason} if reason else self._counted(manager, name) for name, reason in reasons.items()}

    def _counted(self, manager: str, name: str) -> dict[str, Any]:
        have, lapses = self._haves.get((manager, name), _NOTHING), self._lapses.get((manager, name), {})
        return {**have, "sources": [{**each, "lapses": lapses.get(each["key"], 0)} for each in have["sources"]]}

    def _run(self) -> None:
        beat = monotonic()
        while True:
            with self._moved:
                while not self._closing and not self._due and (left := beat - monotonic()) > 0:
                    self._moved.wait(left)
                if self._closing:
                    return
                if monotonic() >= beat:
                    beat = monotonic() + _EVERY
                    self._due |= {(manager, name) for manager, wants in self._wants.items() if self._live(manager)
                                  for name in self._features if wants.get(name, _NOTHING) != _NOTHING}
                due, self._due = [(manager, name, self._wants[manager].get(name, _NOTHING)) for manager, name in self._due], set()
                self._passing = {(manager, name) for manager, name, _ in due}
            for manager, name, want in due:
                if not self._features[name].down(manager):
                    with suppress(OSError):
                        self._features[name].send(manager, want)
                with self._moved:
                    self._passing.discard((manager, name))
                    self._moved.notify_all()
