"""PC 操作の管理の経路と、その引数。API の定義（runtime/api/spec.py）も、受け取った引数の確認も、画面の中継（runtime/web/gateway.py）の確認も、ここから作る。"""
from typing import Any

from runtime.arguments import Fields
from runtime.chrome.connection import PROFILE
from runtime.computer_use.operations import CHILD_SESSION_STATES

ID = f"({PROFILE}|windows)-[0-9a-z]{{1,16}}"  # 確認待ちの番号。前は、拡張のプロファイルか、操作プログラム
WINDOWS = "windows"

_TEXT: dict[str, Any] = {"type": "string", "pattern": r"\S", "maxLength": 1000}
_PROFILE: Fields = {"profile_id": {"type": "string", "pattern": f"^{PROFILE}$", "description": "GET /pc/status の chrome.profiles[].id"}}
_TO: Fields = {"to": {**_TEXT, "description": "GET /pc/receivers の id（例 laptop:C8）。ユーザーに戻すには user"}}
PROFILE_STATES = "connected", "connecting", "busy", "off"  # Chrome のプロファイルの状態
LEVELS = "deny", "read", "operate"
CHOICES = "deny", "ask", "always"
_CHOICE: Fields = {"choice": {"enum": list(CHOICES)}}
LOOKUPS = {"tab_list": "tabs", "history": "history"}  # 一覧の許可の、API の名前 → 拡張の名前
APP_LOOKUPS = "app_list", "installed_apps"  # 操作プログラムでも同じ名前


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
    "chrome/permissions/lookup": ("PUT", "pcChromeLookup", {**_PROFILE, "name": {"enum": list(LOOKUPS)}, **_CHOICE}),
    "chrome/permissions/attach": ("PUT", "pcChromeAttach", {**_PROFILE, **_CHOICE}),
    "chrome/tabs/assign": ("POST", "pcChromeAssign", {**_PROFILE, **_ids("tab_ids", "GET /pc/chrome/tabs"), **_TO}),
    "chrome/streams/stop": ("POST", "pcChromeUnstream", {**_PROFILE, "tab_id": _TEXT}),
    "computer-use/connect": ("POST", "pcComputerUseConnect", {}),
    "computer-use/disconnect": ("POST", "pcComputerUseDisconnect", {}),
    "computer-use/permissions/app": ("PUT", "pcComputerUseApp", {"app_id": _TEXT, **_level(*LEVELS, None)}),
    "computer-use/permissions/default": ("PUT", "pcComputerUseDefault", _level("ask", "read", "operate")),
    "computer-use/permissions/lookup": ("PUT", "pcComputerUseLookup", {"name": {"enum": list(APP_LOOKUPS)}, **_CHOICE}),
    "computer-use/permissions/attach": ("PUT", "pcComputerUseAttach", _CHOICE),
    "computer-use/apps/assign": ("POST", "pcComputerUseAssign", {**_ids("window_ids", "GET /pc/computer-use/apps"), **_TO}),
    "computer-use/streams/stop": ("POST", "pcComputerUseUnstream", {}),
    **{f"computer-use/child-session/{order}": ("POST", f"pcChildSession{order.capitalize()}", dict[str, dict[str, Any]]()) for order in ("open", "show", "hide")},
    "computer-use/child-session/quit": ("POST", "pcChildSessionQuit", {"from": {
        "type": "array", "items": {"enum": list(CHILD_SESSION_STATES)}, "minItems": 1, "maxItems": len(CHILD_SESSION_STATES),
        "description": "終えてよい、今の child_session.state。違えば何もせずに 409。サインイン待ちをやめるつもりで、開いた画面を終えないため"}}),
})
# 経路 → 操作の名前と、必須のクエリ
READS = dict[str, tuple[str, Fields]]({
    "status": ("pcStatus", {}),
    "receivers": ("pcReceivers", {"feature": {"enum": ["chrome", "computer_use"], "type": "string"}}),
    "chrome/permissions": ("pcChromePermissions", _PROFILE),
    "chrome/permissions/icons": ("pcChromeIcons", _PROFILE),
    "chrome/tabs": ("pcChromeTabs", _PROFILE),
    "computer-use/permissions": ("pcComputerUsePermissions", {}),
    "computer-use/permissions/icons": ("pcComputerUseIcons", {}),
    "computer-use/apps": ("pcComputerUseApps", {}),
})
FIELDS = {name: fields for _, name, fields in WRITES.values()}
QUERIES = {name: fields for name, fields in READS.values()}
