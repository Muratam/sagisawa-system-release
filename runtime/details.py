"""ツールの実行ごとの、届いたままの入出力。ユーザーだけが API で読み、経過・イベント・SQLite には載せない。

1 回の実行を 1 つのファイルにし、届いた順に 1 行ずつ足す。書くのは専用の 1 本のスレッドで、AI とツールを待たせない。
保存できなくても実行と返答は続け、失った数だけを残す。
"""
import json
import os
import re
import shutil
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from queue import SimpleQueue
from threading import Lock, Thread
from time import monotonic

from . import platform
from .steps import now

CHUNK = 256 << 10  # 1 回に返すバイト数
BLOB = r"[0-9a-f]{64}"
_LONG = 32 << 10  # この字数以上の文字列は別のファイルに分け、同じ会話で重なる分は 1 つにまとめる。
_WAITING = 64 << 20  # 書き込みを待つ文字数の上限
_FREE = 5 << 30  # 保存先の空きがこれより少ない間は書かない。
_CHECK = 10  # 空きを確かめる間隔の秒数
_CLOSING = 5  # 終了時に、残りを書き終えるのを待つ秒数
_NAME = re.compile(r"([1-9][0-9]*)-([1-9][0-9]*)\.jsonl")


@dataclass(frozen=True)
class Run:
    """1 回の実行。number は経過の番号で、経過に残さなかったものはその上限より後の番号になる。"""
    conversation: str
    message: int
    number: int


@dataclass(frozen=True)
class _Part:
    run: Run
    body: dict[str, object]
    data: object
    weight: int


def _weigh(value: object) -> int:
    """文字列の量の目安。長い文字列でも、数えるだけで写さない。"""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(len(key) + _weigh(item) for key, item in value.items())
    if isinstance(value, list):
        return sum(map(_weigh, value))
    return 8


class Details:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._lock = Lock()
        self._queue = SimpleQueue[_Part | None]()
        self._waiting = 0
        self._pending = dict[Run, int]()  # 書き込みを待つ件数
        self._lost = dict[Run, int]()  # 保存できず、まだ記録にも書いていない数
        self._thread: Thread | None = None
        self._closed = False
        self._checked, self._roomy = float("-inf"), True

    def write(self, run: Run, source: str, kind: str, tool: str, data: object) -> None:
        """すぐに戻る。渡した data は、後で書くまで変えないこと。"""
        part = _Part(run, {"at": now(), "from": source, "kind": kind, "tool": tool}, data, _weigh(data) + 1024)
        with self._lock:
            if self._closed or (self._waiting and self._waiting + part.weight > _WAITING):
                self._lost[run] = self._lost.get(run, 0) + 1
                return
            self._waiting += part.weight
            self._pending[run] = self._pending.get(run, 0) + 1
            if self._thread is None:
                # 終了を待つ時間に限りがあるため、書き終えていなくてもランタイムの終了を妨げない。
                self._thread = Thread(target=self._serve, daemon=True)
                self._thread.start()
            self._queue.put(part)

    def _serve(self) -> None:
        while (part := self._queue.get()) is not None:
            try:
                self._save(part)
            except Exception:  # 記録のために、以後の記録や会話を止めない。
                with self._lock:
                    self._lost[part.run] = self._lost.get(part.run, 0) + 1
            finally:
                with self._lock:
                    self._waiting -= part.weight
                    self._pending[part.run] -= 1
                    if not self._pending[part.run]:
                        del self._pending[part.run]

    def _check_room(self) -> None:
        if monotonic() - self._checked >= _CHECK:
            self._checked, self._roomy = monotonic(), shutil.disk_usage(self._root).free >= _FREE
        if not self._roomy:
            raise OSError("保存先の空きが足りません")

    def _save(self, part: _Part) -> None:
        folder = self._root / part.run.conversation
        folder.mkdir(parents=True, exist_ok=True)
        self._check_room()
        cuts = list[dict[str, object]]()
        data = self._cut(folder / "blobs", part.data, [], cuts)
        with self._lock:
            lost = self._lost.get(part.run, 0)
        line = json.dumps({**part.body, **({"lost": lost} if lost else {}), "data": data,
                           **({"cut": cuts} if cuts else {})}, ensure_ascii=False)
        path = folder / f"{part.run.message}-{part.run.number}.jsonl"
        size = path.stat().st_size if path.exists() else 0
        try:
            with path.open("ab") as file:
                file.write(line.encode(errors="backslashreplace") + b"\n")
        except OSError:
            with suppress(OSError):
                os.truncate(path, size)  # 途中まで書いた行に、次の行をつなげない。
            raise
        if lost:
            with self._lock:
                self._lost[part.run] -= lost
                if not self._lost[part.run]:
                    del self._lost[part.run]

    def _cut(self, blobs: Path, value: object, path: list[str | int], cuts: list[dict[str, object]]) -> object:
        """長い文字列を分け、残した所（data URL では中身の前まで）を返す。"""
        if isinstance(value, dict):
            return {key: self._cut(blobs, item, [*path, key], cuts) for key, item in value.items()}
        if isinstance(value, list):
            return [self._cut(blobs, item, [*path, index], cuts) for index, item in enumerate(value)]
        if not isinstance(value, str) or len(value) < _LONG:
            return value
        head = value[:value.find(",", 0, 200) + 1] if value.startswith("data:") else ""
        body = value[len(head):].encode(errors="backslashreplace")
        name = sha256(body).hexdigest()
        if not (blobs / name).exists():
            blobs.mkdir(exist_ok=True)
            draft = blobs / f"{name}.new"  # 途中で止まっても、欠けた中身を正しいものとして残さない。
            draft.write_bytes(body)
            draft.rename(blobs / name)
        cuts.append({"path": path, "blob": name, "size": len(body)})
        return head

    def numbers(self, conversation: str) -> dict[int, set[int]]:
        """記録のある実行の番号を、発言ごとに返す。"""
        found = dict[int, set[int]]()
        with suppress(FileNotFoundError):
            for name in os.listdir(self._root / conversation):
                if match := _NAME.fullmatch(name):
                    found.setdefault(int(match[1]), set()).add(int(match[2]))
        return found

    def _read(self, offset: int, *names: str) -> tuple[bytes, bool]:
        with os.fdopen(platform.open_beneath(self._root, *names), "rb") as file:
            file.seek(offset)
            data = file.read(CHUNK)
            return data, bool(file.read(1))

    def read(self, run: Run, offset: int) -> tuple[bytes, bool, int, bool]:
        """記録の一部、続きがあるか、まだ記録に書いていない失った数、書き込みを待つ分があるか。何も書けていなければ空。"""
        with self._lock:
            lost, pending = self._lost.get(run, 0), run in self._pending
        try:
            return *self._read(offset, run.conversation, f"{run.message}-{run.number}.jsonl"), lost, pending
        except FileNotFoundError:
            return b"", False, lost, pending

    def blob(self, conversation: str, name: str, offset: int) -> tuple[bytes, bool]:
        """その会話の記録から分けた文字列の一部。"""
        if not re.fullmatch(BLOB, name):
            raise KeyError(name)
        try:
            return self._read(offset, conversation, "blobs", name)
        except OSError:
            raise KeyError(name) from None

    def head(self, run: Run) -> dict[str, object]:
        """一覧に出す、最初の行のツール名と時刻。"""
        try:
            with os.fdopen(platform.open_beneath(
                    self._root, run.conversation, f"{run.message}-{run.number}.jsonl"), "rb") as file:
                first = json.loads(file.readline(CHUNK))
            return {"tool": str(first["tool"]), "at": str(first["at"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {"tool": "", "at": None}

    def close(self) -> None:
        """待っている分を書き終えるのを、限られた時間だけ待つ。"""
        with self._lock:
            self._closed = True
            thread = self._thread
        self._queue.put(None)
        if thread is not None:
            thread.join(_CLOSING)
