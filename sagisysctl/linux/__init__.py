"""systemd のユーザーサービス。"""
import sys

assert sys.platform == "linux"  # 型の検査を、Linux のときだけにする。

import os
from pathlib import Path

from runtime import platform, tools

from ..shared import common
from ..shared.common import HERE, LOG, NAME, SERVICE, Fail, run, tail

WHEN = "ログインのときに始まる"
UNIT = Path.home() / ".config/systemd/user" / f"{NAME}.service"
TEMPLATE = Path(__file__).with_name("template") / "unit.service"


def _ask(*args: str) -> tuple[int, str]:
    env = {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", **os.environ}  # ログインの外と会話のコマンドにはない。
    code, output = run(["systemctl", "--user", *args], timeout=120, env=env)
    return code, output.strip()


def _systemctl(*args: str) -> None:
    code, output = _ask(*args)
    if code:
        raise Fail(f"systemctl --user {args[0]} ができませんでした\n{tail(output)}")


def _plain(path: Path) -> str:
    return str(path).replace("%", "%%")


def _quote(path: str | Path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def _unit() -> bytes:
    if any(mark in f"{HERE.root}" for mark in "\r\n"):
        raise Fail("改行のあるパスは使えません")
    return TEMPLATE.read_text(encoding="utf-8").format(
        folder=_plain(SERVICE), log=_plain(LOG), python=_quote(tools.PYTHON), entry=_quote(common.ENTRY)).encode()


def check() -> None:
    if not platform.owned(HERE.root) or not platform.secluded(HERE.secrets):
        raise Fail(f'{HERE.secrets} に他の OS ユーザーが入れます。次を実行してください。\nchmod 700 "{HERE.secrets}"')


def exists() -> bool:
    return UNIT.exists()


def registered() -> str:
    """登録の具合。よければ空。"""
    if not exists():
        return "登録がありません。sagisysctl install で登録してください"
    if UNIT.read_bytes() != _unit() or _ask("is-enabled", UNIT.name)[0]:
        return "登録が今の設置と違います。sagisysctl install で登録し直してください"
    return ""


def register() -> str:
    """登録を今の設置にそろえる。変えたら、動いているランタイムに反映する操作の名前を返す。"""
    changed = common.record()
    if not registered():
        return "restart" if changed else ""
    common.write(UNIT, _unit())
    _systemctl("daemon-reload")
    _systemctl("enable", UNIT.name)
    return "stop と start"


def unregister() -> None:
    _systemctl("disable", UNIT.name)
    UNIT.unlink()
    _systemctl("daemon-reload")


def halted() -> bool:
    """止めてあるか。異常終了と、起動し直しの待ちは含まない。"""
    return _ask("is-active", UNIT.name)[1] == "inactive"


def launch() -> None:
    _systemctl("start", UNIT.name)


def halt() -> None:
    """動いていれば、実行中のコマンドごと止める。"""
    _systemctl("stop", UNIT.name)
