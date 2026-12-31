"""ランタイムの起動後に、前回の終了まで動いていたワーカーとレビュワーを復帰させ、途切れた仕事の続きを始めさせる。

どの会話も、つながずに受付だけを再開する。続きがある会話だけに一度通知し、その処理で AI につなぐ。
発言・依頼・コマンドは、ランタイムからは送り直さない。
"""
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from threading import Lock
from time import monotonic

from .adaptors.base import Failure
from .conversations.manager import Conversations
from .conversations.recovery import cut_jobs, refer, unreturned
from .conversations.session import Conversation
from .history import History, Message, Reply
from .metadata import BOOT, Booted, key
from .notices import name, unheard

_WAIT = 60  # 統括への通知に載せるため、復帰の結果を待つ秒数

_WORKER = """

途切れた仕事の続きを、今の応答で進めてください。コマンド・依頼・返答は、ランタイムからは再実行も再送もしていません。
- `GET /conversations/{id}/messages` で途切れた発言と未送信の本文を読み、`GET /tasks/{number}`・作業場所・PR・ジョブの詳細と出力で、実際にどこまで済んだかを確かめてください。済んだ操作は繰り返さず、残りだけを進めてください。
- レビューの続きはあなたが進めます。レビュワーには続きを頼んでいません。依頼先の履歴に返答があればそれを使ってください。なければ、待っていても返答は届かないので、返答のない分を `reviewer` 宛てに送り直してください（前の起動の後に送り直した分も、返答を受け取っていなければ同じです）。
- 統括に送って返答がまだの発言は、統括が確かめて答えます。送り直さずに待ってください。
- 残りがなければ、何もせず短く答えてください。"""
_REVIEWER = "\n\nこれらの発言への返答を、確認できた範囲で最後まで書いてください。"


def _listed(label: str, items: list[str]) -> str:
    return f"\n{label}: {'、'.join(items)}" if items else ""


class _Left:
    """会話に残った、途切れた仕事。restarting は、再起動の操作で終わったときの、そのイベントの番号。"""

    def __init__(self, calls: Conversations, history: History, restarting: int = 0) -> None:
        self._calls, self._history = calls, history
        self._jobs, self._stopped = calls._mcp.jobs.missed(history.id), calls._mcp.jobs.stopped(history.id)
        self._notices, self._cut = history.cut()
        self._refused = restarting > 0 and history.refused(restarting)
        with calls._lock:
            self._replies = calls._missed(lambda sender: sender is history)

    def _asked(self) -> tuple[list[tuple[History, Message, Reply]], list[tuple[History, Message, Reply]]]:
        """本人が続ける依頼と、統括が続ける発言。返答がある分は、統括の分も本人が履歴で読む。"""
        waits = [x for x in self._replies if x[0].role == "supervisor" and x[1].status != "completed"]
        return [x for x in self._replies if x not in waits], waits

    def due(self) -> bool:
        """続きを知らせるか。止まっているのが正しい会話と、ほかの会話が続きを進めるものは知らせない。"""
        if self._history.role == "reviewer":
            return bool(self._direct() or self._stopped)  # ワーカーからの依頼は、ワーカーが続きを進める。
        task = self._calls.tasks.get(self._history.number)
        if task.work.question or (task.report is not None and not task.reopened):
            return False
        return bool(self._notices or self._cut or self._jobs or self._stopped or self._refused or self._asked()[0])

    def _direct(self) -> list[Message]:
        """レビュワーに直接届き、途切れたユーザーの発言。"""
        return [m for m in self._cut if m.sent and (m.source == "user" or key(m.metadata) == BOOT)]

    def _request(self, history: History, message: Message) -> str:
        fresh = "" if history.connection.session else "。文脈が残っていないため、資料は最初から送る"
        return f"{unreturned(history, message)}{fresh}"

    def unheard(self) -> str:
        return f"\n{unheard(self._calls, self._history, self._notices)}" if self._notices else ""

    def metadata(self) -> Booted:
        return {"kind": "boot", "unheard": [m.id for m in self._notices]} if self._notices else {"kind": "boot"}

    def text(self) -> str:
        history, jobs = self._history, self._calls._mcp.jobs
        if history.role == "reviewer":
            direct = self._direct()
            return (_listed("途切れた発言", [refer(history, m) for m in direct]) + (_REVIEWER if direct else "")
                    + self.stopped())
        asked, waits = self._asked()
        text = _listed("途切れた発言", [refer(history, m) for m in self._cut])
        text += _listed("返答を受け取っていない依頼", [self._request(h, m) for h, m, _ in asked])
        text += _listed("統括の返答を待っている発言", [unreturned(h, m) for h, m, _ in waits])
        text += _listed("終了を知らせていないジョブ", [
            f"#{n}（{'結果不明' if jobs.detail(n)['state'] == 'unknown' else '終了'}）" for n in self._jobs])
        text += self.stopped()
        if self._refused:
            text += "\n再起動待ちの間に、受け付けられなかったコマンドか操作があります。"
        return text

    def stopped(self) -> str:
        return cut_jobs(self._stopped)

    def told(self) -> None:
        """返答が届いたら呼ぶ。本人が知った分と、本人が続けた統括の依頼を、後で重ねて伝えない。"""
        calls = self._calls
        with calls._lock:
            done = [(self._history, m, r) for m, r in self._history.missed()
                    if calls._history[m.sender or ""].role == "supervisor"]
        calls._mark([*self._replies, *done])
        calls._mcp.jobs.noticed([*self._jobs, *(job.number for job in self._stopped)])


class Revival:
    """一度の起動での復帰。結果がそろったら、統括への起動の通知にまとめて載せる。"""

    def __init__(self, calls: Conversations, histories: list[History], report: Callable[[str, bool], None] | None) -> None:
        """report は、統括への通知を送る。復帰した統括がなければ None。二つ目の引数は、復帰できなかった会話があるか。"""
        self._calls = calls
        self._report = report
        self._woken = list[Conversation]()
        self._idle, self._held, self._failed = list[History](), list[History](), list[History]()
        self._unfinished = list[History]()  # つないだが、統括に知らせる前に返答が失敗した
        self._lock = Lock()  # 失敗を、通知に載せるか別に送るかのどちらか一方にする。
        self._deadline = monotonic() + _WAIT
        self.done = False
        for history in histories:
            try:
                self._revive(history)
            except Exception:  # 一つの失敗で、ほかの会話とランタイムを止めない。
                self._fail(history)
        self.step()

    def _fail(self, history: History) -> None:
        self._failed.append(history)
        with self._calls.tasks.events.settle():
            self._calls.tasks.events.emit("conversation.resume_failed", conversation=history.id)

    def _revive(self, history: History) -> None:
        calls, events = self._calls, self._calls.tasks.events
        # 会話を始め直すと分からなくなるため、先に読む。
        restarted = events.last("system.restarting", None)
        planned = restarted > events.last("conversation.started", history.id)
        left = _Left(calls, history, restarted if planned else 0)
        due = left.due()
        # 異常終了を繰り返しても AI を呼び続けないように、前の通知に答えていなければ送らない。
        held = due and not planned and any(key(m.metadata) == BOOT and m.sent for m in history.unanswered())

        def recall() -> tuple[str, Callable[[], None]]:
            """通知しない会話には、次に届いた発言に残りを添える。"""
            if due and not held:
                return "", lambda: None
            now = _Left(calls, history)
            found = now.unheard() + now.text() if history.role == "worker" else now.stopped()
            return f"【ランタイム通知】ランタイムが起動し直しました。{found}" if found else "", now.told

        conversation = calls.restore(history, recall, waking=due and not held)
        if held or not due:
            (self._held if held else self._idle).append(history)
            return
        cause = "再起動の操作" if planned else "停止か異常終了の後の起動"
        text = f"ランタイムが起動し直し、この会話を自動で復帰しました（{cause}）。"
        if not history.connection.session:
            text += "以前の文脈は残っていないため、依頼は履歴で読み直してください。"
        text += left.text()
        if history.role == "worker":
            text += _WORKER.format(id=history.id, number=history.number)
        _, result = conversation.submit(text, notification=True, metadata=left.metadata(), done=left.told)
        self._woken.append(conversation)
        result.add_done_callback(lambda f: self._ended(conversation, f))

    def _ended(self, conversation: Conversation, result: Future[str]) -> None:
        """続きの返答を得られなければ担当の統括に知らせる。起動の通知より前なら、それにまとめる。"""
        error = None if result.cancelled() else result.exception()
        calls, history = self._calls, conversation.history
        kind = error.kind if isinstance(error, Failure) else ""
        if error is None or calls._mcp._closed or conversation.stopped:
            return
        if history.role != "worker" and kind != "wake":
            return  # ユーザーが直接送った発言の続きなので、統括には知らせない。
        with self._lock:
            if not self.done:
                if kind != "wake":
                    self._unfinished.append(history)
                return
        if kind == "wake":  # 結果を待ちきれず、通知には続きを始めた会話として載せた。
            self._fail(history)
        with suppress(KeyError, RuntimeError), calls._lock:
            target = calls._target(calls.tasks.get(history.number).supervisor, http=True)
            target.submit("", notification=True, metadata={
                "kind": "unrevived", "conversation": history.id,
                "reason": "interrupted" if kind == "interrupted" else "wake" if kind == "wake" else "lost"})

    def step(self) -> None:
        """操作ループから繰り返し呼ぶ。続きを始めた会話の接続の結果がそろったら、統括に一度だけ知らせる。"""
        if self.done:
            return
        late = [c for c in self._woken if c.running() and c.history.activity == "waking"]
        if late and monotonic() < self._deadline:
            return
        with self._lock:
            self.done = True
        started = list[History]()
        for conversation in self._woken:
            if conversation.stopped:
                continue
            if conversation.history.activity == "waking" and conversation not in late:
                self._fail(conversation.history)
            elif conversation.history not in self._unfinished:
                started.append(conversation.history)
        if self._report is None:
            return
        found = "".join(_listed(label, [name(h.role, h.id, h.number) for h in histories]) for label, histories in (
            ("自動で復帰し、途切れた仕事の続きを始めた会話", started),
            ("自動で復帰し、次の発言を待っている会話", self._idle),
            ("自動で復帰したが、続きの返答を得られなかった会話（利用上限などの理由を履歴で確かめて、続きを頼む）", self._unfinished),
            ("前の起動の通知に答えないまま再び途切れたため、続きを知らせていない会話（状態を確かめて、ワーカーに続きを頼む）", self._held),
            ("復帰できなかった会話（状態を確かめて、再開するか新しい会話に頼む）", self._failed)))
        if found:
            found += ("\n続きを始めた会話への、途切れた依頼の送り直しはしないでください。復帰した会話の再開も不要です。レビューの続きもワーカーが進めます。"
                      "ワーカーから届いて途切れた発言は、本人は送り直さないので、確かめてタスク番号宛てに答えてください。")
        self._report(found, bool(self._failed))
