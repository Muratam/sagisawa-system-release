"""端末から表の統括とチャットする。runtime/main.py からソケットの場所だけを受け取る。"""
import sys
from importlib.util import find_spec
from pathlib import Path

from .. import tools


def run(address: Path) -> int:
    if not all(find_spec(name) for name in ("prompt_toolkit", "rich", "markdown_it")):
        raise OSError(f"端末での会話に必要なパッケージを読み込めません。{tools.GUIDE}")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("鷺沢システム: cui は端末で実行してください", file=sys.stderr)
        return 1
    from .client import Client
    from .screen import chat

    return chat(Client(address))
