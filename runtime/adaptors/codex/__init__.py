import base64
import json
import os
import shutil
import socket
import subprocess
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from dataclasses import replace
from itertools import count
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Lock, Thread

from runtime.adaptors.base import (
    DRAW, SHELL, SOUND, VIDEO, WEB, Adaptor, Ask, Capabilities, Event, Failure, Image, Kind, Limit, Lost, Model, Options,
    asking, moment, query, stop_group, temporary,
)
from mcps.shell import Recorder
from runtime import platform
from runtime.jobs import Background, Caller
from runtime.mcp import MCP

_KINDS = dict[str, Kind](
    usageLimitExceeded="limit", sessionBudgetExceeded="limit", apiKeySpendLimitExceeded="limit",
    projectSpendLimitExceeded="limit", organizationSpendLimitExceeded="limit",
    unauthorized="auth", rateLimitExceeded="busy", serverOverloaded="busy",
    flexUnavailable="busy", internalServerError="busy",
)

# ツールの実行ではない項目。ほかは、知らない種類もツールとして扱う。
_SPOKEN = frozenset({"userMessage", "hookPrompt", "agentMessage", "plan", "reasoning", "enteredReviewMode",
                     "exitedReviewMode", "contextCompaction"})

# 文脈の窓。指定しないと CLI はモデルの上限より小さい窓を使う。
# 小さい窓での確認では上限近くで圧縮された。設定値と実効上限は異なるため、交代の目安には context_max を使う。
_WINDOW = 872_000


# CLI がツールを JavaScript から呼ばせるとき、画像を含む結果は 1 本の文字列になる。知らせないと、画像ではなく文字として出力する。
_PICTURE = (
    "。exec の JavaScript から呼ぶと、結果は 1 行目が JSON、2 行目が画像の data URL の文字列。"
    "`const [note, url] = (await tools.open_image({path})).split(\"\\n\"); text(note); image(url)` のように、"
    "2 行目を image() に渡して見る。text() に渡しても画像は見えない"
)


# 動画認識と音声生成は OpenAI のアプリの MCP（codex_apps）が提供する。権限ごとの、アプリの ID と使わせるツール。
_APPS = {
    VIDEO: ("connector_openai_video_tool", ("video_understanding.get_metadata", "video_understanding.video_view")),
    SOUND: ("connector_openai_audiogen", ("sound.generate_audio", "sound.get_audio_result")),
}


def _apps(allowed: frozenset[str]) -> dict[str, object]:
    """許可したツールだけを有効にする設定。同じ MCP のほかのアプリと、後から増えるツールは使わせない。"""
    found = {app: tools for name, (app, tools) in _APPS.items() if name in allowed}
    return {
        "features.apps": True,
        "apps._default.enabled": False,
        **{f"apps.{app}": {"enabled": True, "default_tools_enabled": False, "tools": {tool: {"enabled": True} for tool in tools}}
           for app, tools in found.items()},
        "project_doc_max_bytes": 0,  # 実行環境を渡すと、作業場所の AGENTS.md を指示として読むため。
    } if found else {}


# npm で入れたときの実体。npm の版で、置かれる階層が違う。
_PACKED = tuple(f"@openai/{folder}codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
                for folder in ("codex/node_modules/@openai/", ""))


def _environment() -> dict[str, str]:
    return {k: os.environ[k] for k in platform.CODEX_VARIABLES if k in os.environ}


def _credentials() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).absolute()


# 空の mcp_servers は既存設定とマージされる。設定を引き継がず、通常認証だけを
# CLI 自身に参照させる。API キーや接続先の上書きも環境から渡さない。
def _prepare(home: Path, allowed: frozenset[str] = frozenset()) -> tuple[list[str], dict[str, str]]:
    """allowed のうち、内蔵の Web 検索（ページを開く機能を含む）と画像生成だけを有効にする。"""
    link, auth = home / "auth.json", _credentials() / "auth.json"
    try:
        link.symlink_to(auth)
    except FileExistsError:  # 保存先を共有するほかの会話が、先に作った。
        if not link.is_symlink():
            raise  # 通常のファイルは、上書きせずに失敗する。
        if platform.link_target(link) != auth:
            raise RuntimeError("Codex の認証情報の参照先が違います") from None
    env = {**_environment(), "CODEX_HOME": str(home)}
    web = "live" if WEB <= allowed else "disabled"  # 検索とページを開く機能は、別々には許可できない。
    args = [platform.program("codex", *_PACKED), "app-server", "--stdio", "-c", f'web_search="{web}"',
            "-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="on-request"']
    for feature in (
        "shell_tool", "unified_exec", "shell_snapshot", "view_image", "apps", "plugins",
        "multi_agent", "multi_agent_v2", "browser_use", "computer_use",
        "goals", "code_mode", "skill_mcp_dependency_install",
        "memories",  # 保存先を共有するため、有効になるとほかの会話の内容が混ざる。
        *(() if DRAW in allowed else ("image_generation",)),
    ):
        args.extend(["--disable", feature])
    return args, env


def _launch(home: Path, cwd: Path, allowed: frozenset[str], *, sized: bool = True) -> subprocess.Popen[bytes]:
    args, env = _prepare(home, allowed)
    if sized:
        args.extend(["-c", f"model_context_window={_WINDOW}"])
    return platform.spawn(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def _initialize() -> dict[str, object]:
    return {"clientInfo": {"name": "sagisawa", "version": "1"}, "capabilities": {"experimentalApi": True}}


@contextmanager
def _inquiry(timeout: float) -> Iterator[Ask]:
    """会話を作らずに照会する。会話と同じ隔離と認証を使う。"""
    with temporary("codex-") as directory:
        args, env = _prepare(Path(directory))
        with asking(args, timeout=timeout, cwd=Path(directory), env=env) as ask:
            if "result" not in ask({"id": 1, "method": "initialize", "params": _initialize()}):
                raise ConnectionError("Codex を初期化できません")
            ask({"method": "initialized"})
            yield ask


def _models(request: Callable[[dict[str, object]], dict[str, object]]) -> list[Model]:
    """model/list を最後のページまで読む。"""
    found = list[Model]()
    cursor: object = None
    while True:
        page = request({"cursor": cursor} if cursor else {})
        data = page["data"]
        assert isinstance(data, list)
        found.extend(
            Model(m["model"], m["displayName"],
                  tuple(e["reasoningEffort"] for e in m["supportedReasoningEfforts"]),
                  default=m["defaultReasoningEffort"])
            for m in data
        )
        cursor = page.get("nextCursor")
        if not cursor:
            return found


def _result(row: dict[str, object]) -> dict[str, object]:
    result = row.get("result")
    if not isinstance(result, dict):
        raise ConnectionError("Codex が照会を拒否しました")
    return result


def _check_thread(response: dict[str, object]) -> str:
    sandbox = response["sandbox"]
    thread = response["thread"]
    if (not isinstance(sandbox, dict) or sandbox.get("type") != "readOnly"
            or sandbox.get("networkAccess", False) is not False
            or response["approvalPolicy"] != "on-request"
            or not isinstance(thread, dict) or not isinstance(thread.get("id"), str)):
        raise RuntimeError("Codex の隔離を確認できません")
    return str(thread["id"])


def _check_servers(inventory: dict[str, object], *, apps: bool = False) -> None:
    servers = inventory["data"]
    if (not isinstance(servers, list) or any(not apps or s["name"] != "codex_apps" for s in servers)
            or inventory.get("nextCursor") is not None):
        raise RuntimeError("外部 MCP が有効です")


def _denial(key: object) -> dict[str, object]:
    return {"id": key, "error": {"code": -32601, "message": "未対応の要求です"}}


def _limits(snapshot: object) -> tuple[Limit, ...]:
    if not isinstance(snapshot, dict):
        return ()
    windows = (snapshot.get("primary"), snapshot.get("secondary"))
    return tuple(
        Limit(f"{w.get('windowDurationMins') or '?'}m", w["usedPercent"] / 100, moment(w.get("resetsAt")),
              (moment(w.get("windowDurationMins")) or 0) * 60 or None)
        for w in windows if isinstance(w, dict) and type(w.get("usedPercent")) in (int, float)
    )


def _usage(result: dict[str, object]) -> tuple[Limit, ...]:
    """account/rateLimits/read の全体の枠と、モデル別など別に数える枠。別の枠の名前には対象を付ける。"""
    main, others = result["rateLimits"], result.get("rateLimitsByLimitId")
    if not isinstance(main, dict):
        raise ValueError("Codex の利用枠がありません")
    found = list(_limits(main))
    for key, snapshot in others.items() if isinstance(others, dict) else ():
        if key != main.get("limitId"):
            found.extend(replace(x, name=f"{snapshot.get('limitName') or key} {x.name}") for x in _limits(snapshot))
    return tuple(found)


def _failure(error: object, resets: int | None) -> Failure:
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    # 通信の失敗だけは、種類の名前を持つオブジェクトで届く。
    kind = _KINDS.get(info, "failed") if isinstance(info, str) else "busy" if info else "failed"
    return Failure("Codex の返答を取得できません", kind, "sent", resets if kind == "limit" else None)


def _opened(item: dict[str, object]) -> tuple[str, bool]:
    """終わった webSearch の、ツール名と成否。検索かページを開いたかは、終わるまで分からない。"""
    action, results = item.get("action"), item.get("results")
    if not isinstance(action, dict) or action.get("type") not in ("openPage", "findInPage"):
        return "web_search", True
    # 失敗しても項目に成否はなく、開けなかったページの結果の題だけが変わる。
    return "web_fetch", not (isinstance(results, list) and results and all(
        isinstance(r, dict) and r.get("title") == "Internal Error" for r in results))


def _item(part: dict[str, object]) -> dict[str, object]:
    """シェル MCP の結果の部品を、Codex の部品に直す。"""
    if part["type"] == "image":
        return {"type": "inputImage", "imageUrl": f"data:{part['mimeType']};base64,{part['data']}"}
    return {"type": "inputText", "text": part["text"]}


class Codex(Adaptor):
    """初期化は最初の発言か models・refresh の呼び出し時に行う。"""

    capabilities = Capabilities(
        tools=SHELL | WEB | {DRAW, VIDEO, SOUND}, isolated=True, steer=True,
        switch="next", resume="state", delta=True, images=True,
    )
    default_model = "gpt-6.3-astra"
    _leaving = False

    def __init__(
        self, mcp: MCP, cwd: Path, *, allowed: frozenset[str], record: Recorder | None = None,
        owner: Background | None = None, caller: Caller | None = None, safe_mode: bool = False,
        options: Options = Options(),
    ) -> None:
        super().__init__(mcp, cwd, allowed=allowed, record=record, owner=owner,
                         caller=caller, safe_mode=safe_mode, options=options)
        self._cwd = cwd.resolve(strict=True)
        self._apps = _apps(allowed)
        # CLI は、動画をこの実行環境から読む。内蔵のシェルは無効のままで、書き込みは承認の要求になり _read が断る。
        self._environments = [{"environmentId": "local", "cwd": str(self._cwd)}] if self._apps else []
        self._sending = Lock()
        self._opening = Lock()
        self._stopping = Lock()
        self._writing = Lock()
        self._state = Lock()
        self._events = Queue[dict[str, object] | None]()
        self._replies_to = dict[int, Future[dict[str, object]]]()
        self._closed = False
        self._ids = count(1)
        self._thread_id = ""
        self._turn_id = ""
        self._answered = False  # AI の文が一つでも届いた
        self._home: TemporaryDirectory[str] | None = None
        if options.state is None:
            self._home = temporary("codex-")
            home = Path(self._home.name)
        else:
            home = options.state.absolute()
            home.mkdir(parents=True, exist_ok=True)
        server, self._peer = socket.socketpair()
        self._calls = dict[int, Future[dict[str, object]]]()
        self._reader = Thread(target=self._read)
        self._replies = Thread(target=self._forward)
        try:
            self._process = _launch(home, self._cwd, self._allowed, sized=options.sized)
        except BaseException:
            server.close()
            self._peer.close()
            self._clean()
            raise
        try:
            self._reader.start()
            self._replies.start()
            self._attach(server, cwd=self._cwd, disconnected=self.stop)
        except BaseException:
            server.close()
            self.stop()
            raise

    def _clean(self) -> None:
        if self._home is not None:
            self._home.cleanup()

    @classmethod
    def obstacle(cls) -> str:
        try:
            platform.program("codex", *_PACKED)
        except OSError as error:
            return str(error)
        if found := platform.policies("codex"):
            return ("Codex の管理設定が残っています。会話の権限を変え得るため、Codex を起動しません。"
                    f"中身を確かめ、要らなければ消すか別の場所に移してください: {'、'.join(found)}")
        if why := platform.unlinkable():
            return f"Codex のログインを共有できません。{why}"
        return ""

    @classmethod
    def signed_out(cls) -> str:
        try:
            with temporary("codex-") as directory:
                args, env = _prepare(Path(directory))
                found = query([args[0], "login", "status"], timeout=10, cwd=Path(directory), env=env)
        except (OSError, subprocess.SubprocessError):
            return ""
        return ("ログインしていません。ランタイムと同じ OS ユーザーの端末で codex login を実行してください"
                if found.returncode and b"Not logged in" in found.stdout + found.stderr else "")

    @classmethod
    def catalog(cls) -> list[Model]:
        ids = count(2)
        with _inquiry(30) as ask:
            account = _result(ask({"id": next(ids), "method": "account/read", "params": {"refreshToken": False}}))["account"]
            if not isinstance(account, dict) or account.get("type") != "chatgpt":
                return []  # 会話と同じログインで選べる候補だけを返す。
            return _models(lambda params: _result(ask({"id": next(ids), "method": "model/list", "params": params})))

    @classmethod
    def limits(cls) -> tuple[Limit, ...]:
        with _inquiry(30) as ask:
            return _usage(_result(ask({"id": 2, "method": "account/rateLimits/read", "params": {}})))

    def _write(self, message: dict[str, object]) -> None:
        stream = self._process.stdin
        assert stream is not None
        with self._writing:
            stream.write(json.dumps(message).encode() + b"\n")
            stream.flush()

    def _read(self) -> None:
        stream = self._process.stdout
        assert stream is not None
        try:
            for line in stream:
                event = json.loads(line)
                if event.get("method") == "account/rateLimits/updated":
                    # 発言の合間にも届くため、次の発言で届いたものと取り違えないようにここで残す。
                    params = event.get("params")
                    self._limited(_limits(params.get("rateLimits") if isinstance(params, dict) else None))
                elif "method" in event:
                    if "id" in event and event["method"] != "item/tool/call":
                        self._write(_denial(event["id"]))
                    else:
                        self._events.put(event)
                    continue
                with self._state:
                    reply = self._replies_to.pop(event.get("id"), None)
                if reply is not None:
                    self._settle(reply, event.get("result"))
        except (OSError, ValueError):
            pass
        finally:
            with self._state:
                self._closed = True
                waiting = list(self._replies_to.values())
                self._replies_to.clear()
            for reply in waiting:
                reply.set_exception(
                    Lost("Codex の応答前に接続が終了しました"))
            self._events.put(None)
            self._disconnect()

    def _settle(self, reply: Future[dict[str, object]], result: object) -> None:
        if isinstance(result, dict):
            reply.set_result(result)
        else:
            reply.set_exception(Failure("Codex が要求を拒否しました", "rejected", "unsent"))

    def _request(self, method: str, params: dict[str, object]) -> dict[str, object]:
        key = next(self._ids)
        reply = Future[dict[str, object]]()
        with self._state:
            if self._closed:
                raise Failure("Codex は終了しています", "closed", "unsent")
            self._replies_to[key] = reply
        try:
            self._write({"id": key, "method": method, "params": params})
        except (OSError, ValueError):
            raise Lost("Codex との接続が切れました") from None
        return reply.result()

    def _open(self) -> None:
        with self._opening:
            if self._thread_id:
                return
            try:
                self._thread_id = self._start()
            except BaseException:
                self.stop()
                raise

    def _start(self) -> str:
        self._request("initialize", _initialize())
        self._write({"method": "initialized"})
        account = self._request("account/read", {"refreshToken": False})["account"]
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            raise Failure("Codex の ChatGPT ログインが必要です", "auth", "unsent")
        tools = self._tools()
        params = dict[str, object](
            cwd=str(self._cwd), sandbox="read-only", approvalPolicy="on-request",
        )
        if self._apps:
            params["config"] = self._apps
        if self._options.model:
            params["model"] = self._options.model
        if self._options.system:
            # CLI の既定の指示と置き換わる。developerInstructions は、再開時に変えても次の圧縮まで効かない（0.177.3 で確認）。
            params["baseInstructions"] = self._options.system
        wanted = self._options.session
        if wanted:
            # ツールの一覧は記録から戻る。実行の可否は今回の許可で MCP が判定する。
            response = self._request("thread/resume", {
                **params, "threadId": wanted, "excludeTurns": True,
            })
        else:
            response = self._request("thread/start", {
                **params, "ephemeral": self._options.state is None, "environments": self._environments,
                "dynamicTools": tools,
            })
            self._give(tools)
        thread_id = _check_thread(response)
        if wanted and thread_id != wanted:
            raise RuntimeError("Codex の会話が切り替わりました")
        _check_servers(self._request("mcpServerStatus/list", {"threadId": thread_id, "detail": "toolsAndAuthOnly"}), apps=bool(self._apps))
        model, effort = str(response.get("model") or ""), str(response.get("reasoningEffort") or "")
        self._note(lambda s: replace(s, model=model or s.model, effort=s.effort or effort))
        return thread_id

    def ready(self) -> None:
        self._open()

    def begun(self) -> str:
        return self._thread_id if self._answered and self._options.state is not None else super().begun()

    def _closing_input(self) -> Lock:
        return self._writing

    def send(self, text: str, images: Sequence[Image] = ()) -> str:
        with self._sending:
            if self._process.poll() is not None:
                raise Failure("Codex は終了しています", "closed", "unsent")
            self._busy(True)
            try:
                try:
                    self._open()
                except Failure as error:
                    raise Failure(str(error), error.kind, "unsent") from None
                return self._answer(self._begin(text, images))
            except Failure as error:
                if error.kind == "closed":
                    self.stop()
                raise
            except BaseException:
                self.stop()
                raise
            finally:
                with self._state:
                    self._turn_id = ""
                self._busy(False)

    def _begin(self, text: str, images: Sequence[Image]) -> str:
        status = self.status()
        params = dict[str, object](
            threadId=self._thread_id, environments=self._environments, input=[
                {"type": "text", "text": text},
                *({"type": "image", "url": f"data:{kind};base64,{base64.b64encode(data).decode()}"}
                  for kind, data in images),
            ],
        )
        if status.model:
            params["model"] = status.model
        if status.effort:
            params["effort"] = status.effort
        turn = self._request("turn/start", params)["turn"]
        if not isinstance(turn, dict) or not isinstance(turn.get("id"), str):
            raise RuntimeError("Codex の発言を開始できません")
        with self._state:
            self._turn_id = turn["id"]
        return str(turn["id"])

    def steer(self, text: str) -> bool:
        with self._state:
            turn_id = self._turn_id
        if not turn_id:
            return False
        try:
            self._request("turn/steer", {
                "threadId": self._thread_id, "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": text}],
            })
        except Failure as error:
            if error.kind != "rejected":
                raise
            return False  # 対象の返答がすでに終わっていた。
        return True

    def models(self) -> list[Model]:
        self._open()
        return _models(lambda params: self._request("model/list", params))

    def set_model(self, model: str = "", effort: str = "") -> None:
        found = self._choose(model, effort)
        # 今のエフォートを選べないモデルに替える場合は、そのモデルの既定に戻す。
        self._note(lambda s: replace(
            s, model=found.id if model else s.model,
            effort=effort or (s.effort if s.effort in found.efforts else found.default)))

    def refresh(self) -> None:
        self._open()
        self._limited(_limits(self._request("account/rateLimits/read", {}).get("rateLimits")))

    def _answer(self, turn_id: str) -> str:
        answer = None
        self._answered = False
        while True:
            event = self._events.get()
            if event is None:
                raise Lost("Codex の返答前に接続が終了しました")
            method = event.get("method")
            params = event.get("params")
            if "id" in event:
                if (isinstance(params, dict) and params.get("threadId") == self._thread_id
                        and params.get("turnId") == turn_id and params.get("namespace") is None):
                    self._call(event["id"], turn_id, params)
                else:
                    self._write(_denial(event["id"]))
            elif not isinstance(params, dict):
                continue
            elif params.get("threadId") != self._thread_id:
                continue
            elif method == "turn/completed" and params["turn"]["id"] == turn_id:
                status = params["turn"]["status"]
                if self._answered and self._options.state is not None:
                    # 発言のない会話の記録は再開できないため、ここで初めて番号を公開する。
                    self._note(lambda s: replace(s, session=self._thread_id))
                if status == "interrupted":
                    raise Failure("返答を中断しました", "interrupted", "sent")
                if status != "completed" or not isinstance(answer, str):
                    raise _failure(params["turn"].get("error"), self._resets())
                self._passed()
                return answer
            elif params.get("turnId") == turn_id:
                item = params.get("item")
                self._answered = self._answered or (method == "item/completed" and isinstance(item, dict)
                                                    and item.get("type") == "agentMessage")
                final = self._progress(str(method), params)
                answer = answer if final is None else final
            else:
                self._trace(str(method), params)  # 前の返答で始めたツールの続き

    def _progress(self, method: str, params: dict[str, object]) -> str | None:
        """途中経過を通知し、最終返答の候補だけを返す。"""
        item, usage = params.get("item"), params.get("tokenUsage")
        if method == "item/agentMessage/delta":
            self._emit(Event("delta", str(params["delta"]), str(params["itemId"])))
        elif method == "thread/tokenUsage/updated" and isinstance(usage, dict):
            used, size = usage["last"]["totalTokens"], usage.get("modelContextWindow")
            self._sized(size, self.status().model)
            self._note(lambda s: replace(s, context_used=used, context_max=size))
        elif isinstance(item, dict) and item.get("type") == "agentMessage" and method == "item/completed":
            self._emit(Event("message", str(item["text"]), str(item.get("id"))))
            if item.get("phase") != "commentary":
                return str(item["text"])
        else:
            self._trace(method, params)
        return None

    def _identify(self, meta: dict[str, object]) -> str:
        return str(meta.get("callId") or "")

    def _trace(self, method: str, params: dict[str, object]) -> None:
        """ツールの始まり・終わり・途中の知らせを伝える。"""
        item, data = params.get("item"), {"method": method, "params": params}
        if not isinstance(item, dict):
            if key := params.get("itemId") or params.get("callId"):
                self._emit(Event("tool_data", item=str(key), data=data))
            return
        kind, key = str(item.get("type")), str(item.get("id"))
        if kind in _SPOKEN:
            return
        name = {"webSearch": "web_search", "imageGeneration": DRAW}.get(kind) or str(item.get("tool") or kind)
        if method != "item/completed":
            self._emit(Event("tool", name, key, shell=kind == "dynamicToolCall", arguments=item.get("arguments"), data=data))
            return
        if kind == "webSearch":
            name, ok = _opened(item)
        elif kind == "imageGeneration":
            ok = self._keep(item)
        else:
            ok = item.get("success") is not False and item.get("status") not in ("failed", "declined")
        self._emit(Event("tool_done", name, key, ok, kind == "dynamicToolCall", item.get("arguments"), data))

    def _keep(self, item: dict[str, object]) -> bool:
        """生成した画像の控えを会話の作業場所に置く。元は CLI の保存先に残る。"""
        saved = item.get("savedPath")
        if item.get("status") != "completed" or not isinstance(saved, str):
            return False
        try:
            place = self._cwd / "generated"
            place.mkdir(exist_ok=True)
            shutil.copyfile(saved, place / Path(saved).name)
        except OSError:
            return False
        return True

    def _shell(self, method: str, params: dict[str, object]) -> Future[dict[str, object]]:
        """前景の shell の間も追加指示や別のツールを処理できるよう、応答を待たずに返す。"""
        key = next(self._ids)
        reply = Future[dict[str, object]]()
        with self._state:
            self._calls[key] = reply
        request = {"jsonrpc": "2.0", "id": key, "method": method, "params": params}
        try:
            self._peer.sendall(json.dumps(request).encode() + b"\n")
        except OSError:
            raise Lost("シェル MCP との接続が切れました") from None
        return reply

    def _forward(self) -> None:
        try:
            with self._peer.makefile("rb") as replies:
                for line in replies:  # 応答は完了順に届く。
                    message = json.loads(line)
                    with self._state:
                        reply = self._calls.pop(message["id"])
                    reply.set_result(message)
        except (OSError, ValueError, KeyError):
            if not self._leaving:  # 止めている途中なら、記録を書き終えるのを待つ stop に任せる。
                self._process.terminate()
        finally:
            self._disconnect()  # 以後の要求は送信に失敗し、応答を待ち続けない。
            with self._state:
                waiting = list(self._calls.values())
                self._calls.clear()
            for reply in waiting:
                reply.set_exception(Lost("シェル MCP の応答前に接続が終了しました"))

    def _listed(self, tools: list[dict[str, object]]) -> None:
        """説明を足してから、新しい会話のときだけ渡す。"""

    def _tools(self) -> list[dict[str, object]]:
        if "result" not in self._shell("initialize", {"protocolVersion": "2025-06-18"}).result():
            raise RuntimeError("シェル MCP の初期化に失敗しました")
        self._peer.sendall(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        result = self._shell("tools/list", {}).result()["result"]
        if not isinstance(result, dict):
            raise RuntimeError("シェル MCP の一覧を取得できません")
        return [dict(tool, type="function", description=tool["description"] + (
            _PICTURE if tool["name"] == "open_image" else "")) for tool in result["tools"]]

    def _call(self, key: object, turn_id: str, params: dict[str, object]) -> None:
        self._trace("item/tool/call", params)
        reply = self._shell("tools/call", {"name": params["tool"], "arguments": params["arguments"],
                                           "_meta": {"callId": params.get("callId")}})
        reply.add_done_callback(lambda done: self._respond(key, turn_id, done))

    def _respond(self, key: object, turn_id: str, done: Future[dict[str, object]]) -> None:
        with self._state:
            current = self._turn_id == turn_id
        if not current or done.exception() is not None:
            return  # 中断などで終わった返答には、後から終わったコマンドの結果を返さない。
        message = done.result()
        result, error = message.get("result"), message.get("error")
        if isinstance(result, dict):
            success = not result["isError"]
            items = [_item(part) for part in result["content"]]
        else:
            success = False
            # 引数の誤りと権限の拒否を区別して直せるよう、理由をそのまま渡す。
            text = str(error["message"]) if isinstance(error, dict) else "シェル MCP が要求を拒否しました"
            items = [{"type": "inputText", "text": text}]
        try:
            self._write({"id": key, "result": {
                "success": success, "contentItems": items,
            }})
        except (OSError, ValueError):
            pass  # Codex が終了した。返答を待つ側には _read が伝える。

    def _disconnect(self) -> None:
        platform.hang_up(self._peer)

    def _leave(self) -> None:
        with self._writing, suppress(OSError, ValueError):
            if self._process.stdin is not None:
                self._process.stdin.close()

    def stop(self) -> None:
        with self._stopping:
            self._leaving = True
            self._disconnect()
            if self._peer.fileno() == -1:
                return
            stop_group(self._process, self._leave)
            for thread in (self._reader, self._replies):
                if thread.ident is not None:
                    thread.join()
            self._peer.close()
            if self._process.stdin is not None:
                with suppress(OSError):
                    self._process.stdin.close()
            if self._process.stdout is not None:
                self._process.stdout.close()
            self._clean()
