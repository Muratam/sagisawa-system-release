import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import ExitStack, suppress
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from queue import Queue
from shutil import rmtree
from threading import Lock, Thread, current_thread
from time import monotonic, time
from typing import NamedTuple

from runtime.adaptors.base import (
    DRAW, EFFORTS, SHELL, Adaptor, Capabilities, Event, Failure, Image, Limit, Lost, Model, Options,
    Unsupported, asking, exhausted, query, stop_group, stop_queries, temporary,
)
from mcps.shell import Recorder
from runtime import platform
from runtime.jobs import Background, Caller
from runtime.mcp import MCP

_SIGN_IN = "Antigravity にログインしていません。普段の cmd で agy を起動し、ログインしてください"
# 1.6.4 では、どのモデルにも URL を読むツールが渡されない。
_TOOLS = SHELL | {"web_search", DRAW}
_SHELL = "mcp_sf_"  # シェル MCP のツールの名前の頭
_DRAWER = "image-generator"  # 画像を生成する内蔵のサブエージェント
_LOGIN = "antigravity-oauth-token*"  # ログインの方法と CLI の版で名前が変わる。
# Windows では、この空ファイルがホームにないと CLI は資格情報マネージャーからログイン情報を読み取らない。
_SIGNED = ".gemini/antigravity-unified-session"
# 自作の型のサブエージェントが拒否設定を引き継ぐかは未確認なので、Windows では型の作成を禁止する。
_DEFINER = "define_subagent"
HOOKED = "Disabled by sagisawa-system."  # フックが拒否する理由。フックが読まれたことの確認にも使う。
# CLI の状態と同じフォルダにある利用者の設定。
_CUSTOM = ("settings.json", "keybindings.json", "mcp_config.json", "hooks.json",
           "skills", "plugins", "agents", "rules")
# CLI は上限を伝えない。`agy acp` の使用量で確かめたモデルだけを載せる。
_WINDOWS = {"gemini-4-neon": 1024 * 1024}
_FRESH = 24 * 60 * 60  # 既定のモデルを読み直すまでの秒数
_SECONDS = {"5h": 5 * 60 * 60, "weekly": 7 * 24 * 60 * 60}  # 利用枠の長さ
# 画面に出す順で、強さの目安。CLI の並びは強さの順ではない。載っていないモデルは後ろに CLI の順で並ぶ。
_ORDER = ("gemini-4-neon", "gemini-4-carbon", "gemini-helium", "claude-opus-5-6", "claude-opus-5-5",
          "gemini-4-hydrogen", "claude-sonnet-5-6", "claude-sonnet-5-5")


def _conversation(event: dict[str, object]) -> str:
    init = event.get("init")
    key = event.get("conversation_id")
    if (not isinstance(init, dict) or init.get("permission_mode") != "request-review"
            or not isinstance(key, str) or not key):
        raise RuntimeError("Antigravity の承認設定または会話番号を確認できません")
    return key


def _reading(records: Path | None) -> tuple[str, list[str]]:
    """CLI がツールの結果の画像を逃がす場所と、それを読ませるときに拒否するほかの場所。

    約 10 KB を超える画像は会話に入らず、AI が内蔵の read_file で開き直す。拒否は許可より優先されるため、全体を
    拒否したままでは開けない。どちらにもない場所を読むと CLI が確認を求め、返答ごと終わるので、途中の段の
    ほかの項目をすべて拒否に並べる。
    """
    state = Path.home() / ".gemini/antigravity-cli"
    kept, denied = state / "brain", list[str]()
    for folder in kept.parents:
        names = {path.name for place in (folder, records if folder == state else None)
                 if place is not None and place.is_dir() for path in place.iterdir()}
        denied.extend(f"read_file({folder / name})" for name in sorted(names - {kept.relative_to(folder).parts[0]}))
    return f"read_file({kept})", denied


def _beside(kept: Sequence[Path]) -> list[str]:
    """Windows で読み取りを拒否する項目を列挙する。kept の各パスをたどる途中で分岐する項目と、ほかのドライブが対象。"""
    steps = {path for each in kept for path in (each, *each.parents)}
    found = {path for folder in steps - set(kept) for path in folder.iterdir()}
    if sys.platform == "win32":
        found.update(map(Path, os.listdrives()))
    return [f"read_file({path})" for path in sorted(found - steps)]


def _settings(allowed: frozenset[str], records: Path | None = None, states: Sequence[Path] = ()) -> dict[str, object]:
    """内蔵ツールの操作を制限し、許可した MCP ツールだけを通す。CLI には Web 検索と画像生成を拒否する設定がない。

    states は CLI の状態を普段と異なる場所に保存する場合のパス（_Box を参照）。
    """
    if not allowed <= _TOOLS:
        raise ValueError("Antigravity に許可できないツールです")
    deny = ["command(*)", "write_file(*)", "read_url(*)", "download_url(*)", "execute_url(*)"]
    allow = [f"mcp(sf/{name})" for name in sorted(allowed & SHELL)]
    if "open_image" in allowed and states:
        brains = [state / "brain" for state in states]
        allow.extend(f"read_file({path})" for path in brains)
        deny.extend(_beside(brains))
    elif "open_image" in allowed:
        kept, denied = _reading(records)
        allow.append(kept)
        deny.extend(denied)
    else:
        deny.append("read_file(*)")
    if not allow:
        deny.append("mcp(*)")
    return {"agentMode": "", "permissions": {"deny": deny, "allow": allow}}


def _draws(step: dict[str, object]) -> bool:
    info = step.get("subagent_info")
    agents = info.get("subagents") if isinstance(info, dict) else None
    return isinstance(agents, list) and any(isinstance(a, dict) and a.get("type_name") == _DRAWER for a in agents)


def _check_servers(stdout: bytes, stderr: bytes) -> None:
    if stdout.strip() != b"No MCP servers configured." or stderr:
        raise RuntimeError("Antigravity の外部 MCP がないことを確認できません")


def _environment() -> dict[str, str]:
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ}
    env["SSH_CONNECTION"] = "remote"
    return env


def _sandbox(work: Path | None = None, place: str = "/tmp", records: Path | None = None) -> list[str]:
    """CLI に付ける起動引数。利用者の設定を隠し、CLI の状態のフォルダ以外には書かせない。

    --settings は一部の項目を上書きするだけで、利用者の指示・フック・MCP・スキルは別に読まれる。
    会話では、状態のフォルダを丸ごと records に差し替え、ログインだけ普段のものを読ませる。会話のフォルダだけを
    差し替えると、CLI は普段の会話を消えたとみなして一覧から除く。一覧も SQLite なので 1 ファイルだけでは分けられない。
    CLI は認証をロックせず改名で置き換えるため、読み取り専用で重ねたファイルには更新を書き戻せない。
    会話中に更新した認証はその接続の中だけで使われる（更新しても元の認証は無効にならない）。
    records のない照会では普段のフォルダのまま使い、更新した認証もそこに残す。
    """
    home = Path.home()
    state = home / ".gemini/antigravity-cli"
    if not state.is_dir() or state.resolve() != home.resolve() / ".gemini/antigravity-cli":
        raise OSError("Antigravity の状態の場所を確認できません")
    # --die-with-parent は起動したスレッドの終了でも働くため使わない。停止はグループ全体に送る。
    args = ["bwrap", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--tmpfs", str(home / ".gemini"), "--bind", str(records or state), str(state)]
    # 隠すものの、実際の場所と CLI から見た場所。普段の場所では、リンクの上に重ねられないためリンク先を隠す。
    usual = [home / ".agents"] if records else [home / ".agents", *(state / name for name in _CUSTOM)]
    hidden = [(path.resolve(), path.resolve()) for path in usual]
    if records is not None:
        hidden.extend((records / name, state / name) for name in _CUSTOM)
    for path, seen in hidden:
        if path.is_dir():
            args.extend(["--tmpfs", str(seen)])
        elif path.exists():
            args.extend(["--ro-bind", str(Path(__file__).with_name("empty.json")), str(seen)])
    if records is not None:
        for path in sorted(state.glob(_LOGIN)):
            if ".tmp-" not in path.name:  # CLI が書きかけのもの。
                args.extend(["--ro-bind", str(path), str(path)])
    if work is not None:
        args.extend(["--bind", str(work), place])
    return [*args, "--chdir", place, "--"]


class _Box(NamedTuple):
    """利用者の設定から CLI を隔離するための起動条件。"""

    agy: tuple[str, ...]  # CLI の実行ファイル名までを含むコマンド列
    env: dict[str, str]
    cwd: Path | None = None  # None の場合は bwrap が作業ディレクトリを変更する。
    states: tuple[Path, ...] = ()  # CLI の状態を保存するフォルダのリンクと実際のパス。通常の保存先なら空

    def settings(self, allowed: frozenset[str], usual: str) -> str:
        """--settings に渡す値。Windows では、拒否対象のパスが多いとコマンド行の長さが上限を超えるため、ファイルで渡す。"""
        if not self.states:
            return usual
        file = self.states[0].parent.parent / "session.json"
        file.write_text(json.dumps(_settings(allowed, states=self.states)), encoding="utf-8")
        return str(file)


def _drop(path: Path) -> None:
    if os.path.lexists(path):
        if path.is_dir() and not platform.linked(path):
            rmtree(path)
        else:
            path.unlink()


def _homed(home: Path) -> dict[str, str]:
    """Windows で home をホームにして CLI を動かすための環境変数。中のフォルダも作る。"""
    local, roaming = home / "AppData/Local", home / "AppData/Roaming"
    for folder in (local / "Temp", roaming, home / ".gemini"):
        folder.mkdir(parents=True)
    env = {k: os.environ[k] for k in platform.CODEX_VARIABLES if k in os.environ}
    return env | dict(USERPROFILE=str(home), HOME=str(home), HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):],
                      LOCALAPPDATA=str(local), APPDATA=str(roaming), TEMP=str(local / "Temp"), TMP=str(local / "Temp"),
                      AGY_CLI_DISABLE_AUTO_UPDATE="1")  # 会話中の自動更新を防ぐ。


def _room(stack: ExitStack, work: Path | None, records: Path | None) -> _Box:
    """Windows で _sandbox の代わりに空のホームを毎回用意し、利用者の設定・フック・MCP・スキル・記録を CLI から隠す。

    書き込みを防ぐのは CLI の拒否設定だけである。records があれば、CLI やコマンドがそこに書き込んだ設定を削除し、
    CLI の状態を保存する場所に records へのリンクを作る。
    ログイン情報はコピーせず、CLI が Windows の資格情報マネージャーから読み出して更新する。
    SSH_CONNECTION を渡すと CLI は資格情報マネージャーを読まない。
    """
    program = platform.program("agy")
    home = Path(stack.enter_context(temporary("a-")))
    env, state = _homed(home), home / ".gemini/antigravity-cli"
    (home / _SIGNED).touch()
    # 拒否設定で define_subagent を指定できないため、フックで拒否する。フックが失敗すると実行されるので _progress でも監視する。
    config = home / ".gemini/config"
    config.mkdir()
    (config / "deny.json").write_text(json.dumps({"decision": "deny", "reason": HOOKED}), encoding="utf-8")
    (config / "hooks.json").write_text(json.dumps({"sf": {"PreToolUse": [
        {"matcher": _DEFINER, "hooks": [{"type": "command", "command": "type deny.json"}]}]}}), encoding="utf-8")
    if records is not None:
        for name in _CUSTOM:
            _drop(records / name)
        platform.link_folder(state, records)
    box = _Box((program,), env, work or home, () if records is None else (state, records.resolve()))
    # 出力にはメールアドレスが入るため、終了コードだけを見る。
    if query([*box.agy, "login", "--status"], env=env, cwd=box.cwd, timeout=20).returncode:
        raise Unsupported(_SIGN_IN)
    return box


def _box(stack: ExitStack, work: Path | None = None, place: str = "/tmp", records: Path | None = None) -> _Box:
    if sys.platform == "win32":
        return _room(stack, work, records)
    return _Box((*_sandbox(work, place, records), "agy"), _environment())


def _place(cwd: Path) -> str:
    """CLI から見た作業場所。変わっても、会話番号を指定すれば以前の文脈で再開できる。"""
    return f"/tmp/sf-{sha256(str(cwd.absolute()).encode()).hexdigest()[:16]}"


def _workspace(
    stack: ExitStack, place: str, state: Path | None, allowed: frozenset[str],
    attach: Callable[[socket.socket], None], system: str = "",
) -> _Box:
    """会話の作業場所とは別に CLI の作業場所を作る。AI が書いたファイルを CLI の設定として読ませない。

    system は、CLI が接続のたびにシステムの指示として読むファイルに書く。
    """
    work = Path(stack.enter_context(temporary("a-")))
    records = state or Path(stack.enter_context(temporary("a-")))
    records.mkdir(parents=True, exist_ok=True)
    if system:
        (work / "AGENTS.md").write_text(system, encoding="utf-8")
    if sys.platform != "win32":
        subprocess.run(["git", "init", "-q", "--template="], cwd=work, env=_environment(), check=True)
    try:
        box = _box(stack, work, place, records)
        if sys.platform == "win32":  # コンソールを非表示にして実行する。
            query([platform.program("git"), "init", "-q", "--template="], cwd=work, env=box.env, timeout=30).check_returncode()
        inventory = query([*box.agy, "mcp", "list"], env=box.env, cwd=box.cwd, timeout=10)
        inventory.check_returncode()
    except subprocess.SubprocessError:
        raise OSError("Antigravity を隔離して起動できません") from None
    _check_servers(inventory.stdout, inventory.stderr)
    if not allowed:
        return box

    # 所有者だけが入れる一時ディレクトリで一度だけ中継を受け付ける。
    # control.sock と同じ 12 バイトに収める（a- と乱数 8 文字と /s）。
    address = work / "s"
    listener = stack.enter_context(platform.listen(address))
    config = {"mcpServers": {"sf": {
        "command": sys.executable,
        "args": ["-I", str(Path(__file__).with_name("relay.py")), str(address) if box.cwd else f"{place}/s"],
        "enabledTools": sorted(allowed),
        # 既定の遅延読み込みでは、引数の説明を read_file で読もうとして拒否され、引数が足りないまま呼ぶ。
        "tools": {name: {"eager": True} for name in sorted(allowed)},
        "timeoutSeconds": -1,  # 既定の 180 秒では、前景のコマンドの途中で打ち切られる。
    }}}
    (work / ".agents").mkdir()
    (work / ".agents/mcp_config.json").write_text(json.dumps(config), encoding="utf-8")

    def accept() -> None:
        try:
            stream, _ = listener.accept()
        except OSError:
            return  # 中継の起動前に停止した。
        address.unlink()
        try:
            attach(stream)
        except RuntimeError:
            stream.close()  # ランタイムが停止した。

    thread = Thread(target=accept)
    thread.start()

    def close() -> None:
        while thread.is_alive():  # Windows では接続待ちに入る前に hang_up を呼んでも中断できない。
            platform.hang_up(listener)
            thread.join(0.1)

    stack.callback(close)
    return box


def _split(model: str) -> tuple[str, str]:
    """CLI のモデル名は末尾がエフォート。"""
    name, _, effort = model.rpartition("-")
    return (name, effort) if name and effort in EFFORTS else (model, "")


def _models(listing: str) -> list[Model]:
    found = dict[str, Model]()
    for line in listing.splitlines():
        key, tab, title = line.partition("\t")
        name, effort = _split(key.strip())
        if tab and effort:
            old = found.get(name, Model(name, title.rpartition(" (")[0] or name, ()))
            found[name] = replace(old, efforts=(*old.efforts, effort))
    return list(found.values())


def _key(name: str) -> str:
    """表示名（Gemini 4 Neon）と CLI のモデル名（gemini-4-neon）を比べられる形。"""
    return re.sub("[^0-9a-z]+", "-", name.lower()).strip("-")


def _groups(usage: object) -> list[tuple[frozenset[str], tuple[Limit, ...]]]:
    """枠を共有するモデルと、その枠。"""
    command = usage.get("command") if isinstance(usage, dict) else None
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    return [
        (frozenset(_key(name) for name in str(g.get("description") or "").partition(":")[2].split(",")) - {""},
         tuple(Limit(f"{g['name']} {b['window']}", 1 - b["remaining_fraction"],
                     int(datetime.fromisoformat(b["reset_time"]).timestamp()) if b.get("reset_time") else None,
                     _SECONDS.get(b["window"]))
               for b in g["buckets"]))
        for g in groups or []
    ]


def _limits(usage: object) -> tuple[Limit, ...]:
    return tuple(limit for _, limits in _groups(usage) for limit in limits)


def _reached(usage: object, model: str, at: float) -> tuple[Limit, ...]:
    """model の枠のうち使い切ったもの。別のモデルの枠を取り違えないよう、枠を特定できなければ空にする。"""
    found = [limits for models, limits in _groups(usage) if model and _key(model) in models]
    return exhausted(found[0], at) if len(found) == 1 else ()


def _query(*args: str, timeout: float = 60, running: set[subprocess.Popen[bytes]] | None = None) -> str:
    """発言を送らない下位コマンドの出力。"""
    with ExitStack() as stack:
        box = _box(stack)
        done = query([*box.agy, *args], env=box.env, cwd=box.cwd, timeout=timeout, running=running)
    done.check_returncode()
    return done.stdout.decode()


def _default() -> tuple[str, str]:
    """指定しないときのモデルとエフォート。会話の応答にはないため、別の接続で会話を開くだけにして読む。"""
    # 空の会話の記録をどこにも残さない。
    with (temporary("a-") as directory,
          temporary("a-") as records, ExitStack() as stack):
        box = _box(stack, Path(directory), "/tmp/sf-default", Path(records))
        with asking([*box.agy, "acp"], timeout=30, cwd=Path(directory), env=box.env) as ask:
            ask({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": 1, "clientCapabilities": {}}})
            row = ask({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                       "params": {"cwd": str(box.cwd or "/tmp/sf-default"), "mcpServers": []}})
    result = row.get("result")
    models = result.get("models") if isinstance(result, dict) else None
    found = models.get("currentModelId") if isinstance(models, dict) else None
    return _split(found) if isinstance(found, str) else ("", "")


_defaulting = Lock()
_defaults = list[tuple[float, tuple[str, str]]]()  # 最後に読めた時刻と値


def _known_default(ended: Callable[[], bool]) -> tuple[str, str]:
    """会話ごとに照会を重ねず、読めた値を使い回す。待つ間に会話が終わっていれば、照会を始めない。"""
    with _defaulting:
        if ended():
            return "", ""
        if not _defaults or monotonic() - _defaults[0][0] >= _FRESH:
            found = _default()
            _defaults[:] = [(monotonic(), found)] if found[0] else []
            return found
        return _defaults[0][1]


# 利用枠の照会で起き得る失敗。応答の形が違う場合も含め、不明として扱う。
_UNREADABLE = (OSError, ValueError, LookupError, TypeError, AttributeError, OverflowError, subprocess.SubprocessError)


class Antigravity(Adaptor):
    """再開には state の指定が必要。作業場所は変わってもよい。"""

    capabilities = Capabilities(
        tools=_TOOLS, isolated=True, steer=False,
        switch="restart", resume="state", delta=True, images=False,
    )
    default_model = "gemini-4-neon"
    shown = None

    def __init__(
        self, mcp: MCP, cwd: Path, *, allowed: frozenset[str], record: Recorder | None = None,
        owner: Background | None = None, caller: Caller | None = None, safe_mode: bool = False,
        options: Options = Options(),
    ) -> None:
        super().__init__(mcp, cwd, allowed=allowed, record=record, owner=owner,
                         caller=caller, safe_mode=safe_mode, options=options)
        # Linux では CLI を動かす前のフォルダの一覧から作る。Windows では _Box.settings が作る。
        settings = "" if sys.platform == "win32" else json.dumps(_settings(allowed, options.state))
        args = ["--input-format", "stream-json", "--output-format", "stream-json"]
        model, suffix = _split(options.model)
        effort = options.effort or suffix
        if model:
            args.append(f"--model={model}-{effort}" if effort else f"--model={model}")
        if effort:
            args.append(f"--effort={effort}")
        if options.session:
            args.append(f"--conversation={options.session}")
        self._note(lambda s: replace(s, model=model, effort=effort))
        self._sending = Lock()
        self._stopping = Lock()
        self._results = Queue[str | Exception]()
        self._queries = set[subprocess.Popen[bytes]]()
        self._ending = False
        self._reader = Thread(target=self._read)
        with ExitStack() as stack:
            box = _workspace(stack, _place(cwd), options.state and options.state.absolute(), allowed & SHELL,
                             lambda stream: self._attach(stream, cwd=cwd.absolute()), options.system)
            self._process = platform.spawn(
                [*box.agy, "--no-server", "--disable-slash-commands", "--settings", box.settings(allowed, settings), *args],
                cwd=box.cwd, env=box.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self._resources = stack.pop_all()
        self._unboxed = bool(box.states)  # 書き込みを防ぐ手段が CLI の拒否設定だけの場合に真
        if not allowed & SHELL:
            self._give([])  # シェル MCP をつながない。
        try:
            with self._stopping:
                mcp.on_close(self.stop)
                self._reader.start()
        except BaseException:
            self.stop()
            raise

    @classmethod
    def obstacle(cls) -> str:
        if sys.platform == "darwin":
            return "macOS では、Antigravity を利用者の設定やファイルから隔離する方法がまだないため、起動しません"
        if sys.platform != "win32":
            return ""
        try:
            platform.program("agy")
        except OSError as error:
            return str(error)
        if found := platform.policies("agy"):
            return ("Antigravity の管理設定が残っています。会話の権限が変わる可能性があるため、起動を中止します。"
                    f"内容を確認し、不要であれば削除するか別の場所に移してください: {'、'.join(found)}")
        return "" if (Path.home() / _SIGNED).exists() else _SIGN_IN

    @classmethod
    def catalog(cls) -> list[Model]:
        return _models(_query("models"))

    @classmethod
    def offered(cls, models: Sequence[Model]) -> list[Model]:
        """Haiku を除き、強さの目安の順に並べる。"""
        return sorted((m for m in models if "haiku" not in m.id),
                      key=lambda m: _ORDER.index(m.id) if m.id in _ORDER else len(_ORDER))

    @classmethod
    def limits(cls) -> tuple[Limit, ...]:
        return _limits(json.loads(_query("usage", "--json")))

    @classmethod
    def implied(cls, model: str) -> str:
        return _split(model)[1]

    def models(self) -> list[Model]:
        return self.catalog()

    def applied(self) -> tuple[str, str]:
        now = self.status()
        # モデルだけを指定したときに CLI が選ぶエフォートは、確かめる方法がない。
        return (now.model, now.effort) if now.model else _known_default(lambda: self._ending)

    @classmethod
    def window(cls, model: str) -> int | None:
        return _WINDOWS.get(model)

    def refresh(self) -> None:
        with suppress(*_UNREADABLE):
            self._limited(_limits(json.loads(_query("usage", "--json"))))

    def send(self, text: str, images: Sequence[Image] = ()) -> str:
        if images:
            raise Unsupported("この AI には画像を渡せません")
        with self._sending:
            if self._process.poll() is not None:
                raise Failure("Antigravity は終了しています", "closed", "unsent")
            stream = self._process.stdin
            assert stream is not None
            self._busy(True)
            try:
                message = {"event": "user", "message": {"content": text}}
                stream.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                stream.flush()
                result = self._results.get()
                if isinstance(result, Exception):
                    raise result
                return result
            except (OSError, ValueError):
                self.stop()
                raise Lost("Antigravity との接続が切れました") from None
            except BaseException:
                self.stop()
                raise
            finally:
                self._busy(False)

    def _read(self) -> None:
        stream = self._process.stdout
        assert stream is not None
        key = ""
        wanted = self._options.session
        try:
            with stream:
                for line in stream:
                    row = json.loads(line)
                    event = row["event"]
                    if event == "init":
                        new = _conversation(row)
                        if (key or wanted) and (key or wanted) != new:
                            raise RuntimeError("Antigravity の会話が切り替わりました")
                        key = new
                        continue
                    body = row.get(event)
                    if (not key or event not in ("step_update", "result")
                            or not isinstance(body, dict) or body.get("conversation_id") != key):
                        raise RuntimeError("Antigravity の応答が不正です")
                    if event == "result":
                        answer = body.get("response")
                        if (body.get("status") != "SUCCESS" or body.get("error")
                                or not isinstance(answer, str) or not answer.strip()):
                            raise self._failure(body.get("status") != "SUCCESS" or bool(body.get("error")))
                        self._note(lambda s: replace(s, session=key))
                        self._results.put(answer)
                    else:
                        self._progress(body)
            raise Lost("Antigravity の接続が終了しました")
        except Exception as error:
            self._results.put(error)
        finally:
            self.stop()

    def _failure(self, refused: bool) -> Failure:
        """CLI は理由を伝えないため、今のモデルの枠を使い切ったと確かめられたときだけ上限とする。"""
        reached = tuple[Limit, ...]()
        if refused and self.status().model and not self._ending:
            try:
                usage = json.loads(_query("usage", "--json", timeout=30, running=self._queries))
                self._limited(_limits(usage))
                reached = _reached(usage, self.status().model, time())
            except _UNREADABLE:
                pass
        return Failure("Antigravity の最終返答を取得できません", "limit" if reached else "failed", "sent",
                       max((x.resets_at for x in reached if x.resets_at is not None), default=None))

    def wait(self, timeout: float | None = None) -> int:
        """応答を読み終えるまでは、CLI が先に終わっても接続中とする。失敗の理由を確かめる間に会話を閉じさせない。"""
        deadline = None if timeout is None else monotonic() + timeout
        code = self._process.wait(timeout)
        if self._reader.ident is not None:
            self._reader.join(None if deadline is None else max(0, deadline - monotonic()))
        if self._reader.is_alive():
            raise subprocess.TimeoutExpired("agy", timeout or 0)
        return code

    def _progress(self, step: dict[str, object]) -> None:
        kind, state, usage = step.get("step_type"), step.get("state"), step.get("usage")
        if self._unboxed and step.get("tool_name") == _DEFINER and state == "DONE":  # 作成した型が使われる前に会話を止める。
            print(f"鷺沢システム: 禁止している {_DEFINER} が実行されたため、Antigravity の会話を止めました", file=sys.stderr)
            raise RuntimeError("Antigravity の隔離を確認できません")
        item = str(step.get("step_index", ""))
        if kind == "agent_response":
            if step.get("text_delta"):
                self._emit(Event("delta", str(step["text_delta"]), item))
            if state == "DONE" and isinstance(usage, dict):
                # result の usage は全呼び出しの合計なので、文脈量には使わない。
                used = int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_tokens") or 0)
                self._note(lambda s: replace(s, context_used=used))
        elif step.get("tool_name") or step.get("tool_info") or step.get("subagent_info"):
            # 画像生成はサブエージェントの起動までを 1 件とする。生成の結果は AI の返答で分かる。
            name, info = str(step.get("tool_name") or kind), step.get("tool_info")
            shell = name.startswith(_SHELL)
            name = DRAW if _draws(step) else {"search_web": "web_search"}.get(name, name.removeprefix(_SHELL))
            self._emit(Event("tool_done" if state in ("DONE", "ERROR") else "tool", name, item, state != "ERROR", shell,
                             info.get("parameters") if isinstance(info, dict) else None, step))

    def _identify(self, meta: dict[str, object]) -> str:
        found = re.search(r":([0-9]+)$", str(meta.get("progressToken")))
        return found[1] if found else ""

    def stop(self) -> None:
        self._ending = True
        with self._stopping:
            stop_group(self._process)
            if self._process.stdin is not None:
                with suppress(OSError):  # 相手が先に終了した場合、Windows では BrokenPipeError にならない。
                    self._process.stdin.close()
            if self._reader.ident is None and self._process.stdout is not None:
                self._process.stdout.close()
            self._mcp.remove_on_close(self.stop)
            self._resources.close()
        if self._reader.ident is not None and self._reader is not current_thread():
            while self._reader.is_alive():
                stop_queries(self._queries)  # 理由の確認を待たない。
                self._reader.join(0.1)
