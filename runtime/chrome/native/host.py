"""Chrome が起動する Native Messaging Host。標準入出力とランタイムのソケットの間で、電文を解釈せずにそのまま流す。

どちらかが切れたら終わる。つなぎ直すのは拡張で、Chrome がこれを起動し直す。
最初の電文が {"web": 1} のときだけは、ランタイムにつながず、Web UI のポートをここから答える。ランタイムが止まっていても、拡張の画面（popup.js）から Web UI を開けるようにするため。
"""
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from struct import Struct
from threading import Thread
from time import sleep
from typing import NoReturn

sys.path[0] = str(Path(__file__).resolve().parents[3])
from runtime import platform
from runtime.config import HERE
from runtime.web.state import serving

SIZE = Struct("=I")  # 電文の前に付く長さ
STDIN = open(0, "rb")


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


def _first() -> bytes:
    """拡張が最初に送る 1 通。何も送らずに閉じたら空。"""
    size = STDIN.read(SIZE.size)
    return size + STDIN.read(SIZE.unpack(size)[0]) if size else b""


def _watch() -> NoReturn:
    """Web UI のポートを、変わるたびに {"port"} で知らせる。配信していなければ 0。拡張の画面が閉じるまで続ける。"""
    Thread(target=_carry, args=(STDIN.read1, lambda _: None), daemon=True).start()
    told = None
    while True:
        if (port := serving()) != told:
            told = port
            data = json.dumps({"port": port}).encode()
            _show(SIZE.pack(len(data)) + data)
        sleep(1)


def main() -> int:
    """ランタイムにつながらなければ 1。"""
    first = _first()
    if first and json.loads(first[SIZE.size:]) == {"web": 1}:
        _watch()
    try:
        connection = platform.connect(HERE.chrome, 5)
    except OSError:
        return 1
    connection.settimeout(None)
    connection.sendall(first)
    Thread(target=_carry, args=(connection.recv, _show), daemon=True).start()
    _carry(STDIN.read1, connection.sendall)


if __name__ == "__main__":
    sys.exit(main())
