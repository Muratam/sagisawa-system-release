"""届いた要求の権限を確かめ、機能ごとの処理に振り分ける。"""
import re
from collections.abc import Callable, Iterable
from functools import partial
from math import inf
from typing import cast

from runtime import RESERVED, Control, operations
from runtime.chrome import DRIVERS
from runtime.chrome.texts import OLD
from runtime.client import INSTANCE_HEADER
from runtime.computer_use.texts import OLD as COMPUTER_USE_OLD
from runtime.conversations.manager import AccessDenied
from runtime.events import shown
from runtime.history import History
from runtime.peers.relay import Failed
from . import chrome, computer_use, conversations, files, pc, streaming, system, tasks
from .base import Driver, Error, Guest, Restarting, Sender, Stream, Waiting, encode
from .spec import ANYONE, ATTACHABLE, BASE, BROWSING, CHOOSABLE, DRIVEN, LOCAL, OPTIONS, PAGES, QUERIED, READABLE, RELAYED, ROUTES, WINDOWS
from .validation import UNKNOWN as PATHLESS
from .validation import NAMED, UNNUMBERED, parse, template

_FOREIGN = "別のホストからのこの要求は許可されていません"
_UNLISTED = "モデルの候補と利用枠は会話からは取得できません"
_UNOWNED = "会話からは自分の会話のファイルを読むことだけができます"
_UNDRIVEN = "Chrome のタブやページは、チャットとパートナーからだけ操作できます"
_UNASSIGNED = "この会話では computer_use を使えません。会話のあるホストで、チャットやパートナーへの割り当てを設定の commands で確認してください"
_UNQUERIED = f"この経路では指定できないクエリです。{NAMED}"
_WINDOWED = "computer-use"  # computer_use の経路の先頭の段
_PERSONAL = "PC 操作の管理は、本人だけが行えます。会話からは読むこともできません"
_ONCE = "別のホストから届いた要求は、中継しません"
# ランタイムと同じ unit の中から来て、どの会話のコマンドか決まらない接続。setsid で分けたコマンドや、元のコマンドの後に残った処理など。
STRAY = Guest("", "", "")
UNKNOWN = ("呼び出し元が、本人か会話のコマンドかを確かめられないため、断りました。本人の操作は、ホームか、ランタイムを動かしている"
           "サービスや端末とは別に開いた端末（SSH など）から行ってください。会話のコマンドは、setsid などで切り離さずに実行してください")


def _unmatched(methods: Iterable[str]) -> Error:
    usable = ", ".join(methods)
    return Error(405, f"この経路で使えるのは {usable} だけです。ほかの経路は GET /openapi.json で確認してください（runtime_api /openapi.json | jq '.paths | keys'）", usable)


def _route(path: str) -> tuple[str, str, dict[str, str]]:
    """経路・先頭の段・名前ごとの番号。"""
    route, numbers = template(path)
    return route, route.split("/")[1], numbers


def relayed(control: Control, method: str, target: str, data: bytes, instance: str) -> tuple[int, object]:
    """別のホストが本人と確かめた操作。許した経路だけを、手元の本人の操作と同じに扱う。さらに別のホストには送らない。"""
    if _hosts(target)[0]:
        raise Error(400, _ONCE)
    route = _route(target.partition("?")[0])[0]
    if method not in RELAYED.get(route, ()):
        raise Error(404, PATHLESS)
    if instance != control.instance and (instance or route != "/status"):  # 識別子は status で得る。
        raise Error(409, "ランタイムの起動識別子が一致しません")
    if (method, route) == ("POST", "/conversations"):
        if parse(data, ROUTES["/conversations"]["POST"][2], choosable=True)["role"] != "chat":
            raise Error(403, "別のホストから起動できるのはチャットだけです")
    return dispatch(control, method, target, data)


def _hosts(target: str) -> tuple[list[str], str]:
    """クエリの host の値と、それを除いた残り。"""
    path, _, query = target.partition("?")
    parts = query.split("&")
    rest = "&".join(part for part in parts if not part.startswith("host="))
    return [part[5:] for part in parts if part.startswith("host=")], f"{path}?{rest}" if rest else path


def _away(control: Control, name: str) -> bool:
    if (away := control.peers.host(name)) is None:
        raise Error(404, "host に当たるホストの登録がありません。GET /peers で名前を確かめてください")
    return away


def choose_host(
    control: Control, method: str, target: str, instance: str = "", personal: Callable[[], bool] = lambda: False,
) -> tuple[str, str, bool]:
    """ローカル API に届いた要求を処理するホスト（空は手元）と、host を除いた場所と、相手に本人の操作として送るか。

    personal は、接続元を本人と確かめられたか。host を付けた書き込みは、手元の名前でも、本人の、許した経路の、そのホストの
    起動識別子を添えたものだけを処理する。
    Chrome と computer_use の操作は違い、手元の名前なら host がないのと同じに、相手の名前なら forward が、手元でも使える会話からだけ送る。
    """
    names, rest = _hosts(target)
    if not names:
        return "", target, False
    if len(names) > 1:
        raise Error(400, "host は一つだけ指定してください")
    route = _route(target.partition("?")[0])[0]
    away = _away(control, names[0])
    if method not in ROUTES[route]:
        raise _unmatched(ROUTES[route])
    reading = method == "GET"
    if not away and (reading or route in DRIVEN):
        return "", rest, False
    allowed = method in RELAYED.get(route, ())
    own = allowed and personal()
    if own and instance:
        return names[0] if away else "", rest, away
    if reading and route in READABLE or route in DRIVEN:
        return names[0], rest, False
    unwritten = "" if reading else "どのホストにも書き込んでいません。"
    if own:
        raise Error(409, f"{unwritten}そのホストの GET /status の instance を {INSTANCE_HEADER} に指定してください")
    if reading:
        raise Error(403, "別のホストからは読めない内容です")
    raise Error(403, f"{unwritten}" + (
        "host を付けてこの操作ができるのは、本人と確かめられた接続だけです（条件は docs/peers.md）"
        if allowed else "host を付けてはできない操作です"))


def _current(unknown: str, text: str, wait: Callable[[], tuple[int, bytes]]) -> tuple[int, bytes]:
    """手元が知っている経路かクエリを、相手が古くて知らない。unknown は、経路を知らないときの相手の文。タブやファイルがないのと取り違えないようにする。"""
    code, data = wait()
    if (code, data) in ((404, encode({"error": unknown})), (400, encode({"error": _UNQUERIED}))):
        raise Failed(503, text)
    return code, data


def _assigned(control: Control, sender: History) -> bool:
    return control.conversations.commands.computer_use(sender.role, sender.number)


def _drive(control: Control, host: str, method: str, target: str, data: bytes, instance: str, sender: History, job: int | None) -> Waiting:
    """手元の会話からの、別のホストの Chrome か computer_use の操作。"""
    path, _, query = target.partition("?")
    route, head, _ = _route(path)
    operation, driver = ROUTES[route][method][0], chrome.identify(control, sender)
    if operation in QUERIED:  # 相手にはクエリのまま送る。
        data = encode(chrome.parse_get(operation, query))
    kind = "chrome" if head == "chrome" else "computer_use"
    old = (OLD if kind == "chrome" else COMPUTER_USE_OLD).format(peer=host)
    ask = control.peers.drive(kind, host, method, target, instance, driver)

    def send(body: bytes, due: float, act: int, request: str) -> tuple[int, bytes]:
        return _current(PATHLESS, old, lambda: ask(b"" if method == "GET" else body, due, act, request))

    if head == _WINDOWED:
        body = computer_use.parse(operation, data) if operation in WINDOWS else parse(data, {})
        return computer_use.drive(control, sender, operation, body, lambda request: computer_use.fetch(operation, host, lambda: send(data, inf, 0, request)), host=host)
    recall = control.peers.drive(kind, host, "GET", f"{BASE}/chrome/actions/history", instance, driver)
    return chrome.drive(control, sender, operation, data, send, lambda due: recall(b"", due, 0, ""), host=host, job=job)


def forward(
    control: Control, host: str, method: str, target: str, data: bytes, instance: str, caller: str | Guest | None, *, own: bool, job: int | None = None,
) -> tuple[int, object]:
    """choose_host が選んだ別のホストへ送る。caller は dispatch と同じで、手元のランタイムが接続元のプロセスから決めたもの。own なら本人の操作。"""
    if method == "GET":
        parse(data, {})
    try:
        if own:
            return 200, Waiting(control.peers.operate(host, method, target, instance, data))
        sender = control.conversations.history(caller) if isinstance(caller, str) else None
        route, head, _ = _route(target.partition("?")[0])
        if head == _WINDOWED and not (_assigned(control, sender) if sender else caller is None and route not in DRIVEN):
            raise Error(403, _UNASSIGNED)
        if route in DRIVEN:
            if sender is None or sender.role not in DRIVERS:
                raise Error(403, _UNDRIVEN)
            return 200, _drive(control, host, method, target, data, instance, sender, job)
        wait = control.peers.read(host, target, instance, sender)
        if head == _WINDOWED:
            return 200, Waiting(partial(computer_use.fetch_status, host, wait))
        # 閲覧の API を知らない版は、list などを添付の番号とみなして断る。
        return 200, Waiting(partial(_current, UNNUMBERED, f"{host} は、ファイルの閲覧を受け付けていません（{host} の鷺沢システムの版を確かめてください）", wait)
                            if head == "files" else wait)
    except Failed as error:
        raise Error(error.code, str(error)) from None


def visited(control: Control, method: str, target: str, instance: str, guest: Guest, data: bytes = b"") -> tuple[int, object]:
    """別のホストから届いた読み取りと、Chrome と computer_use の操作。許した経路だけを、手元の会話と同じ制限で処理する。さらに別のホストには送らない。"""
    if _hosts(target)[0]:
        raise Error(400, _ONCE)
    if instance and instance != control.instance:
        raise Error(409, "ランタイムの起動識別子が一致しません")
    return dispatch(control, method, target, data, caller=guest)


def _authorize(
    control: Control, method: str, operation: str, head: str, number: str, body: dict[str, object], sender: Sender | None,
) -> None:
    """呼び出し元の役割・担当・所有と、再起動待ちで断る。経路そのものを使えるかは、本文を読む前に dispatch が確かめる。

    宛先や状態と切り離せない条件（送信・交代の準備・依頼の取り消し）は、それぞれの処理が確かめる。
    """
    calls = control.conversations
    filing = head == "attachments" or operation in ("attachments", "upload")
    if head == "streaming":
        return streaming.authorize(control, operation, body, sender)
    if head == "chrome":  # 別のホストの会話からも届く。
        if operation != "chromeStatus" and (sender is None or sender.role not in DRIVERS):
            raise AccessDenied(_UNDRIVEN)
        if method != "GET" and control.restarting:
            raise Restarting()
        return
    if head == _WINDOWED:  # 足した経路も必ずここを通る。会話の外の本人は、状態の読み取りだけ。別のホストの会話への割り当ては、送る側が forward で確かめている。
        reading = operation == "computerUseStatus"
        if isinstance(sender, History):
            allowed = _assigned(control, sender)
        elif isinstance(sender, Guest):
            allowed = bool(sender.host) and (reading or isinstance(sender, Driver))
        else:
            allowed = reading
        if not allowed:
            raise AccessDenied(_UNASSIGNED)
        if isinstance(sender, Driver):
            if method != "GET" and control.restarting:
                raise Restarting()
            return
    if method == "GET":
        if sender is None:
            return
        if operation in ("prompt", "added"):
            raise AccessDenied("AI に渡した指示文と添えた文は会話からは読めません")
        if head in ("models", "limits"):
            raise AccessDenied(_UNLISTED)
        if filing:
            owner = calls.history(number).id if operation == "attachments" else calls.files.owner(number)
            if isinstance(sender, Guest) or owner != sender.id:
                raise AccessDenied(_UNOWNED)
        return
    assert not isinstance(sender, Guest)  # 書き込みは dispatch が断っている。
    if sender is not None:
        if sender.role == "reviewer":
            raise AccessDenied("レビュワーは GET だけを使えます")
        if operation == "title" and sender.role != "chat":
            raise AccessDenied("題名を付けられるのはチャットだけです")
        if operation == "write":
            raise AccessDenied(_UNOWNED)
        if head in ("models", "limits"):
            raise AccessDenied(_UNLISTED)
        if operation == "renew":
            raise AccessDenied("新しい会話で始められるのは本人だけです")
        if operation == "cancelRequest" and (sender.role not in DRIVERS or control.requests.owner(number) != sender.id):
            raise AccessDenied("回答の通知を取り消せるのは、本人と依頼元のチャットまたはパートナーだけです")
        if operation in ("restart", "stop") and sender.role != "supervisor":
            raise AccessDenied(RESERVED)
    if operation in ("title", "respond", "write", "stopJob", "restart", "stop", "cancelRequest"):  # 再起動待ちでも受け付ける。
        return
    if control.restarting:
        raise Restarting()
    if sender is None:
        return
    if operation == "upload":
        raise AccessDenied(_UNOWNED)
    if head == "conversations":
        role, task = "anonymous" if operation == "startAnonymous" else cast(str, body.get("role", "")), cast(str, body.get("task_id", ""))
        if number:
            target = calls.history(number)
            role, task = target.role, target.number
        operations.authorize_conversation(calls, sender, operation, role, task)
    elif head == "supervisor" and operation != "ready":  # 会話から交代と概要の再送を頼めるのは表の統括だけ。準備は後任が知らせる。
        if sender.role != "supervisor" or sender.number != calls._front:
            raise AccessDenied("表の統括だけが使えます")
        if operation == "chooseNext":
            raise AccessDenied("次の統括の AI は本人だけが選べます")
    elif head == "tasks":
        operations.authorize(calls, sender, operation, number, cast(str, body.get("supervisor_id", "")))


def dispatch(
    control: Control, method: str, target: str, data: bytes, last_id: str | None = None,
    caller: str | Guest | None = None, *, calling_job: int | None = None,
) -> tuple[int, object]:
    """caller が None なら本人の操作。確かめられない接続は、None ではなく STRAY で渡す。"""
    path, _, query = target.partition("?")
    route, head, numbers = _route(path)
    number = numbers.get("id", "")
    methods = ROUTES[route]
    if method not in methods:
        raise _unmatched(methods)
    operation, code, fields, _ = methods[method]
    if head == "pc":  # 足した経路も必ずここを通る。再起動待ちでも、停止などを受け付ける。
        if caller is not None:
            raise Error(403, _PERSONAL)
        return code, pc.handle(control, operation, number, pc.parse(operation, data, query))
    if isinstance(caller, Driver):
        if head not in ("chrome", _WINDOWED):
            raise Error(403, _FOREIGN)
    elif isinstance(caller, Guest) and (method != "GET" or route not in (READABLE if caller.host else ANYONE)):
        raise Error(403, _FOREIGN if caller.host else UNKNOWN)
    if isinstance(caller, str) and control.conversations.history(caller).role == "anonymous":
        raise Error(403, "名無しの会話からはランタイム API を使えません")
    if operation in ("steps", "stepData", "blob"):
        if caller is not None:
            raise Error(403, "ツールの入出力は会話からは読めません")
        parse(data, fields)
        try:
            return code, conversations.detail(control, operation, numbers, query)
        except KeyError:
            raise Error(404, "該当する記録はありません") from None
    if operation in ("events", "stream", "overview"):
        if operation == "stream" and isinstance(caller, str):
            raise Error(400, "会話のコマンドではイベントの連続配信を受け取れません。GET /events を使ってください")
        parse(data, fields)
        if query and not re.fullmatch(r"after=[0-9]{1,19}", query):
            raise Error(400, "after には 0 以上の整数を指定してください")
        cursor = query[6:] or "0"
        if operation == "stream" and last_id is not None:
            if not re.fullmatch("[0-9]{1,19}", last_id):
                raise Error(400, "Last-Event-ID が不正です")
            cursor = last_id
        try:
            events = control.events
            if operation == "overview":
                return code, system.overview(control, int(query[6:]) if query else None)
            if operation == "stream":
                events.check(int(cursor))
                return code, Stream(int(cursor))
            return code, {"items": [shown(event) for event in events.after(int(cursor))]}
        except ValueError:
            raise Error(409, "イベント番号が範囲外です") from None
    # 書き込みでは、host の書き損じなどを黙って捨てて手元に書かないように、どのパラメーターも断る。
    if query and (method != "GET" or operation not in ("openapi", "output", "download", "conversations", "messages", "searchMessages", "tasks", "streamingEvents", *BROWSING, *QUERIED)):
        raise Error(400, _UNQUERIED)
    if operation in LOCAL and not isinstance(caller, (str, Driver)):
        raise Error(403, "ランタイムが起動した会話のコマンドからだけ使えます")
    if operation in QUERIED:
        parse(data, fields)
    body = chrome.parse_get(operation, query) if operation in QUERIED else chrome.parse(operation, data, caller) if operation in PAGES else computer_use.parse(operation, data) if operation in WINDOWS else streaming.parse(data) if operation == "putStreaming" else streaming.parse_get(query) if operation == "streamingEvents" else parse(data, fields, attachable=operation in ATTACHABLE, choosable=operation in CHOOSABLE,
                 targeted=operation == "question", optional=OPTIONS.get(operation, {}))
    sender: Sender | None = None
    try:
        sender = control.conversations.history(caller) if isinstance(caller, str) else caller
        _authorize(control, method, operation, head, number, body, sender)
        if operation == "send":
            assert isinstance(sender, History)
            return code, conversations.send_message(control, sender, body)
        if operation == "searchMessages":
            return code, conversations.find(control, query)
        if operation == "title":
            assert isinstance(sender, History)
            return code, conversations.entitle(sender, cast(str, body["title"]))
        if operation == "respond":
            assert isinstance(sender, History)
            return code, conversations.respond(sender, body["needs_user"] is True)
        if head == "attachments" or operation in ("attachments", "upload", "collect"):
            return code, files.handle(control, operation, number, body, query, sender)
        if operation in BROWSING:
            return code, files.handle_browsing(control, operation, query, sender)
        if head == "conversations":
            return code, conversations.handle(control, operation, numbers, body, query)
        if operation in ("handover", "ready", "brief", "chooseNext"):
            return code, conversations.supervise(control, operation, body, sender)
        if head == "tasks":
            return code, tasks.handle(control, operation, number, body, query, sender)
        if operation == "jobs":
            return code, {"items": [
                {"id": job.number, "returncode": None, "command": job.command,
                 "description": job.description, "cwd": str(job.cwd)}
                for job in control.jobs.running() if job.number != calling_job
            ]}
        if head == "jobs" and number:
            return code, system.handle_job(control, operation, int(number), query)
        if head == "chrome":
            return code, chrome.handle(control, operation, body, sender, calling_job)
        if head == _WINDOWED:
            return code, computer_use.handle(control, operation, body, sender)
        if head == "streaming":
            return code, streaming.handle(control, operation, body, sender)
        if head == "partners":
            return code, system.handle_partner(control, operation, number)
        if head in ("peers", "peer-requests"):
            return code, system.handle_peer(control, operation, number, sender)
        if head == "permission-requests":
            return code, control.requests.cancel(number) if number else {"items": control.requests.listing()}
        if head in ("models", "limits"):
            return code, system.handle_catalog(control, operation, body)
        return code, system.handle(control, operation, query)
    except Restarting:
        if isinstance(sender, History):  # 返答を終えていても、次の起動で続きを知らせる。
            with control.events.settle():
                control.events.emit("conversation.refused", conversation=sender.id)
        raise
    except AccessDenied as error:
        raise Error(403, str(error)) from None
    except KeyError:
        raise Error(404, "該当する番号はありません") from None
    except ValueError as error:
        raise Error(409, str(error)) from None
