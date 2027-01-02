"""Chrome が起動する Native Messaging Host の登録・診断・解除と、拡張の画面のビルド。

登録は 1 つのファイル。macOS ではユーザーの Chrome が読むフォルダに置く。Windows ではこの環境に置き、この OS ユーザーのレジストリのキーで指す。
"""
import json
import sys
from base64 import b64decode
from hashlib import sha256
from pathlib import Path
from typing import Any

from runtime import platform
from runtime.client import call

from . import webui
from .common import CODE, HERE, SERVICE, Fail, run, write

if sys.platform == "win32":
    import winreg

NAME = "jp.sagisawa.chrome"  # 拡張の host.js の HOST と同じ
EXTENSION = CODE / "runtime/chrome/extension"
PROGRAM = CODE / "runtime/chrome/native" / ("host.cmd" if sys.platform == "win32" else "host")
KEY = rf"Software\Google\Chrome\NativeMessagingHosts\{NAME}"  # HKEY_CURRENT_USER の中。既定の値がファイルの場所

TEXTS = {
    "help": "Chrome との接続を管理する",
    "help_install": "Chrome に接続プログラムを登録し、拡張機能の画面をビルドする（ユーザーの端末のみ）",
    "help_build": "拡張機能の画面だけをビルドする。登録は変えない。反映するには、ユーザーが Chrome で拡張機能を再読み込みする",
    "help_status": "登録と接続の状態を確認する",
    "help_uninstall": "接続プログラムの登録を解除する（ユーザーの端末のみ）",
    "unsupported": "Chrome を接続できるのは macOS と Windows だけです",
    "broken": "接続プログラムを起動できません。sagisysctl install で実行環境を用意してください",
    "installed": "Chrome に接続プログラムを登録しました。",
    "next": ("1. Chrome で chrome://extensions を開き、デベロッパーモードをオンにします。\n"
             "2. 「パッケージ化されていない拡張機能を読み込む」で次のフォルダを選びます。\n   {folder}\n"
             "3. ツールバーから「鷺沢システム」を開き、「接続」を押します。\n"
             "4. sagisysctl chrome status で接続を確認します。\n"
             "すでに読み込んでいれば、chrome://extensions で「鷺沢システム」を再読み込みするだけです。"),
    "building": "拡張機能の画面をビルドしています。",
    "built": ("拡張機能の画面をビルドしました。\n"
              "ユーザーが Chrome で chrome://extensions を開き、「鷺沢システム」を再読み込みすると反映されます。\n"
              "再読み込みすると、それまでに開いたタブはどの会話からも操作できなくなり、タブの配信は止まります。\n"
              "まだ Chrome に読み込んでいなければ、sagisysctl chrome install の案内に沿って次のフォルダを読み込みます。\n   {folder}"),
    "kept": "拡張機能の画面を更新できませんでした。前回の画面を引き続き使います。原因を直してから、sagisysctl chrome build を実行してください。",
    "lacking": "拡張機能の画面をビルドできませんでした。停止は使えます。原因を直してから、sagisysctl chrome build を実行してください。",
    "uninstalled": "登録を解除しました。拡張機能「鷺沢システム」は chrome://extensions で削除してください",
    "not_registered": "Chrome に接続プログラムは登録されていません。",
    "absent": "なし",
    "other": "別の環境か古い設定が登録されています。上書きするには sagisysctl chrome install を実行してください",
    "foreign": "別の環境の登録のため、解除できません",
    "registered": "登録: {found}",
    "fine": "済み",
    "program": "接続プログラム: {found}",
    "program_fine": "ランタイムにつながります",
    "program_alone": "ランタイムにつながりません。sagisysctl status で起動状態を確認してください",
    "extension": "拡張: {found}",
    "extension_fine": "接続中（バージョン {version}）",
    "extension_unknown": "ランタイムから接続状態を取得できません",
}


def _identifier() -> str:
    """拡張の ID。manifest.json の公開鍵から Chrome と同じ方法で決める。"""
    key = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))["key"]
    return "".join(chr(ord("a") + int(digit, 16)) for digit in sha256(b64decode(key)).hexdigest()[:32])


def _entry() -> bytes:
    return json.dumps({"name": NAME, "description": "Sagisawa System", "path": str(PROGRAM), "type": "stdio",
                       "allowed_origins": [f"chrome-extension://{_identifier()}/"]}, indent=1).encode()


def _check() -> None:
    if not platform.CHROME:
        raise Fail(TEXTS["unsupported"])


def _place() -> Path:
    """この環境が登録するファイルの場所。"""
    _check()
    folder = SERVICE if sys.platform == "win32" else Path.home() / "Library/Application Support/Google/Chrome/NativeMessagingHosts"
    return folder / f"{NAME}.json"


def _found() -> Path | None:
    """今 Chrome が読むファイル。別の環境のものか、Windows ではもうないものを指すこともある。"""
    place = _place()
    if sys.platform == "win32":
        try:
            pointed = winreg.QueryValue(winreg.HKEY_CURRENT_USER, KEY)
        except FileNotFoundError:
            return None
        return Path(pointed) if pointed else None
    return place if place.exists() else None


def _try() -> int:
    """何も送らずに動かす。0 はランタイムにつながった。1 はつながらない。ほかは起動できない。"""
    return run([str(PROGRAM)], timeout=20)[0]


def _build() -> None:
    print(TEXTS["building"], flush=True)
    built = webui.build("chrome")
    if built.failure:
        raise Fail(f"{TEXTS['kept' if built.place else 'lacking']}\n{built.failure}")


def install() -> int:
    place = _place()
    if _try() not in (0, 1):
        raise Fail(TEXTS["broken"])
    write(place, _entry())
    if sys.platform == "win32":
        winreg.SetValue(winreg.HKEY_CURRENT_USER, KEY, winreg.REG_SZ, str(place))
    print(TEXTS["installed"])
    _build()
    print(TEXTS["next"].format(folder=EXTENSION))
    return 0


def build() -> int:
    """登録には読み書きとも触れないので、会話からも使える。"""
    _check()
    _build()
    print(TEXTS["built"].format(folder=EXTENSION))
    return 0


def uninstall() -> int:
    if (found := _found()) is None:
        print(TEXTS["not_registered"])
        return 0
    try:
        ours = json.loads(found.read_bytes())["path"] == str(PROGRAM)
    except (FileNotFoundError, ValueError, LookupError, TypeError):
        ours = True  # なくなったか壊れていて、どの環境からも使えない。
    if not ours:
        raise Fail(TEXTS["foreign"])
    if sys.platform == "win32":
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY)
    _place().unlink(missing_ok=True)
    print(TEXTS["uninstalled"])
    return 0


def _extension() -> tuple[bool, str]:
    try:
        code, answer = call(HERE.api, "GET", "/chrome/status")
        found: dict[str, Any] = json.loads(answer)
    except (OSError, ValueError):
        code, found = 0, {}
    if code != 200:
        return False, TEXTS["extension_unknown"]
    return found["connected"], TEXTS["extension_fine"].format(version=found["extension"]) if found["connected"] else found["reason"]


def status() -> int:
    """すべてよければ 0。"""
    found, ran = _found(), _try()
    registered = found is not None and found.exists() and found.read_bytes() == _entry()
    connected, extension = _extension()
    print(TEXTS["registered"].format(found=TEXTS["fine" if registered else "absent" if found is None else "other"]))
    print(TEXTS["program"].format(found=TEXTS["program_fine" if ran == 0 else "program_alone" if ran == 1 else "broken"]))
    print(TEXTS["extension"].format(found=extension))
    return 0 if registered and ran == 0 and connected else 1
