import json
import os
import signal
import socket
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
from socket import gethostname
from threading import current_thread, main_thread
from time import monotonic
from typing import TYPE_CHECKING
from uuid import uuid4

from . import platform, tools
from .client import NotRunning
from .config import CODE, Config, load
from .events import Events
from .jobs import Job, Jobs
from .steps import now
from .store import Store, StoreError
from .tasks import Task
from .work import UNLIMITED

if TYPE_CHECKING:
    from .api.http import Server
    from .history import History
    from .mcp import MCP
    from .config import Environment
    from .projects import Setup, Source

# 操作は一つのパケットで送り、長い返事は分割して切断まで読む。
_PACKET_SIZE = 4096
_REPLY = 5  # 再起動の前に、ツールの応答を書き終えるのを待つ秒数。AI が受け取らなければ諦める。
PERSONAL = "鍵を作る・受け取る・替える操作は、ユーザーだけが行えます。会話のコマンドからは使えません"
RESERVED = "再読込・再起動・停止と、接続の on・off は統括だけが行えます"  # ほかの会話のコマンドを断る文


def request(address: Path, command: str) -> str:
    try:
        client = platform.control(address)
    except (FileNotFoundError, ConnectionRefusedError) as error:
        raise NotRunning from error
    with client:
        client.sendall(command.encode())
        reply = bytearray()
        while packet := client.recv(_PACKET_SIZE):
            reply.extend(packet)
        if not reply:
            raise OSError("ランタイムからの返事がありません")
        return reply.decode()


@dataclass(frozen=True)
class Outcome:
    ok: bool
    text: str
    restart: tuple[str, ...] = ()  # 再起動しないと反映されない変更。reload だけが返す。


def operate(address: Path, command: str) -> Outcome:
    """stop・restart・reload か、「on <相手> …」「off <相手> …」を求める。address は Environment.control。断られたか、できなければ ok が偽。"""
    found = json.loads(request(address, command))
    return Outcome(found["ok"], found["text"], tuple(found.get("restart", ())))


def _status(
    running: list[Job], tasks: list[Task], conversations: list[str], restarting: bool,
    *, details: bool = False, failure: str = "", obstacle: str = "", peers: list[str] = [],
    lacking: Sequence[str] = (),
) -> str:
    state = "再起動待ち" if restarting else "稼働中"
    warning = f"\n設定を反映できません。最後に読めた内容を使っています: {failure}" if failure else ""
    if obstacle:
        warning += f"\n統括の AI を使えません: {obstacle}"
    if lacking:
        warning += "\n外付けコマンドの登録・割り当てに誤りがあります。" + "".join(f"\n  {line}" for line in lacking)
    talks = "".join(f"\n{line}" for line in conversations)
    entries = "".join(f"\n{task.summary(details=details)}" for task in tasks)
    commands = "".join(
        f"\n#{job.number} {job.description} ({job.cwd}) {job.command}" if details else f"\n#{job.number}"
        for job in running
    )
    others = "\n別のホスト:" + "".join(f"\n{line}" for line in peers) if peers else ""
    return (f"{state} (PID {os.getpid()}){warning}\n会話:{talks or ' なし'}\nタスク:{entries or ' なし'}"
            f"\n実行中のコマンド:{commands or ' なし'}{others}")


def _reloaded(label: str, reload: Callable[[], str]) -> tuple[bool, str]:
    try:
        return True, f"{label}: {reload()}"
    except (Exception, SystemExit) as error:  # 読んだファイルが終了を求めても、ランタイムは止めない。
        return False, (f"{label}: 反映していません\n"
                       f"  {type(error).__name__}: {error}")


class Control:
    """CLI と HTTP の操作を同じスレッドで順に処理する。"""

    def __init__(self, jobs: Jobs, mcp: "MCP", config: Config | None = None) -> None:
        """config は起動時に読んだもの。なければ、設定のファイルを使わない。"""
        from . import receivers
        from .chrome import Chrome
        from .commands import Commands
        from .computer_use import ComputerUse
        from .pc import Pc
        from .pc.shape import Shape
        from .peers.desk import Desk
        from .quotas import Quotas
        from .requests import Requests
        from .sources import Fixed, resident
        from .streaming import Streaming
        from .user import User

        self.instance = uuid4().hex
        self.jobs = jobs
        self.events = jobs.events
        self.conversations = mcp.conversations
        self.conversations.commands = Commands(config)
        self.conversations.partners.define(config)
        self.quotas = Quotas()
        self.user = User(config.place if config else None)
        name = config.link.name if config and config.link else gethostname().partition(".")[0]
        self.name = name  # このホストの名前
        self.requests = Requests(jobs.events, mcp.conversations, name)
        self.peers = Desk(mcp.conversations, self.requests, config.link if config else None, config.link_failure if config else "")
        shape = Shape(name)
        self.chrome = Chrome(name, jobs.events, shape.profile, partial(self.requests.report, "chrome"))
        accepted = frozenset(peer.name for peer in config.link.peers.values() if peer.computer_use) if config and config.link else frozenset[str]()
        self.computer_use = ComputerUse(name, jobs.events, accepted, lambda peer, target, due: self.peers.read(peer, target, "", None, due),
                                        shape.program, partial(self.requests.report, "computer_use"))
        self.streaming = Streaming(name, self.chrome, self.computer_use, self.requests, self.peers.streaming, self.peers.media, jobs.events, self.conversations)
        self.pc = Pc(shape, self.chrome, self.computer_use, self.streaming.manager)
        self.chrome.asked = partial(receivers.answer, self)
        self._mcp = mcp
        self._config = config
        self._code = Fixed(*resident())
        self.restarting = False
        self.restarting_at: str | None = None
        self.stopping = False
        self._due = 0.0  # 応答を待つのを諦める時刻。待つコマンドが終わったら決める。

    @property
    def place(self) -> "Environment | None":
        return self._config.place if self._config else None

    def start_successor(self) -> "History":
        return self.conversations.start_successor()

    def _check(self) -> None:
        """次の起動が断られる設定なら、何も止めないうちに ValueError にする。"""
        from .projects import Source, reason

        if self.place is None:
            return
        try:
            load(self.place)
            try:
                Source(self.place).load()
            except OSError as error:
                raise OSError(f"登録か実行上限: {reason(error)}") from None
        except OSError as error:
            raise ValueError(f"このままでは起動できないため、再起動を予約していません。{error}") from None

    def restart(self) -> None:
        """会話のコマンドはすぐ止め、統括の前景とランタイム自身のものが終わるのを操作ループで待つ。"""
        if self.restarting:
            return  # 予約の後に断った操作を見失わないように、最初の予約の時点を保つ。
        self._check()
        self.jobs.close()
        self.restarting, self.restarting_at = True, now()
        self.events.emit("system.restarting")
        # 統括の前景は、マージや配信の途中かもしれないため待つ。
        self.jobs.cut(lambda origin: self.conversations.history(origin).role != "supervisor")

    def restartable(self) -> bool:
        """待つコマンドが終わり、その結果も AI に返した。コマンドの終了は、再起動待ちでなくてもここで回収する。"""
        if not self.jobs.idle() or not self.restarting:
            return False
        if not self._due:
            self._due = monotonic() + _REPLY
        return not self._mcp.answering() or monotonic() >= self._due

    def reload(self) -> Outcome:
        """決まったファイルだけを読み直す。種類ごとに独立で、どれかの失敗はほかに影響しない。会話もジョブも止めない。"""
        from . import adaptors, browse
        from .commands import check

        restart = list[str]()

        def connections() -> str:
            changed = adaptors.reload()
            return f"{'・'.join(changed)} を反映しました（次に起動・再開する会話から）" if changed else "変更はありません"

        def shell() -> str:
            return "反映しました（接続中の会話も次の呼び出しから）" if self._mcp.reload() else "変更はありません"

        def projects() -> str:
            calls = self.conversations
            setup = calls.refresh()
            if calls.failure:
                raise OSError(calls.failure)
            held = f"。使用中のため変更・削除を保留した登録: {'・'.join(calls.held)}" if calls.held else ""
            workers = "なし" if setup.limits == UNLIMITED else f"ワーカー {setup.limits.workers}"
            return f"読み込みました（登録 {len(setup.projects)} 件・上限 {workers}）{held}"

        def files() -> str:
            if self.place and (found := browse.failures(self.place)):
                raise OSError("\n  ".join(found))
            return "公開範囲を確認しました"

        def link() -> str:
            if self._config is None:
                return "変更はありません"
            fresh = load(self._config.place)
            if fresh.link_failure:
                raise OSError(fresh.link_failure)
            if fresh.link == self._config.link:
                return "変更はありません"
            restart.append("接続の設定（link）")
            return "設定が変わりました。反映には再起動が必要です"

        def commands() -> str:
            if self._config is None:
                return "変更はありません"
            fresh = load(self._config.place)
            if failures := check(fresh)[1]:
                raise OSError("\n  ".join(failures))
            if (fresh.commands, fresh.chat) == (self._config.commands, self._config.chat):
                return "変更はありません"
            restart.append("外付けコマンドの登録とチャットへの割り当て")
            return "設定が変わりました。反映には再起動が必要です"

        results = [_reloaded("AI 接続", connections), _reloaded("シェル MCP", shell), _reloaded("登録と実行上限", projects),
                   _reloaded("ファイルの公開と除外", files), _reloaded("接続の設定", link),
                   _reloaded("外付けコマンド", commands)]
        if code := self._code.changed():
            restart.append(f"本体のコード（{'・'.join(code[:3])}{f' ほか {len(code) - 3} 件' if len(code) > 3 else ''}）")
        lines = [text for _, text in results]
        if restart:
            lines.append(f"再起動が要る変更: {'、'.join(restart)}")
        return Outcome(all(ok for ok, _ in results), "\n".join(lines), tuple(restart))

    def stop(self) -> bool:
        self.stopping = self.jobs.close(only_if_idle=True)
        return self.stopping


class _Signals:
    """終了を求めるシグナルを、操作ループが区切りで見る停止要求に変える。

    任意の場所で例外にすると、取ったばかりのロックを放せず、それを待つ後始末が終わらない。
    後始末の途中で再び届いても中断しない。stop の保留や再起動とは別に持ち、取り消さない。
    """

    def __init__(self) -> None:
        self.received = False
        self._previous = dict[signal.Signals, "signal._HANDLER"]()

    def receive(self, *_: object) -> None:
        self.received = True  # ロックを取る処理は、割り込んだ側と互いに待ち得るため呼ばない。

    def __enter__(self) -> "_Signals":
        if current_thread() is main_thread():  # ほかのスレッドからは登録できない。
            for number in platform.STOPS:
                self._previous[number] = signal.signal(number, self.receive)
        return self

    def restore(self) -> None:
        while self._previous:
            signal.signal(*self._previous.popitem())

    def __exit__(self, *_: object) -> None:
        self.restore()


def _serve(server: socket.socket, api: "Server", control: Control, signals: _Signals) -> bool:
    from .handover import step
    from .operations import wake, watch

    if not signals.received:
        control.conversations.partners.launch()  # 統括への起動の通知に、動いていない会話として載せないように、先に始める。
        control.conversations.launch()
        if control.place:
            control.computer_use.start(control.place.computer_use, control.conversations.commands.computer_use_assigned, control.conversations.links)
    checked, told = monotonic(), dict[int, int]()
    with DefaultSelector() as poll:
        poll.register(server, EVENT_READ)
        poll.register(api, EVENT_READ)
        for bell, relay in control.peers.bells:
            poll.register(bell, EVENT_READ, relay)
        while not (control.stopping or signals.received):
            control.events.ensure_saved()  # 記録を残せないまま動き続けない。
            if control.restartable():
                return True
            control.conversations.reap()
            control.conversations.settle()
            if not control.restarting:
                step(control.conversations, control.start_successor)
                watch(control.conversations, told)
                control.conversations.partners.step()
                control.peers.step()
                control.requests.step()
            if monotonic() - checked >= 10 and not control.restarting:
                wake(control.conversations)
                if control.conversations.start_failure:  # 使える AI がなかった。入れるかログインすれば始まる。
                    control.conversations.begin()
                checked = monotonic()
            for key, _ in poll.select(0.2):
                if key.fileobj is api:
                    api.handle_request()
                elif key.data is not None:
                    key.data.serve(control)
                else:
                    _cli(server, control)
                if control.stopping or signals.received:
                    break
    return False


def _refusal(client: socket.socket, control: Control, *, personal: bool = False) -> str:
    """再読込・再起動・停止を断る理由。ユーザーの端末と統括のコマンドなら空。personal なら、統括のコマンドも断る。"""
    from .api.routes import UNKNOWN

    peer = platform.peer(client)
    try:
        caller = control.jobs.caller(peer)
    except PermissionError:
        return UNKNOWN
    if caller is None:
        return UNKNOWN if platform.inside(peer) else ""
    if personal:
        return PERSONAL
    return "" if control.conversations.history(caller).role == "supervisor" else RESERVED


def _reply(outcome: Outcome) -> str:
    return json.dumps(asdict(outcome))


def _cli(server: socket.socket, control: Control) -> None:
    try:
        client = server.accept()[0]
    except OSError:  # 接続元を確かめられず断った。
        return
    with client:
        client.settimeout(1)
        try:
            command = client.recv(_PACKET_SIZE)
            if command in (b"status", b"status --details"):
                tasks, talks = control.conversations.snapshot()
                reply = _status(control.jobs.running(), tasks, talks, control.restarting,
                                details=command == b"status --details", failure=control.conversations.failure,
                                obstacle=control.conversations.obstacle(),
                                peers=control.peers.lines(), lacking=control.conversations.commands.failures)
            elif command == b"summary":  # 常駐の status。設定の失敗や AI の診断にはパスが入るので有無だけを返す。
                calls, _, tasks = control.conversations.state()
                reply = json.dumps(dict(restarting=control.restarting, talks=sum(bool(c["running"]) for c in calls),
                                        tasks=sum(not t.completed for t in tasks), jobs=len(control.jobs.running()),
                                        failure=bool(control.conversations.failure), obstacle=bool(control.conversations.obstacle()),
                                        peers=control.peers.lines()))
            elif command.partition(b" ")[0] in (b"reload", b"restart", b"stop", b"on", b"off") and (refusal := _refusal(client, control)):
                reply = _reply(Outcome(False, refusal))
            elif command == b"personal":  # 何もせず、ユーザーの端末からかだけを答える。
                refusal = _refusal(client, control, personal=True)
                reply = _reply(Outcome(not refusal, refusal))
            elif command == b"restart":
                try:
                    control.restart()
                    reply = _reply(Outcome(True, "再起動を予約しました"))
                except ValueError as error:
                    reply = _reply(Outcome(False, str(error)))
            elif command == b"reload":
                reply = _reply(control.reload())
            elif command.startswith((b"on ", b"off ")):  # 後ろは、つなぐ相手の名前
                word, *names = command.decode().split()
                refusal = control.peers.switch(names, word == "off")
                reply = _reply(Outcome(not refusal, refusal))
            elif command == b"stop":
                reply = _reply(Outcome(True, "ランタイムを停止します") if control.stop()
                               else Outcome(False, "実行中のコマンドがあるため、停止していません"))
            elif command:
                reply = "不明な操作です"
            else:
                return
            data = reply.encode()
            for start in range(0, len(data), _PACKET_SIZE):
                client.sendall(data[start:start + _PACKET_SIZE])
        except OSError:
            # 応答前に切断したクライアントや無通信の接続は閉じる。
            pass


def _restore(store: Store, setup: "Setup", source: "Source") -> tuple[Jobs, "MCP"]:
    """記録をすべて読めた後にだけ、前回の異常終了で残った分を書き換える。"""
    from .mcp import MCP

    try:
        jobs = Jobs(store.outputs, Events(store))
        mcp = MCP(jobs, setup=setup, source=source)
    except (KeyError, TypeError, ValueError):
        raise StoreError("記録の内容が不正です") from None
    with jobs.events.batch():
        jobs.recover()
        mcp.conversations.recover()
    return jobs, mcp


def start(config: Config, *, inherited: str = "", ready: Callable[["MCP"], None] | None = None) -> int:
    """端末からの起動。終わるまで戻らず、終了コードを返す。"""
    if not tools.active():
        raise OSError(f"専用の Python（{tools.PYTHON}）で起動してください。実行環境がない場合は、{tools.GUIDE}")
    os.environ["PATH"] = tools.ahead(os.environ.get("PATH", os.defpath))  # AI の CLI にも渡る。
    place = config.place
    if not place.data.is_dir():  # 作ると、設置の途中や場所の誤りのときに、空の記録で始まる。
        raise OSError(f"data フォルダがありません。{tools.GUIDE}")
    if platform.UNQUOTABLE.search(str(place.data)):  # 指示文の例で、二重引用符の中に書く。
        raise OSError(f"環境のフォルダの場所に、{platform.UNQUOTABLE_NAMES}は使えません")
    if not inherited:
        platform.guard(place.data, CODE, place.config.resolve(), tools.ENV.resolve())
        place.runtime.mkdir(exist_ok=True)
        if (code := platform.oversee(place.runtime)) is not None:
            return code
    run(config, inherited=inherited, ready=ready)
    return 0


def run(config: Config, *, inherited: str = "", ready: Callable[["MCP"], None] | None = None) -> None:
    """inherited は、再起動の前の platform.Seat から引き継ぐもの。"""
    from .adaptors import preload
    from .api.http import listen
    from .projects import Source, reason

    address = config.place.control
    address.parent.mkdir(exist_ok=True)
    with (platform.Seat(address, inherited) as seat, _Signals() as signals, platform.farewell(signals.receive),
          seat.listen() as server):
        preload(address.parent)
        source = Source(config.place)
        try:
            setup = source.load()
        except OSError as error:
            raise OSError(f"登録か実行上限: {reason(error)}") from None
        with closing(Store(address.parent)) as store:
            jobs, mcp = _restore(store, setup, source)
            try:
                control = Control(jobs, mcp, config)
                with (listen(config.place.api, control) as api,
                      closing(mcp.conversations.catalog), closing(control.quotas), closing(control.peers),
                      closing(control.chrome), closing(control.computer_use), closing(control.streaming)):
                    control.user.start()
                    control.streaming.start(mcp.conversations.places.workspaces)
                    control.peers.start()
                    control.chrome.start(config.place.chrome)
                    if ready is not None:
                        ready(mcp)
                    restart = _serve(server, api, control, signals)
            finally:
                jobs.close()
                for job in jobs.running():
                    jobs.stop(job.number)
                mcp.close()
            store.check()
        if restart:
            signals.restore()  # 確かめた後に届いた停止要求も、起動し直さずに終わらせる。
            if not signals.received:
                seat.restart(server)
