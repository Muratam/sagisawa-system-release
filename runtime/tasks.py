import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from threading import Lock
from typing import Any

from . import work
from .events import Events
from .metadata import Reported, Resulted, key
from .steps import check_line
from .work import Work

Projects = tuple[dict[str, str], ...]


@dataclass(frozen=True)
class Progress:
    current: int
    total: int
    description: str
    http: bool = False


@dataclass(frozen=True)
class Report:
    number: str
    supervisor: str
    text: str
    http: bool = False
    round: int = 1

    @property
    def metadata(self) -> Reported:
        found = Reported(kind="report", task=self.number)
        return found if self.round == 1 else {**found, "round": self.round}

    @property
    def key(self) -> str:
        """差し戻し前の報告の配信と取り違えない名前。"""
        return key(self.metadata) or ""


@dataclass(frozen=True)
class Past:
    """差し戻しで置き換わった報告。宛先・配信・受領の事実はそのまま残す。"""
    report: Report
    delivered: bool
    receiver: str


@dataclass(frozen=True)
class Task:
    number: str
    request: str
    supervisor: str
    progress: Progress | None = None
    report: Report | None = None
    completed: bool = False
    delivered: bool = False
    request_http: bool = False
    receiver: str = ""
    reopened: bool = False
    past: tuple[Past, ...] = ()
    chat: str = ""
    returned: bool = False
    return_unneeded: bool = False  # 送らずに済ませた。返してはいないので returned は偽のまま。
    work: Work = Work()
    wanted: bool = False  # 開始か再開を待っている。できるようになったら担当に一度知らせる。
    short: str = ""  # 一覧に出す名前。空なら付けていない。会話への通知には載せない。

    @property
    def result(self) -> Resulted:
        found = Resulted(kind="result", task=self.number)
        return {**found, "cancelled": True} if self.work.stage == "cancelled" else found

    @property
    def title(self) -> str:
        """一覧に出す名前。付けていなければ、依頼の最初の行から見出しと箇条書きの記号を除いたもの。"""
        return self.short or re.sub(r"^(#+|[-*+])\s+", "", self.request.strip().partition("\n")[0]).strip()

    @property
    def result_key(self) -> str:
        """依頼元に返す結果の、報告の配信と取り違えない名前。"""
        return key(self.result) or ""

    def summary(self, *, details: bool = True, internal_notification: bool = False) -> str:
        state = ("取りやめ" if self.work.stage == "cancelled" else "完了" if self.completed
                 else "報告受領" if self.report else "進行中")
        if self.work.question:
            state += "・判断待ち"
        if self.report:
            delivery = "配信済" if self.delivered else "未配信"
            state += f"・{self.report.supervisor} に{delivery}"
            if self.receiver:
                state += f"・{self.receiver} が受領"
            if self.reopened:
                state += "・差し戻し中"
        progress = "進捗なし"
        if self.progress:
            p = self.progress
            progress = f"{p.current}/{p.total}"
            if details and not (internal_notification and p.http):
                progress += f" {p.description}"
        show_request = details and not (internal_notification and self.request_http)
        request = f" {self.request}" if show_request else ""
        return f"{self.number} {self.supervisor} [{state}]{request} ({progress})"


def _restore(saved: dict[str, Any]) -> Task:
    progress, report = saved.pop("progress"), saved.pop("report")
    past = tuple(Past(**{**p, "report": Report(**p["report"])}) for p in saved.pop("past"))
    condition = Work.restore(saved.pop("work"))
    return Task(**saved, work=condition, past=past, progress=Progress(**progress) if progress else None,
                report=Report(**report) if report else None)


def check_short(short: str) -> str:
    return check_line(short, 17, "短い名前")


def _check_supervisor(supervisor: str) -> None:
    if not re.fullmatch(r"SV[1-9][0-9]*", supervisor):
        raise ValueError("担当は SV と正の整数で指定してください")


class Tasks:
    """ランタイムの操作ループと各役割の間で共有する。"""

    def __init__(self, events: Events | None = None) -> None:
        self._lock = Lock()
        self.events = events or Events()
        self._tasks = {task.number: task for task in map(_restore, self.events.load("task"))}
        # 作業条件に登録した時点のプロジェクト。後で登録が変わっても、作業場所を見失わない。
        self._pins = {saved["number"]: tuple(saved["projects"]) for saved in self.events.load("projects")}
        # 未返送の結果を、どの統括に、どの返送の発言（未送信は 0）まで伝えたか。
        self._noticed = {saved["number"]: (saved["supervisor"], saved["message"]) for saved in self.events.load("result")}

    def _put(self, task: Task, event: str) -> None:
        with self.events.batch():
            self.events.put("task", task.number, asdict(task))
            self.events.emit(event, task=task.number)
        self._tasks[task.number] = task

    def create(self, request: str, supervisor: str, *, http: bool = False, chat: str = "", short: str = "") -> str:
        _check_supervisor(supervisor)
        if not request.strip():
            raise ValueError("依頼内容が必要です")
        with self._lock:
            number = f"T{len(self._tasks) + 1}"
            self._put(Task(number, request, supervisor, request_http=http, chat=chat, short=check_short(short)), "task.created")
            return number

    def snapshot(self) -> list[Task]:
        with self._lock:
            return list(self._tasks.values())

    def get(self, number: str) -> Task:
        with self._lock:
            return self._tasks[number]

    def _active(self, number: str) -> Task:
        task = self._tasks[number]
        if task.completed:
            raise ValueError("完了したタスクです")
        return task

    def handover(
        self, previous: str, successor: str, *, ended: frozenset[str] = frozenset(),
        switch: Callable[[], None] | None = None,
    ) -> None:
        """前任と、終了済みの統括（ended）の未完了分を移す。

        switch の保存も担当の変更と同時に確定し、異常終了しても片方だけ残さない。
        """
        _check_supervisor(previous)
        _check_supervisor(successor)
        with self._lock, self.events.batch():
            for task in list(self._tasks.values()):
                if not task.completed and task.supervisor in ended | {previous}:
                    self._put(replace(task, supervisor=successor), "task.assigned")
            if switch is not None:
                switch()

    def _working(self, number: str) -> Task:
        task = self._active(number)
        if task.report is not None and not task.reopened:
            raise ValueError("最終報告を受け取っています")
        return task

    def progress(
        self, number: str, current: int, total: int, description: str, *, http: bool = False,
    ) -> None:
        if type(current) is not int or type(total) is not int or not 1 <= current <= total:
            raise ValueError("現在の手順は 1 から総数までの整数で指定してください")
        if not description.strip():
            raise ValueError("手順の説明が必要です")
        with self._lock:
            progress = Progress(current, total, description, http=http)
            self._put(replace(self._working(number), progress=progress), "task.progress")

    def report(self, number: str, text: str, *, http: bool = False) -> Report:
        """受け付けた時点の担当を宛先にしてランタイムに返す。"""
        if not text.strip():
            raise ValueError("報告内容が必要です")
        with self._lock:
            task = self._working(number)
            past, round = task.past, 1
            if task.report is not None:
                past += Past(task.report, task.delivered, task.receiver),
                round = task.report.round + 1
            report = Report(number, task.supervisor, text, http=http, round=round)
            self._put(replace(task, report=report, past=past, delivered=False, receiver="",
                              reopened=False), "task.reported")
            return report

    def confirm_delivery(self, report: Report) -> None:
        with self._lock:
            task = self._tasks[report.number]
            past = tuple(replace(p, delivered=True) if p.report == report else p for p in task.past)
            if past != task.past:  # 差し戻した統括の回が、次の報告より後に終わった。
                self._put(replace(task, past=past), "task.delivered")
                return
            if task.report != report:
                raise ValueError("記録した報告と一致しません")
            self._put(replace(task, delivered=True), "task.delivered")

    def receive(self, number: str, supervisor: str, round: int, *, http: bool) -> None:
        """現在の担当が、読んだ報告を受領したと明示する。元の宛先と配信状態は変えない。"""
        with self._lock:
            task = self._active(number)
            if task.supervisor != supervisor:
                raise ValueError("現在の担当だけが受領できます")
            if task.report is None or task.report.round != round:
                raise ValueError("受領する報告が最新ではありません")
            if task.report.http and not http:
                raise ValueError("HTTP 由来の報告は内部会話では受領できません")
            self._put(replace(task, receiver=supervisor), "task.received")

    def reopen(self, number: str, supervisor: str, *, delivering: bool) -> None:
        """修正の指示とともに次の最終報告を受け付ける。担当が見ていない報告は置き換えさせない。"""
        with self._lock:
            task = self._active(number)
            if task.report is None or task.reopened:
                return
            seen = task.receiver == supervisor or (
                task.report.supervisor == supervisor and (task.delivered or delivering))
            if not seen:
                raise ValueError("担当に届いていない報告があります。内容を読んで受領してください")
            condition = task.work
            if condition.stage == "merging":
                condition = work.advance(condition, "working", "supervisor")
            self._put(replace(task, reopened=True, work=condition), "task.reopened")

    def confirm_return(self, number: str) -> None:
        with self._lock:
            self._put(replace(self._tasks[number], returned=True), "task.returned")

    def waive_return(self, number: str) -> None:
        with self._lock:
            task = self._tasks[number]
            if not task.completed or not task.chat or task.returned:
                raise ValueError("返送する結果がありません")
            self._put(replace(task, return_unneeded=True), "task.return_unneeded")

    def noticed(self, number: str) -> tuple[str, int] | None:
        with self._lock:
            return self._noticed.get(number)

    def notice(self, results: list[tuple[str, int]], supervisor: str) -> None:
        """未返送の結果を統括に伝えたと残す。返送済みにはしない。"""
        with self._lock, self.events.batch():
            for number, message in results:
                self.events.put("result", number, dict(number=number, supervisor=supervisor, message=message))
                self._noticed[number] = supervisor, message

    def complete(self, number: str, supervisor: str) -> None:
        with self._lock:
            task = self._active(number)
            if task.supervisor != supervisor:
                raise ValueError("現在の担当だけが完了にできます")
            done = work.advance(task.work, "done", "supervisor")
            self._put(replace(task, completed=True, wanted=False, work=done), "task.completed")

    def cancel(self, number: str) -> None:
        with self._lock:
            task = self._active(number)
            cancelled = work.advance(task.work, "cancelled", "supervisor")
            self._put(replace(task, completed=True, wanted=False, work=cancelled), "task.cancelled")

    def works(self) -> dict[str, Work]:
        return {t.number: t.work for t in self.snapshot()}

    def pinned(self, number: str) -> Projects:
        """タスクの作業場所があるプロジェクト。完了や取りやめの後も変わらない。"""
        with self._lock:
            return self._pins.get(number, ())

    def _pin(self, number: str, places: tuple[work.Place, ...], projects: Projects) -> None:
        names = {place.project for place in places}
        pins = tuple(p for p in projects if p["name"] in names)
        self.events.put("projects", number, dict(number=number, projects=pins))
        self._pins[number] = pins

    def using(self, act: Callable[[list[dict[str, str]]], None]) -> None:
        """未完了のタスクが使うプロジェクトを渡す。終わるまで、作業条件と段階を変えさせない。"""
        with self._lock:
            act([p for number, pins in self._pins.items() if not self._tasks[number].completed for p in pins])

    def arrange(
        self, number: str, make: Callable[[Work, dict[str, Work], Projects], Work], projects: Callable[[], Projects],
    ) -> None:
        """作業条件を、場所のあるプロジェクトと同時に登録する。projects は確認と同じロックの中で読む。"""
        with self._lock, self.events.batch():
            found = projects()
            changed = self._change(number, "task.conditions", lambda work, works: make(work, works, found))
            self._pin(number, changed.places, found)

    def change(self, number: str, event: str, make: Callable[[Work, dict[str, Work]], Work]) -> None:
        """段階や質問を、全タスクの条件を見て一度に確かめてから置き換える。"""
        with self._lock:
            self._change(number, event, make)

    def _change(self, number: str, event: str, make: Callable[[Work, dict[str, Work]], Work]) -> Work:
        task = self._active(number)
        changed = make(task.work, {t.number: t.work for t in self._tasks.values()})
        # 開始待ちは開始するまで、再開待ちは判断が済んで再開するまで残す。
        still = changed.stage == task.work.stage and (changed.stage == "waiting" or changed.question != "")
        self._put(replace(task, work=changed, wanted=task.wanted and still), event)
        return changed

    def want(self, number: str, wanted: bool) -> None:
        with self._lock:
            task = self._tasks[number]
            if task.wanted != wanted and not task.completed:
                self._put(replace(task, wanted=wanted), "task.waiting" if wanted else "task.available")
