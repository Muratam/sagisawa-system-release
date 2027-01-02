"""この PC の窓を使っている、別のホストの会話。"""
import json
from collections.abc import Callable
from contextlib import suppress
from threading import Lock
from time import monotonic

from runtime.owners import Owner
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

    def look(self) -> tuple[list[Owner], list[Owner]]:
        """今も使っている会話と、終わったと分かっていない会話。前の方からは、相手のホストに _AWAY 秒の間確かめられなければ除く。後の方の確認待ちには、つながり直した後で答えられる。"""
        with self._lock:
            owners = list(self._seen)
        due = monotonic() + _WAIT
        started = dict[str, Callable[[], tuple[int, bytes]]]()
        for host in {owner.host for owner in owners}:
            numbers = ",".join(sorted({owner.conversation for owner in owners if owner.host == host}))
            with suppress(Failed):
                started[host] = self._read(host, f"/api/v1/conversations?ids={numbers}", due)
        for host, wait in started.items():
            with suppress(Failed):
                code, data = wait()
                if code == 200:
                    self._settle([owner for owner in owners if owner.host == host],
                                 {(each["id"], each["link"]) for each in json.loads(data)["items"] if each["running"]})
        with self._lock:
            return [owner for owner, at in self._seen.items() if monotonic() - at < _AWAY], list(self._seen)

    def _settle(self, owners: list[Owner], running: set[tuple[str, str]]) -> None:
        with self._lock:
            for owner in owners:
                if (owner.conversation, owner.link) in running:
                    self._seen[owner] = monotonic()
                else:
                    del self._seen[owner]
