"""タブやウインドウを渡せる会話。手元と、つないだ別のホストの、今使えるチャットとパートナー。

本人の画面（/pc/）に出す一覧と、渡す先の確認の両方に使う。別のホストの応答を待つので、操作ループの外で呼ぶ。
"""
import json
from collections.abc import Callable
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
        return lambda: {"conversations": calls.overview(None)[1], "partners": calls.partners.rows()}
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


def _accepts(control: "Control", host: str, windowed: bool) -> bool:
    """host の会話に渡せるか。ウインドウ（windowed）は、操作を受け付ける相手だけ。"""
    return not windowed or not host or host in control.computer_use.accepted


def _pick(control: "Control", host: str, overview: dict[str, Any], windowed: bool) -> dict[str, tuple[dict[str, str], str]]:
    """会話の番号ごとの、操作先に渡す形と、最後に動いた時刻。終わった会話と、アーカイブした会話は除く。ウインドウ（windowed）なら、手元の割り当てのない会話も除く。"""
    assigned = control.conversations.commands.computer_use
    names = {row["conversation_id"]: row["name"] for row in overview["partners"]}
    result = dict[str, tuple[dict[str, str], str]]()
    for each in overview["conversations"]:
        if each["role"] in DRIVERS and each["running"] and not each["archived"] and (not windowed or host or assigned(each["role"], each["partner_id"] or "")):
            owner = Owner(host, each["id"], each["link"])
            result[each["id"]] = {"owner": str(owner), **owner.names(each["role"], names.get(each["id"]) or each["title"] or "")}, each["active_at"] or ""
    return result


def listing(control: "Control", feature: str) -> dict[str, object]:
    """本人が選べる会話。最近動いた順。feature が computer_use なら、手元は割り当てた会話、別のホストは操作を受け付ける相手の会話だけ。読めないホストは、名前だけを返す。"""
    windowed = feature == "computer_use"
    started, lost = list[tuple[str, Callable[[], dict[str, Any]]]](), list[str]()
    for host in ("", *(peer for peer in control.conversations.peer_names if _accepts(control, peer, windowed))):
        try:
            started.append((host, _begin(control, host)))
        except Failed:
            lost.append(host)
    found = list[tuple[dict[str, object], str]]()
    for host, read in started:
        try:
            picked = _pick(control, host, read(), windowed)
        except Failed:
            lost.append(host)
            continue
        place = host or control.name
        found += [({"id": f"{place}:{number}", "host": place, "conversation_id": number, "name": receiver["who"]}, at) for number, (receiver, at) in picked.items()]
    return {"items": [each for each, _ in sorted(found, key=lambda pair: pair[1], reverse=True)], "unavailable_hosts": lost}


def resolve(control: "Control", home: str, to: str, *, windowed: bool = False) -> dict[str, str] | None:
    """渡す先。本人なら None、使える会話がなければ KeyError。home は、ホスト名を省いたときのホスト（渡す会話のあるホスト。空なら手元）。windowed は、ウインドウを渡すか。"""
    if to == USER:
        return None
    name, _, number = to.rpartition(":")
    host = home
    if name == control.name:
        host = ""
    elif name:
        if not control.peers.host(name) or not _accepts(control, name, windowed):
            raise KeyError(to)
        host = name
    return _pick(control, host, _begin(control, host)(), windowed)[number][0]
