"""発言の付加情報。空なら省く。API には、参照先の名前に _id を付けるなどした形（shown）で出す。source・sender・reply で分かることは含めない。"""
from typing import Literal, NotRequired, TypedDict, cast, final

from .shape import Shape, inverse, rename

# 交代や再起動で引き継ぐ発言を key で見分ける。覚え書きの依頼だけはほかの交代通知や概要と分け、起動通知は中断しても後任に渡さない。
HANDOVER, NOTE, BOOT = "handover", "note", "boot"


@final
class Spot(TypedDict):
    """会話の中の一つの発言を指す。"""
    conversation: str
    message: int


@final
class Talk(TypedDict):
    """ほかの会話からの発言は sender で分かる。依頼文と作業場所を添える最初の依頼にだけ task を付ける。"""
    task: NotRequired[str]
    needs_user: NotRequired[bool]


@final
class Replied(TypedDict):
    """この会話から送った依頼への返答。message は相手の会話での依頼の発言番号。"""
    kind: Literal["reply"]
    conversation: str
    message: int
    failed: NotRequired[Literal["interrupted", "lost"]]


@final
class Reported(TypedDict):
    kind: Literal["report"]
    task: str
    round: NotRequired[int]  # 2 回目から


@final
class Resulted(TypedDict):
    kind: Literal["result"]
    task: str
    cancelled: NotRequired[bool]


@final
class JobEnded(TypedDict):
    """returncode と label は表示用の控え。処理の判断には使わない。"""
    kind: Literal["job"]
    job: int
    returncode: int
    label: NotRequired[str]


@final
class LongJob(TypedDict):
    """変換した履歴でだけ、ジョブや時間が分からないことがある。"""
    kind: Literal["long_job"]
    job: NotRequired[int]
    conversation: NotRequired[str]
    minutes: NotRequired[int]


@final
class Available(TypedDict):
    kind: Literal["available"]
    task: str
    action: Literal["start", "resume"]


@final
class Booted(TypedDict):
    """unheard はこの会話で AI に届いていなかった通知の発言番号。"""
    kind: Literal["boot"]
    unheard: NotRequired[list[int]]


@final
class Unrevived(TypedDict):
    """再起動後の続きに返答がなかった。会話や理由が欠けるのは変換した履歴だけ。"""
    kind: Literal["unrevived"]
    conversation: NotRequired[str]
    reason: NotRequired[Literal["interrupted", "wake", "lost"]]


@final
class Briefed(TypedDict):
    """notes は前任に覚え書きを頼んだ発言を指す。覚え書きはその返答にある。"""
    kind: Literal["brief"]
    notes: NotRequired[list[Spot]]


@final
class HandedOver(TypedDict):
    kind: Literal["handover"]
    stage: Literal["prepare", "ask", "cancelled"]
    successor: NotRequired[str]  # ask のときだけ


@final
class PeerAsked(TypedDict):
    """別のホストからの依頼。conversation は相手の統括の ID、cut は前に同じ依頼が途切れた手元の発言。"""
    kind: Literal["peer_request"]
    host: str
    conversation: str
    request: str
    cut: NotRequired[Spot]


@final
class PeerReplied(TypedDict):
    kind: Literal["peer_reply"]
    host: str
    request: str
    conversation: NotRequired[str]
    failed: NotRequired[bool]


@final
class Permitted(TypedDict):
    """Chrome か computer_use で、ユーザーが確認の画面で答えた。host は操作先、target はサイトかアプリ（一覧や閲覧履歴なら Chrome か ComputerUse）。項目は、target のほかは GET /permission-requests と同じ。"""
    kind: Literal["permission"]
    request: str
    feature: Literal["chrome", "computer_use"]
    host: str
    target: str
    needs: str
    action: str | None
    result: Literal["allowed", "denied"]


Notice = (Replied | Reported | Resulted | JobEnded | LongJob | Available | Booted | Unrevived | Briefed | HandedOver
          | PeerAsked | PeerReplied | Permitted)
Metadata = Talk | Notice


@final
class Response(TypedDict):
    """AI が自分の返答に付ける印。"""
    needs_user: Literal[True]


_IDS = {name: f"{name}_id" for name in ("conversation", "message", "task", "job", "request", "successor")}
_SHAPE: Shape = {**_IDS, "unheard": "unheard_message_ids", "notes": ("notes", _IDS), "cut": ("interrupted_message", _IDS), "target": "target_name"}


def shown(metadata: Metadata) -> dict[str, object]:
    """API に出す形。保存の形は変えない。reply の failed だけは真偽でなく理由なので、名前を分ける。"""
    reply = "kind" in metadata and metadata["kind"] == "reply"
    result: dict[str, object] = rename(metadata, {**_SHAPE, **({"failed": "failure"} if reply else {})})
    return result


def parsed(found: dict[str, object]) -> Metadata:
    """API で読んだもの（shown の結果）を、保存と内部の形に戻す。"""
    return cast(Metadata, rename(found, {**inverse(_SHAPE), "failure": "failed"}))


def key(metadata: Metadata | None) -> str | None:
    """届いたかどうかを別に記録する通知や、通常の発言と分けて引き継ぐ通知を識別する。"""
    if metadata is None or "kind" not in metadata:
        return None
    if metadata["kind"] == "report":
        return f"report {metadata['task']}#{metadata.get('round', 1)}"
    if metadata["kind"] == "result":
        return f"result {metadata['task']}"
    if metadata["kind"] == "peer_request":
        return f"peer {metadata['request']}"
    if metadata["kind"] == "handover":
        return NOTE if metadata["stage"] == "ask" else HANDOVER
    return {"boot": BOOT, "brief": HANDOVER}.get(metadata["kind"])
