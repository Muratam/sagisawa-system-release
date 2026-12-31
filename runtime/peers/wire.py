"""WebSocket（RFC 6455）の、両端で使う分だけの実装。

電文は分割しないバイナリの枠 1 つに載せる。拡張・圧縮・分割は使わず、届いたら断る。
"""
import asyncio
import re
import secrets
from base64 import b64decode, b64encode
from contextlib import suppress
from hashlib import sha1

from .auth import Refused

MAX = 1048576  # 1 通の上限（バイト）
IDLE = 50  # 何も届かないか、書き込みが進まなければ切る秒数
_FINISH = 5  # 切る前に、相手が最後の電文を読むのを待つ秒数
_BUFFER = 4 * MAX  # 相手が読まないまま、書き込みを待たせてよい量
_BINARY, _CLOSE, _PING, _PONG = 2, 8, 9, 10


def _mask(data: bytes, mask: bytes) -> bytes:
    size = len(data)
    pattern = (mask * (size // 4 + 1))[:size]
    return (int.from_bytes(data) ^ int.from_bytes(pattern)).to_bytes(size)


def _accept(key: str) -> str:
    return b64encode(sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()


class Declined(Refused):
    """相手の入口が、WebSocket を始めなかった。"""

    def __init__(self, code: int) -> None:
        super().__init__(f"相手の入口が接続を断りました（HTTP {code or '不明'}）")
        self.code = code


class Socket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, client: bool) -> None:
        self._reader = reader
        self._writer = writer
        self._client = client

    def _write(self, opcode: int, data: bytes) -> None:
        if self._writer.transport.get_write_buffer_size() > _BUFFER:
            raise Refused("相手が電文を読み取りません")
        size, masked = len(data), 0x80 if self._client else 0
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([masked | size])
        elif size < 65536:
            head += bytes([masked | 126]) + size.to_bytes(2)
        else:
            head += bytes([masked | 127]) + size.to_bytes(8)
        if self._client:
            mask = secrets.token_bytes(4)
            head, data = head + mask, _mask(data, mask)
        self._writer.write(head + data)

    def send(self, data: bytes) -> None:
        """待たずに積む。大きな電文の後は drain を待つ。"""
        self._write(_BINARY, data)

    def ping(self) -> None:
        self._write(_PING, b"")

    async def drain(self) -> None:
        async with asyncio.timeout(IDLE):
            await self._writer.drain()

    async def _frame(self, limit: int) -> tuple[int, bytes]:
        first, second = await self._reader.readexactly(2)
        opcode, size = first & 15, second & 127
        if first & 0xF0 != 0x80 or opcode not in (_BINARY, _CLOSE, _PING, _PONG) or bool(second & 0x80) == self._client:
            raise Refused("電文の形が違います")
        if size > 125 and opcode != _BINARY:
            raise Refused("電文の形が違います")
        if size > 125:
            size = int.from_bytes(await self._reader.readexactly(2 if size == 126 else 8))
        if size > limit:
            raise Refused("電文が大きすぎます")
        mask = b"" if self._client else await self._reader.readexactly(4)
        data = await self._reader.readexactly(size)
        return opcode, _mask(data, mask) if mask else data

    async def receive(self, limit: int = MAX) -> bytes:
        """次の電文。ping にはここで答える。切れたら EOFError か OSError。"""
        while True:
            async with asyncio.timeout(IDLE):
                opcode, data = await self._frame(limit)
            if opcode == _BINARY:
                return data
            if opcode == _PING:
                self._write(_PONG, data)  # 読む側では drain を待たない。双方が待つと進まなくなる。
            elif opcode == _CLOSE:
                raise EOFError

    async def finish(self) -> None:
        """最後の電文が届くように、相手が切るのを待つ。待つ間に届いたものは捨てる。"""
        with suppress(OSError):
            async with asyncio.timeout(_FINISH):
                while await self._reader.read(65536):
                    pass

    def abort(self) -> None:
        self._writer.transport.abort()


async def _head(reader: asyncio.StreamReader) -> tuple[str, dict[str, str]]:
    try:
        first, *lines = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")[:-2]
    except asyncio.LimitOverrunError:
        raise Refused("HTTP の見出しが長すぎます") from None
    pairs = [line.partition(":") for line in lines]
    return first, {name.strip().lower(): value.strip() for name, _, value in pairs}


async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Socket:
    """待つ側。ブラウザーは必ず Origin を付けるので、ページからの接続はここで断る。"""
    first, headers = await _head(reader)
    key = headers.get("sec-websocket-key", "")
    try:
        valid = len(b64decode(key, validate=True)) == 16
    except ValueError:
        valid = False
    if (not re.fullmatch(r"GET /\S* HTTP/1\.1", first) or headers.get("upgrade", "").lower() != "websocket"
            or headers.get("sec-websocket-version") != "13" or "origin" in headers or not valid):
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        raise Refused("WebSocket の接続ではありません")
    writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {_accept(key)}\r\n\r\n").encode())
    return Socket(reader, writer, client=False)


def opening(key: str) -> tuple[str, ...]:
    """WebSocket を始める要求の見出し。"""
    return "Upgrade: websocket", "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"


def new_key() -> str:
    return b64encode(secrets.token_bytes(16)).decode()


async def request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, host: str, path: str, *headers: str,
) -> tuple[int, dict[str, str]]:
    """GET を送り、応答の番号（読めなければ 0）と見出しを返す。転送はたどらない。"""
    writer.write("\r\n".join((f"GET {path} HTTP/1.1", f"Host: {host}", *headers, "", "")).encode())
    first, answered = await _head(reader)
    found = re.fullmatch(r"HTTP/1\.1 ([0-9]{3})(?: .*)?", first)
    return int(found[1]) if found else 0, answered


async def connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, host: str, path: str) -> Socket:
    """つなぐ側。"""
    key = new_key()
    code, headers = await request(reader, writer, host, path, *opening(key))
    if code != 101:
        raise Declined(code)
    if headers.get("sec-websocket-accept") != _accept(key):
        raise Refused("相手の入口の応答が違います")
    return Socket(reader, writer, client=True)
