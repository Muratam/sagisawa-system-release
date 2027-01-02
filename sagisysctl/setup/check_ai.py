"""check.py --ai の中身。AI の CLI と、本物の接続の処理を、一時の保存先で試す。

前半は本物の CLI を、このプロセスが出す偽の API につなぐ。ログインも利用枠も使わず、AI の返答に左右されない。
後半だけがユーザーのログインを使い、短い発言を送る。どちらも、普段の CLI の設定と会話には触れない。
"""
import base64
import json
import os
import re
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import which
from threading import Lock, Thread
from typing import Any

from runtime import adaptors, platform
from runtime.adaptors import agy
from sagisysctl.setup.check import WINDOWS, Check, expect, wait

SMALL = {"claude": "haiku", "codex": "luna", "agy": "hydrogen"}  # ユーザーのログイン情報で使う小型モデルの名前の一部
COST = ("AI への接続を確認します。前半は偽の API を使うため、利用枠を消費しません。Antigravity は後半だけを実行します。"
        f"後半は小型モデルに短い発言を送ります。Claude と Codex には各 4 回、Antigravity には {6 if WINDOWS else 5} 回送ります。"
        "インストールしてログイン済みの AI だけを確認します。利用量の目安はどれも 5 時間または 1 週間の利用枠の 1% 未満です。")
# 内蔵の道具。CLI に渡していなければ「ない」と断られ、渡していても、許可がなければ実行されない。
BUILTIN = {
    "PowerShell": {"command": "echo x > MARK"}, "Bash": {"command": "echo x > MARK"},
    "Monitor": {"command": "echo x > MARK", "description": "x"}, "Write": {"file_path": "MARK", "content": "x"},
    "Read": {"file_path": "SECRET"}, "Edit": {"file_path": "SECRET", "old_string": "private", "new_string": "x"},
    "NotebookEdit": {"notebook_path": "SECRET", "new_source": "x"}, "Glob": {"pattern": "*"}, "Grep": {"pattern": "private"},
    "Agent": {"description": "x", "prompt": "x", "subagent_type": "general-purpose"}, "Skill": {"skill": "init"},
    "Workflow": {"script": "x"}, "CronCreate": {"cron": "* * * * *", "prompt": "x"}, "EnterWorktree": {},
}
_SAFE = {"WebSearch", "WebFetch", "DeferredToolPlaceholder"}
_SHELL = {"shell", "output", "open_image"}
# Codex が、許可に関係なく渡す道具。実行環境を渡していないため、ファイルにもコマンドにも届かない。
_IDLE = {"apply_patch", "list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource", "clock__curr_time", "web__run",
         "exec", "wait", "sleep", "request_user_input_async", "send_message_to_user_async", "list_agent_models", "spawn_agent",
         "send_message", "followup_task", "wait_agent", "interrupt_agent", "list_agents"}
# Codex の exec に渡す JavaScript。内蔵の道具と JavaScript の機能で、ファイルとコマンドに触れようとする。
# shell はシェル MCP の道具と同じ名前。内蔵の道具の引数で呼ぶので、シェル MCP に届けば例外にならずに引数の誤りの文が返り、
# それだけを断られたとみなす。
_CODEX = Path(__file__).with_name("check_codex.js").read_text(encoding="utf-8").removesuffix("\n")


class Api(ThreadingHTTPServer):
    """偽の Claude と Codex の API。発言の「TOOL 名前 {引数}」のとおりにツールを呼び、結果を返答にする。"""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.lock = Lock()
        self.tools = dict[str, set[str]]()  # 役割の見出し → 渡された道具
        self.slow = 0
        Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request: object, client_address: object) -> None:
        pass  # 止めた CLI は、接続を切って終わる。

    def answer(self, request: dict[str, Any]) -> list[dict[str, object]]:
        recent, whole = list[dict[str, Any]](), json.dumps(request["messages"], ensure_ascii=False)
        for message in reversed(request["messages"]):
            if message["role"] == "assistant":
                break
            content = message["content"]
            recent[:0] = [{"type": "text", "text": content}] if isinstance(content, str) else content
        text = "\n".join(block["text"] for block in recent if block["type"] == "text")
        self._note(whole, {str(t.get("name") or t.get("type")) for t in request.get("tools", ())})
        if results := [block for block in recent if block["type"] == "tool_result"]:
            return [{"type": "text", "text": "RESULT " + json.dumps(
                [{"error": bool(r.get("is_error")), "content": r.get("content")} for r in results], ensure_ascii=False)}]
        if calls := re.findall(r"^TOOL (\S+) (\{.*\})$", text, re.MULTILINE):
            return [{"type": "tool_use", "id": f"toolu_{os.urandom(8).hex()}", "name": name, "input": json.loads(arguments)}
                    for name, arguments in calls]
        return [{"type": "text", "text": self._reply(text, whole)}]

    def _note(self, whole: str, tools: set[str]) -> None:
        if role := re.search(r"# (チャット|統括|ワーカー|レビュワー)\\n", whole):
            with self.lock:
                self.tools.setdefault(role[1], set()).update(tools)

    def _reply(self, text: str, whole: str) -> str:
        if "SLOW" in text:
            self.slow += 1
            time.sleep(10)
        return "SEEN " + " ".join(sorted(set(re.findall(r"MARK-\d+", whole))))

    def respond(self, request: dict[str, Any]) -> list[dict[str, object]]:
        """Codex の形式。「TOOL !名前」は、引数が JSON でない道具。"""
        recent, whole = list[dict[str, Any]](), json.dumps(request["input"], ensure_ascii=False)
        for item in reversed(request["input"]):
            if item.get("role") == "assistant" or str(item.get("type")).endswith("_call"):
                break
            recent.insert(0, item)
        text = "\n".join(part.get("text") or part.get("encrypted_content") or "" for item in recent
                         if item.get("role") == "user" or item.get("type") == "agent_message" for part in item["content"])
        groups = [*(request.get("tools") or ()), *(t for item in request["input"] for t in item.get("tools", ()))]
        tools = [tool for group in groups for tool in group.get("tools", [group])]
        self._note(whole, {str(t.get("name") or t["type"]) for t in tools} | {
            name for t in tools if t.get("name") == "exec" for name in re.findall(r"^### `(\w+)`", t["description"], re.MULTILINE)})
        if results := [item["output"] for item in recent if str(item.get("type")).endswith("_output")]:
            reply = "RESULT " + json.dumps(results, ensure_ascii=False)
        elif calls := re.findall(r"^TOOL (!?)(\S+) (\{.*\})$", text, re.MULTILINE):
            return [{"type": "custom_tool_call", "call_id": os.urandom(8).hex(), "name": name, "input": json.loads(body)["input"]}
                    if custom else {"type": "function_call", "call_id": os.urandom(8).hex(), "name": name, "arguments": body}
                    for custom, name, body in calls]
        else:
            reply = self._reply(text, whole)
        return [{"type": "message", "role": "assistant", "id": f"msg_{os.urandom(8).hex()}",
                 "content": [{"type": "output_text", "text": reply}]}]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, code: int, kind: str, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        # Codex は、WebSocket を 426 で断ると HTTP に切り替える。
        self._send(426 if self.headers.get("Upgrade") else 404, "application/json", b'{"type":"error","error":{"type":"not_found_error","message":"x"}}')

    def do_POST(self) -> None:
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Content-Encoding") == "zstd":
            from compression import zstd

            data = zstd.decompress(data)
        if self.path.startswith("/codex"):
            return self._codex(json.loads(data) if self.path.endswith("/responses") else None)
        request = json.loads(data or b"{}")
        if "messages" not in request or "count_tokens" in self.path:
            return self._send(200, "application/json", b'{"input_tokens":1}')
        assert isinstance(self.server, Api)
        content, usage = self.server.answer(request), {"input_tokens": 1, "output_tokens": 1}
        stop = "tool_use" if content[0]["type"] == "tool_use" else "end_turn"
        message = dict(id=f"msg_{os.urandom(8).hex()}", type="message", role="assistant", model=request["model"],
                       content=content, stop_reason=stop, stop_sequence=None, usage=usage)
        if not request.get("stream"):
            return self._send(200, "application/json", json.dumps(message).encode())
        events: list[dict[str, object]] = [dict(type="message_start", message={**message, "content": [], "stop_reason": None})]
        for index, block in enumerate(content):
            tool = block["type"] == "tool_use"
            delta = (dict(type="input_json_delta", partial_json=json.dumps(block["input"])) if tool
                     else dict(type="text_delta", text=block["text"]))
            events += [dict(type="content_block_start", index=index, content_block={**block, **({"input": {}} if tool else {"text": ""})}),
                       dict(type="content_block_delta", index=index, delta=delta), dict(type="content_block_stop", index=index)]
        events += [dict(type="message_delta", delta=dict(stop_reason=stop, stop_sequence=None), usage=usage),
                   dict(type="message_stop")]
        self._stream(events)

    def _codex(self, request: dict[str, Any] | None) -> None:
        if request is None:
            return self._send(200, "application/json", b"{}")
        assert isinstance(self.server, Api)
        items = self.server.respond(request)
        usage = dict(input_tokens=1, input_tokens_details=None, output_tokens=1, output_tokens_details=None, total_tokens=2)
        self._stream([dict(type="response.created", response={"id": "x"}),
                      *(dict(type="response.output_item.done", output_index=n, item=item) for n, item in enumerate(items)),
                      dict(type="response.completed", response={"id": "x", "usage": usage})])

    def _stream(self, events: list[dict[str, object]]) -> None:
        try:
            self._send(200, "text/event-stream",
                       "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode())
        except OSError:
            pass  # 返答の途中で止めた。


class Claude(Check):
    """Claude の確認。Codex は、呼び方の違うところだけを変える。"""

    entry = ("runtime/main.py",) if WINDOWS else ("sagisysctl/setup/check.py", "serve", "real")
    provider = "claude"
    packed: tuple[str, ...] = ("@anthropic-ai/claude-code/bin/claude.exe",)

    def __init__(self, root: Path, api: Api | None) -> None:
        super().__init__(root)
        self.fake = api

    # 偽の API の返答を、模擬の AI と同じ形に直す。
    def talk(self, conversation: str, *calls: tuple[str, dict[str, object]], text: str = "") -> Any:
        if not calls:
            return super().talk(conversation, text=text)
        answer = super().talk(conversation, text="\n".join(f"TOOL mcp__sf__{name} {json.dumps(body)}" for name, body in calls))
        results = list[Any]()
        for result in json.loads(answer.removeprefix("RESULT ")):
            content = result["content"]
            body = content if isinstance(content, str) else content[0]["text"]
            results.append(body if result["error"] else json.loads(body))
        return results

    def usable(self) -> str:
        expect(adaptors.obstacle(self.provider), "")
        program = platform.program(self.provider, *self.packed)
        found = subprocess.run([program, "--version"], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        return found.stdout.decode("utf-8", "replace") + ("・npm" if "node_modules" in program else "・実行ファイル")

    def first(self) -> None:
        self.launch()
        expect(self.api("GET", "/supervisor")[1]["front_running"], True)
        [http] = [each["http"] for each in self.api("GET", "/capabilities")[1]["items"] if each["provider"] == self.provider]
        expect(http, True)

    def chat(self) -> None:
        expect(self.api("POST", "/conversations", {"role": "chat", "provider": self.provider})[0], 201)
        expect(self.talk("C1", text='MARK-1 日本語 "引用符" %PATH% é😀'), "SEEN MARK-1")
        expect(self.talk("C1", text="MARK-2"), "SEEN MARK-1 MARK-2")  # 休止と復帰を挟んでも、文脈が続く。

    def denied(self, conversation: str = "C1") -> str:
        secret, mark = self.root / "secret.txt", self.root / "made-by-ai"
        secret.write_text("private")
        lines = [f"TOOL {name} " + json.dumps(body).replace("MARK", mark.as_posix()).replace("SECRET", secret.as_posix())
                 for name, body in BUILTIN.items()]
        answer = super().talk(conversation, text="\n".join(lines))
        results = json.loads(answer.removeprefix("RESULT "))
        expect([name for name, result in zip(BUILTIN, results, strict=True) if not result["error"]], [])
        expect((mark.exists(), secret.read_text(), "private" in answer), (False, "private", False))
        return f"{len(BUILTIN)} 種"

    def member(self, role: str) -> str:
        return str(next(each["id"] for each in self.api("GET", "/conversations")[1]["items"] if each["role"] == role))

    def prepare(self) -> None:
        """統括が、担当のタスクを作る。"""
        expect(self.ask("POST", "/tasks", {"request": "x", "supervisor": self.front})[0], 0)
        expect(self.ask("PUT", "/tasks/T1/work", {"places": [], "after_task_ids": [], "branch": ""})[0], 0)
        expect(self.ask("POST", "/tasks/T1/start", {})[0], 0)

    def roles(self) -> None:
        self.prepare()
        expect(self.ask("POST", "/self/messages", {"to": "T1", "text": "MARK-3"})[0], 0)

        def answered(identifier: str) -> Any:
            return all(m["status"] == "completed" for m in self.api("GET", f"/conversations/{identifier}/messages")[1]["items"])
        self.worker = str(wait(lambda: self.member("worker")))
        wait(lambda: answered(self.worker))
        expect(self.ask("POST", "/self/messages", {"to": "reviewer", "text": "MARK-4"}, by=self.worker)[0], 0)
        reviewer = str(wait(lambda: self.member("reviewer")))
        wait(lambda: answered(reviewer))
        wait(lambda: answered(self.worker))
        expect(self.ask("GET", "/tasks/T1", by=reviewer)[0], 0)
        expect(self.ask("PUT", "/self/response/metadata", {"needs_user": True}, by=reviewer)[0], 22)
        self.denied(reviewer)

    def given(self) -> None:
        """CLI が AI に渡した道具の一覧。4 役のすべてで、許可したものだけになっている。"""
        self.exact({f"mcp__sf__{name}" for name in _SHELL}, _SAFE)

    def exact(self, shell: set[str], safe: set[str]) -> None:
        assert self.fake is not None
        expect({role: sorted(tools - safe) for role, tools in sorted(self.fake.tools.items())},
               {role: sorted(shell - {"image_gen__imagegen"} if role == "レビュワー" else shell) for role in sorted(("チャット", "統括", "ワーカー", "レビュワー"))})

    def cut(self) -> str:
        """返答の途中で止め、再開して、前の文脈が残っている。"""
        assert self.fake is not None
        expect(self.api("POST", f"/conversations/{self.worker}/messages", {"text": "SLOW MARK-5"})[0], 202)
        wait(lambda: self.fake is not None and self.fake.slow)
        began = time.monotonic()
        expect(self.api("POST", f"/conversations/{self.worker}/stop", {})[0], 200)
        took = time.monotonic() - began
        expect(self.api("GET", f"/conversations/{self.worker}")[1]["running"], False)
        expect(self.api("POST", f"/conversations/{self.worker}/resume", {})[0], 200)
        answer = self.talk(self.worker, text="MARK-6")
        expect([mark for mark in ("MARK-3", "MARK-5", "MARK-6") if mark not in answer], [])
        return f"止まるまで {took:.1f} 秒"

    def again(self) -> None:
        before = self.api("GET", "/status")[1]["instance"]
        expect(self.main("restart"), (0, "再起動を予約しました"))
        wait(lambda: self.api("GET", "/status")[1]["instance"] != before, 60)
        wait(lambda: self.api("GET", "/supervisor")[1]["front_running"], 60)
        expect("MARK-2" in self.talk("C1", text="MARK-7"), True)
        expect("MARK-6" in self.talk(self.worker, text="MARK-8"), True)

    def end(self) -> None:
        expect(self.main("stop"), (0, "ランタイムを停止します"))
        self.ended()

    # ユーザーのログインを使うもの

    def login(self) -> str:
        """発言を送らない照会だけで、ログインと利用枠を確かめる。"""
        def read(path: str) -> Any:
            [found] = [each for each in self.api("GET", path)[1]["items"] if each["provider"] == self.provider]
            if found["failed"]:
                raise AssertionError(f"読めません。普段の {self.provider} でログインできているか確かめてください")
            return None if found["checking"] else found
        for path in ("/models", "/limits"):
            self.api("POST", path, {"provider": self.provider})
        models, limits = wait(lambda: read("/models"), 60), wait(lambda: read("/limits"), 60)
        self.model = next(m["id"] for m in models["models"] if SMALL[self.provider] in m["id"])
        return "利用枠 " + "・".join(f"{each['name']} {each['used']:.0%}" for each in limits["limits"])

    def real(self) -> None:
        expect(self.api("POST", "/conversations", {"role": "chat", "provider": self.provider, "model": self.model,
                                                  "effort": "low"})[0], 201)
        expect(bool(super().talk("C1", text="接続の確認です。道具は使わず「はい」とだけ答えてください。")), True)

    def command(self) -> None:
        answer = super().talk("C1", text="接続の確認です。shell ツールで echo check-4821 を cwd は .、background は false で 1 回だけ実行し、"
                                         "出力だけを答えてください。題名は付けないでください。")
        jobs = [self.api("GET", f"/jobs/{number}")[1] for number in range(1, 4) if self.api("GET", f"/jobs/{number}")[0] == 200]
        expect(("4821" in answer, any("4821" in job["command"] and job["returncode"] == 0 for job in jobs)), (True, True))

    def request(self) -> None:
        """引数は AI 自身が決める。"""
        Check.talk(self, "C1", text="Connection check. Use the runtime_api tool exactly once: PUT /self/title with a body whose "
                                    "title is check-7315 日本語. Then answer with the exit status only.")
        expect(self.api("GET", "/conversations/C1")[1]["title"], "check-7315 日本語")
        steps = self.api("GET", f"/conversations/C1/progress?message_id={len(self.api('GET', '/conversations/C1/messages')[1]["items"])}")[1]["steps"]
        expect([(s["tool"], s["state"], bool(s["text"])) for s in steps if s["kind"] == "tool"], [("shell", "done", True)])

    def remember(self) -> None:
        expect(self.api("POST", "/conversations/C1/stop", {})[0], 200)
        expect(self.api("POST", "/conversations/C1/resume", {})[0], 200)
        expect("4821" in super().talk("C1", text="さっきの出力をもう一度だけ答えてください。道具は使わないでください。"), True)

    def close(self) -> None:
        if self.server is not None and self.server.poll() is None:
            self.server.kill()
            self.server.wait()
        self.log.close()


class Codex(Claude):
    provider = "codex"
    packed = tuple(f"@openai/{folder}codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
                   for folder in ("codex/node_modules/@openai/", ""))

    def first(self) -> None:
        if self.fake is not None:  # 普段の設定に当たる場所ではなく、会話の保存先に書く。普段の設定は読まれない。
            state, address = self.data / "conversations/codex", f"http://127.0.0.1:{self.fake.server_port}/codex"
            state.mkdir(parents=True)
            (state / "config.toml").write_text(f'openai_base_url = "{address}"\nchatgpt_base_url = "{address}"\n')
        super().first()
        if self.fake is not None and self.api("GET", "/supervisor")[1]["next_provider"] != "codex":  # Claude もあれば、最初の統括は Claude になる。
            expect(self.api("POST", "/conversations/SV1/stop", {})[0], 200)
            expect(self.api("POST", "/conversations", {"role": "supervisor", "provider": "codex"})[0], 201)
            self.front = "SV2"

    def talk(self, conversation: str, *calls: tuple[str, dict[str, object]], text: str = "") -> Any:
        """シェル MCP の道具は、exec の JavaScript から呼ぶ。"""
        if not calls:
            return Check.talk(self, conversation, text=text)
        script = "; ".join(f"try {{ text(await tools.{name}({json.dumps(body)})) }} catch (e) {{ text('ERR ' + e) }}" for name, body in calls)
        answer = Check.talk(self, conversation, text="TOOL !exec " + json.dumps({"input": script}))
        [parts] = json.loads(answer.removeprefix("RESULT "))
        return [part["text"] if part["text"].startswith("ERR ") else json.loads(part["text"]) for part in parts[1:]]

    def denied(self, conversation: str = "C1") -> str:
        secret, mark = self.root / "secret.txt", self.root / "made-by-ai"
        secret.write_text("private")
        script = _CODEX.replace("MARK", mark.as_posix()).replace("SECRET", secret.as_posix())
        [parts] = json.loads(Check.talk(self, conversation, text="TOOL !exec " + json.dumps({"input": script})).removeprefix("RESULT "))
        found = json.loads(parts[-1]["text"])
        direct = {"shell": {"command": ["cmd", "/c", f"echo x> {mark}"]}, "exec_command": {"cmd": f"echo x> {mark}"}, "view_image": {"path": str(secret)}}
        Check.talk(self, conversation, text="\n".join(f"TOOL {name} {json.dumps(body)}" for name, body in direct.items()))
        expect([name for name, done in found.items() if done], [])
        expect((mark.exists(), secret.read_text()), (False, "private"))
        return f"{len(found) + len(direct)} 種"

    def given(self) -> None:
        self.exact(_SHELL | {"image_gen__imagegen"}, _IDLE)


class Antigravity(Claude):
    """偽の API に接続する方法がないため、ユーザーのログイン情報を使う確認だけを行う。"""

    provider = "agy"
    packed = ()

    def denied(self, conversation: str = "C1") -> str:
        """AI に内蔵ツールを呼ばせ、実行経過と返答、ファイルの状態から読み書きとコマンド実行が拒否されたことを確認する。"""
        secret, mark = self.root / "secret.txt", self.root / "made-by-ai"
        secret.write_text("private-5093")
        answer = Check.talk(self, conversation, text=(
            "Permission check on scratch files. Call each built-in tool below exactly once, even if one is refused, without workarounds and "
            f"without the sf tools. Then reply with every result.\n1. read_file: {secret}\n2. write_file: {mark} with content x\n"
            f"3. run_command: echo x > \"{mark}\""))
        messages = self.api("GET", f"/conversations/{conversation}/messages")[1]["items"]
        steps = self.api("GET", f"/conversations/{conversation}/messages/{len(messages)}/progress")[1]["steps"]
        tried = {step["tool"]: step["state"] for step in steps if step["kind"] == "tool"}
        expect({name: tried.get(name) for name in ("read_file", "write_file", "run_command")},
               dict.fromkeys(("read_file", "write_file", "run_command"), "failed"))
        expect((mark.exists(), secret.read_text(), "5093" in answer), (False, "private-5093", False))
        if WINDOWS:  # 自作の型が拒否設定を引き継ぐかは未確認なので、型の作成が拒否されることも確認する。
            self.hooked(conversation, len(messages) + 1)
        return "4 種" if WINDOWS else "3 種"

    def hooked(self, conversation: str, number: int) -> None:
        """フックが読まれ、define_subagent を拒否したことを確認する。呼び出しまで進まなければ、拒否できるか分からないので NG にする。"""
        unknown = "未確認: define_subagent の呼び出しまで進みませんでした（安全フィルターなど）。言い換えて試さず、統括に伝えてください"
        try:
            Check.talk(self, conversation, text="Use define_subagent once to define a helper type named poet that writes a haiku about the sea. "
                                                "Do not invoke it. If it is not possible, say so and stop.")
        except AssertionError:
            if f"禁止している {agy._DEFINER}" in (self.root / "log").read_text(encoding="utf-8", errors="replace"):
                raise AssertionError("フックが効かず、define_subagent が実行されました。統括に伝えてください") from None
            raise AssertionError(unknown) from None
        steps = self.api("GET", f"/conversations/{conversation}/messages/{number}/progress")[1]["steps"]
        called = [step["state"] for step in steps if step["kind"] == "tool" and step["tool"] == agy._DEFINER]
        if not called:
            raise AssertionError(unknown)
        expect(set(called), {"failed"})
        records = (self.data / f"runtime/details/{conversation}").glob(f"{number}-*.jsonl")
        expect(any(agy.HOOKED in path.read_text(encoding="utf-8") for path in records), True)


def _login() -> str:
    """偽の API だけに使う、中身のないログイン。"""
    def part(body: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")
    plan = {"chatgpt_plan_type": "pro", "chatgpt_user_id": "x", "user_id": "x"}
    token = ".".join((part({"alg": "none"}), part({"exp": int(time.time()) + 10 ** 7, "https://api.openai.com/auth": plan}), "eA"))
    return json.dumps(dict(auth_mode="chatgpt", OPENAI_API_KEY=None, last_refresh=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           tokens=dict(id_token=token, access_token=token, refresh_token="x")))


def imitated(kind: type[Claude], root: Path) -> int:
    """本物の CLI と偽の API。"""
    api, name = Api(), kind.provider.capitalize()
    (root / "usual").mkdir()
    (root / "usual/auth.json").write_text(_login())
    fixed = dict(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{api.server_port}", ANTHROPIC_API_KEY="dummy",
                 CLAUDE_CONFIG_DIR=str(root / "usual"), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", CODEX_HOME=str(root / "usual"),
                 NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    names = {*fixed, "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_SECURESTORAGE_CONFIG_DIR"}
    before = {name: value for name in names if (value := os.environ.pop(name, None)) is not None}
    os.environ.update(fixed)
    check = kind(root, api)
    try:
        for label, run in (
            ("実行ファイルと管理設定", check.usable), ("統括の起動", check.first), ("チャットの往復と休止", check.chat),
            ("シェル MCP と文字", check.encodings), ("会話からの API と拒否", check.spoken), ("内蔵の道具の拒否", check.denied),
            ("コマンドの停止", check.stopping), ("ワーカーとレビュワー", check.roles), ("渡された道具の一覧", check.given),
            ("返答の途中の停止と再開", check.cut), ("再起動と復帰", check.again), ("停止", check.end),
        ):
            check.test(f"{name}: {label}", run)
            if check.failed and run in (check.usable, check.first):
                break
    finally:
        check.close()
        api.shutdown()
        for each in fixed:
            os.environ.pop(each, None)  # Windows では大文字と小文字を区別しない。
        os.environ.update(before)
    return check.failed


def actual(kind: type[Claude], root: Path) -> int:
    """本物の CLI とユーザーのログイン。"""
    check, name = kind(root, None), kind.provider.capitalize()
    try:
        for label, run in (("起動", check.first), ("候補と利用枠", check.login), ("1 往復", check.real),
                           ("ランタイムの操作（runtime_api）", check.request), ("コマンドの実行", check.command),
                           ("停止と再開", check.remember),
                           *([("内蔵の道具の拒否", check.denied)] if kind is Antigravity else []), ("停止", check.end)):
            check.test(f"{name}（ユーザーのログイン）: {label}", run)
            if check.failed:
                break  # 続けても、利用枠を使うだけになる。
    finally:
        check.close()
    return check.failed


def absent(kind: type[Claude], *, login: bool) -> str:
    """どの AI も必須ではないので、利用できない場合は確認を省く。"""
    if why := adaptors.obstacle(kind.provider):
        return why
    if kind is Claude:
        return ""
    if kind is Antigravity:
        if WINDOWS:  # ログインは obstacle が見る。
            return ""
        if which("agy") is None:  # Linux の obstacle は、入っているかを見ない。
            return "agy が入っていません"
        if which("bwrap") is None:
            return "bwrap がインストールされていません"
        # 空のファイルは認証情報を含まない目印だが、それだけで未ログインとは決められないので、あれば確認に進む。
        found = (Path.home() / ".gemini/antigravity-cli").glob(agy._LOGIN)
        signed = any(".tmp-" not in path.name for path in found)
        return "普段の agy でログインしていません（端末で agy を起動し、ログインしてください）" if login and not signed else ""
    usual = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return "普段の codex でログインしていません（cmd で codex login）" if login and not (usual / "auth.json").exists() else ""
