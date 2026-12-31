"""agy が会話ごとに起動する標準入出力 MCP。"""
import os
import select
import socket
import sys
from pathlib import Path
from threading import Thread

if sys.platform == "win32":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # -I で起動するため、プロジェクトのルートを検索パスに追加する。
    from runtime import platform

    def relay(address: str) -> None:
        """Windows の select では標準入力を待てないため、送受信に別々のスレッドを使う。どちらかが終了したら中継を終了する。"""
        peer = platform.connect(Path(address), 10)
        peer.settimeout(None)

        def give() -> None:
            try:
                while data := os.read(0, 65536):
                    peer.sendall(data)
            finally:
                os._exit(0)

        Thread(target=give, daemon=True).start()
        try:
            while data := peer.recv(65536):
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
        finally:
            os._exit(0)
else:
    def relay(address: str) -> None:
        with socket.socket(socket.AF_UNIX) as peer:
            peer.connect(address)
            while True:
                for source in select.select([0, peer.fileno()], [], [])[0]:
                    data = os.read(source, 65536)
                    if not data:
                        return
                    if source == 0:
                        peer.sendall(data)
                    else:
                        sys.stdout.buffer.write(data)
                        sys.stdout.buffer.flush()


if __name__ == "__main__":
    relay(sys.argv[1])
