"""役割間の発言を既存の会話に渡し、返答を送り元に戻す。記録は会話とタスクに任せ、ここには持たない。"""

import os
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

from .adaptors.base import Failure
from .conversations.manager import AccessDenied, Conversations
from .history import History, Reply, needs_reply
from .metadata import Replied, Talk
from .notices import ROLES
from .partners import PARTNER
from .tasks import Task
from .work import create_command, worktree

# 役割とタスク番号から会話を起動する。許可するツールは起動側の既存の判定に任せる。
Start = Callable[[str, str], History]


def trees(calls: Conversations, task: Task) -> list[tuple[Path, Path]]:
    """作業条件の場所ごとの、プロジェクトと作業場所。今の一覧ではなく、条件を登録した時点の場所を使う。"""
    work = task.work
    projects = {p["name"]: Path(p["path"]) for p in calls.tasks.pinned(task.number)}
    if any(place.project not in projects for place in work.places):
        raise ValueError("作業場所のプロジェクトが登録されていません")
    return [(projects[place.project], worktree(projects[place.project], work.branch)) for place in work.places]


def making(number: str) -> str:
    return f"{number} の作業場所を作成"


def check_place(calls: Conversations, number: str, project: Path, tree: Path) -> bool:
    """このタスクが作った場所なら真、作成中か未作成なら偽。前のタスクや手動で作った場所は使わせない。"""
    command = create_command(project, tree.name)
    jobs = [job for job in calls._mcp.jobs.records() if job.command == command]
    if any(job.state in ("starting", "running") for job in jobs) or not os.path.lexists(tree):
        return False
    made = [job.description for job in jobs if job.returncode == 0]
    if not made or made[-1] != making(number):
        raise ValueError(f"{number} が作った作業場所ではありません。中身を確かめてください: {tree}")
    return True


def check_ready(calls: Conversations, number: str) -> None:
    """ワーカーを動かす前に、開始済みで判断待ちでなく、作業場所ができているかを確かめる。"""
    task = calls.tasks.get(number)
    work = task.work
    if work.stage == "waiting":
        raise ValueError("開始していないタスクです。先に開始してください")
    if work.question:
        raise ValueError("判断・承認待ちです。先に再開してください")
    if not all(check_place(calls, number, project, tree) for project, tree in trees(calls, task)):
        raise ValueError("作業場所がまだできていません")


def _permit(calls: Conversations, sender: History, role: str, number: str) -> None:
    """送り元の役割と担当から、送ってよい相手だけを通す。ロックを取ってから呼ぶ。"""
    pair = sender.role, role
    if pair in (("chat", "supervisor"), (PARTNER, "supervisor")) and number == calls._front:
        return
    if pair in ((PARTNER, "chat"), ("chat", PARTNER), ("supervisor", PARTNER)):
        return
    if pair in (("worker", "supervisor"), ("worker", "reviewer"), ("supervisor", "worker")):
        task = calls.tasks.get(sender.number if sender.role == "worker" else number)
        expected = task.number if role == "reviewer" else task.supervisor
        if expected == (sender.number if role == "worker" else number):
            if task.completed:
                raise ValueError("完了したタスクです")
            return
    # 表は、完了後の訂正なども送れるように、どのチャットにも送れる。
    if pair == ("supervisor", "chat") and (sender.number == calls._front or any(
            t.chat == number and t.supervisor == sender.number and not t.completed
            for t in calls.tasks.snapshot())):
        return
    raise AccessDenied(f"{ROLES[sender.role]}からこの宛先には送れません")


def _find(calls: Conversations, sender: History, to: str) -> tuple[str, str, History | None]:
    """宛先の役割と番号、一つに決まればその会話。会話が無ければ None。ロックを取ってから呼ぶ。"""
    history = calls._history.get(to)
    if to.startswith(f"{PARTNER}:"):
        role, number = PARTNER, to.partition(":")[2]
        if not (current := calls.partners.current(number)):
            raise KeyError(to)
        history = calls._history[current]
    elif history is not None:
        role, number = history.role, history.number
    elif to == "supervisor":
        role = to
        number = calls._front if sender.role in ("chat", PARTNER) else calls.tasks.get(sender.number).supervisor
        history = calls._history.get(number)
    elif to == "reviewer":
        role, number = to, sender.number
    elif to.startswith("T"):
        role, number = "worker", to
    else:
        raise KeyError(to)
    _permit(calls, sender, role, number)
    if history is None and role != "supervisor":
        found = [c.history for c in calls._active
                 if c.role == role and c.number == number and c.running()]
        if len(found) > 1:
            raise ValueError(f"{number} の{ROLES[role]}が複数あります。会話 ID で指定してください: "
                             + "、".join(h.id for h in found))
        history = found[0] if found else None
    if history is not None and history.http != sender.http:
        raise AccessDenied("HTTP の会話と内部会話の間では送れません")
    return role, number, history


def send(
    calls: Conversations, identifier: str, to: str, text: str, start: Start, *, needs_user: bool = False,
) -> dict[str, object]:
    """依頼・質問・追加指示・再レビューを送る。受付だけを返し、返答は待たない。

    identifier はランタイムが確かめた送り元の会話 ID。to は会話 ID か、次の名前で指定する。
    チャット: supervisor（表の統括）・partner:<id>（パートナーの今の会話）。統括: T<番号>（担当タスクのワーカー）・
    C<番号>（表の統括はどのチャットにも、ほかの統括は担当する未完了タスクの依頼元だけ）・partner:<id>。
    パートナー: supervisor（表の統括）・C<番号>。
    ワーカー: supervisor（タスクの現在の担当）・reviewer（同じタスクのレビュワー）。
    名前に当たるワーカーやレビュワーが動いていなければ起動し、複数あれば送らずに ValueError にする。
    needs_user はユーザーの返事や操作が要る発言で、統括からチャットとパートナーにだけ使える。受け付けるとユーザーの対応待ちにし、チャットならアーカイブも外す。
    """
    if not text.strip():
        raise ValueError("本文が必要です")
    sender = calls.history(identifier)
    with calls._lock:
        role, number, target = _find(calls, sender, to)
    if needs_user and (sender.role != "supervisor" or role not in ("chat", PARTNER)):
        raise AccessDenied("needs_user を指定できるのは、統括からチャットかパートナーへの発言だけです")
    if role == "worker":
        check_ready(calls, number)
    if target is None:
        if role == "supervisor" or not sender.http:
            raise RuntimeError(f"{number or '表の統括'} は起動していません")
        target = start(role, number)
        if (target.role, target.number) != (role, number):
            raise RuntimeError("依頼と異なる会話が起動しました")
    history = target
    with calls._lock:
        _find(calls, sender, history.id)  # 起動の間に担当が替わっていれば送らない。
        metadata = Talk()
        if role in ("worker", "reviewer") and not history.detail()["message_count"]:
            metadata["task"] = number
        if needs_user:
            metadata["needs_user"] = True
        conversation = calls._target(history.id, http=sender.http)
        if role == "worker":
            report = calls.tasks.get(number).report
            calls.tasks.reopen(number, sender.number,
                               delivering=report is not None and calls.sending(report.key) is not None)
        message, result = conversation.submit(text, notification=True, metadata=metadata, sender=sender.id,
                                              needs_user=needs_user)
    # すぐに失敗した送信では、この場で返送が始まる。ロックを放してから登録する。
    result.add_done_callback(lambda f: _reply(calls, sender, history, message, f))
    return dict(conversation=history.id, message=message)


def _reply(
    calls: Conversations, sender: History, target: History, message: int, result: Future[str],
) -> None:
    """返答を送り元に戻す。通知への返答は戻さないので、往復は続かない。"""
    error = None if result.cancelled() else result.exception()
    failed = result.cancelled() or error is not None
    if calls._mcp._closed:
        return  # 返送待ちのまま残り、次の起動で未返送になる。
    if not needs_reply(sender, target, failed=failed):
        _settle(calls, target, message, Reply("unneeded"))
        return
    metadata = Replied(kind="reply", conversation=target.id, message=message)
    if failed:
        metadata["failed"] = "interrupted" if isinstance(error, Failure) and error.kind == "interrupted" else "lost"
    try:
        with calls._lock:
            identifier = calls.latest(sender.id)
            if sender.role == "supervisor":  # 送った後の交代に従う。
                identifier = (calls.tasks.get(target.number).supervisor if target.role == "worker"
                              else calls._front)
            # 送り元の履歴と返送の記録を同時に確定し、異常終了しても片方だけ残さない。
            calls._target(identifier, http=target.http).submit(
                "" if failed else result.result(), notification=True, metadata=metadata,
                attach=lambda number: target.put_reply(message, Reply("returned", identifier, number)))
    except (KeyError, RuntimeError):
        # 送り元の終了など。返答は宛先の会話の履歴に残る。
        _settle(calls, target, message, Reply("missed"))


def _settle(calls: Conversations, target: History, message: int, reply: Reply) -> None:
    with calls.tasks.events.settle():
        target.put_reply(message, reply)


def requested(calls: Conversations, chat: str, *, http: bool) -> None:
    """タスクの依頼元として記録する前に、統括に依頼したチャットかパートナーかを確かめる。"""
    with calls._lock:
        history = calls._history[chat]
        asked = [h.id for h in calls._history.values() if calls._same(h, history)]
        if history.role not in ("chat", PARTNER) or history.http != http or not any(
                h.role == "supervisor" and h.heard(each) for h in calls._history.values() for each in asked):
            raise ValueError("統括に依頼したチャットかパートナーではありません")


def return_result(calls: Conversations, number: str, *, resend: bool = False) -> Future[str]:
    """完了したタスクの結果を、タスクに記録した依頼元のチャットかパートナーに一度だけ送る。

    依頼元が動いていなければ RuntimeError。未返送のまま残り、同じ呼び出しで送り直せる。
    """
    with calls._lock:
        task = calls.tasks.get(number)
        if not task.completed or not task.chat or task.returned:
            raise ValueError("返送する結果がありません")
        key = task.result_key
        pending = calls.sending(key)
        if pending is not None:
            return pending
        if not resend and calls.unconfirmed(key):
            raise ValueError("前回の返送結果が未確定です。届いたかを確認してください")
        report = task.report
        target = calls._target(calls.latest(task.chat), http=task.request_http or (report is not None and report.http))
        _, result = target.submit(report.text if report else "", notification=True, metadata=task.result,
                                  done=lambda: calls.tasks.confirm_return(number))
        calls._sending[key] = result
        return result
