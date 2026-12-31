"""会話からのタスク操作。送り元の役割と担当を確かめ、作業条件・場所・段階を進める。"""
import os
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from . import platform
from .conversations.manager import AccessDenied, Conversations
from .history import History
from .jobs import Background, Job, background_owner
from .notices import ROLES
from .roles import check_place, check_ready, making, trees
from .tasks import Projects, Task
from .work import (Place, Stage, Work, WorkerEffort, advance, available, check, create_command,
                   remove_command, remove_tmp_command, resume, start)

_SUPERVISOR = frozenset({"supervisor"})
_WORKER = frozenset({"worker"})
_BOTH = _SUPERVISOR | _WORKER
_CALLERS = _BOTH | {"chat", "partner"}  # 名無しを作り、操作できる役割
# 操作できる役割。ワーカーは自分のタスク、統括は自分が担当するタスクだけ。
_ALLOWED = {
    **dict.fromkeys(("create", "complete", "receive", "return", "conditions", "start", "resume",
                     "cancel", "cleanup"), _SUPERVISOR),
    **dict.fromkeys(("progress", "report", "pullRequests"), _WORKER),
    **dict.fromkeys(("stage", "question"), _BOTH),
}

_LONG = 300  # 長く動いているコマンドを最初に知らせる秒数。以後は倍の時点ごとに知らせる。


def _charge(calls: Conversations, sender: History, task: Task) -> bool:
    """完了したタスクは交代で移らないため、後片付けは表の統括も受け持つ。"""
    return sender.role == "supervisor" and (sender.number == task.supervisor or (
        sender.number == calls._front and task.completed))


def authorize(calls: Conversations, sender: History, operation: str, number: str, supervisor: str = "") -> None:
    """会話からの操作に限る。supervisor は本文で名乗った担当で、送り元と違えば断る。"""
    if sender.role not in _ALLOWED[operation]:
        raise AccessDenied(f"{ROLES[sender.role]}はこの操作を使えません")
    if supervisor not in ("", sender.number):
        raise AccessDenied("送り元と異なる担当は指定できません")
    if not number:
        return
    task = calls.tasks.get(number)
    if sender.number != number and not _charge(calls, sender, task):
        raise AccessDenied("担当するタスクだけを操作できます")


def authorize_conversation(calls: Conversations, sender: History, operation: str, role: str, number: str) -> None:
    """会話の起動・再開・停止。再開できるのは、起動できる相手だけ。

    名無しには担当も所有者もない。_CALLERS の役割なら、誰が作った名無しにも発言や設定変更などができる。
    ほかの役割への操作は起動・再開・停止に限る。
    """
    if role == "anonymous" and sender.role in _CALLERS:
        return
    if operation in ("startConversation", "resumeConversation", "stopConversation"):
        if sender.role == "supervisor" and role == "supervisor":
            return
        if sender.role in _BOTH and role in ("worker", "reviewer"):
            task = calls.tasks.get(number)
            if _charge(calls, sender, task) or (role == "reviewer" and sender.number == number):
                if operation != "stopConversation" and role == "worker":
                    check_ready(calls, number)
                return
    raise AccessDenied(f"{ROLES[sender.role]}はこの操作を使えません")


def _run(calls: Conversations, sender: History, project: Path, command: str, description: str) -> None:
    """終わったら操作した会話に終了コードを知らせる。"""
    owner: Background = lambda: calls._notice(sender, description)
    token = background_owner.set(owner)
    try:
        calls._mcp.jobs.shell(command, description, project, background=True)
    finally:
        background_owner.reset(token)


def set_conditions(
    calls: Conversations, number: str, places: tuple[Place, ...], after: tuple[str, ...], branch: str,
    worker_effort: WorkerEffort = Work.worker_effort,
) -> None:
    def make(work: Work, works: dict[str, Work], projects: Projects) -> Work:
        changed = replace(work, places=places, after=after, branch=branch, worker_effort=worker_effort)
        check(number, changed, works, {p["name"]: Path(p["path"]) for p in projects})
        return changed

    calls.refresh()  # 足したばかりのプロジェクトも、会話を起動し直さずに指定できる。
    calls.tasks.arrange(number, make, lambda: calls.setup.projects)


def start_task(calls: Conversations, sender: History, number: str) -> None:
    """条件が整っていれば開始し、足りない作業場所を作る。断ったら、開始できるときに担当へ知らせる。

    作成に失敗した後は、同じ操作で残りだけを作り直す。
    """
    limits = calls.refresh().limits
    tasks = calls.tasks
    task = tasks.get(number)
    work, places = task.work, trees(calls, task)
    if work.stage == "waiting" and (found := [str(tree) for _, tree in places if os.path.lexists(tree)]):
        # 待っても解消しないため、開始待ちにはしない。
        raise ValueError(f"作業場所がすでにあります。中身を確かめてください: {'、'.join(found)}")
    missing = [(project, tree) for project, tree in places if not check_place(calls, number, project, tree)]
    if work.stage != "working":
        try:
            tasks.change(number, "task.started", lambda w, all: start(number, all, limits))
        except ValueError:
            if work.stage == "waiting":
                tasks.want(number, True)
            raise
    running = {job.command for job in calls._mcp.jobs.running()}
    for project, _ in missing:
        command = create_command(project, work.branch)
        if command not in running:
            _run(calls, sender, project, command, making(number))


def resume_task(calls: Conversations, number: str) -> None:
    limits = calls.refresh().limits
    try:
        calls.tasks.change(number, "task.resumed", lambda work, works: resume(number, works, limits))
    except ValueError:
        if calls.tasks.get(number).work.question:
            calls.tasks.want(number, True)
        raise


def set_stage(calls: Conversations, sender: History, number: str, stage: Stage) -> None:
    """完了と取りやめは、タスクの終了を同時に記録する別の操作で行う。"""
    if stage in ("done", "cancelled"):
        raise ValueError("完了と取りやめは専用の操作を使ってください")
    calls.tasks.change(number, "task.stage", lambda work, _: advance(work, stage, sender.role))


def _running(calls: Conversations, number: str) -> None:
    """動いている会話と、その会話が残したコマンドがあれば断る。"""
    with calls._lock:
        found = [c.history.id for c in calls._active
                 if c.role in ("worker", "reviewer") and c.number == number and c.running()]
        members = {h.id for h in calls._history.values()
                   if h.role in ("worker", "reviewer") and h.number == number}
    if found:
        raise ValueError(f"先に会話を止めてください: {'、'.join(found)}")
    if jobs := [f"#{job.number}" for job in calls._mcp.jobs.running() if job.origin in members]:
        raise ValueError(f"先にコマンドを止めてください: {'、'.join(jobs)}")


def cancel_task(calls: Conversations, number: str) -> None:
    """作業場所と未マージの変更は消さずに残す。"""
    _running(calls, number)
    calls.tasks.cancel(number)


def _used(tree: Path, jobs: list[Job]) -> bool:
    return any(job.cwd.resolve().is_relative_to(tree.resolve()) for job in jobs) or platform.occupied(tree)


def _tmp(calls: Conversations, number: str) -> list[Path]:
    """タスクのワーカーとレビュワーが共有した作業場所。"""
    place = calls.places.room("worker", number)
    if os.path.lexists(place) and (place.resolve() != place or not place.is_dir()):
        raise ValueError(f"一時ファイルの場所がリンクなどに置き換わっています。中身を確かめてください: {place}")
    return [place] if place.is_dir() else []


def clean(calls: Conversations, sender: History, number: str, discard_ignored: bool) -> None:
    """終わったタスクの作業場所を片付ける。使用中なら断り、未保存や未マージの成果は残す。

    tmp/T<番号>/ は中身ごと消す。workspaces/tasks/T<番号>/ は空のときだけ消し、会話の記録は残す。
    """
    task = calls.tasks.get(number)
    if not task.completed:
        raise ValueError("完了か取りやめの後に片付けてください")
    _running(calls, number)
    places = trees(calls, task)
    found = [(project, tree) for project, tree in places if check_place(calls, number, project, tree)]
    for other in calls.tasks.snapshot():
        if (other.number != number and not other.completed and other.work.branch == task.work.branch
                and set(places) & set(trees(calls, other))):
            raise ValueError(f"{other.number} が同じ作業場所を使います")
    jobs = calls._mcp.jobs.running()
    tmp = _tmp(calls, number)
    if used := [str(place) for place in [*(tree for _, tree in found), *tmp] if _used(place, jobs)]:
        raise ValueError(f"使用中の作業場所です: {'、'.join(used)}")
    for project, _ in found:
        _run(calls, sender, project, remove_command(project, task.work.branch, discard_ignored=discard_ignored),
             f"{number} の作業場所を片付け")
    for place in tmp:
        _run(calls, sender, calls.places.runtime, remove_tmp_command(place), f"{number} の一時ファイルを片付け")
    with suppress(OSError):
        calls.places.kept("worker", number).rmdir()


def wake(calls: Conversations) -> None:
    """断った開始や再開ができるようになったら、担当に一度だけ知らせる。自動では始めない。"""
    waiting = [t for t in calls.tasks.snapshot() if t.wanted and not t.completed]
    if not waiting and not calls.failure:
        return
    limits = calls.refresh().limits  # 上限を上げた後や、壊れたファイルを直した後に、操作がなくても気付く。
    if not waiting:
        return
    works = calls.tasks.works()
    for task in waiting:
        if not available(task.number, works, limits):
            continue
        try:
            with calls._lock:
                target = calls._supervisor(task.supervisor, http=task.request_http)
                target.submit("", notification=True, metadata={
                    "kind": "available", "task": task.number, "action": "start" if task.work.stage == "waiting" else "resume"})
        except RuntimeError:
            continue  # 担当が動いていない。待ちの記録は残し、ほかのタスクを知らせる。
        calls.tasks.want(task.number, False)
        return  # 知らせただけでは枠が埋まらないため、一度に一つだけ知らせる。


def watch(calls: Conversations, told: dict[int, int]) -> None:
    """ワーカーとレビュワーのコマンドが長く動き続けていたら、担当の統括に知らせる。止めるかは統括に任せる。

    told は、ジョブごとの知らせた時点の数。コマンドはランタイムより長く動かないため、保存しない。
    担当が返答中か動いていなければ、待ち列に入れずに次の呼び出しで確かめ直す。待つ間に終わったコマンドは知らせず、
    担当が替われば後任に、過ぎた時点が増えていれば最新の分だけを知らせる。
    """
    for job, seconds in calls._mcp.jobs.elapsed():
        reached = int(seconds // _LONG).bit_length()  # 1・2・4・8 倍…のうち、過ぎた数
        if job.origin is None or reached <= told.get(job.number, 0):
            continue
        origin = calls.history(job.origin)
        if origin.role not in ("worker", "reviewer") or (task := calls.tasks.get(origin.number)).completed:
            continue
        with calls._lock, suppress(RuntimeError):  # 担当が動いていない。
            target = calls._supervisor(task.supervisor, http=origin.http)
            if target.history.pending():
                continue
            # コマンドの本文・説明・出力は秘密を含み得るため載せない。
            target.submit("", notification=True, metadata={
                "kind": "long_job", "job": job.number, "conversation": origin.id, "minutes": int(seconds // 60)})
            told[job.number] = reached
