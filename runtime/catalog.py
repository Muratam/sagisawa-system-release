from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from time import monotonic

from . import adaptors
from .adaptors.base import EFFORTS, Model, fit
from .checks import Checks
from .events import Events
from .steps import now

# 控えをそのまま使う期間。過ぎても控えは返し、次に頼まれたときに読み直す。
_FRESH = timedelta(days=1)
# 読み直しを明示されても、終えた直後の結果をそのまま使う秒数。
_REUSE = 10


class Catalog(Checks):
    """AI ごとの、最後に読めたモデルの候補。会話で読めたものも控え、再起動後も使う。"""

    def __init__(self, events: Events, effort: str, read: Callable[[str], list[Model]] = adaptors.catalog) -> None:
        """effort は、新しいチャットの既定のエフォート。"""
        super().__init__()
        self._effort = effort
        self._events = events
        self._query = read
        self._saved = {saved["provider"]: saved for saved in events.load("models")}
        self._tried = dict[str, tuple[bool, float]]()  # 起動後の最後の照会の成否と、経過を測る時計

    def _detail(self, provider: str) -> dict[str, object]:
        saved = self._saved.get(provider, {})
        return dict(provider=provider, models=saved.get("models"), selection=self._choices(provider, self._known(provider)),
                    fetched_at=saved.get("fetched_at"),
                    checking=provider in self._threads, failed=not self._tried.get(provider, (True, 0))[0])

    def listing(self) -> list[dict[str, object]]:
        with self._lock:
            return [self._detail(provider) for provider in adaptors.PROVIDERS]

    def _known(self, provider: str) -> list[Model]:
        return [Model(**{**model, "efforts": tuple(model["efforts"])})
                for model in self._saved.get(provider, {}).get("models", [])]

    def models(self, provider: str) -> list[Model] | None:
        """控えた候補。なければ照会を始め、終わるまで None、読めなければ空にする。"""
        with self._lock:
            found = self._known(provider)
        return found or (None if self.check(provider)["checking"] else [])

    def read(self, provider: str, *, refresh: bool = False) -> list[Model]:
        """今の候補。控えが無いか古ければ読み直し、終わるまで戻らないので、操作ループの外で呼ぶ。読めなければ前の控え。"""
        self.check(provider, refresh=refresh)
        with self._lock:
            thread = self._threads.get(provider)
        if thread:
            thread.join()
        with self._lock:
            return self._known(provider)

    def fit(self, provider: str, model: str, effort: str) -> str:
        """最後に読めた候補で model が effort を選べなければ、選べる近い値にする。候補に見つからなければ変えない。"""
        with self._lock:
            found = next((m for m in self._known(provider) if model in (m.id, m.resolved)), None)
        return fit(found.efforts, effort) if found else effort

    def choices(self, provider: str, models: list[Model] | None, model: str, effort: str) -> dict[str, object]:
        """会話の設定を変える画面に出す候補。models は会話で読めた候補で、なければ控えを使う。model が空なら今のモデルは不明。"""
        with self._lock:
            return self._choices(provider, models or self._known(provider), model, effort)

    def _choices(self, provider: str, models: list[Model], model: str | None = None, effort: str = "") -> dict[str, object]:
        """画面に出す候補と、開いたときに選ぶ値。model と effort は会話の今の設定で、None なら新しいチャットの既定を選ぶ。

        絞るのは表示だけで、ここにないモデルも起動・再開・変更に使える。今のモデルと既定のモデルは、数に含めて必ず残す。
        各モデルの default は、選んでいたエフォートがそのモデルにないときに選ぶ値。
        """
        found, limit = adaptors.offered(provider, models)
        names = {m.id: m.resolved or m.id for m in models}
        usual = adaptors.default_model(provider)
        usual = names.get(usual, usual)
        if model is None:
            if not found:
                model, effort = usual, self._effort  # まだ候補を読めていない。使えないとは限らないので既定を出す。
            else:  # 使えないと分かった既定は選ばない。
                first = next((m for m in found if m.id == usual), found[0])
                model, effort = first.id, fit(first.efforts, self._effort)
        elif tail := adaptors.implied(provider, model):
            model, effort = model.removesuffix(f"-{tail}"), effort or tail
        model = names.get(model, model)
        if model and all(m.id != model for m in found):
            # 画面に出さないモデルか、候補から消えたモデルを使っている会話
            hidden = next((m for m in models if model in (m.id, m.resolved)), None)
            found.append(replace(hidden, id=model) if hidden else Model(model, model, (effort,) if effort else ()))
        if limit is not None:
            kept = {m.id for m in found} & {usual, model}
            kept.update([m.id for m in found if m.id not in kept][:limit - len(kept)])
            found = [m for m in found if m.id in kept]
        rows = []
        for m in found:
            special = effort if m.id == model and effort not in EFFORTS else ""  # ultra など。使っている会話にだけ出す。
            rows.append({**asdict(m), "efforts": [e for e in (*EFFORTS, special) if e in m.efforts],
                         "default": fit(m.efforts, self._effort)})
        return dict(models=rows, model=model, effort=effort)

    def _enough(self, provider: str, refresh: bool) -> bool:
        """照会せずに、今の控えを使うか。失敗した後も、読み直しを明示されるまで繰り返さない。"""
        tried = self._tried.get(provider)
        wait = _REUSE if refresh else _FRESH.total_seconds()
        if tried and monotonic() - tried[1] < wait:
            return True
        saved = self._saved.get(provider)
        return bool(not refresh and saved
                    and datetime.now(timezone.utc) - datetime.fromisoformat(saved["fetched_at"]) < _FRESH)

    def check(self, provider: str, *, refresh: bool = False) -> dict[str, object]:
        """控えが無いか古いときだけ照会を始めて、待たずに戻る。照会中なら重ねて始めない。"""
        with self._lock:
            if provider not in self._threads and not self._enough(provider, refresh):
                self._begin(provider, self._run)
            return self._detail(provider)

    def _keep(self, provider: str, models: list[Model]) -> None:
        saved = dict[str, object](provider=provider, models=[{**asdict(m), "efforts": list(m.efforts)} for m in models],
                                  fetched_at=now())
        with self._events.settle():
            self._events.put("models", provider, saved)
        self._saved[provider] = saved

    def keep(self, provider: str, models: list[Model]) -> None:
        """会話で読めた候補を控える。読めなければ前の控えを残す。"""
        if models:
            with self._lock:
                self._keep(provider, models)
                self._tried.pop(provider, None)

    def _run(self, provider: str) -> None:
        try:
            models = self._query(provider)
        except Exception:
            models = []  # CLI の文面は秘密を含み得るため、理由も残さない。
        with self._lock:
            if models:
                self._keep(provider, models)
            self._tried[provider] = bool(models), monotonic()
            del self._threads[provider]
