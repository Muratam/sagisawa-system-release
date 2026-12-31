"""AI 接続の共通入口。CLI ごとの差は各実装に閉じ込める。"""
import inspect
from contextlib import suppress
from importlib import import_module
from pathlib import Path
from threading import Lock
from types import ModuleType

from mcps.shell import Recorder
from runtime import platform
from runtime.jobs import Background, Caller
from runtime.mcp import MCP
from runtime.sources import Fixed

from .base import Adaptor, Capabilities, Limit, Model, Options, Unsupported, keep_in

_CLASSES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}
PROVIDERS = tuple(_CLASSES)
_USUAL = "claude", "codex"  # 指定がないときに使う AI。使える先のものを選ぶ。
_loaded = dict[str, type[Adaptor]]()
_sources = dict[str, bytes]()  # 今の接続処理を読んだときの本文
_fixed = Fixed("runtime/adaptors/base.py", "runtime/mcp.py", "runtime/jobs.py", "mcps/shell/__init__.py", *platform.SOURCES)
_lock = Lock()


def _class(module: ModuleType, provider: str) -> type[Adaptor]:
    found = vars(module).get(_CLASSES[provider])
    if not isinstance(found, type) or not issubclass(found, Adaptor):
        raise TypeError(f"{provider} の接続処理がありません")
    if (inspect.isabstract(found) or not isinstance(getattr(found, "capabilities", None), Capabilities)
            or not isinstance(getattr(found, "default_model", None), str)):
        raise TypeError(f"{provider} の接続処理に不足があります")
    # start と同じ渡し方を受け取れることだけを、起動せずに確かめる。
    inspect.signature(found).bind(None, None, allowed=None, record=None, owner=None,
                                  caller=None, safe_mode=False, options=None)
    return found


def _path(provider: str) -> Path:
    return Path(__file__).with_name(provider) / "__init__.py"


def _get(provider: str) -> type[Adaptor]:
    if provider not in _CLASSES:
        raise ValueError("不明な AI です")
    with _lock:
        if provider not in _loaded:
            source = _path(provider).read_bytes()
            _loaded[provider] = _class(import_module(f"{__name__}.{provider}"), provider)
            _sources[provider] = source
        return _loaded[provider]


def preload(runtime: Path) -> None:
    """起動時の実装を持っておき、後のファイルの変更が再読込の前に混ざらないようにする。runtime は一時ファイルを置く場所。"""
    keep_in(runtime)
    for provider in _CLASSES:
        with suppress(Exception):  # 一つが壊れていても、ほかの AI は使える。
            _get(provider)


def capability(provider: str) -> Capabilities:
    return _get(provider).capabilities


def obstacle(provider: str) -> str:
    """この PC で使えない理由と直し方。なければ空。"""
    return _get(provider).obstacle()


def signed_out(provider: str) -> str:
    """未ログインと CLI が答えたときの直し方。なければ空。CLI を起動して調べる。"""
    return _get(provider).signed_out()


def usual() -> str:
    """最初の統括と、model を省いたパートナーに使う AI。どれも使えなければ、理由と直し方を Unsupported にする。"""
    reasons = list[str]()
    for provider in _USUAL:
        if not (why := obstacle(provider) or signed_out(provider)):
            return provider
        reasons.append(f"{_CLASSES[provider]}: {why}")
    raise Unsupported("\n".join(("使える AI がありません。Claude Code か Codex CLI の、どちらか一方を使えるようにしてください。", *reasons)))


def _usable(provider: str) -> type[Adaptor]:
    found = _get(provider)
    if why := found.obstacle():
        raise Unsupported(why)
    return found


def default_model(provider: str) -> str:
    """指定なしで新しく起動するときのモデル。"""
    return _get(provider).default_model


def offered(provider: str, models: list[Model]) -> tuple[list[Model], int | None]:
    """models のうち画面で選べるものを出す順に並べ、出す数と一緒に返す。"""
    found = _get(provider)
    return found.offered(models), found.shown


def implied(provider: str, model: str) -> str:
    """モデル名が決めているエフォート。なければ空。"""
    return _get(provider).implied(model)


def window(provider: str, model: str) -> int | None:
    """CLI が伝えない、表示用の文脈の上限。"""
    return _get(provider).window(model)


def capabilities() -> dict[str, Capabilities]:
    return {provider: capability(provider) for provider in _CLASSES}


def catalog(provider: str) -> list[Model]:
    """会話を作らず、AI に発言を送らずに、選べるモデルを読む。"""
    return _usable(provider).catalog()


def limits(provider: str) -> tuple[Limit, ...]:
    """会話を作らず、AI に発言を送らずに、利用枠を読む。"""
    return _usable(provider).limits()


def start(
    provider: str, mcp: MCP, cwd: Path, *, allowed: frozenset[str], record: Recorder | None = None,
    owner: Background | None = None, caller: Caller | None = None, safe_mode: bool = False,
    options: Options = Options(),
) -> Adaptor:
    """接続だけを行い、発言は送らない。options.session があれば以前の会話を続ける。"""
    return _usable(provider)(mcp, cwd, allowed=allowed, record=record, owner=owner,
                             caller=caller, safe_mode=safe_mode, options=options)


def reload() -> list[str]:
    """変わった実装をすべて読めたときだけ次の接続から切り替え、その AI を返す。接続中の会話は変えない。"""
    fresh = dict[str, tuple[type[Adaptor], bytes]]()
    for provider in _CLASSES:
        path = _path(provider)
        source = path.read_bytes()
        if source == _sources.get(provider):
            continue
        _fixed.check()
        # 接続中の会話が使うモジュールを書き換えず、別のモジュールとして読む。
        module = ModuleType(f"{__name__}.{provider}")
        module.__file__ = str(path)
        module.__package__ = module.__name__
        exec(compile(source, str(path), "exec"), vars(module))
        fresh[provider] = _class(module, provider), source
    with _lock:
        for provider, (found, source) in fresh.items():
            _loaded[provider], _sources[provider] = found, source
    return list(fresh)
