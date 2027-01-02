"""操作の引数の表。API の定義も、受け取った引数の確認も、同じ表から作る。"""
import re
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import unquote_to_bytes

Fields = dict[str, dict[str, Any]]  # 項目名 → JSON Schema の形
_MOST = 30  # batch で続けて行える数

# click で押すボタンと回数。Chrome と computer_use で共通
CLICK: Fields = {"button": {"enum": ["left", "right"], "description": "省略時は left"},
                 "count": {"type": "integer", "minimum": 1, "maximum": 3, "description": "続けて押す回数。2 ならダブルクリック。省略時は 1"}}


def schema_of(required: Fields, optional: Fields) -> dict[str, object]:
    return {"type": "object", "properties": {**required, **optional}, "required": list(required), "additionalProperties": False}


def fits(value: object, rule: Mapping[str, Any]) -> bool:
    """値が、項目の形に合うか。"""
    if "anyOf" in rule:
        return any(fits(value, each) for each in rule["anyOf"])
    if "enum" in rule:
        return any(value == each for each in rule["enum"])
    if isinstance(value, bool):
        return bool(rule["type"] == "boolean")
    if isinstance(value, (int, float)):
        kind = rule["type"] == "number" or rule["type"] == "integer" and isinstance(value, int)
        return bool(kind and rule.get("minimum", value) <= value <= rule.get("maximum", value))
    if isinstance(value, str):
        value.encode()  # 単独のサロゲートは断る。
        return rule["type"] == "string" and "\x00" not in value and ("pattern" not in rule or bool(value.strip())) and len(value) <= rule.get("maxLength", len(value))
    if isinstance(value, list):
        return rule["type"] == "array" and rule.get("minItems", 1) <= len(value) <= rule.get("maxItems", len(value)) and all(fits(each, rule["items"]) for each in value)
    if not isinstance(value, dict) or rule["type"] != "object":
        return False
    known = rule.get("properties", {})
    others = rule["additionalProperties"]
    return all(fits(each, known.get(name, others)) if name in known or others else False for name, each in value.items())


def _limits(rule: Mapping[str, Any]) -> str:
    """項目の上限と下限を、誤りの文に添える形にする。なければ空"""
    if "anyOf" in rule:
        return "、または ".join(filter(None, map(_limits, rule["anyOf"])))
    if "enum" in rule:
        return "・".join("null" if each is None else str(each) for each in rule["enum"])
    if "minimum" in rule and "maximum" in rule:
        return f"{rule['minimum']}〜{rule['maximum']} の{'整数' if rule['type'] == 'integer' else '数'}"
    if "maxLength" in rule:
        return f"{rule['maxLength']} 字まで"
    if "maxItems" not in rule:
        return ""
    least, most = rule.get("minItems", 1), rule["maxItems"]
    return f"{most if least == most else f'{least}〜{most}'} 件の配列"


def check_fields(found: Mapping[str, object], required: Fields, optional: Fields, where: str) -> None:
    """違えば、どこが違うかを ValueError で伝える。where は、その前に付ける場所。"""
    known = {**required, **optional}
    if missing := required.keys() - found.keys():
        raise ValueError(f"{where}{sorted(missing)[0]} を指定してください")
    if extra := found.keys() - known.keys():
        raise ValueError(f"{where}{sorted(extra)[0]} は使えません。指定できる項目は {'・'.join(known)} です")
    for name, value in found.items():
        if not fits(value, known[name]):
            limits = _limits(known[name])
            raise ValueError(f"{where}{name} の型と値を確認してください" + (f"（{limits}）" if limits else ""))


def read_query(query: str, required: Fields, optional: Fields) -> dict[str, Any]:
    """GET のクエリ。配列の項目だけは繰り返せる。違えば、どこが違うかを ValueError で伝える。

    HTTP の要求の行は 1 バイトを 1 文字にして届くので、元のバイトに戻してから UTF-8 として読む。+ は空白にしない。
    """
    known = {**required, **optional}
    found = dict[str, Any]()
    for name, value in [part.partition("=")[::2] for part in query.split("&")] if query else []:
        text, kind = unquote_to_bytes(value.encode("latin-1")).decode(), known.get(name, {}).get("type")
        if kind == "array":
            found.setdefault(name, []).append(text)
        elif name in found:
            raise ValueError("同じ項目を 2 回指定しています")
        else:
            found[name] = int(text) if kind == "integer" and re.fullmatch("[0-9]{1,9}", text) else text == "true" if kind == "boolean" and text in ("true", "false") else text
    found = {**{name: rule["default"] for name, rule in known.items() if "default" in rule}, **found}
    check_fields(found, required, optional, "")
    for name, value in found.items():
        if isinstance(value, str) and not re.search(known[name].get("pattern", ""), value):
            raise ValueError(f"{name} の値を確認してください")
    return found


def moment(name: str, text: str) -> datetime:
    """ISO 8601 の日時か日付。日付だけならその日の 0 時、時差がなければこのホストの時刻とし、UTC で返す。"""
    try:
        return datetime.fromisoformat(text).astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        raise ValueError(f"{name} は 2027-01-31 や 2027-01-31T09:00+09:00 のように指定してください") from None


def steps_of(actions: Collection[str], place: str) -> Fields:
    """batch の手順。place は、手順の外で一度だけ指定する項目。"""
    return {"steps": {
        "type": "array", "minItems": 1, "maxItems": _MOST,
        "items": {"type": "object", "required": ["action"], "properties": {"action": {"enum": list(actions)}}},
        "description": f"実行する順に、各項目に操作名（action）とその引数を書く。{place} は steps の外で一度だけ指定する。途中で止まったら step と results を確認する",
    }}


def check_steps(found: Mapping[str, object], head: Fields, actions: Collection[str], check: Callable[[str, dict[str, object], str], None]) -> None:
    """batch の引数を確かめる。head は手順の外の項目。check には、手順ごとに操作の名前・引数・前に付ける場所を渡す。"""
    steps = found.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= _MOST:
        raise ValueError(f"steps には 1〜{_MOST} 件の操作を配列で指定してください")
    check_fields({name: value for name, value in found.items() if name != "steps"}, head, {}, "")
    for number, step in enumerate(steps, 1):
        if not isinstance(step, dict) or step.get("action") not in actions:
            raise ValueError(f"steps の {number} 番目の action には {'・'.join(actions)} のいずれかを指定してください")
        check(step["action"], {name: value for name, value in cast(dict[str, object], step).items() if name != "action"}, f"steps の {number} 番目の ")
