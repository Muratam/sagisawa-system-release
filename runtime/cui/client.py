"""api.sock への要求。受け付けられなかったことが確かな失敗と、成否が分からない失敗を分ける。"""
import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any

from runtime import platform

_BASE = "/api/v1"
_TIMEOUT = 15  # 要求は 1 つずつ処理されるため、ほかの処理を待つことがある。
_SILENCE = 15  # イベントがなくても 2 秒ごとに何か届く。

Json = dict[str, Any]


class Offline(OSError):
    """つながらず、要求を渡していない。"""


class Lost(OSError):
    """要求を渡した後に応答を読めず、処理されたか分からない。"""


class Refused(Exception):
    """ランタイムが要求を断った。何も変わっていない。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class Client:
    def __init__(self, address: Path) -> None:
        self._address = address

    async def _open(self, method: str, path: str, data: bytes, instance: str) -> tuple[
            asyncio.StreamReader, asyncio.StreamWriter, int, int]:
        """応答の本文の手前まで読み、状態コードと本文の長さを添えて返す。"""
        try:
            reader, writer = await asyncio.open_connection(sock=platform.connect(self._address, _TIMEOUT))
        except OSError as error:
            raise Offline("ランタイムにつながりません") from error
        try:
            head = f"{method} {_BASE}{path} HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
            if instance:
                head += f"X-Sagisawa-Instance: {instance}\r\n"
            writer.write(head.encode() + b"\r\n" + data)
            await writer.drain()
            code = int((await reader.readline()).split()[1])
            length = 0
            while line := (await reader.readline()).strip():
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    length = int(value)
            return reader, writer, code, length
        except (OSError, ValueError, IndexError) as error:
            writer.close()
            raise Lost("応答を読めません") from error
        except BaseException:
            writer.close()
            raise

    async def _request(self, method: str, path: str, body: Json | None, instance: str) -> Any:
        data = b"" if body is None else json.dumps(body).encode()
        reader, writer, code, length = await self._open(method, path, data, instance)
        try:
            result = json.loads(await reader.readexactly(length))
        except (OSError, EOFError, ValueError) as error:
            raise Lost("応答を読めません") from error
        finally:
            writer.close()
        if 400 <= code < 500:
            raise Refused(code, str(result.get("error", code)))
        if code >= 500:
            raise Lost(f"ランタイムの処理が失敗しました（{code}）")
        return result

    async def request(self, method: str, path: str, body: Json | None = None, *, instance: str = "") -> Any:
        """instance を渡すと、そのとき動いていたランタイムだけが受け付ける。"""
        try:
            async with asyncio.timeout(_TIMEOUT):
                return await self._request(method, path, body, instance)
        except TimeoutError as error:
            raise Lost("応答がありません") from error

    async def get(self, path: str) -> Any:
        return await self.request("GET", path)

    async def _reaches(self, cursor: int) -> bool:
        """イベントの番号 cursor が、最後の番号以下か。"""
        try:
            async with asyncio.timeout(_TIMEOUT):
                reader, writer, code, length = await self._open("GET", f"/events/stream?after={cursor}", b"", "")
                with suppress(OSError, EOFError):
                    await reader.readexactly(length)  # 断る応答を読まずに切ると、ランタイムのログにエラーが残る。
        except TimeoutError as error:
            raise Lost("応答がありません") from error
        writer.close()
        return code == 200

    async def end(self) -> int:
        """最後のイベントの番号。全件を読む代わりに、範囲外の番号が断られることを使って探す。"""
        high = 1024
        while await self._reaches(high):
            high *= 2
        low = 0 if high == 1024 else high // 2
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if await self._reaches(middle) else (low, middle)
        return low

    async def events(self, cursor: int) -> AsyncIterator[Json]:
        """cursor より後のイベント。切れたら終わる。番号が範囲外なら Refused。"""
        async with asyncio.timeout(_TIMEOUT):
            reader, writer, code, length = await self._open("GET", f"/events/stream?after={cursor}", b"", "")
        try:
            if code != 200:
                with suppress(OSError, EOFError):
                    await reader.readexactly(length)
                raise Refused(code, "イベントを読めません")
            with suppress(OSError):  # 時間切れも含む。
                while line := await asyncio.wait_for(reader.readline(), _SILENCE):
                    if line.startswith(b"data: "):
                        yield json.loads(line[6:])
        finally:
            writer.close()
