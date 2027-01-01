"""相手ごとの共有鍵で互いを確かめ、接続ごとの鍵で電文を封じる。

双方が出す使い捨ての乱数を混ぜるので、時計は使わず、別の接続の証明や電文は通らない。暗号化は外側の TLS に任せる。
"""
import hmac
import json
import os
import re
from pathlib import Path

from runtime import platform

# 認証か封の形を変えたときだけ増やす。違う版とはつながらない。種類や項目を足すときは増やさない。
VERSION = 2  # API の形の変更を含む。中継する応答を読み違えないように、版の違う相手とはつながない。
_SIZE = 32  # HMAC-SHA256 の長さ


class Refused(Exception):
    """決まりに合わない相手か電文。文は状態に出すので、鍵・URL・本文を含めない。"""


def check_place(path: Path) -> None:
    """誤ってコミットしないように、Git の作業場所の中の鍵は使わない。設定のフォルダがリンクでも、実体の場所で確かめる。"""
    marks = [folder / ".git" for found in (path, path.resolve()) for folder in found.parents]
    if any(mark.is_file() or (mark / "HEAD").exists() for mark in marks):  # worktree ではファイルになる。
        raise OSError("鍵のファイルを、Git の作業場所の外に置いてください")


def decode_key(data: bytes) -> bytes | None:
    """ファイルの中身から鍵を取り出す。形が違えば None。"""
    found = re.fullmatch(rb"\s*([0-9a-f]{64})\s*", data)
    return bytes.fromhex(found[1].decode()) if found else None


def read_key(path: Path) -> bytes:
    """読めないか、置き場所か形が違えば OSError。"""
    check_place(path)
    if not platform.private(path):
        raise OSError("鍵のファイルを、ランタイムの OS ユーザーだけが読めるようにしてください")
    if (key := decode_key(path.read_bytes()[:200])) is None:
        raise OSError("鍵のファイルの形が違います")
    return key


def check_folder(folder: Path) -> None:
    if not platform.secluded(folder):
        raise OSError("鍵のフォルダを、ランタイムの OS ユーザーだけが入れるようにしてください")


def write_key(path: Path, key: bytes) -> None:
    """隣に書いて確かめてから置き換える。どこで止まっても、前の鍵が残る。"""
    check_place(path)
    for folder in reversed([folder for folder in path.parents if not folder.exists()]):
        folder.mkdir(0o700)
    check_folder(path.parent)
    fresh = path.with_name(f"{path.name}.new")
    fresh.unlink(missing_ok=True)  # 前に途中で止まった残り
    try:
        with open(platform.create_private(fresh), "w", encoding="ascii") as stream:
            stream.write(key.hex() + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        read_key(fresh)  # ランタイムが使える場所と権限かを確かめる。
        os.replace(fresh, path)
    finally:
        fresh.unlink(missing_ok=True)
    platform.sync_folder(path.parent)


def _mac(key: bytes, *parts: object) -> bytes:
    return hmac.digest(key, json.dumps(parts).encode(), "sha256")


class Talk:
    """一つの接続の、証明と封。client はつなぐ側。"""

    def __init__(self, key: bytes, client: str, server: str, challenge: str, nonce: str) -> None:
        self.nonce = nonce
        self._key = key
        self._parts = VERSION, client, server, challenge, nonce
        self._keys = {side: _mac(key, f"{side} frames", *self._parts) for side in ("client", "server")}
        self._counts = {"client": 0, "server": 0}

    def proof(self, side: str) -> str:
        """side は client か server。待つ側が接続を off にしているときは、server に代えて off。"""
        return _mac(self._key, side, *self._parts).hex()

    def verify(self, side: str, proof: object) -> bool:
        return isinstance(proof, str) and hmac.compare_digest(proof.encode(errors="replace"), self.proof(side).encode())

    def _tag(self, side: str, body: bytes) -> bytes:
        number = self._counts[side]
        self._counts[side] += 1
        return hmac.digest(self._keys[side], number.to_bytes(8, "big") + body, "sha256")

    def seal(self, side: str, body: bytes) -> bytes:
        return self._tag(side, body) + body

    def open(self, side: str, data: bytes) -> bytes:
        """side は書いた側。順番が違うか、書き換えられた電文は断る。"""
        body = data[_SIZE:]
        if not hmac.compare_digest(data[:_SIZE], self._tag(side, body)):
            raise Refused("電文の検査に失敗しました")
        return body
