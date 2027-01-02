"""配信の設定の項目。API の定義（runtime/api/spec.py）も、受け取った設定の確認も、ここから作る。"""
import re
from collections.abc import Mapping
from typing import Any, cast

from runtime.arguments import Fields, check_fields, moment, schema_of

NAME = "^[a-z0-9][a-z0-9_-]{0,31}$"
CHROME, COMPUTER_USE = "chrome", "computer_use"
NUMBERS = {CHROME: "tab_id", COMPUTER_USE: "window_id"}  # ソースの種類と、番号の項目
_PLACE = 16384

_VOLUME: dict[str, Any] = {"type": "number", "minimum": 0, "maximum": 1, "default": 1.0}
_HOST: dict[str, Any] = {"type": "string", "pattern": r"\S"}
_RECT: Fields = {**{name: {"type": "integer", "minimum": -_PLACE, "maximum": _PLACE} for name in ("x", "y")},
                 **{name: {"type": "integer", "minimum": 1, "maximum": _PLACE} for name in ("width", "height")}}
_NUMBER: dict[str, Any] = {"type": "integer", "minimum": 1, "maximum": 2**31 - 1}  # 桁の多すぎる数を渡すと、操作プログラムが want を読めずに落ちる。
_SOURCES = {kind: Fields({"host": _HOST, "type": {"enum": [kind]}, number: _NUMBER}) for kind, number in NUMBERS.items()}

_WINDOW: tuple[Fields, Fields] = ({
    "name": {"type": "string", "pattern": r"\S", "description": "同じ配信の中で重複しない名前。改行などを含めず 64 字まで"},
    "capture": {"type": "object", "anyOf": [schema_of(fields, {}) for fields in _SOURCES.values()],
               "description": "host は取得元。tab_id はこの会話の GET /chrome/tabs、window_id は合成ホストの GET /computer-use/apps?scope=all の items[].id を使う。ウインドウの担当は不要"},
    "rect": {**schema_of(_RECT, {}), "description": "配信画面の左上を原点とする位置と大きさ（ピクセル）。画面からはみ出してもよい"},
}, {
    "z": {"type": "integer", "minimum": -1000, "maximum": 1000, "default": 0, "description": "大きいほど手前。同じなら配列の後ろが手前"},
    "fit": {"enum": ["contain", "cover", "fill"], "default": "contain", "description": "contain は全体を収め、cover は枠からはみ出す部分を切り、fill は枠に合わせて伸縮する"},
    "visible": {"type": "boolean", "default": True, "description": "偽なら映像だけを隠す。音は volume を 0 にして消す"},
    "volume": _VOLUME,
})
_STREAM: tuple[Fields, Fields] = ({
    "name": {"type": "string", "pattern": NAME, "description": "配信名。同じ名前で PUT すると設定全体を置き換える。ユーザーが Web UI の「PC操作」で合成を止めた配信への PUT は 409。省いた項目は既定値に戻る"},
    "compositor": {**_HOST, "description": "映像と音声をまとめる Windows のホスト（合成ホスト）"},
    "windows": {"type": "array", "minItems": 0, "maxItems": 16, "items": schema_of(*_WINDOW)},
}, {
    # 48 未満は、どのエンコーダーも受けない。
    "width": {"type": "integer", "minimum": 48, "maximum": 3840, "multipleOf": 2, "default": 1920},
    "height": {"type": "integer", "minimum": 48, "maximum": 2160, "multipleOf": 2, "default": 1080},
    "fps": {"type": "integer", "minimum": 1, "maximum": 60, "default": 30},
    "background_color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$", "default": "#000000"},
    "volume": _VOLUME,
    "history_seconds": {"type": "integer", "minimum": 0, "maximum": 300, "default": 60, "description": "合成ホストのメモリに映像と音声を残す秒数。0 で無効。有効な間は視聴者がいなくてもエンコードを続ける"},
})
SCHEMA = schema_of(*_STREAM)
# GET /streaming/events のクエリ
EVENTS: tuple[Fields, Fields] = ({"name": {"type": "string", "pattern": NAME, "description": "配信名。まだない配信でもよい（status が absent になり、始まるのを待てる）"}},
                                 {"after": {"type": "string", "pattern": "^[0-9]{1,16}$", "description": "前の応答の rev。今の rev と同じ間だけ待ち、違えばすぐ返す。省くと、すぐ今の状態を返す"}})

# 履歴から取り出す操作の本文
_LONG, _SHORT, _IMAGES = 300, 60, 60  # 音声の秒数、映像を含むものの秒数、1 回の画像の枚数
_LABEL: dict[str, Any] = {"type": "string", "pattern": r"\S", "maxLength": 64}
_WHICH: Fields = {"name": {"type": "string", "pattern": NAME, "description": "配信名"}}
_WHERE: Fields = {
    "offset": {"type": "number", "minimum": 0, "maximum": _LONG, "default": 0, "description": "現在から何秒前を区間の終点または画像の時刻にするか。hold があれば確保した区間の末尾から数える"},
    "mark": {**_LABEL, "description": "POST /streaming/mark で記録した label。その時刻を区間の始点または画像の時刻にする"},
    "shift": {"type": "number", "minimum": -_LONG, "maximum": _LONG, "default": 0, "description": "mark の時刻に加える秒数。負の値で前にずらす"},
}
_FROM: Fields = {"start_at": {"type": "string", "description": "始点の時刻（ISO 8601）。offset・mark とは同時に指定できない"}}
_HELD: Fields = {"hold": {"type": "string", "pattern": "^[0-9a-f]{32}$", "description": "POST /streaming/hold で確保した区間の id"}}


def _lasting(most: int) -> Fields:
    return {"duration": {"type": "number", "minimum": 0.1, "maximum": most, "description": "区間の長さ（秒）"}}


CUTS: dict[str, tuple[Fields, Fields]] = {
    "markStreaming": ({**_WHICH, "label": {**_LABEL, "description": "現在時刻に付ける名前。同じ名前で記録し直すと前の時刻を上書きする"}}, {}),
    "holdStreaming": ({**_WHICH, **_lasting(_SHORT)}, {**_WHERE, **_FROM}),
    "audioStreaming": (_WHICH, {**_lasting(_LONG), **_WHERE, **_FROM, **_HELD}),
    "clipStreaming": (_WHICH, {**_lasting(_SHORT), **_WHERE, **_FROM, **_HELD}),
    "frameStreaming": (_WHICH, {**_WHERE, "at": {"type": "string", "description": "取り出す時刻（ISO 8601）"}, **_HELD, **_lasting(_SHORT), **_FROM,
                                "interval": {"type": "number", "minimum": 0.1, "maximum": _SHORT, "description": f"画像を取り出す間隔（秒）。duration と併せて指定し、先頭から {_IMAGES} 枚まで取り出す"}}),
}
HISTORY: tuple[Fields, Fields] = (_WHICH, {})  # GET /streaming/history のクエリ


def check_cut(operation: str, found: Mapping[str, object]) -> None:
    check_fields(found, *CUTS[operation], "")
    for name in ("start_at", "at"):
        if name in found:
            moment(name, str(found[name]))
    if len(found.keys() & {"offset", "start_at", "at", "mark"}) > 1:
        raise ValueError("offset・mark・at・start_at は同時に指定できません。どれか 1 つを選んでください")
    if "shift" in found and "mark" not in found:
        raise ValueError("shift は mark と一緒に指定してください")
    if operation == "frameStreaming":
        if ("duration" in found) != ("interval" in found):
            raise ValueError("複数の画像を取り出すには duration と interval を両方指定してください")
        if ("at" if "duration" in found else "start_at") in found:
            raise ValueError("1 枚なら at、複数枚なら start_at で時刻を指定してください")
        if "duration" in found and cast(float, found["duration"]) / cast(float, found["interval"]) > _IMAGES:
            raise ValueError(f"1 回に取り出せるのは {_IMAGES} 枚までです。duration を短くするか interval を長くしてください")
    elif operation in ("audioStreaming", "clipStreaming") and "duration" not in found and (
            "hold" not in found or found.keys() & {"offset", "start_at", "mark"}):
        raise ValueError("duration を指定してください。省けるのは、hold で確保した区間全体を取り出すときだけです")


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
    if not re.fullmatch(str(optional["background_color"]["pattern"]), str(found.get("background_color", "#000000"))):
        raise ValueError("background_color には # に続けて 6 桁の 16 進数を指定してください（例 #112233）")
    for name in ("width", "height"):
        if cast(int, found.get(name, 0)) % 2:
            raise ValueError(f"{name} は偶数で指定してください")
    names = set[str]()
    for number, each in enumerate(windows, 1):
        where = f"windows の {number} 番目の "
        window = _inside(each, f"windows の {number} 番目")
        for part in ("capture", "rect"):
            if part in window:
                _inside(window[part], where + part)
        check_fields({name: value for name, value in window.items() if name not in ("capture", "rect")},
                     {"name": _WINDOW[0]["name"]}, _WINDOW[1], where)
        check_fields({name: value for name, value in window.items() if name in ("capture", "rect")}, dict.fromkeys(("capture", "rect"), {
            "type": "object", "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "number"}]}}), {}, where)
        source, rect = cast(dict[str, object], window["capture"]), cast(dict[str, object], window["rect"])
        if (kind := source.get("type")) not in _SOURCES:
            raise ValueError(f"{where}capture の type は {'・'.join(_SOURCES)} のいずれかです")
        check_fields(source, _SOURCES[str(kind)], {}, f"{where}capture の ")
        check_fields(rect, _RECT, {}, f"{where}rect の ")
        name = str(window["name"])
        if len(name) > 64 or not name.isprintable():
            raise ValueError(f"{where}name は改行などを含まない 64 字までで指定してください")
        if name in names:
            raise ValueError(f"windows の name「{name}」が重複しています")
        names.add(name)
        if kind == COMPUTER_USE and source["host"] != found["compositor"]:
            raise ValueError(f"{where}ウインドウは合成ホストのものだけ配信できます。capture の host に compositor と同じ名前を指定してください")


def fill(found: Mapping[str, Any]) -> dict[str, Any]:
    """check を通った設定に、省いた項目の既定値を加える。"""
    def filled(given: Mapping[str, Any], fields: tuple[Fields, Fields]) -> dict[str, Any]:
        return {name: given.get(name, rule.get("default")) for name, rule in {**fields[0], **fields[1]}.items()}

    return {**filled(found, _STREAM), "windows": [filled(each, _WINDOW) for each in found["windows"]]}
