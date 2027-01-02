"""画面（webui/）のビルド。使える成果物は、Web 画面なら env/webui/web/、Chrome 拡張なら拡張の中の dist/ に置き、ビルドが成功したときだけ切り替える。

Node.js は install が入れたもの、npm の依存は package-lock.json のとおりのものを使う。ソースは写してからビルドするので、途中の編集は混ざらない。
"""
import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from shutil import copy, copytree, ignore_patterns, rmtree
from tempfile import TemporaryDirectory
from typing import Literal

from runtime import platform, tools
from runtime.tools import ENV

from . import env
from .common import CODE, Fail, move, run, swap, tail, wait, write

Kind = Literal["web", "chrome"]
PLACE = ENV / "webui"
_DEPENDENCIES = PLACE / "dependencies"  # 依存の版 → node_modules
_RETIRED = PLACE / "retired.json"  # web/assets/ の名前 → 今の版から外れた時刻。今の版のものは 0
_KEEP = 7 * 24 * 60 * 60  # 前の版の画面を開いたままでも、その assets/ を読める秒数
_OUTPUT = {"web": "webui/dist/web", "chrome": "runtime/chrome/extension/dist"}  # ビルドが出す場所
# 使える成果物の場所。Chrome は拡張のフォルダの外を読めないので、拡張の画面はその中に置く。
_USED = {"web": PLACE / "web", "chrome": CODE / _OUTPUT["chrome"]}
_ENTRY = {"web": "index.html", "chrome": "popup.js"}
_SOURCES = "webui", "runtime/chrome/extension"
# ユーザーの設定で、取得先やビルドの結果が変わらないようにする。
_FOREIGN = "NODE_", "NPM_"


@dataclass(frozen=True)
class Built:
    place: Path | None  # 使える成果物。失敗しても、前回成功した分があればそれ
    failure: str  # 失敗の理由。成功なら空


def locate(kind: Kind) -> Path | None:
    """使える成果物のフォルダ。まだなければ None。"""
    return _USED[kind] if (_USED[kind] / _ENTRY[kind]).is_file() else None


def build(kind: Kind) -> Built:
    """今のソースからビルドして切り替える。ほかのビルドの間は待つ。失敗したら、成果物も依存も前のまま。"""
    try:
        with _stage() as stage:
            _npm(["run", f"build:{kind}"], stage / "webui", "画面をビルドできません")
            fresh = stage / _OUTPUT[kind]
            if kind == "web":
                _publish(fresh, _USED[kind])
            else:
                swap(fresh, _USED[kind])
    except (Fail, OSError) as error:
        return Built(locate(kind), str(error))
    return Built(_USED[kind], "")


def verify() -> None:
    """型検査・lint・両方のビルド。成果物は切り替えない。"""
    with _stage() as stage:
        _npm(["run", "check"], stage / "webui", "画面の検査に失敗しました")


def _publish(fresh: Path, place: Path) -> None:
    """assets/ をそろえてから、固定名の入口を 1 つずつ置き換える。入口はそれぞれ自分の版の assets/ だけを読むので、途中でも動く。"""
    assets, now = place / "assets", time.time()
    assets.mkdir(parents=True, exist_ok=True)
    try:
        before = {str(name): float(at) for name, at in json.loads(_RETIRED.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, AttributeError, TypeError):
        before = {}
    names = {path.name for path in (fresh / "assets").iterdir()}
    for name in names:
        write(assets / name, (fresh / "assets" / name).read_bytes())
    found = {path.name: 0 if path.name in names else before.get(path.name) or now for path in assets.iterdir()}
    write(_RETIRED, json.dumps(found, indent=1).encode())
    for path in sorted(fresh.glob("*.*"), key=lambda path: path.name == _ENTRY["web"]):
        write(place / path.name, path.read_bytes())
    for name, at in found.items():
        if at and at < now - _KEEP:
            (assets / name).unlink(missing_ok=True)


@contextmanager
def _stage() -> Iterator[Path]:
    """依存をそろえ、ソースを写したフォルダ。中の配置はリポジトリと同じ。終わると消える。"""
    if not env.owned():
        raise Fail("worktree 内や env がリンクの環境では、配信する画面を切り替えられません。開発用のビルドは webui/ で npm run build:web または npm run build:chrome を実行してください")
    PLACE.mkdir(parents=True, exist_ok=True)
    with _alone():
        _tidy()
        place = _supply()
        # node_modules は、ソースより上のフォルダにあれば見つかる。
        with TemporaryDirectory(prefix="new-", dir=place, ignore_cleanup_errors=True) as work:
            for source in _SOURCES:
                copytree(CODE / source, Path(work, source), ignore=ignore_patterns("node_modules", "dist"))
            yield Path(work)
        for old in _DEPENDENCIES.iterdir():  # 失敗したときは、前のソースに戻せばすぐ使えるように残す。
            if old != place:
                rmtree(old, ignore_errors=True)


@contextmanager
def _alone() -> Iterator[None]:
    held = list[int]()

    def hold() -> bool:
        try:
            held.append(platform.hold(PLACE))
        except BlockingIOError:
            return False
        return True

    if not wait(hold, 900):
        raise Fail("別のコマンドが画面をビルドしています。終わってから、もう一度実行してください")
    try:
        yield
    finally:
        os.close(held[0])


def _tidy() -> None:
    """途中で止まったビルドの残りを消す。"""
    for place in (*PLACE.glob("new-*"), *_DEPENDENCIES.glob("*/new-*")):
        rmtree(place, ignore_errors=True)


def _supply() -> Path:
    """今の一覧のとおりの依存。なければ取得する。"""
    listed = [CODE / "webui" / name for name in ("package.json", "package-lock.json")]
    version = sha256("\0".join([tools.installed().get("node", {}).get("version", ""), *(path.read_text(encoding="utf-8") for path in listed)]).encode()).hexdigest()[:16]
    place = _DEPENDENCIES / version
    if place.exists():
        return place
    _DEPENDENCIES.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="new-", dir=PLACE, ignore_cleanup_errors=True) as work:
        fresh = Path(work, "fresh")
        fresh.mkdir()
        for path in listed:
            copy(path, fresh)
        _npm(["ci", "--ignore-scripts", "--no-audit", "--no-fund"], fresh, "画面のビルドに必要な npm パッケージを取得できませんでした")
        move(fresh, place)
    return place


def _npm(args: list[str], place: Path, failure: str) -> None:
    node = tools.program("node")
    # 配布物の中の npm の場所は、OS で違う。
    [npm] = [path for path in (node.parent / "node_modules", node.parents[1] / "lib/node_modules") if path.is_dir()]
    with TemporaryDirectory(prefix="new-", dir=PLACE, ignore_cleanup_errors=True) as work:
        found = {key: value for key, value in os.environ.items() if not key.upper().startswith(_FOREIGN)}
        found |= {"PATH": os.pathsep.join([str(node.parent), found["PATH"]]), "NO_COLOR": "1", "npm_config_cache": str(Path(work, "cache")),
                  "npm_config_userconfig": str(Path(work, "user")), "npm_config_globalconfig": str(Path(work, "global")), "npm_config_update_notifier": "false"}
        code, output = run([str(node), str(npm / "npm/bin/npm-cli.js"), *args], timeout=600, env=found, cwd=place)
    if code:
        raise Fail(f"{failure}\n{tail(output, 20)}")
