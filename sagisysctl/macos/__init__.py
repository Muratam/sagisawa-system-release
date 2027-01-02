"""ログイン中の OS ユーザーの権限で動く launchd の LaunchAgent。ランタイムと、画面の Web サーバーの 2 つ。"""
import sys

assert sys.platform == "darwin"  # 型の検査を、macOS のときだけにする。

import os
import plistlib
from dataclasses import dataclass
from pathlib import Path

from runtime import platform, tools

from ..shared import common
from ..shared.common import CODE, HERE, LOG, NAME, SERVICE, WEB_ENTRY, WEB_LOG, Fail, instance, run, tail, wait

WHEN = "ログインのときに始まる"
DOMAIN = f"gui/{os.getuid()}"
CLOSING = 90  # 止めるように求めてから、launchd が強制終了するまでの秒数。AI とコマンドを止め、記録を書き終えるまで待つ


def _launchctl(*args: str) -> tuple[int, str]:
    return run(["/bin/launchctl", *args], timeout=CLOSING + 30)


@dataclass(frozen=True)
class Agent:
    name: str
    entry: Path
    log: Path

    @property
    def plist(self) -> Path:
        return Path.home() / "Library/LaunchAgents" / f"{self.name}.plist"

    def definition(self) -> bytes:
        """異常終了なら launchd が 10 秒以上空けて始め直す。正常に終われば、次のログインか start まで始めない。"""
        return plistlib.dumps({
            "Label": self.name,
            "ProgramArguments": [str(tools.PYTHON), "-B", str(self.entry)],
            "WorkingDirectory": str(SERVICE),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "ExitTimeOut": CLOSING,
            "ProcessType": "Interactive",  # 省くと CPU と読み書きが絞られ、会話のコマンドも遅くなる
            "StandardOutPath": str(self.log),
            "StandardErrorPath": str(self.log),
        })

    def exists(self) -> bool:
        return self.plist.exists()

    def register(self) -> None:
        common.write(self.plist, self.definition())

    def unregister(self) -> None:
        self.plist.unlink()

    def halted(self) -> bool:
        """launchd が受け持っていないか。print の文は版で変わるので、終了コードだけを見る。"""
        return bool(_launchctl("print", f"{DOMAIN}/{self.name}")[0])

    def launch(self) -> None:
        if self.halted():
            code, output = _launchctl("bootstrap", DOMAIN, str(self.plist))
        else:
            code, output = _launchctl("kickstart", f"{DOMAIN}/{self.name}")  # 動き始めている途中なら何もしない
        if code:
            raise Fail(f"launchd で始められません（{code}）。画面からログインしているかと、システム設定の「ログイン項目と機能拡張」で"
                       f"止めていないかを確かめてください\n{tail(output)}")

    def halt(self) -> None:
        """launchd の受け持ちから外す。動いていれば、実行中のコマンドごと止まる。登録は残るので、次のログインではまた始まる。"""
        if self.halted():
            return
        code, output = _launchctl("bootout", f"{DOMAIN}/{self.name}")
        if not wait(self.halted, CLOSING + 10):
            raise Fail(f"launchd の受け持ちから外せません（{code}）\n{tail(output)}")


RUNTIME = Agent(NAME, common.ENTRY, LOG)
WEB = Agent(f"{NAME}-web", WEB_ENTRY, WEB_LOG)
exists, unregister, halted, launch, halt = RUNTIME.exists, RUNTIME.unregister, RUNTIME.halted, RUNTIME.launch, RUNTIME.halt


def check() -> None:
    for folder in (HERE.root, CODE, HERE.config, tools.ENV, HERE.data, HERE.secrets):
        real = folder.resolve()
        if not platform.owned(real) or not any(platform.secluded(place) for place in (real, *real.parents)):
            # ホームのすぐ下から絞る。ホームそのものは変えさせない。
            top = next((place for place in (real, *real.parents) if place.parent == Path.home()), real)
            raise Fail(f"{real} に他の OS ユーザーが入れます。専用フォルダであることを確認し、次を実行してください。\n"
                       f'chmod -N "{top}" && chmod 700 "{top}"')


def registered() -> str:
    """登録の具合。よければ空。"""
    if not exists():
        return "登録がありません。sagisysctl install で登録してください"
    if RUNTIME.plist.read_bytes() != RUNTIME.definition():
        return "登録が今の設置と違います。sagisysctl install で登録し直してください"
    return ""


def register() -> str:
    """登録を今の設置にそろえる。変えたら、動いているランタイムに反映する操作の名前を返す。"""
    changed = common.record()
    if not registered():
        return "restart" if changed else ""
    RUNTIME.register()
    if not instance():
        halt()  # 起動に失敗し続けていると、launchd は読み込み済みの定義で始め直す。
    return "stop と start"
