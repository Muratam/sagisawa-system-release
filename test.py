import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import zlib
from base64 import b64decode, b64encode
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from math import inf
from pathlib import Path
from random import Random
from threading import Event
from time import sleep
from typing import Any, cast
from unittest.mock import Mock, patch
from urllib.parse import quote

from runtime import Control, files, platform
from runtime.adaptors.agy import _check_servers as check_agy_servers
from runtime.adaptors.agy import _sandbox, _settings
from runtime.adaptors.base import Failure, Options, Status
from runtime.adaptors.claude import Claude, _arguments
from runtime.adaptors.codex import _check_servers, _check_thread, _launch
from runtime.api import chrome
from runtime.api.base import Driver, Error, Guest
from runtime.api.routes import STRAY, choose_host, dispatch, forward
from runtime.api.spec import ROUTES
from runtime.browse import CLOSED, Refused, answer
from runtime.config import Config, Environment, load
from runtime.conversations.instructions import Prompts
from runtime.events import Events
from runtime.files import safe_name
from runtime.handover import step
from runtime.history import History, Message
from runtime.jobs import Job, Jobs, calling
from runtime.mcp import MCP
from runtime.metadata import BOOT, key
from runtime.operations import clean
from runtime.peers.relay import Failed
from runtime.peers.settings import Peer, Settings
from runtime.projects import Setup, Source
from runtime.roles import making
from runtime.store import Store, StoreError
from runtime.user import User
from runtime.work import Limits, Place, Work, blockers, create_command, worktree


# 環境のルートの中で、閲覧できるものと、保護しているもの。保護しているほうは、試験で作るファイルの、そこから下も書く。
OPENED = "env/venv/pyvenv.cfg", "data/runtime/details/1", "data/conversations/claude/s.jsonl", "data/workspaces/chats/C1/files/up.txt"
SHUT = {"secrets": "/link/FAKE", **dict.fromkeys((
    "env/venv/x.pem", "data/runtime/state.sqlite3", "data/runtime/state.sqlite3-wal", "data/conversations/codex/auth.json",
    "data/conversations/claude/sessions/1.key", "data/workspaces/chats/C1/files/.env"), "")}


class OperationTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / "runtime/outputs").mkdir(parents=True)
        self.jobs = Jobs(self.root / "runtime/outputs")
        projects = dict(name="a", path=str(self.root), description="a", guide="a"),
        mcp = MCP(self.jobs, setup=Setup(projects))
        self.addCleanup(mcp.close)
        self.control = Control(self.jobs, mcp)
        self.calls = mcp.conversations
        self.tasks = self.calls.tasks
        self.front, self.chat = (self.calls._register(r, "claude", "", http=True) for r in ("supervisor", "chat"))
        self.number = self.tasks.create("依頼", "SV1", http=True)
        self.other = self.tasks.create("別の依頼", "SV2", http=True)
        self.worker = self.calls._register("worker", "claude", self.number, http=True)
        self.reviewer = self.calls._register("reviewer", "claude", self.number, http=True)

    def call(self, method: str, path: str, body: object = None, caller: str | None = None) -> int:
        data = b"" if body is None else json.dumps(body).encode()
        try:
            return dispatch(self.control, method, f"/api/v1/{path}", data, caller=caller)[0]
        except Error as error:
            return error.code

    def test_operation_roles(self) -> None:
        """タスクの作成と完了は会話からだけ受け付け、会話からの操作は役割と担当に限り、担当やユーザーを名乗らせない。"""
        progress = dict(current=1, total=2, description="作業")
        for sender, method, path, body in (
            (None, "POST", "tasks/T1/complete", dict(supervisor_id="SV1")),
            (self.chat, "POST", "tasks", dict(request="x", supervisor_id="SV1")),
            (self.front, "POST", "tasks", dict(request="x", supervisor_id="SV2")),
            (self.worker, "POST", "tasks/T1/complete", dict(supervisor_id="SV1")),
            (self.front, "POST", "tasks/T2/complete", dict(supervisor_id="SV2")),
            (self.worker, "PUT", "tasks/T2/progress", progress),
            (self.reviewer, "POST", "tasks/T1/report", dict(text="x")),
            (self.worker, "POST", "tasks/T1/cleanup", dict(discard_ignored=True)),
            (self.worker, "POST", "conversations", dict(provider="claude", role="worker", task_id="T1")),
            (self.chat, "POST", "conversations", dict(provider="claude", role="supervisor")),
            (self.worker, "POST", "conversations/SV1/resume", {}),
            (self.worker, "POST", "restart", {}),
        ):
            with self.subTest(sender=sender and sender.id, path=path, body=body):
                self.assertEqual(self.call(method, path, body, sender.id if sender else None), 403)
        self.assertEqual([t.completed for t in self.tasks.snapshot()], [False, False])
        self.assertFalse(self.control.restarting)
        self.assertEqual(self.call("GET", "tasks/T1", caller=self.reviewer.id), 200)
        self.assertEqual(self.call("PUT", "tasks/T1/progress", progress, self.worker.id), 200)

    def test_anonymous_roles(self) -> None:
        """レビュワーと名無しは、名無しを作ることも操作することもできない。ほかの会話への権限は、名無しがあっても変わらない。"""
        nameless = self.calls._register("anonymous", "claude", "", http=True)
        body, text = dict(provider="claude"), dict(text="x")
        for sender in (self.reviewer, nameless):
            for method, path, sent in (("POST", "conversations/anonymous", body), ("POST", "conversations/AN1/messages", text),
                                       ("PUT", "conversations/AN1/settings", dict(model="x", effort="")),
                                       ("POST", "conversations/AN1/stop", {}), ("POST", "conversations/AN1/resume", {})):
                with self.subTest(sender=sender.id, path=path):
                    self.assertEqual(self.call(method, path, sent, sender.id), 403)
        self.assertEqual([self.call("GET", "conversations/AN1", caller=c.id) for c in (self.reviewer, nameless)], [200, 403])
        self.assertEqual(self.call("POST", "conversations", dict(body, role="anonymous")), 400)
        for sender in (self.chat, self.front, self.worker):
            with self.subTest(sender=sender.id):
                self.assertEqual(self.call("POST", "conversations/AN1/messages", text, sender.id), 409)  # 許され、動いていないため断られる。
                self.assertEqual(self.call("POST", "conversations/C1/messages", text, sender.id), 403)

    def make(self, number: str) -> Path:
        """作成のコマンドが成功した記録と場所だけを用意する。"""
        tree = worktree(self.root, "topic")
        tree.mkdir(parents=True, exist_ok=True)
        self.jobs._put(Job(len(self.jobs.records()) + 1, create_command(self.root, "topic"), making(number),
                           self.root, state="finished", returncode=0))
        return tree

    def test_keep_used_place(self) -> None:
        """タスクが未完了か、ほかのタスクが作業場所を使っていれば削除しない。"""
        place = replace(Work(), places=(Place("a"),), branch="topic")
        for number in (self.number, self.other):
            self.tasks.arrange(number, lambda *_: place, lambda: self.calls.setup.projects)
        tree = self.make(self.number)
        with self.assertRaisesRegex(ValueError, "完了か取りやめ"):
            clean(self.calls, self.front, self.number, True)
        self.tasks.complete(self.number, "SV1")
        with self.assertRaisesRegex(ValueError, self.other):
            clean(self.calls, self.front, self.number, True)
        self.assertEqual(self.jobs.running(), [])
        self.assertTrue(tree.is_dir())

    def test_limits(self) -> None:
        """不正な設定では起動せず、再読込時は最後に有効だった上限を保つ。"""
        place = Environment(self.root)
        place.config.mkdir()
        source = Source(place)
        place.settings.write_text("[limits]\nworkers=2\n")
        mcp = MCP(self.jobs, setup=source.load(), source=source)
        self.addCleanup(mcp.close)
        for value in ("workers=true", "workers=-1", "workers=nan", "worker=1"):
            place.settings.write_text(f"[limits]\n{value}\n")
            with self.subTest(value=value), self.assertRaises(OSError):
                source.load()
            self.assertEqual(mcp.conversations.refresh().limits, Limits(2))

    def test_worker_limit(self) -> None:
        """実行中のタスク数が上限に達していれば開始を拒む。"""
        works = {"T1": Work(), "T2": Work(stage="working")}
        self.assertTrue(blockers("T1", works, Limits(1)))
        self.assertFalse(blockers("T1", works, Limits(2)))
        self.assertTrue(blockers("T1", {"T1": Work()}, Limits(0)))


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_broken_store(self) -> None:
        """破損した記録を空の DB で上書きしない。"""
        path = self.root / "state.sqlite3"
        data = b"broken" * 1000
        path.write_bytes(data)
        with self.assertRaises(StoreError):
            Store(self.root)
        self.assertEqual(path.read_bytes(), data)

    def test_save_failure(self) -> None:
        """保存できない変更は受け付けず、以後も断って記録との食い違いを広げない。"""
        store = Store(self.root)
        self.addCleanup(store.close)
        jobs = Jobs(store.outputs, Events(store))
        mcp = MCP(jobs)
        self.addCleanup(mcp.close)
        tasks = mcp.conversations.tasks
        store.append(1, {"id": 1})  # 次のイベントの保存だけを失敗させる。
        with self.assertRaises(StoreError):
            tasks.create("依頼", "SV1")
        self.assertEqual((tasks.snapshot(), tasks.events.after(0), store.load("task")), ([], [], []))
        with self.assertRaises(StoreError):
            jobs.shell("touch marker", "確認", self.root, background=False)
        self.assertFalse((self.root / "marker").exists())
        with self.assertRaises(StoreError):
            tasks.events.ensure_saved()


class _Connected(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "runtime"
        self.root.mkdir()
        # AI は起動せず、接続に渡す条件だけを確かめる。
        starting = patch("runtime.adaptors.start", side_effect=self.connect)
        self.start = starting.start()
        self.addCleanup(starting.stop)
        able = patch("runtime.adaptors.capability", return_value=Claude.capabilities)
        able.start()
        self.addCleanup(able.stop)
        for name, value in (("obstacle", ""), ("usual", "claude")):  # CLI の有無とログインによらない。
            fixed = patch(f"runtime.adaptors.{name}", return_value=value)
            fixed.start()
            self.addCleanup(fixed.stop)
        self.open()

    def connect(self, *_: object, **__: object) -> Mock:
        # 終了の対象にならないよう、実在しない PID にする。macOS では 0 も実在し、killpg(0) は自分のグループを止める。
        ai = Mock(spec=Claude, pid=2**31 - 1, capabilities=Claude.capabilities, given=None)
        ai.wait.side_effect = subprocess.TimeoutExpired("claude", 0)
        ai.stop.side_effect = ai.finish.side_effect = lambda: setattr(ai.wait, "side_effect", None)
        ai.settled.return_value = True
        ai.status.return_value = Status(session="s-1")
        ai.models.return_value, ai.applied.return_value, ai.window.return_value = [], ("", ""), None
        ai.measured.side_effect = lambda model: ai.status().context_max
        ai.send.return_value = "答え"
        return ai

    def open(self) -> None:
        """ランタイムの起動時と同じ順に読み込む。"""
        store = Store(self.root)
        self.addCleanup(store.close)
        self.store = store
        self.mcp = MCP(Jobs(store.outputs, Events(store)))
        self.addCleanup(self.mcp.close)
        self.calls = self.mcp.conversations
        self.control = Control(self.mcp.jobs, self.mcp)

    def reopen(self) -> None:
        self.mcp.close()
        self.store.close()
        self.open()
        self.calls.recover()
        self.start.reset_mock()

    def talk(self, history: History) -> None:
        self.calls._target(history.id, http=True).send("依頼").result(5)


class LaunchTest(_Connected):
    def boot(self) -> int:
        """ランタイムを起動し直し、AI に接続した回数を返す。"""
        self.reopen()
        self.calls.launch()
        return self.start.call_count

    def test_launch(self) -> None:
        """起動と再開のどちらでも統括を重複して起動しない。"""
        self.assertEqual(self.boot(), 1)
        self.talk(self.calls.history("SV1"))
        self.assertEqual(self.boot(), 1)
        self.assertEqual((self.calls._front, len(self.calls.histories())), ("SV1", 1))

    def test_restore_ending(self) -> None:
        """最後の終了の分だけを復元する。動いている会話と、不明な終わり方には、前の終了の記録を使わない。"""
        cases = (("stopped",), "stopped"), ((None,), None), (("stopped", None), None), (("failed", "finished"), "finished")
        wants = dict[str, tuple[bool, str | None]]()
        for endings, want in cases:
            history = self.calls._register("chat", "claude", "", http=True)
            for count, ending in enumerate(endings):
                if count:
                    history.start()
                history.stop(ending)
            wants[history.id] = False, want
        for again in (False, True):
            history = self.calls._register("chat", "claude", "", http=True)
            if again:  # 前の終了の記録を残したまま動いている。
                history.stop("stopped")
                history.start()
            wants[history.id] = True, None
        self.mcp.close()
        self.store.close()
        self.open()
        self.assertEqual({h.id: (h.running, h.ending) for h in self.calls._history.values()}, wants)

    def test_anonymous_tools(self) -> None:
        """名無しにはシェルを渡さず、指定した内蔵のツールだけを、再開の後も同じように渡す。"""
        def create(**body: object) -> int:
            return dispatch(self.control, "POST", "/api/v1/conversations/anonymous", json.dumps(dict(provider="claude", **body)).encode())[0]

        for tools in (["shell"], ["web_search", "output"], "web_search"):
            with self.subTest(tools=tools), self.assertRaises(Error):
                create(tools=tools)
        self.start.assert_not_called()
        for number, body in enumerate((dict[str, object](), dict[str, object](tools=["web_search"])), 1):
            self.assertEqual(create(**body), 201)
            history = self.calls.history(f"AN{number}")
            self.talk(history)
            self.calls.stop_http(history.id)
            self.calls.resume_http(history.id)
            given = [call.kwargs["allowed"] for call in self.start.call_args_list[-2:]]
            self.assertEqual(given, [frozenset(cast(list[str], body.get("tools", [])))] * 2)

    def notices(self) -> list[Message]:
        """表に届いた起動の通知。処理中の発言が終わるまで待つ。"""
        for conversation in self.calls._active:
            conversation._turns.submit(lambda: None).result(5)
        return [m for m in self.calls.history("SV1")._messages if key(m.metadata) == BOOT]

    def test_boot_notice_repeated(self) -> None:
        """異常終了を繰り返しても、前の通知から何も答えていなければ送らない。再起動の操作の後は送る。"""
        self.boot()
        self.talk(self.calls.history("SV1"))
        self.start.side_effect = lambda *_, **__: self.failing()
        for planned, count in ((False, 1), (False, 1), (True, 2), (False, 2)):
            if planned:
                self.control.restart()
            self.boot()
            with self.subTest(planned=planned, count=count):
                self.assertEqual(len(self.notices()), count)

    def failing(self) -> Mock:
        ai = self.connect()
        ai.send.side_effect = EOFError
        return ai

    def test_launch_failure(self) -> None:
        """起動や再開に失敗しても、繰り返さず、別の統括も起動しない。"""
        # 起動前の確認コマンドの失敗でも、ランタイムを止めない。
        self.start.side_effect = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.boot(), 1)
        self.start.side_effect = self.connect
        self.talk(self.calls.start_http("supervisor", "", provider="claude"))
        self.start.side_effect = OSError
        self.assertEqual(self.boot(), 1)
        for _ in range(3):
            self.calls.reap()
            step(self.calls, self.control.start_successor)
        self.start.assert_called_once()


class NeedsUserTest(_Connected):
    """ユーザーの対応待ちの保存。発言や返答に残る印とは別に変わる。"""

    def setUp(self) -> None:
        super().setUp()
        for role in ("supervisor", "chat", "anonymous"):
            self.calls.start_http(role, "", provider="claude")
        self.busy, self.free = Event(), Event()
        self.addCleanup(self.free.set)

    def call(self, method: str, path: str, body: object, caller: str | None = None) -> int:
        try:
            return dispatch(self.control, method, f"/api/v1/{path}", json.dumps(body).encode(), caller=caller)[0]
        except Error as error:
            return error.code

    def waiting(self) -> list[object]:
        """対応待ちの会話。保存した記録とも照合する。"""
        listed = [h["id"] for h in self.calls.histories() if h["needs_user"]]
        self.assertEqual([saved["id"] for saved in self.store.load("catalog") if saved["needs_user"]], listed)
        return listed

    def ask(self) -> None:
        self.assertEqual(self.call("POST", "self/messages", dict(to="C1", text="確認", needs_user=True), "SV1"), 202)

    def test_changes(self) -> None:
        """ユーザーの対応を求めたときに付き、ユーザーの発言かアーカイブで消える。断られた発言や、ほかの発言では変わらない。"""
        ask, say = dict(to="C1", text="x", needs_user=True), dict(text="x")
        for lit, method, path, body, caller, code in (
            (False, "POST", "self/messages", dict(ask, to="supervisor"), "C1", 403), (False, "POST", "self/messages", dict(ask, needs_user=False), "SV1", 202),
            (True, "POST", "self/messages", ask, "SV1", 202), (True, "POST", "self/messages", dict(to="C1", text="x"), "SV1", 202),
            (True, "POST", "conversations/C1/messages", say, "SV1", 403), (True, "POST", "conversations/C1/messages", dict(text="x", file_ids=["F9"]), None, 404),
            (True, "PUT", "conversations/C1/archive", dict(archived=True), "SV1", 403), (True, "PUT", "conversations/C1/archive", dict(archived=False), None, 200),
            (False, "POST", "conversations/C1/messages", say, None, 202), (True, "POST", "self/messages", ask, "SV1", 202),
            (False, "PUT", "conversations/C1/archive", dict(archived=True), None, 200), (False, "PUT", "conversations/C1/archive", dict(archived=False), None, 200),
        ):
            with self.subTest(path=path, body=body, caller=caller):
                self.assertEqual((self.call(method, path, body, caller), self.waiting()), (code, ["C1"] if lit else []))

    def test_response(self) -> None:
        """チャットの返答の印でだけ付く。外しても残り、伝わった追加指示で消える。"""
        def send(*_: object) -> str:
            self.busy.set()
            self.free.wait(5)
            return "答え"

        for name in ("SV1", "AN1", "C1"):
            self.busy.clear()
            conversation = self.calls._target(name, http=True)
            conversation._wake().send.side_effect = send  # type: ignore[attr-defined]
            conversation.send("依頼")
            self.assertTrue(self.busy.wait(5))
            if name != "AN1":
                self.assertEqual(self.call("PUT", "self/response/metadata", dict(needs_user=True), name), 200)
            self.assertEqual(self.waiting(), ["C1"] if name == "C1" else [])
        self.assertEqual((self.call("PUT", "self/response/metadata", dict(needs_user=False), "C1"), self.waiting()), (200, ["C1"]))
        for passed in (False, True):
            conversation._wake().steer.return_value = passed  # type: ignore[attr-defined]
            self.assertEqual(self.call("POST", "conversations/C1/steer", dict(message_id=1, text="x")), 202)
            conversation._controls.submit(lambda: None).result(5)
            self.assertEqual(self.waiting(), [] if passed else ["C1"])

    def test_saved(self) -> None:
        """再起動の後も残り、発言と別々には確定しない。項目のない以前の記録では付いていない。"""
        self.ask()
        self.reopen()
        self.assertEqual(self.waiting(), ["C1"])
        count = len(self.store.load("message/C1"))
        with patch.object(self.store, "append", side_effect=StoreError), self.assertRaises(StoreError):
            self.calls.post("C1", "x")
        self.assertEqual((self.waiting(), len(self.store.load("message/C1"))), (["C1"], count))
        saved = next(saved for saved in self.store.load("catalog") if saved["id"] == "C1")
        self.store.put("catalog", "C1", {name: value for name, value in saved.items() if name != "needs_user"})
        self.reopen()
        self.assertFalse(self.calls.history("C1").needs_user)


class OverviewTest(_Connected):
    """画面は GET /overview の差分を番号で入れ替えるだけなので、変化が漏れると、取り直すまで古い値を見せ続ける。"""

    def setUp(self) -> None:
        super().setUp()
        self.seen = dict[str, Any]()
        self.error: Exception | None = None  # AI の返答の失敗

    def tearDown(self) -> None:
        for job in self.mcp.jobs.running():
            self.mcp.jobs.stop(job.number)

    def call(self, method: str, path: str, body: object = None, caller: str | None = None) -> Any:
        try:
            return dispatch(self.control, method, f"/api/v1/{path}", b"" if body is None else json.dumps(body).encode(), caller=caller)[1]
        except Error as error:
            return error.code

    def read(self) -> None:
        """画面と同じように、全体なら入れ替え、差分なら番号ごとに重ねる。"""
        new = self.call("GET", f"overview?after={self.seen['event_id']}" if self.seen else "overview")
        old = {} if new["whole"] else self.seen
        self.seen = {**new, "conversations": {**old.get("conversations", {}), **{c["id"]: c for c in new["conversations"]}},
                     "tasks": {**old.get("tasks", {}), **{t["id"]: t for t in new["tasks"]}}}

    def differs(self) -> object:
        """重ねた状態と、取り直した全体か一覧とで、違う値。"""
        held, whole = self.seen, self.call("GET", "overview")
        now = {**{c["id"]: c for c in self.call("GET", "conversations")["items"]}, **{t["id"]: t for t in self.call("GET", "tasks")["items"]}}
        for name in ("instance", "event_id", "restarting", "restarting_at", "supervisor", "jobs"):
            if held[name] != whole[name]:
                return name, held[name], whole[name]
        lost = [job.number for job in self.mcp.jobs.records() if job.state == "unknown" and job.missed]
        if [job["id"] for job in held["jobs"] if job["state"] == "unknown"] != lost:
            return "jobs", held["jobs"], lost
        if odd := [c for c in now.values() if c.get("left") and (c["running"] or not c["bad"])]:
            return "left があるのに、稼働中か bad がない", odd
        for name in ("conversations", "tasks"):
            fresh = {item["id"]: item for item in whole[name]}
            for number in fresh.keys() | held[name].keys():
                want = fresh.get(number) or {**now[number], **({"active_at": self.control.events.trace(number).at} if name == "tasks" else {})}
                if held[name].get(number) != want:
                    return number, held[name].get(number), want
        return None

    def check(self, step: object) -> None:
        """AI の返答などは別のスレッドで進むので、落ち着くまで読み続ける。漏れた変化は、読み続けても届かない。"""
        for _ in range(300):
            self.control.jobs.idle()
            self.read()
            if (found := self.differs()) is None:
                return
            sleep(0.01)
        self.fail(f"{step}: {found}")

    def act(self, dice: Random, step: int) -> object:
        """できる操作を一つ選ぶ。"""
        calls, tasks = self.call("GET", "conversations")["items"], self.call("GET", "tasks")["items"]
        live, ended = [c for c in calls if c["running"]], [c for c in calls if c["resumable"]]
        chats, talks = [c for c in live if c["role"] == "chat"], [c for c in calls if c["role"] in ("chat", "anonymous")]
        front, text = self.calls._front, {"text": f"発言 {step}"}
        opened = [t for t in tasks if not t["completed"]]
        workers = [(t, c) for t in opened for c in live if c["role"] == "worker" and c["task_id"] == t["id"]]
        reported = [(t, c) for t, c in workers if t["report"] and not t["reopened"]]
        working = [(t, c) for t, c in workers if not t["report"] or t["reopened"]]

        def create() -> None:
            number = self.call("POST", "tasks", {"request": f"# 依頼 {step}", "supervisor_id": front}, front)["id"]
            self.calls.tasks.change(number, "task.stage", lambda work, _: replace(work, stage="working"))

        def send_back(task: dict[str, Any], worker: str) -> object:  # 担当が見た報告だけを差し戻せる。
            self.call("POST", f"tasks/{task['id']}/receive", {"round": task["report"]["round"]}, front)
            return self.call("POST", "self/messages", {"to": worker, **text}, front)

        choices = list[tuple[str, list[Any], Callable[[Any], object]]]([
            ("say", live, lambda c: self.call("POST", f"conversations/{c['id']}/messages", text)),
            ("ask", chats, lambda c: self.call("POST", "self/messages", {"to": c["id"], **text, "needs_user": True}, front)),
            ("archive", talks, lambda c: self.call("PUT", f"conversations/{c['id']}/archive", {"archived": not c["archived"]})),
            ("settings", live, lambda c: self.call("PUT", f"conversations/{c['id']}/settings", {"model": f"m{step}", "effort": "high"})),
            ("stop", live[1:], lambda c: self.call("POST", f"conversations/{c['id']}/stop")),
            ("resume", ended, lambda c: self.call("POST", f"conversations/{c['id']}/resume", {"model": f"r{step}"})),
            ("title", chats, lambda c: self.call("PUT", "self/title", {"title": f"題 {step}"}, c["id"])),
            ("reside", [c for c in calls if c["role"] == "anonymous"], lambda c: self.call("PUT", f"conversations/{c['id']}/resident", {"resident": not c["resident"]})),
            ("open", [0], lambda _: self.call("POST", "conversations", {"role": "chat", "provider": "claude"})),
            ("create", [0], lambda _: create()),
            ("start", opened, lambda t: self.call("POST", "conversations", {
                "role": dice.choice(("worker", "worker", "reviewer")), "provider": "claude", "task_id": t["id"]})),
            ("progress", working, lambda x: self.call(
                "PUT", f"tasks/{x[0]['id']}/progress", {"current": 1, "total": 2, "description": f"{step}"}, x[1]["id"])),
            ("report", working, lambda x: self.call("POST", f"tasks/{x[0]['id']}/report", text, x[1]["id"])),
            ("return", reported, lambda x: send_back(x[0], x[1]["id"])),
            ("question", opened, lambda t: self.call("PUT", f"tasks/{t['id']}/question", {"question": text["text"], "question_target": "user"}, front)),
            ("answer", opened, lambda t: self.call("POST", f"tasks/{t['id']}/resume", caller=front)),
            ("after", opened, lambda t: self.call("PUT", f"tasks/{t['id']}/work", {
                "places": [], "after_task_ids": [dice.choice(tasks)["id"]], "branch": ""}, front)),
            ("complete", [t for t in opened if not t["work"]["question"]], lambda t: self.calls.tasks.complete(t["id"], front)),
            ("cancel", [t for t in opened if all(c["task_id"] != t["id"] for c in live)],
             lambda t: self.call("POST", f"tasks/{t['id']}/cancel", caller=front)),
            ("next", [0], lambda _: self.call("PUT", "supervisor/next", {"provider": dice.choice(("claude", "codex"))})),
            ("job", live, lambda c: self.job(c["id"], dice.choice(("true", "exec sleep 60")))),
            ("end", self.mcp.jobs.running(), lambda job: self.mcp.jobs.stop(job.number)),
            ("handover", [0], lambda _: self.handover(front)),
            ("fail", [0], lambda _: setattr(self, "error", dice.choice(
                (None, None, EOFError(), Failure("x", "limit", "unsent"), Failure("x", "interrupted", "sent"))))),
        ])
        choices = [choice for choice in choices if choice[1]]
        often = {"say": 4, "start": 3, "report": 3, "return": 3, "job": 3}
        (kind, among, act), = dice.choices(choices, [often.get(choice[0], 1) for choice in choices])
        done = act(dice.choice(among))
        return kind, done if isinstance(done, int) else "ok"

    def job(self, origin: str, command: str) -> None:
        token = calling.set(lambda: origin)
        try:
            self.mcp.jobs.shell(command, "模擬", self.root, background=True)
        finally:
            calling.reset(token)

    def handover(self, front: str) -> None:
        """後任は、準備を求める発言への返答中に、準備ができたと知らせる（connect）。"""
        self.call("POST", "supervisor/handover", {"supervisor_id": front})
        for _ in range(20):
            step(self.calls, self.control.start_successor)
            sleep(0.002)

    def connect(self, *_: object, **__: object) -> Mock:
        def send(*_: object) -> str:
            ai.status.return_value = Status(session="s-1")  # 本物でも、返答で初めて届く。
            if self.error is not None:
                raise self.error
            if (handover := self.calls._handover) is not None:
                self.call("POST", "supervisor/ready", caller=handover.target.number)
            return "答え"

        def set_model(*_: object) -> None:
            if self.error is not None:
                raise self.error

        ai = super().connect()
        ai.status.return_value = Status()
        ai.send.side_effect, ai.set_model.side_effect = send, set_model
        return ai

    def test_changes(self) -> None:
        """どの変化の後でも、差分を重ねた状態が、取り直した状態と同じになる。"""
        dice = Random(326)
        for role in ("supervisor", "chat", "chat", "anonymous"):
            self.calls.start_http(role, "", provider="claude")
        self.check("最初")
        for number in range(400):
            if number % 100 == 99:
                self.reopen()
                self.mcp.jobs.recover()  # 実行中のコマンドが結果不明になる。
                self.calls.launch()
                self.seen = {}
                self.check("起動し直し")
            self.check((number, self.act(dice, number)))


class HostTest(_Connected):
    """別ホストとの通信は電文だけを模擬する。"""

    def setUp(self) -> None:
        super().setUp()
        self.calls.start_http("chat", "", provider="claude")
        self.calls.start_http("supervisor", "", provider="claude")
        self.calls.tasks.create("依頼", "SV1", http=True)
        settings = Settings("home1", {"desktop-pc": Peer("desktop-pc", self.root / "key", "127.0.0.1")})
        self.place = Environment(self.root.parent / "place")
        self.control = Control(self.mcp.jobs, self.mcp, Config(self.place, link=settings))
        self.addCleanup(self.control.peers.close)
        assert self.control.peers._remote is not None
        self.remote = self.control.peers._remote
        self.remote.met("desktop-pc", True)

    def visit(self, target: str, **fields: object) -> object:
        """desktop-pc から届いた要求への、状態コードと応答。処理せずに断れば refused。"""
        frame = dict[str, object](type="request", id=os.urandom(16).hex(), method="GET", target=f"/api/v1{target}", instance="",
                                  conversation="C1", role="chat")
        taken = self.remote.receive("desktop-pc", {**frame, **fields})
        assert taken is not None
        if taken["type"] == "refused":
            return "refused"
        self.remote.serve(self.control)
        for _ in range(500):  # ファイルの読み取りは操作ループの外で進む。
            response = self.remote.next("desktop-pc", set())
            if response is not None and response["type"] == "response":  # コピーは、先に進みも伝える。
                self.answer = json.loads(zlib.decompress(b64decode(str(response["data"]))))
                return response["code"]
            sleep(0.01)
        self.fail("電文への応答がありません")

    def test_forged(self) -> None:
        """電文が名乗るホストを使わず、形の合わない役割と会話は処理せずに断る。"""
        with patch("runtime.api.routes.visited", return_value=(200, {})) as visited:
            self.assertEqual(self.visit("/tasks", host="home1", peer="home1"), 200)
            self.assertEqual(visited.call_args.args[-1], Guest("desktop-pc", "C1", "chat"))
            for role, conversation in (("user", ""), ("chat", "SV1"), ("supervisor", "C1")):
                with self.subTest(role=role, conversation=conversation):
                    self.assertEqual(self.visit("/tasks", role=role, conversation=conversation), "refused")

    def test_visitor(self) -> None:
        """手元と同じ会話番号でも、非公開の情報の取得や書き込みは許さない。"""
        self.assertEqual(self.visit("/conversations/C1/messages"), 200)
        self.assertEqual(self.visit("/conversations/C1/prompt"), 403)
        for path in ("/restart", "/tasks/T1/cancel"):
            with self.subTest(path=path):
                code = self.visit(path, method="POST", role="supervisor", conversation="SV1")
                self.assertEqual(code, 403)
        self.assertFalse(self.control.restarting)

    def copy(self, role: str, conversation: str, number: str) -> object:
        body = json.dumps({"number": number, "path": "sub/曲.wav"}).encode()
        return self.visit("/files/copy", method="POST", role=role, conversation=conversation, body=b64encode(body).decode())

    def test_copy(self) -> None:
        """別ホストから届くコピーは、認証済みのホストと役割で決まる場所にだけ保存し、既存のファイルを残す。"""
        page = json.dumps({"size": 1, "version": "1", "encoding": "utf-8", "data": "a", "next_offset": 1, "more": False}).encode()
        peers = self.calls.places.workspaces / "peers"
        with patch.object(self.control.peers, "read", return_value=lambda: (200, page)) as read:
            for role, conversation, number, folder, source in (
                    ("chat", "C1", "C1", "chats/C1", "workspaces/chats/C1"), ("partner", "P1", "p1", "partners/p1", "workspaces/partners/p1"),
                    ("reviewer", "A1", "T1", "tasks/T1", "tmp/T1"), ("", "", "", "user", "workspaces/user")):
                for name in ("曲.wav", "曲 (1).wav"):
                    with self.subTest(role=role, name=name):
                        self.assertEqual(self.copy(role, conversation, number), 201)
                        self.assertEqual(self.answer["absolute_path"], str(peers / "desktop-pc" / folder / name))
                        self.assertIn(quote(f"sagisawa-system:/data/{source}/sub/曲.wav", safe=""), read.call_args.args[1])
            for role, conversation, number in (("chat", "C1", "C2"), ("partner", "P1", "../x"), ("worker", "A1", "C1"), ("", "", "C1")):
                with self.subTest(role=role, number=number):
                    self.assertEqual(self.copy(role, conversation, number), 400)
        self.assertEqual(sorted(path.name for path in peers.rglob("*") if path.is_file()), ["曲 (1).wav"] * 4 + ["曲.wav"] * 4)

    def test_reviewer_copy(self) -> None:
        """レビュワーが host を付けて書き込めるのは、ファイルのコピーだけ。"""
        reviewer = self.calls._register("reviewer", "claude", "T1", http=True).id
        allowed = list[str]()
        with patch.object(self.control.peers, "copy"):
            for route, methods in ROUTES.items():
                for method in methods.keys() - {"GET"}:
                    path = route.replace("{id}", {"jobs": "1", "tasks": "T1", "partners": "p1", "pc": "windows-k1"}.get(route.split("/")[1], "C1" if "/conversations/" in route else "0" * 32))
                    try:
                        host, rest, own = choose_host(self.control, method, f"/api/v1{path}?host=desktop-pc")
                        forward(self.control, host, method, rest, b'{"path":"a","direction":"send"}', "", reviewer, own=own)
                        allowed.append(route)
                    except Error as error:
                        self.assertEqual((route, error.code), (route, 403))
        self.assertEqual(allowed, ["/files/copy"])

    def test_drivers(self) -> None:
        """Chrome と computer_use を操作できるのはチャットとパートナーだけ。別ホストの電文が名乗る役割は使わず、ほかの種類の経路も通さない。"""
        tabs, windows = "/chrome/tabs", "/computer-use/apps"
        cases = {(kind, tabs if kind == "chrome" else windows, conversation): role for kind in ("chrome", "computer_use")
                 for conversation, role in {"C1": "chat", "P1": "partner", "SV1": "", "A1": "", "AN1": "", "": ""}.items()}
        for (kind, path, conversation), role in {**cases, ("chrome", windows, "C1"): "", ("computer_use", tabs, "C1"): ""}.items():
            relay = self.control.peers._drives[kind]
            relay.met("desktop-pc", True)
            frame = dict[str, object](type="request", method="GET", target=f"/api/v1{path}", instance="", body="", link="0" * 32, title="")
            with self.subTest(kind=kind, path=path, conversation=conversation), patch("runtime.api.routes.visited", return_value=(200, {})) as visited:
                taken = relay.receive("desktop-pc", {**frame, "id": os.urandom(16).hex(), "conversation": conversation, "role": "chat"})
                assert taken is not None
                self.assertEqual(taken["type"], "taken" if role else "refused")
                if role:
                    relay.serve(self.control)
                    self.assertEqual(visited.call_args.args[4].role, role)
        for role in ("supervisor", "worker", "reviewer", "anonymous"):
            caller = self.calls._register(role, "claude", "T1" if role in ("worker", "reviewer") else "", http=True).id
            for host_name in ("", "?host=desktop-pc"):
                with self.subTest(role=role, host=host_name), self.assertRaises(Error) as refused:
                    if host_name:
                        forward(self.control, "desktop-pc", "GET", "/api/v1/chrome/tabs", b"", "", caller, own=False)
                    else:
                        dispatch(self.control, "GET", "/api/v1/chrome/tabs", b"", caller=caller)
                self.assertEqual(refused.exception.code, 403)

    def test_pc(self) -> None:
        """PC 操作の管理は、どの経路も、会話・別のホストの会話・確かめられない接続からは読めず、許可や回答も変えられない。"""
        routes = [(method, route.replace("{id}", "windows-k1")) for route, methods in ROUTES.items() if route.startswith("/pc/") for method in methods]
        self.assertTrue(routes)
        callers = "C1", "SV1", STRAY, Guest("desktop-pc", "C1", "chat"), Driver("desktop-pc", "C1", "chat", "0" * 32, "")
        with patch("runtime.api.routes.pc.handle") as handle:
            for method, route in routes:
                for caller in callers:
                    with self.subTest(route=route, caller=caller), self.assertRaises(Error) as refused:
                        dispatch(self.control, method, f"/api/v1{route}", b"{}", caller=caller)
                    self.assertEqual(refused.exception.code, 403)
                with self.subTest(route=route), self.assertRaises(Error) as refused:  # ユーザーと確かめられない接続が、別のホストを指定した。
                    choose_host(self.control, method, f"/api/v1{route}?host=desktop-pc", "0" * 32)
                self.assertEqual(refused.exception.code, 403)
        handle.assert_not_called()

    def test_computer_use(self) -> None:
        """computer_use は、有効な割り当てのあるチャットとパートナーだけが使える。別ホストへ送るときも、送る前に確かめる。"""
        def codes(chat: object, partner: object, commands: object = None) -> list[int]:
            control = Control(self.mcp.jobs, self.mcp, Config(self.place, commands=commands or {}, chat=chat))
            self.calls.commands.assign("p1", partner, "partners.p1.commands")
            found = list[int]()
            for caller in callers:
                try:
                    found.append(dispatch(control, "GET", "/api/v1/computer-use/status", b"", caller=caller)[0])
                except Error as error:
                    found.append(error.code)
            return found

        others = [self.calls._register(role, "claude", "T1" if role in ("worker", "reviewer") else "", http=True).id
                  for role in ("supervisor", "worker", "reviewer", "anonymous")]
        callers = [None, "C1", *(self.calls._register("partner", "claude", name, http=True).id for name in ("p1", "p2")), *others,
                   Guest("desktop-pc", "C1", "chat")]
        on, denied = {"commands": ["computer_use"]}, [403] * 4 + [200]  # 別のホストの会話には、状態だけを答える。
        for chat, partner, commands, expected in (
                ({}, [], None, [200, 403, 403, 403]), (on, [], None, [200, 200, 403, 403]), ({}, ["computer_use"], None, [200, 403, 200, 403]),
                ({"commands": ["computer_use", 1]}, "computer_use", None, [200, 403, 403, 403]),
                (on, ["computer_use"], {"computer_use": {"path": sys.executable, "description": "a"}}, [200, 403, 403, 403])):
            with self.subTest(chat=chat, partner=partner, commands=commands):
                self.assertEqual(codes(chat, partner, commands), [*expected, *denied])
        for caller, method, path in ((None, "GET", "apps"), (STRAY, "GET", "status"), ("C1", "GET", "status"), ("C1", "GET", "apps"), ("C1", "POST", "input/invoke"), (others[0], "POST", "input/invoke")):
            with self.subTest(caller=caller, path=path), self.assertRaises(Error) as refused:
                forward(self.control, "desktop-pc", method, f"/api/v1/computer-use/{path}", b"", "", caller, own=False)
            self.assertEqual(refused.exception.code, 403)
        with self.assertRaises(Error) as refused:
            dispatch(self.control, "GET", "/api/v1/computer-use/apps", b"", caller=Guest("desktop-pc", "C1", "chat"))
        self.assertEqual(refused.exception.code, 403)

    def test_browse(self) -> None:
        """別ホストからの閲覧でも、記録や実行環境は見せ、秘密は、あることだけを見せる。"""
        shared = self.root.parent / "shared"
        for file, text in {shared / "a.txt": "x", shared / "secrets/k": "FAKE", **{self.place.root / path: "x" for path in OPENED},
                           **{self.place.root / (path + rest): "FAKE" for path, rest in SHUT.items()}}.items():
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        self.place.config.mkdir(parents=True)
        self.place.settings.write_text(f"[files]\ntop = '{shared}'\n[files_policy]\nexclude = []\n", encoding="utf-8")
        for path in ("top:/a.txt", *(f"sagisawa-system:/{path}" for path in OPENED)):
            with self.subTest(path=path):
                self.assertEqual(self.visit(f"/files/read?path={path}"), 200)
                self.assertEqual(self.answer["data"], "x")
        for path in ("top:/secrets", *(f"sagisawa-system:/{path}" for path in SHUT)):
            with self.subTest(path=path):
                self.assertEqual(self.visit(f"/files/stat?path={path}"), 200)
                self.assertEqual(self.answer["closed_reason"], "protected")
                for asked in (f"list?path={path}", f"read?path={path}", *(f"{each}?path={path}/{name}" for each in ("list", "stat", "read") for name in ("link", "none"))):
                    self.assertEqual((asked, self.visit(f"/files/{asked}")), (asked, 403))
                    self.assertEqual(self.answer, {"error": CLOSED["protected"], "closed_reason": "protected"})
        self.assertEqual(self.visit("/files/list?path=sagisawa-system:/"), 200)
        self.assertEqual([item["name"] for item in self.answer["items"] if item["closed_reason"]], ["secrets"])


class SettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.place = Environment(root / "place")
        written = root / "elsewhere/config"
        written.mkdir(parents=True)
        (self.place.root / "code").mkdir(parents=True)
        platform.link_folder(self.place.config, written)

    def test_linked_config(self) -> None:
        """設定のフォルダがリンクでも、相対パスは環境の中を指す。"""
        self.place.settings.write_text('projects = "projects.toml"\n')
        (self.place.config / "projects.toml").write_text('[projects.a]\npath = "../code"\ndescription = "a"\nguide = "a.md"\n')
        [project] = Source(self.place).load().projects
        self.assertEqual(project["path"], str(self.place.root / "code"))

    def test_keys(self) -> None:
        """共有鍵は、決まったフォルダの中のファイル名だけで選ぶ。"""
        def link(peer: str) -> Config:
            self.place.settings.write_text(f'[link]\nname = "a"\nlisten = "127.0.0.1:1"\n[link.peers]\nb = {peer}\n')
            return load(self.place)

        for peer, name in (("{}", "sagisawa.key"), ('{ key = "b.key" }', "b.key")):
            found = link(peer).link
            assert found is not None
            self.assertEqual(found.peers["b"].key, self.place.secrets / "link" / name)
        for key in ("../b.key", "/b.key", "x/b.key", "..", ""):
            with self.subTest(key=key):
                config = link(f'{{ key = "{key}" }}')
                self.assertIsNone(config.link)
                self.assertTrue(config.link_failure)

    def test_unknown(self) -> None:
        """決めていない項目を、黙って無視しない。"""
        self.place.settings.write_text('project = "projects.toml"\n')
        with self.assertRaisesRegex(OSError, "知らない項目です: project$"):
            load(self.place)


class BrowseTest(unittest.TestCase):
    """登録したフォルダの閲覧。偽の秘密だけを使い、中身や、保護したフォルダの中の名前の FAKE が、どこからも出ないことを見る。"""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        self.top, self.place = self.root / "top", Environment(self.root / "place")
        self.hidden = "closed", "secrets", "sub/.env", "sub/Server.PEM", ".git/config"
        files = "closed/x", "closed/FAKE", "secrets/k", "secrets/FAKE", *self.hidden[2:]
        for file, text in {**{self.top / path: "FAKE" for path in files}, **{self.place.root / (path + rest): "FAKE" for path, rest in SHUT.items()},
                           **{self.place.root / path: "見える" for path in OPENED}}.items():
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
        (self.top / "a.txt").write_text("あいう", encoding="utf-8")
        (self.top / "sub/b2.txt").write_text("b")
        self.place.config.mkdir()
        (self.place.data / "note.txt").write_text("n")
        self.write()

    def write(self, files: str | None = None, policy: str = '[files_policy]\nexclude = ["top:/closed"]\n') -> None:
        files = f"[files]\ntop = '{self.top}'\nall = '{self.root}'\n" if files is None else files
        self.place.settings.write_text(files + policy, encoding="utf-8")

    def ask(self, operation: str, path: str) -> Any:
        """応答に秘密や実際の場所が含まれないことも確かめる。"""
        try:
            found = answer(operation, "path=" + quote(path), self.place, visiting=False)
        except Refused as error:
            self.assertNotIn(str(self.root), str(error))
            self.assertNotIn("FAKE", str(error))
            self.closed = error.closed
            self.assertEqual(error.code == 403, error.closed is not None)
            if error.closed:
                self.assertEqual(str(error), CLOSED[error.closed])
            return error.code
        shown = json.dumps(found)
        self.assertNotIn("FAKE", shown)
        self.assertNotIn(b64encode(b"FAKE").decode(), shown)
        self.assertNotIn(json.dumps(str(self.root))[1:-1], shown)
        return found

    def every(self, path: str) -> list[object]:
        return [self.ask(operation, path) for operation in ("list", "stat", "read")]

    def shut(self, path: str) -> None:
        """一覧と stat では、あると分かる。中身は見られず、中の名前は、あってもなくても同じに断る。"""
        folder, _, name = path.rpartition("/")
        listed, found, read = self.every(path)
        self.assertEqual((listed, read), (403, 403))
        assert isinstance(found, dict)
        self.assertEqual((found["closed_reason"], found["format"], found["version"]), ("protected", None, None))
        [item] = [item for item in self.ask("list", f"{folder}/")["items"] if item["name"] == name]
        self.assertEqual(item, {"name": name, **{key: found[key] for key in ("kind", "is_link", "size", "modified_at", "closed_reason")}})
        self.within(path)

    def within(self, path: str) -> None:
        for operation in ("list", "stat", "read"):
            for name in ("FAKE", "none", "none/x"):
                self.assertEqual((name, self.ask(operation, f"{path}/{name}"), self.closed), (name, 403, "protected"))

    def test_bounds(self) -> None:
        """登録の外を指す形を、どの操作でも断る。"""
        self.assertEqual(self.ask("read", "top:/a.txt")["data"], "あいう")
        for path in (str(self.top / "a.txt"), "top:/../place", "top:/sub/../a.txt"):
            with self.subTest(path=path):
                self.assertEqual(self.every(path), [400] * 3)
        self.assertEqual(self.every("none:/a.txt"), [404] * 3)

    def test_excluded(self) -> None:
        """除外先や秘密のファイルは、親フォルダの登録からも、あることだけを見せる。本当にないものは 404 のまま。"""
        for path in self.hidden:
            for name in (f"top:/{path}", f"all:/top/{path}"):
                with self.subTest(name=name):
                    self.shut(name)
        found = self.ask("list", "top:/")
        self.assertEqual((found["total"], [item["name"] for item in found["items"]]), (5, [".git", "closed", "secrets", "sub", "a.txt"]))
        for path in ("none", "none/x", "sub/.env.none", ".envrc"):
            self.assertEqual((path, self.every(f"top:/{path}")), (path, [404] * 3))

    def test_settings(self) -> None:
        """除外設定が欠けているか間違っていれば、環境のルートも含めて閲覧を止める。"""
        for policy in ("", '[files_policy]\nexclude = ["top:/close"]\n', "[files_policy]\nexclude = []\nexcludes = []\n"):
            with self.subTest(policy=policy):
                self.write(policy=policy)
                for path in ("top:/a.txt", "sagisawa-system:/data/note.txt"):
                    self.assertEqual(self.every(path), [503] * 3)

    def test_standard(self) -> None:
        """何も書かなくても環境のルートは見え、その秘密の中は、どう書いても見えない。"""
        self.write("", "")
        self.assertEqual(self.ask("read", "sagisawa-system:/data/note.txt")["data"], "n")
        platform.link_folder(self.root / "alias", self.place.secrets)
        for value in (self.place.secrets, self.place.keys, self.root / "alias"):
            self.write(f"[files]\nx = '{value}'\n", "[files_policy]\nexclude = []\n")
            with self.subTest(value=value):
                self.assertEqual(self.every("x:/"), [503] * 3)
                self.assertEqual(self.every("sagisawa-system:/secrets/link/FAKE"), [403] * 3)
        self.write(f"[files]\nsagisawa-system = '{self.top}'\n", "[files_policy]\nexclude = []\n")
        self.assertEqual(self.every("sagisawa-system:/a.txt"), [503] * 3)

    def test_links(self) -> None:
        """リンクの行き先は登録の外でも開き、除いた場所の中には、どのリンクを経由しても届かない。"""
        self.write(f"[files]\ntop = '{self.top}'\n")
        outside, gone = self.root / "outside", self.root / "gone"
        for path, text in {"a.txt": "a", "deep/x": "public", ".ssh/FAKE": "FAKE", ".env": "FAKE", "secrets/FAKE": "FAKE"}.items():
            (outside / path).parent.mkdir(parents=True, exist_ok=True)
            (outside / path).write_text(text)
        gone.mkdir()
        links = {
            "out": outside, "again": self.top / "out", "far": outside / "deep", "near": self.top / "sub",
            "jump": self.top / "closed", "ssh": outside / ".ssh", "keys": self.place.secrets,
            "chain": self.top / "jump", "lost": gone, "sub/up": self.top,
        }
        for name, to in links.items():
            platform.link_folder(self.top / name, to)
        gone.rmdir()
        opened, shut = {"out": "a.txt", "again": "deep/x", "far": "x", "near": "b2.txt"}, ["jump", "ssh", "keys", "chain"]
        if not platform.unlinkable():
            for name, to in {"soft": outside, "soft.txt": outside / "a.txt", "env.txt": outside / ".env", "key.txt": self.top / "secrets/k", "none.txt": self.top / "secrets/none"}.items():
                (self.top / name).symlink_to(to, target_is_directory=to.is_dir())
            opened["soft"] = "deep/x"
            shut += ["env.txt", "key.txt", "none.txt"]  # 中になくても、あるときと同じに答える。
            self.assertEqual(self.ask("read", "top:/soft.txt")["data"], "a")
        for name, file in opened.items():
            with self.subTest(name=name):
                found = self.ask("stat", f"top:/{name}")
                self.assertEqual((found["kind"], found["is_link"], found["closed_reason"]), ("dir", True, None))
                self.assertEqual(self.ask("read", f"top:/{name}/{file}")["format"], "text")
        for path in ("out/.ssh", "out/.env", "again/secrets"):
            self.shut(f"top:/{path}")
        for name in shut:
            with self.subTest(name=name):
                found = self.ask("stat", f"top:/{name}")
                self.assertEqual((found["kind"], found["is_link"], found["size"]), ("link", True, None))
                self.shut(f"top:/{name}")
        for name in ("lost", "sub/up"):
            with self.subTest(name=name):
                listed, found, read = (self.ask(operation, f"top:/{name}") for operation in ("list", "stat", "read"))
                self.assertEqual((listed, found["kind"], found["is_link"], found["closed_reason"], read), (403, "link", True, "link", 403))
                self.assertEqual(self.closed, "link")
                self.assertEqual(self.every(f"top:/{name}/x"), [403] * 3)
        names = {item["name"]: item["closed_reason"] for item in self.ask("list", "top:/")["items"] if item["is_link"]}
        self.assertEqual(names, {**dict.fromkeys(opened), **({"soft.txt": None} if "soft" in opened else {}), **dict.fromkeys(shut, "protected"), "lost": "link"})
        os.link(self.top / "secrets/k", self.top / "hard")
        self.assertEqual((self.ask("read", "top:/hard"), self.closed), (403, "hardlink"))

        # 確認後に、通る段や、リンクの行き先の途中が、秘密へのリンクに差し替わっても、中身も中の名前も読まない。
        (self.top / "sub/x").write_text("public")
        descend = platform.descend
        for operation, path, at, place in (
                ("read", "top:/sub/x", "sub", self.top / "sub"), ("read", "top:/far/x", "outside", outside / "deep"), ("read", "top:/out/deep/x", "deep", outside / "deep"),
                ("list", "top:/sub", "sub", self.top / "sub"), ("list", "top:/far", "outside", outside / "deep"), ("list", "top:/out/deep", "deep", outside / "deep")):
            attempted = False

            def swap(parent: int | None, path: str, *, folder: bool) -> int:
                nonlocal attempted
                if Path(path).name == at and not attempted:
                    attempted = True
                    place.rename(self.root / "old")
                    platform.link_folder(place, self.top / "closed")
                return descend(parent, path, folder=folder)

            with self.subTest(operation=operation, path=path), patch.object(platform, "descend", side_effect=swap):
                codes = (403, 404, 409, 503) if sys.platform == "win32" else (403, 404, 409)
                self.assertIn(self.ask(operation, path), codes)
                self.assertTrue(attempted)
            place.unlink()
            (self.root / "old").rename(place)

    def test_opened(self) -> None:
        """実行環境・記録・会話・添付は、直接でも、リンクや別の登録を経由しても同じに見え、その中の秘密は、あることだけが見える。"""
        for name, to in {"kit": self.place.env, "data": self.place.data}.items():
            platform.link_folder(self.top / name, to)
        self.write(f"[files]\ntop = '{self.top}'\nall = '{self.root}'\nenv = '{self.place.env}'\ndata = '{self.place.data}'\n")
        for paths in OPENED, SHUT:
            for path in paths:
                top, _, rest = path.partition("/")
                ways = {"env": ("env:", "top:/kit"), "data": ("data:", "top:/data")}.get(top, ())
                for name in (f"sagisawa-system:/{path}", f"all:/place/{path}", *(f"{way}/{rest}" for way in ways)):
                    folder, _, file = name.rpartition("/")
                    with self.subTest(name=name):
                        if path in SHUT:
                            self.shut(name)
                            continue
                        [item] = [item for item in self.ask("list", folder)["items"] if item["name"] == file]
                        self.assertEqual((item["kind"], item["closed_reason"]), ("file", None))
                        self.assertEqual((self.ask("stat", name)["closed_reason"], self.ask("read", name)["data"]), (None, "見える"))

    @unittest.skipUnless(sys.platform == "win32", "Windows のファイル")
    def test_windows(self) -> None:
        """代替データストリーム・短い名前・大文字小文字・末尾の点と空白・予約名・UNC で、除外を避けられない。"""
        (self.top / "long folder name").mkdir()
        (self.top / "long folder name/x").write_text("x")
        for path in ("a.txt::$DATA", "a.txt:x", "sub:x", "closed.", "closed ", "a.txt.", "CON", "nul.txt", "COM1", "sub\\b2.txt", "..\\top", "\\\\?\\C:\\", "a.txt*"):
            with self.subTest(path=path):
                self.assertEqual(self.every(f"top:/{path}"), [400] * 3)
        for path in ("CLOSED", "Secrets", "SUB/.ENV"):
            with self.subTest(path=path):
                self.assertEqual(self.ask("stat", f"top:/{path}")["closed_reason"], "protected")
                self.assertEqual([self.ask(operation, f"top:/{path}") for operation in ("list", "read")], [403] * 2)
                self.within(f"top:/{path}")
        for path in ("LONGFO~1", "LONGFO~1/x", "SECRET~1/k"):
            with self.subTest(path=path):
                self.assertEqual(self.every(f"top:/{path}"), [404] * 3)
        self.assertEqual(self.ask("read", "top:/SUB/B2.txt")["data"], "b")
        for value in (r"\\localhost\C$", "//localhost/C$", r"\\?\C:\\", "C:", r"\Windows"):
            self.write(f"[files]\ntop = '{self.top}'\nx = '{value}'\n")
            self.assertEqual(self.ask("list", "x:/"), 503)
        # 開いている間も、ほかのプロセスの書き込み・名前の変更・削除を妨げない。
        for name, folder in (("a.txt", False), ("sub", True)):
            opened = platform.descend(None, str(self.top / name), folder=folder)
            try:
                if folder:
                    (self.top / name / "new").write_text("n")
                else:
                    (self.top / name).write_text("n")
                (self.top / name).rename(self.top / f"{name}.moved")
                if not folder:
                    (self.top / f"{name}.moved").unlink()
            finally:
                os.close(opened)


class UserTest(unittest.TestCase):
    """画面に出すユーザーの名前と画像。GitHub への通信は模擬する。"""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.place = Environment(Path(directory.name))
        self.place.runtime.mkdir(parents=True)
        self.place.github.mkdir(parents=True)
        self.answers = dict[str, bytes | Exception]()
        self.asked = list[tuple[str, str]]()

    def register(self, number: int, token: str) -> None:
        (self.place.github / "gitconfig").write_text(f"[user]\n\temail = {number}+x@users.noreply.github.com\n")
        (self.place.github / "hosts.yml").write_text(f"github.com:\n    oauth_token: {token}\n")

    def fetch(self, url: str, token: str = "", *, timeout: float = 30) -> BytesIO:
        self.asked.append((url, token))
        found = self.answers["user" if url == "https://api.github.com/user" else "image"]
        if isinstance(found, Exception):
            raise found
        return BytesIO(found)

    def boot(self) -> User:
        user = User(self.place)
        self.asked.clear()
        with patch("runtime.github.fetch", self.fetch), patch("runtime.user.Thread", lambda target, args, daemon: Mock(start=lambda: target(*args))):
            user.start()
        return user

    def test_account(self) -> None:
        """今の認証のアカウントの名前と画像だけを出し、token は API のほかに送らず、残さない。"""
        image = b"\x89PNG\r\n\x1a\n...IEND\xaeB`\x82"

        def person(number: int, login: str, url: str = "https://avatars.githubusercontent.com/u/1?v=4") -> bytes:
            return json.dumps(dict(id=number, login=login, avatar_url=url)).encode()

        def shown(user: User) -> tuple[object, bool]:
            found = user.listing()
            return found and found["login"], bool(found and found["icon"])

        self.assertEqual((shown(self.boot()), self.asked), ((None, False), []))
        self.register(0, "unregistered")
        self.assertEqual((shown(self.boot()), self.asked), ((None, False), []))
        self.register(1, "SECRET-1")
        down = OSError("SECRET-1")
        self.answers = dict(user=down, image=down)
        self.assertEqual(shown(self.boot()), (None, False))
        self.answers = dict(user=person(1, "one"), image=down)
        self.assertEqual(shown(self.boot()), ("one", False))  # 画像がなくても名前は出す。
        for bad in (b"<svg/>", image[:-1], image[:-8] + b"0" * (1 << 20) + image[-8:]):
            self.answers["image"] = bad
            self.assertEqual(shown(self.boot()), ("one", False))
        self.answers = dict(user=person(1, "one", "https://example.com/u/1"), image=image)
        self.assertEqual((shown(self.boot()), len(self.asked)), (("one", False), 1))
        self.answers["user"] = person(1, "one")
        user = self.boot()
        self.assertEqual(shown(user), ("one", True))
        self.assertEqual([token for _, token in self.asked], ["SECRET-1", ""])
        self.assertEqual(user.icon(), dict(type="image/png", data=b64encode(image).decode()))
        self.answers = dict(user=down, image=down)
        self.assertEqual(shown(self.boot()), ("one", True))
        self.register(2, "SECRET-2")
        self.assertEqual(shown(user), (None, False))  # 再起動の前に、登録を替えた。
        self.assertRaises(KeyError, user.icon)
        self.assertEqual(shown(self.boot()), (None, False))
        self.answers["user"] = person(2, "two")
        self.assertEqual(shown(self.boot()), ("two", False))  # 前のアカウントの画像を引き継がない。
        files = [path for path in self.place.runtime.rglob("*") if path.is_file()]
        self.assertEqual(len(files), 1)
        self.assertNotIn(b"SECRET", files[0].read_bytes())


class ReceiveTest(unittest.TestCase):
    """Chrome からの受け取り。保存した後は元のファイルが消えるので、失うと戻せない。"""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name).resolve()

    def receive(self, meanwhile: Callable[[], object] = lambda: None) -> dict[str, Any]:
        """中身が data のファイルを受け取る。meanwhile は、運ぶ途中に 1 度だけ起きること。"""
        def step(name: str, arguments: dict[str, object]) -> dict[str, Any]:
            if name == "take":
                meanwhile()
            return {"id": "0a0a0a0a", "name": "a.txt", "state": "complete", "size": 4, "data": b64encode(b"data").decode(), "removed": True}
        return chrome._download(self.folder, {"tab_id": 1}, step, inf)

    def test_same_name(self) -> None:
        """名前を決めてから付けるまでに、同じ名前のファイルができても、上書きしない。"""
        def late(name: str, taken: set[str], first: int) -> str:
            found = safe_name(name, taken, first)
            if not (self.folder / "a.txt").exists():
                (self.folder / "a.txt").write_text("先")
            return found

        with patch.object(files, "safe_name", late):
            path = self.receive()["path"]
        self.assertEqual(((self.folder / "a.txt").read_text(), Path(path).read_text()), ("先", "data"))

    def test_same_id(self) -> None:
        """同じ id を受け取る途中にもう一度頼まれたら断り、先の方は壊さない。"""
        def again() -> None:
            with self.assertRaises(Failed):
                self.receive()

        path = self.receive(again)["path"]
        self.assertEqual([(each, each.read_text()) for each in self.folder.iterdir()], [(Path(path), "data")])


class PermissionTest(unittest.TestCase):
    def test_reviewer_permissions(self) -> None:
        """レビュワーには画像生成や未知のツールを許可しない。"""
        for tool in ("generate_image", "other"):
            with self.assertRaises(ValueError):
                Prompts(Path("/data")).role("reviewer", frozenset({"output", tool}))

    def test_connection_permissions(self) -> None:
        """要求側は接続に与えられた権限を変更できない。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mcp = MCP(Jobs(root))
            self.addCleanup(mcp.close)
            records = list[tuple[str, bool]]()
            for granted in (False, True):
                server, client = socket.socketpair()
                with client, client.makefile("rb") as replies:
                    client.settimeout(3)
                    mcp.attach(
                        server, cwd=root, allowed=frozenset({"shell"} if granted else {"output"}),
                        record=lambda name, args, ok: records.append((name, ok)),
                    )
                    client.sendall(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n')
                    self.assertIn("result", json.loads(replies.readline()))
                    client.sendall(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                    params = {
                        "name": "shell", "allowed": ["shell"],
                        "arguments": {"command": "touch marker", "cwd": ".",
                                      "description": "実行の確認", "background": False},
                    }
                    request = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params}
                    client.sendall(json.dumps(request).encode() + b"\n")
                    reply = json.loads(replies.readline())
                    if granted:
                        self.assertFalse(reply["result"]["isError"])
                    else:
                        self.assertEqual(reply["error"]["code"], -32000)
                    self.assertEqual((root / "marker").exists(), granted)
            self.assertEqual(records, [("shell", False), ("shell", True)])

    def test_claude_isolation(self) -> None:
        """どの指定でも内蔵ツールと外部 MCP を無効にし、許可したツールだけを渡す。"""
        for options in (Options(), Options(model="opus", effort="low", state=Path("x"))):
            args = _arguments(frozenset({"output"}), True, options, "s-1")
            self.assertEqual(args[args.index("--tools") + 1], "")
            self.assertEqual(args[args.index("--allowedTools") + 1:], ["mcp__sf__output"])
            self.assertTrue({"--strict-mcp-config", "--safe-mode"} <= set(args))
            args = _arguments(frozenset({"output", "web_fetch"}), True, options, "s-1")
            self.assertEqual(args[args.index("--tools") + 1], "WebFetch")
            self.assertEqual(args[args.index("--allowedTools") + 1:], ["WebFetch", "mcp__sf__output"])

    def test_claude_web_fetch_denies_own_addresses(self) -> None:
        """起動のたびに調べた自機の IP を固定の拒否先に加え、調べられなくても固定の分は残す。"""
        fixed = {"localhost", "127.0.0.1", "0.0.0.0", "[::1]", "169.254.169.254"}
        own = [bytes([192, 0, 2, 1]), bytes([127, 0, 0, 1]), bytes.fromhex("20010DB8" + "0" * 23 + "A"), bytes(15) + b"\1"]
        for found, added in ((own, {"192.0.2.1", "[2001:db8::a]"}), ([bytes([192, 0, 2, 2])], {"192.0.2.2"}), (OSError("失敗"), set[str]())):
            with patch("runtime.platform.addresses", side_effect=[found]), patch("sys.stderr") as log:
                args = _arguments(frozenset({"web_fetch"}), True, Options(), "")
            denied = [arg for arg in args if arg.startswith("WebFetch(")]
            self.assertEqual(sorted(denied), sorted(f"WebFetch(domain:{host})" for host in fixed | added))
            self.assertEqual(log.write.called, isinstance(found, OSError))

    def test_codex_credentials(self) -> None:
        """保存先に別の認証ファイルがあれば、上書きせず起動前に失敗する。"""
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "auth.json").write_text("keep", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                _launch(home, home, frozenset())
            self.assertEqual((home / "auth.json").read_text(encoding="utf-8"), "keep")

    def test_codex_thread_permissions(self) -> None:
        """隔離・ネットワーク・承認方針の不一致を拒否する。"""
        settings = dict[str, object](
            thread={"id": "session"}, approvalPolicy="on-request",
            sandbox={"type": "readOnly", "networkAccess": False},
        )
        self.assertEqual(_check_thread(settings), "session")
        for change in (
            {"sandbox": {"type": "workspaceWrite"}},
            {"sandbox": {"type": "readOnly", "networkAccess": True}},
            {"approvalPolicy": "never"},
        ):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                _check_thread({**settings, **change})

    def test_external_mcp(self) -> None:
        """Codex と Antigravity は外部 MCP がある場合や一覧が不明な場合に接続を拒否する。"""
        _check_servers({"data": []})
        with self.assertRaises(RuntimeError):
            _check_servers({"data": [{"name": "other"}]})
        with self.assertRaises(RuntimeError):
            _check_servers({"data": [], "nextCursor": "more"})

        empty = b"No MCP servers configured.\n"
        check_agy_servers(empty, b"")
        for output, error in ((b"other", b""), (b"", b""), (empty, b"warning")):
            with self.subTest(output=output, error=error), self.assertRaises(RuntimeError):
                check_agy_servers(output, error)

    def test_agy_permissions(self) -> None:
        """シェルのない会話では全 MCP を拒否し、許可したツールだけを通して内蔵の拒否を保つ。"""
        deny = {"command(*)", "write_file(*)", "read_url(*)", "download_url(*)", "execute_url(*)"}
        shell = frozenset({"shell", "output"})
        for allowed in (frozenset[str](), frozenset({"web_search"}), frozenset({"output", "web_search"}), shell):
            rules = _settings(allowed)["permissions"]
            assert isinstance(rules, dict)
            self.assertEqual(set(rules["deny"]), deny | {"read_file(*)"} | (set() if allowed & shell else {"mcp(*)"}))
            self.assertEqual(rules["allow"], [f"mcp(sf/{name})" for name in sorted(allowed & shell)])

    @unittest.skipUnless(sys.platform != "win32", "Linux と macOS の隔離")
    def test_agy_isolation(self) -> None:
        """利用者の設定を隠し、CLI の状態だけに書ける。"""
        home = Path(os.path.realpath(self.enterContext(tempfile.TemporaryDirectory())))
        with patch.dict(os.environ, {"HOME": str(home)}):
            state = home / ".gemini/antigravity-cli"
            (state / "skills").mkdir(parents=True)
            (home / ".agents").mkdir()
            for name in ("settings.json", "mcp_config.json", "hooks.json"):
                (state / name).write_text("private")
            args = _sandbox()
            pairs = list(zip(args, args[1:], args[2:]))
            self.assertIn(("--ro-bind", "/", "/"), pairs)
            self.assertEqual([p[1:] for p in pairs if p[0] == "--bind"], [(str(state), str(state))])
            hidden = {p[1] for p in pairs if p[0] == "--tmpfs"}
            self.assertTrue({str(home / ".gemini"), str(home / ".agents"), str(state / "skills")} <= hidden)
            covers = {p[2]: Path(p[1]).read_text().strip() for p in pairs if p[0] == "--ro-bind" and p[1] != "/"}
            self.assertEqual(covers, {str(state / n): "{}" for n in ("settings.json", "mcp_config.json", "hooks.json")})

            # 会話では、記録も一覧も records に入れ、普段のものはログインだけを読み取り専用で見せる。
            for name in ("antigravity-oauth-token-unified", "antigravity-oauth-token-unified.tmp-1"):
                (state / name).write_text("private")
            records = home / "records"
            records.mkdir()
            (records / "settings.json").write_text("{}")
            args = _sandbox(records=records)
            pairs = list(zip(args, args[1:], args[2:]))
            self.assertEqual([p[1:] for p in pairs if p[0] == "--bind"], [(str(records), str(state))])
            token = str(state / "antigravity-oauth-token-unified")
            shown = [p[1:] for p in pairs if p[0] == "--ro-bind" and p[1] != "/"]
            self.assertEqual([p for p in shown if p[0] == p[1]], [(token, token)])
            self.assertEqual([p[1] for p in shown if p[0] != p[1]], [str(state / "settings.json")])
