"""computer_use の操作プログラムの組み立て。"""
from runtime import platform

from . import env
from .common import Fail

TEXTS = {
    "help": "Windows のアプリを操作するためのプログラムを管理する",
    "help_build": "必要な .NET SDK を env/ に用意し、操作プログラムを組み立てる。次のランタイム起動時に反映する",
    "unsupported": "computer_use は Windows 専用です",
    "built": "{names} を更新しました。ランタイムを再起動すると反映されます",
    "fresh": "操作プログラムは最新です。更新は不要です",
}


def build() -> int:
    """常駐の登録にも、動いているランタイムにも触れないので、会話からも使える。"""
    if not platform.COMPUTER_USE:
        raise Fail(TEXTS["unsupported"])
    env.examine()
    changed = env.develop()
    print(TEXTS["built"].format(names="・".join(changed)) if changed else TEXTS["fresh"])
    return 0
