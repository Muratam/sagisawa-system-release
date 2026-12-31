from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from .config import Environment, load
from .toml import beside, only, read
from .work import UNLIMITED, Limits

# HTTP から起動できる AI。増やすときは、利用者の設定からの隔離と権限を先に確かめる。
# 役割ごとの許可は AI によらず同じ。満たせない AI は許可を減らさず、接続の起動前に断る。
HTTP_PROVIDERS = ("claude", "codex", "agy")


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise OSError("登録名・path・description・guide は空でない文字列で指定してください")
    return value


@dataclass(frozen=True)
class Setup:
    """一度に読んだ一覧と上限。まとめて差し替え、片方だけ新しくしない。"""
    projects: tuple[dict[str, str], ...] = ()
    limits: Limits = UNLIMITED
    subprojects: frozenset[str] = frozenset()  # 統括以外の指示文から省く登録名。タスクが保存する各登録には含めない。


def _limits(entry: object) -> Limits:
    """同時に進める作業の上限。書かれていなければ制限しない。"""
    if entry is None:
        return UNLIMITED
    if not isinstance(entry, dict):
        raise OSError("limits はテーブルで指定してください")
    only(entry, ("workers",), "limits.")
    workers = entry.get("workers", UNLIMITED.workers)
    if type(workers) not in (int, float) or not workers >= 0:
        raise OSError("limits.workers は 0 以上の数で指定してください")
    return Limits(workers=workers)


def _projects(projects: object, folder: Path) -> tuple[dict[str, str], ...]:
    """会話と管理 API に公開する項目だけを取り出す。"""
    if not isinstance(projects, dict):
        raise OSError("projects・subprojects はテーブルで指定してください")

    result = list[dict[str, str]]()
    for name, entry in projects.items():
        if not isinstance(entry, dict):
            raise OSError("プロジェクトはテーブルで指定してください")
        only(entry, ("path", "description", "guide"))
        base = Path(beside(_text(entry.get("path")), folder))
        description = _text(entry.get("description"))
        guide = _text(entry.get("guide"))
        if not base.is_absolute() or not base.is_dir():
            raise OSError("プロジェクトの path は既存ディレクトリの絶対パスで指定してください")
        result.append(dict(name=_text(name), path=str(base), description=description, guide=str(base / guide)))
    return tuple(result)


class Source:
    """環境の設定ファイルと、登録のファイル。"""

    def __init__(self, place: Environment) -> None:
        self._place = place

    def load(self) -> Setup:
        """読めないか誤りがあれば OSError。起動時も読み直しも同じ検査をする。登録のファイルの指定がなければ、登録は 0 件。"""
        entry = load(self._place)
        saved = {} if entry.projects is None else read(entry.projects)
        folder = Path() if entry.projects is None else entry.projects.parent
        only(saved, ("projects", "subprojects"))
        main = _projects(saved.get("projects", {}), folder)
        sub = _projects(saved.get("subprojects", {}), folder)
        names = frozenset(p["name"] for p in sub)
        if any(p["name"] in names for p in main):
            raise OSError("projects と subprojects に同じ登録名は使えません")
        return Setup(main + sub, _limits(entry.limits), names)


def reason(error: OSError) -> str:
    """状態に出す理由。ファイルの中身や、登録に書かれた場所は含めない。"""
    return str(error) if error.errno is None else f"ファイルか登録した path を読めません（{error.strerror}）"


def hold(
    fresh: Setup, current: Setup, used: Iterable[dict[str, str]],
) -> Setup:
    """読んだ一覧のうち、使用中（used）の登録の削除と path の変更だけを見送る。

    guide は path を基準に決まるため、path と一緒に見送る。
    """
    result, now = {p["name"]: p for p in fresh.projects}, {p["name"]: p for p in current.projects}
    sub = set(fresh.subprojects)
    for name, pinned in {p["name"]: p for p in used}.items():
        kept, new = now.get(name, pinned), result.get(name)
        if new is None:
            result[name] = kept
            if name in current.subprojects:
                sub.add(name)
        elif new["path"] != pinned["path"]:
            result[name] = dict(new, path=pinned["path"], guide=kept["guide"])
    return replace(fresh, projects=tuple(result.values()), subprojects=frozenset(sub))
