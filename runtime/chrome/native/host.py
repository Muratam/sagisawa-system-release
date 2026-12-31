"""Chrome が起動する Native Messaging Host。標準入出力とランタイムのソケットの間で、電文を解釈せずにそのまま流す。

どちらかが切れたら終わる。つなぎ直すのは拡張で、Chrome がこれを起動し直す。
"""
import os
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Thread
from typing import NoReturn

sys.path[0] = str(Path(__file__).resolve().parents[3])
from runtime import platform
from runtime.config import HERE


def _carry(read: Callable[[int], bytes], write: Callable[[bytes], object]) -> NoReturn:
    try:
        while data := read(65536):
            write(data)
    except OSError:
        pass  # 相手が先に終わった。
    os._exit(0)  # もう一方の向きは読み取りを待っていて、止める方法が OS で違う。


def _show(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def main() -> int:
    """ランタイムにつながらなければ 1。"""
    try:
        connection = platform.connect(HERE.chrome, 5)
    except OSError:
        return 1
    connection.settimeout(None)
    Thread(target=_carry, args=(connection.recv, _show), daemon=True).start()
    _carry(lambda size: os.read(0, size), connection.sendall)


if __name__ == "__main__":
    sys.exit(main())
