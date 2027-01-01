"""AI に渡す文書。機能ごとのフォルダに description.md・instructions.md・guide.md を、要るものだけ置く。

書き方と渡し方は docs/architecture.md の「AI に渡す文書」にある。どの会話に渡すかは、呼ぶ側が権限から決める。
"""
import os
import re
import sys
from collections.abc import Set
from dataclasses import dataclass
from pathlib import Path

from . import platform


def fit(text: str, traits: Set[str] = frozenset(), **values: str) -> str:
    """<!-- 名前 … --> から次の印までは、名前が全部当てはまる会話だけに渡す。!名前 は当てはまらないこと。<!-- end --> からは全員に渡す。

    名前は OS（platform.TRAITS）と traits。{{名前}} は values の値に置き換える。値の中の印と括弧は読まない。
    {{data}} に続くパスの区切りは OS に合わせる。一重の括弧は、API のパスや JSON の例に使う。
    """
    traits = {*platform.TRAITS, *traits}
    kept, given = list[str](), True
    for line in text.splitlines():
        if mark := re.fullmatch(r"<!-- ([a-z_! ]+) -->", line.strip()):
            given = mark[1] == "end" or all((name[0] != "!") == (name.lstrip("!") in traits) for name in mark[1].split())
        elif given:
            kept.append(line)
    values = {"python": f'{platform.CALL}"{sys.executable}"', **values}

    def fill(found: re.Match[str]) -> str:
        name, rest = found.groups()
        if name not in values:
            return found[0]
        return values[name] + (rest.replace("/", os.sep) if name == "data" else rest)

    return re.sub(r"\{\{([a-z_]+)\}\}([^\s`\"{]*)", fill, "\n".join(kept)).strip()


@dataclass(frozen=True)
class Documents:
    """1 つの機能の文書。ないものは空。"""
    description: str = ""
    instructions: str = ""
    guide: str = ""  # 絶対パス。中身は AI が読む。

    def fit(self, traits: Set[str] = frozenset(), **values: str) -> "Documents":
        if self.guide:
            values["guide"] = self.guide
        if description := fit(self.description, traits, **values):
            values["description"] = description
        return Documents(description, fit(self.instructions, traits, **values), self.guide)


def load(folder: Path) -> Documents:
    def read(name: str) -> str:
        path = folder / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    guide = folder / "guide.md"
    return Documents(read("description.md"), read("instructions.md"), str(guide) if guide.is_file() else "")
