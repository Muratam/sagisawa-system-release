"""経路・クエリ・本文の形を確かめる。"""
import json
import re
from typing import cast

from runtime.adaptors import PROVIDERS
from runtime.adaptors.base import check_choice
from runtime.history import check_title
from runtime.projects import HTTP_PROVIDERS
from runtime.tasks import check_short
from .base import Error
from .spec import BASE, IDS, INPUTS, MAX_OFFSET, PEER_REQUEST_ID, ROUTES, SV, TARGET, TASK_ID, TOOLS, WORKER_EFFORT

UNNUMBERED = "不明な番号です"
UNKNOWN = "不明なパスです"


def check_size(size: int) -> None:
    if size > 1048576:
        raise Error(413, "本文は 1 MiB までです")


def template(path: str) -> tuple[str, str]:
    """番号を {id} にした経路と、その番号。知らない経路と形の違う番号は 404。"""
    if not path.startswith(BASE + "/"):
        raise Error(404, UNKNOWN)
    parts = path.removeprefix(BASE + "/").split("/")
    number = ""
    # 番号のない経路（/files/list など）は、同じ段に番号が入る経路より先に選ぶ。
    fixed = "/" + "/".join(parts) in ROUTES and "{id}" not in parts
    if parts[0] in IDS and len(parts) > 1 and not fixed:
        number, parts[1] = parts[1], "{id}"
        if not re.fullmatch(cast(str, IDS[parts[0]].get("pattern", r"[1-9][0-9]{0,18}")), number):
            raise Error(404, UNNUMBERED)
    route = "/" + "/".join(parts)
    if route not in ROUTES:
        raise Error(404, UNKNOWN)
    return route, number


def parse_offset(query: str) -> int:
    if query and not re.fullmatch(r"offset=[0-9]{1,19}", query):
        raise Error(400, "offset は非負の整数です")
    offset = int(query[7:] or 0)
    if offset > MAX_OFFSET:
        raise Error(400, "offset が大きすぎます")
    return offset


def parse_numbers(query: str) -> list[int] | None:
    if not query:
        return None
    if not re.fullmatch(r"message=[1-9][0-9]{0,18}(,[1-9][0-9]{0,18})*", query):
        raise Error(400, "message は発言の番号をコンマで区切って指定してください")
    numbers = [int(n) for n in query[8:].split(",")]
    if len(set(numbers)) != len(numbers):
        raise Error(400, "message の番号が重複しています")
    return numbers


def _check(kind: str, value: object) -> None:
    """文字列と整数のほかの入力項目を確かめる。"""
    if kind in ("text", "instructions"):
        values = [value]
    elif kind in ("boolean", "needs_user"):
        if type(value) is not bool:
            raise ValueError
        return
    elif kind in ("model", "effort"):
        if not isinstance(value, str):
            raise ValueError
        check_choice(**{"model": "", "effort": "", kind: value})
        return
    elif kind == "short":
        if not isinstance(value, str):
            raise ValueError
        check_short(value).encode()
        return
    elif kind == "title":
        if not isinstance(value, str):
            raise ValueError
        check_title(value)
        return
    elif kind == "about":
        if not isinstance(value, str) or not re.fullmatch(PEER_REQUEST_ID["pattern"], value):
            raise ValueError
        return
    elif kind == "engine":
        if value not in PROVIDERS:
            raise ValueError
        return
    elif kind == "target":
        if value not in TARGET["enum"]:
            raise ValueError
        return
    elif kind == "worker_effort":
        if value not in WORKER_EFFORT["enum"]:
            raise ValueError
        return
    elif kind == "count":
        if type(value) is not int or value < 0:
            raise ValueError
        return
    elif not isinstance(value, list):
        raise ValueError
    elif kind == "tools":
        if any(tool not in TOOLS["enum"] for tool in value):
            raise ValueError
        return
    elif kind == "places":
        for place in value:
            if not isinstance(place, dict) or place.keys() != {"project", "paths"}:
                raise ValueError
            _check("text", place["project"])
            _check("strings", place["paths"])
        return
    else:
        values = value
    for text in values:
        if not isinstance(text, str) or "\x00" in text or (kind == "strings" and not text.strip()):
            raise ValueError
        text.encode()


def parse(
    data: bytes, fields: dict[str, str], *, attachable: bool = False, choosable: bool = False,
    targeted: bool = False, optional: dict[str, str] = {},
) -> dict[str, object]:
    if not fields and not data:
        return {}
    try:
        body = json.loads(data.decode())
        if not isinstance(body, dict):
            raise ValueError
        if "role" in fields:
            role = body.get("role")
            if body.get("provider") not in HTTP_PROVIDERS or role not in ("chat", "supervisor", "worker", "reviewer"):
                raise ValueError
            if role in ("worker", "reviewer"):
                fields = {**fields, "task": "string"}
                if not isinstance(body.get("task"), str) or not re.fullmatch(TASK_ID["pattern"], body["task"]):
                    raise ValueError
        fields = {**fields, **{name: kind for name, kind in optional.items() if name in body}}
        if targeted and "target" in body:
            fields = {**fields, "target": "target"}
        if choosable:
            fields = {**fields, **{name: name for name in ("model", "effort") if name in body}}
        if attachable and body.get("files"):
            # 添付があれば本文は空でもよい。
            fields = {"text": "text", "files": "strings"}
        if body.keys() != fields.keys():
            raise ValueError
        for name, kind in fields.items():
            value = body[name]
            if kind in INPUTS:
                _check(kind, value)
            elif kind == "integer":
                if type(value) is not int or value < 1:
                    raise ValueError
            elif not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError
            elif name == "supervisor" and not re.fullmatch(SV["pattern"], value):
                raise ValueError
            else:
                value.encode()
        return body
    except (ValueError, RecursionError):
        raise Error(400, "JSON または入力項目が不正です") from None
