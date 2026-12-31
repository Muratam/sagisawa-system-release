"""設定ファイル（TOML）の読み方の決まり。断る理由には項目名だけを載せ、値・パス・ファイルの中身は載せない。"""
import os
import re
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any


def read(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        try:
            return tomllib.load(stream)
        except (ValueError, RecursionError) as error:
            line = getattr(error, "lineno", None)  # Python 3.14 から
            raise OSError("TOML として読めません" + (f"（{line} 行目）" if line else "")) from None


def only(found: Iterable[str], known: Iterable[str], where: str = "") -> None:
    """決めた項目だけか。書き誤りを、書いていないものとして黙って通さない。where は、項目名の前に付ける場所。"""
    if unknown := [f"{where}{name}" for name in found if name not in known]:
        raise OSError(f"知らない項目です: {'・'.join(unknown)}")


def locate(value: object, base: Path, name: str) -> Path:
    """絶対パスか、設定ファイルのフォルダ base からの相対パス。.. のたどり方は beside と同じ。"""
    if not isinstance(value, str) or not value.strip() or "\0" in value or value.startswith("~"):
        raise OSError(f"{name} は、絶対パスか、設定ファイルからの相対パスで指定してください（~ は使えません）")
    return Path(os.path.normpath(base / value))


def beside(value: str, base: Path) -> str:
    """./ か ../ で始まるときだけ、書いてあるファイルのフォルダ base からの場所にする。ほかは変えず、誤りは使う側が断る。

    .. は、base の文字の上でたどる。OS に任せると、設定のフォルダがリンクのとき、リンク先の親に進む。
    """
    return os.path.normpath(base / value) if re.match(r"\.\.?[/\\]", value) else value
