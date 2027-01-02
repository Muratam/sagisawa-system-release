"""配信の API。"""
from collections.abc import Callable
from typing import Any, cast

from runtime import Control
from runtime.arguments import read_query
from runtime.conversations.manager import AccessDenied
from runtime.history import History
from runtime.owners import DRIVERS, Refused
from runtime.peers.relay import Failed
from runtime.steps import iso, now
from runtime.streaming import Asker
from runtime.streaming.history import FOLDER, sweep
from runtime.streaming.settings import COMPUTER_USE, CUTS, EVENTS, HISTORY, check, check_cut, fill
from runtime.streaming.texts import MISSING, UNASSIGNED, UNKNOWN, UNMADE, UNSAVED, UNWATCHED
from . import chrome
from .base import Error, Restarting, Sender, Waiting, decode, encode


_KINDS = {"audioStreaming": ("audio", "wav"), "clipStreaming": ("clip", "mp4"), "frameStreaming": ("images", "jpg")}  # 履歴から作るものと、拡張子


def parse(operation: str, data: bytes) -> dict[str, object]:
    return decode(data, check if operation == "putStreaming" else lambda found: check_cut(operation, found))


def parse_get(operation: str, query: str) -> dict[str, object]:
    """GET /streaming/events と GET /streaming/history のクエリ"""
    try:
        return read_query(query, *(EVENTS if operation == "streamingEvents" else HISTORY))
    except ValueError as error:
        raise Error(400, str(error)) from None


def authorize(control: Control, operation: str, body: dict[str, object], sender: Sender | None) -> None:
    """読み取りは、API を使えるすべての会話とユーザー。別のホストの会話と、確かめられない接続の書き込みは、dispatch が断っている。"""
    if operation in ("streaming", "streamingEvents"):
        return
    if operation in ("connectStreaming", "historyStreaming", *CUTS):  # 会話に見せてよいソースだけかは、manager が確かめる。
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
    if operation == "historyStreaming" or operation in CUTS and body.keys() != {"name"}:
        return _wait(lambda: _rewind(control, operation, name, body, cast(History, sender), reader))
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


def _rewind(control: Control, operation: str, name: str, body: dict[str, Any], sender: History, reader: bool | None) -> dict[str, object]:
    """履歴の操作"""
    manager, archive = control.streaming.manager, control.streaming.archive
    if operation == "historyStreaming":
        return archive.describe(name, reader)
    if operation == "markStreaming":
        return {"label": body["label"], "at": iso(manager.mark(name, body["label"], reader))}
    if operation == "holdStreaming":
        return archive.hold(name, body, reader)
    places, (kind, suffix) = control.conversations.places, _KINDS[operation]
    files, folder = archive.take(name, kind, body, reader), places.room(sender.role, sender.number) / FOLDER
    sweep(places.workspaces)
    try:
        shown = [{"path": chrome.store(data, suffix, folder), **about} for about, data in files]
    except OSError:
        raise Failed(503, UNSAVED) from None
    if kind == "audio":
        return {each: shown[0][each] for each in ("path", "start_at", "end_at")}
    if kind == "clip":
        return shown[0]
    frames = [{"path": each["path"], "width": each["width"], "height": each["height"], "at": each["start_at"]} for each in shown]
    return {"frames": frames} if "interval" in body else frames[0]


def _wait(work: Callable[[], dict[str, object]]) -> Waiting:
    def run() -> tuple[int, bytes]:
        try:
            return 200, encode(work())
        except Refused as error:
            return error.code, encode(error.body)

    return Waiting(run)
