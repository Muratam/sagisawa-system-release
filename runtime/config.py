"""環境の 5 つのフォルダと、入口の設定ファイル config/system.toml。

環境は、動いているコードの場所だけで決まる。同じ PC の別の環境と混ざらないように、環境変数や実行した場所では変えない。
partners と link と commands・chat は起動時の値を使い続ける。登録と limits は projects.py の Source が、files と files_policy は browse.py が読み直す。
web は Web サーバーだけが読む。誤りがあっても、ランタイムは動かす。
断る理由には項目名だけを載せ、値・パス・ファイルの中身は載せない。
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import platform
from .peers.settings import Settings, parse
from .toml import beside, locate, only, read

CODE = Path(platform.real(Path(__file__).parents[1]))


@dataclass(frozen=True)
class Environment:
    """設置した 1 組のフォルダ。場所を組み立てるだけで、あるかは確かめない。"""
    root: Path

    @property
    def config(self) -> Path:
        """別の場所へのリンクでもよい。ほかの場所と、設定の中の相対パスの基準は、リンク先に移らない。"""
        return self.root / "config"

    @property
    def settings(self) -> Path:
        return self.config / "system.toml"

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def env(self) -> Path:
        """install が作る実行環境。使うときは tools.py を通す（worktree のコードは、元のコードの環境のものを使うため）。"""
        return self.root / "env"

    @property
    def secrets(self) -> Path:
        return self.root / "secrets"

    @property
    def github(self) -> Path:
        """AI 用の GitHub の認証"""
        return self.secrets / "gh"

    @property
    def keys(self) -> Path:
        """別のホストとの共有鍵"""
        return self.secrets / "link"

    @property
    def runtime(self) -> Path:
        return self.data / "runtime"

    @property
    def control(self) -> Path:
        return self.runtime / "control.sock"

    @property
    def api(self) -> Path:
        return self.runtime / "api.sock"

    @property
    def chrome(self) -> Path:
        return self.runtime / "chrome.sock"

    @property
    def computer_use(self) -> Path:
        return self.runtime / "computer_use.sock"


HERE = Environment(CODE.parent)


@dataclass(frozen=True)
class Config:
    place: Environment
    projects: Path | None = None  # 登録のファイル。なければ登録は 0 件
    partners: Path | None = None  # パートナーの設定のファイル。なければ 0 人。中身の検査は partners.py が行う。
    limits: object = None  # 実行上限。検査は Source が行う。
    link: Settings | None = None  # 別のホストとの通信。なければ何もしない。
    files: object = None  # 閲覧できる範囲と除く場所。検査は browse.py が、要求のたびに行う。
    files_policy: object = None
    commands: object = field(default_factory=dict)  # 外付けコマンドの登録と、チャットへの割り当て。検査は commands.py が行う。
    chat: object = field(default_factory=dict)
    link_failure: str = ""  # link の誤り。通信だけを止め、ランタイムは動かす。


def _parse(found: dict[str, Any], place: Environment) -> Config:
    only(found, ("projects", "partners", "link", "limits", "files", "files_policy", "commands", "chat", "web"))
    projects, partners = (locate(found[name], place.config, name) if name in found else None for name in ("projects", "partners"))
    files = found.get("files")
    if isinstance(files, dict):
        files = {name: beside(value, place.config) if isinstance(value, str) else value for name, value in files.items()}
    link, failure = None, ""
    if "link" in found:
        try:
            link = parse(found["link"], place.keys)
        except OSError as error:
            failure = str(error)
    return Config(place, projects, partners, found.get("limits"), link, files, found.get("files_policy"),
                  found.get("commands", {}), found.get("chat", {}), failure)


def _failure(error: OSError) -> OSError:
    why = str(error) if error.errno is None else f"読めません（{error.strerror}）"
    return OSError(f"設定ファイル config/system.toml: {why}")


def load(place: Environment = HERE) -> Config:
    """読めないか誤りがあれば OSError。"""
    try:
        return _parse(read(place.settings), place)
    except OSError as error:
        raise _failure(error) from None


def web_port(place: Environment = HERE) -> int:
    """localhost の Web サーバーのポート。読めないか誤りがあれば OSError。ほかの項目の誤りは見ない。"""
    try:
        found = read(place.settings).get("web", {})
        if not isinstance(found, dict):
            raise OSError("web は [web] の表で書いてください")
        only(found, ("port",), "web.")
        port = found.get("port", 3110)
        if type(port) is not int or not 1024 <= port <= 65535:
            raise OSError("web.port は 1024〜65535 の整数で指定してください")
        return port
    except OSError as error:
        raise _failure(error) from None
