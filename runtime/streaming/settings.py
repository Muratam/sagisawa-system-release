"""配信の設定の項目。API の定義（runtime/api/spec.py）も、受け取った設定の確認も、ここから作る。"""
import re
from collections.abc import Mapping
from typing import Any, cast

from runtime.arguments import Fields, check_fields, schema_of

NAME = "^[a-z0-9][a-z0-9_-]{0,31}$"
CHROME, COMPUTER_USE = "chrome", "computer_use"
NUMBERS = {CHROME: "tab", COMPUTER_USE: "window"}  # ソースの種類と、番号の項目
_PLACE = 16384

_VOLUME: dict[str, Any] = {"type": "number", "minimum": 0, "maximum": 1, "default": 1.0}
_HOST: dict[str, Any] = {"type": "string", "pattern": r"\S"}
_RECT: Fields = {**{name: {"type": "integer", "minimum": -_PLACE, "maximum": _PLACE} for name in ("x", "y")},
                 **{name: {"type": "integer", "minimum": 1, "maximum": _PLACE} for name in ("width", "height")}}
_NUMBER: dict[str, Any] = {"type": "integer", "minimum": 1, "maximum": 2**31 - 1}  # 桁の多すぎる数を渡すと、操作プログラムが want を読めずに落ちる。
_SOURCES = {kind: Fields({"host": _HOST, "type": {"enum": [kind]}, number: _NUMBER}) for kind, number in NUMBERS.items()}

_WINDOW: tuple[Fields, Fields] = ({
    "name": {"type": "string", "pattern": r"\S", "description": "同じ配信の中で重複しない名前。改行などを含めず 64 字まで"},
    "source": {"type": "object", "anyOf": [schema_of(fields, {}) for fields in _SOURCES.values()],
               "description": "host は取得元。tab はこの会話の GET /chrome/tabs、window は合成ホストの GET /computer_use/windows で調べた番号。ウインドウの担当は不要"},
    "rect": {**schema_of(_RECT, {}), "description": "配信画面の左上を原点とする位置と大きさ（ピクセル）。画面からはみ出してもよい"},
}, {
    "z": {"type": "integer", "minimum": -1000, "maximum": 1000, "default": 0, "description": "大きいほど手前。同じなら配列の後ろが手前"},
    "fit": {"enum": ["contain", "cover", "fill"], "default": "contain", "description": "contain は全体を収め、cover は枠からはみ出す部分を切り、fill は枠に合わせて伸縮する"},
    "visible": {"type": "boolean", "default": True, "description": "偽なら映像だけを隠す。音は volume を 0 にして消す"},
    "volume": _VOLUME,
})
_STREAM: tuple[Fields, Fields] = ({
    "name": {"type": "string", "pattern": NAME, "description": "配信名。同じ名前で PUT すると設定全体を置き換える。トレイで止めた配信への PUT は 409。省いた項目は既定値に戻る"},
    "compositor": {**_HOST, "description": "映像と音声をまとめる Windows のホスト（合成ホスト）"},
    "windows": {"type": "array", "minItems": 0, "maxItems": 16, "items": schema_of(*_WINDOW)},
}, {
    # 48 未満は、どのエンコーダーも受けない。
    "width": {"type": "integer", "minimum": 48, "maximum": 3840, "multipleOf": 2, "default": 1920},
    "height": {"type": "integer", "minimum": 48, "maximum": 2160, "multipleOf": 2, "default": 1080},
    "fps": {"type": "integer", "minimum": 1, "maximum": 60, "default": 30},
    "background": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$", "default": "#000000"},
    "volume": _VOLUME,
})
SCHEMA = schema_of(*_STREAM)


def _inside(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} はオブジェクトで指定してください")
    return value


def check(found: Mapping[str, object]) -> None:
    """違えば、どこが違うかを ValueError で伝える。"""
    required, optional = _STREAM
    windows = found.get("windows", [])
    if not isinstance(windows, list) or len(windows) > required["windows"]["maxItems"]:
        raise ValueError(f"windows は {required['windows']['maxItems']} 件までの配列で指定してください")
    check_fields({**found, **({"windows": []} if "windows" in found else {})}, required, optional, "")
    if not re.fullmatch(NAME, str(found["name"])):
        raise ValueError("name は英小文字・数字・_・- の 32 字までで、英小文字か数字から始めてください")
    if not re.fullmatch(str(optional["background"]["pattern"]), str(found.get("background", "#000000"))):
        raise ValueError("background は #rrggbb の形で指定してください")
    for name in ("width", "height"):
        if cast(int, found.get(name, 0)) % 2:
            raise ValueError(f"{name} は偶数で指定してください")
    names = set[str]()
    for number, each in enumerate(windows, 1):
        where = f"windows の {number} 番目の "
        window = _inside(each, f"windows の {number} 番目")
        for part in ("source", "rect"):
            if part in window:
                _inside(window[part], where + part)
        check_fields({name: value for name, value in window.items() if name not in ("source", "rect")},
                     {"name": _WINDOW[0]["name"]}, _WINDOW[1], where)
        check_fields({name: value for name, value in window.items() if name in ("source", "rect")}, dict.fromkeys(("source", "rect"), {
            "type": "object", "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "number"}]}}), {}, where)
        source, rect = cast(dict[str, object], window["source"]), cast(dict[str, object], window["rect"])
        if (kind := source.get("type")) not in _SOURCES:
            raise ValueError(f"{where}source の type は {'・'.join(_SOURCES)} のいずれかです")
        check_fields(source, _SOURCES[str(kind)], {}, f"{where}source の ")
        check_fields(rect, _RECT, {}, f"{where}rect の ")
        name = str(window["name"])
        if len(name) > 64 or not name.isprintable():
            raise ValueError(f"{where}name は改行などを含まない 64 字までで指定してください")
        if name in names:
            raise ValueError(f"windows の name「{name}」が重複しています")
        names.add(name)
        if kind == COMPUTER_USE and source["host"] != found["compositor"]:
            raise ValueError(f"{where}source の host は compositor と同じホストを指定してください。配信できるのは合成ホストのウインドウだけです")


def fill(found: Mapping[str, Any]) -> dict[str, Any]:
    """check を通った設定に、省いた項目の既定値を加える。"""
    def filled(given: Mapping[str, Any], fields: tuple[Fields, Fields]) -> dict[str, Any]:
        return {name: given.get(name, rule.get("default")) for name, rule in {**fields[0], **fields[1]}.items()}

    return {**filled(found, _STREAM), "windows": [filled(each, _WINDOW) for each in found["windows"]]}
