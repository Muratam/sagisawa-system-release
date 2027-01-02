"""computer_use の API。使える会話かは、routes.py が先に確かめる。"""
import json
from base64 import b64decode
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

from runtime import Control
from runtime.computer_use import refusal
from runtime.computer_use.operations import check, parse_query
from runtime.computer_use.shape import sent, shown
from runtime.computer_use.texts import ERRORS, OLD, placed
from runtime.history import History
from runtime.owners import Owner, Refused, holder
from runtime.peers.relay import Failed
from runtime.receivers import resolve
from . import chrome
from .base import Driver, Guest, Sender, Waiting, decode, encode
from .spec import WINDOWS

Answer = tuple[int, dict[str, Any]]
_TITLE = 40  # 別のホストの会話の題名を、ユーザーの画面に出す長さ


def parse(operation: str, data: bytes) -> dict[str, object]:
    return decode(data, lambda body: check(WINDOWS[operation], body))


def parse_get(operation: str, query: str) -> dict[str, object]:
    return chrome.examined(lambda: parse_query(_name(operation), query))


def _name(operation: str) -> str:
    return WINDOWS.get(operation) or operation.removeprefix("computerUse").lower()


def who(driver: Driver) -> str:
    """ユーザーの画面に出す、依頼元の会話。

    別のホストの会話の題名は、相手が決めた文なので、画面の説明やホストの名前と紛れないように、短い 1 行にして括弧に入れる。
    """
    if not driver.host:
        return Owner("", driver.conversation, driver.link).names(driver.role, driver.title)["who"]
    title = "".join(each if each.isprintable() else " " for each in driver.title).translate(str.maketrans("「」｢｣", "『』『』")).strip()
    return f"{driver.host}:{driver.conversation}" + (f"「{title[:_TITLE]}{'…' * (len(title) > _TITLE)}」" if title else "")


def drive(control: Control, chat: History, operation: str, body: dict[str, object], send: Callable[[str], Answer], *, host: str = "") -> Waiting:
    """手元の会話からの操作。結果が届いたかを残し、画像を保存するのは、窓がどのホストにあっても、会話のあるここで行う。send は、ユーザーに尋ねるときの番号を渡し、応答を待つ処理。"""
    name, doubts = _name(operation), control.computer_use.doubts
    room = control.conversations.places.room(chat.role, chat.number)
    mark = ""

    def run() -> tuple[int, bytes]:
        nonlocal mark
        if (begun := doubts.begin(chat.id, host, name, body)) is None:
            refused = refusal(name, *ERRORS["repeated"], "repeated", "stopped")
            code, result = refused.code, refused.body
        else:
            mark = begun
            with control.requests.asking(chat) as request:
                code, result = send(request)
                result = control.requests.note(chat, "computer_use", host, name, result)
        _keep_icons(result, room / "computer_use/icons")
        chrome.keep(result, room / "computer_use")  # batch は、止まっても済んだ分の画像を返す。保存に失敗すれば、結果は届かない。
        if result.get("state") != "unknown":
            doubts.settle(chat.id, mark)
        return code, encode(result)

    return Waiting(run, lambda: doubts.miss(chat.id, mark))


def _keep_icons(result: dict[str, Any], folder: Path) -> None:
    """インストール済みのアプリのアイコンを保存し、パスに置き換える。同じ絵は 1 つのファイルにする。"""
    for each in result.get("items", ()):
        if icon := each.get("icon"):
            data = b64decode(icon)
            path = folder / f"{sha256(data).hexdigest()[:16]}.png"
            if not path.exists():
                folder.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            each["icon"] = str(path)


def _hold(result: dict[str, Any], owner: Owner, name: str) -> dict[str, Any]:
    """応答の中のウインドウの担当を、API の形にする。"""
    for each in (result, *result.get("items", ()), *result.get("results", ())):
        if "holder" in each:
            each["holder"] = holder(each["holder"], owner, name)
    return result


def fetch(operation: str, host: str, wait: Callable[[], tuple[int, bytes]]) -> Answer:
    """別のホストの応答。操作プログラムに届く前に断られたか、応答が途切れたときも、手元と同じ形にそろえる。"""
    try:
        code, data = wait()
        result: dict[str, Any] = json.loads(data)
    except Failed as error:
        code, result = error.code, {"error": str(error)}
    if code == 200:
        return code, result
    if "reason" in result:
        return code, {**result, "error": placed(result["error"], host)}
    refused = refusal(_name(operation), code, result["error"], "peer", "unknown" if code in (500, 502, 504) else "stopped")
    return refused.code, refused.body


def fetch_status(host: str, wait: Callable[[], tuple[int, bytes]]) -> tuple[int, bytes]:
    """別のホストの接続の状態。受け付ける版なら、どの相手にも答える。断るのは、別のホストに答えない古い版。"""
    code, data = wait()
    if code in (403, 404):
        raise Failed(503, OLD.format(peer=host))
    result = json.loads(data)
    if code == 200 and result["reason"]:
        result["reason"] = placed(result["reason"], host)
    return code, encode(result)


def handle(control: Control, operation: str, body: dict[str, object], sender: Sender | None) -> object:
    if operation == "computerUseStatus":
        return control.computer_use.status(sender.host if isinstance(sender, Guest) else "")
    driver = chrome.identify(control, sender) if isinstance(sender, History) else sender
    assert isinstance(driver, Driver)
    owner = Owner(driver.host, driver.conversation, driver.link)

    def given(name: str) -> dict[str, Any]:
        found = sent(body)
        if name == "handover":
            try:
                found["to"] = resolve(control, driver.host, found["to"], windowed=True)
            except KeyError:
                raise refusal(name, *ERRORS["receiver"], "receiver", "stopped") from None
            except Failed as error:
                raise refusal(name, error.code, str(error), "peer", "stopped") from None
        return found

    def ask(request: str) -> Answer:
        try:
            name = _name(operation)
            return 200, _hold(shown(name, control.computer_use.ask(owner, who(driver), name, given(name), request)), owner, control.name)
        except Refused as error:
            return error.code, _hold(shown("refused", error.body), owner, control.name)

    if isinstance(sender, History):
        return drive(control, sender, operation, body, ask)

    def answer() -> tuple[int, bytes]:
        code, result = ask(driver.request)
        return code, encode(result)

    return Waiting(answer)  # 画像は応答に入れたまま返し、会話のあるホストが保存する。
