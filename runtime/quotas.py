from collections.abc import Callable
from dataclasses import asdict, dataclass
from time import monotonic

from . import adaptors
from .adaptors.base import Limit
from .checks import Checks
from .steps import now

# 前の取得の開始から、控えをそのまま使う秒数。5 分ごとの要求が少し早く届いても取り直せるよう、5 分より短くする。
_FRESH = 290
# 取り直しを明示されても、終えた直後の結果をそのまま使う秒数。
_REUSE = 30


@dataclass
class _Reading:
    limits: tuple[Limit, ...] | None = None  # 最後に読めた枠
    fetched_at: str | None = None
    started_at: str | None = None  # 最後の取得を始めた時刻。失敗した取得と取得中も含む
    failed: bool = False
    begun: float = float("-inf")  # 経過を測る時計での、最後の取得の開始と終了
    ended: float = float("-inf")


class Quotas(Checks):
    """AI ごとの、最後に読めた利用枠。時刻で変わるため保存せず、頼まれたときだけ読む。"""

    def __init__(self, read: Callable[[str], tuple[Limit, ...]] = adaptors.limits) -> None:
        super().__init__()
        self._read = read
        self._last = {provider: _Reading() for provider in adaptors.PROVIDERS}

    def _detail(self, provider: str) -> dict[str, object]:
        last = self._last[provider]
        return dict(provider=provider, limits=None if last.limits is None else [asdict(x) for x in last.limits],
                    started_at=last.started_at, fetched_at=last.fetched_at,
                    checking=provider in self._threads, failed=last.failed)

    def listing(self) -> list[dict[str, object]]:
        with self._lock:
            return [self._detail(provider) for provider in self._last]

    def check(self, provider: str, *, refresh: bool = False) -> dict[str, object]:
        """控えが無いか古いときだけ照会を始めて、待たずに戻る。失敗した後も同じ間を空け、照会中なら重ねて始めない。"""
        with self._lock:
            last, at = self._last[provider], monotonic()
            due = at - last.ended >= _REUSE if refresh else at - last.begun >= _FRESH
            if provider not in self._threads and due:
                last.begun, last.started_at = at, now()
                self._begin(provider, self._run)
            return self._detail(provider)

    def _run(self, provider: str) -> None:
        try:
            limits = self._read(provider)
        except Exception:
            limits = ()  # CLI の文面は秘密を含み得るため、理由も残さない。
        with self._lock:
            last = self._last[provider]
            if limits:
                last.limits, last.fetched_at = limits, now()
            last.failed, last.ended = not limits, monotonic()
            del self._threads[provider]
