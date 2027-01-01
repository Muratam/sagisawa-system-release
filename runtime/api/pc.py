"""PC 操作の管理の API（/pc/）。本人だけが使える。会話と、本人と確かめられない接続は、routes.py が本文を読む前に断る。"""
from collections.abc import Callable
from typing import Any

from runtime import Control
from runtime.arguments import check_fields, read_query
from runtime.chrome import Owner, Refused
from runtime.chrome.receivers import listing, resolve
from runtime.pc import refused
from runtime.pc.operations import FIELDS, QUERIES
from .base import Error, Waiting, decode, encode


def parse(operation: str, data: bytes, query: str) -> dict[str, Any]:
    if operation in QUERIES:
        try:
            return read_query(query, QUERIES[operation], {})
        except ValueError as error:
            raise Error(400, str(error)) from None
    return decode(data or b"{}", lambda body: check_fields(body, FIELDS[operation], {}, ""))


def _receiver(control: Control, to: str, *, windowed: bool = False) -> dict[str, str] | None:
    try:
        return resolve(control, "", to, windowed=windowed)
    except KeyError:
        raise refused("receiver") from None


def _run(control: Control, operation: str, number: str, given: dict[str, Any]) -> dict[str, object] | None:
    """応答。None なら、済んだ後の全体の状態を返す。"""
    pc, profile = control.pc, given.get("profile_id", "")
    match operation:
        case "pcReceivers":
            return listing(control, given["feature"])
        case "pcAnswer":
            pc.answer(number, given["revision"], given["answer"])
        case "pcChromePermissions":
            return pc.sites(profile)
        case "pcChromeSite":
            return pc.allow_site(profile, given["site"], given["level"])
        case "pcChromeDefault":
            return pc.allow_newcomer(profile, given["level"])
        case "pcChromeLookup":
            return pc.allow_lookup(profile, given["name"], given["choice"])
        case "pcChromeTabs":
            return pc.tabs(profile)
        case "pcChromeAssign":
            return pc.assign_tabs(profile, given["tab_ids"], _receiver(control, given["to"]))
        case "pcChromeUnstream":
            pc.stop_cast(profile, given["tab_id"])
        case "pcWindowsPermissions":
            return pc.apps()
        case "pcWindowsApp":
            return pc.allow_app(given["app_id"], given["level"])
        case "pcWindowsDefault":
            return pc.allow_new_apps(given["level"])
        case "pcWindows":
            return pc.windows()
        case "pcWindowsAssign":
            to = _receiver(control, given["to"], windowed=True)
            if to and (owner := Owner(*to["owner"].split("/"))).host:
                control.computer_use.welcome(owner)  # 動いている会話と分かるまで、担当を外させない。
            return pc.assign_windows(given["window_ids"], to)
        case "pcWindowsUnstream":
            pc.stop_streams()
        case _ if operation.startswith("pcBack"):
            pc.order_back(operation.removeprefix("pcBack").lower(), given)
        case _ if operation.startswith("pcChrome"):
            pc.switch_chrome(operation.removeprefix("pcChrome").lower(), profile)
        case _:
            pc.switch_program(operation.removeprefix("pcWindows").lower())
    return None


def handle(control: Control, operation: str, number: str, given: dict[str, Any]) -> object:
    if operation == "pcStatus":
        return control.pc.status()

    def run() -> tuple[int, bytes]:
        try:
            return 200, encode(_run(control, operation, number, given) or control.pc.status())
        except Refused as error:
            return error.code, encode(error.body)

    return Waiting(run)
