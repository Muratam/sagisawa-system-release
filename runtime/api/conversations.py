import base64
import re
from collections.abc import Mapping
from dataclasses import asdict
from functools import partial
from typing import cast

from runtime import Control, search
from runtime.adaptors.base import Unsupported
from runtime.arguments import read_query
from runtime.conversations.manager import AccessDenied, Conversations
from runtime.handover import begin, ready
from runtime.history import History, check_title
from runtime.partners import PARTNER
from runtime.peers.book import TooLarge
from runtime.roles import send
from runtime.store import StoreError
from .base import Error, Sender, Waiting, encode
from .spec import CALL_ID
from .validation import parse_numbers, parse_offset


def receipt(spot: Mapping[str, object]) -> dict[str, object]:
    """受け付けた発言の場所。"""
    return {f"{name}_id": value for name, value in spot.items()}


def _settings(calls: Conversations, identifier: str) -> dict[str, object]:
    chosen, status, models, choices = calls.settings(identifier)
    return {
        "conversation_id": identifier, "model": chosen.model, "effort": chosen.effort,
        "effective": {
            "model": status.model, "effort": status.effort, "context_used": status.context_used,
            "context_max": status.context_max, "limits": [limit.shown() for limit in status.limits],
        } if status else None,
        "models": None if models is None else [asdict(model) for model in models], "selection": choices,
    }


def handle(
    control: Control, operation: str, numbers: dict[str, str], body: dict[str, object], query: str,
) -> object:
    calls = control.conversations
    calls.reap()
    identifier = numbers.get("id", "")
    if operation == "conversations":
        if not query:
            return {"items": calls.histories()}
        if not re.fullmatch(f"ids={(one := CALL_ID['pattern'].strip('^$'))}(,{one})*", query):
            raise Error(400, "ids に会話 ID を指定してください。複数ならコンマで区切ります（例 ids=C1,A5）")
        return {"items": calls.histories(frozenset(query[4:].split(",")))}
    if operation == "conversation":
        return calls.history(identifier).detail()
    if operation == "messages":
        return {"items": calls.history(identifier).messages(parse_numbers(query))}
    if operation == "message":
        return calls.history(identifier).messages([int(numbers["message"])])[0]
    if operation in ("progress", "messageProgress"):
        return calls.history(identifier).progress(int(numbers["message"]) if operation == "messageProgress" else None)
    if operation == "settings":
        return _settings(calls, identifier)
    if operation == "prompt":
        return {"conversation_id": identifier, **calls.history(identifier).prompt()}
    if operation == "added":
        number = int(numbers["message"])
        return {"conversation_id": identifier, "message_id": number, "items": calls.history(identifier).added(number)}
    role, task = "anonymous" if operation == "startAnonymous" else cast(str, body.get("role", "")), cast(str, body.get("task_id", ""))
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
            number = cast(int, body["message_id"])
            step = calls.steer(identifier, number, cast(str, body["text"]))
            return {"conversation_id": identifier, "message_id": number, "step_id": step}
        if operation == "stopConversation":
            calls.stop_http(identifier)
            return calls.history(identifier).detail()
        return receipt(calls.post(identifier, cast(str, body["text"]), cast(list[str], body.get("file_ids", []))))
    except StoreError:
        raise
    except OSError:
        raise Error(503, "会話を起動できません") from None
    except RuntimeError:
        raise Error(409, "操作できる会話がありません") from None


def find(control: Control, query: str) -> Waiting:
    """クエリの誤りはここで断り、走査だけを操作ループの外で進める。"""
    calls = control.conversations
    try:
        given = search.prepare(read_query(query, {}, search.QUERY))
    except UnicodeError:
        raise Error(400, "クエリを UTF-8 として読み取れません。値を UTF-8 でパーセントエンコードしてください") from None
    except ValueError as error:
        raise Error(400, str(error)) from None
    histories = [calls.history(given["conversation_id"])] if "conversation_id" in given else calls.every()
    before = None
    if "cursor" in given:
        identifier, _, number = given["cursor"].partition("-")
        try:
            before = str(calls.history(identifier).messages([int(number)])[0]["received_at"]), identifier, int(number)
        except KeyError:
            raise Error(400, "cursor が指す発言が見つかりません。前の検索結果の next_cursor を指定してください") from None

    def work() -> tuple[int, bytes]:
        try:
            return 200, encode(search.search(histories, given, before))
        except Exception:
            return 500, encode({"error": "Internal Server Error"})

    return Waiting(work)


def detail(control: Control, operation: str, numbers: dict[str, str], query: str) -> object:
    """ツールの実行の、届いたままの入出力と、経過に載せきれなかった実行の一覧。"""
    history = control.conversations.history(numbers["id"])
    if operation == "steps":
        if query and not re.fullmatch("after=[0-9]{1,18}", query):
            raise Error(400, "after には 0 以上の整数を指定してください")
        number = int(numbers["message"])
        return {"conversation_id": history.id, "message_id": number, **history.hidden(number, int(query[6:] or 0))}
    offset = parse_offset(query)
    part = history.blob(numbers["blob"], offset) if operation == "blob" else history.execution(int(numbers["message"]), int(numbers["step"]), offset)
    data = cast(bytes, part["data"])
    return {**part, "data": base64.b64encode(data).decode(), "next_offset": offset + len(data)}


def send_message(control: Control, sender: History, body: dict[str, object]) -> object:
    calls = control.conversations
    calls.reap()
    to = cast(str, body["to"])
    if ":" in to and not to.startswith(f"{PARTNER}:"):
        if body.get("needs_user") is True:
            raise AccessDenied("needs_user を指定できるのは、統括からチャットかパートナーへの発言だけです")
        try:
            return control.peers.send(sender, to, cast(str, body["text"]), cast(str, body.get("about_request_id", "")))
        except TooLarge as error:
            raise Error(413, str(error)) from None
    if "about_request_id" in body:
        raise ValueError("about_request_id は別のホストへの続報に使います。手元の会話に送るときは省いてください")
    try:
        return receipt(send(calls, sender.id, to, cast(str, body["text"]),
                            partial(calls.start_http, provider=sender.provider),  # 起動する相手は送り元と同じ AI
                            needs_user=body.get("needs_user") is True))
    except OSError:
        raise Error(503, "会話を起動できません") from None
    except AccessDenied:
        raise
    except RuntimeError as error:
        raise Error(409, str(error)) from None


def entitle(sender: History, title: str) -> object:
    """自分の会話だけに付ける。記録だけの操作なので、再起動待ちでも断らず、断られた仕事として残さない。"""
    sender.entitle(check_title(title))
    return {"conversation_id": sender.id, "title": sender.detail()["title"]}


def respond(sender: History, needs_user: bool) -> object:
    """自分の返答に印を付けるだけなので、題名と同じく再起動待ちでも受け付ける。"""
    number, response = sender.respond(needs_user)
    return {"conversation_id": sender.id, "message_id": number, **({"response_metadata": response} if response else {})}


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
            begin(calls, cast(str, body["supervisor_id"]), control.start_successor)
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
