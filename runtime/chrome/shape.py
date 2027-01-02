"""拡張の電文と API の、項目名の対応（runtime/shape.py）。同じ名前の項目が API のどこでも同じ型になるようにする。"""
from typing import Any

from runtime.shape import Shape, answer, inverse, rename

_GIVEN = {"tab_id": "tab", "tab_ids": "tabs", "target_id": "target", "destination": "to", "options": "option"}
_NAMES = inverse(_GIVEN)
_TAB = {"tab": "id"}
_TARGETED: Shape = {"tab": "tab_id", "opened": ("opened", _TAB)}
_ENTRIES = {"time": "at", "status": "status_code"}
_REST = {"next": "next_offset"}
_START = {"start": "start_ms"}
_ANSWERS = dict[str, Shape]({
    "tabs": {"tabs": ("items", {**_TAB, "window": "window_id", "target": "target_id"})},
    "browsing": {"pages": ("items", {"visits": "visit_count"}), "next": "next_cursor"},
    "visits": {"visited_at": "items", "next": "next_cursor"},
    **dict.fromkeys(("close", "batch", "guide_cursor", "guide_instruction"), {"tab": "tab_id"}),
    **dict.fromkeys(("open", "attach", "navigate", "back", "forward", "reload", "wait"), _TAB),
    **dict.fromkeys(("click", "hover", "focus", "fill", "key", "select", "dialog", "deliver"), _TARGETED),
    "drag": {**_TARGETED, "to": "destination"},
    "check": {**_TARGETED, "changed": "pressed"},
    "download": {"others": "other_ids", "opened": ("opened", _TAB)},
    "handover": {"tabs": ("tabs", {"tab": "tab_id", "number": "new_tab_id"})},
    "snapshot": {**_REST, "full": "full_reason", "changed": ("changed", {"before": "old", "after": "new"})},
    **dict.fromkeys(("text", "find", "extract", "screenshot"), _REST),
    **dict.fromkeys(("console", "errors", "network"), {"entries": ("entries", _ENTRIES), "discarded": "discarded_count"}),
    "performance": {
        "times": "timing", "largest": "largest_paint", "layout_shift": ("layout_shift", {"top": ("top", _START)}),
        "long_tasks": ("long_task_summary", {"top": ("top", _START)}),
        "requests": ("request_summary", {"unknown": "unknown_size_count", "largest": ("largest", _START), "slowest": ("slowest", _START)})},
    "refused": {**_TARGETED, "action": "confirmation", "others": "other_ids"},
})


def sent(given: dict[str, Any]) -> dict[str, Any]:
    """API の引数を、拡張に渡す形にする。"""
    shaped: dict[str, Any] = rename(given, {**_GIVEN, "steps": ("steps", _GIVEN)})
    return shaped


def shown(operation: str, result: dict[str, Any]) -> dict[str, Any]:
    """拡張の応答を、API の形にする。断られたときの operation は refused。"""
    shaped = answer(_ANSWERS, operation, result)
    if operation == "refused" and "argument" in shaped:  # 断った引数の名前
        shaped["argument"] = _NAMES.get(shaped["argument"], shaped["argument"])
    return shaped
