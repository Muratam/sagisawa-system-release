import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from . import platform

_VERSION = 5


class StoreError(OSError):
    """記録を読み書きできない。本文を含まない理由だけを持つ。"""


def _create(path: Path) -> None:
    # 途中で異常終了しても、空のファイルを正しい記録として扱わない。
    draft = path.with_name(path.name + ".new")
    for old in (draft, draft.with_name(draft.name + "-journal")):
        old.unlink(missing_ok=True)
    connection = sqlite3.connect(draft, isolation_level=None)
    try:
        connection.executescript(
            "PRAGMA synchronous=FULL; BEGIN;"
            "CREATE TABLE records(position INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL,"
            " body TEXT NOT NULL, UNIQUE(kind, key));"
            "CREATE TABLE events(id INTEGER PRIMARY KEY, body TEXT NOT NULL);"
            f"PRAGMA user_version={_VERSION}; COMMIT;"
        )
    finally:
        connection.close()
    draft.rename(path)
    platform.sync_folder(path.parent)


class Store:
    """ランタイムの記録の正本。排他で開き、Events のロックの中だけで使う。"""

    def __init__(self, root: Path) -> None:
        """runtime のロックを取った後に開く。読めない記録は変更せずに起動を断る。"""
        self.error: StoreError | None = None
        self.outputs = root / "outputs"
        self.outputs.mkdir(exist_ok=True)
        path = (root / "state.sqlite3").absolute()
        try:
            if not path.exists():
                if any(self.outputs.iterdir()) or path.with_name(path.name + "-wal").exists():
                    raise StoreError(f"以前の出力や未反映分があるのに記録がありません: {path}")
                _create(path)
            self._connection = sqlite3.connect(
                f"{path.as_uri()}?mode=rw", uri=True, isolation_level=None, check_same_thread=False,
            )
        except sqlite3.Error as error:
            raise StoreError(f"記録を開けません: {error}") from error
        try:
            # 排他にしてから WAL を使い、ほかのプログラムとの共有を防ぐ。
            self._connection.execute("PRAGMA locking_mode=EXCLUSIVE")
            version, = self._connection.execute("PRAGMA user_version").fetchone()
            if version != _VERSION:
                raise StoreError(f"記録の版 {version} には対応していません: {path}")
            if self._connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise StoreError(f"記録が壊れています: {path}")
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=FULL")
        except StoreError:
            self._connection.close()
            raise
        except (sqlite3.Error, OSError) as error:
            self._connection.close()
            raise StoreError(f"記録を開けません: {path}: {error}") from error

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """入れ子は外側とまとめて確定する。一度失敗したら以後の保存もすべて断る。"""
        self.check()
        if self._connection.in_transaction:
            yield
            return
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            yield
            self.check()
            self._connection.execute("COMMIT")
        except sqlite3.Error as error:
            self.error = StoreError(f"記録を保存できません: {error}")
            raise self.error from error
        finally:
            if self._connection.in_transaction:
                with suppress(sqlite3.Error):
                    self._connection.execute("ROLLBACK")

    def check(self) -> None:
        if self.error is not None:
            raise self.error

    def _write(self, statement: str, values: tuple[object, ...]) -> None:
        try:
            self._connection.execute(statement, values)
        except sqlite3.Error as error:
            self.error = StoreError(f"記録を保存できません: {error}")
            raise self.error from error

    def put(self, kind: str, key: str, body: dict[str, object]) -> None:
        self._write("INSERT INTO records(kind, key, body) VALUES(?, ?, ?)"
                    " ON CONFLICT(kind, key) DO UPDATE SET body=excluded.body",
                    (kind, key, json.dumps(body)))

    def append(self, number: int, event: dict[str, object]) -> None:
        # 番号が重なれば上書きせずに失敗させる。
        self._write("INSERT INTO events VALUES(?, ?)", (number, json.dumps(event)))

    def _rows(self, query: str, *values: str) -> list[dict[str, Any]]:
        try:
            return [json.loads(body) for body, in self._connection.execute(query, values)]
        except (sqlite3.Error, ValueError) as error:
            raise StoreError("記録を読み取れません") from error

    def load(self, kind: str) -> list[dict[str, Any]]:
        """最初に保存した順に返す。"""
        return self._rows("SELECT body FROM records WHERE kind=? ORDER BY position", kind)

    def events(self) -> list[dict[str, Any]]:
        return self._rows("SELECT body FROM events ORDER BY id")

    def close(self) -> None:
        self._connection.close()
