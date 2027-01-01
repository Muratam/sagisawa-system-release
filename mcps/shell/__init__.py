import base64
import inspect
import json
import re
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from types import ModuleType
from typing import Any

from runtime import platform
from runtime.documents import load
from runtime.jobs import Jobs
from runtime.sources import Fixed

from . import implementation
from .picture import Picture

_PATH = Path(__file__).with_name("implementation.py")
_SOURCE = _PATH.read_bytes()
_fixed = Fixed("mcps/shell/__init__.py", "mcps/shell/picture.py", "runtime/jobs.py", *platform.SOURCES)

_FIELDS = {
    "shell": {"command": "string", "description": "string", "cwd": "string", "background": "boolean", **platform.SHELL_FIELDS},
    "output": {"number": "integer", "offset": "integer"},
    "open_image": {"path": "string"},
}
_TYPES = {"string": str, "boolean": bool, "integer": int}
_MINIMUM = {"number": 1, "offset": 0}
_OPTIONAL = {"offset", *platform.SHELL_FIELDS}
_PLACES = {"shell": "cwd", "open_image": "path"}  # 相対パスを会話の作業場所から読む引数


def _descriptions() -> dict[str, str]:
    """ツールごとの説明。description.md をツール名の見出しで分け、instructions.md の全文は shell に続ける。"""
    found = load(Path(__file__).parent).fit()
    parts = re.split(r"^## (\w+)$", found.description, flags=re.MULTILINE)
    texts = {name: text.strip() for name, text in zip(parts[1::2], parts[2::2])}
    return {**texts, "shell": f"{texts['shell']}\n{found.instructions}".strip()}


def note() -> str:
    """shell の説明。変わると、続いている会話に知らせる。"""
    return _descriptions()["shell"]


def _tools(allowed: frozenset[str] | None) -> list[dict[str, object]]:
    tools, descriptions = list[dict[str, object]](), _descriptions()
    for name, fields in _FIELDS.items():
        if allowed is not None and name not in allowed:
            continue
        properties = {
            key: {"type": kind, **({"minimum": _MINIMUM[key]} if key in _MINIMUM else {})}
            for key, kind in fields.items()
        }
        tools.append({
            "name": name,
            "description": descriptions[name],
            "inputSchema": {
                "type": "object",
                "properties": properties,
                "required": [key for key in fields if key not in _OPTIONAL],
                "additionalProperties": False,
            },
        })
    return tools


def _names(names: list[str]) -> str:
    """呼び出し元が付けた名前も含むため、長さと数を抑え、改行や制御文字を置き換える。"""
    shown = ["".join(c if c.isprintable() else "�" for c in name[:40]) + "…" * (len(name) > 40) or "（空の名前）"
             for name in names[:5]]
    return "、".join(shown) + (f" ほか {len(names) - 5} 個" if len(names) > 5 else "")


def _wrong(key: str, kind: str, value: object) -> str:
    """正しければ空。"""
    if type(value) is not _TYPES[kind] or (type(value) is int and value < _MINIMUM[key]):
        return f"{key} は {kind}" + (f"（{_MINIMUM[key]} 以上）" if key in _MINIMUM else "")
    if isinstance(value, str):
        try:
            value.encode()  # status にも載るため、単独のサロゲートは受付時に拒否する。
        except UnicodeEncodeError:
            return f"{key} に UTF-8 で表せない文字があります"
    return ""


def _arguments(name: str, values: object) -> dict[str, Any]:
    """誤りは名前と型だけで伝える。値は秘密を含み得るため載せない。"""
    if name not in _FIELDS:
        raise ValueError("不明なツールです")
    fields = _FIELDS[name]
    if not isinstance(values, dict):
        raise ValueError(f"{name} の引数の誤り（未実行）: 引数はオブジェクトで指定してください")
    if name == "shell":  # 特例: Codex が付けることのある引数は無視する。
        values = {key: value for key, value in values.items() if key not in ("sandbox_permissions", "justification")}
    unknown = [key for key in values if key not in fields]
    missing = [key for key in fields if key not in values and key not in _OPTIONAL]
    wrong = [text for key, kind in fields.items()
             if key in values and (text := _wrong(key, kind, values[key]))]
    problems = [f"{label}: {text}" for label, found, text in (
        ("定義にない引数", unknown, _names(unknown)), ("足りない引数", missing, _names(missing)),
        ("値の誤り", wrong, "、".join(wrong)),
    ) if found]
    if problems:
        raise ValueError(f"{name} の引数の誤り（未実行）: {'。'.join(problems)}。"
                         f"指定できる引数: {'、'.join(fields) or 'なし'}")
    return values.copy()


Recorder = Callable[[str, dict[str, str | int], bool], None]
Handler = Callable[[Jobs, str, dict[str, str | int]], object]


class Shell:
    def __init__(self, jobs: Jobs) -> None:
        self._jobs = jobs
        self._lock = Lock()
        self._source = _SOURCE
        self.replace(implementation.call)

    def replace(self, handler: Handler) -> None:
        with self._lock:
            self._handler = handler

    def reload(self) -> bool:
        """変わっていれば次の呼び出しから切り替え、真を返す。実行中の呼び出しは元の関数で続く。"""
        source = _PATH.read_bytes()
        if source == self._source:
            return False
        _fixed.check()
        # 実行中の関数のグローバル変数を変えず、同じサイズの更新も直接ソースから読む。
        module = ModuleType(implementation.__name__)
        module.__file__ = str(_PATH)
        module.__package__ = __package__
        exec(compile(source, str(_PATH), "exec"), vars(module))
        handler = module.call
        if (not inspect.isfunction(handler) or inspect.iscoroutinefunction(handler)
                or inspect.isgeneratorfunction(handler) or inspect.isasyncgenfunction(handler)):
            raise TypeError("call は同期関数にしてください")
        inspect.signature(handler).bind(self._jobs, "output", {"number": 1})
        self.replace(handler)
        self._source = source
        return True

    def handle(
        self, method: str, params: dict[str, object], *,
        allowed: frozenset[str] | None = None, record: Recorder | None = None,
        cwd: Path | None = None,
    ) -> dict[str, object]:
        if method == "tools/list":
            return {"tools": _tools(allowed)}
        name = params.get("name")
        if method != "tools/call" or not isinstance(name, str):
            raise ValueError("メソッドまたはツール名が正しくありません")
        arguments = _arguments(name, params.get("arguments", {}))
        if cwd is not None and (key := _PLACES.get(name)):
            arguments[key] = str(cwd / str(arguments[key]))
        granted = allowed is None or name in allowed
        if record is not None:
            record(name, arguments.copy(), granted)
        if not granted:
            raise PermissionError("この接続では利用できないツールです")
        # 終了待ちの間も別の呼び出しや交換を受け付ける。
        with self._lock:
            handler = self._handler
        try:
            result = handler(self._jobs, name, arguments)
            shown = result if isinstance(result, Picture) else None
            text = json.dumps(shown.note if shown else result, ensure_ascii=False)
            failed = False
        except (KeyError, OSError, ValueError, RuntimeError, OverflowError) as error:
            text = f"ジョブがありません: {error}" if isinstance(error, KeyError) else str(error)
            shown, failed = None, True
        content = [{"type": "text", "text": text}]
        if shown:  # 経過は先頭の文だけを読むため、画像は後に置く。
            content.append({"type": "image", "data": base64.b64encode(shown.data).decode(), "mimeType": shown.type})
        return {"content": content, "isError": failed}
