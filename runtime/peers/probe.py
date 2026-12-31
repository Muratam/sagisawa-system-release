"""接続の入口を、つなぐ側と同じ道で開いて調べる。鍵は使わず、何も変えない。

知らない相手として名乗るので、待つ側の接続の状態には残らない。
"""
import asyncio
from collections.abc import Awaitable, Callable

from . import wire
from .auth import VERSION, Refused
from .link import GREET, SMALL, VERSIONS, decode, dial, encode, explain
from .settings import Peer

_HINTS = {
    101: "断らずにつなぎました。入口が Origin を落とさずに渡しているかを確かめてください",
    404: "URL のパスと、入口の設定を確かめてください",
    429: "入口の数の上限です。少し待ってからやり直してください",
    **dict.fromkeys((502, 503, 504), "待つ側のランタイムが待ち受けていません。[link] と再起動を確かめてください"),
}


def _answer(code: int) -> str:
    return f"HTTP {code}" + (f"。{_HINTS[code]}" if code in _HINTS else "")


async def _refuses(peer: Peer, *headers: str) -> str:
    """断られれば空。断る番号は、前に置いた入口によって違う。応答せずに切ってもよい。"""
    reader, writer = await dial(peer)
    try:
        async with asyncio.timeout(GREET):
            code, _ = await wire.request(reader, writer, peer.host, peer.path, *headers)
    except (EOFError, ConnectionError):
        return ""
    finally:
        writer.transport.abort()
    return "" if 400 <= code < 500 and code != 429 else _answer(code)


async def _stranger(peer: Peer) -> str:
    """使い捨ての乱数を受け取り、鍵のない相手として答えて、切られれば空。ランタイムまで届いた証拠になる。"""
    reader, writer = await dial(peer)
    try:
        async with asyncio.timeout(GREET):
            socket = await wire.connect(reader, writer, peer.host, peer.path)
            first = decode(await socket.receive(SMALL))
        if "challenge" not in first:
            return "鷺沢システムの応答ではありません"
        if first.get("version") != VERSION:
            return VERSIONS
        nothing = "0" * 64
        socket.send(encode({"version": VERSION, "from": "?", "to": "?", "nonce": nothing, "proof": nothing}))  # 設定に書けない名前
        try:
            async with asyncio.timeout(GREET):
                await socket.receive(SMALL)
        except (EOFError, ConnectionError):
            return ""
        return "鍵がないのに応答しました"
    except wire.Declined as error:
        return _answer(error.code)
    finally:
        writer.transport.abort()


async def _examine(peer: Peer, show: Callable[[str, str], None]) -> None:
    async def told(work: Awaitable[str]) -> str:
        try:
            return await work
        except (Refused, EOFError, OSError) as error:
            return explain(error)

    show("普通の要求を断る", await told(_refuses(peer, "Connection: close")))
    show("ブラウザーのページからの接続を断る",
         await told(_refuses(peer, *wire.opening(wire.new_key()), "Origin: https://example.com")))
    show("ランタイムまで届き、鍵のない相手を断る", await told(_stranger(peer)))


def examine(peer: Peer, show: Callable[[str, str], None]) -> None:
    """show には、項目と、だめならその様子を渡す。"""
    asyncio.run(_examine(peer, show))
