"""タブを渡せる会話。手元と、つないだ別のホストの、今使えるチャットとパートナー。

拡張の画面に出す一覧と、会話が渡す先の確認の両方に使う。別のホストの応答を待つので、操作ループの外で呼ぶ。
"""
import json
from collections.abc import Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from runtime.peers.relay import Failed

from . import DRIVERS, Owner

if TYPE_CHECKING:
    from runtime import Control

USER = "user"  # 渡す先が会話ではなく本人


def _begin(control: "Control", host: str) -> Callable[[], dict[str, Any]]:
    """画面が読むのと同じ、今の会話の一覧を読み始める。host が空なら手元。戻り値を呼ぶと、届くまで待つ。"""
    calls = control.conversations
    if not host:
        return lambda: {"conversations": calls.overview(None)[1], **calls.partners.listing()}
    wait = control.peers.read(host, "/api/v1/overview", "", None)

    def read() -> dict[str, Any]:
        try:
            code, data = wait()
        except Failed as error:
            raise Failed(503, str(error)) from None  # 読めなかっただけで、まだ何も渡していない。
        if code != 200:
            raise Failed(503, f"{host} の会話を確かめられません")
        found: dict[str, Any] = json.loads(data)
        return found

    return read


def _pick(host: str, overview: dict[str, Any]) -> dict[str, tuple[dict[str, str], str]]:
    """会話の番号ごとの、拡張に渡す形と、最後に動いた時刻。終わった会話と、アーカイブした会話は除く。"""
    names = {row["conversation"]: row["name"] for row in overview.get("partners", ())}
    result = dict[str, tuple[dict[str, str], str]]()
    for each in overview["conversations"]:
        if each["role"] in DRIVERS and each["running"] and not each["archived"]:
            owner = Owner(host, each["id"], each["link"])
            result[each["id"]] = {"owner": str(owner), **owner.names(each["role"], names.get(each["id"]) or each["title"] or "")}, each["active_at"] or ""
    return result


def listing(control: "Control", grouped: list[dict[str, str]]) -> list[dict[str, str]]:
    """本人が選べる会話。今グループのある会話（grouped。形は戻り値と同じ）、ほかの会話の最近動いた順。

    終わった会話のグループは残っているので除く。読めないホストの会話は、確かめられないので、grouped にあるものだけを出す。
    """
    started = list[tuple[str, Callable[[], dict[str, Any]]]]()
    for host in ("", *control.conversations.peer_names):
        with suppress(Failed):
            started.append((host, _begin(control, host)))
    found, known = list[tuple[dict[str, str], str]](), set[str]()
    for host, read in started:
        with suppress(Failed):
            found += _pick(host, read()).values()
            known.add(host)
    usable = {each["owner"]: each for each, _ in sorted(found, key=lambda pair: pair[1], reverse=True)}
    first = {each["owner"]: usable.get(each["owner"], each) for each in grouped
             if each["owner"] in usable or each["owner"].partition("/")[0] not in known}
    return list({**first, **usable}.values())


def resolve(control: "Control", home: str, to: str) -> dict[str, str] | None:
    """会話が指定した渡す先。本人なら None、使える会話がなければ KeyError。home は、ホスト名を省いたときのホスト（渡す会話のあるホスト。空なら手元）。"""
    if to == USER:
        return None
    name, _, number = to.rpartition(":")
    host = home
    if name:
        if (away := control.peers.host(name)) is None:
            raise KeyError(to)
        host = name if away else ""
    return _pick(host, _begin(control, host)())[number][0]
