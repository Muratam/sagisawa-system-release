"""設定に登録した外付けコマンドを検査し、割り当てたチャットとパートナーにだけ渡す。中身は知らず、実行の結果にも関わらない。

検査は起動時に 1 度だけ行う。誤りのあるコマンドだけを渡さず、理由を failures に残して、会話とほかの設定は続ける。
"""
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from shutil import rmtree
from typing import TYPE_CHECKING

from . import platform, tools
from .jobs import COMMANDS
from .partners import ID, PARTNER
from .toml import locate, only

if TYPE_CHECKING:
    from .config import Config

CHAT = "chat"
COMPUTER_USE = "computer_use"  # ランタイムが用意する機能。外付けコマンドと同じ commands で割り当てるが、シェルのコマンドではなく API で使う。
_GUIDE = Path(__file__).with_name("prompts") / "computer_use.md"


def owner(role: str, number: str) -> str:
    """割り当ての単位。チャットは全体で 1 つ、パートナーは個体ごと。渡さない役割では空。"""
    return CHAT if role == CHAT else number if role == PARTNER else ""


@dataclass(frozen=True)
class Command:
    name: str
    path: Path
    description: str
    guide: Path | None


def _command(name: str, entry: object, base: Path) -> Command:
    if not re.fullmatch(ID, name):
        raise OSError("名前は英小文字で始まる、英小文字・数字・_・- の 32 字までで指定してください")
    if name in {file.stem for file in COMMANDS.iterdir()} | {*tools.PROGRAMS.values(), COMPUTER_USE}:
        raise OSError("同じ名前のコマンドをランタイムが用意しています")
    if not isinstance(entry, dict):
        raise OSError("テーブルで指定してください")
    only(entry, ("path", "description", "guide"))
    path, description = locate(entry.get("path"), base, "path"), entry.get("description")
    if not isinstance(description, str) or not description.strip():
        raise OSError("description は空でない文字列で指定してください")
    if not platform.runnable(path):
        raise OSError("path に指定したファイルがないか、実行できません")
    guide = locate(entry["guide"], base, "guide") if "guide" in entry else None
    if guide and not guide.is_file():
        raise OSError("guide に指定したファイルが見つかりません")
    return Command(name, path, description, guide)


def check(config: "Config") -> tuple[dict[str, Command | None], list[str]]:
    """登録と、誤りの理由。誤りのあるものは None。"""
    if not isinstance(config.commands, dict):
        return {}, ["commands: テーブルで指定してください"]
    found, failures = dict[str, Command | None](), list[str]()
    for name, entry in config.commands.items():
        try:
            found[name] = _command(name, entry, config.place.config)
        except OSError as error:
            found[name] = None
            failures.append(f"commands.{name}: {error}")
    return found, failures


class Commands:
    """割り当てごとに、登録名で本体を呼ぶファイルを入れたフォルダを作り、会話のコマンドの PATH に加える。"""

    def __init__(self, config: "Config | None" = None) -> None:
        self.failures = list[str]()
        self._registered = dict[str, Command | None]()
        self._given = dict[str, list[Command]]()
        self._computer_use = set[str]()  # COMPUTER_USE を割り当てた実行元
        if config is None:
            return
        self._folder = config.place.runtime / "commands"
        if self._folder.exists():
            rmtree(self._folder)  # 前の起動の割り当てを残さない。
        self._registered, self.failures = check(config)
        try:
            if not isinstance(config.chat, dict):
                raise OSError("テーブルで指定してください")
            only(config.chat, ("commands",))
        except OSError as error:
            self.failures.append(f"chat: {error}")
        else:
            self.assign(CHAT, config.chat.get("commands", []), "chat.commands")

    def assign(self, to: str, names: object, where: str) -> None:
        """names は設定に書かれたまま。where は、誤りの理由に付ける場所。"""
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            self.failures.append(f"{where}: 登録名を文字列の配列で指定してください")
            return
        given = list[Command]()
        for name in dict.fromkeys(names):
            if name == COMPUTER_USE and name not in self._registered:  # 登録しようとした誤りは、ほかの名前と同じに外す。
                self._computer_use.add(to)
            elif name not in self._registered:
                self.failures.append(f"{where}: {name} は system.toml の commands に登録されていません")
            elif command := self._registered[name]:  # 登録の誤りは、check の理由で分かる。
                given.append(command)
        if given:
            folder = self._folder / to
            folder.mkdir(parents=True)
            for command in given:
                platform.forward(folder, command.name, command.path)
            self._given[to] = given

    def listing(self, role: str, number: str) -> str:
        """AI に伝える一覧。なければ空。"""
        return "\n\n".join(filter(None, (_describe(self._given.get(owner(role, number), [])),
                                        _COMPUTER_USE_NOTE if self.computer_use(role, number) else "")))

    def computer_use(self, role: str, number: str) -> bool:
        """COMPUTER_USE を使える会話か。役割と番号には、ランタイムが接続元から確かめたものを渡す。"""
        return owner(role, number) in self._computer_use

    @property
    def computer_use_assigned(self) -> bool:
        """COMPUTER_USE を使える会話があり得るか。パートナーの割り当ても済んだ後に調べる。"""
        return bool(self._computer_use)

    def supply(self, role: str, number: str, conversation: str) -> tuple[Path | None, Mapping[str, str]]:
        """会話のコマンドの PATH に加えるフォルダと、呼び出し元を見分けるための環境変数。認証には使えない。"""
        if not (to := owner(role, number)):
            return None, {}
        return (self._folder / to if to in self._given else None,
                {"SAGISAWA_ROLE_ID": to, "SAGISAWA_CONVERSATION_ID": conversation})


_COMPUTER_USE_NOTE = (f"【{COMPUTER_USE}】Windows のアプリを対象に、runtime_api の /computer_use/ を使えます。"
                      f"本人が許可したアプリでウインドウを撮影し、部品を読み取ったり操作したりできます。本人が裏の画面を開いていれば、その中でアプリを起動し、マウスとキーでも操作できます。使う前にガイドを読んでください。\nガイド: {_GUIDE}")


def _describe(commands: Iterable[Command]) -> str:
    rows = [dict(name=command.name, description=command.description, **({"guide": str(command.guide)} if command.guide else {}))
            for command in commands]
    return ("【外付けコマンド】shell では name の値をコマンド名として使えます。作業場所は問いません。guide があれば、必要に応じてそのファイルを読んでください。\n"
            + json.dumps(rows, ensure_ascii=False)) if rows else ""
