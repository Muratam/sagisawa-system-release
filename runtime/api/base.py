"""API の各ファイルが共通に使う、応答・呼び出し元・断りの型。"""
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from runtime.history import History
from runtime.peers.relay import Failed


@dataclass(frozen=True)
class Stream:
    cursor: int


@dataclass(frozen=True)
class Waiting:
    """別のホストか Chrome か操作プログラムの応答か、ディスクを待つ処理。wait は終わるまで戻らないので、操作ループの外で呼ぶ。"""
    wait: Callable[[], tuple[int, bytes]]
    missed: Callable[[], None] = lambda: None  # 呼んだ側が先に終わり、応答を渡せなかったときに呼ぶ。

    def answer(self) -> tuple[int, bytes]:
        try:
            return self.wait()
        except Failed as error:
            return error.code, encode({"error": str(error)})


@dataclass(frozen=True)
class Guest:
    """ユーザーとも手元の会話とも確かめられていない呼び出し元。読めるものを一覧で決め、ほかは断る。所有や担当と照合しない。

    host があれば、つないだ別のホストの会話（conversation が空なら、会話の外）。番号が同じでも手元の会話とは別で、手元の会話を引くのに使わない。
    """
    host: str
    conversation: str
    role: str

    def valid(self) -> bool:
        kind = {"": "", "chat": "C", "supervisor": "SV", "worker": "A", "reviewer": "A", "partner": "P"}.get(self.role)
        return kind is not None and re.fullmatch(f"{kind}[1-9][0-9]{{0,18}}" if kind else "", self.conversation) is not None


@dataclass(frozen=True)
class Driver(Guest):
    """Chrome か computer_use で操作する会話。別のホストの会話なら、専用の通信（runtime/peers/drive.py）で来て、/chrome/ か /computer-use/ の、その通信の経路だけを使える。"""
    link: str
    title: str
    act: int = 0  # 別のホストの会話の、履歴の番号
    request: str = ""  # 別のホストの会話の、ユーザーに尋ねるときの番号。空なら、答えを届けられない版

    def valid(self) -> bool:
        return super().valid() and re.fullmatch("[0-9a-f]{32}", self.link) is not None


Sender = History | Guest  # None はユーザーの操作


class Error(Exception):
    def __init__(self, code: int, message: str, allow: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.allow = allow


class Restarting(Error):
    """再起動の予約の後は、新しい操作を受け付けない。"""

    def __init__(self) -> None:
        super().__init__(409, "再起動待ちです")


def decode(data: bytes, check: Callable[[dict[str, object]], None]) -> dict[str, object]:
    """項目の多い操作の本文。check は、違うところを ValueError で伝える。"""
    try:
        body = json.loads(data.decode())
        if not isinstance(body, dict):
            raise ValueError
    except (ValueError, RecursionError):
        raise Error(400, "本文は JSON のオブジェクトです") from None
    try:
        check(body)
    except ValueError as error:
        raise Error(400, str(error)) from None
    return body


def encode(value: object) -> bytes:
    """日本語は UTF-8 のまま返す。UTF-8 にできない単独のサロゲートだけは、JSON の \\uXXXX になる。"""
    return json.dumps(value, ensure_ascii=False).encode(errors="backslashreplace")
