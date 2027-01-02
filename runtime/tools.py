"""環境の env/ にある道具と、Python の仮想環境。ここは使うだけで、入れるのと直すのは sagisysctl/shared/env.py。

platform からも読むので、ほかのモジュールを使わない。
"""
import json
import os
import sys
from pathlib import Path


def _home() -> Path:
    """.claude/worktrees の中のコードも、元のコードの環境のものを使う。"""
    code = Path(__file__).resolve().parents[1]
    if code.parent.parent.name == ".claude":
        code = code.parents[2]
    return code.parent / "env"


ENV = _home()
INSTALLED = ENV / "installed.json"  # 入っているもの。名前 → 版（version）と中身の SHA-256（digest）。install が最後に差し替える。
VENV = ENV / "venv"
_EXE = ".exe" if sys.platform == "win32" else ""
PYTHON = VENV / ("Scripts" if _EXE else "bin") / f"python{_EXE}"
PROGRAMS = {"uv": "uv", "gh": "gh", "jq": "jq", "ripgrep": "rg", "powershell": "pwsh", "node": "node" if _EXE else "bin/node"}
BUILT = {"dotnet": "dotnet", "computer_use": "computer_use", "libdatachannel": "bin/datachannel.dll"}  # computer_use の操作プログラムと、その組み立てと実行に使う .NET SDK、配信の部品。使うホストだけに入れる。
# PATH には置かないもの。powershell は一緒に入っている .NET の DLL をほかのプログラムが拾わないように、node は画面のビルドだけに使い、会話が扱うプロジェクトの Node.js と替わらないように。
_APART = {"powershell", "node"}
GUIDE = "ユーザーの端末で sagisysctl install を実行してください"


def installed() -> dict[str, dict[str, str]]:
    """読めなければ空。"""
    try:
        found = json.loads(INSTALLED.read_text(encoding="utf-8"))
        return {name: {"version": str(entry["version"]), "digest": str(entry["digest"])} for name, entry in found.items()}
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        return {}


def file(name: str) -> str:
    """実行ファイルか DLL の、版のフォルダからの場所。"""
    found = (PROGRAMS | BUILT)[name]
    return found if found.endswith(".dll") else found + _EXE


def program(name: str) -> Path:
    """入っている版の実行ファイル。なければ、ユーザーのもので代えずに OSError。"""
    if entry := installed().get(name):
        if (found := ENV / name / entry["version"] / file(name)).exists():
            return found
    raise OSError(f"env に {file(name)} が見つかりません。{GUIDE}")


def without(path: str) -> str:
    """env の場所を除いた PATH。"""
    return os.pathsep.join(place for place in path.split(os.pathsep) if not Path(place).is_relative_to(ENV))


def ahead(path: str) -> str:
    """今入っている版を、ユーザーのものより先に使う PATH。path に前の版があれば除く。"""
    ours = [str(ENV / name / entry["version"]) for name, entry in installed().items() if name in PROGRAMS and name not in _APART]
    return os.pathsep.join([*ours, without(path)])


def active() -> bool:
    """この処理が env の仮想環境で動いていて、道具も入っているか。"""
    return Path(sys.prefix).resolve() == VENV.resolve() and bool(installed())


def direct() -> tuple[str, dict[str, str]]:
    """今と同じ Python をもう 1 つ始めるときの、実行ファイルと、加える環境変数。

    Windows の仮想環境の python.exe は、本体を子として始めるだけの別のプログラム。端末を閉じるときやログオフでは本体より先に終わり、
    本体も道連れにする。後始末ができるように、標準ライブラリの multiprocessing と同じ方法で本体を直に始める。
    """
    if sys.platform == "win32" and sys.prefix != sys.base_prefix:
        return str(getattr(sys, "_base_executable")), {"__PYVENV_LAUNCHER__": sys.executable}
    return sys.executable, {}
