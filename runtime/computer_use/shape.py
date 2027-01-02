"""操作プログラムの電文と API の、項目名の対応（runtime/shape.py）。同じ名前の項目が API のどこでも同じ型になるようにする。"""
from typing import Any

from runtime.shape import Shape, answer, rename

from .operations import ACTS, TOUCHES

_GIVEN = {"window_id": "window", "window_ids": "windows", "target_id": "target", "destination": "to", "hold_keys": "hold"}
_NAMED = {"window": "id"}
_WINDOW: Shape = {**_NAMED, "related": ("related", _NAMED)}
_REST = {"next": "next_offset"}
_ANSWERS = dict[str, Shape]({
    "apps": {"apps": ("items", {**_WINDOW, "target": "target_id"}), "child_session": "child_session_state"},
    "attach": _WINDOW,
    "handover": {"windows": ("windows", {"window": "window_id"})},
    "close": {"window": "window_id"},
    "installed": {"apps": ("items", {"barred": "barred_reason"}), "next": "next_cursor", "child_session": "child_session_state"},
    "open": {"apps": ("items", _WINDOW), "already": "already_running"},
    "snapshot": _REST,
    "text": _REST,
    "find": _REST,
    "wait": _WINDOW,
    "batch": {"window": "window_id"},
    **dict.fromkeys((*ACTS, *TOUCHES), {"changes": ("change", {"more": "more_count"}), "opened": ("opened", _NAMED)}),
    "refused": {"child_session": "child_session_state", "opened": ("opened", _NAMED)},
})


def sent(given: dict[str, Any]) -> dict[str, Any]:
    """API の引数を、操作プログラムに渡す形にする。"""
    shaped: dict[str, Any] = rename(given, {**_GIVEN, "steps": ("steps", _GIVEN)})
    return shaped


def shown(operation: str, result: dict[str, Any]) -> dict[str, Any]:
    """操作プログラムの応答を、API の形にする。断られたときの operation は refused。"""
    return answer(_ANSWERS, operation, result)
