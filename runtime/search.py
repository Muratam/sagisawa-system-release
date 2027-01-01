"""全会話の発言と返答を、文字列と条件で探す処理（GET /messages）。

記録は起動時に RAM に読み込んであるので、そのつど走査する。索引や、正規化した本文の控えは持たない。
"""
from bisect import bisect_right
from collections.abc import Sequence
from threading import Lock
from time import sleep
from typing import Any
from unicodedata import normalize

from .arguments import Fields, moment
from .history import History
from .notices import ROLES

_AROUND = 60  # 抜粋に含める、一致箇所の前後の文字数
_HEAD = 2 * _AROUND  # q がないときに抜粋する、先頭の文字数
_WHEN = "ISO 8601 の日時か日付。日付だけならその日の 0 時。時差を省くと検索先のホストの現地時刻"
QUERY: Fields = {
    "q": {"type": "array", "items": {"type": "string", "pattern": r"\S", "maxLength": 200}, "maxItems": 10,
          "description": "大文字と小文字、全角と半角を区別せずに部分一致で探す。空白も検索に含む。複数の語は q を繰り返す。省くと文字列で絞り込まない"},
    "match": {"enum": ["all", "any"], "default": "all", "description": "発言とその返答を 1 組とし、all はすべての検索語、any は少なくとも 1 語を含む組を返す"},
    "field": {"enum": ["text", "answer"], "description": "発言本文（text）か返答（answer）に絞り、その欄が空の組を除く。省くと両方を調べる"},
    "role": {"enum": list(ROLES), "description": "会話の役割"},
    "conversation_id": {"type": "string", "pattern": "^(A|AN|C|P|SV)[1-9][0-9]{0,18}$", "description": "検索する会話の ID。存在しない会話は 404"},
    "source": {"enum": ["user", "system"], "description": "発言元。返答を探すときも、元の発言で絞り込む"},
    "since": {"type": "string", "pattern": r"\S", "description": f"この時刻以降に受け付けた発言。{_WHEN}"},
    "until": {"type": "string", "pattern": r"\S", "description": f"この時刻より前に受け付けた発言。日付を指定すると、その日は含まない。{_WHEN}"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20, "description": "一度に返す発言と返答の組の上限"},
    "cursor": {"type": "string", "pattern": "^[A-Z]{1,2}[1-9][0-9]{0,18}-[1-9][0-9]{0,18}$",
               "description": "同じ条件で続きを探すときに、前の応答の next_cursor を指定する"},
}
_turn = Lock()  # 走査は CPU を使い続けるので、重ねて動かしてほかの API を遅らせない。


def _fold(text: str) -> str:
    return text.lower() if text.isascii() else normalize("NFKC", text).casefold()


def _locate(text: str, position: int) -> int:
    """_fold した文での位置を、元の文での位置に直す。㌔ のように文字数が変わるので、そこまでを _fold した長さで決める。"""
    start = 0
    for line in text.splitlines(keepends=True):  # 改行をまたいで合成される文字はない。
        if position < (size := len(_fold(line))):
            return start + bisect_right(range(len(line) + 1), position, key=lambda end: len(_fold(line[:end]))) - 1
        start, position = start + len(line), position - size
    return start


def _excerpt(text: str, words: Sequence[str]) -> str:
    """語ごとに最初の一致の前後を抜き出し、重なる範囲はまとめる。語がなければ先頭。"""
    folded = _fold(text) if words else ""
    found = sorted((_locate(text, at), _locate(text, at + len(word) - 1) + 1)
                   for word in words if (at := folded.find(word)) >= 0)
    parts = list[tuple[int, int]]()
    for start, end in [(max(0, a - _AROUND), min(len(text), b + _AROUND)) for a, b in found] or [(0, min(len(text), _HEAD))]:
        if parts and start <= parts[-1][1]:
            start, end = parts[-1][0], max(parts.pop()[1], end)
        parts.append((start, end))
    return ("…" if parts[0][0] else "") + "…".join(text[a:b] for a, b in parts) + ("…" if parts[-1][1] < len(text) else "")


def _match(bodies: dict[str, str], words: Sequence[str], every: bool) -> str | None:
    """一致した組の、抜粋する欄。含む語が多い方で、同じなら発言。一致しなければ None。"""
    hits = {name: {word for word in words if word in folded} for name, body in bodies.items() for folded in (_fold(body),)}
    found = set[str]().union(*hits.values())
    if len(found) < len(words) if every else not found:
        return None
    return max(hits, key=lambda name: len(hits[name]))


def prepare(found: dict[str, Any]) -> dict[str, Any]:
    """クエリの値を、比べる形に直す。違えば ValueError。"""
    given = {**found, "q": list(dict.fromkeys(_fold(word) for word in found.get("q", ())))}
    for name in ("since", "until"):
        if name in given:
            given[name] = moment(name, given[name]).isoformat(timespec="milliseconds")
    return given


def search(histories: Sequence[History], given: dict[str, Any], before: tuple[str, str, int] | None) -> dict[str, object]:
    """受付時刻の新しい順に返す。before は前のページの最後の発言で、それより古いものだけを調べる。

    時間がかかるので、操作ループの外で呼ぶ。
    """
    words, field = given["q"], given.get("field")
    with _turn:
        rows = sorted((((at, history.id, number), history, source, text, answer)
                       for history in histories if given.get("role", history.role) == history.role
                       for number, source, text, answer, at in history.bodies()
                       if given.get("source", source) == source and given.get("since", at) <= at
                       and ("until" not in given or at < given["until"]) and (before is None or (at, history.id, number) < before)),
                      key=lambda row: row[0], reverse=True)
        items = list[dict[str, object]]()
        for (at, conversation, number), history, source, text, answer in rows:
            sleep(0)  # 発言ごとに、待っているほかのスレッドへ実行を譲る。
            bodies = {name: body for name, body in (("text", text), ("answer", answer)) if field in (None, name) and (body or not field)}
            shown = (_match(bodies, words, given["match"] == "all") if words
                     else next((name for name, body in bodies.items() if body), next(iter(bodies), None)))
            if shown is None:
                continue
            if len(items) == given["limit"]:
                last = items[-1]
                return {"items": items, "next_cursor": f"{last['conversation_id']}-{last['message_id']}"}
            items.append(dict(conversation_id=conversation, message_id=number, role=history.role, title=history.detail()["title"], source=source,
                              received_at=at, field=shown, excerpt=_excerpt(bodies[shown], words)))
    return {"items": items, "next_cursor": None}
