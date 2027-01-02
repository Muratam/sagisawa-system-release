"""ローカル API に要求を 1 つ送る。Windows では platform/bin/runtime_api.ps1 が main を呼ぶ。Linux と macOS では platform/bin/runtime_api が curl で同じ処理をする。"""
import os
import socket
import sys
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from string import punctuation
from urllib.parse import quote

from . import platform

ADDRESS = "SAGISAWA_SYSTEM_API"  # ランタイムが、会話のコマンドにだけ渡す環境変数。ソケットの場所
INSTANCE_HEADER = "X-Sagisawa-Instance"  # 起動識別子を添えるヘッダー
_TIMEOUT = 60  # 要求は 1 つずつ処理され、会話の起動を待つことがある。
_LONG = "/files/copy?"  # 何分もかかり得るので、上の秒数で切らない。止まったものは、ランタイムが切る。


class NotRunning(OSError):
    def __init__(self) -> None:
        super().__init__("ランタイムは起動していません")


class _Connection(HTTPConnection):
    sock: socket.socket

    def __init__(self, address: Path) -> None:
        super().__init__("sf")
        self._address = address

    def connect(self) -> None:
        self.sock = platform.connect(self._address, _TIMEOUT)


def call(address: Path, method: str, path: str, body: bytes = b"") -> tuple[int, bytes]:
    """状態コードと応答の本文。path は /api/v1 を省ける。つながらないか、応答を読めなければ OSError。"""
    connection = _Connection(address)
    try:
        path = quote(path, safe=punctuation)  # 日本語などをそのまま渡すと、http.client が断る。
        path = path if path.startswith("/api/") else f"/api/v1{path}"
        connection.request(method, path, body or None, {"Content-Type": "application/json"})
        if path.startswith(f"/api/v1{_LONG}"):
            connection.sock.settimeout(None)
        response = connection.getresponse()
        return response.status, response.read()
    except (FileNotFoundError, ConnectionRefusedError):
        raise NotRunning from None
    except HTTPException:
        raise OSError("応答を読めません。処理されたかは分かりません") from None
    finally:
        connection.close()


def main(args: list[str]) -> int:
    method = args.pop(0) if args and args[0] in ("GET", "POST", "PUT") else "GET"
    if len(args) != 1 or not args[0].startswith("/"):
        print("runtime_api [GET|POST|PUT] /PATH  省略時は GET。POST・PUT の本文は標準入力から JSON で渡します。? や & を含むパスは引用符で囲んでください。", file=sys.stderr)
        return 2
    try:
        code, answer = call(Path(os.environ[ADDRESS]), method, f"/api/v1{args[0]}",
                            b"" if method == "GET" else sys.stdin.buffer.read().strip())
    except OSError as error:
        code, answer = 0, f"runtime_api: {error}".encode()
    good = 200 <= code < 300
    (sys.stdout if good else sys.stderr).buffer.write(answer + b"\n")
    return 0 if good else 22 if code else 1
