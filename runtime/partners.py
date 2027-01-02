"""設定したパートナーの起動とつなぎ直し。会話・履歴・宛先は、ほかの役割と同じ仕組みを使う。

個体は設定のテーブル名（id）で見分け、会話の number に入れる。今の会話と、最後に適用した model・effort だけをここで記録する。
"""
import re
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any

from . import adaptors
from .adaptors.base import Adaptor, Failure, Unsupported, check_choice
from .history import Connection, History
from .icon import Icon
from .toml import only, read

if TYPE_CHECKING:
    from .config import Config
    from .conversations.manager import Conversations
    from .conversations.session import Conversation

PARTNER = "partner"  # 役割の名前
ID = "[a-z][a-z0-9_-]{0,31}"  # 大文字を許さず、会話やタスクの番号と重ならないようにする。
_ITEMS = ("name", "profile", "model", "effort", "commands")
_WAITS = 5, 30, 120  # 接続が切れてから、自動でつなぎ直すまでの秒数。使い切ったら、次の発言か再起動を待つ。
_STEADY = 300  # これだけ続いた接続の後は、つなぎ直した回数を数え直す。


class _Refused(Exception):
    """つなぎ直しても変わらない理由。画面にそのまま出す。"""


@dataclass(frozen=True)
class Definition:
    id: str
    name: str
    model: str = ""
    effort: str = ""
    persona: str = ""
    icon: Icon | None = None
    commands: object = None  # 設定に書かれたまま。検査は commands.py が行い、誤りがあっても会話は始める。
    failure: str = ""


def _text(row: dict[str, Any], name: str) -> str:
    value = row.get(name)
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise OSError(f"{name} は空でない 1 行の文字列で指定してください")
    return value


def _define(identifier: str, row: dict[str, Any], profiles: Path) -> Definition:
    found = Definition(identifier, identifier, commands=row.get("commands", []))
    try:
        found = replace(found, name=_text(row, "name"))
        only(row, _ITEMS)
        profile = _text(row, "profile")
        if not re.fullmatch(ID, profile):
            raise OSError("profile は英小文字で始まる、英小文字・数字・_・- の 32 字までで指定してください")
        model, effort = (_text(row, name) if name in row else "" for name in ("model", "effort"))
        check_choice(model, effort)
        try:
            persona = (profiles / profile / "persona.md").read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            raise OSError("人格（profile の persona.md）を読めません") from None
        if not persona:
            raise OSError("人格（profile の persona.md）が空です")
        icon = profiles / profile / "icon.png"
        data = icon.read_bytes() if icon.is_file() else b""
        return replace(found, model=model, effort=effort, persona=persona, icon=Icon("image/png", data) if data else None)
    except (OSError, ValueError) as error:
        why = str(error) if not isinstance(error, OSError) or error.errno is None else f"設定のファイルを読めません（{error.strerror}）"
        return replace(found, failure=f"{why}。パートナーの設定を直して再起動してください")


def load(config: "Config") -> tuple[list[Definition], str]:
    """設定した順の定義と、どの個体のものか決まらない誤りの理由。ファイルの指定がなければ 0 人。"""
    if config.partners is None:
        return [], ""
    try:
        found = read(config.partners)
        only(found, ("partners",))
        rows = found.get("partners", {})
        if not isinstance(rows, dict):
            raise OSError("個体ごとに [partners.<個体ID>] を書いてください。旧形式の id は見出しに移してください")
    except OSError as error:
        why = str(error) if error.errno is None else f"読めません（{error.strerror}）"
        return [], f"partners に指定したファイル: {why}"
    # chat は、外付けコマンドに渡す呼び出し元の名前（SAGISAWA_ROLE_ID）で、チャットを指す。
    named = {name: row for name, row in rows.items() if re.fullmatch(ID, name) and name != "chat" and isinstance(row, dict)}
    failure = "partners に指定したファイル: [partners.<個体ID>] の形式を確認してください。個体 ID に chat は使えません" if len(named) < len(rows) else ""
    return [_define(name, row, config.place.config / "profiles") for name, row in named.items()], failure


@dataclass
class _Partner:
    """starting の処理は別のスレッドで動き、終わりに provider か failure を入れる。会話は操作ループが作る。"""
    definition: Definition
    failure: str = ""
    starting: bool = False
    provider: str = ""  # 新しい会話の AI。作ったら空に戻す。
    tries: int = 0  # 自動でつなぎ直した回数
    due: float = 0  # 次につなぎ直す時刻。0 なら決めていない。
    since: float = 0  # 最後につながった時刻
    fresh: bool = False  # つながった後、残っていた結果をまだ届けていない


class Partners:
    """define と launch と step とユーザーの操作は操作ループから、connect と tell は会話のスレッドから呼ぶ。"""

    def __init__(self, calls: "Conversations", effort: str) -> None:
        """effort は、設定で省いたときに使う。"""
        self._calls = calls
        self._effort = effort
        self._events = calls.tasks.events
        self._saved = {row["id"]: row for row in self._events.load(PARTNER)}
        self._partners = dict[str, _Partner]()
        self._failure = ""

    def define(self, config: "Config | None") -> None:
        """設定を読み、コマンドを割り当てる。ランタイムの起動時に一度だけ、launch と、割り当てを調べる処理より先に呼ぶ。"""
        definitions, self._failure = load(config) if config else ([], "")
        for definition in definitions:
            self._partners[definition.id] = _Partner(definition, definition.failure)
            if not definition.failure:
                self._calls.commands.assign(definition.id, definition.commands, f"partners.{definition.id}.commands")

    def launch(self) -> None:
        """ランタイムの起動時に一度だけ呼ぶ。接続を待たずに戻る。"""
        for partner in self._partners.values():
            if partner.failure:
                continue
            definition = partner.definition
            if current := self.current(definition.id):
                self._restore(self._calls.history(current))
            else:
                self._prepare(partner)
        with self._calls._lock:
            active = {c.history.id for c in self._calls._active}
            for history in self._calls._history.values():
                if history.role == PARTNER and history.running and history.id not in active:
                    history.stop("finished")  # 無効にしたか、設定に誤りがある。

    def current(self, identifier: str) -> str:
        """今の会話の ID。無効にした個体では最後の会話で、まだなければ空。"""
        return str(self._saved[identifier]["conversation"]) if identifier in self._saved else ""

    def name(self, identifier: str) -> str:
        return self._partners[identifier].definition.name

    def persona(self, identifier: str) -> str:
        return self._partners[identifier].definition.persona

    def _row(self, partner: _Partner) -> dict[str, object]:
        found = partner.definition
        return dict(id=found.id, name=found.name, icon=found.icon.version if found.icon else None,
                    conversation_id=self.current(found.id) or None, starting=partner.starting, failure=partner.failure or None)

    @property
    def failure(self) -> str | None:
        """どの個体のものか決まらない、設定の誤り。"""
        return self._failure or None

    def rows(self) -> list[dict[str, object]]:
        return [self._row(partner) for partner in self._partners.values()]

    def conversations(self) -> set[str]:
        """設定で有効なパートナーの、今の会話。"""
        return {self.current(identifier) for identifier in self._partners}

    def icon(self, identifier: str) -> dict[str, object]:
        if not (icon := self._partners[identifier].definition.icon):
            raise KeyError(identifier)
        return icon.answer()

    def _save(self, definition: Definition, conversation: str) -> None:
        row = dict[str, object](id=definition.id, conversation=conversation, model=definition.model, effort=definition.effort)
        self._events.put(PARTNER, definition.id, row)
        self._saved[definition.id] = row

    def _resolve(self, definition: Definition, current: str = "") -> str:
        """model が載っている一覧から AI を決める。model を省いていれば current か、最初の統括と同じ選び方にする。読み終わるまで戻らない。"""
        reason = "model の値が、どの AI のモデルの一覧にもありません"
        usual = "" if definition.model else current or adaptors.usual()
        if usual and not definition.effort:
            return usual
        model = definition.model or adaptors.default_model(usual)
        for refresh in (False, True):
            for provider in adaptors.PROVIDERS:
                found = next((m for m in self._calls.catalog.read(provider, refresh=refresh) if model in (m.id, m.resolved)), None)
                if found is None:
                    continue
                if not definition.effort or definition.effort in found.efforts:
                    return provider
                reason = "effort の値に、このモデルが対応していません"
                break  # 後の AI にも同じ名前のモデルがあるが、書いた値で AI を替えない。
        raise _Refused(f"{reason}。パートナーの設定を直して再起動してください")

    def _choice(self, definition: Definition, provider: str) -> tuple[str, str]:
        """AI に渡す model と effort。書いた値はそのまま使い、省いたものだけを既定で補う。"""
        model = definition.model or adaptors.default_model(provider)
        return model, definition.effort or adaptors.implied(provider, model) or self._calls.catalog.fit(provider, model, self._effort)

    def _fail(self, partner: _Partner, reason: str) -> None:
        """会話の出来事にならない失敗を、画面に知らせる。"""
        partner.failure = reason
        with self._events.settle():
            self._events.emit("partner.failed")

    def _prepare(self, partner: _Partner) -> None:
        """新しい会話の AI を決め始める。決まったら step が会話を作る。"""
        partner.failure, partner.starting = "", True

        def work() -> None:
            try:
                provider = self._resolve(partner.definition)
                self._calls._check_startable(provider)
                partner.provider = provider
            except Exception as error:
                partner.starting = False
                self._fail(partner, str(error) if isinstance(error, (_Refused, Unsupported)) else "AI のモデルの一覧を読めません")

        self._calls._reading.start(work)

    def renew(self, identifier: str) -> dict[str, object]:
        """新しい会話を用意し始める。今の会話は、用意できるまで続ける。"""
        partner = self._partners[identifier]
        if partner.definition.failure:
            raise ValueError(partner.definition.failure)
        if not partner.starting:
            self._prepare(partner)
        return self._row(partner)

    def _active(self, identifier: str) -> "Conversation | None":
        current = self.current(identifier)
        return next((c for c in self._calls._active if c.history.id == current and c.running()), None)

    def _create(self, partner: _Partner) -> None:
        calls, definition, provider = self._calls, partner.definition, partner.provider
        if previous := self._active(definition.id):
            previous.stop("stopped")
            calls.reap()
        if current := self.current(definition.id):
            calls.history(current).archive(True)  # ユーザーの対応待ちも消える。
        model, effort = self._choice(definition, provider)
        with calls._lock, self._events.batch():
            history = calls.enroll(definition.id, provider, Connection(model, effort))
            self._save(definition, history.id)
        partner.provider, partner.starting, partner.tries, partner.due = "", False, 0, 0
        self._open(history)

    def _restore(self, history: History) -> None:
        """今の会話を続ける。途切れた仕事が残っていれば、ほかの発言より先に起動の通知を送る。"""
        from .revival import Left

        left = Left(self._calls, history)
        wanted = left.due() and not left.held()
        with self._calls._lock:
            self._calls._enter(history)  # 次の起動が、どの起動の後に途切れたかを見分ける。
        conversation = self._open(history)
        if wanted:
            left.notify(conversation)

    def _open(self, history: History) -> "Conversation":
        """受付を始め、発言を待たずにつなぐ。"""
        calls = self._calls
        with calls._lock:
            if not history.running:
                calls._enter(history)
            history.rouse("waking")
            conversation = calls._converse(None, history, "", calls.places.room(history.role, history.number))
            calls._active.append(conversation)
        conversation.rouse()
        return conversation

    def resume(self, history: History, connection: Connection) -> None:
        """ユーザーが止めた会話を、同じセッションで続ける。"""
        partner = self._partners.get(history.number)
        if partner is None or partner.definition.failure or history.id != self.current(history.number):
            raise ValueError("再開できるのは、設定で有効なパートナーの今の会話だけです")
        history.reconnect(connection)
        partner.failure, partner.tries, partner.due = "", 0, 0
        self._open(history)

    def connect(self, history: History) -> Adaptor:
        """設定の値が前の適用から変わっていれば、適用してからつなぐ。"""
        definition, saved = self._partners[history.number].definition, self._saved[history.number]
        if (definition.model, definition.effort) != (saved["model"], saved["effort"]):
            # 省いたままなら、今の会話の AI を続ける。使える AI が変わっても替えない。
            provider = self._resolve(definition, "" if saved["model"] else history.provider)
            if provider != history.provider:
                raise _Refused(f"model の AI が {history.provider} から {provider} に変わったため、この会話は続けられません。"
                               "「新しい会話で始める」を選ぶか、パートナーの設定を戻して再起動してください")
            model, effort = self._choice(definition, provider)
            history.reconnect(replace(history.connection, model=model, effort=effort))
            self._save(definition, history.id)
        return self._calls._wake(history)

    def tell(self, history: History, error: BaseException | None) -> None:
        """つながったか、つなげなかった理由を受け取る。CLI の文面は載せない。"""
        partner = self._partners[history.number]
        if error is None:
            partner.failure, partner.since, partner.fresh = "", monotonic(), True
            return
        if isinstance(error, (_Refused, Unsupported)):
            partner.failure, partner.tries = str(error), len(_WAITS)
        elif isinstance(error, Failure) and error.kind == "auth":
            partner.failure = str(error)
        elif isinstance(error, OSError) and error.errno is not None:
            partner.failure = f"起動に必要なファイルを読めません（{error.strerror}）"
        elif history.connection.session:
            partner.failure = ("前の続きを開けません。発言すると、もう一度つなぎます。直らなければ AI の側の記録がなくなっているため、"
                               "「新しい会話で始める」を選んでください")
        else:
            partner.failure = "AI の CLI につなげません。発言すると、もう一度つなぎます"

    def step(self) -> None:
        """操作ループから繰り返し呼ぶ。待たずに戻る。"""
        for identifier, partner in self._partners.items():
            if partner.provider:
                self._create(partner)
            conversation = self._active(identifier)
            if conversation is None:
                continue
            if partner.fresh:
                partner.fresh = False
                self._deliver(identifier)
            now = monotonic()
            if not conversation.severed():
                partner.due = 0
                if partner.tries and not partner.failure and now - partner.since >= _STEADY:
                    partner.tries = 0
            elif partner.tries < len(_WAITS):
                if not partner.due:
                    partner.due = now + _WAITS[partner.tries]
                elif now >= partner.due:
                    partner.tries, partner.due = partner.tries + 1, 0
                    conversation.rouse()
            elif not partner.failure:
                self._fail(partner, "AI の接続が繰り返し切れたため、つなぎ直すのをやめました。発言すると、もう一度つなぎます")

    def _deliver(self, identifier: str) -> None:
        """止まっている間に届かなかった、タスクの結果を届ける。"""
        from .roles import return_result

        calls = self._calls
        for task in calls.tasks.snapshot():
            chat = calls._history.get(task.chat)
            if (task.completed and not task.returned and not task.return_unneeded and chat
                    and (chat.role, chat.number) == (PARTNER, identifier)):
                try:
                    return_result(calls, task.number)
                except (RuntimeError, ValueError):
                    pass  # 届いたか分からないものは送り直さず、統括の確認に任せる。
