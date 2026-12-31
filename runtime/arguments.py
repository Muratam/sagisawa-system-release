"""操作の引数の表。API の定義も、受け取った引数の確認も、同じ表から作る。"""
from collections.abc import Callable, Collection, Mapping
from typing import Any, cast

Fields = dict[str, dict[str, Any]]  # 項目名 → JSON Schema の形
_MOST = 30  # batch で続けて行える数


def schema_of(required: Fields, optional: Fields) -> dict[str, object]:
    return {"type": "object", "properties": {**required, **optional}, "required": list(required), "additionalProperties": False}


def _fits(value: object, rule: Mapping[str, Any]) -> bool:
    if "anyOf" in rule:
        return any(_fits(value, each) for each in rule["anyOf"])
    if "enum" in rule:
        return any(value == each for each in rule["enum"])
    if isinstance(value, bool):
        return bool(rule["type"] == "boolean")
    if isinstance(value, (int, float)):
        fits = rule["type"] == "number" or rule["type"] == "integer" and isinstance(value, int)
        return bool(fits and rule.get("minimum", value) <= value <= rule.get("maximum", value))
    if isinstance(value, str):
        value.encode()  # 単独のサロゲートは断る。
        return rule["type"] == "string" and "\x00" not in value and ("pattern" not in rule or bool(value.strip()))
    if isinstance(value, list):
        return rule["type"] == "array" and rule.get("minItems", 1) <= len(value) <= rule.get("maxItems", len(value)) and all(_fits(each, rule["items"]) for each in value)
    if not isinstance(value, dict) or rule["type"] != "object":
        return False
    known = rule.get("properties", {})
    others = rule["additionalProperties"]
    return all(_fits(each, known.get(name, others)) if name in known or others else False for name, each in value.items())


def check_fields(found: Mapping[str, object], required: Fields, optional: Fields, where: str) -> None:
    """違えば、どこが違うかを ValueError で伝える。where は、その前に付ける場所。"""
    known = {**required, **optional}
    if missing := required.keys() - found.keys():
        raise ValueError(f"{where}{sorted(missing)[0]} を指定してください")
    if extra := found.keys() - known.keys():
        raise ValueError(f"{where}{sorted(extra)[0]} は使えません。指定できる項目は {'・'.join(known)} です")
    for name, value in found.items():
        if not _fits(value, known[name]):
            raise ValueError(f"{where}{name} の型と値を確認してください")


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
