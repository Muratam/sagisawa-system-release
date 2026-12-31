import os
import subprocess
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from threading import Condition
from time import monotonic
from typing import Any

from . import platform, tools
from .client import ADDRESS
from .events import Events
from .steps import MAX_LABEL, shorten


# 交換可能なシェルの引数には混ぜず、呼び出しごとに接続元を引き継ぐ。
Notify = Callable[[int, int], None]
Background = Callable[[], Notify | None]
background_owner = ContextVar[Background | None]("background_owner", default=None)
Caller = Callable[[], str | None]
calling = ContextVar[Caller | None]("calling", default=None)
# 前景のコマンドは終わるまで戻らず、起動の失敗は番号を返さないため、先に番号を伝える。
beginning = ContextVar[Callable[[int], None] | None]("beginning", default=None)
RESTART = "restart"
COMMANDS = Path(__file__).with_name("platform") / "bin"  # runtime_api があるので会話のコマンドの PATH に加える。
_identity, _kill = platform.identity, platform.kill


@dataclass(frozen=True)
class Job:
    number: int
    command: str
    description: str
    cwd: Path
    # starting → running → finished。起動できなければ failed、終了を見届けられなければ unknown。
    state: str = "starting"
    returncode: int | None = None
    process: str = ""
    origin: str | None = None
    missed: bool = False  # 終了を会話に知らせていない。表の統括が概要で知る。
    stopped_by: str = ""  # RESTART は再起動のために止めた。別の行に保存する。


@dataclass(frozen=True)
class Output:
    number: int
    data: bytes
    returncode: int | None
    more: bool


class Cut(Exception):
    """再起動のために前景のコマンドを止めた。AI が失敗と取り違えて動かないように、結果は返さない。"""

    def __init__(self, job: Job) -> None:
        super().__init__(f"#{job.number}")
        self.job = job


def _restore(saved: dict[str, Any], stopped: dict[int, str]) -> Job:
    return Job(cwd=Path(saved.pop("cwd")), stopped_by=stopped.get(saved["number"], ""), **saved)


class Jobs:
    """ランタイムの操作ループと、shell を呼ぶ側のスレッドで共有する。"""

    def __init__(self, directory: Path, events: Events | None = None) -> None:
        self.root = directory.parent
        self.events = events or Events()
        self._directory = directory
        self._lock = Condition()
        self._waiting = 0
        self._accepting = True
        stopped = {saved["number"]: saved["by"] for saved in self.events.load("stopped")}
        self._jobs = {saved["number"]: _restore(saved, stopped) for saved in self.events.load("job")}
        self._lost = {job.number for job in self._jobs.values() if job.state == "unknown" and job.missed}  # 知らせていない結果不明
        self._running = dict[int, subprocess.Popen[bytes]]()
        self._started = dict[int, float]()
        self._notices = dict[int, Notify]()
        self._background = set[int]()  # 会話が裏で起動したもの。ランタイム自身のコマンドは含めない。
        # 起動元の会話の ID から、PATH に加えるフォルダと環境変数を決める。
        self.supply: Callable[[str], tuple[Path | None, Mapping[str, str]]] = lambda _: (None, {})
        self._cut = set[int]()  # この起動の間に、再起動のために止めたもの。知らせるのは次の起動の後。

    def _put(self, job: Job, event: str = "") -> None:
        self._jobs[job.number] = job
        if job.state == "unknown" and job.missed:
            self._lost.add(job.number)
        else:
            self._lost.discard(job.number)
        with self.events.batch():
            body = {**asdict(job), "cwd": str(job.cwd)}
            del body["stopped_by"]
            self.events.put("job", str(job.number), body)
            if event:
                self.events.emit(event, job=job.number)

    def _mark(self, number: int, by: str) -> None:
        self.events.put("stopped", str(number), {"number": number, "by": by})
        self._jobs[number] = replace(self._jobs[number], stopped_by=by)

    def recover(self) -> None:
        """前回の異常終了で残ったコマンドを止め、結果不明として残す。再実行はしない。"""
        with self._lock:
            for job in list(self._jobs.values()):
                if job.state in ("starting", "running"):
                    pid = int(job.process.split()[0]) if job.process else 0
                    if pid and _identity(pid) == job.process:
                        _kill(pid)
                    if job.stopped_by:  # 再起動のために止める途中だった。
                        self._put(replace(job, state="finished", returncode=platform.KILLED, missed=True), "job.finished")
                    else:
                        self._put(replace(job, state="unknown", missed=True), "job.unknown")

    def shell(self, command: str, description: str, cwd: Path, *, background: bool, stdin: str = "") -> int | Output:
        with self._lock:
            if not self._accepting:
                raise RuntimeError("新しいコマンドの受付を停止しています")
            number = len(self._jobs) + 1
            caller = calling.get()
            job = Job(number, command, description, cwd, origin=caller() if caller else None)
            self._put(job)  # 残せなければ実行しない。
            try:
                with (self._directory / str(number)).open("xb") as log:
                    process = platform.shell(command, cwd, log, stdin, self._environment(job.origin))
            except BaseException:
                with self.events.settle():
                    self._put(replace(job, state="failed"), "job.failed")
                if (begun := beginning.get()) is not None:
                    begun(number)  # 経過から、起動できなかった記録をたどれるようにする。
                raise
            self._running[number], self._started[number] = process, monotonic()
            self._put(replace(job, state="running", process=_identity(process.pid)), "job.started")
            if (begun := beginning.get()) is not None:
                begun(number)
            if background:
                owner = background_owner.get()
                if owner is not None and (notify := owner()) is not None:
                    self._notices[number] = notify
                if job.origin is not None:
                    self._background.add(number)
                return number
            # 操作ループが先に子を回収しても、結果を読むまで再起動を待たせる。
            self._waiting += 1
            pause = 0.002  # すぐ終わるコマンドを 50 ms 待たせずに済むよう、最初の待ち時間を短くする。
            try:
                while not self._finished(number):
                    self._lock.wait(timeout=pause)
                    pause = min(pause * 1.5, 0.05)
                if (job := self._jobs[number]).stopped_by:
                    raise Cut(job)
                return self._read(number, 0)
            finally:
                self._waiting -= 1

    def _environment(self, origin: str | None) -> dict[str, str]:
        folder, given = self.supply(origin) if origin else (None, {})
        ours = [str(place) for place in (COMMANDS, folder) if place]
        # ESLint・tsc・npm は Node のコンパイルキャッシュを自分で有効にする。保存名がファイルのパスごとに変わり、
        # worktree を作るたびに一時フォルダに溜まるので止める。値が何でも（空でも）止まり、使うには変数自体を外す。
        return {"NODE_DISABLE_COMPILE_CACHE": "1", **os.environ, **given,
                "PATH": os.pathsep.join([*ours, tools.ahead(os.environ.get("PATH", os.defpath))]),
                ADDRESS: str(self.root.absolute() / "api.sock")}

    def _finished(self, number: int, *, stop: bool = False) -> bool:
        job = self._jobs[number]
        if number not in self._running:
            return True
        process = self._running[number]
        # シェルの終了を回収するまで PID を保持し、同じグループに残った子も止める。
        if not stop and not platform.exited(process):
            return False
        _kill(process.pid)
        code = process.wait()
        del self._running[number], self._started[number]
        notify = self._notices.pop(number, None)
        self._background.discard(number)
        cut = bool(job.stopped_by) and code == platform.KILLED
        if cut:
            notify = None  # 今知らせても返答が途切れるため、次の起動の後に知らせる。
            self._cut.add(number)
        # 通知を受け付ける前に異常終了しても、知らせていないことが残るようにする。
        with self.events.settle():
            if job.stopped_by and not cut:  # 止める直前に自分で終わった。
                self._mark(number, "")
            self._put(replace(self._jobs[number], state="finished", returncode=code,
                              missed=cut or notify is not None), "job.finished")
        self._lock.notify_all()
        if notify is not None:
            try:
                notify(number, code)  # 会話のキューに入れ、返答は待たない。
            except (KeyError, RuntimeError, OSError):
                pass  # 宛先の終了など。知らせていないまま残す。
            else:
                with self.events.settle():
                    self._put(replace(self._jobs[number], missed=False))
        return True

    def _reap(self) -> None:
        for number in list(self._running):
            self._finished(number)

    def idle(self) -> bool:
        with self._lock:
            self._reap()
            return not self._running and not self._waiting

    def running(self) -> list[Job]:
        with self._lock:
            self._reap()
            return [self._jobs[number] for number in self._running]

    def current(self) -> list[dict[str, object]]:
        """実行中のものと、まだどの会話にも知らせていない結果不明のもの。"""
        with self._lock:
            return [{"number": job.number, "state": job.state, "conversation": job.origin,
                     "description": shorten(job.description, MAX_LABEL), "started_at": self.events.begun(job.number)}
                    for job in (*(self._jobs[number] for number in sorted(self._lost)), *self.running())]

    def elapsed(self) -> list[tuple[Job, float]]:
        """実行中のものと、起動してからの秒数。"""
        with self._lock:
            return [(job, monotonic() - self._started[job.number]) for job in self.running()]

    def records(self) -> list[Job]:
        """終了したものも含む全件。"""
        with self._lock:
            self._reap()
            return list(self._jobs.values())

    def missed(self, origin: str | None = None) -> list[int]:
        """origin を指定したら、その会話が起動したものだけ。再起動のために止めたものは stopped で読む。"""
        with self._lock:
            self._reap()
            return [job.number for job in self._jobs.values()
                    if job.missed and not job.stopped_by and origin in (None, job.origin)]

    def stopped(self, origin: str | None = None) -> list[Job]:
        """前回までの再起動のために止め、まだ知らせていないもの。"""
        with self._lock:
            return [job for job in self._jobs.values() if job.missed and job.stopped_by
                    and job.number not in self._cut and origin in (None, job.origin)]

    def noticed(self, numbers: list[int]) -> None:
        with self._lock, self.events.batch():
            for number in numbers:
                self._put(replace(self._jobs[number], missed=False))

    def _code(self, number: int) -> int | None:
        """結果の無いジョブを、実行中と取り違えられる None で返さない。"""
        job = self._jobs[number]
        if job.state == "unknown":
            raise ValueError("ランタイムの異常終了で中断し、結果を確認できないコマンドです")
        if job.state == "failed":
            raise ValueError("起動できなかったコマンドです")
        return job.returncode

    def caller(self, peer: platform.Peer) -> str | None:
        """実行中のコマンドから接続したプロセスを、起動元の会話に対応付ける。"""
        job = self.calling_job(peer)
        return job.origin if job else None

    def calling_job(self, peer: platform.Peer) -> Job | None:
        with self._lock:
            number = platform.owner(peer, self._running)
            return None if number is None else self._jobs[number]

    def detail(self, number: int) -> dict[str, object]:
        """起動の失敗や結果不明も含めて公開できる項目。コマンドの本文はそのまま載せ、作業場所は含めない。"""
        with self._lock:
            self._finished(number)
            job = self._jobs[number]
            times = self.events.job_times(number)
            try:
                size = (self._directory / str(number)).stat().st_size
            except FileNotFoundError:
                size = None
            return {
                "number": number, "state": job.state, "returncode": job.returncode,
                "command": job.command or None,
                "description": shorten(job.description, MAX_LABEL), "conversation": job.origin,
                "started_at": times.get("job.started"),
                # 結果不明では終わった時刻も分からない。job.unknown の時刻は次の起動時のもの。
                "finished_at": times.get("job.finished") or times.get("job.failed"),
                "size": size, "missed": job.missed, "stopped_by": job.stopped_by or None,
            }

    def _read(self, number: int, offset: int) -> Output:
        with (self._directory / str(number)).open("rb") as log:
            log.seek(offset)
            data = log.read(65536)
            more = bool(log.read(1))
        # 中断したジョブも残った出力は読め、末尾まで読むと結果不明の例外になる。
        return Output(number, data, self._jobs[number].returncode if data else self._code(number), more)

    def output(self, number: int, offset: int = 0) -> Output:
        with self._lock:
            self._finished(number)
            return self._read(number, offset)

    def stop(self, number: int) -> int:
        with self._lock:
            self._finished(number, stop=True)
            code = self._code(number)
            assert code is not None
            return code

    def cut(self, stops: Callable[[str], bool]) -> None:
        """受付を閉じ、会話が裏で起動したコマンドと、stops が真になる会話の前景のコマンドを再起動のために止める。

        ランタイム自身のコマンドと、起動元が分からないものは止めない。
        途中で異常終了しても結果不明と取り違えないように、すべての印を残してから止める。
        """
        with self._lock:
            self._accepting = False
            self._reap()
            numbers = sorted(number for number in self._running if number in self._background or (
                (origin := self._jobs[number].origin) is not None and stops(origin)))
            with self.events.batch():
                for number in numbers:
                    self._mark(number, RESTART)
            for number in numbers:
                self._finished(number, stop=True)

    def close(self, *, only_if_idle: bool = False) -> bool:
        """受付を閉じる。停止時は実行中なら受付を続ける。"""
        with self._lock:
            if only_if_idle and not self.idle():
                return False
            self._accepting = False
            return True
