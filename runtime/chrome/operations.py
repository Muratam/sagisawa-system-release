"""ページの操作と一覧の取得と、その引数。API の定義（runtime/api/spec.py）も、受け取った引数の確認も、ここから作る。実際の動きは extension/pages.js にある。"""
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import unquote_to_bytes

from runtime.arguments import Fields, check_fields, check_steps, schema_of, steps_of

_TEXT: dict[str, Any] = {"type": "string", "pattern": r"\S"}
_FLAG: dict[str, Any] = {"type": "boolean"}
_TAB: Fields = {"tab": {"type": "integer", "minimum": 1}}
_TIME: Fields = {"timeout_ms": {"type": "integer", "minimum": 0, "maximum": 20000, "description": "待ち時間の上限（ミリ秒）。移動は読み込み中でも返る"}}

# 要素の指定。組み合わせると、すべてに合うものになる。
TARGET: Fields = {
    "ref": {"type": "string", "pattern": "^[a-z]+[0-9]+$", "description": "snapshot・find などが返す要素の識別子（例 b12）。ページ移動や要素の入れ替えで無効になる"},
    "role": {**_TEXT, "description": "要素の役割（button・link など）。複数の条件を指定すると、すべてに合う要素を探す"},
    "name": {**_TEXT, "description": "要素の名前。name・text・label・placeholder は大文字と小文字を区別せず、完全一致がなければ部分一致で探す"},
    "text": {**_TEXT, "description": "見えている文"},
    "label": {**_TEXT, "description": "入力欄の項目名"},
    "placeholder": {**_TEXT, "description": "空の入力欄に表示されるヒント"},
    "selector": {**_TEXT, "description": "CSS セレクター"},
}

# 埋め込みの枠の中を使うときの指定
_FRAME: Fields = {"frame": {"type": "string", "pattern": "^[a-z]+[0-9]+$", "description": "対象の埋め込み枠の ref。snapshot や find で role が iframe の要素を探して指定する。枠内の要素を ref で指定するときは frame を省ける"}}
_WITHIN: Fields = {**TARGET, **_FRAME}

# 要素の中の点。
_POINT: Fields = {
    "x": {"type": "integer", "minimum": 0, "description": "要素の左端から右に何 px か。要素を省くと表示範囲の左端が基準。y と一緒に指定する"},
    "y": {"type": "integer", "minimum": 0, "description": "要素の上端から下に何 px か。要素を省くと表示範囲の上端が基準。x と一緒に指定する"},
}

_REAL: Fields = {"real": {**_FLAG, "description": "ダイアログが出そうなら初めから true にする。それ以外は通常の操作に反応しなかったと確かめたときだけ true にする。Chrome のマウス入力中とダイアログへの回答待ちの間は帯が出る"}}


def _range(most: int, unit: str) -> Fields:
    return {"limit": {"type": "integer", "minimum": 1, "maximum": most, "description": f"一度に返す{unit}の上限"},
            "offset": {"type": "integer", "minimum": 0, "description": "続きは前の応答の next を指定する"}}


# ログと通信の読み取りに共通の引数
_LOGS: Fields = {
    "contains": {**_TEXT, "description": "ログやエラーの文（network では URL）を部分一致で絞る。伏せ字にした後で、大文字と小文字を区別せずに探す"},
    "since": {**_TEXT, "description": "前の応答の revision を指定し、続きとその後の更新だけを読む"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "1 回に返す件数。省略時は 100 件。console と errors は同じ時刻の項目をまとめて返すため、指定件数を超えることがある"},
}


# API の経路での分類ごとの、操作と、その必須の引数と省略できる引数。拡張に送る名前・batch の action・履歴には、分類を付けない。
_CATEGORIES = dict[str, dict[str, tuple[Fields, Fields]]]({"page": {
    "navigate": ({"url": _TEXT}, _TIME),
    "back": ({}, _TIME),
    "forward": ({}, _TIME),
    "reload": ({}, _TIME),
    "snapshot": ({}, {**_WITHIN, **_range(1000, "要素の数"), "interactive": {**_FLAG, "description": "ボタンや入力欄など、操作対象だけを返す"},
                      "since": {**_TEXT, "description": "同じ範囲・interactive で得た revision を指定する。差分を返せないときは diff が偽になる"}}),
    "text": ({}, {**_WITHIN, **_range(50000, "文字数")}),
    "find": ({}, {**_WITHIN, **_range(100, "要素の数")}),
    "extract": ({"selector": {**_TEXT, "description": "各行に一致する CSS セレクター"},
                 "fields": {"type": "object", "additionalProperties": {"type": "string"},
                            "description": "項目名をキーに、行内の CSS セレクターを指定する。空なら行自体。末尾に @href・@src・@alt・@title・@datetime・@aria-label を付けると属性値を返す（例 a@href）"}}, {**_FRAME, **_range(500, "行の数")}),
    "wait": ({}, {**_WITHIN, **_TIME, "until": {"enum": ["visible", "hidden", "enabled", "url", "load", "still", "allowed"],
                                              "description": "省略時は visible。visible・hidden・enabled には要素を指定する。still は読み込み後に DOM が 0.5 秒変わらない状態、allowed は本人の回答と必要な Chrome の権限を待つ"},
                  "url": {**_TEXT, "description": "until が url のとき、移動先の URL に含まれる文字列（url か from が必要）"},
                  "from": {**_TEXT, "description": "until が url のとき、この URL から変わるのを待つ"}}),
}, "devtools": {
    "console": ({}, {**_LOGS, "level": {"enum": ["debug", "log", "info", "warning", "error"], "description": "指定したレベルのログだけを返す。console.error の出力は error で読む"}}),
    "errors": ({}, {**_LOGS, "kind": {"enum": ["exception", "load", "security", "other"],
                                      "description": "エラーの種類で絞る。exception は未処理の JavaScript 例外、load は読み込みの失敗、security は CSP などによる遮断、other はその他"}}),
    "network": ({}, {**_LOGS, "record": {**_FLAG, "description": "true で記録を開始し、false で終了する。省略すると記録を読む。開始前の通信は読めない。最後の network 呼び出しから 5 分で自動終了する。記録中は Chrome の全ウインドウに「デバッグしています」の帯が出る"},
                     "kind": {"enum": ["document", "stylesheet", "script", "image", "font", "media", "xhr", "fetch", "eventsource", "ping", "preflight", "manifest", "other"],
                              "description": "通信の種類で絞る。例として fetch は Fetch API、xhr は XMLHttpRequest による通信"}}),
    "viewport": ({}, {"width": {"type": "integer", "minimum": 100, "maximum": 4000, "description": "このタブの表示幅（CSS px）。変更のたびに必要な設定をすべて指定する。tab だけなら現在の表示サイズを返す"},
                      "height": {"type": "integer", "minimum": 100, "maximum": 4000, "description": "表示範囲の高さ（CSS px）。省略時は 800"},
                      "scale": {"type": "integer", "minimum": 1, "maximum": 4, "description": "画素の倍率（devicePixelRatio）。省略時は本人の画面の倍率。撮影した画像では通常 1 CSS px が 1 px。縮小時は screenshot の応答の scale で画像上の座標を割る"},
                      "mobile": {**_FLAG, "description": "true ならスマートフォンと同様にページの viewport 設定を反映し、タッチ端末として扱う。User-Agent は変わらない"},
                      "reset": {**_FLAG, "description": "true で元の表示に戻す。変更中は Chrome の全ウインドウに帯が出るので、変更から解除までを 1 回の batch にまとめる。未許可のサイトへの移動後は 403 でも解除される"}}),
    "performance": ({}, {"reload": {"enum": ["cached", "fresh"], "description": "背面のタブで描画時間を測るには、fresh（キャッシュを使わない）か cached（キャッシュを使う）で読み込み直す。測定中は帯が出る。省略時は帯を出さず、今のページの記録を読むだけ"}}),
}, "input": {
    "click": ({}, {**_WITHIN, **_POINT, **_TIME, **_REAL}),
    "double_click": ({}, {**_WITHIN, **_POINT, **_TIME, **_REAL}),
    "right_click": ({}, {**_WITHIN, **_POINT, **_TIME}),
    "hover": ({}, {**_WITHIN, **_POINT, **_TIME, "real": {**_FLAG, "description": "CSS の :hover で開くメニューなど、通常の hover に反応しなかったときだけ true にする。batch ではこの操作から最後まで帯が出る"}}),
    "drag": ({"to": {"type": "object", "properties": {**TARGET, **_POINT}, "additionalProperties": False,
                     "description": "ドラッグで離す先。要素、座標（x と y）、またはその両方で指定する。始点と終点を同時に表示できる必要がある"}}, {**_WITHIN, **_POINT, **_TIME, **_REAL}),
    "check": ({}, {**_WITHIN, **_TIME, "checked": {**_FLAG, "description": "true で選択し、false で解除する。省略時は true。すでに指定の状態なら押さない。ラジオボタンは解除できない"}}),
    "focus": ({}, {**_WITHIN, **_TIME}),
    "fill": ({"value": {"type": "string", "description": "入力する文。ジョブに記録されるので秘密は渡さない"}}, {**_WITHIN, **_TIME}),
    "press": ({"key": {**_TEXT, "description": "Enter・Tab・Space などのキー名か空白以外の 1 文字。修飾キーは Shift+Tab のように前に付ける。要素を省くと現在フォーカスがある場所に送る"}}, {**_WITHIN, **_TIME}),
    "select": ({"option": {"anyOf": [_TEXT, {"type": "array", "items": _TEXT}], "description": "選択肢の表示名か値。複数選ぶときは配列"}}, {**_WITHIN, **_TIME}),
    "dialog": ({}, {"accept": {**_FLAG, "description": "省略すると読むだけ。true は OK または「離れる」、false はキャンセルまたは「とどまる」。alert を閉じる場合を除き、true では毎回本人に確認する"},
                    "id": {"type": "string", "pattern": "^[0-9a-f]{8}$", "description": "回答するダイアログの id。accept を指定するときは必須"},
                    "text": {"type": "string", "description": "prompt で accept が真のときに入力する文。省略すると初期値を使う。ジョブに記録されるので秘密は渡さない"}}),
    "scroll": ({}, {**_WITHIN, "to": {"enum": ["down", "up", "top", "bottom"]}}),
}, "capture": {
    "screenshot": ({}, {**TARGET, "full": {**_FLAG, "description": "ページ全体"},
                        "offset": {"type": "integer", "minimum": 0, "description": "撮影開始位置（上端からの px 数）。続きは前の応答の next を指定する"}}),
    "pdf": ({}, {}),
}, "files": {
    "upload": ({"path": {"anyOf": [_TEXT, {"type": "array", "items": _TEXT, "maxItems": 10}],
                         "description": "この会話の作業場所にあるファイルのパス。相対パスの基準は作業場所。複数なら配列で指定する。最大 10 件、合計 50 MiB まで。毎回、拡張機能で本人の確認が必要"}},
               {**_WITHIN, **_TIME}),
    "download": ({}, {**_WITHIN, **_TIME, "id": {"type": "string", "pattern": "^[0-9a-f]{8}$", "description": "初回はクリックする要素を指定する。続きを待つときは要素の代わりに前の応答の id を指定し、押し直さない"}}),
}})
OPERATIONS = {name: given for operations in _CATEGORIES.values() for name, given in operations.items()}
# 操作ごとの、/chrome/ の後の経路
PATHS = {**{name: f"{category}/{name}" for category, operations in _CATEGORIES.items() for name in operations},
         "handover": "tabs/handover", "batch": "actions/batch"}
# タブを渡す操作。1 つのタブではなく、いくつかをまとめて扱うので、batch では使えない。
_HANDOVER: Fields = {
    "tabs": {"type": "array", "items": _TAB["tab"], "minItems": 1, "maxItems": 100, "description": "この会話で使えるタブの番号。使えない番号が 1 つでもあれば、どのタブも渡さない"},
    "to": {**_TEXT, "description": "本人に渡してグループから外すには user。別の会話に渡すには会話 ID（例 C8）。ホスト名を省くと、渡す側の会話と同じホストを指す。別のホストなら laptop:C8 のように指定する"},
}
# ファイルの中身を運ぶ操作と、そのために api/chrome.py が拡張に送る手順。batch では使えない。
CARRIED = {"upload": ("attach", "piece"), "download": ("download", "take", "leave")}
_STEPPED = [name for name in OPERATIONS if name not in CARRIED]


_CURSOR: Fields = {"cursor": {"type": "string", "pattern": "^[0-9]{1,9}-[0-9]{1,15}$", "description": "続きは、前の応答の next を同じ条件に加えて指定する"}}


def _page(unit: str) -> Fields:
    return {"limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100, "description": f"一度に返す{unit}の最大件数"}, **_CURSOR}


_WHEN = "ISO 8601 の日時か日付。日付だけならその日の 0 時、時差を省くと操作先のホストの時刻"
# GET で読む操作と、その必須のクエリと省略できるクエリ
QUERIES = dict[str, tuple[Fields, Fields]]({
    "tabs": ({}, {"scope": {"enum": ["owned", "all"], "default": "owned", "description": "owned はこの会話の担当タブ。all は接続中のプロファイルの通常ウインドウにある全タブ（シークレットを除く）。all には本人の許可が必要"}}),
    "browsing": ({}, {"query": {**_TEXT, "description": "伏せ字にした題名と URL から、空白で区切った語をすべて含むページを探す。大文字と小文字は区別せず、URL は % 符号化を解いた形でも探す"},
                      "domain": {"type": "string", "pattern": r"^[^\s/:?#@]+$", "description": "ドメイン。サブドメインを含む（例 example.com）"},
                      "since": {**_TEXT, "description": f"この時刻以降に訪問したページ。{_WHEN}"},
                      "until": {**_TEXT, "description": f"この時刻より前に訪問したページ。{_WHEN}"}, **_page("ページ")}),
    "visits": ({"id": {"type": "string", "pattern": "^[0-9]{1,19}$", "description": "GET /chrome/history が返す pages の各項目の id。URL は指定できない"}}, _page("訪問")),
})
# 本人が拡張の画面で許可を選ぶ操作と、その許可の単位（tabs は scope が all のとき）
LOOKUPS = {"tabs": "tabs", "browsing": "history", "visits": "history"}


def _moment(name: str, text: str) -> int:
    """UNIX 時刻（ミリ秒）"""
    try:
        return int(datetime.fromisoformat(text).timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        raise ValueError(f"{name} は 2027-01-31 や 2027-01-31T09:00+09:00 のように指定してください") from None


def parse_query(operation: str, query: str) -> dict[str, object]:
    """QUERIES の操作のクエリを、拡張に渡す引数にする。違えば、どこが違うかを ValueError で伝える。

    HTTP の要求の行は 1 バイトを 1 文字にして届くので、元のバイトに戻してから UTF-8 として読む。+ は空白にしない。
    """
    required, optional = QUERIES[operation]
    known = {**required, **optional}
    found = dict[str, Any]({name: rule["default"] for name, rule in known.items() if "default" in rule})
    given = [part.partition("=")[::2] for part in query.split("&")] if query else []
    for name, value in given:
        text = unquote_to_bytes(value.encode("latin-1")).decode()
        found[name] = int(text) if known.get(name, {}).get("type") == "integer" and re.fullmatch("[0-9]{1,9}", text) else text
    if len(given) > len({name for name, _ in given}):
        raise ValueError("同じ項目を 2 回指定しています")
    check_fields(found, required, optional, "")
    for name, value in found.items():
        if isinstance(value, str) and not re.search(known[name].get("pattern", ""), value):
            raise ValueError(f"{name} の値を確認してください")
        if name in ("since", "until"):
            found[name] = _moment(name, value)
    if operation == "tabs" and found["scope"] == "owned":
        del found["scope"]  # 前からある操作のまま送り、scope を知らない拡張でも使えるようにする。
    return found


def fields(operation: str) -> tuple[Fields, Fields]:
    if operation == "batch":
        return {**_TAB, **steps_of(_STEPPED, "tab")}, {}
    if operation == "handover":
        return _HANDOVER, {}
    required, optional = OPERATIONS[operation]
    return {**_TAB, **required}, optional


def schema(operation: str) -> dict[str, object]:
    return schema_of(*fields(operation))


def check(operation: str, found: Mapping[str, object]) -> None:
    """引数の形を確かめる。違えば、どこが違うかを ValueError で伝える。"""
    if operation == "batch":
        return check_steps(found, _TAB, _STEPPED, lambda action, given, where: check_fields(given, *OPERATIONS[action], where))
    check_fields(found, *fields(operation), "")
