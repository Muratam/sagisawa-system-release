"""拡張と操作プログラムの電文を、画面に渡す形に直す。形が違えば、LookupError か TypeError か ValueError になり、受けた側が接続を切る。"""
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from runtime.chrome import Owner

from .operations import ID, LOOKUPS, PROFILE_STATES, WINDOWS

Found = Mapping[str, Any]


def _later(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


class Shape:
    def __init__(self, name: str) -> None:
        """name は、このホストの名前。"""
        self._name = name

    def _owner(self, owner: str, who: str) -> dict[str, object]:
        """依頼した会話。画面には、会話の識別子（link）を渡さない。"""
        found = Owner(*owner.split("/"))
        return {"host": found.host or self._name, "conversation_id": found.conversation, "name": who or found.conversation}

    def _holder(self, found: Found | None) -> dict[str, object] | None:
        if found is None:
            return None
        owner = self._owner(found["owner"], found["who"])
        return {"id": f"{owner['host']}:{owner['conversation_id']}", **owner}

    def _ask(self, place: str, ask: Found, expires_at: str | None) -> dict[str, object]:
        """確認待ちのうち、拡張と操作プログラムで同じところ"""
        identifier = f"{place}-{ask['id']}"
        if not re.fullmatch(ID, identifier):
            raise ValueError
        content: Found | None = ask["content"]
        return {
            "id": identifier, "revision": str(ask["revision"]), "feature": "computer_use" if place == WINDOWS else "chrome", "profile_id": None if place == WINDOWS else place,
            "request_ids": list(ask["requests"]), **self._owner(ask["owner"], ask["who"]), "needs": ask["needs"],
            "target_name": ask["app"] if place == WINDOWS else ask["site"] or "Chrome", "origin": ask["origin"] if place == WINDOWS else None,
            "inside_sites": list(ask.get("inside") or ()), "choices": list(ask["choices"]), "answer": ask["answer"], "expires_at": expires_at, "needs_grant": ask.get("ungranted") is True,
            "content": None if content is None else {
                "action": content["action"], "final": content["final"], "title": content["title"], "text": content["text"],
                "fields": [{name: each[name] for name in ("name", "value")} for each in content["fields"]], "omitted_count": content["omitted"], "is_partial": content.get("cut") is True,
                "files": [{name: each[name] for name in ("name", "size")} for each in content.get("files") or ()]}}

    # marks は、許可の設定と担当が変わった印。画面には渡さず、変化を知らせるのにだけ使う（runtime/pc/__init__.py）。

    def profile(self, profile: str, found: Found) -> dict[str, Any]:
        def expires(until: int | None) -> str | None:
            return None if until is None else _later(datetime.fromtimestamp(until / 1000, UTC))

        return {
            "state": found["mode"] if found["mode"] in PROFILE_STATES else "off",  # 前の版の拡張の緊急停止（stopped・undelivered）も停止
            "detail": found["detail"] or None,
            "missing_grants": [{"kind": each["kind"], **({"site": each["site"]} if each["kind"] == "site" else {})} for each in found["missing"]],
            "streams": [{"tab_id": each["tab"], "title": each["title"], "seen_at": each["seen_at"] or None} for each in found["casts"]],
            "asks": [self._ask(profile, each, expires(each["until"])) for each in found["asks"]], "marks": found["marks"]}

    def program(self, found: Found) -> dict[str, Any]:
        def expires(seconds: float | None) -> str | None:
            return None if seconds is None else _later(datetime.now(UTC) + timedelta(seconds=seconds))

        return {
            "back": {name: found["back"][name] for name in ("state", "visible", "detail")},
            "streams": {name: found["streams"][name] for name in ("count", "seen_at")},
            "asks": [self._ask(WINDOWS, each, expires(each["seconds"])) for each in found["asks"]], "marks": found["marks"]}

    def sites(self, found: Found) -> dict[str, object]:
        return {"default_level": found["newcomer"], "default_granted": found["newcomer_granted"],
                "items": [{name: each[name] for name in ("site", "level", "granted")} for each in found["sites"]],
                "lookup": {name: {part: found["lookups"][old][part] for part in ("choice", "granted")} for name, old in LOOKUPS.items()}}

    def tabs(self, found: Found) -> dict[str, object]:
        return {"items": [{"id": each["tab"], **{name: each[name] for name in ("title", "url")}, "window_id": each["window"],
                           **{name: each[name] for name in ("index", "active", "pinned", "audible")}, "holder": self._holder(each["holder"])} for each in found["tabs"]]}

    def apps(self, found: Found, hosts: list[str]) -> dict[str, object]:
        return {"default_level": found["newcomer"], "hosts": hosts, "items": [{name: each[name] for name in ("id", "name", "origin", "level")} for each in found["apps"]]}

    def windows(self, found: Found) -> dict[str, object]:
        return {"items": [{"id": each["window"], **{name: each[name] for name in ("app", "origin", "title", "back", "permission", "hidden")}, "holder": self._holder(each["holder"])}
                          for each in found["windows"]]}
