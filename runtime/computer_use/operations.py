"""窓の操作と、その引数。API の定義（runtime/api/spec.py）も、受け取った引数の確認も、ここから作る。実際の動きは runtime/platform/windows/computer_use/ にある。"""
from collections.abc import Mapping
from typing import Any

from runtime.arguments import Fields, check_fields, check_steps, schema_of, steps_of

BACK_STATES = "closed", "signing", "starting", "open", "waiting", "failed", "outdated", "stuck"  # 裏の画面の状態（Back.cs の Stage）

_TEXT: dict[str, Any] = {"type": "string", "pattern": r"\S"}
_COUNT: dict[str, Any] = {"type": "integer", "minimum": 0}
_SIDE: dict[str, Any] = {"type": "integer", "minimum": 1}
_WINDOW: Fields = {"window_id": {"type": "integer", "minimum": 1, "description": "GET /computer-use/windows の items[].id にあるウインドウ番号"}}
_REF: Fields = {"ref": {"type": "string", "pattern": "^[a-z]+[0-9]+$", "description": "snapshot が返す部品の識別子。記憶した部品が 2 万個を超えると、次の snapshot で以前の識別子が無効になる。stale が返ったら snapshot で探し直す"}}

# 部品の条件。すべてに合うものになる。
_LIKE: Fields = {
    "role": {**_TEXT, "description": "部品の種類（button・edit など）。複数の条件を指定すると、すべてに合う部品を選ぶ"},
    "name": {**_TEXT, "description": "部品の名前。大文字と小文字を区別せず、部分一致で探す"},
    "id": {**_TEXT, "description": "アプリが付けた識別子（AutomationId）。完全一致で探す"},
}
# 操作する部品の指定
_AIM: Fields = {**_REF, **_LIKE, "name": {**_TEXT, "description": "部品の名前。大文字と小文字を区別せず、全体が一致するものだけを選ぶ"}}


def _wait(most: int, text: str) -> Fields:
    return {"timeout_ms": {**_COUNT, "maximum": most, "description": text}}


def _range(most: int, usual: int, unit: str) -> Fields:
    return {"limit": {"type": "integer", "minimum": 1, "maximum": most, "description": f"一度に返す{unit}の上限。省略時は {usual}"},
            "offset": {**_COUNT, "description": "続きを読むには、前の応答の next_offset を指定する"}}


# 裏の画面での実入力
_POINT: Fields = {"x": {**_COUNT, "description": "ウインドウの見える枠の左上から右へ数えた画素数。screenshot と snapshot の座標と同じ"}, "y": {**_COUNT, "description": "左上から下へ数えた画素数"}}
_AREA: Fields = {**_POINT, "width": _SIDE, "height": _SIDE}
_REAL: Fields = {
    "area": {"type": "object", "properties": _AREA, "additionalProperties": False,
             "description": "結果を確かめる範囲（x・y・width・height）。操作の前後でこの範囲の画像が変わると confirmed が真になる。省略すると、ウインドウのどこかの変化で真になる"},
    **_wait(10000, "管理者の確認画面などで入力が断られるとき、終わるのを待つ時間（ミリ秒）。省略するとすぐに blocked を返す"),
}
_TYPED = 2000  # 一度に入れる字数。入れる間は本人の入力を止めるので、その上限（Shield.cs）に収める。
_HOLD: Fields = {"hold_keys": {"type": "array", "items": {"enum": ["Shift", "Control", "Alt"]}, "maxItems": 3, "description": "操作中に押したままにするキーの配列"}}

# 操作ごとの、窓のほかに必須の引数と、省略できる引数
OPERATIONS = dict[str, tuple[Fields, Fields]]({
    "attach": ({}, {"operate": {"type": "boolean", "description": "true なら「操作も許可」を求める。省略時は撮影と読み取りの許可だけを求める"},
                    **_wait(20000, "確認待ちのときに本人の回答を待つ時間（ミリ秒）。省略するとすぐに permission を返す")}),
    "release": ({}, {}),
    "start": ({"path": {**_TEXT, "description": "起動する実行ファイル（.exe）の絶対パス"}}, _wait(20000, "確認待ちのときに本人の回答を待つ時間（ミリ秒）。省略するとすぐに permission を返す")),
    "screenshot": ({}, {
        "x": {**_COUNT, "description": "撮る範囲の左端。ウインドウの見える枠の左上から右へ数えた画素数。省略時は 0"}, "y": {**_COUNT, "description": "撮る範囲の上端。左上から下へ数えた画素数。省略時は 0"},
        "width": {**_SIDE, "description": "撮る範囲の幅（画素）。範囲を指定するときは width と height が両方必要。指定しなければウインドウ全体を撮る"}, "height": {**_SIDE, "description": "撮る範囲の高さ（画素）"},
        "zoom": {"type": "integer", "minimum": 1, "maximum": 8, "description": "拡大の倍率。省略時は 1。大きすぎる画像は縮むので、実際の倍率は応答の zoom で確かめる"},
        "still": {"type": "boolean", "description": "true なら、撮る範囲の変化が 0.2 秒止まるまで待つ。動き続ける部分があるときは範囲を絞る"},
        **_wait(10000, "still で待つ時間の上限（ミリ秒）。省略時は 3000")}),
    "snapshot": ({}, {
        "ref": {**_REF["ref"], "description": "snapshot が返した識別子。指定した部品とその中の部品だけを調べる"},
        **_LIKE, **_range(1000, 200, "部品の数")}),
    "read": (_REF, _range(50000, 10000, "文字数")),
    # 部品の操作。どれも本人の「操作」の許可が要る。
    "press": ({}, _AIM),
    "fill": ({"value": {"type": "string", "description": "今の値を置き換える文字列。スライダーなどには数値を文字列で指定する。ジョブに記録されるので秘密は渡さない"}}, _AIM),
    "select": ({}, {**_AIM, "how": {"enum": ["only", "add", "remove"], "description": "only はこれだけを選ぶ（省略時）。ほかの選択が残るアプリもあるので、複数選べる一覧では snapshot の selected も確かめる。add は現在の選択に加え、remove は選択から外す"}}),
    "check": ({}, {**_AIM, "checked": {"type": "boolean", "description": "true でチェックを入れ、false で外す。省略時は true。すでにその状態なら何もしない"}}),
    "expand": ({}, {**_AIM, "expanded": {"type": "boolean", "description": "true で開き、false で閉じる。省略時は true。すでにその状態なら何もしない"}}),
    "scroll": ({}, {**_AIM, "to": {"enum": ["up", "down", "left", "right", "top", "bottom"], "description": "上下左右に 1 画面分、top で先頭、bottom で末尾までスクロールする。省略すると指定した部品が見える位置までスクロールする"}}),
    # 裏の画面の窓だけに使える、マウスとキーの実入力。どれも本人の「操作」の許可が要る。
    "click": (_POINT, {"button": {"enum": ["left", "right"], "description": "省略時は left"}, "count": {"type": "integer", "minimum": 1, "maximum": 3, "description": "続けて押す回数。2 ならダブルクリック。省略時は 1"}, **_HOLD, **_REAL}),
    "drag": ({**_POINT, "destination": {"type": "object", "properties": _POINT, "additionalProperties": False, "description": "離す位置（x と y）"}}, {**_HOLD, **_REAL}),
    "wheel": ({**_POINT, "to": {"enum": ["up", "down", "left", "right"], "description": "回す向き"}},
              {"amount": {"type": "integer", "minimum": 1, "maximum": 30, "description": "回す段数。省略時は 3"}, **_HOLD, **_REAL}),
    "key": ({"key": {**_TEXT, "description": "Enter・Tab・Escape・Space・Backspace・Delete・Insert・Home・End・PageUp・PageDown・ArrowLeft などの矢印・F1〜F12 か 1 文字。Control+S のように Shift・Control・Alt を前に付けられる"}}, _REAL),
    "type": ({"text": {**_TEXT, "description": f"フォーカスのある欄に入力する文。日本語も使える。1 回 {_TYPED} 字まで。改行とタブは key で Enter と Tab を送る。応答後も入力が続くことがあるので欄の値を確かめる。ジョブに記録されるので秘密は渡さない"}}, _REAL),
    "front": ({}, _wait(10000, "入力が断られるとき、終わるのを待つ時間（ミリ秒）")),
})
ACTS = "press", "fill", "select", "check", "expand", "scroll"  # 部品の操作
TOUCHES = "click", "drag", "wheel", "key", "type", "front"  # 裏の画面での実入力
CHANGES = *ACTS, *TOUCHES, "start"  # 相手のアプリを変えるもの
# 操作ごとの、/computer-use/ の後の経路。Chrome にもある操作は、同じ分類に置く。
PATHS = {**{name: name for name in OPERATIONS}, **{name: f"input/{name}" for name in (*ACTS, *TOUCHES) if name != "front"},
         "screenshot": "capture/screenshot", "batch": "actions/batch"}
_STEPPED = [name for name in OPERATIONS if name not in ("attach", "release", "start")]


def fields(operation: str) -> tuple[Fields, Fields]:
    if operation == "batch":
        return {**_WINDOW, **steps_of(_STEPPED, "window_id")}, {}
    required, optional = OPERATIONS[operation]
    return {**({} if operation == "start" else _WINDOW), **required}, optional


def schema(operation: str) -> dict[str, object]:
    return schema_of(*fields(operation))


def check(operation: str, found: Mapping[str, object]) -> None:
    """引数の形を確かめる。違えば、どこが違うかを ValueError で伝える。"""
    if operation == "batch":
        return check_steps(found, _WINDOW, _STEPPED, lambda action, given, where: _check(action, given, OPERATIONS[action], where))
    _check(operation, found, fields(operation), "")


def _check(operation: str, found: Mapping[str, object], known: tuple[Fields, Fields], where: str) -> None:
    check_fields(found, *known, where)
    if operation == "screenshot" and (("width" in found) != ("height" in found) or {"x", "y"} & found.keys() and "width" not in found):
        raise ValueError(f"{where}範囲を指定するときは width と height を両方付けてください")
    if operation in ACTS and ("ref" in found) == bool(_LIKE.keys() & found.keys()):
        raise ValueError(f"{where}部品は ref だけで指定するか、role・name・id を 1 つ以上指定してください")
    for name, needs in (("area", _AREA), *((("destination", _POINT),) if operation == "drag" else ())):
        if isinstance(inside := found.get(name), dict) and inside.keys() != needs.keys():
            raise ValueError(f"{where}{name} には {'・'.join(needs)} をすべて指定してください")
    if operation == "type" and len(str(found["text"])) > _TYPED:
        raise ValueError(f"{where}text は {_TYPED} 字までです。分けて送ってください")
    if operation == "type" and not str(found["text"]).isprintable():
        raise ValueError(f"{where}text に改行やタブは使えません。key の Enter か Tab で送ってください")
