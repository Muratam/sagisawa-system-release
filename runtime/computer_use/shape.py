"""操作プログラムの電文と API の、項目名の対応（runtime/shape.py）。同じ名前の項目が API のどこでも同じ型になるようにする。"""
from typing import Any

from runtime.shape import Shape, answer, rename

from .operations import ACTS, TOUCHES

_GIVEN = {"window_id": "window", "destination": "to", "hold_keys": "hold"}
_NAMED = {"window": "id"}
_WINDOW: Shape = {**_NAMED, "related": ("related", _NAMED)}
_REST = {"next": "next_offset"}
_ANSWERS = dict[str, Shape]({
    "windows": {"windows": ("items", _WINDOW), "back": "back_state"},
    "attach": _WINDOW,
    "release": {"window": "window_id"},
    "start": {"windows": ("windows", _WINDOW)},
    "snapshot": _REST,
    "read": _REST,
    **dict.fromkeys((*ACTS, *TOUCHES), {"changes": ("change", {"more": "more_count"}), "opened": ("opened", _NAMED)}),
    "refused": {"action": "confirmation", "back": "back_state"},
})


def sent(given: dict[str, Any]) -> dict[str, Any]:
    """API の引数を、操作プログラムに渡す形にする。"""
    shaped: dict[str, Any] = rename(given, {**_GIVEN, "steps": ("steps", _GIVEN)})
    return shaped


def shown(operation: str, result: dict[str, Any]) -> dict[str, Any]:
    """操作プログラムの応答を、API の形にする。断られたときの operation は refused。"""
    return answer(_ANSWERS, operation, result)
