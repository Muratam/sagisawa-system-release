"""会話のコマンドが、つないだ別のホストの API を読む要求の中継。設定した相手のすべてと、双方向に使う。

送る側のランタイムが、接続元のプロセスから決めた会話と役割を添える。受ける側は、ホストの名前を認証済みの接続から決め、許した経路
（api/spec.py の READABLE）だけを、手元の会話と同じ制限で処理する。本人の権限にはならない。本人の操作は relay.py の Home。
"""
from math import inf
from typing import TYPE_CHECKING, cast

from .link import Frame
from .relay import Failed, Relay, Work, Call

if TYPE_CHECKING:
    from runtime.history import History


class Remote(Relay):
    name = "api"
    refusal = "{peer} は、別のホストからの読み取りを受け付けていません（{peer} の鷺沢システムの版を確かめてください）"

    def read(self, peer: str, target: str, instance: str, sender: "History | None", *, due: float = inf) -> Call:
        """sender は、ランタイムが確かめた呼び出し元。None は会話の外（本人の端末など）で、相手では会話と同じ制限になる。"""
        return self.begin(peer, "GET", due=due, target=target, instance=instance,
                          conversation=sender.id if sender else "", role=sender.role if sender else "")

    def _silent(self, call: Call) -> Failed:
        return Failed(504, f"{call.peer} が応答しません")

    def _read(self, peer: str, frame: Frame) -> Work | None:
        from runtime.api.base import Guest
        from runtime.api.routes import visited

        values = [frame.get(name) for name in ("method", "target", "instance", "conversation", "role")]
        if not all(isinstance(value, str) for value in values):
            return None
        method, target, instance, conversation, role = cast(list[str], values)
        guest = Guest(peer, conversation, role)  # 電文にホストの名前があっても使わない。
        return (lambda control: visited(control, method, target, instance, guest)) if guest.valid() else None
