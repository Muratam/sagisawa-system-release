"""画面の Web サーバー（Windows と macOS）。sagisysctl web の操作と、OS が始める入口。

OS への登録が「起動」の状態を表し、web stop は登録ごと消す。PC を再起動すると、登録があれば OS が同じ入口を始める。
ビルドと配信は入口だけが行うので、web start でも自動の起動でも同じ動きになる。会話から呼ばれても、会話のプロセスの下には入らない。
"""
import sys

assert sys.platform != "linux"  # 型の検査を、Windows と macOS のときだけにする。

import json
import os
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

if not __package__:
    sys.path[0] = str(Path(__file__).resolve().parents[2])

from runtime import platform
from sagisysctl.shared import env, webui
from sagisysctl.shared.common import SERVICE, WEB_LOG, Fail, log, wait, write

if sys.platform == "win32":
    from sagisysctl.windows import WEB
else:
    from sagisysctl.macos import WEB

# 入口が書く今の様子。process は入口のプロセスの印、port は待ち受けているポート、ready は配信を始めたか、failure はビルドか起動に失敗した理由。
STATE = SERVICE / "web.json"

TEXTS = {
    "worktree": "worktree 内や env がリンクの環境では、画面を起動できません。通常の作業コピーで実行してください",
    "building": "画面をビルドしています。初回は数分かかることがあります",
    "running": "画面を開けます　{url}",
    "older": "ビルドに失敗したため、前回の画面を配信しています。原因を直してから sagisysctl web restart を実行してください\n{why}",
    "failed": "Web サーバーを起動できませんでした。原因を直してから sagisysctl web restart を実行してください\n{why}",
    "crashed": "Web サーバーが停止しています。次のログを確認し、sagisysctl web restart で起動し直してください。\n{log}",
    "stopped": "Web サーバーの自動起動は未登録です。起動するには、本人の端末で sagisysctl web start を実行してください",
    "stuck": "画面の Web サーバーを止められません",
}


# --- 操作 ---

def _state() -> dict[str, Any]:
    try:
        found = json.loads(STATE.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _pid(state: dict[str, Any]) -> int:
    """状態を書いた入口の PID。もう動いていなければ 0。"""
    process = str(state.get("process", ""))
    pid = int(process.partition(" ")[0] or 0)
    return pid if pid and platform.identity(pid) == process else 0


def running() -> bool:
    return bool(_pid(_state()))


def registered() -> bool:
    """本人が web start で起動した状態か。失敗や異常終了で今は動いていなくても、web stop までは真。"""
    return WEB.exists()


def status() -> int:
    """今の様子を表示する。求めたとおりに動いていなければ 1。"""
    alive, state = running(), _state()  # 終わる直前に書いた理由を読み落とさないように、この順で見る。
    if alive and not state["ready"]:
        print(TEXTS["building"])
        return 0
    if alive:
        print(TEXTS["running"].format(url=f"http://localhost:{state['port']}/"))
        if state["failure"]:
            print(TEXTS["older"].format(why=state["failure"]))
        return int(bool(state["failure"]))
    if not registered():
        print(TEXTS["stopped"])
        return 0
    failed = state.get("failure") and not state["ready"]
    raise Fail(TEXTS["failed"].format(why=state["failure"]) if failed else TEXTS["crashed"].format(log=log(8, WEB_LOG)))


def _halt() -> None:
    """動いていれば止める。"""
    state = _state()
    if sys.platform != "win32":
        WEB.halt()
    elif pid := _pid(state):  # タスク スケジューラの停止は、仮想環境の pythonw.exe だけに届く。その子の本体を止める。
        platform.kill(pid)
    if not wait(lambda: not _pid(state), 10):
        raise Fail(TEXTS["stuck"])


def _begin() -> int:
    """OS に入口を始めさせ、ビルドを終えて配信を始めるか、失敗して終わるのを待つ。"""
    _halt()
    WEB.register()
    before = _state().get("process")

    def up() -> bool:
        WEB.launch()  # 止めた直後は、OS が前の回をまだ実行中とみなして始めないことがあるので、繰り返す。
        return wait(lambda: _state().get("process") != before, 5, 0.2)

    if not wait(up, 60):
        raise Fail(TEXTS["crashed"].format(log=log(8, WEB_LOG)))
    print(TEXTS["building"], flush=True)
    wait(lambda: not running() or _state().get("ready") is True, 3600)
    return status()


def start() -> int:
    """もう動いていても、今のソースからビルドし直す。"""
    if not env.owned():
        raise Fail(TEXTS["worktree"])
    return _begin()


def stop() -> int:
    _halt()
    if registered():
        WEB.unregister()
    print(TEXTS["stopped"])
    return 0


def restart() -> int:
    """止めてあるものは起動しない。起動と停止は本人だけが決め、会話からは動いているものの更新だけができる。"""
    if not registered():
        raise Fail(TEXTS["stopped"])
    return _begin()


# --- 入口 ---

def _open_log() -> None:
    """pythonw には標準出力がないので、自分でログに向ける。1 MB を超えていたら、1 つ前の分だけを残して書き始める。"""
    WEB_LOG.parent.mkdir(parents=True, exist_ok=True)
    with suppress(OSError):
        if WEB_LOG.stat().st_size > 1_000_000:
            os.replace(WEB_LOG, WEB_LOG.with_suffix(".old.log"))
    sys.stdout = sys.stderr = WEB_LOG.open("a", encoding="utf-8", buffering=1)


def serve() -> int:
    """理由の分かる失敗では 0 を返し、OS に始め直させない。"""
    _open_log()
    from runtime.web import server

    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} 画面の Web サーバーを始めます（PID {os.getpid()}）")
    state = {"process": platform.identity(os.getpid()), "port": 0, "ready": False, "failure": ""}

    def note(**values: object) -> None:
        state.update(values)
        write(STATE, json.dumps(state, ensure_ascii=False, indent=1).encode())

    note()
    try:
        servers = server.local(webui.PLACE / "web")  # ビルドの前に、設定の誤りとポートの重複を確かめる。
    except OSError as error:
        print(error)
        note(failure=str(error))
        return 0
    built = webui.build("web")
    if built.failure:
        print(built.failure)
    note(port=servers[0].server_address[1], ready=built.place is not None, failure=built.failure)
    if built.place:
        server.serve(servers)
    return 0


if __name__ == "__main__":
    sys.exit(serve())
