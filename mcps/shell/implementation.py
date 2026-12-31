import os
import re
import stat
from pathlib import Path

from runtime import platform
from runtime.jobs import Jobs, Output

from .picture import Picture

# どの AI でも受け取れる大きさ。超える画像を会話に入れると、以後の発言まで断られることがある。
_MAX_BYTES = 3 << 20
_MAX_SIDE = 8000


def _output(result: Output, offset: int) -> dict[str, object]:
    # 文字の途中で切れた末尾は次回の読み取りに残す。
    final = result.returncode is not None and not result.more
    text, consumed = platform.decode(result.data, final)
    return {
        "number": result.number,
        "output": text,
        "next_offset": offset + consumed,
        "more": result.more,
        "returncode": result.returncode,
    }


def _webp(data: bytes) -> tuple[int, int] | None:
    kind, body = data[12:16], data[20:30]
    if len(body) < 10:
        return None
    if kind == b"VP8X":
        return int.from_bytes(body[4:7], "little") + 1, int.from_bytes(body[7:10], "little") + 1
    if kind == b"VP8L":
        bits = int.from_bytes(body[1:5], "little")
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    if kind == b"VP8 ":
        return int.from_bytes(body[6:8], "little") & 0x3FFF, int.from_bytes(body[8:10], "little") & 0x3FFF
    return None


def _jpeg(data: bytes) -> tuple[int, int] | None:
    at = 2
    while found := re.compile(rb"\xff+([^\x00\xff])").match(data, at):
        at, kind = found.end(), found[1][0]
        if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):
            size = data[at + 3:at + 7]
            return (int.from_bytes(size[2:], "big"), int.from_bytes(size[:2], "big")) if len(size) == 4 else None
        at += int.from_bytes(data[at:at + 2], "big")
    return None


def _measure(data: bytes) -> tuple[str, tuple[int, int] | None]:
    """中身から判定した形式と、幅と高さ。対応しない形式なら空、大きさを読めなければ None。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", (int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little"))
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", _webp(data)
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", _jpeg(data)
    return "", None


def _open_image(path: str) -> Picture:
    # コマンドと同じ OS ユーザーで開く。名前付きパイプなどで待ち続けない。
    with open(path, "rb", opener=lambda name, _: platform.open_file(name, follow=True)) as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("通常のファイルではありません")
        data = file.read(_MAX_BYTES + 1)
    kind, size = _measure(data)
    if not kind:
        raise ValueError("PNG・JPEG・GIF・WebP の画像ではありません")
    if len(data) > _MAX_BYTES:
        raise ValueError(f"{_MAX_BYTES >> 20} MiB を超える画像です。縮小した控えを作って開いてください")
    if size is None or 0 in size:
        raise ValueError("画像の大きさを読めません。壊れているか、書きかけの可能性があります")
    if max(size) > _MAX_SIDE:
        raise ValueError(f"縦か横が {_MAX_SIDE} px を超える画像です。縮小した控えを作って開いてください")
    return Picture({"path": path, "type": kind, "width": size[0], "height": size[1]}, kind, data)


def call(jobs: Jobs, name: str, arguments: dict[str, str | int]) -> object:
    if name == "shell":
        result = jobs.shell(
            str(arguments["command"]), str(arguments["description"]),
            Path(str(arguments["cwd"])), background=arguments["background"] is True,
            stdin=str(arguments.get("stdin", "")),
        )
        return {"number": result} if isinstance(result, int) else _output(result, 0)
    if name == "open_image":
        return _open_image(str(arguments["path"]))
    if name == "output":
        number = int(arguments["number"])
        offset = int(arguments.get("offset", 0))
        return _output(jobs.output(number, offset), offset)
    raise ValueError("不明なツールです")
