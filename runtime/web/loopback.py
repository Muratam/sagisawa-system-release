"""localhost の入口。ループバックだけで待ち、認証はしない。ほかのサイトのページからの読み書きだけを断る。"""
import errno
import socket
from email.message import Message

from .gateway import Refused


def listen(port: int) -> list[socket.socket]:
    """127.0.0.1 と [::1]。localhost がどちらに解決されても、同じ画面を開ける。IPv6 のない OS では、127.0.0.1 だけで待つ。"""
    found = list[socket.socket]()
    for address, family in ("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6):
        try:
            found.append(socket.create_server((address, port), family=family))
        except OSError as error:
            if found and error.errno != errno.EADDRINUSE:
                break
            for each in found:
                each.close()
            raise OSError(f"ポート {port} は、ほかのプログラムが使っています" if error.errno == errno.EADDRINUSE else
                          f"ポート {port} で待ち受けられません（{error.strerror}）") from None
    return found


def check(connection: socket.socket, method: str, headers: Message) -> None:
    """Host は、DNS リバインディングで別の名前から届いたものを断る。Origin は、ブラウザが書き込みと別のサイトからの読み取りに付ける。"""
    port, hosts, origins = connection.getsockname()[1], headers.get_all("Host", []), headers.get_all("Origin", [])
    if len(hosts) != 1 or hosts[0] not in [f"{name}:{port}" for name in ("localhost", "127.0.0.1", "[::1]")]:
        raise Refused(403, f"このアドレスでは使えません。http://localhost:{port}/ で開いてください")
    if origins != [f"http://{hosts[0]}"] and (origins or method != "GET"):
        raise Refused(403, "画面と同じオリジンからの要求だけを受け付けます")
