import base64
from typing import cast

from runtime import Control, browse
from runtime.conversations.manager import AccessDenied
from runtime.history import History
from runtime.store import StoreError
from .base import Error, Guest, Sender, Waiting, encode
from .validation import parse_offset


def handle(
    control: Control, operation: str, identifier: str, body: dict[str, object], query: str, sender: Sender | None,
) -> object:
    calls = control.conversations
    files = calls.files
    try:
        if operation == "attachments":
            return {"items": files.listing(calls.history(identifier).id)}
        if operation == "download":
            offset = parse_offset(query)
            data, more = files.read(identifier, offset)
            return {"id": identifier, "data": base64.b64encode(data).decode(),
                    "next_offset": offset + len(data), "more": more}
        if operation == "upload":
            identifier = calls.upload(identifier, cast(str, body["name"]), cast(int, body["size"]))
        elif operation == "collect":
            assert isinstance(sender, History)
            identifier = calls.collect(sender, cast(str, body["path"]))
        elif operation == "write":
            try:
                data = base64.b64decode(cast(str, body["data"]), validate=True)
            except ValueError:
                raise Error(400, "data は base64 で指定してください") from None
            files.write(identifier, cast(int, body["offset"]), data)
        return files.detail(identifier)
    except StoreError:
        raise
    except OSError:
        raise Error(503, "ファイルを保存できません") from None
    except AccessDenied:
        raise
    except RuntimeError:
        raise Error(409, "会話は起動していません") from None


def handle_browsing(control: Control, operation: str, query: str, sender: Sender | None) -> Waiting:
    """誰が呼んでも見える範囲は同じ。別のホストの要求だけは、席を分ける。"""
    def work() -> tuple[int, bytes]:
        try:
            return 200, encode(browse.answer(operation.removeprefix("browse").lower(), query, control.place,
                                             visiting=isinstance(sender, Guest) and bool(sender.host)))
        except browse.Refused as error:
            return error.code, encode({"error": str(error), **({"closed_reason": error.closed} if error.closed else {})})
        except Exception:  # 文に場所や内容が入り得るので、載せない。
            return 500, encode({"error": "Internal Server Error"})

    return Waiting(work)
