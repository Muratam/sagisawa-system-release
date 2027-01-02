"""ローカルの通信（AF_UNIX）と、この PC の IP アドレス。"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import ctypes
import os
import socket
from contextlib import suppress
from ctypes import POINTER, Structure, byref, c_char, c_size_t, c_uint64, c_ushort, c_void_p, create_string_buffer, sizeof, string_at
from ctypes.wintypes import DWORD
from pathlib import Path
from socketserver import TCPServer
from typing import Any

from .native import CancelIoEx
from .processes import Peer, inside, me, user

_winsock = ctypes.WinDLL("ws2_32")
_helper = ctypes.WinDLL("iphlpapi")


class _Address(Structure):  # sockaddr_un
    _fields_ = [("family", c_ushort), ("path", c_char * 108)]


_winsock.bind.argtypes = _winsock.connect.argtypes = [c_size_t, POINTER(_Address), ctypes.c_int]
_winsock.accept.argtypes, _winsock.accept.restype = [c_size_t, c_void_p, c_void_p], c_size_t
_winsock.WSAIoctl.argtypes = [c_size_t, DWORD, c_void_p, DWORD, c_void_p, DWORD, POINTER(DWORD), c_void_p, c_void_p]


class Socket(socket.socket):
    """AF_UNIX のソケット。Python の Windows 版は住所を扱えないため、その所だけ Winsock を直に呼ぶ。"""

    peer: Peer

    def __init__(self, fileno: int | None = None) -> None:
        super().__init__(1, socket.SOCK_STREAM, 0, fileno)

    def _call(self, function: Any, *arguments: object) -> None:
        if function(self.fileno(), *arguments):
            raise ctypes.WinError(_winsock.WSAGetLastError())

    def _name(self, function: Any, address: object) -> None:
        path = str(address).encode()
        if len(path) > 107:
            raise OSError(f"ソケットの場所が長すぎます（UTF-8 で 107 バイトまで）。data を短い場所にしてください: {address}")
        found = _Address(1, path)
        self._call(function, byref(found), sizeof(found))

    def bind(self, address: object) -> None:
        self._name(_winsock.bind, address)

    def connect(self, address: object) -> None:
        self._name(_winsock.connect, address)

    def accept(self) -> tuple[socket.socket, str]:
        """ランタイムと同じ OS ユーザーのプロセスからの接続だけを返す。確かめられなければ断る。"""
        found = _winsock.accept(self.fileno(), None, None)
        if found == c_size_t(-1).value:
            raise ctypes.WinError(_winsock.WSAGetLastError())
        os.set_handle_inheritable(found, False)
        connection = Socket(found)
        try:
            pid, size = DWORD(), DWORD()
            connection._call(_winsock.WSAIoctl, 0x58000100, None, 0, byref(pid), sizeof(pid), byref(size), None, None)
            connection.peer = Peer(pid.value)  # SIO_AF_UNIX_GETPEERPID
            if user(connection.peer.handle) != me():
                raise PermissionError("ほかの OS ユーザーからの接続です")
        except BaseException:
            connection.close()
            raise
        return connection, ""


class LocalServer(TCPServer):
    address_family = 1

    def __init__(self, address: str, handler: Any, bind_and_activate: bool = True) -> None:
        super().__init__(("", 0), handler, False)
        self.socket.close()
        self.socket, self._place = Socket(), address
        if bind_and_activate:
            self.server_bind()
            self.server_activate()

    def server_bind(self) -> None:
        self.socket.bind(self._place)


def listen(address: Path) -> socket.socket:
    server = Socket()
    try:
        server.bind(address)
        server.listen(1)
    except BaseException:
        server.close()
        raise
    return server


def connect(address: Path, timeout: float) -> socket.socket:
    client = Socket()
    try:
        if not os.path.lexists(address):
            raise FileNotFoundError(2, "ソケットがありません")
        client.connect(str(address))
        client.settimeout(timeout)
    except BaseException:
        client.close()
        raise
    return client


def control(address: Path) -> socket.socket:
    return connect(address, 3)


def clear(address: Path) -> None:
    address.unlink(missing_ok=True)


def protect(address: Path) -> None:
    """つなげるのは、置いたフォルダに書ける人だけ。フォルダは起動時に guard で確かめ、accept でも相手を確かめる。"""


def peer(connection: socket.socket) -> Peer:
    assert isinstance(connection, Socket)
    return connection.peer


def personal(connection: socket.socket) -> bool:
    """ランタイムが起動した処理と、調べられないもののほかは、ユーザーとみなす。ほかの OS ユーザーは accept が断っている。

    会話のコマンドが WMI やタスク スケジューラに頼んで始めた処理も、ユーザーとして通る。ユーザーの端末と見分ける方法がなく、受け入れている。
    """
    return not inside(peer(connection))


def take(connection: socket.socket) -> socket.socket:
    taken, timeout = Socket(connection.detach()), connection.gettimeout()
    taken.settimeout(timeout)
    return taken


def hang_up(connection: socket.socket) -> None:
    """閉じるだけでは、別のスレッドで待っている受信が終わらない。以後の受信を断ってから、待っている分を取り消す。"""
    with suppress(OSError):
        connection.shutdown(socket.SHUT_RDWR)
    with suppress(OSError):
        CancelIoEx(connection.fileno(), None)


class _Unicast(Structure):  # IP_ADAPTER_UNICAST_ADDRESS の、使うところまで
    pass


class _Adapter(Structure):  # IP_ADAPTER_ADDRESSES の、使うところまで
    pass


_Unicast._fields_ = [("head", c_uint64), ("next", POINTER(_Unicast)), ("address", c_void_p)]
_Adapter._fields_ = [("head", c_uint64), ("next", POINTER(_Adapter)), ("name", c_void_p), ("unicast", POINTER(_Unicast))]
_helper.GetAdaptersAddresses.argtypes = [DWORD, DWORD, c_void_p, c_void_p, POINTER(DWORD)]
_helper.GetAdaptersAddresses.restype = DWORD


def addresses() -> set[bytes]:
    size, found, error = DWORD(16384), set[bytes](), 111
    while error == 111:  # ERROR_BUFFER_OVERFLOW。size に要る大きさが入る。
        buffer = create_string_buffer(size.value)
        error = _helper.GetAdaptersAddresses(socket.AF_UNSPEC, 0xE, None, buffer, byref(size))  # ユニキャストだけ
    if error:
        raise ctypes.WinError(error)
    adapter = ctypes.cast(buffer, POINTER(_Adapter))
    while adapter:
        item = adapter.contents.unicast
        while item:
            place = item.contents.address
            kind = c_ushort.from_address(place).value
            if kind == socket.AF_INET:
                found.add(string_at(place + 4, 4))
            elif kind == socket.AF_INET6:
                found.add(string_at(place + 8, 16))
            item = item.contents.next
        adapter = adapter.contents.next
    return found
