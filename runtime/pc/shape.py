"""拡張と操作プログラムの電文を、画面に渡す形に直す。形が違えば、LookupError か TypeError か ValueError になり、受けた側が接続を切る。"""
import re
from base64 import b64decode
from collections.abc import Mapping
from datetime import UTC, datetime
from struct import unpack
from typing import Any

from runtime.computer_use.operations import NAME
from runtime.owners import Owner

from .operations import APP_LOOKUPS, ID, LOOKUPS, PROFILE_STATES, WINDOWS

Found = Mapping[str, Any]
_ICON_BYTES, _ICON_SIDE = 16 * 1024, 32  # アイコンの上限


def _icon(found: Found) -> str | None:
    """タブかウインドウのアイコンを、画面がそのまま出せる形にする。前の版が送らないか、上限内の PNG でなければ None"""
    try:
        data = b64decode(found.get("icon") or "", validate=True)
    except (TypeError, ValueError):
        return None
    if len(data) > _ICON_BYTES or len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n") or max(unpack(">II", data[16:24])) > _ICON_SIDE:
        return None
    return f"data:image/png;base64,{found['icon']}"


def _consents(found: Found, names: Mapping[str, str]) -> dict[str, object]:
    """一覧と未割当の取得の扱い。names は、API の名前 → 操作先の名前"""
    def pick(name: str) -> dict[str, object]:
        return {part: found[name][part] for part in ("choice", "granted")}

    return {"lookup": {name: pick(old) for name, old in names.items()}, "attach": pick("attach")}


_APP_LOOKUPS = {name: name for name in APP_LOOKUPS}
_BLACKOUTS = {"": None, "declined": "declined"}  # 拡張がタブを黒画面・無音にしている理由（stream.js の block）。ほかはどれも permission


class Shape:
    def __init__(self, name: str) -> None:
        """name は、このホストの名前。"""
        self._name = name

    def _owner(self, owner: str, who: str) -> dict[str, object]:
        """依頼した会話。画面には、会話の識別子（link）を渡さない。"""
        found = Owner(*owner.split("/"))
        return {"host": found.host or self._name, "conversation_id": found.conversation, "name": who or found.conversation}

    def holder(self, found: Found | None) -> dict[str, object] | None:
        if found is None:
            return None
        owner = self._owner(found["owner"], found["who"])
        return {"id": f"{owner['host']}:{owner['conversation_id']}", **owner}

    def _ask(self, place: str, ask: Found) -> dict[str, object]:
        """確認待ち。中身（content）・答え・期限は、1 回だけの許可にだけある。"""
        identifier = f"{place}-{ask['id']}"
        if not re.fullmatch(ID, identifier):
            raise ValueError
        content: Found | None = ask.get("content")
        until = ask.get("until")
        return {
            "id": identifier, "revision": str(ask["revision"]), "feature": "computer_use" if place == WINDOWS else "chrome", "profile_id": None if place == WINDOWS else place,
            "request_ids": list(ask["requests"]), **self._owner(ask["owner"], ask["who"]), "needs": ask["needs"],
            "target_name": ask["app"] or NAME if place == WINDOWS else ask["site"] or "Chrome", "origin": ask["origin"] if place == WINDOWS else None,
            "inside_sites": list(ask.get("inside") or ()), "choices": list(ask["choices"]), "answer": ask.get("answer"), "expires_at": None if until is None else datetime.fromtimestamp(until / 1000, UTC).isoformat(timespec="seconds"),
            "needs_grant": ask.get("ungranted") is True,
            "content": None if content is None else {
                "action": content["action"], "final": content["final"], "title": content["title"], "text": content["text"],
                "fields": [{name: each[name] for name in ("name", "value")} for each in content["fields"]], "omitted_count": content["omitted"],
                "files": [{name: each[name] for name in ("name", "size")} for each in content.get("files") or ()]}}

    # marks は、許可の設定と担当が変わった印。画面には渡さず、変化を知らせるのにだけ使う（runtime/pc/__init__.py）。

    def profile(self, profile: str, found: Found) -> dict[str, Any]:
        return {
            "state": found["mode"] if found["mode"] in PROFILE_STATES else "off",  # 前の版の拡張の緊急停止（stopped・undelivered）も停止
            "detail": found["detail"] or None,
            "missing_grants": [{"kind": each["kind"], **({"site": each["site"]} if each["kind"] == "site" else {})} for each in found["missing"]],
            "streams": [{"tab_id": each["tab"], "title": each["title"], "blackout": _BLACKOUTS.get(each.get("block", ""), "permission"), "seen_at": each["seen_at"] or None} for each in found["casts"]],
            "asks": [self._ask(profile, each) for each in found["asks"]], "marks": found["marks"]}

    def program(self, found: Found) -> dict[str, Any]:
        return {
            "child_session": {name: found["child_session"][name] for name in ("state", "visible", "detail")},
            "streams": {name: found["streams"][name] for name in ("count", "seen_at")}, **_consents(found["lookups"], _APP_LOOKUPS),
            "asks": [self._ask(WINDOWS, each) for each in found["asks"]], "marks": found["marks"]}

    def sites(self, found: Found) -> dict[str, object]:
        return {"default_level": found["newcomer"], "default_granted": found["newcomer_granted"],
                "items": [{name: each[name] for name in ("site", "level", "granted")} for each in found["sites"]], **_consents(found["lookups"], LOOKUPS)}

    def icons(self, found: Found, place: str, name: str) -> dict[str, object]:
        """許可を決めたサイトかアプリのうち、アイコンの分かるもの。name は、その id の項目"""
        return {"items": [{name: each[name], "icon": icon} for each in found[place] if (icon := _icon(each))]}

    def tabs(self, found: Found) -> dict[str, object]:
        return {"items": [{"id": each["tab"], **{name: each[name] for name in ("title", "url")}, "window_id": each["window"],
                           **{name: each[name] for name in ("index", "active", "pinned", "audible")}, "holder": self.holder(each["holder"]), "icon": _icon(each)} for each in found["tabs"]]}

    def app_permits(self, found: Found, hosts: list[str]) -> dict[str, object]:
        return {"default_level": found["newcomer"], "hosts": hosts, **_consents(found["lookups"], _APP_LOOKUPS), "items": [{name: each[name] for name in ("app_id", "name", "origin", "level")} for each in found["apps"]]}

    def apps(self, found: Found) -> dict[str, object]:
        return {"items": [{"id": each["window"], **{name: each[name] for name in ("app_id", "name", "origin", "title", "child_session", "permission", "hidden")}, "holder": self.holder(each["holder"]), "icon": _icon(each)}
                          for each in found["apps"]]}
