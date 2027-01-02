import base64
import json
import os
import socket
import subprocess
import sys
from collections.abc import Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from ipaddress import ip_address
from itertools import count
from pathlib import Path
from threading import Event as Flag
from threading import Lock, Thread
from uuid import uuid4

from runtime.adaptors.base import (
    SHELL, WEB, Adaptor, Capabilities, Event, Failure, Image, Kind, Limit, Lost, Model, Options, asking, moment,
    query, scratch, stop_group,
)
from mcps.shell import Recorder
from runtime import platform
from runtime.jobs import Background, Caller
from runtime.mcp import MCP

_KINDS = dict[str, Kind](
    rate_limit="limit", billing_error="limit", authentication_failed="auth", server_error="busy",
)

# 自動で要約を始める文脈の量。窓がこれより小さいモデルでは、CLI がその窓に合わせる。
# 2.1.356 の get_context_usage は初回の返答前には指定なしでも約 96.7 万を示す。返答後は約 36.7 万に下がり、
# 100 万の窓で統括の自動交代より先に圧縮されるため、指定の効果は返答後に確かめる。
_AUTOCOMPACT = "1M"

# 保存先を分けると普段の設定を引き継がない。CLI の既定の 30 日で会話の記録を消させない。
_SETTINGS = {"cleanupPeriodDays": 36500}
_PROJECT = "sagisawa"

# 内蔵のツールの名前
_BUILTIN = {"WebSearch": "web_search", "WebFetch": "web_fetch"}
_SHELL = "mcp__sf__"  # シェル MCP のツールの名前の頭
_HARMLESS = {"EndConversation", "ToolSearch"}  # 許可した道具にしか働かない、--tools で外れないことのある道具
_PACKED = "@anthropic-ai/claude-code/bin/claude.exe"  # npm で入れたときの実体
# WebFetch は CLI がこのサーバーから直接つなぐ。https に上げて証明書を確かめるため、内部の HTTP は読めないが、
# 接続は届く。名前での拒否なので、同じ宛先を指す別の名前は止められない。
_DENY = "localhost", "127.0.0.1", "0.0.0.0", "[::1]", "169.254.169.254"

_WINDOWS = {"five_hour": 5 * 60 * 60, "seven_day": 7 * 24 * 60 * 60}  # 枠の名前と秒数


class _Turn:
    def __init__(self) -> None:
        self.ids = set[str]()
        self.answers = list[str]()
        self.error = ""
        self.result = Future[str]()


def _owned(ids: object, turn: _Turn) -> bool:
    """結果に発言の番号があれば照合し、前の返答を次の発言の返答と取り違えない。"""
    return not isinstance(ids, list) or not ids or not turn.ids.isdisjoint(ids)


def _limits(info: dict[str, object]) -> tuple[Limit, ...]:
    windows = info.get("unifiedWindows")
    if not isinstance(windows, dict):
        return ()
    return tuple(
        Limit(name, float(w["utilization"]), moment(w.get("resetsAt")), _WINDOWS.get(name))
        for name, w in windows.items() if isinstance(w, dict) and isinstance(w.get("utilization"), (int, float))
    )


def _limit(name: str, window: str, percent: object, resets: object) -> Limit:
    if not isinstance(percent, (int, float)) or not isinstance(resets, (str, type(None))):
        raise ValueError("Claude の利用枠の形が違います")
    return Limit(name, percent / 100, int(datetime.fromisoformat(resets).timestamp()) if resets else None,
                 _WINDOWS[window])


def _usage(body: dict[str, object]) -> tuple[Limit, ...]:
    """get_usage の応答のうち、利用枠だけを取り出す。使っていない枠は null で届くため、載せない。

    CLI の文書にない要求で、応答には課金の設定なども含まれる。形が違えば例外にし、応答は残さない。
    """
    rates = body["rate_limits"]
    if not isinstance(rates, dict):
        raise ValueError("Claude の利用枠がありません")
    found = [_limit(name, name, w["utilization"], w["resets_at"])
             for name, w in ((name, rates[name]) for name in _WINDOWS) if w is not None]
    for each in rates.get("limits") or ():
        model = (each.get("scope") or {}).get("model")
        if model and each["group"] == "weekly":  # モデル別の枠
            found.append(_limit(f"{model['display_name']} seven_day", "seven_day", each["percent"], each["resets_at"]))
    return tuple(found)


def _environment(home: Path) -> dict[str, str]:
    """会話の記録だけを home に分け、ログインは普段のものを使う。

    記録のフォルダ名は、作業場所のパスから決めさせない。パスが変わっても再開できる。
    CLAUDE_SECURESTORAGE_CONFIG_DIR は CLI の文書にない。認証の更新のロックも、普段の CLI と同じ場所になる。
    """
    usual = os.environ.get("CLAUDE_CONFIG_DIR") or platform.claude_login()
    return {**os.environ, "CLAUDE_CONFIG_DIR": str(home), "CLAUDE_CODE_PROJECT_DIR_NAME": _PROJECT,
            "CLAUDE_SECURESTORAGE_CONFIG_DIR": os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR") or usual}


def _retain(home: Path) -> None:
    """home を CLAUDE_CONFIG_DIR にして claude を手動で起動しても、会話の記録を消させない。

    ランタイムからの起動は引数の _SETTINGS で守られるため、読めない・書けないときは変えずに起動を続ける。
    home/settings.json は自動では消さない。
    """
    path = home / "settings.json"
    try:
        found = json.loads(path.read_bytes()) if path.exists() else {}
        if not isinstance(found, dict) or _SETTINGS.keys() <= found.keys():
            return
        draft = home / f".settings-{uuid4()}.json"  # ほかの会話の CLI に書きかけを読ませない。
        try:
            draft.touch(mode=0o600)
            draft.write_text(json.dumps({**_SETTINGS, **found}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            draft.replace(path)
        finally:
            draft.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def _denied() -> list[str]:
    """WebFetch の拒否先。IPv6 は URL のホスト名と同じ形（角括弧の中に、圧縮した小文字）にする。"""
    hosts = set(_DENY)
    try:
        hosts.update(f"[{ip}]" if ip.version == 6 else str(ip) for ip in map(ip_address, platform.addresses()))
    except OSError as error:
        print(f"鷺沢システム: この端末の IP を調べられないため、固定の拒否先だけで Claude を起動します: {error}", file=sys.stderr)
    return [f"WebFetch(domain:{host})" for host in sorted(hosts)]


def _arguments(allowed: frozenset[str], safe_mode: bool, options: Options, session: str) -> list[str]:
    builtin = [name for name, common in _BUILTIN.items() if common in allowed]
    args = [
        platform.program("claude", _PACKED), "-p", "--verbose", "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--strict-mcp-config", "--tools", ",".join(builtin), "--disable-slash-commands",
    ]
    if options.sized:
        args.extend(["--autocompact", _AUTOCOMPACT])
    if options.system:  # 既定では、最初に渡した指示を圧縮まで使い続け、再開時に変えても効かない。
        args.extend(["--system-prompt-snapshot", "off"])
    if options.state is None:
        args.append("--no-session-persistence")
    else:
        args.extend(["--resume" if options.session else "--session-id", session, "--settings", json.dumps(_SETTINGS)])
    if options.on_event is not None:
        args.append("--include-partial-messages")
    if options.model:
        args.extend(["--model", options.model])
    if options.effort:
        args.extend(["--effort", options.effort])
    if safe_mode:
        args.extend(["--safe-mode", "--setting-sources", ""])
    if denied := [*platform.CLAUDE_DENY, *(_denied() if "web_fetch" in allowed else ())]:
        args.extend(["--disallowedTools", *denied])
    if allowed:
        args.extend(["--allowedTools", *builtin, *(f"mcp__sf__{name}" for name in sorted(allowed & SHELL))])
    return args


def _extra(tools: object, allowed: frozenset[str]) -> list[str]:
    """CLI が起動後に知らせた道具のうち、許可していないもの。"""
    known = {name for name, common in _BUILTIN.items() if common in allowed} | {_SHELL + name for name in allowed & SHELL}
    return sorted(str(name) for name in tools if name not in known | _HARMLESS) if isinstance(tools, list) else ["不明"]


def _models(found: object) -> list[Model]:
    return [
        Model(m["value"], str(m.get("displayName") or m["value"]),
              tuple(m.get("supportedEffortLevels") or ()), str(m.get("resolvedModel") or ""))
        for m in (found if isinstance(found, list) else [])
    ]


def _answered(row: dict[str, object]) -> object:
    response = row.get("response")
    return response.get("request_id") if row.get("type") == "control_response" and isinstance(response, dict) else None


def _inquire(*requests: dict[str, object]) -> dict[str, object]:
    """会話と同じ隔離で、発言を送らずに初期化と requests を順に渡し、最後の応答を返す。記録も残さない。"""
    body = dict[str, object]()
    with asking(_arguments(frozenset(), True, Options(), ""), timeout=30, cwd=scratch(), env=os.environ,
                answered=_answered) as ask:
        for number, request in enumerate(({"subtype": "initialize"}, *requests), 1):
            response = ask({"type": "control_request", "request_id": f"sf-{number}", "request": request})["response"]
            found = response.get("response") if isinstance(response, dict) else None
            if not isinstance(found, dict):
                raise ConnectionError("Claude が照会を拒否しました")
            body = found
    return body


class Claude(Adaptor):
    """再開には state の指定が必要。作業場所は変わってもよい。"""

    capabilities = Capabilities(
        tools=SHELL | WEB, isolated=True, steer=True,
        switch="next", resume="state", delta=True, images=True,
    )
    default_model = "claude-opus-5-6"
    _leaving = False  # 終わるように CLI に伝えた

    def __init__(
        self, mcp: MCP, cwd: Path, *, allowed: frozenset[str], record: Recorder | None = None,
        owner: Background | None = None, caller: Caller | None = None, safe_mode: bool = False,
        options: Options = Options(),
    ) -> None:
        super().__init__(mcp, cwd, allowed=allowed, record=record, owner=owner,
                         caller=caller, safe_mode=safe_mode, options=options)
        self._closed = Flag()
        self._sending = Lock()
        self._stopping = Lock()
        self._writing = Lock()
        self._state = Lock()
        self._active: _Turn | None = None
        self._unread = set[str]()  # 渡した後、CLI が処理し終えたと分かっていない指示
        self._controls = dict[str, Future[dict[str, object]]]()
        self._ids = count(1)
        self._item = ""
        self._session = options.session or (str(uuid4()) if options.state is not None else "")
        self._answered = False
        self._erred = False  # 直前の assistant がエラーの通知だった
        args = _arguments(allowed, safe_mode, options, self._session)
        env = None
        if options.state is not None:
            home = options.state.absolute()
            home.mkdir(parents=True, exist_ok=True)
            _retain(home)
            env = _environment(home)
        server, self._peer = socket.socketpair()
        self._pending = dict[str, str | int]()
        self._reader = Thread(target=self._read)
        self._replies = Thread(target=self._forward)
        try:
            self._process = platform.spawn(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)
        except BaseException:
            server.close()
            self._peer.close()
            raise
        try:
            system = {"appendSystemPrompt": options.system} if options.system else {}
            self._init = self._ask("initialize", sdkMcpServers=["sf"], **system)
            self._replies.start()
            self._reader.start()
            self._attach(server, cwd=cwd.absolute(), disconnected=self.stop)
        except BaseException:
            server.close()
            self.stop()
            raise

    def _write(self, message: dict[str, object]) -> None:
        stream = self._process.stdin
        assert stream is not None
        with self._writing:
            stream.write(json.dumps(message).encode() + b"\n")
            stream.flush()

    @classmethod
    def obstacle(cls) -> str:
        try:
            platform.program("claude", _PACKED)
        except OSError as error:
            return str(error)
        if found := platform.policies("claude"):
            return ("Claude Code の管理設定が残っています。会話の権限を変え、中に書かれたコマンドも動くため、Claude を起動しません。"
                    f"中身を確かめ、要らなければ消すか別の場所に移してください: {'、'.join(found)}")
        return ""

    @classmethod
    def signed_out(cls) -> str:
        try:
            found = json.loads(query([platform.program("claude", _PACKED), "auth", "status"], timeout=10, cwd=scratch()).stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            return ""
        return ("ログインしていません。ランタイムと同じ OS ユーザーの端末で claude auth login を実行してください"
                if isinstance(found, dict) and found.get("loggedIn") is False else "")

    @classmethod
    def catalog(cls) -> list[Model]:
        return _models(_inquire().get("models"))

    @classmethod
    def offered(cls, models: Sequence[Model]) -> list[Model]:
        """CLI の既定を指す default を除く。別名は後で別のモデルを指すことがあるため、今のモデルの名前にする。"""
        found = [replace(m, id=m.resolved or m.id) for m in models if m.id != "default"]
        return list({m.id: m for m in found}.values())

    @classmethod
    def limits(cls) -> tuple[Limit, ...]:
        return _usage(_inquire({"subtype": "get_usage", "skip_behaviors": True}))

    def _ask(self, subtype: str, **body: object) -> Future[dict[str, object]]:
        key = f"sf-{next(self._ids)}"
        reply = Future[dict[str, object]]()
        with self._state:
            if self._closed.is_set():
                raise Failure("Claude は終了しています", "closed", "unsent")
            self._controls[key] = reply
        try:
            self._write({"type": "control_request", "request_id": key,
                         "request": {"subtype": subtype, **body}})
        except (OSError, ValueError):
            raise Lost("Claude との接続が切れました") from None
        return reply

    def _wait(self, reply: Future[dict[str, object]]) -> dict[str, object]:
        try:
            return reply.result(30)
        except TimeoutError:
            raise Failure("Claude が操作に応答しません", "failed", "unknown") from None

    def _user(self, text: str, turn: _Turn, images: Sequence[Image] = ()) -> None:
        content: str | list[dict[str, object]] = text
        if images:
            content = [{"type": "image", "source": {"type": "base64", "media_type": kind,
                                                    "data": base64.b64encode(data).decode()}} for kind, data in images]
            content.append({"type": "text", "text": text})
        key = str(uuid4())
        with self._state:
            turn.ids.add(key)
            self._unread.add(key)
        try:
            self._write({"type": "user", "uuid": key, "message": {"role": "user", "content": content}})
        except (OSError, ValueError):
            raise Lost("Claude との接続が切れました") from None

    def send(self, text: str, images: Sequence[Image] = ()) -> str:
        with self._sending:
            turn = _Turn()
            with self._state:
                if self._closed.is_set() or self._process.poll() is not None:
                    raise Failure("Claude は終了しています", "closed", "unsent")
                self._active = turn
                self._unread.clear()
            self._busy(True)
            try:
                self._user(text, turn, images)
                return turn.result.result()
            finally:
                with self._state:
                    self._active = None
                self._busy(False)

    def ready(self) -> None:
        self._wait(self._init)  # 記録がなければ、応答せずに終了する。

    def settled(self) -> bool:
        """返答の終わりと行き違った追加指示は、CLI が次の返答として処理する。その途中で終えない。"""
        with self._state:
            return self._closed.is_set() or not self._unread

    def _handled(self, ids: object) -> None:
        with self._state:
            if isinstance(ids, list) and ids:
                self._unread.difference_update(ids)
            else:
                self._unread.clear()  # どれを処理したか分からない。待ち続けない。

    def _closing_input(self) -> Lock:
        return self._writing

    def _current(self) -> _Turn | None:
        with self._state:
            turn = self._active
        return None if turn is None or turn.result.done() else turn

    def steer(self, text: str) -> bool:
        turn = self._current()
        if turn is None:
            return False
        self._user(text, turn)
        return True

    def models(self) -> list[Model]:
        return _models(self._wait(self._init).get("models"))

    def applied(self) -> tuple[str, str]:
        found = self._wait(self._ask("get_settings")).get("applied")
        if not isinstance(found, dict):
            return "", ""
        return str(found.get("model") or ""), str(found.get("effort") or "")

    def begun(self) -> str:
        return self._session if self._answered else super().begun()

    def _selected(self) -> str:
        if not self.status().model:
            self.refresh()  # 最初の発言までは init が届かない。
        return self.status().model

    def set_model(self, model: str = "", effort: str = "") -> None:
        found = self._choose(model, effort)
        if model:
            self._wait(self._ask("set_model", model=model))
            self._note(lambda s: replace(s, model=found.resolved or found.id))
        if effort:
            self._wait(self._ask("apply_flag_settings", settings={"effortLevel": effort}))
            self._note(lambda s: replace(s, effort=effort))

    def refresh(self) -> None:
        usage = self._wait(self._ask("get_context_usage"))
        used, limit = usage.get("totalTokens"), usage.get("maxTokens")
        if isinstance(used, int) and isinstance(limit, int):
            model = str(usage.get("model") or "")
            self._sized(limit, model or self.status().model)
            self._note(lambda s: replace(s, context_used=used, context_max=limit,
                                         model=model or s.model))

    def _read(self) -> None:
        stream = self._process.stdout
        assert stream is not None
        try:
            with stream:
                for line in stream:
                    self._receive(json.loads(line))
        except Exception:
            pass  # 読めない応答の後は返答を対応付けられないため、接続を終える。
        finally:
            self._disconnect()
            error = Lost("Claude の返答前に接続が終了しました")
            with self._state:
                waiting = list(self._controls.values())
                self._controls.clear()
                turn = self._active
            for reply in waiting:
                reply.set_exception(error)
            if turn is not None and not turn.result.done():
                turn.result.set_exception(error)

    def _identify(self, meta: dict[str, object]) -> str:
        return str(meta.get("claudecode/toolUseId") or "")

    def _receive(self, event: dict[str, object]) -> None:
        kind = event["type"]
        if (parent := event.get("parent_tool_use_id")) and kind != "stream_event":  # 実行の途中の知らせ
            self._emit(Event("tool_data", item=str(parent), data=event))
        body = event.get({"control_request": "request", "control_response": "response",
                          "stream_event": "event", "rate_limit_event": "rate_limit_info",
                          "assistant": "message", "user": "message"}.get(str(kind), ""))
        if kind == "result":
            self._result(event)
        elif kind == "system" and event.get("subtype") == "init":
            if platform.CLAUDE_STRICT and (extra := _extra(event.get("tools"), self._allowed)):
                print(f"鷺沢システム: 許可していない道具があるため、Claude の会話を止めました: {'・'.join(extra)}", file=sys.stderr)
                raise RuntimeError("許可していない道具があります")
            model = str(event.get("model") or "")
            self._note(lambda s: replace(s, model=model or s.model))
        elif kind == "command_lifecycle" and event.get("state") in ("completed", "cancelled"):
            self._handled([event.get("command_uuid")])
        elif not isinstance(body, dict):
            return
        elif kind == "control_request":
            self._request(str(event["request_id"]), body)
        elif kind == "control_response":
            self._controlled(body)
        elif kind == "rate_limit_event":
            self._limited(_limits(body))
        elif event.get("parent_tool_use_id") is None:
            if kind == "stream_event":
                self._partial(body)
            else:
                self._message(str(kind), event, body)

    def _controlled(self, body: dict[str, object]) -> None:
        with self._state:
            reply = self._controls.pop(str(body.get("request_id")), None)
        if reply is None:
            return
        if body.get("subtype") == "success":
            answer = body.get("response")
            reply.set_result(answer if isinstance(answer, dict) else {})
            return
        reply.set_exception(Failure("Claude が操作を拒否しました", "rejected", "unsent"))
        if reply is self._init:
            raise RuntimeError("Claude の初期化に失敗しました")

    def _partial(self, body: dict[str, object]) -> None:
        message, delta = body.get("message"), body.get("delta")
        if body.get("type") == "message_start" and isinstance(message, dict):
            self._item = str(message.get("id") or "")
        elif isinstance(delta, dict) and delta.get("type") == "text_delta":
            self._emit(Event("delta", str(delta["text"]), self._item))

    def _message(self, kind: str, event: dict[str, object], message: dict[str, object]) -> None:
        turn = self._current()
        if kind == "assistant":
            self._erred = bool(event.get("error"))
        if kind == "assistant" and event.get("error") and turn is not None:
            turn.error = str(event["error"])
        usage = message.get("usage")
        if kind == "assistant" and not event.get("error"):
            self._answered = True
        if kind == "assistant" and isinstance(usage, dict) and not event.get("error"):
            used = sum(int(usage.get(k) or 0) for k in (
                "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            self._note(lambda s: replace(s, context_used=used))
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "text" and kind == "assistant":
                if self._erred:
                    continue  # CLI の文面は秘密を含み得る。理由は Failure の kind だけで伝える。
                self._emit(Event("message", block["text"], str(message.get("id") or "")))
            elif str(block.get("type")).endswith(("tool_use", "tool_result")):
                # ほかのブロックは、別の実行か途中の文として扱う。
                self._used(block, {**event, "message": {**message, "content": [block]}})

    def _used(self, block: dict[str, object], data: dict[str, object]) -> None:
        if str(block["type"]).endswith("tool_result"):
            self._emit(Event("tool_done", item=str(block.get("tool_use_id")), ok=not block.get("is_error"), data=data))
            return
        name = str(block.get("name") or "")
        self._emit(Event("tool", _BUILTIN.get(name, name.removeprefix(_SHELL)), str(block.get("id")),
                         shell=name.startswith(_SHELL), arguments=block.get("input"), data=data))

    def _result(self, event: dict[str, object]) -> None:
        usage = event.get("modelUsage")
        sizes = {name: u["contextWindow"] for name, u in (usage.items() if isinstance(usage, dict) else ())
                 if isinstance(u, dict) and isinstance(u.get("contextWindow"), int)}
        if sizes:
            # 会話で使った全モデルの値が並ぶ。替えた後に使う前なら、前のモデルの値しかない。
            model = self.status().model
            self._sized(sizes.get(model), model)
            self._note(lambda s: replace(s, context_max=max(sizes.values())))
        answer = event.get("result")
        aborted = str(event.get("terminal_reason")).startswith("aborted")
        # エラーの通知で終わった結果の本文は AI の返答ではない。遅れた返答としても出さない。
        good = not event.get("is_error") and not aborted and not self._erred and isinstance(answer, str)
        self._erred = False
        # init は履歴の保存より先に届く。AI の返答を含む結果まで、再開用の番号を公開しない。
        if good or self._answered:
            self._note(lambda s: replace(s, session=self._session))
        self._handled(event.get("user_message_uuids"))
        if self._leaving and not good:
            return  # 止めたことによる中断。切断と同じく、結果不明として伝える。
        turn = self._current()
        if turn is None or not _owned(event.get("user_message_uuids"), turn):
            if good:
                self._emit(Event("late", str(answer)))
        elif not good:
            kind = _KINDS.get(turn.error, "failed")
            resets = self._resets() if kind == "limit" else None
            turn.result.set_exception(
                Failure("Claude の返答を取得できません", kind, "sent", resets))
        else:
            self._passed()
            turn.answers.append(str(answer))
            # 追加指示が次の返答に回ったら、それも同じ発言の返答として待つ。
            if not event.get("queued_turn_count"):
                turn.result.set_result("\n\n".join(turn.answers))

    def _respond(self, key: str, reply: object) -> None:
        self._write({"type": "control_response", "response": {
            "subtype": "success", "request_id": key, "response": {"mcp_response": reply},
        }})

    def _request(self, key: str, request: dict[str, object]) -> None:
        message = request.get("message")
        if (request.get("subtype") != "mcp_message" or request.get("server_name") != "sf"
                or not isinstance(message, dict)):
            self._write({"type": "control_response", "response": {
                "subtype": "error", "request_id": key, "error": "未対応の要求です",
            }})
            return
        # MCP の応答は完了順。外側の要求番号で対応を取り、返送時に元の id を戻す。
        if "id" in message:
            self._pending[key] = message["id"]
            message["id"] = key
        self._peer.sendall(json.dumps(message).encode() + b"\n")
        if "id" not in message:
            self._respond(key, None)

    def _forward(self) -> None:
        try:
            with self._peer.makefile("rb") as replies:
                for line in replies:
                    reply = json.loads(line)
                    key = reply["id"]
                    reply["id"] = self._pending.pop(key)
                    self._respond(key, reply)
        except (OSError, ValueError, KeyError):
            if not self._closed.is_set():  # 止めている途中なら、記録を書き終えるのを待つ stop に任せる。
                self._process.terminate()

    def _disconnect(self) -> None:
        self._closed.set()
        platform.hang_up(self._peer)

    def _leave(self) -> None:
        """返答の途中でも、CLI が記録を書き終えて自分で終わるようにする。"""
        stream = self._process.stdin
        self._leaving = True
        with self._writing, suppress(OSError, ValueError):
            if stream is not None:
                stream.write(b'{"type":"control_request","request_id":"sf-leave","request":{"subtype":"interrupt"}}\n')
                stream.close()

    def stop(self) -> None:
        """ランタイムの停止時や Claude の切断時にも呼ばれる。"""
        with self._stopping:
            self._disconnect()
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
