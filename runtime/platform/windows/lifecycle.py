"""ランタイムの起動と終了、見張り役。"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import ctypes
import msvcrt
import os
import signal
import socket
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from ctypes import WINFUNCTYPE, Structure, byref, c_void_p
from ctypes.wintypes import BOOL, DWORD, HANDLE, HINSTANCE, HWND, LPARAM, LPCWSTR, MSG, UINT, WPARAM
from pathlib import Path
from threading import Event, Thread

from ... import tools
from . import processes
from .native import kernel
from .processes import MARK, Process, enclose, settle, sweep
from .shell import discard, scripts
from .sockets import Socket, clear

STOPS = (signal.SIGINT, signal.SIGBREAK)  # farewell が受けるまでの間のためのもの。
_AGAIN = 75  # ランタイムがこのコードで終わったら、見張り役が起動し直す。


class Seat:
    """二重起動の防止は、起動し直しをまたいで残る見張り役（oversee）が受け持つ。"""

    def __init__(self, address: Path, inherited: str) -> None:
        self._address = address
        self._lock = None if inherited else _alone(address.parent)
        settle(address.parent)

    def __enter__(self) -> "Seat":
        enclose()
        for left in scripts(self._address.parent).glob("*"):  # 異常終了の残り
            discard(left)
        return self

    def __exit__(self, *_: object) -> None:
        if self._lock is not None:
            os.close(self._lock)

    @contextmanager
    def listen(self) -> Iterator[socket.socket]:
        with Socket() as server:
            clear(self._address)  # 二重起動は確かめたので、異常終了時に残ったもの。
            server.bind(str(self._address))
            try:
                server.listen()
                yield server
            finally:
                clear(self._address)

    def restart(self, server: socket.socket) -> None:
        sys.exit(_AGAIN)


def hold(folder: Path) -> int:
    lock = os.open(folder / "lock", os.O_RDWR | os.O_CREAT)
    try:
        msvcrt.locking(lock, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(lock)
        raise BlockingIOError from None
    return lock


def _alone(runtime: Path) -> int:
    try:
        return hold(runtime)
    except BlockingIOError:
        raise OSError("ランタイムはすでに起動しています") from None


def oversee(runtime: Path) -> int | None:
    """ランタイムを子として動かし、終わったら終了コードを返す。Windows には自分を置き換える exec がない。

    端末・タスク スケジューラから見えるプロセスは、起動し直しても変わらない。この処理が止まると、ランタイムも止まる。
    """
    lock = _alone(runtime)
    try:
        settle(runtime)
        # 会話のコマンドから起動されたときに、自分とランタイムを片付けの対象にしない。
        os.environ[MARK] = ";".join(m for m in os.environ.get(MARK, "").split(";") if not m.startswith(f"{processes.place}."))
        sweep(f"{processes.place}.")  # 見張り役ごと強制終了したときの残り
        for number in STOPS:
            signal.signal(number, lambda *_: None)  # 同じ端末のランタイムにも届くので、その終わりを待つ。
        while True:
            # 端末や、ログのファイルに向けた標準出力を、そのまま使わせる。
            python, extra = tools.direct()
            process = Process([python, *sys.orig_argv[1:], "--inherit=1"], close_fds=False, env={**os.environ, **extra})
            with farewell(lambda: None, process.wait):
                code = process.wait()
            sweep(f"{processes.place}.")  # ランタイムだけが強制終了したときの残り
            if code != _AGAIN:
                return code
    finally:
        os.close(lock)


_Closing = WINFUNCTYPE(BOOL, DWORD)
kernel.SetConsoleCtrlHandler.argtypes = [_Closing, BOOL]


@contextmanager
def farewell(stop: Callable[[], None], finished: Callable[[float], object] | None = None) -> Iterator[None]:
    """Ctrl+C・Ctrl+Break・端末を閉じる・ログオフ・シャットダウンで stop を呼ぶ。

    後の 3 つは、戻るとすぐに OS がプロセスを終わらせるため、後始末が済むまで待たせる（OS が待つのは数秒）。
    """
    done = Event()

    def leave() -> None:
        stop()
        if finished is None:
            done.wait(20)
        else:
            with suppress(subprocess.TimeoutExpired):
                finished(20)

    def close(kind: int) -> bool:
        if kind < 2:  # Ctrl+C と Ctrl+Break。OS は終わりを待たないので、すぐに戻る。
            stop()
        else:
            leave()
        return True

    closing = _Closing(close)  # 登録している間は手放さない。
    kernel.SetConsoleCtrlHandler(closing, True)
    # user32 を読み込んだプロセスのコンソールには、ログオフが届かない。見えない窓で受け取る。
    window = None if finished else _Window(leave)
    try:
        yield
    finally:
        done.set()
        kernel.SetConsoleCtrlHandler(closing, False)
        if window is not None:
            window.close()


_Procedure = WINFUNCTYPE(ctypes.c_ssize_t, HWND, UINT, WPARAM, LPARAM)
WINDOW = "SagisawaSystemRuntime"


class _Class(Structure):  # WNDCLASSW
    _fields_ = [("style", UINT), ("procedure", _Procedure), ("extra", ctypes.c_int * 2), ("instance", HINSTANCE),
                ("icon", HANDLE), ("cursor", HANDLE), ("brush", HANDLE), ("menu", LPCWSTR), ("name", LPCWSTR)]


class _Window:
    """ログオフとシャットダウンの知らせ（WM_ENDSESSION）を受け取るだけの窓。作れない環境では何もしない。"""

    def __init__(self, leave: Callable[[], None]) -> None:
        self._user = ctypes.WinDLL("user32", use_last_error=True)
        self._user.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
        self._user.DefWindowProcW.restype = ctypes.c_ssize_t
        self._user.CreateWindowExW.argtypes = [
            DWORD, LPCWSTR, LPCWSTR, DWORD, *[ctypes.c_int] * 4, HWND, HANDLE, HINSTANCE, c_void_p]
        self._user.CreateWindowExW.restype = HWND
        self._user.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
        self._leave = leave
        self._handle: int | None = None
        self._ready = Event()
        self._thread = Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def _run(self) -> None:
        user = self._user

        def receive(window: int, message: int, first: int, second: int) -> int:
            if message == 0x11:  # WM_QUERYENDSESSION
                return 1
            if message == 0x16 and first:  # WM_ENDSESSION
                self._leave()
                return 0
            if message == 0x10:  # WM_CLOSE。close から届く。
                user.DestroyWindow(HWND(window))
                user.PostQuitMessage(0)
                return 0
            return int(user.DefWindowProcW(window, message, first, second))

        procedure = _Procedure(receive)
        kind = _Class(procedure=procedure, name=WINDOW)
        user.RegisterClassW(byref(kind))
        self._handle = user.CreateWindowExW(0, WINDOW, WINDOW, 0, 0, 0, 0, 0, None, None, None, None)
        self._ready.set()
        message = MSG()
        while self._handle and user.GetMessageW(byref(message), None, 0, 0) > 0:
            user.DispatchMessageW(byref(message))
        user.UnregisterClassW(WINDOW, None)

    def close(self) -> None:
        if self._handle:
            self._user.PostMessageW(self._handle, 0x10, 0, 0)
        self._thread.join(2)
