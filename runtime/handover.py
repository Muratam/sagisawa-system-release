"""統括の交代。手動・文脈量・異常終了のどれも同じ手順で進め、交代が済むまで前任が受け付けを続ける。"""
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress

from .conversations.manager import AccessDenied, Conversations, Handover
from .history import History

# 表の統括を自動で交代させる文脈の使用率。この値以上で交代する。
CONTEXT = 0.5

# 後任の統括を起動する。許可するツールは起動側の既存の判定に任せる。
Start = Callable[[], History]


def _answer(result: Future[str]) -> str | None:
    return None if result.cancelled() or result.exception() is not None else result.result()


def ready(calls: Conversations, sender: History) -> None:
    """後任は交代ごとに起動するので、会話でどの交代か分かる。準備の知らせを受けても、step は返答の終了を待つ。"""
    with calls._lock:
        handover = calls._handover
        if handover is None or handover.target.history is not sender:
            raise AccessDenied("交代の準備を知らせられるのは今回の後任だけです")
        if handover.stage != "preparing" or handover.ready.done():
            raise ValueError("交代の準備を求めた発言への返答中にだけ知らせられます")
        handover.told = True


def begin(calls: Conversations, previous: str, start: Start) -> None:
    """previous に代わる統括を起動し、交代の準備を始める。

    交代は step が進める。表が終了していれば、起動した統括がその場で表になる。
    同じ交代を二度求めても重ねて起動せず、すでに交代していれば ValueError にする。
    """
    calls.reap()
    with calls._lock:
        if not previous or calls._front != previous:
            raise ValueError("表の統括ではありません。すでに交代した可能性があります")
        if calls._handover is not None:
            return
        if not calls._history[previous].http:
            raise AccessDenied("HTTP から内部会話は交代できません")
        calls._failed = ""
    number = start().number
    with calls._lock:
        if calls._front != previous:
            return
        target = calls._supervisor(number, http=True)
        _, ready = target.submit("", notification=True, metadata={"kind": "handover", "stage": "prepare"})
        calls._handover = Handover(previous, target, ready)
        calls.tasks.events.emit("supervisor.preparing", conversation=number)


def _due(calls: Conversations) -> bool:
    """自動で交代する時期か。交代の後に何も終えていない表は対象にせず、交代を繰り返さない。"""
    with calls._lock:
        front = calls._history.get(calls._front)
        if front is None or not front.http or calls._failed == front.number:
            return False
        if calls._lost != front.number:
            used = next((c.context() for c in calls._active if c.history is front), None)
            if used is None or used < CONTEXT:
                return False
        return front.worked()


def _abort(calls: Conversations, handover: Handover) -> None:
    """交代を取りやめ、今の表の統括がそのまま続ける。"""
    with calls._lock:
        calls._handover = None
        calls._failed = handover.previous
        front = next((c for c in calls._active if c.number == handover.previous and c.running()), None)
        if handover.note is not None and front is not None:
            # 頼んだ覚え書きを取り下げ、後の交代や終了で古い内容を伝えない。
            note, _ = front.history.left()
            if note is not None:
                front.history.hand(note)
            with suppress(RuntimeError):
                front.submit("", notification=True, metadata={"kind": "handover", "stage": "cancelled"})
        with calls.tasks.events.settle():
            calls.tasks.events.emit("supervisor.handover_failed", conversation=handover.target.number)
    if handover.target.running():
        handover.target.stop()
    calls.reap()


def step(calls: Conversations, start: Start) -> None:
    """操作ループから繰り返し呼ぶ。必要なら自動で交代を始め、進行中なら次の段階に進める。待たずに戻る。"""
    handover = calls._handover
    if handover is None:
        if _due(calls):
            previous = calls._front
            try:
                begin(calls, previous, start)
            except (OSError, RuntimeError, ValueError):
                with calls._lock:
                    calls._failed = previous
                with calls.tasks.events.settle():
                    calls.tasks.events.emit("supervisor.handover_failed", conversation=previous)
        return
    if not handover.ready.done():
        return
    if not handover.told or _answer(handover.ready) is None or not handover.target.running():
        _abort(calls, handover)
        return
    with calls._lock:
        front = next((c for c in calls._active if c.number == handover.previous and c.running()), None)
        if front is not None:
            if handover.note is None:
                with suppress(RuntimeError):  # 頼む直前に終了した。次の回で後任に移す。
                    _, handover.note = front.submit("", notification=True, metadata={
                        "kind": "handover", "stage": "ask", "successor": handover.target.number})
                return
            # 受け付けた発言は前任が終える。
            if front.history.pending():
                return
        calls._succeed(handover.target.number)
    if front is not None:
        front.stop()
    calls.reap()
    calls.announce()
