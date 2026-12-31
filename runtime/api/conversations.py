import base64
import re
from dataclasses import asdict
from functools import partial
from typing import cast

from runtime import Control
from runtime.adaptors.base import Unsupported
from runtime.conversations.manager import AccessDenied, Conversations
from runtime.details import BLOB
from runtime.handover import begin, ready
from runtime.history import History, check_title
from runtime.partners import PARTNER
from runtime.peers.book import TooLarge
from runtime.roles import send
from runtime.store import StoreError
from .base import Error, Sender
from .spec import CALL_ID
from .validation import parse_numbers


def _settings(calls: Conversations, identifier: str) -> dict[str, object]:
    chosen, status, models, choices = calls.settings(identifier)
    return {
        "conversation": identifier, "model": chosen.model, "effort": chosen.effort,
        "current": {
            "model": status.model, "effort": status.effort, "context_used": status.context_used,
            "context_max": status.context_max, "limits": [asdict(limit) for limit in status.limits],
        } if status else None,
        "models": None if models is None else [asdict(model) for model in models], "choices": choices,
    }


def handle(
    control: Control, operation: str, identifier: str, body: dict[str, object], query: str,
) -> object:
    calls = control.conversations
    calls.reap()
    if operation == "conversations":
        if not query:
            return calls.histories()
        if not re.fullmatch(f"id={(one := CALL_ID['pattern'].strip('^$'))}(,{one})*", query):
            raise Error(400, "id は会話の番号をコンマで区切って指定してください")
        return calls.histories(frozenset(query[3:].split(",")))
    if operation == "conversation":
        return calls.history(identifier).detail()
    if operation == "messages":
        return calls.history(identifier).messages(parse_numbers(query))
    if operation == "progress":
        if query and not re.fullmatch(r"message=[1-9][0-9]{0,18}", query):
            raise Error(400, "message は発言の番号です")
        return calls.history(identifier).progress(int(query[8:]) if query else None)
    if operation == "settings":
        return _settings(calls, identifier)
    if operation == "prompt":
        return {"conversation": identifier, **calls.history(identifier).prompt()}
    if operation == "added":
        if not re.fullmatch(r"message=[1-9][0-9]{0,18}", query):
            raise Error(400, "message に発言の番号を指定してください")
        number = int(query[8:])
        return {"conversation": identifier, "message": number, "texts": calls.history(identifier).added(number)}
    role, task = "anonymous" if operation == "startAnonymous" else cast(str, body.get("role", "")), cast(str, body.get("task", ""))
    model, effort = cast(str, body.get("model", "")), cast(str, body.get("effort", ""))
    try:
        if operation == "archive":
            calls.archive(identifier, body["archived"] is True)
            return calls.history(identifier).detail()
        if operation == "reside":
            calls.reside(identifier, body["resident"] is True)
            return calls.history(identifier).detail()
        if operation in ("startConversation", "startAnonymous"):
            try:
                return calls.start_http(role, task, provider=cast(str, body["provider"]), model=model, effort=effort,
                                        title=check_title(cast(str, body["title"])) if "title" in body else "",
                                        instructions=cast(str, body.get("instructions", "")),
                                        tools=frozenset(cast(list[str], body.get("tools", [])))).detail()
            except Unsupported as error:
                raise Error(400, str(error)) from None
        if operation == "resumeConversation":
            return calls.resume_http(identifier, model=model, effort=effort).detail()
        if operation == "choose":
            if not (model or effort):
                raise Error(400, "model か effort を指定してください")
            calls.choose(identifier, model, effort)
            return _settings(calls, identifier)
        if operation == "steer":
            number = cast(int, body["message"])
            step = calls.steer(identifier, number, cast(str, body["text"]))
            return {"conversation": identifier, "message": number, "step": step}
        if operation == "stopConversation":
            calls.stop_http(identifier)
            return calls.history(identifier).detail()
        return calls.post(identifier, cast(str, body["text"]), cast(list[str], body.get("files", [])))
    except StoreError:
        raise
    except OSError:
        raise Error(503, "会話を起動できません") from None
    except RuntimeError:
        raise Error(409, "操作できる会話がありません") from None


def detail(control: Control, operation: str, identifier: str, query: str) -> object:
    """ツールの実行の、届いたままの入出力。"""
    history = control.conversations.history(identifier)
    number, offset = "[1-9][0-9]{0,17}", "offset=([0-9]{1,18})"
    if operation == "details":
        if not (found := re.fullmatch(f"message=({number})&after=([0-9]{{1,18}})", query)):
            raise Error(400, "message と after を番号で指定してください")
        return {"conversation": identifier, **history.hidden(int(found[1]), int(found[2]))}
    if found := re.fullmatch(f"message=({number})&step=({number})&{offset}", query):
        part = history.execution(int(found[1]), int(found[2]), int(found[3]))
    elif found := re.fullmatch(f"blob=({BLOB})&{offset}", query):
        part = history.blob(found[1], int(found[2]))
    else:
        raise Error(400, "message・step・offset か、blob・offset を指定してください")
    data = cast(bytes, part["data"])
    return {**part, "data": base64.b64encode(data).decode(), "next_offset": int(found[found.lastindex or 0]) + len(data)}


def send_message(control: Control, sender: History, body: dict[str, object]) -> object:
    calls = control.conversations
    calls.reap()
    to = cast(str, body["to"])
    if ":" in to and not to.startswith(f"{PARTNER}:"):
        if body.get("needs_user") is True:
            raise AccessDenied("needs_user を指定できるのは、統括からチャットかパートナーへの発言だけです")
        try:
            return control.peers.send(sender, to, cast(str, body["text"]), cast(str, body.get("about", "")))
        except TooLarge as error:
            raise Error(413, str(error)) from None
    if "about" in body:
        raise ValueError("about を指定できるのは、別のホストへの依頼だけです")
    try:
        return send(calls, sender.id, to, cast(str, body["text"]),
                    partial(calls.start_http, provider=sender.provider),  # 起動する相手は送り元と同じ AI
                    needs_user=body.get("needs_user") is True)
    except OSError:
        raise Error(503, "会話を起動できません") from None
    except AccessDenied:
        raise
    except RuntimeError as error:
        raise Error(409, str(error)) from None


def entitle(sender: History, title: str) -> object:
    """自分の会話だけに付ける。記録だけの操作なので、再起動待ちでも断らず、断られた仕事として残さない。"""
    sender.entitle(check_title(title))
    return {"conversation": sender.id, "title": sender.detail()["title"]}


def respond(sender: History, needs_user: bool) -> object:
    """自分の返答に印を付けるだけなので、題名と同じく再起動待ちでも受け付ける。"""
    number, response = sender.respond(needs_user)
    return {"conversation": sender.id, "message": number, **({"response_metadata": response} if response else {})}


def supervise(control: Control, operation: str, body: dict[str, object], sender: Sender | None) -> object:
    calls = control.conversations
    calls.reap()
    if operation == "ready":
        assert isinstance(sender, History)
        ready(calls, sender)
        return calls.state()[1]
    if operation == "chooseNext":
        calls.choose_next(cast(str, body["provider"]))
        return calls.state()[1]
    try:
        if operation == "handover":
            begin(calls, cast(str, body["supervisor"]), control.start_successor)
        else:
            assert operation == "brief"
            calls.brief(http=True)
    except OSError:
        raise Error(503, "会話を起動できません") from None
    except AccessDenied:
        raise
    except RuntimeError as error:
        raise Error(409, str(error)) from None
    return calls.state()[1]
