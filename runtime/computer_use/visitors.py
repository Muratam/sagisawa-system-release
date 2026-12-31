"""この PC の窓を使っている、別のホストの会話。ここで忘れた会話の担当と確認待ちは、操作プログラムが外す。"""
import json
from collections.abc import Callable
from contextlib import suppress
from threading import Lock
from time import monotonic

from runtime.chrome import Owner
from runtime.peers.relay import Failed

_AWAY = 120  # 会話が動いているかを確かめられないまま、担当を残す秒数。つなぎ直しの間隔の上限（peers/link.py の _RETRY）より長くする。
_WAIT = 3  # 相手の応答を待つ秒数

Read = Callable[[str, str, float], Callable[[], tuple[int, bytes]]]  # ホスト・経路・期限（monotonic）を渡して読み始める。送れなければ Failed。戻り値を呼ぶと、届くまで待つ。


class Visitors:
    def __init__(self, read: Read) -> None:
        self._read = read
        self._lock = Lock()
        self._seen = dict[Owner, float]()  # 会話 → 動いていると最後に分かった時刻

    def welcome(self, owner: Owner) -> None:
        """会話から要求が届いた。"""
        with self._lock:
            self._seen[owner] = monotonic()

    def present(self) -> list[Owner]:
        """今も使っている会話。相手のホストに確かめ、終わっていればすぐ、確かめられなければ _AWAY 秒で忘れる。"""
        with self._lock:
            owners = list(self._seen)
        due = monotonic() + _WAIT
        started = dict[str, Callable[[], tuple[int, bytes]]]()
        for host in {owner.host for owner in owners}:
            numbers = ",".join(sorted({owner.conversation for owner in owners if owner.host == host}))
            with suppress(Failed):
                started[host] = self._read(host, f"/api/v1/conversations?id={numbers}", due)
        for host, wait in started.items():
            with suppress(Failed):
                code, data = wait()
                if code == 200:
                    self._settle([owner for owner in owners if owner.host == host],
                                 {(each["id"], each["link"]) for each in json.loads(data) if each["running"]})
        with self._lock:
            self._seen = {owner: at for owner, at in self._seen.items() if monotonic() - at < _AWAY}
            return list(self._seen)

    def _settle(self, owners: list[Owner], running: set[tuple[str, str]]) -> None:
        with self._lock:
            for owner in owners:
                if (owner.conversation, owner.link) in running:
                    self._seen[owner] = monotonic()
                else:
                    del self._seen[owner]
