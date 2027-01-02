"""ユーザーへの案内の引数。ガイドカーソル（POST /chrome/guide/cursor）と、操作の説明（PUT /chrome/guide/instruction）。API の定義（runtime/api/spec.py）も、受け取った指定の確認も、ここから作る。

数式とパスの中身は、計算する拡張（extension/motion.js）が読んで確かめる。
"""
from collections.abc import Mapping
from typing import Any, cast

from runtime.arguments import Fields, check_fields, schema_of

_FAR = 100_000  # 座標の上限（px）
_LONG = 600_000  # 1 回の再生と、始まるまでの時間の上限（ms）
_SHORT = 100  # 1 回の再生の下限（ms）
_WIDE = 10  # 要素を基準にした x・y の上限。px と取り違えた指定に気づけるようにする。
_TEXT = 4000  # 操作の説明の字数の上限


def _number(low: float, high: float, text: str) -> dict[str, Any]:
    return {"type": "number", "minimum": low, "maximum": high, "description": text}


_REF: dict[str, Any] = {"type": "string", "pattern": "^[a-z]+[0-9]+$", "description": "snapshot や find が返す要素の識別子（例 b12）。文字列で指定"}
_ANCHOR: Fields = {
    "space": {"enum": ["viewport", "page", "element"], "description": "座標の基準。element のときは ref が必須で、ほかの指定では ref は使えない。viewport は表示範囲の左上、page はページの左上、element は ref の要素の左上。省略時は ref があれば element、なければ viewport"},
    "ref": _REF,
    "x": _number(-_FAR, _FAR, "viewport と page では px で、省略時は 0。element では要素の幅を 1 とした割合（-10〜10）で、省略時は 0.5（中央）"),
    "y": _number(-_FAR, _FAR, "viewport と page では px で、省略時は 0。element では要素の高さを 1 とした割合（-10〜10）で、省略時は 0.5（中央）"),
    "dx": _number(-_FAR, _FAR, "基準点から右へずらす距離（px）。省略時は 0"),
    "dy": _number(-_FAR, _FAR, "基準点から下へずらす距離（px）。省略時は 0"),
}
_EASING: dict[str, Any] = {"anyOf": [{"enum": ["linear", "ease-in", "ease-out", "ease-in-out"]}, {"type": "array", "items": {"type": "number", "minimum": -10, "maximum": 10}, "minItems": 4, "maxItems": 4}],
                           "description": "加減速。名前か、cubic-bezier の [x1, y1, x2, y2]（x1 と x2 は 0〜1）。省略時は linear"}
_FRAME: tuple[Fields, Fields] = ({"time": _number(0, _LONG, "1 回の再生の中での時刻（ms）。直前と同じ時刻を指定すると瞬時に移動する")},
                                 {**_ANCHOR, "easing": {**_EASING, "description": "次の項目までの加減速。省略時は animation の easing"}})
_DURATION = _number(_SHORT, _LONG, "1 回の再生時間（ms）")
_PLAY: Fields = {
    "delay": _number(0, _LONG, "初回の再生前に開始位置で待つ時間（ms）。省略時は 0"),
    "easing": _EASING,
    "repeat": {"anyOf": [{"type": "integer", "minimum": 1, "maximum": 10_000}, {"enum": ["infinite"]}], "description": "再生回数。繰り返し続けるには infinite。alternate では片道を 1 回と数える。省略時は 1"},
    "direction": {"enum": ["normal", "reverse", "alternate"], "description": "再生方向。normal は順方向（既定）、reverse は逆方向、alternate は順方向から始めて交互に再生"},
    "finish": {"enum": ["hold", "reset", "hide"], "description": "再生後の表示。hold は最後の位置に残す（既定）、reset は開始位置に戻す、hide は消す"},
}
_FORMULA: dict[str, Any] = {"type": "string", "pattern": r"\S", "maxLength": 500}
_KINDS = dict[str, tuple[Fields, Fields]]({
    "keyframes": ({"type": {"enum": ["keyframes"]}, "frames": {"type": "array", "minItems": 2, "maxItems": 200, "items": schema_of(*_FRAME),
                   "description": "時刻順に並べた位置。省いた位置の項目は anchor から引き継ぐ。ref か space を指定したフレームでは、省いた座標にはその座標系の既定値を使う"}},
                  {"duration": {**_DURATION, "description": "1 回の再生時間（ms）。最後の time 以上を指定。省略時は最後の time。余った時間は最後の位置で待つ"}, **_PLAY}),
    "path": ({"type": {"enum": ["path"]}, "path": {"type": "string", "pattern": r"\S", "maxLength": 4000, "description": "anchor を原点とする SVG パス（px）。M・L・H・V・C・S・Q・T・A・Z と小文字の相対指定が使える。全長は 100000 px まで。linear なら等速"},
              "duration": _DURATION}, _PLAY),
    "formula": ({"type": {"enum": ["formula"]}, **{name: {**_FORMULA, "description": f"anchor から{side}への距離（px）を表す数式。t は 1 回の進み、time は動き始めてからの ms、n は済んだ回数、w・h は基準の要素（なければ表示範囲）の幅・高さ。数・変数・演算・関数は計 100 個、入れ子は 30 段まで"} for name, side in (("x", "右"), ("y", "下"))},
                 "duration": _DURATION}, _PLAY),
})
_RECT: Fields = {"x": _ANCHOR["x"], "y": _ANCHOR["y"], "width": _number(1, _FAR, "幅（px）"), "height": _number(1, _FAR, "高さ（px）")}
_DISMISS = dict[str, tuple[Fields, Fields]]({"ref": ({"ref": _REF}, {}), "rect": (_RECT, {"space": {"enum": ["viewport", "page"], "description": "矩形の左上の座標は表示範囲（viewport、既定）かページ（page）の左上からの px"}})})
_TAB: Fields = {"tab_id": {"type": "integer", "minimum": 1}}
_CURSOR: tuple[Fields, Fields] = (_TAB, {
    "anchor": {**schema_of({}, _ANCHOR), "description": "基準点。ref だけなら要素の中央に追従する。animation があるときだけ省略でき、その場合は表示範囲の左上"},
    "animation": {"type": "object", "anyOf": [schema_of(*fields) for fields in _KINDS.values()], "description": "動き。省略時は静止"},
    "trail": _number(0, 10_000, "軌跡を残す時間（ms）。0 なら軌跡を残さない。省略時は 250"),
    "lifetime": {"anyOf": [{"type": "number", "minimum": 1, "maximum": 86_400_000}, {"enum": [None]}], "description": "表示開始から消えるまでの時間（ms）。背面でも時間は進み、再生中でも消える。null または省略で時間制限なし"},
    "dismiss": {"type": "object", "anyOf": [schema_of(*fields) for fields in _DISMISS.values()], "description": "ユーザーの左クリックかタップで案内を消す対象。要素（ref）か矩形（x・y・width・height）を指定。省略時は anchor の要素。どちらもなければクリックでは消えない"},
})
_INSTRUCTION: tuple[Fields, Fields] = ({**_TAB, "markdown": {"anyOf": [{"type": "string", "pattern": r"\S", "maxLength": _TEXT}, {"enum": [None]}],
                                                          "description": "拡張機能のポップアップに出す操作手順（Markdown）。ユーザーがそのタブを見ているときに自動で開き、ボタンでも読み返せる。同じタブの前の説明を置き換える。消すときは null を指定"}}, {})
# 操作ごとの、必須の引数と省略できる引数。見せるだけでページには何もしないので、batch では使えず、履歴にも残さない。
FIELDS = {"guide_cursor": _CURSOR, "guide_instruction": _INSTRUCTION}


def _inside(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} は JSON オブジェクトで指定してください")
    return value


def _space(place: Mapping[str, Any]) -> str:
    return str(place.get("space") or ("element" if "ref" in place else ""))


def _check_place(place: Mapping[str, Any], space: str, where: str) -> None:
    """space は、anchor から引き継いだものも含む。"""
    if "ref" in place and space != "element":
        raise ValueError(f"{where}ref を指定するときは、space を省くか element にしてください")
    if place.get("space") == "element" and "ref" not in place:
        raise ValueError(f"{where}space に element を指定した場合は、同じオブジェクトに要素の ref も指定してください")
    if space == "element" and any(abs(place.get(name, 0)) > _WIDE for name in ("x", "y")):
        raise ValueError(f"{where}x と y は、要素の幅と高さを 1 とした割合（-{_WIDE}〜{_WIDE}）で指定してください。px でずらすには dx と dy を使ってください")


def _check_easing(found: Mapping[str, Any], where: str) -> None:
    easing = found.get("easing")
    if isinstance(easing, list) and not all(0 <= easing[at] <= 1 for at in (0, 2)):
        raise ValueError(f"{where}easing の x1 と x2（1 番目と 3 番目）は 0〜1 で指定してください")


def _check_animation(found: dict[str, Any], anchor: Mapping[str, Any]) -> None:
    where = "animation の "
    if (kind := found.get("type")) not in _KINDS:
        raise ValueError(f"{where}type には {'・'.join(_KINDS)} のいずれかを指定してください")
    required, optional = _KINDS[str(kind)]
    frames = found.get("frames")
    if kind == "keyframes" and isinstance(frames, list):
        for number, each in enumerate(frames, 1):
            frame, spot = _inside(each, f"{where}frames の {number} 番目"), f"{where}frames の {number} 番目の "
            check_fields(frame, *_FRAME, spot)
            _check_place(frame, _space(frame) or _space(anchor), spot)
            _check_easing(frame, spot)
            if number > 1 and frame["time"] < frames[number - 2]["time"]:
                raise ValueError(f"{spot}time が直前の時刻より早くなっています。frames を時刻順に並べてください")
    check_fields(found, required, optional, where)
    _check_easing(found, where)
    if kind == "keyframes":
        last = cast(list[dict[str, Any]], frames)[-1]["time"]
        if last < _SHORT and "duration" not in found:
            raise ValueError(f"{where}duration を省くと、最後の time が再生時間になります。最後の time か duration を {_SHORT} ms 以上にしてください")
        if found.get("duration", last) < last:
            raise ValueError(f"{where}duration が最後の時刻より短いため、frames の最後の time 以上にしてください")


def _check_cursor(found: Mapping[str, object]) -> None:
    parts = {name: _inside(found[name], name) for name in ("anchor", "animation", "dismiss") if name in found}
    anchor = parts.get("anchor", {})
    check_fields(anchor, {}, _ANCHOR, "anchor の ")
    _check_place(anchor, _space(anchor), "anchor の ")
    if "animation" in parts:
        _check_animation(parts["animation"], anchor)
    if "dismiss" in parts:
        check_fields(parts["dismiss"], *_DISMISS["ref" if "ref" in parts["dismiss"] else "rect"], "dismiss の ")
    check_fields(found, *_CURSOR, "")
    if not parts.keys() & {"anchor", "animation"}:
        raise ValueError("表示位置（anchor）と動き（animation）の少なくとも一方を指定してください")


def check(operation: str, found: Mapping[str, object]) -> None:
    """違えば、どこが違うかを ValueError で伝える。"""
    if operation == "guide_cursor":
        return _check_cursor(found)
    check_fields(found, *FIELDS[operation], "")
