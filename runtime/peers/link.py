"""設定した相手との常時接続。専用の 1 本のスレッドの asyncio で動かし、操作ループを待たせない。

電文は種類（channel）ごとに別の受け手へ渡す。受け手はその種類でできることだけを持つ。supervisor は HTTP API の振り分けに渡らない。
ユーザーの操作（relay.py）と、会話のコマンドからの読み取り（remote.py）と、チャットとパートナーからの Chrome と computer_use の操作（drive.py）は、別の種類・別の受け手で、それぞれ許した経路だけを通す。
ユーザーの許可の答え（requests.py）は、待っている依頼を進めるだけで、発言や操作にはつながらない。
"""
import asyncio
import json
import secrets
import socket as sockets
import ssl
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from errno import errorcode
from random import uniform
from threading import Thread
from typing import Protocol

from . import wire
from .auth import VERSION, Refused, Talk, read_key
from .settings import Peer, Settings
from .wire import Socket

_PING = 20  # 何か送る間隔。相手と途中の入口（nginx など）に、つながっていることを示す。
GREET = 10  # 認証を終えるまでの秒数
_GUESTS = 32  # 認証を終えていない接続の数。超えたら古い方から切り、新しくつなぐ相手を締め出さない。
_RETRY = 60  # つなぎ直しの間隔の上限
SMALL = 1024  # 認証の電文の上限（バイト）

# 待つ側では、相手が止まっているだけのときにも出る理由
_SILENT, _CUT = "応答がありません", "接続が切れたか、断られました"
AWAY = _SILENT, _CUT
VERSIONS = "相手と通信の版が違います。両方の鷺沢システムを更新してください"

Frame = dict[str, object]


class Switches(Protocol):
    """相手ごとの on・off の記録。どのスレッドからも呼べる。"""

    def off(self, peer: str) -> bool:
        """こちらが off にしているか。"""

    def met(self, peer: str, connected: bool) -> None:
        """つながったとき（真）と切れたとき（偽）"""

    def told(self, peer: str, off: bool) -> None:
        """相手が off にしていると、相手から聞いたか。"""


class Channel(Protocol):
    """一つの種類の電文の出し入れ。接続のスレッドから呼ぶ。"""

    def next(self, peer: str, sent: set[object]) -> Frame | None:
        """この接続でまだ送っていない次の電文。sent には、送った印を加える。"""

    def receive(self, peer: str, frame: Frame) -> Frame | None:
        """届いた電文を保存し、相手に返す電文があれば返す。形が合わなくても、その電文だけを断って接続は続ける。"""


class Parted(Refused):
    """相手が、こちらとの接続を off にしている。"""


@dataclass
class State:
    connected: bool = False
    failure: str = ""  # 最後につながらなかったか、切れた理由。どちらかが off にしている間は空


@dataclass(frozen=True)
class _Live:
    """認証を終えた接続"""
    socket: Socket
    wake: asyncio.Event
    works: list[asyncio.Task[None]]


def encode(frame: Frame) -> bytes:
    """単独のサロゲートだけは JSON の \\uXXXX にする。"""
    return json.dumps(frame, ensure_ascii=False).encode(errors="backslashreplace")


def decode(data: bytes) -> Frame:
    try:
        frame = json.loads(data.decode())
    except (ValueError, RecursionError):
        raise Refused("電文を読めません") from None
    if not isinstance(frame, dict):
        raise Refused("電文の形が違います")
    return frame


def explain(error: BaseException) -> str:
    """状態に出す理由。相手の場所や、届いた内容は載せない。"""
    if isinstance(error, Refused) or isinstance(error, OSError) and error.errno is None and type(error) is OSError:
        return str(error)
    if isinstance(error, ssl.SSLCertVerificationError):
        return "相手の証明書を確かめられません"
    if isinstance(error, TimeoutError):
        return _SILENT
    if isinstance(error, sockets.gaierror):
        return "相手の名前を引けません"
    if isinstance(error, (EOFError, ConnectionError)):
        return _CUT
    if isinstance(error, OSError):
        return f"接続か鍵のファイルを使えません（{error.strerror}）"
    return f"内部の誤り（{type(error).__name__}）"


async def dial(peer: Peer) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    try:
        async with asyncio.timeout(GREET):
            return await asyncio.open_connection(
                peer.host, peer.port, ssl=ssl.create_default_context() if peer.tls else None)
    except OSError as error:
        if type(error) is OSError:  # 複数のアドレスで失敗すると、文にアドレスが並ぶ。
            raise Refused("相手につながりません") from None
        raise


class Link:
    def __init__(self, settings: Settings, channels: dict[str, Channel], switches: Switches) -> None:
        """channels は、先に書いた種類を先に送る。"""
        self.states = {name: State() for name in settings.peers}
        self.failure = ""  # 待ち受けられない理由
        self._settings = settings
        self._channels = channels
        self._switches = switches
        self._lives = dict[str, _Live]()
        self._turns = {name: asyncio.Event() for name in settings.peers}  # on・off が変わった。
        self._guests = list[asyncio.StreamWriter]()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = asyncio.Event()
        self._closed = False
        self._thread = Thread(target=lambda: asyncio.run(self._main()), name="peers", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closed = True
        self._call(self._stop.set)
        if self._thread.is_alive():
            self._thread.join(5)  # 名前を引いている途中なら、終わりを待たない。

    def wake(self, peer: str) -> None:
        """送るものができた。どのスレッドからも呼べる。"""
        if (live := self._lives.get(peer)) is not None:
            self._call(live.wake.set)

    def turn(self, peer: str) -> None:
        """on・off の記録が変わった。どのスレッドからも呼べる。"""
        def turned() -> None:
            self.states[peer].failure = ""
            self._turns[peer].set()
            if self._switches.off(peer) and (live := self._lives.get(peer)) is not None:
                for work in live.works:
                    work.cancel()  # 続きは _serve が、相手に伝えてから切る。

        self._call(turned)

    def _call(self, work: Callable[[], None]) -> None:
        if (loop := self._loop) is not None:
            with suppress(RuntimeError):  # 終わった後
                loop.call_soon_threadsafe(work)

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        tasks = [asyncio.create_task(self._dial(peer)) for peer in self._settings.peers.values() if peer.host]
        if self._settings.listen:
            tasks.append(asyncio.create_task(self._listen(*self._settings.listen)))
        if not self._closed:
            await self._stop.wait()
        # 残りの処理は asyncio.run が取り消して、終わるまで待つ。

    async def _listen(self, host: str, port: int) -> None:
        while True:
            try:
                server = await asyncio.start_server(self._answer, host, port)
            except OSError as error:
                self.failure = f"link.listen で待ち受けられません（{errorcode.get(error.errno or 0, '不明')}）"
                await asyncio.sleep(10)
                continue
            self.failure = ""
            try:
                await asyncio.Event().wait()
            finally:
                server.close()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """待つ側の一つの接続。"""
        peer: Peer | None = None

        def named(found: Peer) -> None:
            nonlocal peer
            peer = found

        try:
            if len(self._guests) >= _GUESTS:
                self._guests.pop(0).transport.abort()
            self._guests.append(writer)
            try:
                async with asyncio.timeout(GREET):
                    socket = await wire.accept(reader, writer)
                    key, talk = await self._check(socket, named)
            finally:
                if writer in self._guests:
                    self._guests.remove(writer)
            assert peer is not None
            await self._serve(peer, socket, key, talk, "server")
        except Exception as error:
            if peer is not None:  # 名乗った相手が分からない接続は、状態に残さない。
                self._fail(peer, error)
        finally:
            writer.transport.abort()

    async def _check(self, socket: Socket, named: Callable[[Peer], None]) -> tuple[bytes, Talk]:
        """つないできた相手を確かめてから、こちらの証明を返す。断る理由は相手に伝えない。"""
        challenge = secrets.token_hex(32)
        socket.send(encode({"version": VERSION, "challenge": challenge}))
        hello = decode(await socket.receive(SMALL))
        name, nonce = str(hello.get("from")), str(hello.get("nonce"))
        peer = self._settings.peers.get(name)
        if peer is None or peer.host:
            raise Refused("知らない相手です")
        named(peer)
        if hello.get("version") != VERSION:
            raise Refused(VERSIONS)
        if hello.keys() != {"version", "from", "to", "nonce", "proof"}:
            raise Refused("認証の電文の形が違います")
        if hello["to"] != self._settings.name:
            raise Refused("相手が別の名前のホストにつなごうとしました")
        key = read_key(peer.key)
        talk = Talk(key, name, self._settings.name, challenge, nonce)
        if not talk.verify("client", hello["proof"]):
            raise Refused("相手の鍵が違います")
        off = self._switches.off(name)
        socket.send(encode({"proof": talk.proof("off" if off else "server")}))
        if off:
            await socket.finish()
            raise Refused("こちらが off にしています")
        return key, talk

    async def _dial(self, peer: Peer) -> None:
        """つなぐ側。切れたら間隔をあけてつなぎ直す。on にしたら、間隔を待たない。"""
        loop, delay, turned = asyncio.get_running_loop(), 1.0, self._turns[peer.name]
        while True:
            turned.clear()
            if self._switches.off(peer.name):
                await turned.wait()
                delay = 1.0
                continue
            began = loop.time()
            try:
                await self._connect(peer)
            except Exception as error:
                self._fail(peer, error)
            if loop.time() - began >= _RETRY:
                delay = 1.0
            with suppress(TimeoutError):
                async with asyncio.timeout(delay * uniform(0.5, 1)):
                    await turned.wait()
            delay = min(delay * 2, _RETRY)

    async def _connect(self, peer: Peer) -> None:
        key = read_key(peer.key)
        reader, writer = await dial(peer)
        try:
            async with asyncio.timeout(GREET):
                socket = await wire.connect(reader, writer, peer.host, peer.path)
                talk = await self._greet(socket, peer, key)
            await self._serve(peer, socket, key, talk, "client")
        finally:
            writer.transport.abort()

    async def _greet(self, socket: Socket, peer: Peer, key: bytes) -> Talk:
        first = decode(await socket.receive(SMALL))
        if first.get("version") != VERSION:
            socket.send(encode({"version": VERSION, "from": self._settings.name}))  # 相手の状態にも理由を出す。
            with suppress(EOFError, OSError):
                await socket.receive(SMALL)  # 相手が読んで切るのを待つ。
            raise Refused(VERSIONS)
        talk = Talk(key, self._settings.name, peer.name, str(first.get("challenge")), secrets.token_hex(32))
        socket.send(encode({"version": VERSION, "from": self._settings.name, "to": peer.name, "nonce": talk.nonce,
                            "proof": talk.proof("client")}))
        try:
            answer = decode(await socket.receive(SMALL))
        except (EOFError, ConnectionError):
            raise Refused("相手が認証を断りました。両方の名前と鍵を確かめてください") from None
        if talk.verify("off", answer.get("proof")):
            raise Parted
        if not talk.verify("server", answer.get("proof")):
            raise Refused("相手の鍵が違います")
        return talk

    def _fail(self, peer: Peer, error: BaseException) -> None:
        state = self.states[peer.name]
        if state.connected or self._switches.off(peer.name):  # つながっている間に来た、別の接続の失敗では変えない。
            return
        parted = isinstance(error, Parted)
        state.failure = "" if parted else explain(error)
        self._switches.told(peer.name, parted)

    async def _serve(self, peer: Peer, socket: Socket, key: bytes, talk: Talk, side: str) -> None:
        """認証を終えた接続。切れるまで戻らない。"""
        name, state = peer.name, self.states[peer.name]
        if self._switches.off(name):  # 認証の間に off にした。
            return await self._part(socket, talk, side)
        # 相手だけが切断に気付いてつなぎ直した場合があるため、新しい方を残す。
        if (old := self._lives.get(name)) is not None:
            old.socket.abort()
        wake = asyncio.Event()
        works = [asyncio.create_task(self._send(peer, socket, key, talk, side, wake)),
                 asyncio.create_task(self._receive(name, socket, talk, side))]
        self._lives[name] = live = _Live(socket, wake, works)
        state.connected, state.failure = True, ""
        self._switches.met(name, True)
        try:
            done, _ = await asyncio.wait(works, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for work in works:
                work.cancel()
            await asyncio.gather(*works, return_exceptions=True)
            if self._lives.get(name) is live:
                del self._lives[name]
                state.connected = False
                self._switches.met(name, False)
        if self._switches.off(name):
            return await self._part(socket, talk, side)
        for work in done:
            if not work.cancelled():
                work.result()

    async def _part(self, socket: Socket, talk: Talk, side: str) -> None:
        """off にした。相手が通信の障害と見分けられるように、伝えてから切る。"""
        socket.send(talk.seal(side, encode({"channel": "link", "type": "off"})))
        await socket.finish()

    async def _send(self, peer: Peer, socket: Socket, key: bytes, talk: Talk, side: str, wake: asyncio.Event) -> None:
        loop, sent = asyncio.get_running_loop(), {channel: set[object]() for channel in self._channels}
        due = loop.time() + _PING
        while True:
            wake.clear()
            # 1 通ごとに先頭の種類から見直し、大きな中継の途中でも、統括の依頼を待たせない。
            busy = False
            for channel, office in self._channels.items():
                if (frame := office.next(peer.name, sent[channel])) is not None:
                    socket.send(talk.seal(side, encode({"channel": channel, **frame})))
                    await socket.drain()
                    busy = True
                    break
            if loop.time() >= due:
                if read_key(peer.key) != key:
                    raise Refused("鍵が替わりました")
                socket.ping()
                await socket.drain()
                due = loop.time() + _PING
            if busy:
                continue
            with suppress(TimeoutError):
                async with asyncio.timeout_at(due):
                    await wake.wait()

    async def _receive(self, name: str, socket: Socket, talk: Talk, side: str) -> None:
        other = "client" if side == "server" else "server"
        while True:
            frame = decode(talk.open(other, await socket.receive()))
            channel = frame.pop("channel", None)
            if channel == "link" and frame == {"type": "off"}:
                raise Parted
            office = self._channels.get(channel) if isinstance(channel, str) else None
            if office is None:
                raise Refused("電文の種類が違います")
            if (answer := office.receive(name, frame)) is not None:
                socket.send(talk.seal(side, encode({"channel": channel, **answer})))
