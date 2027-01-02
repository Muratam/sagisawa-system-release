"""タスク スケジューラのログオンタスク。ランタイムと、画面の Web サーバーの 2 つ。"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import os
import re
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from runtime import platform, tools

from ..shared.common import CODE, HERE, NAME, SERVICE, WEB_ENTRY, Fail, instance, run, tail, wait, write

WHEN = "ログオンのときに始まる"
STOPPED, WAKE = SERVICE / "stopped", SERVICE / "wake"  # 意味は service.py にある。
FOLDER = Path(__file__).resolve().parent


def _system(name: str) -> str:
    return str(Path(os.environ["SystemRoot"], "System32", f"{name}.exe"))


def _schtasks(*args: str) -> tuple[int, str]:
    return run([_system("schtasks"), *args], timeout=60)


@dataclass(frozen=True)
class Task:
    name: str
    title: str
    entry: Path
    record: Path  # 登録した定義。スケジューラが返すものは書き換わっていて、比べられない。

    def definition(self) -> bytes:
        """ログオンしている間だけ、この OS ユーザーの通常の権限で動く。時間の上限なし。入口まで止まったら 1 分おきに 3 回まで始め直す。"""
        python = tools.PYTHON.with_name("pythonw.exe")
        code, output = run([_system("whoami"), "/user", "/fo", "csv", "/nh"], timeout=30)
        if code or not (user := re.search(r"S-1-[0-9-]+", output)):
            raise Fail("この OS ユーザーの番号（SID）を読めません（whoami）")
        text = (FOLDER / "template/task.xml").read_text(encoding="utf-8").format(
            title=self.title, user=user[0], command=escape(str(python)), arguments=escape(f'"{self.entry}"'), directory=escape(str(SERVICE)))
        return text.replace("\n", "\r\n").encode("utf-16")

    def exists(self) -> bool:
        return not _schtasks("/Query", "/TN", self.name)[0]

    def register(self) -> None:
        fresh = self.record.with_suffix(".new.xml")
        write(fresh, self.definition())
        code, output = _schtasks("/Create", "/TN", self.name, "/XML", str(fresh), "/F")
        if code:
            raise Fail(f"タスクを登録できません\n{tail(output)}")
        os.replace(fresh, self.record)

    def unregister(self) -> None:
        code, output = _schtasks("/Delete", "/TN", self.name, "/F")
        if code:
            raise Fail(f"登録を消せません\n{tail(output)}")

    def launch(self) -> None:
        """もう動いていれば、何も起きない。"""
        code, output = _schtasks("/Run", "/TN", self.name)
        if code:
            raise Fail(f"タスクを始められません\n{tail(output)}")


RUNTIME = Task(NAME, "runtime", FOLDER / "service.py", SERVICE / "task.xml")
WEB = Task(f"{NAME}-web", "web", WEB_ENTRY, SERVICE / "web.xml")
exists, unregister = RUNTIME.exists, RUNTIME.unregister


def check() -> None:
    for folder in (HERE.root, CODE, HERE.config.resolve(), tools.ENV, HERE.data, HERE.secrets):
        if not platform.secluded(folder):
            raise Fail(f"{folder} に他の OS ユーザーの権限があります。専用フォルダであることを確認し、通常の cmd で実行してください。\n"
                       f'icacls "{folder}" /inheritance:r /grant:r "%USERDOMAIN%\\%USERNAME%:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"')


def registered() -> str:
    """登録の具合。よければ空。"""
    if not exists():
        return "登録がありません。sagisysctl install で登録してください"
    if not RUNTIME.record.exists() or RUNTIME.record.read_bytes() != RUNTIME.definition():
        return "登録が今の設置と違います。sagisysctl install で登録し直してください"
    return ""


def register() -> str:
    """登録を今の設置にそろえる。変えたら、動いているランタイムに反映する操作の名前を返す。"""
    if not registered():
        return ""
    RUNTIME.register()
    return "stop と start"


def halted() -> bool:
    return STOPPED.exists()


def launch() -> None:
    STOPPED.unlink(missing_ok=True)
    WAKE.touch()  # 異常終了の後の待ちに入っていれば、すぐに始め直させる
    RUNTIME.launch()


def halt() -> None:
    """次のログオンでも始まらないように印を付ける。動いていれば、常駐の入口が実行中のコマンドごと止める。"""
    STOPPED.touch()
    wait(lambda: not instance(), 60)
