"""API の項目名と、保存した記録や電文の項目名を読み替える。

記録と、Chrome の拡張・computer_use の操作プログラムの電文の名前は変えず、API との境目でだけ使う。
"""
from collections.abc import Mapping
from typing import Any

Shape = Mapping[str, Any]  # 前の名前 → 後の名前か、(後の名前, 中身の Shape)。書いていない項目はそのまま


def rename(value: Any, shape: Shape) -> Any:
    if isinstance(value, list):
        return [rename(each, shape) for each in value]
    if not isinstance(value, dict):
        return value
    result = dict[str, Any]()
    for name, each in value.items():
        new, inner = rule if isinstance(rule := shape.get(name, name), tuple) else (rule, {})
        result[new] = rename(each, inner) if inner else each
    return result


def inverse(shape: Shape) -> dict[str, Any]:
    """逆向きの Shape。"""
    return dict((rule[0], (name, inverse(rule[1]))) if isinstance(rule, tuple) else (rule, name) for name, rule in shape.items())


def answer(shapes: Mapping[str, Shape], operation: str, result: dict[str, Any]) -> dict[str, Any]:
    """操作の応答を API の形にする。batch の results は、手順ごとの操作の形に従う。"""
    shaped: dict[str, Any] = rename(result, shapes.get(operation, {}))
    if "results" in result:
        shaped["results"] = [answer(shapes, str(each.get("action")), each) for each in result["results"]]
    return shaped
