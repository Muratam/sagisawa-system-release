"""入口の設定の [link]。断る理由には項目名だけを載せ、値とパスは載せない。"""
import re
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from runtime import platform
from runtime.toml import only

_KEY = "sagisawa.key"  # key を省いた相手の鍵
_LOOPBACK = ("127.0.0.1", "::1")


@dataclass(frozen=True)
class Peer:
    name: str
    key: Path  # 共有鍵のファイル。つなぐたびに読む。
    host: str = ""  # 空なら、相手がつないでくるのを待つ。
    port: int = 443
    path: str = "/"
    tls: bool = True
    computer_use: bool = False  # 相手の会話から、このホストの computer_use の操作を受け付けるか。


@dataclass(frozen=True)
class Settings:
    name: str  # このホストの名前
    peers: dict[str, Peer]
    listen: tuple[str, int] | None = None


def _name(value: object, item: str) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", value):
        raise OSError(f"{item} は英小文字・数字・- の 32 字までで指定してください")
    return value


def _listen(value: object) -> tuple[str, int]:
    """外に開くのは、TLS を受け持つ入口（nginx など）だけにする。"""
    found = re.fullmatch(r"(127\.0\.0\.1|\[::1\]):([0-9]{1,5})", value) if isinstance(value, str) else None
    if found is None or not 0 < int(found[2]) < 65536:
        raise OSError("link.listen は 127.0.0.1:<ポート> か [::1]:<ポート> で指定してください")
    return found[1].strip("[]"), int(found[2])


def locate(value: object, item: str) -> tuple[str, int, str, bool]:
    """つなぐ先の URL の、ホスト・ポート・パスと、TLS を使うか。"""
    try:
        url = urlsplit(value) if isinstance(value, str) else urlsplit("")
        host, port = url.hostname or "", url.port
        # 平文は、手元で確かめるときのループバックだけ。鍵などを書かせないよう、余分な部分も断る。
        valid = (url.scheme == "wss" or url.scheme == "ws" and host in _LOOPBACK) and bool(
            re.fullmatch(r"/[A-Za-z0-9/._~-]*", url.path or "/")) and not (
            url.username or url.password or url.query or url.fragment)
    except ValueError:
        host, port, valid = "", None, False
    if not host or not valid:
        raise OSError(f"{item} は wss://<ホスト>/<パス> で指定してください")
    tls = url.scheme == "wss"
    return host, port or (443 if tls else 80), url.path or "/", tls


def _peer(name: str, entry: object, keys: Path) -> Peer:
    item = f"link.peers.{_name(name, 'link.peers の名前')}"
    if not isinstance(entry, dict):
        raise OSError(f"{item} はテーブルで指定してください（指定する項目がなければ {{}}）")
    only(entry, ("key", "url", "computer_use"), f"{item}.")
    file = entry.get("key", _KEY)
    if not isinstance(file, str) or not platform.nameable(file):
        raise OSError(f"{item}.key は、共有鍵のフォルダの中のファイル名だけで指定してください")
    if type(accepted := entry.get("computer_use", False)) is not bool:
        raise OSError(f"{item}.computer_use は true か false で指定してください")
    key = keys / file
    return replace(Peer(name, key, *locate(entry["url"], f"{item}.url")) if "url" in entry else Peer(name, key), computer_use=accepted)


def parse(found: object, keys: Path) -> Settings:
    """keys は、共有鍵を置くフォルダ。"""
    if not isinstance(found, dict) or not {"name", "peers"} <= found.keys():
        raise OSError("link には name と peers が必要です。待つ側だけ listen も指定してください")
    only(found, ("name", "peers", "listen"), "link.")
    name, entries = _name(found["name"], "link.name"), found["peers"]
    if not isinstance(entries, dict) or not entries:
        raise OSError("link.peers に相手を一つ以上指定してください")
    peers = {key: _peer(key, entry, keys) for key, entry in entries.items()}
    if name in peers:
        raise OSError("link.peers に、link.name と同じ名前は使えません")
    listen = _listen(found["listen"]) if "listen" in found else None
    if (listen is None) == any(not peer.host for peer in peers.values()):
        raise OSError("link.listen は、url のない相手があるときだけ指定してください")
    return Settings(name, peers, listen)
