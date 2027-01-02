from collections.abc import Callable, Collection, Iterator, Mapping, Sequence, Set
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from shutil import which
from subprocess import SubprocessError
from threading import Lock, Semaphore
from typing import TYPE_CHECKING

from .. import adaptors, notices
from ..adaptors.base import (
    DRAW, EXTRA, SHELL, SOUND, VIDEO, WEB, Adaptor, Capabilities, Event, Model, Options, Status, Unsupported,
)
from ..catalog import Catalog
from ..checks import Checks
from ..commands import Commands
from ..details import Details
from ..files import Files
from ..history import Connection, History, Message, Reply, Told, needs_reply
from ..jobs import Job, Notify, _identity, _kill
from ..mcp import MCP
from ..metadata import BOOT, HANDOVER, Briefed, JobEnded, key
from ..notices import ROLES, Composed
from ..partners import PARTNER, Partners
from ..places import Places
from ..projects import HTTP_PROVIDERS, Setup, Source, hold, reason
from ..sources import version
from ..tasks import Report, Task, Tasks
from .instructions import Prompts, duty
from .recovery import UNRETURNED, UNSENT, UNTOLD, cut_jobs, recalled, refer, resumed, unreturned
from .session import ANONYMOUS, Conversation, Rest

if TYPE_CHECKING:
    from ..peers.book import Book
    from ..revival import Revival


# 指定なしで新しく起動する会話のエフォート。ワーカーはタスクごとに決まり、その既定は Work にある。モデルの既定は各接続処理にある。
# どちらも会話の指定として残し、再開と復帰では使わない。
_EFFORTS = {"chat": "high", "supervisor": "high", "reviewer": "medium", "anonymous": "high", PARTNER: "high"}
_RESTING = frozenset({"chat", ANONYMOUS})  # 返答の後に休み、発言で復帰する役割
# 会話の終了がこれらより前なら、最後のランタイムの終了より前に終わっている。どれも、起動の後か再起動の予約のときにだけ起きる。
_SERVED = frozenset({"conversation.started", "conversation.resume_failed", "job.started", "system.restarting",
                     "supervisor.start_failed", "supervisor.resume_failed", "supervisor.switched"})


def _http_tools(role: str, able: frozenset[str] = frozenset()) -> frozenset[str]:
    """役割に許可するツール。EXTRA は使える AI が限られるため、able にあるときだけ加える。"""
    if role not in ROLES:
        return frozenset()
    tools = WEB if role == ANONYMOUS else SHELL | WEB
    if role != "reviewer":
        tools |= {DRAW}
    if role == PARTNER:
        tools |= {VIDEO, SOUND}
    return tools - (EXTRA - able)


def startable(able: Capabilities) -> bool:
    """利用者の設定から隔離でき、各役割に許可するツールをすべて渡せるか。"""
    return able.isolated and all(_http_tools(role) <= able.tools for role in ROLES)


class AccessDenied(RuntimeError):
    """HTTP から内部会話への操作を拒否した。"""


def _brief(target: History, tasks: list[Task]) -> str:
    lines = "\n".join(t.summary(internal_notification=not target.http) for t in tasks)
    return lines or "なし"


@contextmanager
def _stopping(ai: Adaptor) -> Iterator[None]:
    """会話として記録できなければ、管理できない接続を残さない。"""
    try:
        yield
    except BaseException:
        ai.stop()
        raise


def _job_owner(origin: History, front: str) -> str | None:
    """起動時に表だった場合だけ、固定の会話 ID を持たず交代を追う。"""
    return None if origin.id == front else origin.id


@dataclass
class Handover:
    """進行中の交代。ランタイムを起動し直すと会話ごと終わるため、保存しない。"""
    previous: str
    target: Conversation  # この交代のために起動した。失敗したら止める。
    ready: Future[str]  # 交代の準備を求めた発言への返答
    note: Future[str] | None = None
    told: bool = False  # 後任が POST /supervisor/ready で準備を終えたと知らせたか

    @property
    def stage(self) -> str:
        return "preparing" if self.note is None else "noting"


class Conversations:
    def __init__(self, mcp: MCP, tasks: Tasks, setup: Setup, source: Source | None) -> None:
        self.setup = setup  # 今の一覧と上限。必ずまとめて差し替える。
        self.failure = ""  # 最後の読み直しに失敗した理由。成功したら空に戻す。
        self.held: tuple[str, ...] = ()  # 使用中のため、変更か削除を見送っている登録
        self._source = source
        self._refreshing = Lock()  # 復帰の接続は別のスレッドでも読む。古い読み込みで後から上書きしない。
        self._mcp = mcp
        self.tasks = tasks
        self._lock = Lock()
        self.places = Places(mcp.jobs.root)
        self.files = Files(self.places, tasks.events, self._uploads)
        self._details = Details(mcp.jobs.root / "details")
        self._active = list[Conversation]()
        self._sending = dict[str, Future[str]]()
        events = tasks.events
        connections = {saved.pop("id"): Connection(**{**saved, "tools": tuple(saved["tools"])})
                       for saved in events.load("session")}
        catalog = {saved["id"]: saved for saved in events.load("catalog")}
        titles = {saved["id"]: saved["title"] for saved in events.load("title")}
        rooms = {saved.pop("id"): Told(**saved) for saved in events.load("room")}
        residents = {saved["id"] for saved in events.load("resident") if saved["resident"]}
        usages = {saved["id"]: saved for saved in events.load("usage")}
        endings = {saved["id"]: saved for saved in events.load("ending")}
        self._history = {
            saved["id"]: History.restore(events, saved, events.load(f"message/{saved['id']}"),
                                         connections[saved["id"]],
                                         link=listed["link"], archived=listed["archived"],
                                         needs_user=listed.get("needs_user", False),  # 項目のない記録がある。
                                         title=titles.get(saved["id"], ""), told=rooms.get(saved["id"], Told()),
                                         resident=saved["id"] in residents,
                                         usage=usages.get(saved["id"], {}), ended=endings.get(saved["id"]),
                                         details=self._details)
            for saved in events.load("conversation") for listed in (catalog[saved["id"]],)
        }
        self._front = next((saved["front"] for saved in events.load("supervisor")), "")
        self._handover: Handover | None = None
        self.catalog = Catalog(events, _EFFORTS["chat"])
        self._reading = Checks()  # 会話が候補と既定を読む照会。会話が先に終わっても、止める対象に残す。
        self._next = next((saved["provider"] for saved in events.load("next")), "")  # 選んだ次の統括の AI。空なら表と同じ
        # 明示的に止めたままの統括・ワーカー・レビュワー
        self._halted = {saved["id"] for saved in events.load("intent") if saved["stopped"]}
        self._lost = ""  # 止める操作なしに終了した表
        self._failed = ""  # 交代に失敗した表。自動ではもう試さない。
        self.start_failure = ""  # 使える AI がなく、最初の統括を起動できない理由と直し方。ある間は、操作ループが begin を呼び直す。
        self._survivors = list[History]()  # 前回の終了まで動いていた、復帰させるワーカーとレビュワー
        self._revival: "Revival | None" = None
        self._telling = set[int]()  # 起動の通知で表に伝えている途中の、再起動で止めたジョブ
        self.peer_names: tuple[str, ...] = ()  # つなぐ別のホストの名前。表の統括は依頼を送れ、シェルを使える会話は API を読める。
        self.host = ""  # 別のホストから見た、このホストの名前
        self.book: "Book | None" = None  # 別のホストとの依頼の記録。通知の組み立てに使う。
        self._gate = Semaphore(2)  # 起動の直後に、多数の CLI を同時に立ち上げない。
        self.commands = Commands()  # 会話を始める前に、設定を読んだものに替わる。
        mcp.jobs.supply = self._supply
        self.partners = Partners(self, _EFFORTS[PARTNER])

    def _supply(self, identifier: str) -> tuple[Path | None, Mapping[str, str]]:
        history = self.history(identifier)
        return self.commands.supply(history.role, history.number, history.id)

    def _uploads(self, identifier: str) -> Path:
        history = self._history[identifier]
        return self.places.uploads(history.role, history.number)

    def _missed(self, wanted: Callable[[History], bool]) -> list[tuple[History, Message, Reply]]:
        """送り元が wanted に当たる、返送していない依頼。ロックを取ってから呼ぶ。"""
        return [(h, m, r) for h in self._history.values() for m, r in h.missed()
                if wanted(self._history[m.sender or ""])]

    def _orphans(self, jobs: list[Job]) -> list[Job]:
        """再起動で止めたもののうち、起動した会話が動いておらず、表が代わりに知る分。ロックを取ってから呼ぶ。

        動いている会話には、復帰の通知か次の発言でユーザーに伝わる。
        """
        running = {c.history.id for c in self._active if c.running()}
        return [job for job in jobs if job.origin not in running and job.number not in self._telling]

    def _mark(self, replies: list[tuple[History, Message, Reply]]) -> None:
        with self.tasks.events.batch():
            for history, message, reply in replies:
                history.put_reply(message.id, replace(reply, told=True))

    def refresh(self) -> Setup:
        """設定ファイルを読み直し、今の一覧と上限を返す。読めなければ最後に読めたものを使い続ける。

        一つの判定の中では、返した値だけを使う。
        """
        if self._source is None:
            return self.setup
        with self._refreshing:
            try:
                fresh = self._source.load()
            except OSError as error:
                self.failure = reason(error)
            else:
                self._adopt(fresh)
                self.failure = ""
            return self.setup

    def _adopt(self, fresh: Setup) -> None:
        """未完了のタスクが使う登録を保ったまま差し替える。作業条件の登録とは同時に進めない。"""
        def swap(used: list[dict[str, str]]) -> None:
            effective = hold(fresh, self.setup, used)
            if effective.subprojects != self.setup.subprojects:
                self.tasks.events.put("subprojects", "names", dict(names=sorted(effective.subprojects)))
            self.setup = effective
            self.held = tuple(p["name"] for p in effective.projects if p not in fresh.projects)

        self.tasks.using(swap)

    def recover(self) -> None:
        """起動時に一度だけ呼ぶ。AI は起動せず、前回の記録を終了済みの会話として残す。"""
        # 停止中に削除された登録も、保留中は最後に使っていた表に残す。
        names = next((row["names"] for row in self.tasks.events.load("subprojects")), ())
        fresh, self.setup = self.setup, Setup(subprojects=frozenset(names))
        self._adopt(fresh)
        self.files.recover()
        with self._lock:
            since = self.tasks.events.latest(_SERVED)
            self._survivors = [h for h in self._history.values() if self._survived(h, since)]
            for history in self._history.values():
                process = history.connection.process
                if history.running and process and _identity(pid := int(process.split()[0])) == process:
                    _kill(pid)  # 残った接続と、再開後の接続を同時に動かさない。
                rest = (history.role in _RESTING and history.http and history.running
                        and bool(history.connection.session))
                # パートナーは、設定を読んでから launch が続けるか終えるかを決める。
                history.recover(rest=rest or history.role == PARTNER and history.running)
                if rest:
                    self._active.append(self._converse(None, history, "", self.places.room(history.role, history.number)))
            for history in self._history.values():
                history.close_replies(lambda m: needs_reply(self._history[m.sender or ""], history, failed=m.status != "completed"))

    def _survived(self, history: History, since: int) -> bool:
        """前回のランタイムの終了まで動いていて、復帰させるワーカーかレビュワーか。記録を書き換える前に呼ぶ。

        止める操作をしたもの、接続が自分から切れて終わったもの、タスクが終わったものは除く。異常終了では動いている
        記録のまま残る。それ以外の終了では since の後に、正常か、返答が打ち切られた不明な終わり方で閉じている。
        """
        if (history.role not in ("worker", "reviewer") or not history.http or history.id in self._halted
                or not history.unanswered() and not history.sent() or self.tasks.get(history.number).completed):
            return False
        return history.running or (history.ending in ("finished", None)
                                   and self.tasks.events.last("conversation.stopped", history.id) > since)

    def begin(self) -> None:
        """最初の統括を起動する。使える AI がなければ理由を残す。ほかの失敗では、起動し直すまで試さない。"""
        before, self.start_failure = self.start_failure, ""
        try:
            try:
                provider = adaptors.usual()
            except Unsupported as error:
                self.start_failure = str(error)
                if self.start_failure == before:
                    return
                raise
            self.start_http("supervisor", "", provider=provider)
        except Exception:  # 接続処理を読めないときも、ランタイムを落として起動を繰り返させない。
            with self.tasks.events.settle():
                self.tasks.events.emit("supervisor.start_failed")

    def launch(self) -> None:
        """ランタイムの起動時に一度だけ呼ぶ。表の記録がなければ最初の統括を起動し、明示的に止めていない前回の表は再開する。

        一度も使っていない表には再開するセッションがないため、同じ番号で接続し直す。
        再開した表にだけ、続きを始められるように起動を知らせる。失敗しても繰り返さず、別の統括も起動しない。
        前回の終了まで動いていたワーカーとレビュワーは、表を再開しないときも復帰させる。休止しない会話もつなぎ直す。
        """
        from ..revival import Revival

        report: Callable[[str, bool], None] | None = None
        front, events = self._history.get(self._front), self.tasks.events
        # 表の最後の起動・再開より後に、再起動の操作があったか。再開すると分からなくなるため、先に読む。
        planned = front is not None and events.last("system.restarting", None) > events.last("conversation.started", front.id)
        if front is None:
            self.begin()
        elif front.id not in self._halted:
            try:
                if front.unused:
                    self._reconnect(front)
                else:
                    self.resume_http(front.id)
                    report = partial(self._booted, front, planned)
            except Exception:  # begin と同じ。前回の AI を使えなくても、別の AI には替えない。
                with self.tasks.events.settle():
                    self.tasks.events.emit("supervisor.resume_failed", conversation=front.id)
        self._revival = Revival(self, self._survivors, report)
        with self._lock:
            for conversation in self._active:
                if conversation.history.resident:
                    conversation.rouse()

    def settle(self) -> None:
        """操作ループから繰り返し呼ぶ。復帰の結果がそろったら表に起動を知らせる。待たずに戻る。"""
        if self._revival is not None:
            self._revival.step()

    def _booted(self, front: History, planned: bool, revived: str, failed: bool) -> None:
        """再開した表に、起動と、ワーカーとレビュワーの復帰の結果を知らせる。返答は待たない。

        異常終了を繰り返しても AI を呼び続けないように、前の通知から何も答えていなければ送らない。
        再起動の操作の後は、通知を受けた統括がその返答の途中で再起動したときにも続けられるように、必ず送る。
        復帰できなかった会話は終了し、次の起動では対象にならないため、あれば必ず送る。
        """
        if not planned and not failed and any(key(m.metadata) == BOOT for m in front.unanswered()):
            return
        cause = "再起動の操作" if planned else "停止か異常終了の後の起動"
        text = (f"ランタイムが起動し、表の {front.number} を再開しました（{cause}）。"
                f"起動時のコミット: {version() or '不明'}。"
                "反映した版と未完了のタスクを確認し、残りだけを進めてください。" + revived)
        jobs = self._mcp.jobs
        stopped = jobs.stopped()  # ジョブのロックを先に取る。
        with self._lock, suppress(RuntimeError):  # 再開の直後に接続が終了した。
            target = self._target(front.id, http=True)
            left = self._orphans(stopped)
            numbers = [job.number for job in left]
            self._telling.update(numbers)
            _, result = target.submit(text + cut_jobs(left, owner=True), notification=True, metadata={"kind": "boot"},
                                      done=lambda: jobs.noticed(numbers))
            result.add_done_callback(lambda _: self._telling.difference_update(numbers))

    def _intend(self, identifier: str, *, stopped: bool) -> None:
        """会話を明示的に止めたか、止めた後に再開したかを残す。"""
        self.tasks.events.put("intent", identifier, dict(id=identifier, stopped=stopped))
        (self._halted.add if stopped else self._halted.discard)(identifier)

    def _switch(self, front: str) -> None:
        self.tasks.events.put("supervisor", "current", dict(front=front))
        self._front = front
        self.start_failure = ""  # ユーザーが先に起動した。

    def _count(self, role: str) -> int:
        return sum(h.role == role for h in self._history.values())

    def start(
        self, role: str, provider: str, cwd: Path, *, allowed: frozenset[str], task: str = "",
    ) -> Conversation:
        return self._start(role, provider, cwd, allowed, task)

    def start_http(
        self, role: str, task: str, *, provider: str, model: str = "", effort: str = "",
        title: str = "", instructions: str = "", tools: Set[str] = frozenset(),
    ) -> History:
        """操作ループからだけ呼ぶ。一件ずつ起動するので、割り当てた番号はほかの起動と重ならない。

        title・instructions・tools は名無しだけに使う。tools のうち、その AI で使えないものは渡さない。
        """
        if provider not in HTTP_PROVIDERS:
            raise AccessDenied("HTTP から起動できない AI です")
        able = adaptors.capability(provider)
        self._check_startable(provider)
        allowed = _http_tools(role, able.tools)
        if role == ANONYMOUS:
            allowed &= tools
        self._check_task(role, task)  # 場所を作る前に、番号を確かめる。
        with self._lock:
            identifier, number = self._assign(role, task)
        try:
            return self._start(role, provider, self.places.prepare(role, number), allowed, task,
                               identifier, model, effort, title, instructions).history
        except BaseException:
            self.places.discard(role, number)
            raise

    def start_successor(self) -> History:
        """選んだ AI の統括を起動する。選んでいないか表と同じ AI なら、表の設定を引き継ぐ。"""
        with self._lock:
            front, provider = self._history[self._front], self._next
        if provider and provider != front.provider:  # モデルとエフォートの名前は AI ごとに違う。
            return self.start_http("supervisor", "", provider=provider)
        return self.start_http("supervisor", "", provider=front.provider,
                               model=front.connection.model, effort=front.connection.effort)

    def choose_next(self, provider: str) -> None:
        """次からの交代で新しく起動する統括の AI を選ぶ。起動も交代も始めず、動いている会話は変えない。"""
        if not self.startable(provider, adaptors.capability(provider)) or which(provider) is None:
            raise Unsupported("この AI は今は起動できないため選べません")
        with self._lock:
            if provider != self._next:
                with self.tasks.events.batch():
                    self.tasks.events.put("next", "supervisor", dict(provider=provider))
                    self.tasks.events.emit("supervisor.next")
                self._next = provider

    def _check_task(self, role: str, task: str) -> None:
        if role not in ROLES:
            raise ValueError("不明な役割です")
        if role in ("worker", "reviewer"):
            if not task or self.tasks.get(task).completed:
                raise ValueError("進行中のタスクを指定してください")
        elif task:
            raise ValueError("タスクの指定はワーカーとレビュワーだけです")

    def _connect(
        self, role: str, provider: str, cwd: Path, allowed: frozenset[str], origin: Callable[[], History | None],
        state: Path | None, connection: Connection, system: str = "",
    ) -> tuple[Adaptor, Connection]:
        """接続だけを行い、残す情報と一緒に返す。

        state を渡す HTTP の会話だけ、利用者の設定から隔離して再開用に記録する。作業場所はほかの会話と共有し得るため、
        会話を見分けるものとしては state を使う。
        """
        def caller() -> str | None:
            history = origin()
            return history.id if history else None

        ai: Adaptor | None = None

        def hear(event: Event) -> None:
            if (history := origin()) is not None:
                if event.kind == "given":
                    if ai is not None and ai.given is not None:
                        history.give("tools", ai.given)
                    return
                history.hear(event.kind, event.text, event.item, event.ok, event.shell, event.arguments, event.data)
                if event.kind == "status" and ai is not None:
                    now = ai.status()
                    history.use(now.context_used, ai.measured(now.model), now.model)
                if ai is not None and role in ("worker", "reviewer", PARTNER):
                    history.keep(ai.begun())  # 最初の長い返答の途中でランタイムが終わっても、文脈を引き継ぐ。

        try:
            ai = adaptors.start(
                provider, self._mcp, cwd, allowed=allowed, safe_mode=state is not None,
                owner=lambda: self._notice(origin()), caller=caller,
                options=Options(connection.model, connection.effort, connection.session,
                                state, hear, system, sized=role != PARTNER),
            )
        except SubprocessError:
            # 起動前の確認コマンドの失敗。CLI の出力を伝えず、操作ループも止めない。
            raise OSError("AI の起動前の確認に失敗しました") from None
        return ai, replace(connection, tools=tuple(sorted(allowed)), process=_identity(ai.pid))

    def _prompts(self) -> Prompts:
        return Prompts(self.places.root, self.peer_names, self.host)

    def _prompt(self, role: str, allowed: frozenset[str], number: str) -> str:
        return f"{self._prompts().role(role, allowed)}\n\n{self._listing(self.refresh(), role, number, allowed)}"

    def _start(
        self, role: str, provider: str, cwd: Path, allowed: frozenset[str], task: str,
        identifier: str = "", model: str = "", effort: str = "", title: str = "", instructions: str = "",
    ) -> Conversation:
        """identifier は HTTP の会話だけに渡す、割り当てる予定の会話 ID。title と instructions は名無しの作成元が決めたもの。"""
        allowed = frozenset(allowed)
        prompt = instructions if role == ANONYMOUS else self._prompt(role, allowed, task)
        self._check_task(role, task)
        usual = self.tasks.get(task).work.worker_effort if role == "worker" else _EFFORTS[role]
        model = model or adaptors.default_model(provider)
        effort = effort or adaptors.implied(provider, model) or self.catalog.fit(provider, model, usual)
        history = None
        ai, connection = self._connect(role, provider, cwd, allowed, lambda: history,
                                       self.places.state(provider) if identifier else None,
                                       Connection(model, effort))
        with self._lock, _stopping(ai):
            previous = self._front
            if identifier and identifier != self._assign(role, task)[0]:
                raise RuntimeError("起動の間に会話の番号が使われました")
            history = self._register(role, provider, task, http=bool(identifier), connection=connection)
            if title:
                history.entitle(title)
            if role != ANONYMOUS:
                prompt += duty(history, self.places)
            conversation = self._converse(ai, history, "", cwd, instructions=prompt)
            self._active.append(conversation)
            succeeded = previous not in ("", self._front)
        if succeeded:
            self.announce()
        return conversation

    def _check_front(self, history: History) -> None:
        """表が動いている間と交代中は、表でない統括を再開させない。ロックを取ってから呼ぶ。"""
        if history.role != "supervisor" or history.number == self._front:
            return
        front = self._history.get(self._front)
        if self._handover is not None:
            raise ValueError(f"統括の交代中のため、表でない統括は再開できません。今の表は {self._front} です")
        if front is not None and front.running:
            raise ValueError(f"今の表の {self._front} が動いているため、表でない統括は再開できません")

    def resume_http(self, identifier: str, *, model: str = "", effort: str = "") -> History:
        """終了した会話を、同じ番号と履歴で続ける。発言は送らない。操作ループからだけ呼ぶ。

        ツールは、役割に許可するツールのうち、以前に許可したものだけを渡す。
        """
        with self._lock:
            history = self._history[identifier]
            if not history.http:
                raise AccessDenied("HTTP から内部会話は再開できません")
            if history.running:
                raise ValueError("会話は起動しています")
            self._check_front(history)
        saved = history.connection
        if not history.resumable or history.provider not in HTTP_PROVIDERS:
            raise ValueError("再開に必要な記録がありません。新しい会話を起動してください")
        self.refresh()
        role = history.role
        # ジョブの終了通知はジョブのロックの中でここのロックを取るため、先に読む。
        missed, stopped = self._mcp.jobs.missed(identifier), self._mcp.jobs.stopped(identifier)
        self._check_task(role, history.number if role in ("worker", "reviewer") else "")
        if not effort:
            effort = saved.effort
            if model:  # 新しいモデル名の末尾の指定は、前回の値に優先する。
                effort = adaptors.implied(history.provider, model) or self.catalog.fit(history.provider, model, effort)
        connection = replace(saved, model=model or saved.model, effort=effort)
        if role == PARTNER:
            self.partners.resume(history, connection)
            return history
        ai, connection = self._rejoin(history, connection)
        with self._lock, _stopping(ai):
            self._check_front(history)  # 接続の間に表が替わっていれば、何も記録せずに接続を止める。
            previous = self._front
            history.connection = connection
            self._enter(history)
            replies = self._missed(lambda sender: sender is history)
            # 覚え書きを頼まれた後に交代しなかった表。覚え書きと、その後に答えた発言。
            note, left = history.left()
            noted = [note, *(m for m in left if m.id > note.id and m.status == "completed")] if (
                note and self._front == history.number) else []

            def told() -> None:
                # 統括の分は、交代しても漏れないように概要で伝えるまで残す。
                if role != "supervisor":
                    self._mark(replies)
                    self._mcp.jobs.noticed(missed)  # 次に復帰したときに重ねて伝えない。
                self._mcp.jobs.noticed([job.number for job in stopped])
                if noted:
                    history.hand(noted[0])  # ユーザーが続けるので、古い覚え書きを後の後任に渡さない。

            room = self.places.room(role, history.number)
            prefix = "" if role == ANONYMOUS else resumed(
                history, self._front, missed, stopped, replies, noted, self.places)
            self._active.append(self._converse(ai, history, prefix, room, told))
        if previous != self._front:
            self.announce()
        return history

    def _permitted(self, history: History) -> frozenset[str]:
        """再開時は役割に許可するツールのうち、以前に許可したものだけを渡す。"""
        before = frozenset(history.connection.tools)
        return _http_tools(history.role, before) & before

    def _rejoin(self, history: History, connection: Connection) -> tuple[Adaptor, Connection]:
        """以前のセッションに、同じ作業場所でつなぎ直す。発言は送らず、会話の記録も変えない。

        モデルを指定せずに起動した会話は、最後に実際に使ったモデルに決める。分からなければ指定せず、CLI に任せる。
        """
        connection = replace(connection, model=connection.model or history.used())
        allowed, system = self._permitted(history), ""
        if history.role == PARTNER:
            system = f"{self._prompt(PARTNER, allowed, history.number)}{duty(history, self.places)}\n\n{self.partners.persona(history.number)}"
        return self._connect(history.role, history.provider, self.places.prepare(history.role, history.number),
                             allowed, lambda: history, self.places.state(history.provider), connection, system)

    def _listing(self, setup: Setup, role: str, number: str, allowed: Collection[str]) -> str:
        """登録プロジェクトと外付けコマンド、PC 操作の案内。まとめて比べ、変わったときだけ知らせる。"""
        return self._prompts().listing(setup, role, allowed, self.commands.given(role, number), self.commands.computer_use(role, number))

    def _lister(self, history: History) -> Callable[[], str]:
        return lambda: self._listing(self.setup, history.role, history.number, history.connection.tools)

    def _vacate(self, history: History) -> Callable[[], None] | None:
        return partial(self.places.discard, history.role, history.number) if history.http else None

    def _converse(
        self, ai: Adaptor | None, history: History, prefix: str, cwd: Path,
        told: Callable[[], None] = lambda: None, instructions: str = "",
    ) -> Conversation:
        rest = None
        if history.role in _RESTING and history.http:
            rest = Rest(lambda: self._wake(history), lambda: self._recall(history))
        elif history.role == PARTNER:
            rest = Rest(lambda: self.partners.connect(history), lambda: self._recall(history), kept=True,
                        tell=partial(self.partners.tell, history))
        return Conversation(ai, history, prefix, self._vacate(history), cwd, self.files, told, self._learn(history.provider),
                            self._reading.start, rest, instructions, listing=self._lister(history), compose=self.composer(history))

    def composer(self, history: History) -> Callable[[Message], Composed]:
        return partial(notices.compose, self, history)

    def restore(
        self, history: History, recall: Callable[[], tuple[str, Callable[[], None]]], *, waking: bool,
    ) -> Conversation:
        """前回の終了まで動いていた会話の受付を再開する。最初の発言まで AI にはつながず、発言も送らない。

        ツールは手動の再開と同じ。最初の返答の前に途切れてセッションがなければ、同じ番号で新しいセッションにつなぎ、
        役割の指示を最初の発言に添える。
        """
        if history.provider not in HTTP_PROVIDERS:
            raise ValueError("再開に必要な記録がありません")
        room, allowed = self.places.room(history.role, history.number), self._permitted(history)

        def instruct() -> str:
            return "" if history.connection.session else (
                self._prompt(history.role, allowed, history.number) + duty(history, self.places))

        rest = Rest(lambda: self._wake(history), recall, True, self._gate, instruct)
        with self._lock:
            self._enter(history)
            conversation = Conversation(None, history, "", self._vacate(history), room, self.files, lambda: None,
                                        self._learn(history.provider), self._reading.start, rest, listing=self._lister(history), compose=self.composer(history))
            self._active.append(conversation)
            history.rouse("waking" if waking else "asleep")
        return conversation

    def _wake(self, history: History) -> Adaptor:
        ai, connection = self._rejoin(history, history.connection)
        history.reconnect(connection)
        return ai

    def _recall(self, history: History) -> tuple[str, Callable[[], None]]:
        if history.role == ANONYMOUS:
            return "", lambda: None
        # ジョブの終了通知はジョブのロックの中でここのロックを取るため、先に読む。
        missed, stopped = self._mcp.jobs.missed(history.id), self._mcp.jobs.stopped(history.id)
        with self._lock:
            replies = self._missed(lambda sender: self._same(sender, history))

        def told() -> None:
            self._mark(replies)
            self._mcp.jobs.noticed([*missed, *(job.number for job in stopped)])

        return recalled(history, missed, stopped, replies, self.composer(history)), told

    def _reconnect(self, history: History) -> None:
        """一度も使っていない表を、同じ番号・AI・設定のまま新しいセッションで起動する。発言は送らない。

        ツールは再開と同じく、役割に許可するツールのうち、以前に許可したものだけを渡す。
        """
        saved = history.connection
        if not history.http:
            raise ValueError("起動に必要な記録がありません")
        self._check_startable(history.provider)
        allowed = self._permitted(history)
        prompt = self._prompt(history.role, allowed, history.number)
        room = self.places.prepare(history.role, history.number)
        try:
            ai, connection = self._connect(history.role, history.provider, room, allowed, lambda: history,
                                           self.places.state(history.provider), saved)
            with self._lock, _stopping(ai):
                history.connection = connection
                self._enter(history)
                self._active.append(self._converse(ai, history, "", room,
                                                   instructions=prompt + duty(history, self.places)))
        except BaseException:
            self.places.discard(history.role, history.number)
            raise

    def _learn(self, provider: str) -> Callable[[list[Model]], None]:
        return lambda models: self.catalog.keep(provider, models)

    def _notice(self, origin: History | None, label: str = "") -> Notify | None:
        """label は、ランタイムがこの会話のために始めたジョブの説明。"""
        if origin is None:
            return None
        with self._lock:
            owner = _job_owner(origin, self._front)

        def notify(number: int, code: int) -> None:
            with self._lock:
                target = self._target(self.latest(owner or self._front), http=origin.http)
                metadata = JobEnded(kind="job", job=number, returncode=code)
                if label:
                    metadata["label"] = label
                target.submit("", notification=True, metadata=metadata)

        return notify

    def _assign(self, role: str, task: str) -> tuple[str, str]:
        """次に起動する会話の ID と番号。パートナーでは task に個体の id を渡す。ロックを取ってから呼ぶ。"""
        if role == PARTNER:
            return f"P{self._count(role) + 1}", task
        if kind := {"chat": "C", "supervisor": "SV", ANONYMOUS: "AN"}.get(role):
            number = f"{kind}{self._count(role) + 1}"
            return number, number
        return f"A{len(self._history) + 1}", task

    def _register(
        self, role: str, provider: str, task: str, *, http: bool, connection: Connection = Connection(),
    ) -> History:
        identifier, number = self._assign(role, task)
        history = History(self.tasks.events, identifier, number, role, provider, http=http,
                          connection=connection, details=self._details)
        self._enter(history)
        self._history[identifier] = history
        return history

    def enroll(self, partner: str, provider: str, connection: Connection) -> History:
        """パートナーの新しい会話を記録する。つなぐのは後。ロックを取ってから呼ぶ。"""
        tools = _http_tools(PARTNER, adaptors.capability(provider).tools)
        return self._register(PARTNER, provider, partner, http=True, connection=replace(connection, tools=tuple(sorted(tools))))

    @staticmethod
    def _same(one: History, other: History) -> bool:
        """同じ会話か、同じパートナーの会話か。"""
        return one is other or one.role == other.role == PARTNER and one.number == other.number

    def latest(self, identifier: str) -> str:
        """パートナーの前の会話なら、同じ個体の今の会話。ほかはそのまま。"""
        history = self._history[identifier]
        return self.partners.current(history.number) if history.role == PARTNER else identifier

    def _enter(self, history: History) -> None:
        """起動または再開した会話を記録する。ロックを取ってから呼ぶ。"""
        def start() -> None:
            history.start()
            if history.id in self._halted:
                self._intend(history.id, stopped=False)

        front = self._history.get(self._front)
        if (history.role == "supervisor" and front and front is not history and not front.running
                and self._handover is None and (front.http or not history.http)):
            # 表が終了していれば、起動した統括が表と未完了分を引き受ける。
            self._succeed(history.number, start)
        else:
            with self.tasks.events.batch():
                start()
                if history.role == "supervisor" and not self._front:
                    self._switch(history.number)
        if self._lost == history.number:
            self._lost = ""  # 再開した表を、終了したものとして交代させない。

    def _succeed(self, number: str, start: Callable[[], None] | None = None) -> None:
        """表と、前任や終了済みの統括の未完了分を一度に移す。報告の宛先と配信状態は変えない。"""
        def switch() -> None:
            if start:
                start()
            self._switch(number)
            self.tasks.events.emit("supervisor.switched", conversation=number)

        ended = frozenset(t.supervisor for t in self.tasks.snapshot() if not t.completed
                          and not ((h := self._history.get(t.supervisor)) and h.running))
        self.tasks.handover(self._front, number, ended=ended, switch=switch)
        self._handover = None

    def histories(self, identifiers: frozenset[str] | None = None) -> list[dict[str, object]]:
        """identifiers を渡すと、その会話だけ。"""
        return self._items({t.number: t for t in self.tasks.snapshot()}, lambda h: identifiers is None or h.id in identifiers)

    def _items(self, tasks: dict[str, Task], wanted: Callable[[History], bool]) -> list[dict[str, object]]:
        with self._lock:
            return [h.item({"title": t.title, "supervisor_id": t.supervisor} if (t := tasks.get(h.number)) else None)
                    for h in self._history.values() if wanted(h)]

    def overview(self, changed: set[str] | None) -> tuple[dict[str, object], list[dict[str, object]], list[Task]]:
        """統括の様子と、画面に渡す会話とタスク。changed を渡すとその番号の分だけで、対象から外れたものも含める。

        会話の項目には担当タスクの名前と統括が入るので、タスクが変わったら、そのワーカーとレビュワーも入れる。
        """
        tasks = {t.number: t for t in self.tasks.snapshot()}
        chosen = {n for n, t in tasks.items() if (not t.completed if changed is None else n in changed)}
        with self._lock:
            leading = self._leading()
        partners = self.partners.conversations()
        conversations = self._items(tasks, lambda h: h.number in chosen or (
            h.id == leading["front_id"] or h.id in partners or h.shown() if changed is None else h.id in changed))
        linked = chosen | {n for number in chosen for n in tasks[number].work.after}
        return leading, conversations, [t for n, t in tasks.items() if n in linked]

    def links(self) -> dict[str, str]:
        """動いている会話の番号と link。"""
        with self._lock:
            return {history.id: history.link for history in self._history.values() if history.running}

    def history(self, identifier: str) -> History:
        with self._lock:
            return self._history[identifier]

    def every(self) -> list[History]:
        with self._lock:
            return list(self._history.values())

    def archive(self, identifier: str, archived: bool) -> None:
        history = self.history(identifier)
        if not history.http:
            raise AccessDenied("HTTP から内部会話は操作できません")
        if history.role not in _RESTING:
            raise ValueError("アーカイブできるのはチャットと名無しだけです")
        history.archive(archived)

    def reside(self, identifier: str, resident: bool) -> None:
        """名無しを、返答のたびに休止しないようにするか、戻す。休止中ならすぐにつなぎ直し、終わっていれば再開の後に効く。"""
        with self._lock:
            history = self._history[identifier]
            if not history.http:
                raise AccessDenied("HTTP から内部会話は操作できません")
            if history.role != ANONYMOUS:
                raise ValueError("休止しないようにできるのは名無しだけです")
            history.reside(resident)
            if resident:
                for conversation in self._active:
                    if conversation.history is history:
                        conversation.rouse()

    def track(
        self, identifier: str, name: str, arguments: object, key: str = "", data: object = None,
    ) -> Callable[..., None] | None:
        with self._lock:
            history = self._history.get(identifier)
        return history.tool(name, arguments, key, data) if history else None

    def _target(self, identifier: str, *, http: bool) -> Conversation:
        history = self._history[identifier]
        if http and not history.http:
            raise AccessDenied("HTTP から内部会話は操作できません")
        for call in self._active:
            if call.history is history and call.running():
                return call
        raise RuntimeError(f"{identifier} は起動していません")

    def upload(self, identifier: str, name: str, size: int) -> str:
        with self._lock:
            target = self._target(identifier, http=True)
        return self.files.begin(target.history.id, name, size)

    def collect(self, sender: History, path: str) -> str:
        """送り元の会話が作ったファイルの控えを取る。担当の場所と登録プロジェクトに限る。"""
        with self._lock:
            target = self._target(sender.id, http=False)
        roots = [Path(project["path"]) for project in self.setup.projects]
        # ワーカーは自分のタスク、統括はすべてのタスクの保存先も渡せる。
        shared = dict(worker=[self.places.kept("worker", sender.number)],
                      supervisor=[self.places.tasks, self.places.tmp]).get(sender.role, [])
        return self.files.collect(sender.id, path, target.cwd, roots, sender.current(), shared)

    def post(self, identifier: str, text: str, files: Sequence[str] = ()) -> dict[str, object]:
        with self._lock:
            target = self._target(identifier, http=True)
            number, _ = target.submit(text, files=self.files.select(target.history.id, files))
            return dict(conversation=target.history.id, message=number)

    def steer(self, identifier: str, number: int, text: str) -> int:
        with self._lock:
            return self._target(identifier, http=True).steer(number, text)

    def stop_http(self, identifier: str) -> None:
        with self._lock:
            target = self._target(identifier, http=True)
            handover = self._handover
            if handover is not None and handover.previous != target.number:
                handover = None
            if target.role not in (*_RESTING, PARTNER):
                # 止める途中でランタイムが落ちても、次の起動で再開しない。
                with self.tasks.events.batch():
                    self._intend(identifier, stopped=True)
                    if handover is not None:
                        self.tasks.events.emit("supervisor.handover_cancelled", conversation=identifier)
            if handover is not None:
                self._handover = None  # 止めた表を後任に替えない。覚え書きは次の統括のために残す。
        target.stop("stopped")
        if handover is not None and handover.target.running():
            handover.target.stop()
        self.reap()

    def _supervisor(self, number: str, *, http: bool = False) -> Conversation:
        history = self._history.get(number)
        if history is None or history.role != "supervisor":
            raise RuntimeError(f"{number or '表の統括'} は起動していません")
        return self._target(number, http=http)

    def request(self, text: str) -> Future[str]:
        with self._lock:
            return self._supervisor(self._front).send(text)

    def _work(self) -> list[Task]:
        return [t for t in self.tasks.snapshot() if t.supervisor == self._front and not t.completed]

    def _results(self) -> list[tuple[Task, History | None, Message | None]]:
        """表が受け持つ、依頼元に返送できていない結果と、返送を試みた発言。ロックを取ってから呼ぶ。

        完了したタスクの担当は交代で移らないため、終了した統括の分も表が受け持つ。同じ表には重ねて伝えないが、
        交代した後と、返送し直してまた失敗した後は、もう一度伝える。パートナーの分は、次につながったときに自動で
        届けるので、AI に渡した後に失敗したか、届いたか分からないものだけを伝える。
        """
        found = list[tuple[Task, History | None, Message | None]]()
        for task in self.tasks.snapshot():
            if not task.completed or not task.chat or task.returned or task.return_unneeded:
                continue
            owner, chat = self._history.get(task.supervisor), self._history.get(task.chat)
            if task.supervisor != self._front and owner and owner.running:
                continue
            message = None
            if chat and chat.role == PARTNER:
                chat, message = next(((h, m) for h in reversed(self._history.values()) if self._same(h, chat)
                                      and (m := h.delivery(task.result_key))), (chat, None))
                if message is None or not message.sent:
                    continue
            elif chat:
                message = chat.delivery(task.result_key)
            if message and message.status == "pending":
                continue  # 返送の途中
            if self.tasks.noticed(task.number) != (self._front, message.id if message else 0):
                found.append((task, chat, message))
        return found

    def work(self) -> list[Task]:
        """表の未完了分を、以前の宛先への報告本文も含めて返す。"""
        with self._lock:
            return self._work()

    def announce(self) -> None:
        """交代した表に概要を伝える。引き継ぐものがなければ動かさない。失敗したら brief で送り直せる。"""
        with suppress(RuntimeError):
            self._tell(required=False)

    def brief(self, *, http: bool = False) -> Future[str]:
        """明示されたときだけ表に概要を伝える。報告の配信とは別扱い。"""
        result = self._tell(required=True, http=http)
        assert result is not None
        return result

    def _tell(self, *, required: bool, http: bool = False) -> Future[str] | None:
        # ジョブの終了通知はジョブのロックの中でここのロックを取るため、先に読む。
        jobs = self._mcp.jobs
        missed, stopped = jobs.missed(), jobs.stopped()
        with self._lock:
            target = self._supervisor(self._front, http=http)
            name = f"{target.number} {HANDOVER}"
            if (pending := self.sending(name)) is not None:
                return pending
            # 伝え終えるまで前任の履歴に残るため、送信に失敗しても次の概要に同じ内容が載る。
            ended = [(h, *h.left()) for h in self._history.values() if h.role == "supervisor" and not h.running]
            notes = [(h, note) for h, note, _ in ended if note]
            left = [(h, message) for h, _, messages in ended for message in messages]
            tasks = self._work()
            # 終了したワーカーは再開されるとは限らないため、担当する未完了タスクの分は表にも伝える。
            numbers = {t.number for t in tasks}
            replies = self._missed(lambda sender: sender.role == "supervisor" or (
                sender.role == "worker" and not sender.running and sender.number in numbers))
            results = self._results()
            orphans = self._orphans(stopped)
            # 自分の発言は、後任にも伝わるように伝達済みにしない。
            own = target.history.lost()
            if not (required or tasks or notes or left or missed or orphans or replies or results):
                return None

            def told() -> None:
                # 覚え書きを残す間は後続の発言も残るため、中断しても漏れないように最後に閉じる。
                for history, message in [*left, *notes]:
                    history.hand(message)
                self._mark(replies)
                self.tasks.notice([(t.number, m.id if m else 0) for t, _, m in results], target.number)
                jobs.noticed([*missed, *(job.number for job in orphans)])

            text = _brief(target.history, tasks)
            if left:
                text += "\n確認が必要な前任の発言: " + "、".join(
                    refer(h, m, self.files.attached(h.id, m.id)) for h, m in left)
            if own:
                text += ("\n異常終了で途切れた、この会話の発言: "
                         + "、".join(refer(target.history, m) for m in own))
            if replies:
                text += UNRETURNED + "、".join(unreturned(h, m) for h, m, _ in replies)
            if results:
                text += UNSENT + "、".join(
                    f"{t.number}: " + (unreturned(h, m) if h and m else f"{t.chat} に未送信")
                    for t, h, m in results)
            if missed:
                text += UNTOLD + "、".join(f"#{number}" for number in missed)
            text += cut_jobs(orphans, owner=True)
            text += ("\n\n報告は GET /tasks/{id} で読み、その round を POST receive で受領してください。"
                     "前任の発言は、履歴の全件ではなく GET /conversations/{id}/messages?message=3,5 のように上に載った番号だけを指定して読み、"
                     "タスクと実際の状態から残りだけを引き受けてください。"
                     "回答済みでも作業が残っていることがあります。済んだ操作は繰り返さないでください。"
                     "動いているワーカーとジョブはそのまま使ってください。")
            metadata = Briefed(kind="brief")
            if notes:
                metadata["notes"] = [{"conversation": history.id, "message": note.id} for history, note in notes]
            _, result = target.submit(text, notification=True, metadata=metadata, done=told)
            self._sending[name] = result
            return result

    def reap(self) -> None:
        with self._lock:
            ended = [c for c in self._active if not c.running()]
            for conversation in ended:
                self._active.remove(conversation)
                conversation.history.stop(conversation.ending)
                # 表が先に終了しても、後任が決まるまで担当元の番号を残す。
                if conversation.number == self._front and not conversation.stopped:
                    self._lost = conversation.number
            self._sending = {n: f for n, f in self._sending.items() if not f.done()}
            for conversation in self._active:
                conversation.rest()
        for conversation in ended:
            conversation.release(wait=False)
            conversation.discard()

    def startable(self, provider: str, able: Capabilities) -> bool:
        return provider in HTTP_PROVIDERS and startable(able) and not adaptors.obstacle(provider)

    def _check_startable(self, provider: str) -> None:
        if why := adaptors.obstacle(provider):
            raise Unsupported(why)
        if not self.startable(provider, adaptors.capability(provider)):
            raise Unsupported("この AI は HTTP から起動できません")

    def obstacle(self) -> str:
        """表の統括の AI を、この PC で使えない理由。表がまだなければ、最初の統括を起動できない理由。"""
        front = self._history.get(self._front)
        return adaptors.obstacle(front.provider) if front else self.start_failure

    def settings(self, identifier: str) -> tuple[Connection, Status | None, list[Model] | None, dict[str, object]]:
        """指定した設定と、動いていれば今の状態と選べるモデル。最後は画面に出す候補で、終了した会話では再開に使う。応答は待たない。

        休止中の会話はつなぎ直さず、最後に届いた状態と控えた候補を返す。
        """
        with self._lock:
            history = self._history[identifier]
            call = next((c for c in self._active if c.history is history), None)
        # 候補を先に読み、候補だけが届いて既定の値が空の応答を返さない。
        models = call.models() if call else None
        if call and models is None and history.activity != "awake":
            models = self.catalog.models(history.provider)
        chosen, status = history.connection, call.shown() if call else None
        now = status or Status(chosen.model or history.used(), chosen.effort)
        return chosen, status, models, self.catalog.choices(history.provider, models, now.model, now.effort)

    def choose(self, identifier: str, model: str, effort: str) -> None:
        with self._lock:
            self._target(identifier, http=True).choose(model, effort)

    def state(self) -> tuple[list[dict[str, object]], dict[str, object], list[Task]]:
        self.reap()
        with self._lock:
            return [c.history.detail() for c in self._active], self._leading(), self.tasks.snapshot()

    def _leading(self) -> dict[str, object]:
        return {
            "front_id": self._front or None,
            "front_running": any(c.number == self._front for c in self._active),
            "handover": dict(successor_id=self._handover.target.number, stage=self._handover.stage)
            if self._handover else None,
            "handover_failed": self._front != "" and self._failed == self._front,
            "start_failure": self.start_failure or None,
            "next_provider": self._next or (self._history[self._front].provider if self._front else None),
        }

    def _lines(self) -> list[str]:
        words = {"asleep": " 休止中", "waking": " 復帰中"}
        return [f"{c.number} {ROLES[c.role]} ({c.provider}){words.get(c.history.activity, '')}" for c in self._active]

    def snapshot(self) -> tuple[list[Task], list[str]]:
        self.reap()
        with self._lock:
            lines = self._lines()
            if self._front:
                ended = "" if any(c.number == self._front for c in self._active) else "（終了）"
                lines.insert(0, f"統括 表: {self._front}{ended}")
            return self.tasks.snapshot(), lines

    def running(self) -> list[str]:
        self.reap()
        with self._lock:
            return self._lines()

    def close(self) -> None:
        # MCP が各接続を停止した後に、送信中の処理も回収する。
        with self._lock:
            active, self._active = self._active, []
        for conversation in active:
            conversation.close()
        self._reading.close()
        self._details.close()

    def report(self, number: str, text: str, *, http: bool = False) -> Future[str]:
        with self._lock:
            return self._deliver(self.tasks.report(number, text, http=http))

    def unconfirmed(self, key: str) -> bool:
        return any(h.unconfirmed(key) for h in self._history.values())

    def sending(self, key: str) -> Future[str] | None:
        """配信中のものだけを返す。ロックを取ってから呼ぶ。"""
        pending = self._sending.get(key)
        return None if pending is None or pending.done() else pending

    def deliver(self, number: str, *, resend: bool = False) -> Future[str]:
        """未配信の報告を送る。前回の結果が不明なら、二重になり得ることを resend で認めたときだけ送る。"""
        with self._lock:
            report = self.tasks.get(number).report
            if report is None:
                raise ValueError("報告がありません")
            if not resend and self.unconfirmed(report.key):
                raise ValueError("前回の配信結果が未確定です。届いたかを確認してください")
            return self._deliver(report)

    def _deliver(self, report: Report) -> Future[str]:
        number = report.number
        pending = self.sending(report.key)
        if pending is not None:
            return pending
        if self.tasks.get(number).delivered:
            raise ValueError("未配信の報告がありません")
        target = self._supervisor(report.supervisor, http=report.http)
        _, result = target.submit(report.text, notification=True, metadata=report.metadata,
                                  done=lambda: self.tasks.confirm_delivery(report))
        self._sending[report.key] = result
        return result
