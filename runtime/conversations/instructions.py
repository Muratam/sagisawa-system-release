import json
import os
import re
import sys
from collections.abc import Sequence, Set
from pathlib import Path

from .. import platform
from ..adaptors.base import SHELL, WEB
from ..chrome import DRIVERS
from ..history import History
from ..notices import ROLES
from ..partners import PARTNER
from ..places import Places
from ..projects import Setup


_ROLES = Path(__file__).resolve().parents[2] / "roles"
_PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


def role_instructions(role: str, allowed: frozenset[str], data: Path, linked: Sequence[str] = (), name: str = "") -> str:
    """役割の指示とランタイムの操作。linked はつなぐ別のホストの名前、name はこのホストの名前。"""
    if role not in ROLES:
        raise ValueError("不明な役割です")
    if role == "reviewer" and not allowed <= SHELL | WEB:
        raise ValueError("レビュワーにはシェル MCP と Web だけを許可できます")
    prompts = [(_ROLES / f"{role}.md").read_text(encoding="utf-8")]
    if role != "reviewer":  # レビュワーには専用の指示で GET だけを案内する。
        prompts.append((_PROMPTS / "runtime.md").read_text(encoding="utf-8"))
    if role in DRIVERS:
        prompts.append((_PROMPTS / "chrome.md").read_text(encoding="utf-8"))
    if role == PARTNER:  # 共通の指示、役割、人格の順にする。人格は後で足す。
        prompts.append(prompts.pop(0))
    text = _fit("\n".join(prompts), data, {role, *allowed, *(["link"] if linked else []), *(["chrome"] if role in DRIVERS else [])}).strip()
    return text.replace("{{peers}}", "・".join(linked)).replace("{{host}}", name)


def _fit(prompt: str, data: Path, traits: Set[str] = frozenset()) -> str:
    """<!-- 名前 … --> から次の印までは、名前が全部当てはまる会話だけに渡す。<!-- end --> からは全員に渡す。
    名前は OS（platform.TRAITS）と、traits にある役割・許可したツール・link（別のホストとつなぐとき）・chrome（Chrome を操作できる役割）。
    {{data}} は保存先、{{python}} はコマンドに置き換える。一重の括弧は、API のパスや JSON の例に使う。
    """
    kept, given = list[str](), True
    for line in prompt.splitlines(keepends=True):
        if mark := re.fullmatch(r"<!-- ([a-z_ ]+) -->", line.strip()):
            given = mark[1] == "end" or {*mark[1].split()} <= {*platform.TRAITS, *traits}
        elif given:
            kept.append(line)
    text = re.sub(r"\{\{data\}\}([^\s`\"]*)", lambda found: str(data) + found[1].replace("/", os.sep), "".join(kept))
    return text.replace("{{python}}", f'{platform.CALL}"{sys.executable}"')


def listing(setup: Setup, role: str) -> str:
    if role == "supervisor":
        intro = "全登録プロジェクトを掲載しています。"
        listed = setup.projects
    else:
        intro = "よく使うプロジェクトのみ掲載しています。全登録プロジェクトは runtime_api /projects で取得できます。"
        listed = tuple(p for p in setup.projects if p["name"] not in setup.subprojects)
    return (f"【登録プロジェクト】{intro}"
            "依頼に該当するものだけ、作業前に guide の案内を読んでください。読む権限がなければその旨を伝えてください。\n"
            + json.dumps(listed, ensure_ascii=False))


def duty(history: History, places: Places) -> str:
    """担当と保存先。保存先は、HTTP の会話にだけ伝える。"""
    text = f"\n\n担当: {ROLES[history.role]} {history.number}"
    if not history.http:
        return text
    if history.role == "worker":
        return text + (f"\n残すもの: {places.kept(history.role, history.number)}"
                       f"\n消してよいもの（作業場所）: {places.room(history.role, history.number)}")
    return f"{text}\n作業場所: {places.room(history.role, history.number)}"
