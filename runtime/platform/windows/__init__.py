"""Windows での実装のうち、AI の CLI・文字・計測・作業場所のコマンド。ほかは役割ごとのファイルにある。

呼び出し側の約束は docs/architecture.md の「OS ごとの違い」にある。
"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import codecs
import ctypes
import os
import re
import winreg
from ctypes import Structure, byref, c_uint64, sizeof
from ctypes.wintypes import DWORD, FILETIME
from pathlib import Path

from .native import GetDiskFreeSpaceEx, GetSystemTimes, GetSystemWindowsDirectory, GlobalMemoryStatusEx, kernel, number

NAME = "windows"
CHROME = True
COMPUTER_USE = True
TRAITS = (NAME,)
UNQUOTABLE = re.compile(r'["“”„$`\x00-\x1f]')
UNQUOTABLE_NAMES = "二重引用符・$・`・制御文字"
CALL = "& "  # 引用符で囲んだ実行ファイルを動かすときに、前に付ける。
SHELL_INTRO = "PowerShell 7 でコマンドを一つのスクリプトとして実行する。"
SHELL_TIPS = (
    '\n実行ファイルのパスを引用符で囲むときは & "C:\\場所\\x.exe" と書き、? & , {} を含むパスは引用符で囲む。\n'
    "stdin は UTF-8 の標準入力。長文や記号も外部コマンドにそのまま渡せる。PowerShell では [Console]::In.ReadToEnd() で読む。\n"
    "PowerShell の命令の失敗や構文エラーでは終了コード 1 で停止する。外部コマンドの失敗では止まらないので、成功時だけ続けるには && でつなぐ。"
    "終了コードは exit の指定値か、最後の外部コマンドの終了コード（なければ 0）。\n"
    "異なる型の出力を続けて表示すると一部が欠けることがあるため、各出力に | Out-String を付ける。"
)
SHELL_FIELDS = {"stdin": "string"}
CLAUDE_DENY = "PowerShell", "Glob", "Grep"  # Windows 版の Claude Code だけが既定で持つ内蔵の道具
CLAUDE_STRICT = True
CERTIFICATES = ""  # HTTPS の証明書は Python の既定だけでよい。
# Codex に渡す環境変数。Windows のプログラムは、上の段がないと通信や一時ファイルの作成に失敗する。
CODEX_VARIABLES = ("SystemRoot", "SystemDrive", "windir", "ComSpec", "PATHEXT", "TEMP", "TMP", "ProgramData", "ProgramFiles",
                   "USERPROFILE", "APPDATA", "LOCALAPPDATA", "USERNAME", "PATH")


def program(name: str, *packed: str) -> str:
    """AI の CLI の実体。npm の .cmd は cmd.exe が引数を解釈し直すため通さず、同じ場所の node_modules から packed を探す。

    Popen に名前だけを渡すと作業場所の同じ名前のものを先に起動し得るため、PATH の絶対パスだけを見る。
    """
    shim = False
    for folder in map(Path, filter(None, os.environ.get("PATH", "").split(os.pathsep))):
        if not folder.is_absolute():
            continue
        if (found := folder / f"{name}.exe").exists():
            return str(found)
        if (folder / f"{name}.cmd").exists():
            shim = True
            for place in packed:
                if (found := folder / "node_modules" / place).exists():
                    return str(found)
    raise FileNotFoundError(f"{name} の{'.cmd はありますが、実行ファイル（.exe）' if shim else '実行ファイル'}が見つかりません。"
                            "公式の方法で入れ直し、新しい cmd からランタイムを起動し直してください")


def claude_login() -> str:
    return str(Path.home() / ".claude")


def policies(provider: str) -> list[str]:
    """この PC の全員にかかる CLI の管理設定の場所。読めないものも、あるものとみなす。"""
    if provider == "agy":  # 管理設定の場所は公式の説明にないため、実行ファイル内の名前（Antigravity\\admin_settings.json）から推定した。
        folders = os.environ.get("ProgramData", r"C:\ProgramData"), r"C:\Program Files"
        return [str(path) for folder in folders if os.path.lexists(path := Path(folder, "Antigravity", "admin_settings.json"))]
    if provider == "codex":
        shared = Path(os.environ.get("ProgramData", r"C:\ProgramData"), "OpenAI", "Codex")
        return [str(path) for path in (shared / "requirements.toml", shared / "config.toml") if os.path.lexists(path)]
    if provider != "claude":
        return []
    folder = Path(r"C:\Program Files\ClaudeCode")
    found = [str(path) for path in (folder / "managed-settings.json", folder / "managed-settings.d", folder / "managed-mcp.json")
             if os.path.lexists(path)]
    for name, root in (("HKLM", winreg.HKEY_LOCAL_MACHINE), ("HKCU", winreg.HKEY_CURRENT_USER)):
        place = r"SOFTWARE\Policies\ClaudeCode"
        try:
            with winreg.OpenKey(root, place, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                winreg.QueryValueEx(key, "Settings")
        except FileNotFoundError:
            continue
        except OSError:
            pass
        found.append(f"{name}\\{place} の Settings")
    return found


# --- 文字・計測 ---

def decode(data: bytes, final: bool) -> tuple[str, int]:
    """出力の文と、読み終えたバイト数。UTF-8 でない行は、日本語の Windows の CP932 など、OS の文字コードで読む。

    途中で切れた文字と、改行の 2 バイトの間は、次に残す。
    """
    text, read = list[str](), 0
    for line in re.findall(rb"[^\n]*\n|[^\n]+", data):
        last = final or line.endswith(b"\n")
        try:
            found, used = _decode_utf8(line, last)
        except UnicodeDecodeError:
            found, used = _decode_local(line, last)
        if not last and found.endswith("\r"):
            found, used = found[:-1], used - 1
        text.append(found)
        read += used
    return "".join(text).replace("\r\n", "\n"), read


def _decode_utf8(line: bytes, final: bool) -> tuple[str, int]:
    return codecs.utf_8_decode(line, "strict", final)


def _decode_local(line: bytes, final: bool) -> tuple[str, int]:
    return codecs.code_page_decode(kernel.GetOEMCP(), line, "replace", final)


class _Memory(Structure):  # MEMORYSTATUSEX
    _fields_ = [("size", DWORD), ("used", DWORD), ("numbers", c_uint64 * 7)]


def metrics() -> dict[str, dict[str, int]]:
    """CPU の累計の単位は 100 ナノ秒。"""
    idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
    GetSystemTimes(byref(idle), byref(kernel), byref(user))
    total = number(kernel) + number(user)  # kernel は idle を含む。
    memory = _Memory(size=sizeof(_Memory))
    GlobalMemoryStatusEx(byref(memory))
    folder = ctypes.create_unicode_buffer(260)
    GetSystemWindowsDirectory(folder, len(folder))  # 環境変数の SystemDrive は、起動した側が変えられる。
    free, size, empty = c_uint64(), c_uint64(), c_uint64()  # 本人が使える残り、全体、空き全体
    GetDiskFreeSpaceEx(Path(folder.value).anchor, byref(free), byref(size), byref(empty))
    return {
        "cpu": {"busy": total - number(idle), "total": total, "cores": os.cpu_count() or 1},
        "memory": {"used": memory.numbers[0] - memory.numbers[1], "total": memory.numbers[0]},
        "storage": {"used": size.value - empty.value, "free": free.value, "total": size.value},
    }


# --- 作業場所のコマンド ---

def _worktree_command(*args: str) -> str:
    """空白のない & なども文の区切りにならないように、すべて引用符で囲む。$ と ` は囲んでも展開される。"""
    found = [sys.executable, str(Path(__file__).with_name("worktree_commands.py")), *args]
    if any(UNQUOTABLE.search(arg) for arg in found):
        raise ValueError(f"作業場所に、{UNQUOTABLE_NAMES}を含む場所は使えません")
    return CALL + " ".join(f'"{arg}"' for arg in found)


def create_command(tree: Path, branch: str) -> str:
    return _worktree_command("create", str(tree), branch)


def remove_command(tree: Path, branch: str, *, discard_ignored: bool) -> str:
    return _worktree_command("discard" if discard_ignored else "remove", str(tree), branch)


def remove_tmp_command(place: Path) -> str:
    return _worktree_command("sweep", str(place))
