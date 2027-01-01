import json
import mimetypes
import os
import re
from base64 import b64decode, b64encode
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from hashlib import file_digest, sha256
from itertools import count
from math import inf
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, cast

from runtime import Control, platform
from runtime.chrome import Owner, Refused
from runtime.chrome.history import Act
from runtime.chrome.operations import CARRIED, LOOKUPS, check, parse_query
from runtime.chrome.receivers import resolve
from runtime.chrome.shape import sent, shown
from runtime.chrome.texts import ERRORS, LARGE_FILE, SLOW
from runtime.files import MAX_COLLECT, fold_name, open_plain, safe_name
from runtime.history import History
from runtime.partners import PARTNER
from runtime.peers.relay import Failed
from .base import Driver, Error, Sender, Waiting, decode, encode

_PIECE = 360 * 1024  # upload で 1 度に運ぶ大きさ（バイト）。base64 と JSON にしても、ホスト間の要求の上限（peers/relay.py の BODY）に収まる。
_ALL = 40  # ファイルを運ぶ操作の全体で待つ秒数。ほかの操作と同じくらいにする。
_REST = 15  # そのうち、中身を運んだ後の手順に残す秒数

Send = Callable[[bytes, float, int, str], tuple[int, bytes]]  # 本文・期限（monotonic）・履歴の番号・本人に尋ねるときの番号を渡し、手元か別のホストの Chrome の応答を待つ。
Recall = Callable[[float], tuple[int, bytes]]  # 期限を渡し、拡張の控えを読む。
_RECALL = 8  # その秒数


def identify(control: Control, caller: History) -> Driver:
    """title は、本人が見分けるための名前。パートナーには題名がないので、設定の名前を使う。"""
    title = control.conversations.partners.name(caller.number) if caller.role == PARTNER else caller.detail()["title"]
    return Driver("", caller.id, caller.role, caller.link, cast(str, title or ""))


def parse(operation: str, data: bytes, sender: object = None) -> dict[str, object]:
    """ページの操作の本文。項目が多いので、どこが違うかを伝える。

    ファイルを運ぶ操作は、呼び出した会話のあるホストが手順に分けるので、別のホストからは {"step", "arguments"} の形で届く。
    """
    steps = CARRIED.get(name_of(operation)) if isinstance(sender, Driver) else None

    def examine(body: dict[str, object]) -> None:
        if not steps:
            check(name_of(operation), body)
        elif body.get("step") not in steps or not isinstance(body.get("arguments"), dict):
            raise ValueError("別のホストから届いたファイルの手順を読めません")

    return decode(data, examine)


def parse_get(operation: str, query: str) -> dict[str, object]:
    """クエリで条件を受け取る GET。別のホストに送る前にも、形を確かめる。"""
    try:
        return parse_query(name_of(operation), query)
    except UnicodeError:
        raise Error(400, "クエリを UTF-8 として読めません。% で符号化してください") from None
    except ValueError as error:
        raise Error(400, str(error)) from None


def name_of(operation: str) -> str:
    return operation.removeprefix("chrome").lower()


def keep(result: dict[str, Any], folder: Path) -> None:
    """画像か PDF を呼んだ会話の作業場所に保存し、パスに置き換える。"""
    for each in (result, *result.get("results", ())):
        if (image := each.pop("image", None)) is None:
            continue
        folder.mkdir(exist_ok=True)
        stem, kind = f"{datetime.now():%Y%m%d-%H%M%S}", each.pop("format")
        path = next(path for number in count(1) if not (path := folder / f"{stem}-{number}.{kind}").exists())
        path.write_bytes(b64decode(image))
        each["path"] = str(path)


def _denied(reason: str, **more: object) -> Refused:
    code, text = ERRORS[reason]
    return Refused(code, {"error": text, "reason": reason, **more})


def _load(room: Path, given: list[str]) -> tuple[list[dict[str, object]], dict[str, bytes]]:
    """作業場所の中の通常のファイルだけを読む。拡張に伝える名前などと、ハッシュごとの中身を返す。"""
    room = room.resolve()
    files, bodies = list[dict[str, object]](), dict[str, bytes]()
    left = MAX_COLLECT
    for name in given:
        try:
            path = (room / name).resolve(strict=True)
        except (OSError, RuntimeError):
            raise Error(404, f"{name} を開けません") from None
        if not path.is_relative_to(room):
            raise Error(403, f"{name} はこの会話の作業場所の外にあるため渡せません")
        try:
            with open_plain(path) as file:
                # 確かめた後に、途中のフォルダが差し替えられたものは渡さない。
                if not Path(platform.location(file.fileno())).is_relative_to(room):
                    raise ValueError("作業場所の外のファイルです")
                data = file.read(left + 1)
        except (OSError, ValueError) as error:
            raise Error(403, f"{name} を渡せません（{error}）") from None
        if (left := left - len(data)) < 0:
            raise Error(413, LARGE_FILE)
        mark = sha256(data).hexdigest()
        bodies[mark] = data
        files.append({"name": Path(name).name, "size": len(data), "type": mimetypes.guess_type(path.name)[0] or "", "hash": mark})
    return files, bodies


Step = Callable[[str, dict[str, object]], dict[str, Any]]  # 手順の名前と引数を渡し、拡張の応答を待つ。断られたら Refused


def _upload(room: Path, body: dict[str, object], step: Step, due: float) -> dict[str, Any]:
    """名前とハッシュで本人の許可を得てから中身を運び、もう一度頼んで入れる。運んだ分はページに残るので、途中で終わっても続きから送れる。"""
    files, bodies = _load(room, cast(list[str], body["paths"]))
    given = {**{name: value for name, value in body.items() if name != "paths"}, "files": files}
    place = dict[str, object]({name: body[name] for name in ("tab_id", "frame", "ref") if name in body})  # 渡す文書を決めるもの
    answer = step("attach", given)
    for each in answer.get("wanted", ()):
        data = bodies[each["hash"]]
        for offset in range(each["offset"], len(data), _PIECE):
            if monotonic() > due - _REST:
                raise Failed(503, SLOW)
            step("piece", {**place, "hash": each["hash"], "offset": offset, "data": b64encode(data[offset:offset + _PIECE]).decode()})
    if "wanted" in answer:
        answer = step("attach", given)
    if "wanted" in answer:  # 運ぶ間にページが移った。
        raise _denied("moved")
    return answer


_receiving = set[Path]()  # 受け取っている途中の .part
_guard = Lock()  # _receiving を守る。


@contextmanager
def _alone(part: Path, identifier: str) -> Iterator[None]:
    """同じ id は、受け取り始めてから Chrome の側を消すまで、1 つだけ通す。"""
    with _guard:
        if part in _receiving:
            raise _denied("busy", id=identifier)
        _receiving.add(part)
    try:
        yield
    finally:
        with _guard:
            _receiving.discard(part)


def _settle(part: Path, name: str) -> Path:
    """既存のファイルと重ならない名前を付ける。"""
    taken = {fold_name(each) for each in os.listdir(part.parent)}
    while True:
        path = part.with_name(safe_name(name, taken))
        try:
            platform.rename_new(part, path)
            return path
        except FileExistsError:  # 名前を決める間に、ほかのものが取った。
            taken.add(fold_name(path.name))


def _receive(part: Path, name: str, total: int, take: Callable[[int], bytes], due: float) -> tuple[Path, str] | int:
    """中身を受け取って保存し、パスとハッシュを返す。時間が足りなければ、受け取った大きさ。"""
    part.parent.mkdir(exist_ok=True)
    with part.open("a+b") as file:
        while (offset := file.seek(0, os.SEEK_END)) < total:
            if monotonic() > due - _REST:
                return offset
            if not (data := take(offset)):
                raise _denied("unreadable")
            file.write(data)
        file.seek(0)
        mark = file_digest(file, "sha256").hexdigest()  # 名前を付けた後は、ほかのプロセスが開いていて読めないことがある。
    if offset != total:
        part.unlink()  # 続きからではなく、初めから受け取り直せるように。
        raise _denied("unsaved", cause=f"{total} バイトのはずが {offset} バイトになりました")
    return _settle(part, name), mark


def _download(folder: Path, body: dict[str, object], step: Step, due: float) -> dict[str, Any]:
    """完了を待って中身を受け取り、保存を終えてから、Chrome が保存した方を消す。途中の分は id ごとに残し、続きから受け取る。"""
    answer = step("download", body)
    if answer["state"] != "complete":
        return answer
    identifier, total = str(answer["id"]), answer["size"]
    if not re.fullmatch("[0-9a-f]{8}", identifier) or type(total) is not int:
        raise Failed(502, ERRORS["failed"][1])
    given: dict[str, object] = {"tab_id": body["tab_id"], "id": identifier}
    part = folder / f".{identifier}.part"
    with _alone(part, identifier):
        try:
            step("download", given)  # 待つ間に、同じ id の別の依頼が受け取り終えていれば、ここで断られる。
            found = _receive(part, str(answer["name"]), total, lambda offset: b64decode(step("take", {**given, "offset": offset})["data"]), due)
        except OSError as error:
            raise _denied("unsaved", cause=error.strerror, id=identifier) from None
        except Failed as error:  # Chrome の側にはまだ残っているので、id で続けられる。
            raise Refused(error.code, {**(error.body if isinstance(error, Refused) else {"error": str(error)}), "id": identifier}) from None
        if isinstance(found, int):
            return {**answer, "state": "saving", "received": found}
        path, mark = found
        try:
            kept = "" if step("leave", {**given, "hash": mark})["removed"] else "changed"
        except Failed:
            kept = "unknown"
    return {**answer, "path": str(path), **({"kept": kept} if kept else {})}


def drive(control: Control, chat: History, operation: str, data: bytes, send: Send, recall: Recall, *, host: str = "", job: int | None = None) -> Waiting:
    """手元の会話からの操作。履歴を残し、ファイルを読み書きするのは、Chrome がどのホストにあっても、会話のあるここで行う。"""
    room = control.conversations.places.room(chat.role, chat.number)
    acts, name = control.chrome.acts, name_of(operation)
    number, note = 0, cast(dict[str, Any] | None, None)

    def look() -> tuple[list[Act], bool]:
        """履歴。結果の分からないものがあれば、拡張に確かめる。確かめられなければ、偽を添える。"""
        notes, checked = dict[int, dict[str, Any]](), True
        if acts.lost(chat.id, host):
            try:
                code, found = recall(monotonic() + _RECALL)
                checked = code == 200
                notes = {each["act"]: each for each in json.loads(found)["acts"]} if checked else {}
            except Failed:
                checked = False
        return acts.view(chat.id, host, notes), checked

    def ask(given: bytes, due: float, act: int, request: str) -> tuple[int, dict[str, Any]]:
        nonlocal note
        if act:
            note = None
        code, found = send(given, due, act, request)
        result = cast(dict[str, Any], json.loads(found))
        if act:
            note = result.pop("note", None)
        return code, result

    def step(due: float, request: str) -> Step:
        def run(order: str, arguments: dict[str, object]) -> dict[str, Any]:
            # 状況を決めるのは、ファイルをページに渡す手順と、ダウンロードを始める手順だけ。
            deciding = order in ("attach", "download") and "id" not in arguments
            code, result = ask(encode({"step": order, "arguments": arguments}), due, number if deciding else 0, request)
            if code != 200:
                raise Refused(code, result)
            return result
        return run

    def perform(request: str) -> tuple[int, dict[str, Any]]:
        if name not in CARRIED:
            code, result = ask(data, inf, number, request)
            keep(result, room / "chrome")
            return code, result
        due = monotonic() + _ALL
        body = parse(operation, data)
        return 200, _upload(room, body, step(due, request), due) if name == "upload" else _download(room / "chrome", body, step(due, request), due)

    def run() -> tuple[int, bytes]:
        nonlocal number
        if name == "history":
            found, checked = look()
            return 200, encode({"checked": checked, "items": [act.shown() for act in found]})
        try:
            given = json.loads(data)
        except ValueError:
            given = None
        given = given if isinstance(given, dict) else {}  # 誤りは、受けた側が断る。
        if name == "tabs" and "scope" not in given:
            return send(data, inf, 0, "")
        if name == "guide":  # ページを操作しないので、履歴には残さない。
            with control.requests.asking(chat) as request:
                code, result = ask(data, inf, 0, request)
                return code, encode(control.requests.note(chat, "chrome", host, name, result))
        if (doubt := acts.doubt(chat.id, host, name, given)) is not None:
            old = next(act for act in look()[0] if act.number == doubt)
            if old.acted:
                acts.told(chat.id, old.number)
                refused = _denied("repeated", previous=old.shown(), state="stopped")
                return refused.code, encode(refused.body)
        number = acts.begin(chat.id, host, job, name, given)
        try:
            with control.requests.asking(chat) as request:
                try:
                    code, result = perform(request)
                except Refused as error:
                    code, result = error.code, error.body
                except (Failed, Error) as error:
                    code, result = error.code, {"error": str(error)}
                result = control.requests.note(chat, "chrome", host, name, result)
            state = acts.finish(chat.id, number, code, str(result.get("reason") or "") if code != 200 else "", note)
        finally:
            acts.leave(chat.id, number)
        return code, encode(result if code == 200 else {**result, "state": state, "act_id": number})

    return Waiting(run, lambda: acts.miss(chat.id, number) if number else None)


def handle(control: Control, operation: str, body: dict[str, object], sender: Sender | None, job: int | None = None) -> object:
    if operation == "chromeStatus":
        return control.chrome.status()
    driver = identify(control, sender) if isinstance(sender, History) else sender
    assert isinstance(driver, Driver)
    owner = Owner(driver.host, driver.conversation, driver.link)

    def send(data: bytes, due: float, act: int, request: str) -> tuple[int, bytes]:
        given = json.loads(data)
        order, arguments = (given["step"], given["arguments"]) if name_of(operation) in CARRIED else (name_of(operation), given)
        arguments, names = sent(arguments), owner.names(driver.role, driver.title)
        if operation == "chromeOpen":
            arguments.update(names)
        elif order in LOOKUPS:  # 確認の画面に出す。タブを開いたことのない会話の名前は、拡張が知らない。
            arguments["who"] = names["who"]
        try:
            if operation == "chromeHandover":
                try:
                    arguments["to"] = resolve(control, driver.host, arguments["to"])
                except KeyError:
                    raise _denied("receiver") from None
            result = control.chrome.ask(owner, order, arguments, due, act, request)
            if order == "tabs" and "scope" in arguments:
                result["tabs"] = [{**tab, "holder": control.chrome.holder(tab["holder"], owner)} for tab in result["tabs"]]
            elif order == "tabs":
                group = control.chrome.ask(owner, "group", {}, due)["group"]
                result["group"] = group and {name: group[name] for name in ("title", "color", "collapsed")}  # タブの数は items で分かる。
            return 200, encode(shown(order, result))
        except Refused as error:
            return error.code, encode(shown("refused", error.body))

    # 別のホストからの操作なら、画像などを応答に入れたまま返す。履歴と保存は、呼び出した会話のあるホストが受け持つ。
    data = encode(body)
    if isinstance(sender, History):
        return drive(control, sender, operation, data, send, lambda due: (200, encode(control.chrome.ask(owner, "history", {}, due))), job=job)
    return Waiting(lambda: send(data, inf, driver.act, driver.request))
