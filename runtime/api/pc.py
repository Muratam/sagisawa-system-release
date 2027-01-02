"""PC 操作の管理の API（/pc/）。ユーザーだけが使える。会話と、ユーザーと確かめられない接続は、routes.py が本文を読む前に断る。"""
from collections.abc import Callable
from typing import Any

from runtime import Control
from runtime.arguments import check_fields, read_query
from runtime.owners import Refused
from runtime.pc import refused
from runtime.pc.operations import FIELDS, QUERIES
from runtime.receivers import listing, resolve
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
        case "pcChromeIcons":
            return pc.site_icons(profile)
        case "pcChromeSite":
            return pc.allow_site(profile, given["site"], given["level"])
        case "pcChromeDefault":
            return pc.allow_newcomer(profile, given["level"])
        case "pcChromeLookup":
            return pc.allow_lookup(profile, given["name"], given["choice"])
        case "pcChromeAttach":
            return pc.allow_lookup(profile, "attach", given["choice"])
        case "pcChromeTabs":
            return pc.tabs(profile)
        case "pcChromeAssign":
            return pc.assign_tabs(profile, given["tab_ids"], _receiver(control, given["to"]))
        case "pcChromeUnstream":
            pc.stop_cast(profile, given["tab_id"])
        case "pcComputerUsePermissions":
            return pc.app_permits()
        case "pcComputerUseIcons":
            return pc.app_icons()
        case "pcComputerUseApp":
            return pc.allow_app(given["app_id"], given["level"])
        case "pcComputerUseDefault":
            return pc.allow_new_apps(given["level"])
        case "pcComputerUseLookup":
            return pc.allow_app_lookup(given["name"], given["choice"])
        case "pcComputerUseAttach":
            return pc.allow_app_lookup("attach", given["choice"])
        case "pcComputerUseApps":
            return pc.apps()
        case "pcComputerUseAssign":
            return pc.assign_apps(given["window_ids"], _receiver(control, given["to"], windowed=True))
        case "pcComputerUseUnstream":
            pc.stop_streams()
        case _ if operation.startswith("pcChildSession"):
            pc.order_child_session(operation.removeprefix("pcChildSession").lower(), given)
        case _ if operation.startswith("pcChrome"):
            pc.switch_chrome(operation.removeprefix("pcChrome").lower(), profile)
        case _:
            pc.switch_program(operation.removeprefix("pcComputerUse").lower())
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
