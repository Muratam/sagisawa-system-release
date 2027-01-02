"""操作プログラム（runtime/platform/windows/computer_use/）の起動と、通信。

起動のたびにソケットで待ち受け、起動したプログラムだけとつなぐ。終わるか固まれば、起動し直す。
電文は 1 行の JSON。
つないだとき: プログラムへ {"name": このホストの名前, "choice": ユーザーが最後に選んだ状態, "permits": ユーザーが決めたアプリの許可か null, "stopped": ユーザーが止めた配信とソースの番号, "starts": 起動した回数, "limit": プログラムから送れる 1 通の上限, "peers": 操作を受け付ける別のホスト}
要求: プログラムへ {"id", "operation", "arguments"}。ユーザーに尋ねるときの番号（runtime/requests.py）は、arguments の request で渡す。応答は {"id", "result"} か {"id", "error", "more", "state"}。state は、断った操作の状況（Refused.cs の Outcome）
配信（runtime/streaming/）: プログラムへ {"stream": {"from": 管理するホスト。手元なら空, "want"}}、プログラムから {"stream": {"from", "have"}}。want は変わるたびと一定の間隔で、have は want を受けるたびと変わるたびに届く。ユーザーが接続していなくても送る。
　ユーザーが配信を止めたとき: プログラムから {"stopped": 止めた番号の全部}。保存し、次の起動で渡す。管理するホストとつながっていなくても、起動し直した後に始めさせないため。
ユーザーがトレイか画面で選んだとき: プログラムから {"choice": "connected"・"off"（停止）}。止めたときも、途中の要求にはプログラムが、どこまで済んだかを答える。
ユーザーの画面からの管理（runtime/pc/）: プログラムへ {"id", "manage": 名前, "arguments"}、応答は要求と同じ形。プログラムから {"state"}（起動の直後と、変わるたびに全部）。
　ユーザーが接続していなくても送る。プログラムは manage を管理の表だけ、operation を操作の表だけから引くので、会話の要求から管理の処理は呼べない。
ユーザーの許可か、尋ねていることが変わったとき: プログラムから {"permits", "asks": [{"request", "owner", "result"}]}。permits は中身を読まずに保存し、次の起動で渡す。
asks は番号のある依頼の全部で、起動の直後にも届く。尋ねた分は、その要求の応答より先に届く。
"""
import json
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future
from contextlib import closing, suppress
from pathlib import Path
from select import select
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any

from runtime import platform

from .texts import AGAIN, BROKEN, EXITED, SILENT, UNREACHED

_CHOICES = "off", "connected"
_MAX = 32 * 1024 * 1024  # プログラムから届く 1 通の上限。画像を base64 で運べる大きさにする。
_SEND = 5  # 書き込みを待つ秒数
_MANAGE = 20  # 管理の要求の応答を待つ秒数。Child Session の起動の確認や、窓の一覧にかかる時間より長くする。過ぎても、会話の操作と違い、プログラムは終わらせない。
_START = 30  # 起動してからつながるまでを待つ秒数
_EVERY, _ALIVE = 5, 10  # 固まっていないかを尋ねる間隔と、返事を待つ秒数
_PAUSES = 1, 5, 30, 120  # 続けて異常終了したときに、起動し直すまで待つ秒数。最後の値を繰り返す。
_STEADY = 300  # これだけ動き続けたら、待つ秒数を最初に戻す。


class Cut(Exception):
    """応答がない。sent が偽なら送っていない。真なら、送った後に切れたため、結果は不明。"""

    def __init__(self, state: str, *, sent: bool) -> None:
        super().__init__(state)
        self.state = state
        self.sent = sent


def _lines(connection: socket.socket) -> Iterator[bytes]:
    data = bytearray()
    while True:
        try:
            part = connection.recv(65536)
        except TimeoutError:
            continue  # 時間を限るのは書き込みだけ。
        if not part:
            return
        *ends, left = part.split(b"\n")
        for end in ends:
            yield bytes(data + end)
            data.clear()
        data += left
        if len(data) > _MAX:
            raise ValueError


class Connection:
    def __init__(self, name: str, peers: list[str], saved: Mapping[str, Any], save: Callable[[str, object], None],
                 read: Callable[[dict[str, Any]], dict[str, Any]], report: Callable[[Sequence[Mapping[str, Any]]], None]) -> None:
        """peers は、操作を受け付ける別のホスト。saved は、前に save に渡した項目と値。read は、届いた state を画面に渡す形に直す処理。report には asks を渡す。"""
        self._peers, self._read_state = peers, read
        self._shown: dict[str, Any] | None = None  # プログラムが最後に知らせた今の姿（read が直したもの）。動いていなければ None
        self._name, self._permits, self._stopped, self._save = name, saved.get("permits"), saved.get("stopped", []), save
        self._starts = saved.get("starts", 0)
        self._choice = "connected" if saved.get("choice") == "connected" else "off"  # 前の版で残した緊急停止（stopped）も、停止のままにする。
        self._report = report
        self.streamed: Callable[[dict[str, Any] | None], None] = lambda _: None  # 配信の電文を渡す。プログラムを使えるかが変わったら None
        self._owners: Callable[[], dict[str, list[str]]] = dict
        self._lock, self._sending = Lock(), Lock()
        self._closing, self._ended = Event(), Event()  # ランタイムが終わる。今のプログラムとの接続が終わった。
        self._stage = "starting"  # 使える状態になる前か、異常。空なら choice が状態になる。
        self._process: subprocess.Popen[bytes] | None = None
        self._socket: socket.socket | None = None
        self._thread: Thread | None = None
        self._count = 0
        self._waiting = dict[int, Future[dict[str, Any]]]()

    def start(self, address: Path, program: Path | None, owners: Callable[[], dict[str, list[str]]]) -> None:
        """ランタイムの排他ロックを取った後に呼ぶ。待たずに戻る。program がなければ動かさず、ユーザーの選択だけを受け付ける。owners は会話の一覧で、プログラムは、present にない会話の担当を外し、known にない会話の確認待ちを消す。"""
        self._owners = owners
        if program is None:
            with self._lock:
                self._stage = "unavailable"
            return
        self._thread = Thread(target=self._run, args=(address, program), daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._closing.set()
        self._ended.set()
        if self._thread is not None:
            self._thread.join()

    @property
    def state(self) -> str:
        with self._lock:
            return self._now()

    def _now(self) -> str:
        """今の状態。プログラムが異常でも、ユーザーが止めたことを先に伝える。ロックを取ってから呼ぶ。"""
        return self._choice if self._choice == "off" else self._stage or self._choice

    @property
    def stage(self) -> str:
        """プログラムが動いていれば空。ユーザーが接続しているかは問わない。"""
        with self._lock:
            return self._stage

    @property
    def shown(self) -> dict[str, Any] | None:
        with self._lock:
            return None if self._stage else self._shown

    def manage(self, name: str, arguments: Mapping[str, object]) -> dict[str, Any]:
        """管理の要求の応答を待つ。ユーザーが接続していなくても送る。つながっていないか切れたら Cut、時間内に届かなければ TimeoutError"""
        return self._ask({"manage": name, "arguments": arguments}, _MANAGE, always=True)

    def request(self, operation: str, arguments: Mapping[str, object], seconds: float) -> dict[str, Any]:
        """配信の履歴の要求の応答を待つ。ユーザーが接続していなくても送る。断り方は manage と同じで、時間がかかっても、プログラムは終わらせない。"""
        return self._ask({"operation": operation, "arguments": arguments}, seconds, always=True)

    def choose(self, choice: str) -> dict[str, Any]:
        """ユーザーの画面での選択。プログラムが動いていなければ、次の起動で使う状態として残す。返すのは応答の電文。

        止める向きは、プログラムに伝える前からここで効かせる。つなぐ向きは、プログラムが受け入れて知らせるまで効かない。
        """
        with self._lock:
            live = self._socket is not None
            kept = not live or choice == "off"
            if kept:
                self._keep(choice)
        if not live:
            return {"result": {}}
        try:
            return self.manage("choose", {"choice": choice})
        except (Cut, TimeoutError):
            if not kept:
                raise
            return {"result": {}}  # もう止めてある。起動し直したプログラムには、初めの電文で伝わる。

    def tell(self, message: Mapping[str, object]) -> None:
        """応答のない電文を送る。動いていなければ送らない。"""
        with self._lock:
            connection = self._socket
        if connection is not None:
            self._send(connection, message)

    def ask(self, operation: str, arguments: Mapping[str, object], seconds: float, *, always: bool = False) -> dict[str, Any]:
        """応答を待つ。always なら、ユーザーが接続していなくても送る。

        応答がなければ Cut。時間内に届かなければ TimeoutError で、結果は不明。後から動かないように、プログラムを終わらせる。
        """
        process = self._process
        try:
            return self._ask({"operation": operation, "arguments": arguments}, seconds, always=always)
        except TimeoutError:
            if process is not None:
                platform.kill(process.pid)
            raise

    def _ask(self, message: Mapping[str, object], seconds: float, *, always: bool) -> dict[str, Any]:
        reply = Future[dict[str, Any]]()
        with self._lock:
            connection = self._socket
            if connection is None or not always and self._now() != "connected":
                raise Cut(self._now(), sent=False)
            self._count += 1
            number = self._count
            self._waiting[number] = reply
        try:
            self._send(connection, {"id": number, **message})
            return reply.result(seconds)
        finally:
            with self._lock:
                self._waiting.pop(number, None)

    def _send(self, connection: socket.socket, message: Mapping[str, object]) -> None:
        with self._sending:
            try:
                connection.sendall(json.dumps(message).encode() + b"\n")
            except OSError:
                platform.hang_up(connection)  # 途中まで書いた電文の続きは送れない。切れたことは、読む側が伝える。

    # --- プログラムを動かすスレッド ---

    def _run(self, address: Path, program: Path) -> None:
        failures = 0
        while not self._closing.is_set():
            began = monotonic()
            with self._lock:
                self._stage = "starting"
            try:
                why = self._serve(address, program)
            except OSError as error:
                why = BROKEN.format(error=error)
            if self._closing.is_set():
                return
            if monotonic() - began > _STEADY:
                failures = 0
            pause = _PAUSES[min(failures, len(_PAUSES) - 1)]
            failures += 1
            with self._lock:
                self._stage = "failed"
            print(AGAIN.format(why=why, pause=pause), file=sys.stderr, flush=True)
            self._closing.wait(pause)

    def _serve(self, address: Path, program: Path) -> str:
        """1 回の起動から終わりまで。終わった理由を返す。"""
        platform.clear(address)
        with closing(platform.listen(address)) as server:
            platform.protect(address)
            process = platform.spawn([str(program), "tray", str(address)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=2)  # 異常終了の理由は、ランタイムのログに出る。
            connection = None
            try:
                connection = self._accept(server, process)
            finally:
                platform.clear(address)
                if connection is None:
                    platform.stop_group(process)
        if connection is None:
            return UNREACHED
        connection.settimeout(_SEND)
        self._ended.clear()
        self._starts += 1
        self._save("starts", self._starts)
        with self._lock:
            self._socket, self._process = connection, process
            # 初めの電文は、ロックの中で送る。ほかのスレッドの電文や、変わった choice に追い越させない。
            self._send(connection, {"name": self._name, "choice": self._choice, "permits": self._permits, "stopped": self._stopped, "starts": self._starts, "limit": _MAX, "peers": self._peers})
        reader = Thread(target=self._read, args=(connection,), daemon=True)
        reader.start()
        try:
            wait = 0
            while not self._closing.is_set() and not self._ended.wait(wait):
                with suppress(Cut):  # 切れたなら _ended で抜ける。
                    self.ask("ping", self._owners(), _ALIVE, always=True)
                    with self._lock:
                        ready = self._socket is not None and self._stage != ""
                        if ready:
                            self._stage = ""
                    if ready:
                        self.streamed(None)
                wait = _EVERY
        except TimeoutError:
            return SILENT
        finally:
            platform.stop_group(process, lambda: platform.hang_up(connection))
            reader.join()
            connection.close()
        return EXITED.format(code=process.returncode)

    def _accept(self, server: socket.socket, process: subprocess.Popen[bytes]) -> socket.socket | None:
        """起動したプログラムからの接続。ほかからの接続は断る。"""
        due = monotonic() + _START
        while not self._closing.is_set() and process.poll() is None and monotonic() < due:
            if not select([server], [], [], 0.1)[0]:
                continue
            with suppress(OSError):  # 接続元を確かめられず断った。
                connection = server.accept()[0]
                try:
                    if platform.owner(platform.peer(connection), {0: process}) == 0:
                        return connection
                except PermissionError:
                    pass
                connection.close()
        return None

    # --- 読むスレッド ---

    def _read(self, connection: socket.socket) -> None:
        with suppress(OSError, ValueError, LookupError, TypeError, AttributeError):
            for line in _lines(connection):
                message = json.loads(line)
                if "stream" in message:
                    self.streamed(message["stream"])
                    continue
                if "choice" in message:
                    if message["choice"] not in _CHOICES:
                        raise ValueError
                    with self._lock:
                        self._keep(message["choice"])
                    continue
                if "state" in message and "id" not in message:  # 断りの応答にも、別の意味の state がある。
                    shown = self._read_state(message["state"])
                    with self._lock:
                        self._shown = shown
                    continue
                if "stopped" in message:
                    self._stopped = message["stopped"]
                    self._save("stopped", self._stopped)
                    continue
                if "permits" in message:
                    self._permits = message["permits"]
                    self._save("permits", self._permits)
                    self._save("asks", message["asks"])
                    self._report(message["asks"])
                    continue
                with self._lock:
                    reply = self._waiting.pop(message["id"], None)
                if reply is not None:
                    reply.set_result(message)
        platform.hang_up(connection)  # 読めない電文が届いたときも、続けずに切る。
        with self._lock:
            self._socket = self._shown = None
            self._stage = self._stage or "starting"
            for reply in self._waiting.values():
                reply.set_exception(Cut(self._stage, sent=True))
            self._waiting.clear()
        self.streamed(None)
        self._ended.set()

    def _keep(self, choice: str) -> None:
        """状態を変えて残す。ロックを取ってから呼ぶ。"""
        self._choice = choice
        self._save("choice", choice)
