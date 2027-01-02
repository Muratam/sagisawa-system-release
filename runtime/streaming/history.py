"""配信の履歴の取り出し。録るのは合成ホストの操作プログラムで、ここは区間を決めて頼み、できたファイルを受け取る。

履歴は、全ソースを会話に見せてよいと確認できている間だけ録り、確認できなくなったら確保した区間も含めて全部消す（manager.py の _record）。
そのため、残っているものは、いつもその時点で見せてよかったものになる。1 続きの履歴（Tape）が同じままでも、操作プログラムが自分で消して録り直すことはある。
電文の時刻は合成ホストの単調時計（ミリ秒）、API の時刻はこのホストの時計。
"""
from base64 import b64decode
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from math import ceil
from pathlib import Path
from threading import Timer
from time import monotonic, time
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from runtime.arguments import moment
from runtime.owners import Refused
from runtime.peers.relay import Failed
from runtime.steps import iso

from .texts import AWAY, BEYOND, BUSY, LATE, RESTARTED, UNHELD, UNMADE_FILE, UNMARKED, UNRECORDED

if TYPE_CHECKING:
    from .manager import Manager, Reader

PART = 192 * 1024  # 1 度に運ぶ大きさ（バイト）。操作プログラムと同じ値にする。
_AHEAD = 2  # 先に頼んでおく数。途中に溜まる量を抑え、ほかの電文を待たせない。
_WHOLE = 50  # 1 回の取り出しの全体で待つ秒数。runtime_api の 60 秒より短くする。
_KEPT = 30 * 60  # 確保した区間を残す秒数
_TRIES, _NEAR = 3, 0.05  # 時計の差を測り直す回数と、やめてよい往復の秒数
_DRIFT = 0.0001  # 前に測った差が、1 秒ごとに狂い得る秒数
_SLACK, _SOON = 100, 1000  # 範囲の端からはみ出してよいミリ秒。確保した区間と始点では時刻の丸めの分、終点では「今」とみなす分
_DAYS = 7  # 取り出したファイルを残す日数
FOLDER = Path("streaming") / "history"  # 会話の作業場所の中の置き場所

Given = Mapping[str, Any]  # settings.py の check_cut を通した本文
Ask = Callable[[str, str, dict[str, Any], float], dict[str, Any]]  # 合成ホスト・操作・引数・待つ秒数


class Untaken(Exception):
    """操作プログラムが断ったか、届かなかった（away・late）。"""

    def __init__(self, reason: str, more: Mapping[str, Any] = {}) -> None:
        super().__init__(reason)
        self.reason, self.more = reason, more


@dataclass
class Hold:
    """確保した区間"""
    id: str
    start: int
    end: int
    until: float  # 消す時刻（Unix 時刻）
    held: bool = False


@dataclass
class Tape:
    """1 続きの履歴。消すときは、これごと捨てる。"""
    host: str
    stream: str
    basis: object  # これが変わったら始めからにする。
    id: str = field(default_factory=lambda: uuid4().hex)
    holds: dict[str, Hold] = field(default_factory=dict)
    gap: float = 0  # 合成ホストの時刻 − このホストの Unix 時刻（秒）
    doubt: float = float("inf")  # そのずれの上限（秒）
    tuned: float = 0

    def tune(self, there: int, began: float, ended: float) -> None:
        """往復の真ん中で読んだとみなす。往復の長かった値では、前の値を置き換えない。"""
        doubt = (ended - began) / 2
        if doubt <= self.doubt + (ended - self.tuned) * _DRIFT:
            self.gap, self.doubt, self.tuned = there / 1000 - (began + ended) / 2, doubt, ended

    def there(self, at: float) -> float:
        return (at + self.gap) * 1000

    def here(self, at: float) -> str:
        return cast(str, iso(at / 1000 - self.gap))

    def show(self, start: float, end: float) -> dict[str, object]:
        return {"start_at": self.here(start), "end_at": self.here(end)}


@dataclass(frozen=True)
class _Reach:
    """取り出せる範囲。latest は終点の基準で、確保した区間ではその終わり、なければ今"""
    start: float
    latest: float
    soon: float


class Archive:
    def __init__(self, manager: "Manager") -> None:
        self.ask: Ask  # 使い始める前に入れる。
        self._manager = manager

    def describe(self, name: str, reader: "Reader") -> dict[str, object]:
        """今の範囲と、覚えた時刻と、確保した区間"""
        due = monotonic() + _WHOLE
        tape, labels = self._manager.tape(name, reader)
        found = self._survey(tape, due)
        empty = found["start"] is None
        return {**({"start_at": None, "end_at": None} if empty else tape.show(found["start"], found["end"])),
                "marks": [{"label": label, "at": iso(at)} for label, at in labels.items()],
                "holds": [self._shown(tape, each) for each in tape.holds.values() if each.held]}

    def hold(self, name: str, given: Given, reader: "Reader") -> dict[str, object]:
        due = monotonic() + _WHOLE
        tape, labels = self._manager.tape(name, reader)
        reach, _ = self._reach(tape, given, due)
        start, end = self._span(tape, labels, given, reach)
        made = Hold(uuid4().hex, round(start), round(end), time() + _KEPT)
        if not self._manager.keep(name, tape, made, reader):
            raise Failed(409, UNHELD)
        timer = Timer(_KEPT, self._manager.expire)
        timer.daemon = True
        timer.start()
        return self._shown(tape, made)

    def take(self, name: str, kind: str, given: Given, reader: "Reader") -> list[tuple[dict[str, Any], bytes]]:
        """kind は clip・audio・images。ファイルごとの時刻と大きさと、中身を返す。待つ間に履歴が変わったら渡さない。"""
        due = monotonic() + _WHOLE
        tape, labels = self._manager.tape(name, reader)
        reach, hold = self._reach(tape, given, due)
        start = end = times = None
        if "duration" in given or kind != "images":
            start, end = map(round, self._span(tape, labels, given, reach))
        if kind == "images":
            count, step = (ceil(given["duration"] / given["interval"] - 1e-9), given["interval"] * 1000) if start is not None else (1, 0)
            first = start if start is not None else self._at(tape, labels, given, reach)
            times, start, end = [round(first + each * step) for each in range(count)], None, None
        try:
            found = self._ask(tape, "take", due, hold=hold and hold.id, kind=kind, start=start, end=end, times=times)
            try:
                data = self._fetch(name, tape, found, reader, due)
            except BaseException:
                with suppress(Failed):
                    self._ask(tape, "drop", monotonic() + 5, take=found["take"])
                raise
            # 操作プログラムは、許可が狭まると、id を変えずに自分で消すことがある。引き取った後に消していれば missing が返り、渡さずに済む。
            self._ask(tape, "drop", due, take=found["take"])
            self._manager.still(name, tape, reader, seen=True)
        except Failed:
            self._manager.still(name, tape, reader)  # 見てよくなくなったなら、その理由で断る。
            raise
        files, at = list[tuple[dict[str, Any], bytes]](), 0
        for each in found["files"]:
            files.append(({**tape.show(each["start"], each["end"]), "width": each["width"], "height": each["height"]}, data[at:at + each["size"]]))
            at += each["size"]
        return files

    # --- 内部 ---

    def _shown(self, tape: Tape, hold: Hold) -> dict[str, object]:
        return {"id": hold.id, **tape.show(hold.start, hold.end), "expires_at": iso(hold.until)}

    def _ask(self, tape: Tape, operation: str, due: float, **arguments: object) -> dict[str, Any]:
        history = {} if operation in ("part", "drop") else {"stream": tape.stream, "history": tape.id}
        try:
            if (left := due - monotonic()) <= 0:
                raise Untaken("late")
            return self.ask(tape.host, operation, {**history, **arguments}, left)
        except Untaken as error:
            if error.reason == "range" and error.more["start"] is None:  # 調べた後に消えて、まだ録り始めていない。
                raise Failed(409, UNRECORDED) from None
            if error.reason == "range":
                raise self._beyond(tape, error.more["start"], error.more["end"]) from None
            raise Failed(*{"missing": (409, RESTARTED), "busy": (429, BUSY), "away": (503, AWAY), "late": (504, LATE)}.get(error.reason, (502, UNMADE_FILE))) from None

    def _survey(self, tape: Tape, due: float) -> dict[str, Any]:
        """録ってある範囲を聞き、時計の差も測る。"""
        for _ in range(_TRIES):
            began = time()
            found = self._ask(tape, "history", due)
            ended = time()
            tape.tune(found["now"], began, ended)
            if ended - began < _NEAR:
                break
        return found

    def _reach(self, tape: Tape, given: Given, due: float) -> tuple[_Reach, Hold | None]:
        found = self._survey(tape, due)
        if "hold" in given:
            if (hold := tape.holds.get(given["hold"])) is None or not hold.held:
                raise Failed(404, UNHELD)
            return _Reach(hold.start, hold.end, _SLACK), hold
        if found["start"] is None:
            raise Failed(409, UNRECORDED)
        return _Reach(found["start"], found["now"], _SOON), None

    def _point(self, tape: Tape, labels: Mapping[str, float], given: Given, reach: _Reach) -> float:
        """指定された時点。始点を指定しない区間では、終点"""
        if text := given.get("start_at") or given.get("at"):
            return tape.there(moment("start_at", text).timestamp())
        if "mark" in given:
            if given["mark"] not in labels:
                raise Failed(404, UNMARKED)
            return tape.there(labels[given["mark"]] + given.get("shift", 0))
        return reach.latest - float(given.get("offset", 0)) * 1000

    def _at(self, tape: Tape, labels: Mapping[str, float], given: Given, reach: _Reach) -> float:
        at = self._point(tape, labels, given, reach)
        self._within(tape, at, at, reach)
        return min(max(at, reach.start), reach.latest)

    def _span(self, tape: Tape, labels: Mapping[str, float], given: Given, reach: _Reach) -> tuple[float, float]:
        if "duration" not in given:  # 確保した区間の全体
            return reach.start, reach.latest
        at, length = self._point(tape, labels, given, reach), given["duration"] * 1000
        start, end = (at, at + length) if given.keys() & {"start_at", "mark"} else (at - length, at)
        return self._within(tape, start, end, reach)

    def _within(self, tape: Tape, start: float, end: float, reach: _Reach) -> tuple[float, float]:
        if start < reach.start - _SLACK or end > reach.latest + reach.soon or start > reach.latest:
            raise self._beyond(tape, reach.start, reach.latest)
        return max(start, reach.start), min(end, reach.latest)

    def _beyond(self, tape: Tape, start: float, end: float) -> Refused:
        return Refused(416, {"error": BEYOND, "available": tape.show(start, end)})

    def _fetch(self, name: str, tape: Tape, found: Mapping[str, Any], reader: "Reader", due: float) -> bytes:
        data = bytearray()
        with ThreadPoolExecutor(_AHEAD) as pool:
            try:
                for part in pool.map(lambda index: self._ask(tape, "part", due, take=found["take"], index=index), range(ceil(found["size"] / PART))):
                    self._manager.still(name, tape, reader)
                    data += b64decode(part["data"])
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
        if len(data) != found["size"]:
            raise Failed(502, UNMADE_FILE)
        return bytes(data)


def sweep(workspaces: Path) -> None:
    """残す日数を過ぎたファイルを消す。"""
    for path in workspaces.glob(f"*/*/{FOLDER.as_posix()}/*"):
        with suppress(OSError):
            if path.is_file() and not path.is_symlink() and time() - path.stat().st_mtime > _DAYS * 86400:
                path.unlink()
