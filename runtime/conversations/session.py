from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from subprocess import TimeoutExpired
from threading import Lock
from typing import Any, TypeVar

from mcps import shell

from .. import adaptors
from ..adaptors.base import Adaptor, Capabilities, Failure, Image, Model, Status, Unsupported
from ..checks import Checks
from ..commands import owner
from ..files import File, Files, divide
from ..history import History, Message, Told
from ..metadata import BOOT, Metadata, key
from ..notices import Composed
from ..partners import PARTNER


_T = TypeVar("_T")
ANONYMOUS = "anonymous"  # 作成元の指示文と発言だけを渡す会話。ランタイムの指示・通知・見出しは渡さない。
# 以前の場所を覚えている会話に、一度だけ伝える。
_MOVED = """【ランタイム通知・場所の変更】鷺沢システムのファイルの場所か、その書き方が変わりました。\
これまでの指示・発言・記録や、ほかの会話から届く文面は、次のように読み替えてください。
- 今の作業場所: {room}
{moves}プロジェクトの名前と場所も、下の一覧にある今のものを使ってください。以前の名前や場所が一覧になければ、説明を見て、当たるものを選んでください。
以前の場所にファイルがなければ、作り直さずに今の場所を見てください。venv など、中に絶対パスを書いたものは作り直しが要ることがあります。
"""


def _alive(ai: Adaptor) -> bool:
    try:
        ai.wait(0)
    except TimeoutExpired:
        return True
    return False


_SPOKEN = "【ユーザーの発言】"  # ランタイムの通知と見分けられるように、ユーザーの発言に付ける。


@dataclass(frozen=True)
class Rest:
    """休止できる会話のつなぎ直し方。発言を処理するスレッドから呼ぶ。"""
    wake: Callable[[], Adaptor]
    recall: Callable[[], tuple[str, Callable[[], None]]]  # AI に届いていない事柄と、それに返答が届いたら呼ぶ処理
    once: bool = False  # 一度つないだら、以後は休止しない。つなげなければ会話を終える。
    gate: AbstractContextManager[object] = nullcontext()  # つなぐ間だけ取る。同時につなぐ数を抑える。
    instruct: Callable[[], str] = lambda: ""  # 新しいセッションにつなぐときの指示文。続けるセッションなら空
    kept: bool = False  # 休止させない。セッションの記録がなくても、新しいセッションにつなぐ。
    tell: Callable[[BaseException | None], None] = lambda _: None  # つながったら None、つなげなければ理由を渡す。


class Conversation:
    """rest を渡した会話は、セッションの記録がある限り、応答が終わるたびに接続だけを止めて休止する。
    history.resident が真の間は休止しない。

    休止中も会話は動いているものとして扱い、発言を受け付ける。止めるのもつなぎ直すのも発言と同じ列で
    順に行うため、同時に届いても AI は一つしか動かず、止める途中に届いた発言は次の接続で処理される。
    """

    def __init__(
        self, ai: Adaptor | None, history: History, prefix: str, vacate: Callable[[], None] | None, cwd: Path, files: Files,
        told: Callable[[], None] = lambda: None, learned: Callable[[list[Model]], None] = lambda _: None,
        begin: Callable[[Callable[[], None]], None] = Checks().start, rest: Rest | None = None,
        instructions: str = "", *, listing: Callable[[], str], compose: Callable[[Message], Composed],
    ) -> None:
        """instructions は、新しいセッションの最初の発言の先頭に添える指示文。渡すときに記録する。

        listing は、この会話に載せる今の登録プロジェクト・外付けコマンドの一覧と PC の操作案内を返す。

        compose は、ほかの会話やランタイムからの発言を AI に渡す形に整える。

        told は、最初の発言に添えた prefix への返答が届いたら呼ぶ。learned には、読めたモデルの候補を渡す。

        begin は、待たせる照会を別のスレッドで始める。ai が None なら休止中から始める。
        vacate は、AI に何も渡さずに終えたときに場所を片付ける。HTTP の会話だけが持つ。
        """
        self.cwd = cwd
        self._files = files
        self._ai = ai
        self._rest = rest
        self._seen = Status(history.connection.model, history.connection.effort)  # 休止する前に届いた状態
        self._accepted = 0  # 発言と設定の変更を受け付けた数
        self._last: Future[Any] | None = None  # 列の最後の処理
        self.history = history
        self._vacate = vacate
        self.provider = history.provider
        self.role = history.role
        self.number = history.number
        self._queue = Lock()
        self._instructions = instructions
        self._listing = listing
        self._compose = compose
        self._prefix = prefix
        self._note, self._noted = "", lambda: None  # 復帰した発言に添えるもの。復帰のたびに作り直す。
        self._told = told
        self._learned = learned
        self._begin = begin
        self._turns = ThreadPoolExecutor(max_workers=1)
        # 追加指示は応答を待つため、発言のキューとも操作ループとも別に順に行う。
        self._controls = ThreadPoolExecutor(max_workers=1)
        self._replying = Lock()  # 操作の間に次の発言を始めず、別の返答に作用させない。
        self._models: Future[list[Model]] | None = None
        self._applied = "", ""  # CLI が実際に使うモデルとエフォート。候補と一緒に読む。
        self.stopped = False
        self.ending = "failed"  # 止める操作なしに終わったときの終わり方

    def context(self) -> float | None:
        """使った文脈の割合。接続が使用量と上限の両方を伝えるまでは不明とし、推測しない。"""
        now = self._status()
        return now.context_used / now.context_max if now.context_used and now.context_max else None

    def _status(self) -> Status:
        """休止中は、止める前に届いた値。利用枠は、つなぎ直した後も次に届くまで前の値を使う。"""
        ai = self._ai
        if ai is None:
            return self._seen
        now = ai.status()
        return replace(now, limits=now.limits or self._seen.limits)

    def _able(self) -> Capabilities:
        ai = self._ai
        return ai.capabilities if ai is not None else adaptors.capability(self.provider)

    def shown(self) -> Status:
        """表示用の状態。まだ届いていない項目を、CLI の既定と前回までに届いた使用量で補う。交代の判定には使わない。"""
        ai, now = self._ai, self._status()
        model = now.model or self._applied[0] or ("" if ai else self.history.used())
        models = self._models.result() if self._models is not None and self._models.done() else []
        found = next((m for m in models if model and model in (m.id, m.resolved)), None)
        used, size = self.history.usage(model)
        used = used if now.context_used is None else now.context_used
        size = (ai.measured(now.model) if ai else None) or size or adaptors.window(self.provider, model)
        return replace(now, model=model, effort=now.effort or self._applied[1] or (found.default if found else ""),
                       context_used=used, context_max=None if used is None else size)

    def _apply(self, ai: Adaptor) -> None:
        with suppress(Exception):  # 表示だけの値なので、読めなくても会話と設定の変更は続ける。
            self._applied = ai.applied()

    def models(self) -> list[Model] | None:
        """選べるモデル。取得中は None を返して待たせず、取得できなければ空にする。休止中は、読めていなければ None。"""
        found, ai = self._models, self._ai
        if found is None and ai is not None:
            reading = found = self._models = Future[list[Model]]()

            def read() -> None:
                try:
                    models = ai.models()
                except Exception:
                    models = []
                    if self._rest is not None:
                        self._models = None  # 休止と重なった場合がある。次に頼まれたときに読み直す。
                self._learned(models)
                self._apply(ai)
                reading.set_result(models)

            self._begin(read)
        return found.result() if found is not None and found.done() else None

    def _enqueue(self, work: Callable[[], _T]) -> Future[_T]:
        """列の最後に加える。_queue を取ってから呼ぶ。"""
        self._accepted += 1
        result = self._last = self._turns.submit(work)
        return result

    def choose(self, model: str, effort: str) -> None:
        """受付済みの発言を終えてから変える。応答を待つため、結果はイベントで知らせる。"""
        if self._able().switch != "next":
            raise ValueError("この AI の設定は会話の再開時に指定してください")

        def change() -> None:
            ai = self._wake()
            ai.set_model(model, effort)
            if not ai.status().effort:
                self._apply(ai)  # 既定のエフォートはモデルごとに違う。
            self.history.choose(model, effort, ai.status().effort)

        def failed(result: Future[None]) -> None:
            if result.cancelled() or result.exception() is not None:
                self.history.unchanged()

        with self._queue:
            if not self.running():
                raise RuntimeError("会話は終了しています")
            self._enqueue(change).add_done_callback(failed)

    def _dormant(self) -> bool:
        """接続がなくても続けられるか。最初の返答が届くまでは再開に使う番号がなく、止めると文脈を失う。"""
        return self._rest is not None and (self._rest.once or self._rest.kept or bool(self.history.connection.session))

    def rest(self) -> None:
        """操作ループから繰り返し呼ぶ。待つ発言も処理中の指示もなければ、接続を止め始める。待たずに戻る。"""
        with self._queue:
            ai = self._ai
            kept = self.history.resident or self._rest is not None and self._rest.kept
            if (ai is None or self.stopped or kept or not self._dormant() or not ai.settled()
                    or not (self._last is None or self._last.done())):
                return
            number = self._accepted
            with suppress(RuntimeError):  # 会話の終了と重なった。
                self._last = self._turns.submit(lambda: self._sleep(number))

    def rouse(self) -> None:
        """休止中なら、発言を待たずにつなぎ直す。待たずに戻り、失敗したら次の発言でつなぎ直す。"""
        with self._queue:
            if self.running():
                self._enqueue(self._wake)

    def severed(self) -> bool:
        """接続がなく、これからつなぐ処理もないか。"""
        with self._queue:
            return (self._last is None or self._last.done()) and (self._ai is None or not _alive(self._ai))

    def _sleep(self, number: int) -> None:
        with self._queue:
            if self._accepted != number:
                return  # 止める前に次の発言が届いた。続けて処理する。
        with self._replying:  # 返答の終わりと重なった追加指示が、接続を使い終えるのを待つ。
            ai = self._ai
            if ai is not None and ai.settled():
                self._disconnect(ai)

    def _disconnect(self, ai: Adaptor) -> None:
        ai.finish()
        self._seen = self._status()
        self._ai = None
        if not self.stopped:
            self.history.rouse("asleep")

    def _wake(self) -> Adaptor:
        """休止中なら同じセッションにつなぎ直す。失敗したら休止に戻し、発言は渡していないものとして断る。"""
        if self._ai is not None and self._dormant() and not _alive(self._ai):
            self._disconnect(self._ai)  # 返答の合間に接続が切れた。
        if self._ai is not None:
            return self._ai
        rest = self._rest
        if rest is None:
            raise Failure("会話は終了しています", "closed", "unsent")
        self.history.rouse("waking")
        ai = None
        try:
            with rest.gate:
                note, noted = rest.recall()
                instructions = rest.instruct() or self._instructions
                if self.stopped:
                    raise RuntimeError("会話は終了しています")
                ai = rest.wake()
                with self._queue:
                    if self.stopped:
                        raise RuntimeError("会話は終了しています")
                    self._ai = ai
                ai.ready()
        except BaseException as error:
            if ai is not None:
                ai.stop()
            self._ai = None
            if rest.once:
                self._rest = None
            elif not self.stopped:
                rest.tell(error)
                self.history.rouse("asleep")
            raise Failure("休止中の会話を復帰できませんでした", "closed" if self.stopped else "wake", "unsent") from None
        self._note, self._noted, self._instructions = note, noted, instructions
        if rest.once:
            self._rest = None
        if self.role == PARTNER:
            listing = self._listing()
            now = self._place(listing)
            self.history.brief(ai.system, replace(
                now, projects=now.projects if listing in ai.system else "",
                shell=self.history.told.shell if self.history.connection.session else now.shell))
        rest.tell(None)
        self.history.rouse("awake")
        return ai

    def _spoken(self, text: str) -> str:
        """ユーザーの発言を AI に渡す形にする。渡す直前に呼び、付けた印を残す。"""
        if self.role == ANONYMOUS:  # 見分けるべき通知が届かない。
            return text
        self.history.give("mark", _SPOKEN)
        return f"{_SPOKEN}\n{text}"

    def _place(self, listing: str) -> Told:
        """今の場所・登録プロジェクトの一覧・shell の説明。"""
        return Told(str(self.cwd), str(self._files.root), *(sha256(text.encode()).hexdigest()[:16] for text in (listing, shell.note())))

    def _moved(self) -> tuple[str, Told]:
        """場所・登録プロジェクトの一覧・shell の説明のいずれかが変わったときの知らせと、伝えた後に残す記録。"""
        if not self.history.http or self.role == ANONYMOUS:
            return "", Told()
        listing, told = self._listing(), self.history.told
        now = self._place(listing)
        if self._instructions:  # 場所は指示文に書いてある。一覧は、指示文を作った後に変わることがある。
            same = listing in self._instructions
            told = replace(now, projects=now.projects if same else "")
            self.history.settle_in(told)
        # Claude と Codex は初回接続時のツール定義を使い続ける。再開した会話には説明の変更を別途知らせる。
        note = "" if now.shell == told.shell else f"【ランタイム通知・shell の説明が変わりました】{shell.note()}"
        if now == replace(told, shell=now.shell):
            return note, now
        note += "\n\n" if note else ""
        if (now.path, now.data) == (told.path, told.data):
            what = "登録プロジェクトの変更】今の掲載内容は次のとおりです。"
            if owner(self.role, self.number):
                what = "登録プロジェクト・外付けコマンド・PC の操作案内の変更】外付けコマンドと PC の操作は次の一覧にあるものだけを使ってください。"
            return f"{note}【ランタイム通知・{what}\n{listing}", now
        moves = "" if told.data in ("", now.data) else f"- 以前の保存先 {told.data} → {now.data}\n"
        return f"{note}{_MOVED.format(room=now.path, moves=moves)}\n{listing}", now

    def _notes(self) -> tuple[list[str], Callable[[], None]]:
        """本文の前に添える知らせと、返答が届いたら呼ぶ処理。"""
        # 明示的な再開の通知には、届いていない事柄も載っている。
        note, told = (self._prefix, self._told) if self._prefix else (self._note, self._noted)
        moved, now = self._moved()

        def done() -> None:  # 返答が途切れたら呼ばれず、次の発言でもう一度添える。
            self.history.settle_in(now)
            told()

        return [text for text in (moved, note) if text], done

    def _send(self, ai: Adaptor, notes: list[str], told: Callable[[], None], message: str,
              images: Sequence[Image] = ()) -> str:
        before = "".join(f"{text}\n\n" for text in (self._instructions, *notes) if text)
        try:
            answer = ai.send(before + message, images)
        finally:
            now = ai.status()
            self.history.keep(now.session)
            self.history.use(now.context_used, ai.measured(now.model), now.model)
        if before:
            self._instructions = self._prefix = self._note = ""
            told()
        return answer

    def steer(self, number: int, text: str) -> int:
        """返答中の AI に追加で伝える。間に合わなければ failed とし、次の発言としては送らない。"""
        if not self._able().steer:
            raise Unsupported("この AI は返答中の追加指示に対応していません")
        if not self.running():
            raise RuntimeError("会話は終了しています")
        if self.history.current() != number:
            raise ValueError("この発言は返答中ではありません")
        step = self.history.steer(number, text)

        def run() -> bool:
            with self._replying:
                ai = self._ai
                return ai is not None and self.history.current() == number and ai.steer(self._spoken(text))

        def settle(result: Future[bool]) -> None:
            error = None if result.cancelled() else result.exception()
            if error is not None:
                unsent = isinstance(error, Failure) and error.delivery == "unsent"
                state = "failed" if unsent else "unknown"
            else:
                state = "done" if not result.cancelled() and result.result() else "failed"
            self.history.steered(number, step, state)

        try:
            self._controls.submit(run).add_done_callback(settle)
        except RuntimeError:
            self.history.steered(number, step, "failed")
            raise
        return step

    def release(self, *, wait: bool) -> None:
        for pool in (self._turns, self._controls):
            pool.shutdown(wait=wait, cancel_futures=True)

    def discard(self) -> None:
        """AI に何も渡さずに終えた会話だけ、場所を片付ける。渡した後は再開のために残す。"""
        if self._vacate is not None and not self.history.sent():
            self._vacate()

    def submit(
        self, text: str, *, notification: bool = False, metadata: Metadata | None = None,
        done: Callable[[], None] = lambda: None, sender: str | None = None,
        files: Sequence[File] = (), attach: Callable[[int], None] | None = None, needs_user: bool = False,
    ) -> tuple[int, Future[str]]:
        """attach は、受け付けた発言の番号とともに確定する記録。needs_user なら、受け付けると同時にアーカイブを外し、ユーザーの対応待ちにする。

        notification はほかの会話やランタイムからの発言。AI に渡す直前に見出しと注記を付ける。返答が届いたら done を呼ぶ。
        """
        shown, others = divide(files, images=self._able().images) if files else ([], [])

        def turn() -> str:
            attached = self._files.note(others)
            images = [self._files.image(f) for f in shown]
            ai = self._wake()
            if key(metadata) == BOOT:  # 残りは通知の本文に書いてあるので、重ねて添えない。
                self._note, self._noted = "", lambda: None
            if ai.given is not None:  # 会話を記録する前に渡していた分。後で渡した分は届いたときに残る。
                self.history.give("tools", ai.given)
            notes, told = self._notes()
            body, added = self._compose(message) if notification else (text, [])  # 内部でロックを取るので、ここでは何もロックしない。
            if attached:
                body, added = f"{body}\n\n{attached}".lstrip(), [*added, attached]
            whole = body if notification else self._spoken(body)
            with self._replying:
                self.history.begin(message, self._instructions, [*notes, *added])
            answer = self._send(ai, notes, told, whole, images)
            done()
            return answer

        def record(number: int) -> None:
            self._files.attach(files, number)
            if attach:
                attach(number)

        with self._queue:
            if not self.running():
                raise RuntimeError("会話は終了しています")
            message = self.history.accept("system" if notification else "user", text,
                                          metadata=metadata, sender=sender,
                                          attach=record, needs_user=needs_user)
            try:
                result = self._enqueue(turn)
            except RuntimeError as error:
                result = Future[str]()
                result.set_exception(error)
            result.add_done_callback(lambda f: self.history.finish(message, f))
            return message.id, result

    def send(self, text: str) -> Future[str]:
        return self.submit(text)[1]

    def stop(self, ending: str = "finished") -> None:
        with self._queue:  # つなぎ直している途中なら、つないだ側が止める。
            self.stopped, self.ending = True, ending
            ai = self._ai
        self.release(wait=False)
        if ai is not None:
            ai.stop()
        # 返答待ちが解除されてから、受付済みの失敗も履歴に反映して戻る。
        if self._vacate is not None:
            self.release(wait=True)

    def running(self) -> bool:
        """発言を受け付けるか。休止できる会話は、接続が切れても、止める操作をするまで続く。"""
        if self._dormant():
            return not self.stopped
        return self._ai is not None and _alive(self._ai)

    def close(self) -> None:
        """ランタイムの終了時に呼ぶ。休止できる会話は終えたことにせず、次の起動で休止中に戻す。"""
        self.release(wait=True)
        self.discard()
        if self.stopped or not self._dormant():
            self.history.stop("finished")
