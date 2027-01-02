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
from .spec import BASE, IDS, INPUTS, MAX_OFFSET, PARTS, PEER_REQUEST_ID, ROUTES, SV, TARGET, TASK_ID, TOOLS, WORKER_EFFORT

UNNUMBERED = "不明な番号です"
UNKNOWN = "この経路はありません。GET /openapi.json で経路の一覧を確認してください（runtime_api /openapi.json | jq '.paths | keys'）"
NAMED = "GET /openapi.json?path=<経路> で項目名と型を確認してください（例 runtime_api '/openapi.json?path=/tasks'）"


def check_size(size: int) -> None:
    if size > 1048576:
        raise Error(413, "本文は 1 MiB までです")


def _pattern(route: str, *, loose: bool = False) -> re.Pattern[str]:
    """経路の {id} などを、番号の形にした正規表現。loose なら、番号の形を問わない。"""
    def shape(name: str) -> str:
        found = IDS[route.split("/")[1]] if name == "id" else PARTS[name]
        return "[^/]+" if loose else f"(?P<{name}>{str(found.get('pattern', '[1-9][0-9]{0,18}')).strip('^$')})"

    return re.compile("/".join(shape(part[1:-1]) if part.startswith("{") else re.escape(part) for part in route.split("/")))


_NUMBERED = [(route, _pattern(route), _pattern(route, loose=True)) for route in ROUTES if "{" in route]


def template(path: str) -> tuple[str, dict[str, str]]:
    """番号を {id} などにした経路と、名前ごとの番号。知らない経路と形の違う番号は 404。"""
    if not path.startswith(BASE + "/"):
        raise Error(404, UNKNOWN)
    given = path.removeprefix(BASE)
    if given in ROUTES and "{" not in given:  # 番号のない経路（/files/list など）は、同じ段に番号が入る経路より先に選ぶ。
        return given, {}
    for route, pattern, _ in _NUMBERED:
        if found := pattern.fullmatch(given):
            return route, found.groupdict()
    raise Error(404, UNNUMBERED if any(loose.fullmatch(given) for _, _, loose in _NUMBERED) else UNKNOWN)


def parse_offset(query: str) -> int:
    if query and not re.fullmatch(r"offset=[0-9]{1,19}", query):
        raise Error(400, "offset には 0 以上の整数を指定してください")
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
    elif kind == "direction":
        if value not in ("send", "receive"):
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
                fields = {**fields, "task_id": "string"}
                if not isinstance(body.get("task_id"), str) or not re.fullmatch(TASK_ID["pattern"], body["task_id"]):
                    raise ValueError
        usable = [*fields, *optional, *(["question_target"] if targeted else []), *(["model", "effort"] if choosable else []), *(["file_ids"] if attachable else [])]
        fields = {**fields, **{name: kind for name, kind in optional.items() if name in body}}
        if targeted and "question_target" in body:
            fields = {**fields, "question_target": "target"}
        if choosable:
            fields = {**fields, **{name: name for name in ("model", "effort") if name in body}}
        if attachable and body.get("file_ids"):
            # 添付があれば本文は空でもよい。
            fields = {"text": "text", "file_ids": "strings"}
        if body.keys() != fields.keys():
            raise Error(400, f"項目に過不足があります。指定できる項目は {'・'.join(usable) or 'なし'}。{NAMED}")
        for name, kind in fields.items():
            value = body[name]
            if kind in INPUTS:
                _check(kind, value)
            elif kind == "integer":
                if type(value) is not int or value < 1:
                    raise ValueError
            elif not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError
            elif name == "supervisor_id" and not re.fullmatch(SV["pattern"], value):
                raise ValueError
            else:
                value.encode()
        return body
    except (ValueError, RecursionError):
        raise Error(400, f"JSON の書き方か項目に誤りがあります。{NAMED}") from None
