import json
import re
import socket
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, sleep, time
from typing import ClassVar, Literal

from mcps.shell import Recorder
from runtime import platform
from runtime.platform import stop_group as stop_group
from runtime.jobs import Background, Caller
from runtime.mcp import MCP
from runtime.steps import iso


Image = tuple[str, bytes]  # 種類（image/png など）と本文
# 役割に許可するツールの名前。どの AI でも同じ名前で扱い、内蔵のツールへの読み替えは各実装で行う。
SHELL = frozenset({"shell", "output", "open_image"})  # シェル MCP
WEB = frozenset({"web_search", "web_fetch"})  # AI の内蔵
DRAW = "generate_image"  # AI の内蔵
VIDEO = "view_video"  # OpenAI のアプリ。Codex だけが使える。
SOUND = "generate_audio"  # 同上
EXTRA = frozenset({"web_fetch", DRAW, VIDEO, SOUND})  # 使えない AI もある。使える AI の会話にだけ許可する。
BUILTIN = WEB | {DRAW}
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # 画面に出すエフォート。弱い順


@dataclass(frozen=True)
class Capabilities:
    tools: frozenset[str]  # 許可できるツール
    isolated: bool  # 利用者の設定を読み込まない起動（safe_mode）ができる
    steer: bool  # 返答中に指示を追加できる
    switch: Literal["next", "restart"]  # モデル変更は次の発言から、または再開時の指定だけ
    resume: Literal["state", "always"]  # state の指定時だけ、または常に再開できる
    delta: bool  # 生成途中の文章を受け取れる
    images: bool  # 発言と一緒に画像を渡せる


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    efforts: tuple[str, ...]
    resolved: str = ""  # 別名の場合の実際のモデル
    default: str = ""  # 既定のエフォート。空なら不明


@dataclass(frozen=True)
class Limit:
    name: str
    used: float  # 0 から 1
    resets_at: int | None  # UNIX 秒
    window_seconds: int | None = None  # 枠の長さ。None は不明

    def shown(self) -> dict[str, object]:
        return {**asdict(self), "resets_at": iso(self.resets_at)}


@dataclass(frozen=True)
class Status:
    """最後に CLI から届いた値。空や None は不明を表す。"""

    model: str = ""
    effort: str = ""
    session: str = ""  # 再開に使う番号。新しい会話では AI の返答が届くまで空
    busy: bool = False
    context_used: int | None = None
    context_max: int | None = None
    limits: tuple[Limit, ...] = ()


@dataclass(frozen=True)
class Event:
    """delta の文は同じ item の message で確定する。late は send が戻った後に届いた返答。

    tool の text はツール名。知っている内蔵のツールは BUILTIN の名前にそろえ、ほかは CLI の名前のまま伝える。
    tool_done の text は、終わってから分かった名前。空なら tool のときのまま。tool_data は、どちらでもない途中の知らせ。
    検索語・URL・指示文などの中身は、text ではなく arguments と data にだけ入れる。どちらも詳細の記録と、シェル MCP の
    呼び出しとの照合だけに使う。
    given は、ツールの定義を渡したこと。中身は Adaptor.given で読む。
    """

    kind: Literal["delta", "message", "tool", "tool_done", "tool_data", "status", "late", "given"]
    text: str = ""
    item: str = ""
    ok: bool = True
    shell: bool = False  # シェル MCP のツール。結果は MCP の側で分かる。
    arguments: object = None
    data: object = None  # CLI から届いたままの JSON


@dataclass(frozen=True)
class Options:
    """state は再開用の保存先（Places.state）。

    system は、発言とは別に渡す、システムの指示。再開のたびに今の内容に替わり、圧縮しても残る。
    sized が偽なら、圧縮と文脈の窓を CLI の既定に任せる。
    on_event は接続の処理中に呼ばれるため、すぐに戻り、接続を操作しないこと。
    """

    model: str = ""
    effort: str = ""
    session: str = ""
    state: Path | None = None
    on_event: Callable[[Event], None] | None = None
    system: str = ""
    sized: bool = True

    def __post_init__(self) -> None:
        check_choice(self.model, self.effort)
        if self.session and not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z-]{0,99}", self.session):
            raise ValueError("会話番号の形式が不正です")


# wake は、休止中の会話をつなぎ直せず、発言を渡していないもの。接続の側ではなくランタイムが付ける。
Kind = Literal["limit", "auth", "busy", "interrupted", "rejected", "failed", "closed", "wake"]


class Failure(RuntimeError):
    """delivery が unsent のときだけ、同じ発言を送り直しても二重にならない。

    closed 以外は会話を続けられる場合がある。CLI の文面は秘密を含み得るため載せない。
    """

    def __init__(
        self, message: str, kind: Kind, delivery: Literal["unsent", "sent", "unknown"],
        resets_at: int | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.delivery = delivery
        self.resets_at = resets_at


class Lost(Failure, EOFError):
    """要求を渡した後に接続が切れ、処理されたか分からない。履歴は EOFError を結果不明として残す。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, "closed", "unknown")


class Unsupported(ValueError):
    """この AI の接続にはない機能。"""


def check_choice(model: str, effort: str) -> None:
    # 起動引数にも渡すため、オプションと解釈される値を拒否する。
    if model and not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:/\[\]-]{0,99}", model):
        raise ValueError("モデルの形式が不正です")
    if effort and not re.fullmatch(r"[a-z]{1,16}", effort):
        raise ValueError("エフォートの形式が不正です")


def fit(efforts: Sequence[str], wanted: str) -> str:
    """モデルが対応する efforts のうち wanted。なければ、それより弱い中で最も強いもの、それもなければ最も弱いもの。"""
    if not wanted or wanted in efforts:
        return wanted
    usual = [e for e in EFFORTS if e in efforts]
    weaker = usual if wanted not in EFFORTS else [e for e in usual if EFFORTS.index(e) < EFFORTS.index(wanted)]
    return weaker[-1] if weaker else usual[0] if usual else ""


def moment(value: object) -> int | None:
    """CLI から届いた UNIX 秒。整数でなければ不明とする。"""
    return value if type(value) is int else None


def exhausted(limits: tuple[Limit, ...], at: float) -> tuple[Limit, ...]:
    """at の時点で使い切っている枠。復旧時刻を過ぎた枠は、以前の値なので数えない。"""
    return tuple(x for x in limits if x.used >= 1 and (x.resets_at is None or x.resets_at > at))


def reset_time(limits: tuple[Limit, ...], at: float) -> int | None:
    """使い切った枠がすべて戻る時刻。"""
    return max((x.resets_at for x in exhausted(limits, at) if x.resets_at is not None), default=None)


_scratch = list[Path]()  # 会話を持たない照会も使うため、起動時に一度だけ決める。


def keep_in(runtime: Path) -> None:
    """接続と照会の一時ファイルを置く場所を決める。"""
    _scratch[:] = [runtime.resolve()]


def scratch() -> Path:
    if not _scratch:
        raise RuntimeError("一時ファイルの場所が決まっていません")
    return _scratch[0]


def temporary(prefix: str) -> TemporaryDirectory[str]:
    """接続か照会が終わると消える場所。所有者だけが入れる。"""
    return TemporaryDirectory(dir=scratch(), prefix=prefix)


_queries = set[subprocess.Popen[bytes]]()


def query(
    args: Sequence[str], *, timeout: float, env: Mapping[str, str] | None = None, cwd: Path | None = None,
    running: set[subprocess.Popen[bytes]] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """発言を送らない下位コマンドを実行する。時間切れでは、ラッパーが起動したプロセスも残さない。

    running には実行中のものが入る。会話の中で使うときは会話ごとに分け、その会話の停止で止める。
    """
    running = _queries if running is None else running
    with platform.spawn(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE) as process:
        running.add(process)
        try:
            out, err = process.communicate(timeout=timeout)
        except BaseException:
            stop_group(process)
            raise
        finally:
            running.discard(process)
    return subprocess.CompletedProcess(args, process.returncode, out, err)


Ask = Callable[[dict[str, object]], dict[str, object]]


@contextmanager
def asking(
    args: Sequence[str], *, timeout: float, cwd: Path, env: Mapping[str, str],
    answered: Callable[[dict[str, object]], object] = lambda row: None if "method" in row else row.get("id"),
) -> Iterator[Ask]:
    """1 行に 1 つの JSON で応答する CLI を起動し、発言を送らずに照会する。timeout は全体の秒数。

    answered は、CLI の 1 行がどの番号の要求への応答かを返す。応答でなければ None。
    終えるときは、時間切れや失敗でもプロセスグループごと止める。
    """
    deadline = monotonic() + timeout
    left = b""
    with platform.spawn(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL) as process:
        assert process.stdin is not None and process.stdout is not None
        source, target = process.stdout.fileno(), process.stdin

        def ask(message: dict[str, object]) -> dict[str, object]:
            """番号のある要求は同じ番号の応答を待って返す。番号のない通知は待たない。"""
            nonlocal left
            target.write(json.dumps(message).encode() + b"\n")
            target.flush()
            key = message.get("id", message.get("request_id"))
            while key is not None:
                line, found, rest = left.partition(b"\n")
                if found:
                    left = rest
                    row = json.loads(line)
                    if isinstance(row, dict) and answered(row) == key:
                        return row
                    continue
                data = platform.read_pipe(source, max(0, deadline - monotonic()))
                if data is None:
                    raise subprocess.TimeoutExpired(args, timeout)
                if not data:
                    raise ConnectionError("照会の応答前に接続が終了しました")
                left += data
            return {}

        _queries.add(process)
        try:
            yield ask
        finally:
            stop_group(process)
            _queries.discard(process)
            with suppress(OSError):
                target.close()


def stop_queries(running: set[subprocess.Popen[bytes]] = _queries) -> None:
    """実行中の下位コマンドを止める。待っている側には失敗として返る。"""
    for process in running.copy():
        stop_group(process)


class Adaptor(ABC):
    """一会話の接続。send は操作ループの外から呼び、ほかは別スレッドから呼べる。"""

    capabilities: ClassVar[Capabilities]
    default_model: ClassVar[str]  # 指定なしで新しく起動するときのモデル。どの役割でも同じ
    shown: ClassVar[int | None] = 5  # 画面に出すモデルの数。None ならすべて
    _process: subprocess.Popen[bytes]
    _current_limits: tuple[Limit, ...] = ()  # 復旧時刻の判断に使える枠。表示用の status とは分ける。
    _heard = False  # 今の発言を始めてから枠が届いた

    def __init__(
        self, mcp: MCP, cwd: Path, *, allowed: frozenset[str], record: Recorder | None = None,
        owner: Background | None = None, caller: Caller | None = None, safe_mode: bool = False,
        options: Options = Options(),
    ) -> None:
        able = self.capabilities
        if not allowed <= able.tools:
            raise ValueError("この AI に許可できないツールです")
        if safe_mode and not able.isolated:
            raise Unsupported("この AI は利用者の設定から隔離できません")
        if options.session and options.state is None and able.resume == "state":
            raise ValueError("再開には state の指定が必要です")
        self._mcp = mcp
        self._place = cwd.absolute()
        self._allowed = frozenset(allowed)
        self._record = record
        self._owner = owner
        self._caller = caller
        self._options = options
        self._noting = Lock()
        self._status = Status(options.model, options.effort, options.session)
        self._measured: tuple[int | None, str] = None, ""  # 最後に届いた文脈の上限と、そのときのモデル
        self._given: list[dict[str, object]] | None = None

    @property
    def given(self) -> list[dict[str, object]] | None:
        """この接続で CLI に渡した、シェル MCP のツールの定義。まだ渡していないか、以前に渡したものが続くなら None。"""
        return self._given

    def _give(self, tools: list[dict[str, object]]) -> None:
        self._given = tools
        self._emit(Event("given"))

    def _listed(self, tools: list[dict[str, object]]) -> None:
        """シェル MCP が一覧を返すときに呼ばれる。そのまま CLI に渡さない AI では、渡すときに _give を呼ぶ。"""
        self._give(tools)

    @property
    def system(self) -> str:
        """この接続で渡した、システムの指示。"""
        return self._options.system

    @property
    def pid(self) -> int:
        return self._process.pid

    def _attach(
        self, stream: socket.socket, *, cwd: Path | None = None,
        disconnected: Callable[[], None] | None = None,
    ) -> None:
        """許可・通知先・操作元を、どの AI でも同じ形でシェル MCP に渡す。相対パスの基準は会話の作業場所。"""
        self._mcp.attach(stream, allowed=self._allowed & SHELL, record=self._record, owner=self._owner,
                         caller=self._caller, cwd=cwd or self._place, disconnected=disconnected, listed=self._listed,
                         identify=self._identify)

    def _identify(self, meta: dict[str, object]) -> str:
        """シェル MCP への呼び出しに付いた _meta から、同じ実行を伝える Event の item を読む。分からなければ空。"""
        return ""

    def _emit(self, event: Event) -> None:
        if self._options.on_event is not None:
            try:
                self._options.on_event(event)
            except Exception:
                pass  # 表示側の失敗で会話を止めない。

    def _note(self, change: Callable[[Status], Status]) -> None:
        with self._noting:
            before, self._status = self._status, change(self._status)
            changed = before != self._status
        if changed:
            self._emit(Event("status"))

    def _sized(self, size: int | None, model: str) -> None:
        """上限を、それが当てはまるモデルと組で残す。status の context_max はモデルを替えても前の値のまま残る。"""
        with self._noting:
            self._measured = size, model

    def measured(self, model: str) -> int | None:
        """この接続で届いた model の文脈の上限。表示用で、別のモデルの上限しか届いていなければ不明とする。"""
        with self._noting:
            size, owner = self._measured
        return size if owner == model else None

    def _limited(self, limits: tuple[Limit, ...]) -> None:
        """CLI から届いた利用枠を残す。空なら前の値を保つ。"""
        if limits:
            with self._noting:
                self._current_limits, self._heard = limits, True
            self._note(lambda s: replace(s, limits=limits))

    def _passed(self) -> None:
        """返答できたので、それより前に届いた枠を、次の上限の復旧時刻には使わない。"""
        with self._noting:
            if not self._heard:
                self._current_limits = ()

    def _resets(self) -> int | None:
        """上限で失敗したときの復旧時刻。今も当てはまる枠がなければ不明とする。"""
        with self._noting:
            return reset_time(self._current_limits, time())

    def _busy(self, busy: bool) -> None:
        if busy:
            with self._noting:
                self._heard = False
        self._note(lambda s: replace(s, busy=busy))

    def status(self) -> Status:
        with self._noting:
            return self._status

    def begun(self) -> str:
        """最初の返答の途中でも、CLI に記録が残り始めた会話の、再開に使う番号。分からなければ空。

        途中で切れると、最後の部分は記録に残っていないことがある。
        """
        return self.status().session

    def _selected(self) -> str:
        """選択中のモデル。接続の初期化後に呼ぶ。"""
        return self.status().model

    def _choose(self, model: str, effort: str) -> Model:
        """候補にない組み合わせを、CLI に渡す前に拒否する。"""
        check_choice(model, effort)
        # 接続を初期化する場合があるため、選択中のモデルより先に候補を読む。
        models = self.models()
        name = model or self._selected()
        found = next((m for m in models if name and name in (m.id, m.resolved)), None)
        if found is None:
            raise ValueError("候補にないモデルです")
        if effort and effort not in found.efforts:
            raise ValueError("このモデルでは選べないエフォートです")
        return found

    @classmethod
    def obstacle(cls) -> str:
        """この PC では起動できない、または起動してはいけない理由と直し方。なければ空。画面と status にそのまま出す。"""
        return ""

    @classmethod
    def signed_out(cls) -> str:
        """未ログインと CLI が答えたときの直し方。発言も通信もせずに調べる。確かめられないときは、使えないと決めずに空にする。"""
        return ""

    @classmethod
    @abstractmethod
    def catalog(cls) -> list[Model]:
        """会話を作らずに models と同じ候補を読む。読めなければ例外か空にする。"""

    @classmethod
    def offered(cls, models: Sequence[Model]) -> list[Model]:
        """models のうち画面で選べるものを、出す順に並べる。数は shown で絞る。"""
        return list(models)

    @classmethod
    def limits(cls) -> tuple[Limit, ...]:
        """会話を作らず、発言を送らずに利用枠を読む。応答の形が違うなど、読めなければ例外か空にする。"""
        raise Unsupported("この AI の利用枠は読めません")

    @classmethod
    def implied(cls, model: str) -> str:
        """モデル名が決めているエフォート。名前にエフォートを含まない AI では空。"""
        return ""

    @abstractmethod
    def models(self) -> list[Model]: ...

    def applied(self) -> tuple[str, str]:
        """次の発言で CLI が使う実際のモデルとエフォート。既定のままでも分かるものだけを、発言を送らずに読む。

        表示にだけ使うため status には入れず、不明なら空にする。
        """
        return "", ""

    @classmethod
    def window(cls, model: str) -> int | None:
        """CLI が上限を伝えないときに表示に使う、model の文脈の上限。交代の判定には使わない。"""
        return None

    @abstractmethod
    def send(self, text: str, images: Sequence[Image] = ()) -> str:
        """一発言を送り、ツール実行後の最終返答まで待つ。自動では送り直さない。

        画像は capabilities.images が真のときだけ渡せる。
        """

    @abstractmethod
    def stop(self) -> None: ...

    def ready(self) -> None:
        """発言を渡せるまで待つ。再開する会話を CLI が開けないと分かれば例外にする。"""

    def settled(self) -> bool:
        """渡した指示をすべて処理し終えたか。send が戻った後も処理が続くことのある AI では、済むまで偽にする。"""
        return True

    def finish(self) -> None:
        """入力を閉じ、CLI が記録を書き終えて自分で終わるのを待ってから片付ける。待つ間に stop で打ち切れる。"""
        process = self._process
        with self._closing_input(), suppress(OSError, ValueError):
            if process.stdin is not None:
                process.stdin.close()
        deadline = monotonic() + 10
        with suppress(ChildProcessError):  # stop が先に終了を回収した。
            # 終了を回収せずに待ち、同じグループに残ったものも stop で止められるようにする。
            while (monotonic() < deadline and process.returncode is None
                   and not platform.exited(process)):
                sleep(0.02)
        self.stop()

    def _closing_input(self) -> AbstractContextManager[object]:
        """別のスレッドが入力に書いている間は閉じない。"""
        return nullcontext()

    def steer(self, text: str) -> bool:
        """返答中の AI に指示を追加する。返答中でなければ送らずに False を返す。"""
        raise Unsupported("この AI は返答中の追加指示に対応していません")

    def set_model(self, model: str = "", effort: str = "") -> None:
        """空の項目は変えない。"""
        raise Unsupported("この AI のモデルは会話の再開時に指定してください")

    def refresh(self) -> None:
        """発言を送らずに status の文脈量や利用枠を更新する。"""

    def wait(self, timeout: float | None = None) -> int:
        return self._process.wait(timeout=timeout)
