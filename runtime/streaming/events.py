"""配信で起きていること（GET /streaming/events）の形。待つのと覚えるのは manager.py が行い、ここは設定・今の姿・届いた操作から応答を作るだけ。

取得する側は、頼まれている間だけ、have のソースに最近の操作（pointer）を載せる。位置は絵の中の割合なので、絵の大きさも、置いた所も、ここで初めて合わせる。
"""
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from runtime.steps import iso

LASTING = "click", "double_click", "right_click", "drag_start", "drag_end", "drag_cancel"  # 1 つずつ残す操作
FLOWING = "move", "drag_move", "input"  # 続く間は、最新の 1 つにまとめる操作
_FADE = 5700  # 最後の操作から、映像の印が消え切るまで（ミリ秒）。glow.js と Pointer.cs の IDLE・WEAKEN・SHRINK の和


@dataclass(frozen=True)
class Mark:
    """AI の 1 つの操作。"""
    rev: int
    at: int  # このホストの Unix 時刻（ミリ秒）
    action: str
    source: str  # ソースの key
    x: float  # 絵の左上を 0、右下を 1 とした割合
    y: float

    @property
    def until(self) -> int:
        return self.at + _FADE


@dataclass(frozen=True)
class _Box:
    left: float
    top: float
    right: float
    bottom: float

    def cut(self, other: "_Box") -> "_Box":
        return _Box(max(self.left, other.left), max(self.top, other.top), min(self.right, other.right), min(self.bottom, other.bottom))


@dataclass(frozen=True)
class Pane:
    """配信の中の 1 枚。picture は今映っている絵の大きさで、映っていなければ None"""
    source: str
    window: Mapping[str, Any]  # 設定（settings.py）
    picture: tuple[int, int] | None
    canvas: tuple[int, int]

    def _whole(self, width: int, height: int) -> _Box:
        """絵の全体を置く所。切り抜く前なので、枠からはみ出すことがある。計算は Canvas.cs の Arrange と同じ。"""
        rect = self.window["rect"]
        wide, high = rect["width"] / width, rect["height"] / height
        if self.window["fit"] != "fill":
            wide = high = (max if self.window["fit"] == "cover" else min)(wide, high)
        left, top = rect["x"] + (rect["width"] - width * wide) / 2, rect["y"] + (rect["height"] - height * high) / 2
        return _Box(left, top, left + width * wide, top + height * high)

    def _seen(self) -> tuple[_Box, _Box] | None:
        """絵の全体を置く所と、そのうち映像に出ている範囲。出ていなければ None"""
        if self.picture is None or not self.window["visible"]:
            return None
        rect, whole = self.window["rect"], self._whole(*self.picture)
        seen = whole.cut(_Box(rect["x"], rect["y"], rect["x"] + rect["width"], rect["y"] + rect["height"])).cut(_Box(0, 0, *self.canvas))
        return (whole, seen) if round(seen.left) < round(seen.right) and round(seen.top) < round(seen.bottom) else None

    def show(self) -> dict[str, object]:
        rect = None
        if found := self._seen():
            left, top, right, bottom = (round(each) for each in vars(found[1]).values())
            rect = {"x": left, "y": top, "width": right - left, "height": bottom - top}
        return {"name": self.window["name"], "visible": rect is not None, "z": self.window["z"], "rect": rect}

    def spot(self, mark: Mark) -> tuple[int, int] | None:
        """操作した所。映像に出ていなければ None"""
        if (found := self._seen()) is None:
            return None
        whole, seen = found
        x, y = whole.left + (whole.right - whole.left) * mark.x, whole.top + (whole.bottom - whole.top) * mark.y
        return (int(x), int(y)) if seen.left <= x < seen.right and seen.top <= y < seen.bottom else None


def add(marks: deque[Mark], mark: Mark) -> None:
    if marks and mark.action in FLOWING and (marks[-1].action, marks[-1].source) == (mark.action, mark.source):
        marks.pop()
    marks.append(mark)


def show(panes: Iterable[Pane], mark: Mark) -> dict[str, object] | None:
    """panes は奥から手前の順。同じソースを 2 か所に置いていれば、映っている手前の方。配信から外したソースなら None"""
    found = [(pane, pane.spot(mark)) for pane in panes if pane.source == mark.source]
    if not found:
        return None
    pane, spot = next((each for each in reversed(found) if each[1]), found[-1])
    x, y = spot or (None, None)
    return {"action": mark.action, "window": pane.window["name"], "x": x, "y": y, "at": iso(mark.at / 1000), "expires_at": iso(mark.until / 1000)}
