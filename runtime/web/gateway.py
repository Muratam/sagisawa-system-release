"""画面からランタイムのローカル API への中継。許可した操作だけを呼ぶ。ランタイムの起動・停止はしない。

別のホスト（peer）の分も同じソケットに渡し、クエリの host で相手を指定する。通す操作も入力の検査も同じで、相手の側でももう一度検査する。
ユーザーの操作かどうかは、ランタイムがこのサーバーのプロセスを調べて決める（docs/peers.md の「ユーザーの操作」）。
"""
import json
import re
import socket
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from email.message import Message
from http.client import HTTPConnection, HTTPException, HTTPResponse, IncompleteRead

from runtime import platform
from runtime.arguments import Fields as Rules
from runtime.arguments import fits
from runtime.client import INSTANCE_HEADER
from runtime.config import HERE
from runtime.pc import operations as pc

type Body = dict[str, object]
type Check = Callable[[object], object]
type Fields = Mapping[str, Check]
type Rule = str | Fields | Callable[[Body], Fields]
type Write = Callable[[bytes], object]
type Start = Callable[[int, int, bool], Write]  # 状態コード、大きさ、gzip にしたか → 中身を書く関数

CALL_ID = r"(?:A|AN|C|P|SV)[1-9][0-9]*"  # AN は名無しで、A とは別の番号。P はパートナー
CALL = "conversations/" + CALL_ID
MAX_CALLS = 200  # 会話の一覧で一度に指定できる番号の数
JOB = r"jobs/[1-9][0-9]{0,18}"
NUMBER = r"[1-9][0-9]{0,17}"
FILE_ID = r"[0-9a-f]{32}"
FILE = rf"attachments/{FILE_ID}"  # 添付
PARTNER = r"partners/[a-z][a-z0-9_-]{0,31}"
STREAM = r"[a-z0-9][a-z0-9_-]{0,31}"  # 配信の名前
MAX_FILES = 8
GZIP_MIN = 1024  # これより小さい応答は圧縮しない
GZIP_LEVEL = 6  # 12 MB の JSON で 0.2 秒ほど
PEER = r"[a-z0-9][a-z0-9-]{0,31}"  # 別のホストの名前（[link.peers.<名前>]）
UNREACHABLE = "鷺沢システムと通信できません"


class Refused(Exception):
    """断る要求。status は HTTP の状態コード、文は画面に出してよい短い文（パスや入力を含めない）。"""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status


class Cut(Exception):
    """応答を書き始めた後の失敗。断る応答はもう返せないので、接続を閉じて、途中で切れたことを伝える。"""


def _string(value: object) -> bool:
    return isinstance(value, str) and "\0" not in value


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _number(value: object) -> bool:
    return _count(value) and value != 0


def _file_ids(value: object) -> bool:
    return (isinstance(value, list) and 1 <= len(value) <= MAX_FILES
            and all(isinstance(v, str) and re.fullmatch(FILE_ID, v) for v in value) and len(set(value)) == len(value))


def _match(pattern: str) -> Check:
    return lambda value: isinstance(value, str) and re.fullmatch(pattern, value)


def _flag(value: object) -> bool:
    return type(value) is bool


# ランタイムの check_choice と同じ形式。空は、起動では既定、再開と変更では今のまま。
CHOICE = {"model": _match(r"(?:[0-9A-Za-z][0-9A-Za-z._:/\[\]-]{0,99})?"), "effort": _match(r"[a-z]{0,16}")}
# 起動・候補の取得・次の統括の選択で受け付ける AI。権限・入力の検査はどの AI でも同じ。実際に起動できるかはランタイムが判断する。
PROVIDER = _match("claude|codex|agy")


def _choice_fields(body: Body) -> Fields:
    """任意の model・effort のうち、本文にある項目だけ。"""
    return {name: check for name, check in CHOICE.items() if name in body}


def _start_fields(body: Body) -> Fields:
    # 起動できるのはチャットだけ。ほかの役割は統括とランタイムがローカル API で起動する。
    return {"provider": PROVIDER, "role": _match("chat"), **_choice_fields(body)}


def _message_fields(body: Body) -> Fields:
    # 添付があれば本文は空でもよい。file_ids は省略できるが、空の配列は送れない。
    return {"text": _string, "file_ids": _file_ids} if "file_ids" in body else {"text": _text}


def _watch_fields(body: Body) -> Fields:
    """offer は、候補の接続先（ice_servers）だけを聞くときに省く。"""
    return {"name": _match(STREAM), **({"offer": _text} if "offer" in body else {})}


def _refresh_fields(body: Body) -> Fields:
    return {"provider": PROVIDER, **({"refresh": _flag} if "refresh" in body else {})}


def _asked(rules: Rules) -> str:
    """PC 操作の管理の GET が受け付けるクエリ。"""
    return "&".join(f"{name}=(?:{'|'.join(rule['enum']) if 'enum' in rule else rule['pattern'].strip('^$')})" for name, rule in rules.items())


def _checked(rules: Rules) -> Fields:
    def check(rule: Mapping[str, object]) -> Check:
        return lambda value: fits(value, rule)

    return {name: check(rule) for name, rule in rules.items()}


def _pc(method: str) -> tuple[tuple[str, Rule], ...]:
    """PC 操作の管理（runtime/pc/operations.py）は、どの経路もユーザーの画面のためのものなので、すべて通す。"""
    return tuple(("pc/" + route.replace("{id}", pc.ID), _checked(rules)) for route, (each, _, rules) in pc.WRITES.items() if each == method)


# 通す経路の全部。GET は許すクエリの形（"" はクエリなしだけ）、POST・PUT は本文の項目と検査（過不足は 400）。
# タスクは一覧を読むだけで、作成・変更・割り当て・完了などの操作と変更前の依頼文は通さない。会話の終了・コマンドの停止・チャット以外の起動
# （名無しの POST conversations/anonymous も）は、誤って操作しないように通さない。統括の交代・裏の指定・概要の再送、作業場所の一覧、ランタイムの
# restart・stop、SSE と、会話のコマンド専用の POST self/attachments（サーバーのパスを受け取る）も通さない。
# ランタイムに経路が増えても、ここに書くまで届かない。
GET_ROUTES = (
    (r"status|tasks|capabilities|models|limits|host-metrics", ""),
    (r"conversations", rf"ids={CALL_ID}(?:,{CALL_ID}){{0,{MAX_CALLS - 1}}}"),
    (rf"{CALL}/(?:messages|attachments|settings|prompt|progress)|{JOB}|{FILE}", ""),
    (rf"{CALL}/messages/{NUMBER}/(?:progress|added)", ""),
    # ツールの入出力の記録。長い文字列は blobs で分けて読む。steps は経過に並ばなかった分の一覧。
    (rf"{CALL}/(?:messages/{NUMBER}/steps/{NUMBER}/data|blobs/[0-9a-f]{{64}})", r"offset=[0-9]{1,18}"),
    (rf"{CALL}/messages/{NUMBER}/steps", r"after=[0-9]{1,18}"),
    # 今の状態の全体（クエリなし）か、その番号の後に変わった分。
    (r"events|overview", r"after=[0-9]{1,19}"),
    (rf"{JOB}/output|{FILE}/data", r"offset=[0-9]{1,19}"),
    (rf"{PARTNER}/icon|user/icon", ""),
    (r"streaming", ""),
    *((f"pc/{route}", _asked(rules)) for route, (_, rules) in pc.READS.items()),
)
POST_ROUTES = tuple[tuple[str, Rule], ...]((
    (r"conversations", _start_fields),
    # 控えが無いか古いときだけ、会話を作らずに候補の取得を始める。refresh は取得し直す指定。
    # 利用枠も同じ形。会話を作らず、発言も送らない。取得の間隔はランタイムが決める。
    (r"models|limits", _refresh_fields),
    (rf"{CALL}/messages", _message_fields),
    (rf"{CALL}/attachments", {"name": _text, "size": _count}),
    (rf"{CALL}/resume", _choice_fields),
    # message_id は処理中の発言の番号。違えばランタイムが何もせず 409 を返す。
    (rf"{CALL}/steer", {"message_id": _number, "text": _text}),
    # パートナーの新しい会話を始める。前の会話は履歴に残る。
    (rf"{PARTNER}/conversation", dict[str, Check]()),
    # 操作の許可待ちを取り消す。許可の設定は変わらない。許可と拒否は、pc/asks で操作先に頼む。
    (r"permission-requests/[0-9a-f]{32}/cancel", dict[str, Check]()),
    # 配信を見る・止める。作る・変えるのは会話だけ。
    (r"streaming/connect", _watch_fields),
    (r"streaming/destroy", {"name": _match(STREAM)}),
    *_pc("POST"),
))
PUT_ROUTES = tuple[tuple[str, Rule], ...]((
    (rf"{FILE}/data", {"offset": _count, "data": _text}),
    (rf"{CALL}/settings", CHOICE),
    # 相談の一覧での印だけ。停止も削除もしない。相談かどうかはランタイムが確かめる。
    (rf"{CALL}/archive", {"archived": _flag}),
    # 次の交代で起動する統括の AI を選ぶだけ。起動も交代も始めない。
    (r"supervisor/next", {"provider": PROVIDER}),
    *_pc("PUT"),
))
ROUTES = dict[str, tuple[tuple[str, Rule], ...]](GET=GET_ROUTES, POST=POST_ROUTES, PUT=PUT_ROUTES)


def rule_of(method: str, route: str) -> Rule | None:
    """経路の決まり。許可していなければ None。"""
    return next((rule for pattern, rule in ROUTES.get(method, ()) if re.fullmatch(pattern, route)), None)


def _headers(method: str, headers: Message) -> dict[str, str]:
    out = {"Content-Type": "application/json"}
    values = headers.get_all(INSTANCE_HEADER, [])
    if values or method in ("POST", "PUT"):
        if len(values) != 1 or not re.fullmatch(r"[0-9a-f]{32}", values[0]):
            raise Refused(400, "X-Sagisawa-Instance は 32 桁の 16 進数（英字は小文字）で 1 つだけ指定してください")
        out[INSTANCE_HEADER] = values[0]
    return out


def _target(method: str, route: str, query: str, body: Body | None) -> str:
    """許可した経路・本文だけを、ランタイムへの接続前に検査する。"""
    rule = rule_of(method, route)
    if rule is None:
        raise Refused(404, "指定された操作はこの画面からは使えません")
    if query and not (isinstance(rule, str) and rule and re.fullmatch(rule, query)):
        raise Refused(400, "クエリが正しくありません")
    if not isinstance(rule, str):
        found = body or {}
        fields = rule(found) if callable(rule) else rule
        if set(found) != set(fields) or not all(check(found[name]) for name, check in fields.items()):
            raise Refused(400, "入力の項目が正しくありません")
    return "/api/v1/" + route + ("?" + query if query else "")


def _connect(wait: float) -> socket.socket:
    """動いているランタイムのソケットに 1 回だけ接続する。停止していても起動・再試行はしない。"""
    try:
        connection = platform.connect(HERE.api, 2)
    except OSError:
        raise Refused(503, "ランタイムに接続できません。起動しているか確認してください") from None
    connection.settimeout(wait)
    return connection


@contextmanager
def _call(method: str, target: str, headers: dict[str, str], body: Body | None, wait: float, away: bool) -> Iterator[HTTPResponse]:
    """検査の済んだ要求を 1 回だけ送り、JSON の応答を渡す。

    つながる前の失敗は、何も送っていないと分かる。別のホスト（away）への書き込みなら 424 にして、画面が文を入力欄に戻せるようにする
    （503 は、届いたか分からない）。
    """
    try:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    except UnicodeError:
        raise Refused(400, "本文の文字が正しくありません") from None
    connection = HTTPConnection("localhost")
    connection.auto_open = False  # TCP は使わない。
    try:
        try:
            connection.sock = _connect(wait)
        except Refused as error:
            raise error if method == "GET" or not away else Refused(424, str(error)) from None
        # 接続した後の要求は再送しない。
        connection.request(method, target, data, headers)
        with connection.getresponse() as response:
            if response.headers.get_content_type() != "application/json":
                raise Refused(502, "ランタイムから JSON 以外の応答が届きました")
            yield response
    except (OSError, HTTPException):
        raise Refused(503, UNREACHABLE) from None
    finally:
        connection.close()


def squeeze(parts: Iterable[bytes]) -> bytes:
    """gzip にしたバイト列。"""
    packer = zlib.compressobj(GZIP_LEVEL, wbits=31)
    return b"".join([*map(packer.compress, parts), packer.flush()])


def _packed(response: HTTPResponse) -> bytes | None:
    """応答を読みながら gzip にしたバイト列。元の全体はためない。圧縮しない応答なら、読まずに None。"""
    if response.status != 200 or int(response.headers["Content-Length"]) < GZIP_MIN:
        return None
    data = squeeze(iter(lambda: response.read(256 * 1024), b""))
    if response.length:  # 読み残し。途中で切れた応答を、完全なものとして返さない。
        raise IncompleteRead(b"", response.length)
    return data


def _pour(response: HTTPResponse, start: Start) -> None:
    """応答をためずに流す。"""
    left = int(response.headers["Content-Length"])
    try:
        write = start(response.status, left, False)
        while left and (part := response.read(64 * 1024)):
            write(part)
            left -= len(part)
    except (OSError, HTTPException):
        raise Cut from None
    if left:
        raise Cut


def relay(method: str, route: str, query: str, headers: Message, body: Body | None, gzip: bool, start: Start) -> None:
    """自ホストへの要求。route は /api/v1/ の後ろの経路。応答は、読み終えてから start が返す関数へ書く。"""
    with _call(method, _target(method, route, query, body), _headers(method, headers), body, 45, False) as response:
        packed = _packed(response) if gzip else None
        status, data = response.status, response.read() if packed is None else packed
    start(status, len(data), packed is not None)(data)


def forward(peer: str, method: str, route: str, query: str, headers: Message, body: Body | None, gzip: bool, start: Start) -> None:
    """別のホストへの relay。圧縮しなければ、ためずに小分けに書く。"""
    # 相手は、検査した経路の名前だけで決まる。クエリの host は、_target がどの経路でも断る。
    target = _target(method, route, query, body) + ("&" if query else "?") + "host=" + peer
    with _call(method, target, _headers(method, headers), body, 55, True) as response:
        data = _packed(response) if gzip else None
        if data is None:
            return _pour(response, start)
    start(response.status, len(data), True)(data)


def peers() -> dict[str, object]:
    """ランタイムがつなぐ、別のホストの一覧。設定がなければ空。"""
    with _call("GET", "/api/v1/peers", {}, None, 5, False) as response:
        status, data = response.status, response.read()
    try:
        found = json.loads(data) if status == 200 else {}
        return {"name": found.get("name"),
                "items": [{name: peer.get(name) for name in ("name", "connected", "off", "disconnected_at", "failure")}
                          for peer in found.get("items", [])]}
    except (ValueError, TypeError, AttributeError):
        raise Refused(503, UNREACHABLE) from None
