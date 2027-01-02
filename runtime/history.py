from collections.abc import Callable, Sequence
from concurrent.futures import Future
from collections import deque
from dataclasses import asdict, dataclass, replace
from functools import partial
from threading import Lock
from typing import Any
from uuid import uuid4

from .adaptors.base import BUILTIN, Failure
from .details import Details, Run
from .events import Events
from .metadata import BOOT, HANDOVER, NOTE, Metadata, Response, key, shown
from .shape import rename
from .steps import MAX_LABEL, MAX_STEPS, MAX_TEXT, Step, Turn, check_line, iso, label, now, shorten

_TITLE = 30  # 最初の発言から作る題の文字数
_PAGE = 50  # 経過に残さなかった実行の一覧で、一度に返す件数


def check_title(title: str) -> str:
    """AI か、名無しの作成元が付ける題。空では消さずに断る。"""
    if not (title := check_line(title, 20, "題名")):
        raise ValueError("題名が必要です")
    return title


@dataclass(frozen=True)
class Connection:
    """再開と交代で引き継ぐ情報。認証情報・役割原稿・環境変数は含めない。"""
    model: str = ""  # 指定した設定。空なら CLI の既定
    effort: str = ""
    tools: tuple[str, ...] = ()  # 許可したツール。再開時に増やさない。
    session: str = ""  # AI の返答が届くまで空
    process: str = ""  # 異常終了後に残った接続を見分ける。


@dataclass(frozen=True)
class Told:
    """コマンドを使える会話の AI に、最後に伝えた場所・登録プロジェクトの一覧・shell の説明。伝えていないか、記録がなければ空。"""
    path: str = ""  # 作業場所
    data: str = ""  # 保存先
    projects: str = ""  # 登録プロジェクトと外付けコマンドの一覧を短くした値
    shell: str = ""  # shell の説明を短くした値


@dataclass
class Message:
    id: int
    source: str
    text: str
    status: str = "pending"
    answer: str | None = None
    sent: bool = False  # AI に渡し始めたか。ランタイム内でだけ使う。
    sender: str | None = None  # 送り元の会話 ID
    handed: bool = False  # 引き継ぐ発言や覚え書きを、後任の統括に伝えた。
    metadata: Metadata | None = None  # 発言の種類と参照先
    response: Response | None = None  # この発言への返答に AI が付けた印


@dataclass(frozen=True)
class Reply:
    """会話からの依頼に対する返答を、送り元に戻したか。本文は持たない。"""
    state: str = "waiting"  # returned は送り元の履歴に載せた。missed は載せていない。unneeded は戻さない返答。
    conversation: str | None = None  # returned のときだけ、載せた会話と発言。
    message: int | None = None
    told: bool = False  # missed を、送り元か表の統括に番号で伝えた。


@dataclass
class _Use:
    """1 回のツールの実行。CLI とシェル MCP の両方から届く分を、一つにまとめる。"""
    run: Run
    shown: bool  # 経過に残した。上限を超えた分は、詳細だけを残す。
    tool: str
    arguments: object
    shell: bool
    key: str = ""  # CLI が付けた番号。シェル MCP の側で読めなければ空
    told: bool = False  # CLI から始まりか終わりが届いた
    ended: bool = False  # CLI から終わりが届いた
    called: bool = False  # シェル MCP に届いた。状態は MCP の側が決める。
    returned: bool = False  # シェル MCP の処理が終わった


def needs_reply(sender: "History", target: "History", *, failed: bool) -> bool:
    """統括は最終報告を別に受け取る。ワーカーが作業を区切るたびには動かさない。パートナーへの相談の返答は返す。"""
    return sender.role != "supervisor" or target.role == "partner" or failed


class History:
    """終了後も参照する情報。接続・役割原稿・例外は保持しない。"""

    def __init__(
        self, events: Events, identifier: str, number: str, role: str, provider: str,
        *, http: bool = False, connection: Connection = Connection(), link: str = "", archived: bool = False,
        needs_user: bool = False, title: str = "", told: Told = Told(), resident: bool = False, details: Details | None = None,
    ) -> None:
        self.connection = connection
        self.id = identifier
        self.number = number
        self.role = role
        self.provider = provider
        self.http = http
        self.link = link  # 会話ごとに変わらない識別子。番号が再利用されても別の会話と見分ける。
        self.archived = archived
        self.needs_user = needs_user  # ユーザーの返事や操作を待っているチャットかパートナー。発言や返答に残る印とは別に変わる。
        self._named = title  # AI が付けた題。なければ空
        self.told = told  # AI に最後に伝えた場所
        self.resident = resident  # 返答を終えても休止しない。
        self._events = events
        self._lock = Lock()
        self._messages = list[Message]()
        self._turns = dict[int, Turn]()
        self._replies = dict[int, Reply]()  # ほかの会話からの依頼だけにある。
        self._running = False
        self._ending: str | None = None  # 終わり方。動いている間と、分からないときは None。
        self._activity = "awake"  # AI の接続の様子。動いている会話だけで使い、保存しない。
        self._settled: dict[str, object] | None = None  # この起動の間の、最後の設定の変更の結果。保存しない。
        self._usage: dict[str, Any] = {}  # 最後に届いた文脈の使用量
        self._details = details
        self._detailed: dict[int, set[int]] | None = None  # 詳細のある実行の番号。初めて要るときに読む。
        self._uses = deque[_Use](maxlen=1000)  # 続きが届き得る実行。終わった後に届く分もあるため、古いものから忘れる。
        self._before = 0  # 今回の起動・再開の前からある発言の数
        self._added = set[int]()  # AI に渡すときに文を添えた発言。文は長いので RAM には持たない。

    @classmethod
    def restore(
        cls, events: Events, saved: dict[str, Any], messages: list[dict[str, Any]],
        connection: Connection, *, link: str, archived: bool, needs_user: bool, title: str, told: Told,
        resident: bool, usage: dict[str, Any], ended: dict[str, Any] | None, details: Details | None = None,
    ) -> "History":
        running = saved.pop("running")
        history = cls(events, saved.pop("id"), **saved, connection=connection, link=link, archived=archived,
                      needs_user=needs_user, title=title, told=told, resident=resident, details=details)
        history._running = running
        history._messages = [Message(**message) for message in messages]
        if [m.id for m in history._messages] != list(range(1, len(messages) + 1)):
            raise ValueError("発言の番号が連続していません")
        for turn in events.load(f"turn/{history.id}"):
            number = turn.pop("message")
            history._turns[number] = Turn(**turn)
        for step in events.load(f"step/{history.id}"):
            history._turns[step.pop("message")].steps.append(Step(**step))
        for reply in events.load(f"reply/{history.id}"):
            number = reply.pop("request")
            history._replies[number] = Reply(**reply)
        history._added = {added["message"] for added in events.load(f"added/{history.id}")}
        history._usage = usage
        # 不明な終わり方は書かないため、最後の終了より前の行が残っていることがある。
        if ended and not running and ended["event"] == events.trace(history.id).stopped:
            history._ending = ended["ending"]
        return history

    def _put(self, running: bool, event: str) -> int:
        with self._events.batch():
            self._events.put("conversation", self.id, dict(
                id=self.id, number=self.number, role=self.role, provider=self.provider,
                http=self.http, running=running,
            ))
            return self._events.emit(event, conversation=self.id)

    def _put_message(self, message: Message, event: str = "") -> None:
        body = {name: value for name, value in asdict(message).items()
                if value is not None or name not in ("metadata", "response")}
        with self._events.batch():
            self._events.put(f"message/{self.id}", str(message.id), body)
            if event:
                self._events.emit(event, conversation=self.id, message=message.id)

    def _put_turn(self, number: int, turn: Turn) -> None:
        self._events.put(f"turn/{self.id}", str(number), {"message": number, **turn.saved()})

    def _put_step(self, number: int, step: Step) -> None:
        self._events.put(f"step/{self.id}", f"{number}.{step.id}", {"message": number, **asdict(step)})

    def put_reply(self, number: int, reply: Reply) -> None:
        """返答を終えた後は返送の処理だけが書く。送り元の記録と一緒に確定できるように、ロックは取らない。"""
        self._events.put(f"reply/{self.id}", str(number), {"request": number, **asdict(reply)})
        self._replies[number] = reply

    def _put_connection(self, connection: Connection) -> None:
        self._events.put("session", self.id, {"id": self.id, **asdict(connection)})
        self.connection = connection

    def _put_catalog(self, *, link: str = "", archived: bool | None = None, needs_user: bool | None = None) -> None:
        """渡した項目だけを変え、変わった印ごとに知らせる。何も変わらなければ書き込まない。needs_user はチャットとパートナーだけで変わる。"""
        link = link or self.link
        archived = self.archived if archived is None else archived
        needs_user = self.needs_user if needs_user is None or self.role not in ("chat", "partner") else needs_user
        if (link, archived, needs_user) == (self.link, self.archived, self.needs_user):
            return
        with self._events.batch():
            self._events.put("catalog", self.id, dict(id=self.id, link=link, archived=archived, needs_user=needs_user))
            if archived != self.archived:
                self._events.emit("conversation.archived" if archived else "conversation.unarchived", conversation=self.id)
            if needs_user != self.needs_user:
                self._events.emit("conversation.needs_user", conversation=self.id)
        self.link, self.archived, self.needs_user = link, archived, needs_user

    def archive(self, archived: bool) -> None:
        """一覧での印だけを変える。接続・発言・記録には作用しない。アーカイブすると、ユーザーの対応待ちも消す。"""
        with self._lock:
            self._put_catalog(archived=archived, needs_user=False if archived else None)

    def reside(self, resident: bool) -> None:
        with self._lock:
            if resident != self.resident:
                with self._events.batch():
                    self._events.put("resident", self.id, dict(id=self.id, resident=resident))
                    self._events.emit("conversation.resident", conversation=self.id)
                self.resident = resident

    def entitle(self, title: str) -> None:
        """付けた題を残す。同じ題ならイベントを重ねない。"""
        with self._lock:
            if title != self._named:
                with self._events.batch():
                    self._events.put("title", self.id, dict(id=self.id, title=title))
                    self._events.emit("conversation.titled", conversation=self.id)
                self._named = title

    def settle_in(self, told: Told) -> None:
        """AI に伝えた場所を残す。作業場所が空なら伝えていない。"""
        with self._lock:
            if told.path and told != self.told:
                with self._events.settle():
                    self._events.put("room", self.id, dict(id=self.id, **asdict(told)))
                self.told = told

    def start(self) -> None:
        with self._lock:
            with self._events.batch():
                if not self.link:
                    self._put_catalog(link=uuid4().hex)
                self._put(True, "conversation.started")
                self._put_connection(self.connection)
            self._running, self._ending, self._before = True, None, len(self._messages)
            self._uses.clear()  # 新しいセッションでは、CLI が同じ番号を付け直すことがある。
            self._activity = "awake"

    def rouse(self, activity: str) -> None:
        """AI の接続を止めたか、つなぎ直しているか。会話は終わらず、発言を受け付け続ける。"""
        with self._lock:
            self._activity = activity
            with self._events.settle():
                self._events.emit(f"conversation.{activity}", conversation=self.id)

    def reconnect(self, connection: Connection) -> None:
        """休止からつなぎ直した接続を残す。"""
        with self._lock, self._events.settle():
            self._put_connection(connection)

    def keep(self, session: str) -> None:
        """再開用の番号が届いたら残す。"""
        with self._lock:
            if session and session != self.connection.session:
                with self._events.settle():
                    self._put_connection(replace(self.connection, session=session))

    def _sized(self, real: str) -> int | None:
        """残した上限。指定を替えたか、実際に使うモデル real が違うと分かれば不明とする。

        real が空か指定の名前のままなら、実際のモデルはまだ分かっていないので、指定だけを比べる。
        """
        saved = self._usage
        if not self._same():
            return None
        return saved["max"] if real in ("", self.connection.model, saved["real"]) else None

    def _same(self) -> bool:
        """残した使用量の後に、指定を替えていないか。実際に使っていたモデルの指定は、替えたことにしない。"""
        return bool(self._usage) and self.connection.model in (self._usage["model"], self._usage["real"])

    def use(self, used: int | None, size: int | None, real: str) -> None:
        """AI から届いた使用量と、モデル real の上限を残す。以後の発言に答えたかは、読むときに確かめる。"""
        with self._lock:
            sent = max((m.id for m in self._messages if m.sent), default=0)
            if size is None and (size := self._sized(real)) is not None:
                real = self._usage["real"]  # 再開後は、上限が使用量より遅れて届くことがある。
            usage = dict[str, Any](id=self.id, used=used, max=size, message=sent, model=self.connection.model, real=real)
            if used is None or usage == self._usage:
                return
            with self._events.settle():
                self._events.put("usage", self.id, usage)
            self._usage = usage

    def usage(self, real: str) -> tuple[int | None, int | None]:
        """最後に届いた使用量と、モデル real の上限。表示だけに使い、交代の判定には使わない。"""
        with self._lock:
            saved = self._usage
            # 使用量が届かないまま後の発言に答えていれば、古い値を今の値として見せない。
            if not saved or any(m.id > saved["message"] and m.status == "completed" for m in self._messages):
                return None, None
            return saved["used"], self._sized(real)

    def used(self) -> str:
        """最後に実際に使ったモデル。その後に指定を替えていれば不明とする。表示だけに使う。"""
        with self._lock:
            return str(self._usage["real"]) if self._same() else ""

    def choose(self, model: str, effort: str, applied: str) -> None:
        """変更できた設定を、再開と交代のために残す。

        applied は変更後に AI が使うエフォート。モデルに合わせて以前の指定が外れたら、それに置き換える。
        指定していなければ空のままにし、AI の既定を指定として残さない。
        """
        with self._lock, self._events.settle():
            self._put_connection(replace(self.connection, model=model or self.connection.model,
                                         effort=effort or (applied if self.connection.effort else "")))
            self._settled = dict(event_id=self._events.emit("conversation.settings", conversation=self.id), ok=True)

    def unchanged(self) -> None:
        with self._lock, self._events.settle():
            self._settled = dict(event_id=self._events.emit("conversation.settings_failed", conversation=self.id), ok=False)

    @property
    def resumable(self) -> bool:
        return self.http and not self._running and bool(self.connection.session)

    @property
    def unused(self) -> bool:
        """発言を一度も受け付けず、セッションもない。通知や未送信の発言があれば当たらない。"""
        with self._lock:
            return not (self._running or self._messages or self.connection.session)

    def _title(self) -> str | None:
        """付けた題。なければ最初のユーザーの発言の 1 行目で、通知と会話間の依頼は使わない。担当や個体の名前で分かる会話には付けない。"""
        if self.role in ("worker", "reviewer", "partner"):
            return None
        if self._named:
            return self._named
        line = next((line.strip() for m in self._messages if m.source == "user"
                     for line in m.text.splitlines() if line.strip()), "")
        return line[:_TITLE] + "…" if len(line) > _TITLE else line or None

    def detail(self) -> dict[str, object]:
        with self._lock:
            return self._detail()

    def _detail(self) -> dict[str, object]:
        return dict(id=self.id, role=self.role, provider=self.provider,
                    task_id=self.number if self.role in ("worker", "reviewer") else None,
                    partner_id=self.number if self.role == "partner" else None,
                    running=self._running, message_count=len(self._messages), resumable=self.resumable,
                    model=self.connection.model, effort=self.connection.effort,
                    writable=self.http and self._running,
                    activity=self._activity if self._running else None, link=self.link, archived=self.archived,
                    needs_user=self.needs_user, resident=self.resident, title=self._title(), ending=self._ending,
                    updated_at=max((at for m in self._recent() for t in (self._turns[m.id],)
                                    for at in (t.received_at, t.started_at, t.finished_at) if at),
                                   default=None))

    def _recent(self) -> list[Message]:
        """最後に完了した発言から後。順に答えるので、今の様子はここだけで決まる。"""
        start = next((m.id - 1 for m in reversed(self._messages) if m.status == "completed"), 0)
        return self._messages[start:]

    def _unanswered(self) -> tuple[list[Message], list[Message]]:
        """返答待ちの発言と、最後に完了した返答より後の、ユーザーの中断のほかで返答を得られなかった発言。"""
        recent = self._recent()
        return ([m for m in recent if m.status == "pending"],
                [m for m in recent if m.status in ("failed", "unknown") and self._turns[m.id].reason != "interrupted"])

    def item(self, task: dict[str, object] | None) -> dict[str, object]:
        """会話の一覧の 1 件。detail に、履歴とイベントを読まないと分からないことを足す。task は担当タスクの名前と統括。"""
        with self._lock:
            waiting, lost = self._unanswered()
            left = None
            if not self._running and (mine := [m for m in lost if m.source == "user"]):
                turn = self._turns[mine[0].id]
                left = dict(count=len(mine), first=dict(
                    id=mine[0].id, status=mine[0].status, reason=turn.reason or None, resets_at=iso(turn.resets_at),
                    received_at=turn.received_at, started_at=turn.started_at))
            trace = self._events.trace(self.id)
            return dict(
                self._detail(), waiting_message_ids=[m.id for m in waiting], bad=lost[-1].status if lost else None, left=left,
                active_at=trace.at, changed_event_id=trace.revision, started_event_id=trace.started, settled=self._settled, task=task)

    def shown(self) -> bool:
        """画面が最初に読む会話か。表の統括、未完了のタスクの会話、有効なパートナーの今の会話は、呼ぶ側で足す。"""
        with self._lock:
            if self.role == "partner" and not self._running:
                return False
            waiting, lost = self._unanswered()
            if waiting or self.needs_user:
                return True
            if self._running:
                return not self.archived or bool(lost)
            return self.role == "chat" and not self.archived and any(m.source == "user" for m in lost)

    def messages(self, numbers: list[int] | None = None) -> list[dict[str, object]]:
        """numbers を渡すとその発言だけを番号順に返す。一つでもなければ KeyError。"""
        with self._lock:
            if numbers and max(numbers) > len(self._messages):
                raise KeyError(max(numbers))
            chosen = self._messages if numbers is None else [self._messages[n - 1] for n in sorted(numbers)]
            return [dict(id=m.id, source=m.source, text=m.text, status=m.status, answer=m.answer,
                         received_at=t.received_at, started_at=t.started_at, finished_at=t.finished_at,
                         reason=t.reason or None, resets_at=iso(t.resets_at), step_count=len(t.steps), sender_id=m.sender,
                         has_added=m.sent and m.id in self._added, extra=any(s.kind in ("steer", "late") for s in t.steps),
                         reply=dict(state=r.state, conversation_id=r.conversation, message_id=r.message) if r else None,
                         **({"metadata": shown(m.metadata)} if m.metadata else {}),
                         **({"response_metadata": m.response} if m.response else {}))
                    for m in chosen for t, r in ((self._turns[m.id], self._replies.get(m.id)),)]

    def bodies(self) -> list[tuple[int, str, str, str, str]]:
        """検索に使う、発言の番号・発言元・本文・返答・受付時刻。"""
        with self._lock:
            return [(m.id, m.source, m.text, m.answer or "", self._turns[m.id].received_at) for m in self._messages]

    def prompt(self) -> dict[str, object]:
        """今のセッションに実際に渡した指示文（text）・ツールの定義（tools）・ユーザーの発言に付けた印（mark）。

        長いので RAM には持たない。記録がなければ None。
        """
        given = {saved["name"]: saved["value"] for saved in self._events.load(f"given/{self.id}")}
        return dict(text=next((saved["text"] for saved in self._events.load(f"prompt/{self.id}")), None),
                    tools=given.get("tools"), mark=given.get("mark"))

    def brief(self, system: str, told: Told) -> None:
        """接続のときに渡したシステムの指示と、その中で伝えた場所を残す。"""
        with self._lock, self._events.settle():
            self._events.put(f"prompt/{self.id}", self.id, dict(id=self.id, text=system))
        self.settle_in(told)

    def give(self, name: str, value: object) -> None:
        """AI に渡したツールの定義か、ユーザーの発言に付ける印を残す。前と同じなら書かない。"""
        body = dict(name=name, value=value)
        with self._lock, self._events.settle():
            if body not in self._events.load(f"given/{self.id}"):
                self._events.put(f"given/{self.id}", name, body)

    def added(self, number: int) -> list[str]:
        """発言に添えて AI に渡した文を、渡した順に返す。なければ空。"""
        with self._lock:
            if number > len(self._messages):
                raise KeyError(number)
            if not self._messages[number - 1].sent:
                return []  # 接続が AI に渡す前に断った。
        return next((saved["texts"] for saved in self._events.load(f"added/{self.id}")
                     if saved["message"] == number), [])

    def progress(self, number: int | None = None) -> dict[str, object]:
        """指定した発言の経過。省略したら処理中の発言で、なければ message_id は None。"""
        with self._lock:
            number = number or self._current()
            if number is None:
                return dict(conversation_id=self.id, message_id=None, status=None, draft="", steps=[], omitted_count=0, hidden_count=0)
            if number > len(self._messages):
                raise KeyError(number)
            turn, detailed = self._turns[number], self._known().get(number, set())
            message = self._messages[number - 1]
            return dict(conversation_id=self.id, message_id=number, status=message.status,
                        **({"response_metadata": message.response} if message.response else {}),
                        draft=turn.draft, omitted_count=turn.omitted, hidden_count=sum(n > MAX_STEPS for n in detailed),
                        steps=[{**rename(asdict(step), {"job": "job_id"}), "detail": step.kind == "tool" and step.id in detailed}
                               for step in turn.steps])

    def _known(self) -> dict[int, set[int]]:
        if self._detailed is None:
            self._detailed = self._details.numbers(self.id) if self._details else {}
        return self._detailed

    def execution(self, number: int, step: int, offset: int) -> dict[str, object]:
        """1 回の実行の、届いたままの記録の一部。open は、続きが届き得るか。"""
        with self._lock:
            if self._details is None or step not in self._known().get(number, set()):
                raise KeyError(step)
            run = Run(self.id, number, step)
            use = next((u for u in self._uses if u.run == run), None)
            waiting = use is not None and self._running and (
                use.called and not use.returned or self._messages[number - 1].status == "pending" and not use.ended)
        data, more, lost, pending = self._details.read(run, offset)
        return dict(data=data, more=more, lost_count=lost, open=waiting or pending)

    def blob(self, name: str, offset: int) -> dict[str, object]:
        if self._details is None:
            raise KeyError(name)
        data, more = self._details.blob(self.id, name, offset)
        return dict(data=data, more=more, lost_count=0, open=False)

    def hidden(self, number: int, after: int) -> dict[str, object]:
        """経過に残さなかった実行の一覧。"""
        with self._lock:
            if number > len(self._messages):
                raise KeyError(number)
            left = sorted(n for n in self._known().get(number, set()) if n > max(after, MAX_STEPS))
        page = [Run(self.id, number, step) for step in left[:_PAGE]]
        return dict(items=[dict(id=run.number, **self._details.head(run)) for run in page] if self._details else [],
                    more=len(left) > _PAGE)

    def accept(
        self, source: str, text: str, *, metadata: Metadata | None = None, sender: str | None = None,
        attach: Callable[[int], None] | None = None, needs_user: bool = False,
    ) -> Message:
        """attach と、発言で変わる一覧の印は、発言の記録と一緒に確定する。

        needs_user はアーカイブを外し、ユーザーの対応待ちにする。ユーザーの発言は対応待ちを消す。
        """
        with self._lock:
            message = Message(len(self._messages) + 1, source, text, metadata=metadata or None, sender=sender)
            turn = Turn(received_at=now())
            with self._events.batch():
                self._put_message(message, "message.received")
                self._put_turn(message.id, turn)
                if sender:
                    self.put_reply(message.id, Reply())
                if attach:
                    attach(message.id)
                if needs_user:
                    self._put_catalog(archived=False, needs_user=True)
                elif source == "user":
                    self._put_catalog(needs_user=False)
            self._messages.append(message)
            self._turns[message.id] = turn
            return message

    def _current(self) -> int | None:
        return next((m.id for m in self._messages if m.sent and m.status == "pending"), None)

    def current(self) -> int | None:
        """AI が処理中の発言。"""
        with self._lock:
            return self._current()

    def respond(self, needs_user: bool) -> tuple[int, Response | None]:
        """返答の印と、付けたときに変わる一覧の印をまとめて記録する。変更がなければ書き込まない。

        印を外しても、一覧の印は戻さない。
        """
        response = Response(needs_user=True) if needs_user else None
        with self._lock:
            if (number := self._current()) is None:
                raise ValueError("この会話は今、返答中ではありません")
            message = self._messages[number - 1]
            with self._events.batch():
                if response != message.response:
                    self._put_message(replace(message, response=response))
                if needs_user:
                    self._put_catalog(archived=False, needs_user=True)
            message.response = response
            return number, response

    def chosen(self, numbers: Sequence[int]) -> list[Message]:
        with self._lock:
            return [self._messages[number - 1] for number in numbers]

    def _add(self, number: int, kind: str, *, state: str = "running", **values: Any) -> Step | None:
        turn = self._turns[number]
        # 追加指示と遅れた返答は、ほかに残る場所がないため件数にかかわらず残す。
        if len(turn.steps) >= MAX_STEPS and kind in ("text", "tool"):
            turn.omitted += 1
            return None
        at = now()
        step = Step(len(turn.steps) + 1, kind, at, state, ended_at=None if state == "running" else at, **values)
        with self._events.settle():
            self._put_step(number, step)
        turn.steps.append(step)
        return step

    def _flush(self, number: int, state: str = "done") -> None:
        turn = self._turns[number]
        if turn.draft.strip():
            self._add(number, "text", state=state, text=shorten(turn.draft))
        turn.draft, turn.confirmed = "", False

    def _update(self, number: int, identifier: int, /, **changes: Any) -> None:
        with self._lock:
            self._change(number, identifier, **changes)

    def _change(self, number: int, identifier: int, /, **changes: Any) -> None:
        steps = self._turns[number].steps
        step = replace(steps[identifier - 1], **changes)
        if step.state != "running":
            step = replace(step, ended_at=now())
        with self._events.settle():
            self._put_step(number, step)
        steps[identifier - 1] = step

    def _record(self, use: _Use, source: str, kind: str, data: object) -> None:
        if self._details is not None and data is not None:
            self._known().setdefault(use.run.message, set()).add(use.run.number)
            self._details.write(use.run, source, kind, use.tool, data)

    def _use(self, tool: str, arguments: object, shell: bool, key: str) -> _Use | None:
        """新しい実行を経過に加える。中断した返答のツールは、閉じた後に始まることがある。"""
        number = self._current() or next((m.id for m in reversed(self._messages) if m.sent), None)
        if number is None:
            return None
        self._flush(number)
        # 説明とジョブの番号を引数から読むのは、引数の形が決まっているシェル MCP のツールだけにする。
        step = self._add(number, "tool", tool=shorten(tool, MAX_LABEL), **(label(arguments) if shell else {}))
        run = Run(self.id, number, step.id if step else max(MAX_STEPS, *self._known().get(number, set()), 0) + 1)
        if step is None:
            self._known().setdefault(number, set()).add(run.number)  # 次の番号と重ねない。
        use = _Use(run, step is not None, tool, arguments or {}, shell, key)
        self._uses.append(use)
        return use

    def _pair(self, tool: str, arguments: object, *, called: bool) -> _Use | None:
        """番号を読めないときに、もう一方だけに届いている、名前と引数が同じ実行を探す。一つに決まらなければ組にしない。"""
        found = [u for u in self._uses if u.shell and u.tool == tool and u.arguments == (arguments or {})
                 and not (u.told and u.called) and (u.told if called else u.called and not u.key)]
        return found[0] if len(found) == 1 else None

    def _hear_tool(self, kind: str, text: str, item: str, ok: bool, shell: bool, arguments: object, data: object) -> None:
        use = next((u for u in self._uses if item and u.key == item), None)
        if use is None and (kind == "tool" or kind == "tool_done" and text):
            use = self._pair(text, arguments, called=False) if shell else None
            use = use or self._use(text, arguments, shell, item)
        if use is None:
            return
        first = not use.told
        if kind != "tool_data":
            use.told, use.key = True, item
        if kind == "tool_done":
            use.ended = True
            if use.shown and not use.called:
                self._change(use.run.message, use.run.number, state="done" if ok else "failed",
                             **({"tool": text} if text in BUILTIN else {}))
        self._record(use, self.provider, "result" if kind == "tool_done" else "call" if first else "update", data)

    def hear(
        self, kind: str, text: str, item: str, ok: bool = True, shell: bool = False, arguments: object = None,
        data: object = None,
    ) -> None:
        """接続から届いた途中の文と、ツールの名前と成否を加える。シェル MCP に届いた実行の成否は、MCP の側で残す。"""
        with self._lock:
            number = self._current()
            if kind == "late":
                # 返答の終わりと行き違った追加指示への返答など。直前に閉じた発言に付ける。
                target = next((m.id for m in reversed(self._messages) if m.sent and m.status != "pending"), number)
                if target is not None:
                    self._add(target, "late", state="done", text=shorten(text))
                    with self._events.settle():
                        self._events.emit("message.late", conversation=self.id, message=target)
            elif number is not None and kind in ("delta", "message"):
                turn = self._turns[number]
                if turn.draft and (turn.confirmed or item != turn.item):
                    self._flush(number)
                turn.item, turn.confirmed = item, kind == "message"
                turn.draft = text if turn.confirmed else (turn.draft + text)[:MAX_TEXT]
            elif kind in ("tool", "tool_done", "tool_data"):
                self._hear_tool(kind, text, item, ok, shell, arguments, data)

    def tool(
        self, name: str, arguments: object, key: str = "", data: object = None,
    ) -> Callable[..., None] | None:
        """シェル MCP に届いた実行の開始を残し、続きを書き込む関数を返す。中断した返答のツールは、閉じた後に終わることがある。

        key は CLI が付けた番号、data は届いたままの要求。
        """
        with self._lock:
            use = next((u for u in self._uses if key and u.key == key and not u.called), None)
            if use is None and not key:
                use = self._pair(name, arguments, called=True)
            use = use or self._use(name, arguments, True, key)
            if use is None:
                return None
            use.called = True
            self._record(use, "mcp", "call", data)
            return partial(self._tell, use)

    def _tell(self, use: _Use, kind: str = "result", data: object = None, **changes: Any) -> None:
        with self._lock:
            if "state" in changes:
                use.returned = True
            if use.shown:
                self._change(use.run.message, use.run.number, **changes)
            self._record(use, "mcp", kind, data)

    def steer(self, number: int, text: str) -> int:
        """追加指示を、AI に渡す前に残す。"""
        with self._lock:
            if self._current() != number:
                raise ValueError("この発言は返答中ではありません")
            step = self._add(number, "steer", text=text)
            assert step is not None
            return step.id

    def steered(self, number: int, step: int, state: str) -> None:
        """追加指示の結果を残す。チャットに追加指示を送れるのはユーザーだけなので、伝われば対応待ちを消す。"""
        with self._lock, self._events.settle():
            self._change(number, step, state=state)
            self._events.emit("message.steered" if state == "done" else "message.steer_failed",
                              conversation=self.id, message=number)
            if state == "done":
                self._put_catalog(needs_user=False)

    def begin(self, message: Message, instructions: str = "", added: Sequence[str] = ()) -> None:
        """AI に渡す前に、発言に添える指示文とほかの文（added）も一緒に残す。保存できなければ例外になり、渡さない。"""
        with self._lock:
            turn = replace(self._turns[message.id], started_at=now())
            with self._events.batch():
                self._put_message(replace(message, sent=True), "message.started")
                self._put_turn(message.id, turn)
                if instructions:
                    self._events.put(f"prompt/{self.id}", self.id, dict(id=self.id, text=instructions))
                if added:
                    self._events.put(f"added/{self.id}", str(message.id), dict(message=message.id, texts=list(added)))
            if added:
                self._added.add(message.id)
            message.sent = True
            self._turns[message.id] = turn

    def _close(self, message: Message, status: str, reason: str = "", *, seen: bool = True) -> None:
        turn = self._turns[message.id]
        if message.answer is not None and message.answer.strip().endswith(turn.draft.strip()):
            turn.draft = ""  # 返答として残る。
        message.status, turn.reason, turn.finished_at = status, reason, now() if seen else None
        with self._events.settle():
            for use in self._uses:  # 中断などで、結果が届かなかった。
                if use.shown and use.run.message == message.id and not (use.ended or use.called):
                    self._change(use.run.message, use.run.number, state="unknown")
            self._flush(message.id, "done" if turn.confirmed else "failed")
            self._put_message(message, f"message.{status}")
            self._put_turn(message.id, turn)

    def finish(self, message: Message, result: Future[str]) -> None:
        with self._lock:
            error = None if result.cancelled() else result.exception()
            if result.cancelled() or error is not None:
                # 渡した後に接続が切れた発言は、AI が処理したかどうか分からない。
                unknown = message.sent and isinstance(error, EOFError)
                if isinstance(error, Failure) and error.delivery == "unsent":
                    message.sent = False  # 順番は来たが、接続が AI に渡す前に断った。
                reason = "closed" if error is None else str(getattr(error, "kind", "failed"))
                resets = getattr(error, "resets_at", None)
                if reason == "limit" and type(resets) is int:
                    self._turns[message.id].resets_at = resets
                self._close(message, "unknown" if unknown else "failed", reason)
            else:
                message.answer = result.result()
                self._close(message, "completed")

    def stop(self, ending: str | None = None) -> None:
        """ending は finished（ランタイムが終えた）・stopped（停止の操作）・failed（接続が自分から終わった）。

        ランタイムが終えても、今回の起動の後の最後の返答が打ち切られていれば正常とはせず、不明にする。
        """
        with self._lock:
            last = len(self._messages)
            if ending == "finished" and last > self._before and self._turns[last].reason == "closed":
                ending = None
            self._running, self._ending = False, ending
            with self._events.settle(), self._events.batch():
                number = self._put(False, "conversation.stopped")
                if ending:
                    self._events.put("ending", self.id, dict(id=self.id, event=number, ending=ending))

    @property
    def ending(self) -> str | None:
        return self._ending

    @property
    def activity(self) -> str:
        return self._activity

    def recover(self, *, rest: bool = False) -> None:
        """前回の異常終了で残った発言と会話を閉じる。発言は送り直さない。rest なら会話は終えず、休止中にする。"""
        with self._lock:
            for message in self._messages:
                if message.status == "pending":
                    self._close(message, "unknown" if message.sent else "failed", "closed", seen=False)
            left = [(number, step.id) for number, turn in self._turns.items() for step in turn.steps
                    if step.state == "running"]
            running = self._running
        for number, step in left:
            self._update(number, step, state="unknown")
        if rest:
            self._activity = "asleep"
        elif running:
            self.stop()

    @property
    def running(self) -> bool:
        return self._running

    def pending(self) -> bool:
        with self._lock:
            return any(m.status == "pending" for m in self._messages)

    def sent(self) -> bool:
        """AI に渡し始めた発言があるか。渡す前に断られた発言も含める。"""
        with self._lock:
            return any(m.sent or self._turns[m.id].started_at for m in self._messages)

    def interrupted(self, message: Message) -> bool:
        """返答を途中で止めた発言か。ユーザーが止めた過去の記録も含む。"""
        with self._lock:
            return self._turns[message.id].reason == "interrupted"

    def unanswered(self) -> list[Message]:
        """最後に終えたものより後の、返答を確認できていない発言。"""
        with self._lock:
            done = max((m.id for m in self._messages if m.status == "completed"), default=0)
            return self._messages[done:]

    def unheard(self) -> tuple[list[Message], list[Message]]:
        """最後に終えたものより後の、AI に渡していない通知と、途中で接続が切れた発言。

        ユーザーの発言と、送り元が失敗を知って送り直せる依頼や結果は、渡していなくても含めない。
        """
        with self._lock:
            done = max((m.id for m in self._messages if m.status == "completed"), default=0)
            left = [m for m in self._messages[done:] if m.status in ("failed", "unknown")]
            return ([m for m in left if not m.sent and m.source == "system" and not (m.sender or key(m.metadata))],
                    [m for m in left if m.sent and (m.status == "unknown" or self._turns[m.id].reason == "closed")])

    def cut(self) -> tuple[list[Message], list[Message]]:
        """最後に終えたものより後の、AI に渡していない通知と、ランタイムの終了などで途切れたほかの発言。

        送り元が送り直さない前提で、渡していない依頼も含める。上限などの失敗と、返答の中断は含めない。
        """
        with self._lock:
            done = max((m.id for m in self._messages if m.status == "completed"), default=0)
            left = [m for m in self._messages[done:] if m.status == "unknown" or (
                m.status == "failed" and self._turns[m.id].reason in ("closed", "wake"))]
            notices = [m for m in left if not m.sent and m.source == "system" and not (m.sender or key(m.metadata))]
            return notices, [m for m in left if m not in notices and (m.sent or key(m.metadata) != BOOT)]

    def count(self) -> int:
        with self._lock:
            return len(self._messages)

    def halted(self) -> int:
        """最後に会話が終わるまでに受け付けた発言の数。終わったことがなければ -1。"""
        if not (stopped := self._events.trace(self.id).stopped):
            return -1
        received = sum(e["type"] == "message.received" and e["conversation"] == self.id for e in self._events.after(stopped))
        return self.count() - received

    def refused(self, restarting: int) -> bool:
        """restarting 番の再起動の予約の後に、断られたコマンドや操作があるか。返答を終えていても仕事が残っている。"""
        since = str(self._events.after(restarting - 1)[0]["at"] or "")
        if self._events.last("conversation.refused", self.id) > restarting:
            return True
        with self._lock:
            return bool(since) and any(step.tool == "shell" and step.state == "failed" and step.job is None and step.at >= since
                       for turn in self._turns.values() for step in turn.steps)

    def _lost(self, message: Message) -> bool:
        """ランタイムの異常終了で閉じ、後任にも伝えていない発言か。終了時刻がないことで見分ける。"""
        turn = self._turns[message.id]
        return (message.status in ("failed", "unknown") and key(message.metadata) is None and not message.handed
                and turn.finished_at is None)

    def lost(self) -> list[Message]:
        """後の発言に答えていても、異常終了で途切れたままの発言。"""
        with self._lock:
            return [m for m in self._messages if self._lost(m)]

    def missed(self) -> list[tuple[Message, Reply]]:
        """返答か失敗を送り元に戻していない依頼。伝えたものは除く。"""
        with self._lock:
            return [(m, r) for m in self._messages if (r := self._replies.get(m.id))
                    and r.state == "missed" and not r.told]

    def close_replies(self, needed: Callable[[Message], bool]) -> None:
        """前回の終了までに返送を記録できなかった依頼を閉じる。返答は送り直さない。"""
        with self._lock:
            for message in self._messages:
                reply = self._replies.get(message.id)
                if reply is not None and reply.state == "waiting":
                    self.put_reply(message.id, Reply("missed" if needed(message) else "unneeded"))

    def worked(self) -> bool:
        """交代と起動の通知のほかに、終えた発言があるか。"""
        with self._lock:
            return any(m.status == "completed" and key(m.metadata) not in (HANDOVER, NOTE, BOOT) for m in self._messages)

    def left(self) -> tuple[Message | None, list[Message]]:
        """終了した会話から後任にまだ伝えていない、覚え書きと発言。報告の配信はタスクに残るため除く。

        発言は、最後に終えたものより後のすべてと、それより前に異常終了で途切れたもの。覚え書きを頼んだ後の分は、
        後任に任せると答えただけのことがあるため、終えていても含める。終了の直後は、受付済みの発言をまだ
        閉じている途中のことがある。
        """
        with self._lock:
            note = next((m for m in reversed(self._messages) if key(m.metadata) == NOTE and not m.handed), None)
            done = max((m.id for m in self._messages if m.status == "completed"), default=0)
            start = min(done, note.id) if note else done
            return note, [m for m in self._messages if self._lost(m) or (
                m.id > start and key(m.metadata) is None and not m.handed)]

    def hand(self, message: Message) -> None:
        """後任に伝えたことを残し、次の概要や交代で重ねて伝えない。"""
        with self._lock:
            self._put_message(replace(message, handed=True))
            message.handed = True

    def heard(self, sender: str) -> bool:
        """ランタイムが確かめた送り元から、この会話に依頼があったか。"""
        with self._lock:
            return any(m.sender == sender for m in self._messages)

    def outcome(self, number: int) -> tuple[str, str, str, bool]:
        """発言の状態・失敗の理由・返答・AI に渡し始めたか。"""
        with self._lock:
            message = self._messages[number - 1]
            return message.status, self._turns[number].reason, message.answer or "", message.sent

    def delivery(self, wanted: str) -> Message | None:
        """報告や結果を運んだ最後の発言。"""
        with self._lock:
            return next((m for m in reversed(self._messages) if key(m.metadata) == wanted), None)

    def unconfirmed(self, wanted: str) -> bool:
        """この会話に渡した報告や結果が届いたか分からないままか。"""
        with self._lock:
            return any(key(m.metadata) == wanted and m.status == "unknown" for m in self._messages)
