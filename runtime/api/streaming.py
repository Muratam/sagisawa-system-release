"""配信の API。"""
from collections.abc import Callable
from typing import cast

from runtime import Control
from runtime.arguments import read_query
from runtime.chrome import DRIVERS, Refused
from runtime.conversations.manager import AccessDenied
from runtime.history import History
from runtime.peers.relay import Failed
from runtime.steps import now
from runtime.streaming import Asker
from runtime.streaming.settings import COMPUTER_USE, EVENTS, check, fill
from runtime.streaming.texts import MISSING, UNASSIGNED, UNKNOWN, UNMADE, UNSAVED, UNWATCHED
from . import chrome
from .base import Error, Restarting, Sender, Waiting, decode, encode


def parse(data: bytes) -> dict[str, object]:
    return decode(data, check)


def parse_get(query: str) -> dict[str, object]:
    """GET /streaming/events のクエリ"""
    try:
        return read_query(query, *EVENTS)
    except ValueError as error:
        raise Error(400, str(error)) from None


def authorize(control: Control, operation: str, body: dict[str, object], sender: Sender | None) -> None:
    """読み取りは、API を使えるすべての会話と本人。別のホストの会話と、確かめられない接続の書き込みは、dispatch が断っている。"""
    if operation in ("streaming", "streamingEvents"):
        return
    if operation in ("connectStreaming", "frameStreaming"):  # 会話に見せてよいソースだけかは、manager が確かめる。
        if not (sender is None and operation == "connectStreaming" or isinstance(sender, History) and sender.role in DRIVERS):
            raise AccessDenied(UNWATCHED)
        return
    if sender is None and operation == "destroyStreaming":
        return
    if not isinstance(sender, History) or sender.role not in DRIVERS:
        raise AccessDenied(UNMADE)
    if operation == "putStreaming":
        if control.restarting:
            raise Restarting()
        windows = cast(list[dict[str, dict[str, object]]], body["windows"])
        if any(each["capture"]["type"] == COMPUTER_USE for each in windows) and not control.conversations.commands.computer_use(sender.role, sender.number):
            raise AccessDenied(UNASSIGNED)


def handle(control: Control, operation: str, body: dict[str, object], sender: Sender | None) -> object:
    manager = control.streaming.manager
    if operation == "streaming":
        return {"items": manager.listing()}
    name = cast(str, body["name"])
    if operation == "streamingEvents":
        after = cast("str | None", body.get("after"))
        return _wait(lambda: manager.events(name, int(after) if after else None))
    if operation == "putStreaming":
        assert isinstance(sender, History)
        settings = fill(body)
        for host in (settings["compositor"], *(each["capture"]["host"] for each in settings["windows"])):
            if host != control.name and not control.peers.host(host):
                raise Error(404, UNKNOWN.format(host=host))
        driver = chrome.identify(control, sender)
        try:
            manager.put(settings, Asker(driver.conversation, driver.role, driver.link, driver.title))
        except Failed as error:
            raise Error(error.code, str(error)) from None

        def settle() -> tuple[int, bytes]:
            try:
                return 200, encode(manager.settle(name))
            except KeyError:  # 待つ間に破棄された。
                return 404, encode({"error": MISSING})

        return Waiting(settle)
    if operation == "destroyStreaming":
        try:
            manager.destroy(name)
        except KeyError:
            raise Error(404, MISSING) from None
        return {"name": name}
    reader = control.conversations.commands.computer_use(sender.role, sender.number) if isinstance(sender, History) else None
    if operation == "frameStreaming":
        assert isinstance(sender, History)
        room = control.conversations.places.room(sender.role, sender.number)

        def take() -> dict[str, object]:
            found = {**manager.frame(name, reader), "format": "jpg", "at": now()}
            try:
                chrome.keep(found, room / "streaming")
            except OSError:
                raise Failed(503, UNSAVED) from None
            return found

        return _wait(take)
    offer = cast("str | None", body.get("offer"))

    def connect() -> dict[str, object]:
        if offer is None:
            manager.admit(name, reader)
        return {"ice_servers": [], "answer": offer and manager.connect(name, offer, reader)}

    return _wait(connect)


def _wait(work: Callable[[], dict[str, object]]) -> Waiting:
    def run() -> tuple[int, bytes]:
        try:
            return 200, encode(work())
        except Refused as error:
            return error.code, encode(error.body)

    return Waiting(run)
