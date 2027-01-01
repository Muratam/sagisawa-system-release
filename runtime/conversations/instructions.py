import json
from collections.abc import Collection, Sequence, Set
from dataclasses import replace
from pathlib import Path

from ..adaptors.base import SHELL, WEB
from ..chrome import DRIVERS
from ..commands import Command
from ..documents import Documents, load
from ..history import History
from ..notices import ROLES
from ..partners import PARTNER
from ..places import Places
from ..projects import Setup

_CODE = Path(__file__).resolve().parents[2]
_PROMPTS = _CODE / "runtime" / "prompts"
_LISTING = "<!-- listing -->\n"  # runtime_api の instructions.md を、前半（役割と一緒に渡す）と後半（一覧。変わると知らせる）に分ける印


class Prompts:
    """このホストの会話に渡す指示文。linked はつなぐ別のホストの名前、host はこのホストの名前。"""

    def __init__(self, data: Path, linked: Sequence[str] = (), host: str = "") -> None:
        self._traits = frozenset({"link"} if linked else ())
        self._values = {"data": str(data), "peers": "・".join(linked), "host": host}

    def _fit(self, found: Documents, traits: Set[str], **values: str) -> Documents:
        return found.fit(self._traits | traits, **self._values, **values)

    def _runtime(self, part: int, traits: Set[str], **values: str) -> str:
        found = load(_PROMPTS / "runtime_api")
        return self._fit(replace(found, instructions=found.instructions.split(_LISTING)[part]), traits, **values).instructions

    def role(self, role: str, allowed: frozenset[str]) -> str:
        """役割の指示とランタイムの操作。"""
        if role not in ROLES:
            raise ValueError("不明な役割です")
        if role == "reviewer" and not allowed <= SHELL | WEB:
            raise ValueError("レビュワーにはシェル MCP と Web だけを許可できます")
        traits = {role, *allowed}
        duties = Documents(instructions=(_CODE / "roles" / f"{role}.md").read_text(encoding="utf-8"))
        prompts = [self._fit(duties, traits).instructions]
        if role != "reviewer":  # レビュワーには専用の指示で GET だけを案内する。
            prompts.append(self._runtime(0, traits))
        if role == PARTNER:  # 共通の指示、役割、人格の順にする。人格は後で足す。
            prompts.reverse()
        return "\n\n".join(prompts)

    def listing(self, setup: Setup, role: str, allowed: Collection[str],
                commands: Sequence[Command] = (), computer_use: bool = False) -> str:
        """登録プロジェクト、外付けコマンド、PC 操作の案内と、機能ごとの常設の指示。まとめて比べ、変わったときだけ知らせる。"""
        names = list[str]()
        if role in DRIVERS and "shell" in allowed:
            names = ["chrome", *(["computer_use"] if computer_use else []), "streaming"]
        traits = {role, *allowed, *(["commands"] if commands else []), *(["pc", *names] if names else [])}
        projects = [p for p in setup.projects if role == "supervisor" or p["name"] not in setup.subprojects]
        given = [(command.name, self._fit(command.documents, traits)) for command in commands]
        rows = [dict(name=name, description=found.description, **({"guide": found.guide} if found.guide else {}))
                for name, found in given]
        features = [self._fit(load(_PROMPTS / name), traits) for name in names]
        text = self._runtime(
            1, traits, projects=json.dumps(projects, ensure_ascii=False), commands=json.dumps(rows, ensure_ascii=False),
            features="\n".join(f"- {found.description}" + (f"　`{found.guide}`" if found.guide else "")
                               for found in features if found.description))
        return "\n\n".join(filter(None, (text, *(found.instructions for _, found in given), *(found.instructions for found in features))))


def duty(history: History, places: Places) -> str:
    """担当と保存先。保存先は、HTTP の会話にだけ伝える。"""
    text = f"\n\n担当: {ROLES[history.role]} {history.number}"
    if not history.http:
        return text
    if history.role == "worker":
        return text + (f"\n残すもの: {places.kept(history.role, history.number)}"
                       f"\n消してよいもの（作業場所）: {places.room(history.role, history.number)}")
    return f"{text}\n作業場所: {places.room(history.role, history.number)}"
