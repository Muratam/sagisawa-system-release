"""Chrome のタブと Windows のウインドウを担当する会話と、担当や許可で断るときの形。Chrome と computer_use で共通。

担当の記録は操作先（拡張と操作プログラム）だけが持つ。ここには、会話の表し方だけを置く。
"""
from collections.abc import Mapping
from dataclasses import dataclass

from runtime.peers.relay import Failed

DRIVERS = "chat", "partner"  # 操作できる役割


class Refused(Failed):
    """操作先が断った。body は呼んだ側に返す応答で、理由（reason）と、候補の要素などを含む。"""

    def __init__(self, code: int, body: dict[str, object]) -> None:
        super().__init__(code, str(body["error"]))
        self.body = body


@dataclass(frozen=True)
class Owner:
    """担当の会話。会話の番号は再利用され得るので、link も合わせる。呼び出し元の申告ではなく、ランタイムが調べたもので作る。"""
    host: str  # 会話のあるホスト。空なら手元
    conversation: str
    link: str

    def __str__(self) -> str:
        return f"{self.host}/{self.conversation}/{self.link}"

    def names(self, role: str, name: str) -> dict[str, str]:
        """ユーザーに見せる名前。title はタブグループの題で、短くするためホスト名を付けない。who はユーザーの画面に出し、どの会話かを見分けられるようにする。name は会話の題名か、パートナーの名前。"""
        if role == "partner" and name:
            return {"title": name, "who": name}
        place = f"{self.host}:{self.conversation}" if self.host else self.conversation
        return {"title": self.conversation, "who": f"{place} {name}".strip()}


def holder(found: Mapping[str, str] | None, asker: Owner, home: str) -> dict[str, object] | None:
    """会話に返す、対象の担当。操作先が返した持ち主から、会話の識別子（link）を除いて、読める形にする。home は、このホストの名前。"""
    if found is None:
        return None
    owner = Owner(*found["owner"].split("/"))
    return {"host": owner.host or home, "conversation_id": owner.conversation, "name": found["who"], "self": owner == asker}
