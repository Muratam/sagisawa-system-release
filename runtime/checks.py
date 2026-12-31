from collections.abc import Callable
from threading import Lock, Thread
from uuid import uuid4

from .adaptors.base import stop_queries


class Checks:
    """操作ループの外で AI の CLI へ照会する処理。会話を作らない照会は、頼まれたときだけ動かし、同じ AI には重ねない。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._threads = dict[str, Thread]()

    def _begin(self, provider: str, run: Callable[[str], None]) -> None:
        """ロックを取り、照会中でないことを確かめてから呼ぶ。run は終わりにロックを取り、_threads から外す。"""
        thread = Thread(target=run, args=(provider,), daemon=True)
        thread.start()
        self._threads[provider] = thread

    def start(self, work: Callable[[], None]) -> None:
        """会話の途中で始める照会を動かす。頼まれた照会とは別に数え、close では同じように終わるまで待つ。"""
        def run(key: str) -> None:
            try:
                work()
            finally:
                with self._lock:
                    del self._threads[key]

        with self._lock:
            self._begin(uuid4().hex, run)

    def close(self) -> None:
        """照会中の CLI を残さずに終える。"""
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            while thread.is_alive():
                stop_queries()
                thread.join(0.1)
