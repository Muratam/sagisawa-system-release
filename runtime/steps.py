"""一つの発言に対する返答の経過。確定した分だけを保存し、生成途中の文は RAM にだけ持つ。"""
import json
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# 一つの返答で残す件数と、一件の文の長さ。超えた分は件数だけを残す。
MAX_STEPS = 1000
MAX_TEXT = 65536
MAX_LABEL = 500


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def iso(seconds: float | None) -> str | None:
    """UNIX 秒を now と同じ形にする。"""
    return None if seconds is None else datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds")


def shorten(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[:limit] + "…（以下省略）"


def check_line(text: str, width: int, name: str) -> str:
    """一覧の 1 行に収まる文。前後の空白を除き、全角 width 字（半角は 0.5 字）までとする。"""
    text = text.strip()
    if any(unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" for c in text):
        raise ValueError(f"{name}に改行や制御文字は使えません")
    if sum(2 if unicodedata.east_asian_width(c) in "FWA" else 1 for c in text) > width * 2:
        raise ValueError(f"{name}は全角 {width} 字までです")
    return text


@dataclass(frozen=True)
class Step:
    id: int
    kind: str  # text（途中の文） tool steer（追加指示） late（返答を閉じた後に届いた文）
    at: str
    state: str = "running"  # running → done か failed。終わりを見届けられなければ unknown
    text: str = ""  # tool ではコマンドの説明。コマンドの本文と出力は載せず、job から読む。
    ended_at: str | None = None
    tool: str = ""
    job: int | None = None
    background: bool = False
    returncode: int | None = None


@dataclass
class Turn:
    received_at: str
    started_at: str | None = None
    finished_at: str | None = None
    reason: str = ""  # 返答を得られなかった理由
    omitted: int = 0
    steps: list[Step] = field(default_factory=list)
    resets_at: int | None = None  # 上限が戻る UNIX 秒。不明なら None
    # 以下は保存しない。最後の文は返答と同じことが多いため、続きが来るまで経過に加えない。
    draft: str = ""
    item: str = ""
    confirmed: bool = False

    def saved(self) -> dict[str, object]:
        return dict(received_at=self.received_at, started_at=self.started_at, finished_at=self.finished_at,
                    reason=self.reason, omitted=self.omitted, resets_at=self.resets_at)


def label(arguments: object) -> dict[str, Any]:
    """ツールの引数のうち、経過に載せる項目。コマンドの本文は秘密を含み得るため載せない。"""
    values = arguments if isinstance(arguments, dict) else {}
    text, number = values.get("description"), values.get("number")
    return dict(text=shorten(text, MAX_LABEL) if isinstance(text, str) else "",
                background=values.get("background") is True, job=number if type(number) is int else None)


def outcome(result: dict[str, Any]) -> dict[str, Any]:
    """ツールの結果のうち、経過に載せる項目。出力とエラーの文は載せない。"""
    if result["isError"]:
        return dict(state="failed")
    body = json.loads(result["content"][0]["text"])
    found = {key: body[key] for key in ("number", "returncode") if key in body} if isinstance(body, dict) else {}
    if "number" in found:
        found["job"] = found.pop("number")
    return dict(state="done", **found)
