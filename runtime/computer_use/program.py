"""操作プログラムの版と場所。組み立てるのは sagisysctl/shared/env.py。"""
from hashlib import sha256
from pathlib import Path

from runtime import tools

SOURCE = Path(__file__).parents[1] / "platform/windows/computer_use"
PICTURES = Path(__file__).parents[1] / "chrome/extension"  # トレイの絵。computer_use.csproj が icon*.png を取り込む。


def version(dotnet: str) -> str:
    """ソースと、取り込む絵の中身と、.NET の版で決まる。使う .NET の場所は、組み立てのときに実行ファイルに書く（computer_use.csproj）。"""
    found = sha256(f"{dotnet}\0".encode())
    for path in sorted([*SOURCE.iterdir(), *(SOURCE / "media").iterdir(), *PICTURES.glob("icon*.png")]):
        if path.is_file():
            found.update(f"{path.relative_to(SOURCE.parents[2]).as_posix()}\0{sha256(path.read_bytes()).hexdigest()}\0".encode())
    return found.hexdigest()[:16]


def locate() -> Path | None:
    """今のソースから組み立てた実行ファイル。それか、動かすのに使う .NET がなければ None。"""
    found = {name: entry["version"] for name, entry in tools.installed().items()}
    if "dotnet" not in found or found.get("computer_use") != version(found["dotnet"]):
        return None
    try:
        tools.program("dotnet")
        return tools.program("computer_use")
    except OSError:
        return None