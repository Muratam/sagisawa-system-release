"""画面の Web サーバー（Windows と macOS）の今の様子。書くのは入口（sagisysctl/shared/web.py）で、Chrome の接続プログラム（runtime/chrome/native/host.py）も読む。"""
import json
from typing import Any

from runtime import platform
from runtime.config import HERE

# process は入口のプロセスの印、port は待ち受けているポート、ready は配信を始めたか、failure はビルドか起動に失敗した理由。
STATE = HERE.data / "service/web.json"


def read() -> dict[str, Any]:
    try:
        found = json.loads(STATE.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def pid_of(state: dict[str, Any]) -> int:
    """状態を書いた入口の PID。もう動いていなければ 0。"""
    process = str(state.get("process", ""))
    found = int(process.partition(" ")[0] or 0)
    return found if found and platform.identity(found) == process else 0


def serving() -> int:
    """画面を配信しているポート。していなければ 0。"""
    state = read()
    return state["port"] if state.get("ready") and pid_of(state) else 0
