"""PC 操作の管理の経路と、その引数。API の定義（runtime/api/spec.py）も、受け取った引数の確認も、画面の中継（runtime/web/gateway.py）の確認も、ここから作る。"""
from typing import Any

from runtime.arguments import Fields
from runtime.chrome.connection import PROFILE
from runtime.computer_use.operations import BACK_STATES

ID = f"({PROFILE}|windows)-[0-9a-z]{{1,16}}"  # 確認待ちの番号。前は、拡張のプロファイルか、操作プログラム
WINDOWS = "windows"

_TEXT: dict[str, Any] = {"type": "string", "pattern": r"\S", "maxLength": 1000}
_PROFILE: Fields = {"profile_id": {"type": "string", "pattern": f"^{PROFILE}$", "description": "GET /pc/status の chrome.profiles[].id"}}
_TO: Fields = {"to": {**_TEXT, "description": "GET /pc/receivers の id（例 laptop:C8）。本人に戻すには user"}}
PROFILE_STATES = "connected", "connecting", "busy", "off"  # Chrome のプロファイルの状態
LEVELS = "deny", "read", "operate"
CHOICES = "deny", "ask", "always"
LOOKUPS = {"tab_list": "tabs", "history": "history"}  # API の名前 → 拡張の名前


def _level(*levels: str | None) -> Fields:
    return {"level": {"enum": list(levels)}}


def _ids(name: str, place: str) -> Fields:
    return {name: {"type": "array", "items": _TEXT, "minItems": 1, "maxItems": 100, "description": f"{place} の id。1 つでも使えなければ、どれも渡さない"}}


# 経路 → 操作の名前と、本文の項目。画面の「停止」は disconnect
WRITES = dict[str, tuple[str, str, Fields]]({
    "asks/{id}/answer": ("POST", "pcAnswer", {
        "revision": {**_TEXT, "description": "見せた確認の revision。今の内容と違えば、許可せずに 409。deny では見ない"},
        "answer": {"enum": ["deny", "read", "operate", "once"], "description": "その確認の choices にあるもの"}}),
    "chrome/connect": ("POST", "pcChromeConnect", _PROFILE),
    "chrome/disconnect": ("POST", "pcChromeDisconnect", _PROFILE),
    "chrome/permissions/site": ("PUT", "pcChromeSite", {**_PROFILE, "site": _TEXT, **_level(*LEVELS, None)}),
    "chrome/permissions/default": ("PUT", "pcChromeDefault", {**_PROFILE, **_level("ask", "read", "operate")}),
    "chrome/permissions/lookup": ("PUT", "pcChromeLookup", {**_PROFILE, "name": {"enum": list(LOOKUPS)}, "choice": {"enum": list(CHOICES)}}),
    "chrome/tabs/assign": ("POST", "pcChromeAssign", {**_PROFILE, **_ids("tab_ids", "GET /pc/chrome/tabs"), **_TO}),
    "chrome/streams/stop": ("POST", "pcChromeUnstream", {**_PROFILE, "tab_id": _TEXT}),
    "computer-use/connect": ("POST", "pcWindowsConnect", {}),
    "computer-use/disconnect": ("POST", "pcWindowsDisconnect", {}),
    "computer-use/permissions/app": ("PUT", "pcWindowsApp", {"app_id": _TEXT, **_level(*LEVELS, None)}),
    "computer-use/permissions/default": ("PUT", "pcWindowsDefault", _level("ask", "read")),
    "computer-use/windows/assign": ("POST", "pcWindowsAssign", {**_ids("window_ids", "GET /pc/computer-use/windows"), **_TO}),
    "computer-use/streams/stop": ("POST", "pcWindowsUnstream", {}),
    **{f"computer-use/back/{order}": ("POST", f"pcBack{order.capitalize()}", dict[str, dict[str, Any]]()) for order in ("open", "show", "hide")},
    "computer-use/back/quit": ("POST", "pcBackQuit", {"from": {
        "type": "array", "items": {"enum": list(BACK_STATES)}, "minItems": 1, "maxItems": len(BACK_STATES),
        "description": "終えてよい、今の back.state。違えば何もせずに 409。サインイン待ちをやめるつもりで、開いた画面を終えないため"}}),
})
# 経路 → 操作の名前と、必須のクエリ
READS = dict[str, tuple[str, Fields]]({
    "status": ("pcStatus", {}),
    "receivers": ("pcReceivers", {"feature": {"enum": ["chrome", "computer_use"], "type": "string"}}),
    "chrome/permissions": ("pcChromePermissions", _PROFILE),
    "chrome/tabs": ("pcChromeTabs", _PROFILE),
    "computer-use/permissions": ("pcWindowsPermissions", {}),
    "computer-use/windows": ("pcWindows", {}),
})
FIELDS = {name: fields for _, name, fields in WRITES.values()}
QUERIES = {name: fields for name, fields in READS.values()}
