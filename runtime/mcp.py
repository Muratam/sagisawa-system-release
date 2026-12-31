import json
import socket
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock, Thread, current_thread
from typing import TYPE_CHECKING, cast

from mcps.shell import Recorder, Shell

from . import platform
from .jobs import Background, Caller, Cut, Jobs, background_owner, beginning, calling
from .projects import Setup, Source
from .steps import outcome
from .tasks import Tasks

if TYPE_CHECKING:
    from .conversations.manager import Conversations

Listed = Callable[[list[dict[str, object]]], None]
Identify = Callable[[dict[str, object]], str]


def _failure(error: Exception) -> dict[str, object]:
    if isinstance(error, PermissionError):
        return {"code": -32000, "message": str(error)}
    if isinstance(error, ValueError):
        return {"code": -32602, "message": str(error)}
    return {"code": -32603, "message": "ツールの処理に失敗しました"}


class _Session:
    def __init__(
        self, stream: socket.socket, shell: Shell, allowed: frozenset[str], record: Recorder | None,
        owner: Background | None, cwd: Path | None, caller: Caller | None, conversations: "Conversations",
        listed: Listed | None, identify: Identify, answering: set[Thread],
    ) -> None:
        self.conversations = conversations
        self.identify = identify
        self.caller = caller
        self.stream = stream
        self.shell = shell
        self.allowed = frozenset(allowed)
        self.record = record
        self.owner = owner
        self.cwd = cwd
        self.listed = listed
        self.answering = answering
        self._writing = Lock()
        self._initialized = False
        self._ready = False

    def _reply(self, key: object, **body: object) -> None:
        data = json.dumps({"jsonrpc": "2.0", "id": key, **body})
        with self._writing:
            try:
                self.stream.sendall(data.encode() + b"\n")
            except OSError:
                pass  # 呼び出し元が先に切断した。

    def _error(self, key: object, code: int, message: str) -> None:
        self._reply(key, error={"code": code, "message": message})

    def _run(self, method: str, params: dict[str, object]) -> dict[str, object]:
        return self.shell.handle(method, params, allowed=self.allowed, record=self.record, cwd=self.cwd)

    def _handle(self, method: str, params: dict[str, object]) -> dict[str, object]:
        """ツールの開始と結果を、断ったものも含めて、呼び出した会話の経過と詳細に残す。"""
        name, origin = params.get("name"), self.caller() if self.caller else None
        update = None
        if method == "tools/call" and origin and isinstance(name, str):
            meta = params.get("_meta")
            update = self.conversations.track(origin, name, params.get("arguments"),
                                              self.identify(meta) if isinstance(meta, dict) else "", params)
        if update is None:
            return self._run(method, params)
        tell, found = update, dict[str, object](state="failed")
        kind, data = "result", dict[str, object]()
        token = beginning.set(lambda number: tell(job=number))
        try:
            result = self._run(method, params)
            data = {"result": result}
            found = outcome(result)
            return result
        except Cut as cut:
            found = dict(state="done", job=cut.job.number, returncode=cut.job.returncode)
            kind, data = "stopped", dict(number=cut.job.number, returncode=cut.job.returncode)
            raise
        except Exception as error:
            data = {"error": _failure(error)}
            raise
        finally:
            beginning.reset(token)
            tell(kind=kind, data=data, **found)

    def _tool(self, key: object, method: str, params: dict[str, object]) -> None:
        self.answering.add(current_thread())
        token = background_owner.set(self.owner)
        origin = calling.set(self.caller)
        try:
            result = self._handle(method, params)
            if method == "tools/list" and self.listed is not None:
                self.listed(cast(list[dict[str, object]], result["tools"]))
            self._reply(key, result=result)
        except Cut:
            pass  # 返事をせず、再起動で接続が切れるまで AI を待たせる。止めたことは次の起動の後に知らせる。
        except Exception as error:
            self._reply(key, error=_failure(error))
        finally:
            calling.reset(origin)
            background_owner.reset(token)
            self.answering.discard(current_thread())

    def _receive(self, message: object, pool: ThreadPoolExecutor, commands: ThreadPoolExecutor) -> None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            self._error(None, -32600, "不正な要求です")
            return
        method = message.get("method")
        key = message.get("id")
        if not isinstance(method, str) or ("id" in message and type(key) not in (str, int)):
            self._error(None, -32600, "不正な要求です")
            return
        if "id" not in message:
            if method == "notifications/initialized" and self._initialized:
                self._ready = True
            return

        params = message.get("params", {})
        if not isinstance(params, dict):
            self._error(key, -32602, "params はオブジェクトで指定してください")
        elif method == "ping":
            self._reply(key, result={})
        elif method == "initialize" and not self._initialized:
            self._initialized = True
            self._reply(key, result={
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "sagisawa-shell", "version": "1"},
            })
        elif method == "initialize" or not self._ready:
            self._error(key, -32600, "初期化の順序が正しくありません")
        elif method in ("tools/list", "tools/call"):
            # shell の終了待ちで stop や output の実行枠を埋めない。
            if method == "tools/call" and params.get("name") == "shell":
                pool = commands
            pool.submit(self._tool, key, method, params)
        else:
            self._error(key, -32601, "不明なメソッドです")

    def serve(self) -> None:
        with (self.stream.makefile("rb") as lines, ThreadPoolExecutor() as pool, ThreadPoolExecutor() as commands):
            for line in lines:
                try:
                    message = json.loads(line.decode())
                except (ValueError, RecursionError):
                    self._error(None, -32700, "JSON を読み取れません")
                    continue
                self._receive(message, pool, commands)


class MCP:
    def __init__(self, jobs: Jobs, *, setup: Setup = Setup(), source: Source | None = None) -> None:
        """setup は起動時に source から読んだもの。source がなければ読み直さない。"""
        from .conversations.manager import Conversations

        self.jobs = jobs
        self.conversations = Conversations(self, Tasks(jobs.events), setup, source)
        self._shell = Shell(jobs)
        self._lock = Lock()
        self._closed = False
        self._callbacks = set[Callable[[], None]]()
        self._connections = dict[socket.socket, Thread]()
        self._answering = set[Thread]()  # ツールの呼び出しを受けて、まだ応答を書き終えていないスレッド

    def on_close(self, callback: Callable[[], None]) -> None:
        """シェルに接続しない会話もランタイムと一緒に止める。"""
        with self._lock:
            if self._closed:
                raise RuntimeError("ランタイムは停止しています")
            self._callbacks.add(callback)

    def remove_on_close(self, callback: Callable[[], None]) -> None:
        with self._lock:
            self._callbacks.discard(callback)

    def answering(self) -> bool:
        return bool(self._answering)

    def reload(self) -> bool:
        return self._shell.reload()

    def attach(
        self, stream: socket.socket, *, allowed: frozenset[str], record: Recorder | None = None,
        disconnected: Callable[[], None] | None = None, owner: Background | None = None,
        cwd: Path | None = None, caller: Caller | None = None, listed: Listed | None = None,
        identify: Identify = lambda _: "",
    ) -> None:
        """接続のランタイム側を引き取り、切断まで受け付ける。listed は、ツールの一覧を返す直前に、その一覧で呼ぶ。

        identify は、呼び出しに付いた _meta から、CLI が同じ実行に付けた番号を読む。
        """
        session = _Session(stream, self._shell, allowed, record, owner, cwd, caller, self.conversations, listed, identify,
                           self._answering)
        with self._lock:
            if self._closed:
                raise RuntimeError("ランタイムは停止しています")
            thread = Thread(target=self._serve, args=(session, disconnected))
            thread.start()
            self._connections[stream] = thread

    def _serve(self, session: _Session, disconnected: Callable[[], None] | None) -> None:
        try:
            with session.stream:
                session.serve()
        except OSError:
            pass  # 接続が切れた。
        finally:
            try:
                if disconnected is not None:
                    disconnected()
            finally:
                with self._lock:
                    del self._connections[session.stream]

    def close(self) -> None:
        with self._lock:
            self._closed = True
            callbacks = list(self._callbacks)
            self._callbacks.clear()
            threads = list(self._connections.values())
            for stream in self._connections:
                platform.hang_up(stream)
        for callback in callbacks:
            callback()
        for thread in threads:
            thread.join()
        self.conversations.close()
