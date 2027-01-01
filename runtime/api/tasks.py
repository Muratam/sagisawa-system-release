from dataclasses import asdict, replace
from typing import Any, cast

from runtime import Control, operations
from runtime.conversations.manager import Conversations
from runtime.history import History
from runtime.roles import requested, return_result
from runtime.shape import rename
from runtime.tasks import Report, Task
from runtime.work import Place, Stage, Target, Work, WorkerEffort
from .base import Error, Guest, Sender
from .spec import LOCAL


def summary(task: Task) -> dict[str, object]:
    progress = task.progress
    return {
        "id": task.number, "supervisor_id": task.supervisor,
        "completed": task.completed, "reported": task.report is not None,
        "delivered": task.delivered, "stage": task.work.stage,
        "progress": {"current": progress.current, "total": progress.total} if progress else None,
    }


def _report(report: Report) -> dict[str, object]:
    return {"supervisor_id": report.supervisor,
            "text": report.text, "round": report.round}


def task_detail(task: Task) -> dict[str, object]:
    # 入力元はランタイム内の配信判定専用。入れ子も公開項目だけを選ぶ。
    progress, report = task.progress, task.report
    return {
        "id": task.number, "supervisor_id": task.supervisor, "request": task.request,
        "completed": task.completed, "delivered": task.delivered,
        "progress": {"current": progress.current, "total": progress.total,
                     "description": progress.description} if progress else None,
        "report": _report(report) if report else None,
        "receiver_id": task.receiver or None, "reopened": task.reopened,
        "past": [{"report": _report(p.report), "delivered": p.delivered, "receiver_id": p.receiver or None}
                 for p in task.past],
        "chat_id": task.chat or None, "returned": task.returned, "return_unneeded": task.return_unneeded,
        "work": rename(asdict(task.work), {"after": "after_task_ids"}), "wanted": task.wanted,
        "short": task.short or None,
    }


def _return(calls: Conversations, number: str) -> None:
    try:
        return_result(calls, number)
    except RuntimeError:
        pass  # チャットの終了など。未返送のまま残し、return で送り直す。


def _work(
    control: Control, operation: str, number: str, body: dict[str, object], sender: History,
) -> None:
    calls = control.conversations
    tasks = calls.tasks
    if operation == "conditions":
        places = tuple(Place(p["project"], tuple(p["paths"])) for p in cast(list[dict[str, Any]], body["places"]))
        operations.set_conditions(calls, number, places, tuple(cast(list[str], body["after_task_ids"])),
                                  cast(str, body["branch"]),
                                  cast(WorkerEffort, body.get("worker_effort", Work.worker_effort)))
    elif operation == "stage":
        operations.set_stage(calls, sender, number, cast(Stage, body["stage"]))
    elif operation == "pullRequests":
        requests = tuple(cast(list[str], body["pull_requests"]))
        tasks.change(number, "task.pull_requests", lambda work, _: replace(work, pull_requests=requests))
    elif operation == "question":
        text, target = cast(str, body["question"]), cast(Target | None, body.get("question_target"))
        tasks.change(number, "task.question",
                     lambda work, _: replace(work, question=text, question_target=target))
    elif operation == "receive":
        tasks.receive(number, sender.number, cast(int, body["round"]), http=sender.http)
    elif operation == "return":
        if body.get("return_unneeded") is True:
            tasks.waive_return(number)
        else:
            _return(calls, number)
    elif operation in ("complete", "cancel"):
        if operation == "complete":
            tasks.complete(number, sender.number)
        else:
            operations.cancel_task(calls, number)
        if tasks.get(number).chat:
            _return(calls, number)
    else:
        try:
            if operation == "start":
                operations.start_task(calls, sender, number)
            elif operation == "resume":
                operations.resume_task(calls, number)
            else:
                assert operation == "cleanup"
                operations.clean(calls, sender, number, body["discard_ignored"] is True)
        except OSError:
            raise Error(503, "コマンドの起動に失敗しました") from None


def handle(
    control: Control, operation: str, number: str, body: dict[str, object], query: str, sender: Sender | None,
) -> object:
    calls = control.conversations
    tasks = calls.tasks
    if operation == "tasks":
        if query not in ("", "completed=false"):
            raise Error(400, "絞り込みは completed=false だけです")
        return {"items": [task_detail(t) for t in tasks.snapshot() if not (query and t.completed)]}
    if operation == "task":
        return task_detail(tasks.get(number))
    assert not isinstance(sender, Guest)
    # 会話のほかの接続は従来どおり HTTP 由来として扱う。
    http = sender is None or sender.http
    if operation == "create":
        assert sender is not None
        chat = cast(str, body.get("chat_id", ""))
        if chat:
            requested(calls, chat, http=http)
        number = tasks.create(cast(str, body["request"]), sender.number, http=http, chat=chat,
                              short=cast(str, body.get("short", "")))
    elif operation in LOCAL:
        assert sender is not None
        _work(control, operation, number, body, sender)
    elif operation == "progress":
        current, total = cast(int, body["current"]), cast(int, body["total"])
        if not 1 <= current <= total:
            raise Error(400, "進捗が範囲外です")
        tasks.progress(number, current, total, cast(str, body["description"]), http=http)
    elif operation == "report":
        # 受付時の宛先を固定し、起動中の統括にだけ非同期で送る。
        try:
            calls.report(number, cast(str, body["text"]), http=http)
        except RuntimeError:
            pass  # 未起動・終了済み・内部起動。記録は未配信のまま残す。
    return task_detail(tasks.get(number))
