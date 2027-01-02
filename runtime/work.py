"""タスクに付ける作業条件・場所・段階。保存と排他は Tasks、コマンドの実行はシェルに任せる。"""
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from math import inf
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from . import platform

Stage = Literal["waiting", "working", "reviewing", "merging", "delivering", "done", "cancelled"]
Target = Literal["user", "supervisor"]
WorkerEffort = Literal["medium", "high"]

_MERGED = ("delivering", "done")
# 開始だけは条件を確かめる start で行う。
_MOVES = dict[str, set[tuple[Stage, Stage]]](
    worker={("working", "reviewing"), ("reviewing", "working"), ("reviewing", "merging")},
    supervisor={("merging", "working"), ("merging", "delivering"), ("delivering", "done"),
                ("waiting", "done"), ("working", "done"),
                ("waiting", "cancelled"), ("working", "cancelled"),
                ("reviewing", "cancelled"), ("merging", "cancelled")},
)


@dataclass(frozen=True)
class Place:
    """paths は変更予定の範囲を伝える、登録プロジェクト内の相対パス。空なら全体を指す。"""
    project: str
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Work:
    places: tuple[Place, ...] = ()
    after: tuple[str, ...] = ()
    branch: str = ""
    stage: Stage = "waiting"
    question: str = ""  # 判断・承認を待つ内容。解決したら resume で空に戻す。
    pull_requests: tuple[str, ...] = ()
    # 質問を待つ相手。user はユーザー、supervisor は今の担当。None は不明で、推測しない。
    question_target: Target | None = None
    # 新しく起動するワーカーの思考量。既定値はここだけに置く。項目のない記録もこの値で読む。
    worker_effort: WorkerEffort = "medium"

    @classmethod
    def restore(cls, saved: dict[str, Any]) -> "Work":
        places = tuple(Place(p["project"], tuple(p["paths"])) for p in saved.pop("places"))
        after, requests = tuple(saved.pop("after")), tuple(saved.pop("pull_requests"))
        return cls(**saved, places=places, after=after, pull_requests=requests)


@dataclass(frozen=True)
class Limits:
    """ホストが決める上限。書かれていなければ制限しない。"""
    workers: float = inf


UNLIMITED = Limits()


def check(number: str, work: Work, works: Mapping[str, Work], projects: Mapping[str, Path]) -> None:
    """作業条件を登録・変更する前に確かめる。works は変更前の全タスク。"""
    if work.branch and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", work.branch)
                        or ".." in work.branch or work.branch.endswith((".", ".lock"))):
        raise ValueError("ブランチ名は英数字と . _ - で指定してください")
    names = [place.project for place in work.places]
    if len(set(names)) != len(names) or not set(names) <= projects.keys():
        raise ValueError("場所は登録プロジェクトごとに一つ指定してください")
    if names and not work.branch:
        raise ValueError("ブランチ名が必要です")
    for path in (PurePosixPath(p) for place in work.places for p in place.paths):
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError("場所はプロジェクト内の相対パスで指定してください")

    pending, seen = list(work.after), set[str]()
    while pending:
        previous = pending.pop()
        if previous == number:
            raise ValueError("タスクの依存が循環しています")
        if previous not in works:
            raise ValueError(f"{previous} はありません")
        if previous not in seen:
            seen.add(previous)
            pending += works[previous].after

    current = works.get(number, Work())
    if work.stage != current.stage:
        raise ValueError("段階は start か advance で変更してください")
    if current.stage != "waiting":
        # 作成済みの作業場所を見失わないようにする。
        if work.branch != current.branch or not {p.project for p in current.places} <= set(names):
            raise ValueError("開始後はブランチの変更やプロジェクトの除外はできません")
    for other, used in works.items():
        # 作業場所はブランチ名で決まるため、共有させない。
        if (other != number and used.stage not in ("done", "cancelled") and used.branch == work.branch
                and set(names) & {p.project for p in used.places}):
            raise ValueError(f"{other} が同じプロジェクトとブランチを使っています")


def _busy(works: Mapping[str, Work], limits: Limits) -> list[str]:
    active = sum(w.stage in ("working", "reviewing") and not w.question for w in works.values())
    return [f"同時実行数の上限（{limits.workers}）"] if active >= limits.workers else []


def blockers(number: str, works: Mapping[str, Work], limits: Limits) -> list[str]:
    """待機中のタスクを開始できない理由を返す。空なら開始できる。"""
    work = works[number]
    reasons = [f"{n} は取りやめ（依存の見直しが必要）" if works[n].stage == "cancelled" else f"{n} のマージ待ち"
               for n in work.after if works[n].stage not in _MERGED]
    if work.question:
        reasons.append("判断・承認待ち")
    return reasons + _busy(works, limits)


def available(number: str, works: Mapping[str, Work], limits: Limits) -> bool:
    """待機中なら開始、判断待ちなら再開ができるか。"""
    return not (blockers(number, works, limits) if works[number].stage == "waiting"
                else _busy(works, limits))


def start(number: str, works: Mapping[str, Work], limits: Limits) -> Work:
    if works[number].stage != "waiting":
        raise ValueError("待機中のタスクではありません")
    if reasons := blockers(number, works, limits):
        raise ValueError("・".join(reasons))
    return replace(works[number], stage="working")


def resume(number: str, works: Mapping[str, Work], limits: Limits) -> Work:
    """判断が出たタスクを再開する。待つ間は同時実行数に数えないため、作業中なら空きを確かめる。"""
    work = works[number]
    if not work.question:
        raise ValueError("判断・承認待ちではありません")
    if work.stage in ("working", "reviewing") and (reasons := _busy(works, limits)):
        raise ValueError("・".join(reasons))
    return replace(work, question="", question_target=None)


def advance(work: Work, stage: Stage, role: str) -> Work:
    """ワーカーは PR とレビュー、統括はマージ・配信・完了・取りやめを進める。"""
    if (work.stage, stage) not in _MOVES.get(role, set()):
        raise ValueError(f"{role} は {work.stage} から {stage} に進められません")
    if stage == "cancelled":
        return replace(work, stage=stage, question="", question_target=None)
    if work.question:
        raise ValueError("判断・承認待ちです")
    if stage == "done" and work.stage != "delivering" and work.pull_requests:
        raise ValueError("PR があるタスクはマージ後に完了にするか、取りやめてください")
    if stage == "reviewing" and not work.pull_requests:
        raise ValueError("レビューの前に PR を登録してください")
    return replace(work, stage=stage)


def worktree(project: Path, branch: str) -> Path:
    return project / ".claude/worktrees" / branch


def create_command(project: Path, branch: str) -> str:
    """最新の既定枝から作業場所を作るコマンド。cwd はプロジェクト。同名の枝や場所があれば失敗する。"""
    return platform.create_command(worktree(project, branch), branch)


def remove_command(project: Path, branch: str, *, discard_ignored: bool = False) -> str:
    """マージ済みの作業場所と枝を消すコマンド。cwd はプロジェクト。

    未保存の変更や未マージのコミットがあれば残す。Git が無視するファイルにも成果があり得るため、
    一覧を出して止まる。中身を確かめた後だけ discard_ignored を指定する。
    """
    return platform.remove_command(worktree(project, branch), branch, discard_ignored=discard_ignored)


def remove_tmp_command(place: Path) -> str:
    """終わったタスクの一時ファイルを消すコマンド。リンクはたどらず、中身の名前も出さない。"""
    return platform.remove_tmp_command(place)
