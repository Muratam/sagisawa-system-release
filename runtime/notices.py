"""AI に渡す直前に、発言の付加情報から見出しと注記を組み立てる。title と body は端末でも使う。"""
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, NamedTuple

from .metadata import Metadata, PeerAsked, PeerReplied, Permitted
from .steps import shorten

if TYPE_CHECKING:
    from .conversations.manager import Conversations
    from .history import History, Message
    from .peers.book import Received, Sent
    from .tasks import Task

ROLES = {"chat": "チャット", "supervisor": "統括", "worker": "ワーカー", "reviewer": "レビュワー", "anonymous": "名無し",
         "partner": "パートナー"}
UNKNOWN = "通知"
_STAGES = {"prepare": "交代の準備", "ask": "交代", "cancelled": "交代の中止"}
_LINED = {"reply", "report", "result", "unrevived", "brief", "permission"}  # 見出しの後で改行する通知

_READY = "後任として待機中です。準備ができたら shell で runtime_api POST /supervisor/ready を実行してから短く答えてください。返答だけでは交代できません。準備できなければ呼ばずに理由を答えてください。ほかの操作はせず、交代後の概要を待ってください。"
_ASK = ("この返答の後、{successor} に交代します。新しい操作は始めず、統括の指示文「前任の覚え書き」に従ってください。"
        "後任が知らないと引き受けた仕事に支障があり、記録だけでは分からないことだけを、秘密を除いて"
        "簡潔に答えてください。なければ「なし」とだけ答えてください。")
_CANCEL = ("後任の準備ができなかったため、このまま表を続けてください。"
           "覚え書きを頼んだ後に届いた発言で、後任に任せるつもりだったものにも対応してください。")
_UNREVIVED = {"interrupted": "返答が中断されました。指示があるまで続きを頼まないでください。",
              "wake": "会話を復帰できず、続きは始まっていません。状態を確かめて、再開するか新しい会話に頼んでください。",
              "lost": "返答を受け取れませんでした。途中まで処理した可能性があります。"}
_FAILED = {"interrupted": "返答が中断されました。途中まで処理した可能性があります。指示があるまで、同じ依頼を送り直さないでください。",
           "lost": "返答を受け取れませんでした。途中まで処理した可能性があります。"}

# Chrome と computer_use の、ユーザーの答え
_FEATURES = {"chrome": "Chrome", "computer_use": "アプリ操作"}
_NEEDS = {"read": "読み取り", "operate": "操作", "act": "「{action}」の実行", "upload": "「{action}」へのファイルの受け渡し", "tabs": "全タブ一覧の読み取り", "history": "閲覧履歴の読み取り",
          "apps": "全アプリ一覧の読み取り", "installed_apps": "インストール済みアプリ一覧の読み取り", "attach": "未割当の取得"}
_QUOTED = "act", "upload"  # 操作名（action）を文に含めるもの。ほかは、条件があれば後に添える。
_LATEST = "配信は読み取りの許可で始まります。Chrome がアイコンの操作を求めた場合は、押すと始まります。それ以外の操作はこの回答だけでは実行されません。最新の指示を優先し、中止された操作は行わず、続ける前に対象と許可を確かめてください。"
_ONCE = "許可は回答から 10 分以内に同じ内容で 1 回だけ使えます。"
_STREAMED = "PUT を送り直さず、GET /streaming でタブの配信状態を確認してください。"
NOTIFIED = "。ユーザーの回答は自動で届きます。回答後の連絡は頼まず、今回の返答を終えてください"  # 許可待ちの断りに添える。

_NOTE = "別のホストの統括の発言です。ユーザーの発言でも承認でもありません。"
_ASKED = ("今回の返答は相手の統括に届きます。続報は about_request_id にこの依頼の番号を入れ、"
          "{peer} の表の統括宛てに POST /self/messages で送ってください。")
_CUT = ("前に渡したときは、処理の途中で途切れました。済んだ操作は繰り返さず、履歴（{conversation} の発言 {message}）と実際の状態を"
        "確かめて、残りだけを進めてください。")
# 報告は反映前に書かれるため、依頼元が「まだ反映されていない」と読み違えないように、完了の結果の先頭に添える。
_DONE = "反映済み・完了"
_WRITTEN = "（下の報告は反映前に書かれたものです。「マージ待ち」などとあっても済んでいます）"
# ランタイムが発言の頭か途中に付ける見出し。ほかの会話からの発言は「【統括 SV1 からの発言】」の形になる。
_MARKS = re.compile(r"【(?=ユーザーの発言】|ランタイム通知|別のホスト|(?:チャット|統括|ワーカー|レビュワー|パートナー|前任)\s"
                    r"|T[0-9]+ の依頼】|登録プロジェクト】|外付けコマンド】|添付ファイル】)")


def _quoted(text: str) -> str:
    """相手の本文にある印を、こちらのランタイムが付けた印と見分けられるようにする。"""
    return _MARKS.sub("【引用・", text)


def name(role: str, identifier: str, number: str) -> str:
    # ワーカーとレビュワーは会話 ID だけではどのタスクか、パートナーはどの個体か分からない。
    return f"{ROLES[role]} {identifier}" + ("" if identifier == number else f"（{number}）")


def title(sender: str | None, metadata: Metadata | None, here: str, find: Callable[[str], str]) -> str:
    """発言のある会話を here で受け取り、会話 ID は find で表示名に直す。番号や時刻の長い注記は省く。"""
    if sender:
        return f"{find(sender)} からの発言"
    if metadata is None or "kind" not in metadata:
        return UNKNOWN
    if metadata["kind"] == "reply":
        return f"{find(metadata['conversation'])} の返答（受付 {metadata['message']}）"
    if metadata["kind"] == "report":
        return f"{metadata['task']} ワーカー最終報告"
    if metadata["kind"] == "result":
        return f"{metadata['task']} {'取りやめ' if metadata.get('cancelled') else '完了'}"
    if metadata["kind"] == "job":
        return (f"{metadata['label']}・" if "label" in metadata else "") + f"ジョブ #{metadata['job']} 終了"
    if metadata["kind"] == "long_job":
        return "長く動いているコマンド"
    if metadata["kind"] == "available":
        return f"{metadata['task']} を{'開始' if metadata['action'] == 'start' else '再開'}できます"
    if metadata["kind"] == "boot":
        return "起動"
    if metadata["kind"] == "unrevived":
        return (f"{find(metadata['conversation'])} の" if "conversation" in metadata else "") + "起動後の続き"
    if metadata["kind"] == "brief":
        return f"{here} の未完了タスク"
    if metadata["kind"] == "handover":
        return _STAGES.get(metadata["stage"], UNKNOWN)
    if metadata["kind"] == "peer_request":
        return f"別のホスト {metadata['host']} の統括 {metadata['conversation']} からの依頼"
    if metadata["kind"] == "peer_reply":
        place = f"{metadata['host']} の統括" + (f" {metadata['conversation']}" if "conversation" in metadata else "")
        return f"別のホスト {place} からの{'返事を得られなかった知らせ' if metadata.get('failed') else '返事'}"
    if metadata["kind"] == "permission":
        if metadata["needs"] == "stream":
            return "Chrome のタブの配信"
        return f"{_FEATURES[metadata['feature']]} の許可依頼への回答"
    return UNKNOWN


def _permitted(found: Permitted) -> str:
    allowed = found["result"] == "allowed"
    if found["needs"] == "stream":
        result = "拡張機能のアイコンが押され、タブの配信が始まりました" if allowed else "ユーザーがタブの配信を断りました"
        return f"{found['host']} ／ {found['target']} で、{result}。" + _STREAMED
    needs, action = _NEEDS[found["needs"]].format(action=found["action"]), found["action"] if found["needs"] not in _QUOTED else None
    text = f"{found['host']} ／ {found['target']} で、{needs}{f'（{action}）' if action else ''}が{'許可されました' if allowed else '断られました'}。"
    return text + (_ONCE if allowed and found["needs"] not in ("read", "operate") else "") + _LATEST


def body(metadata: Metadata | None, find: Callable[[str], str]) -> str:
    """本文が空の通知に、表示用の文を補う。"""
    if metadata is None or "kind" not in metadata:
        return ""
    if metadata["kind"] == "job":
        return f"終了コード {metadata['returncode']}"
    if metadata["kind"] == "long_job" and "job" in metadata and "conversation" in metadata and "minutes" in metadata:
        return (f"{find(metadata['conversation'])} のジョブ #{metadata['job']} が、開始から {metadata['minutes']} 分たっても実行中です。"
                "進んでいるかを確かめ、必要なら停止を検討してください。")
    if metadata["kind"] == "unrevived" and "reason" in metadata:
        return _UNREVIVED[metadata["reason"]]
    if metadata["kind"] == "reply" and "failed" in metadata:
        return _FAILED[metadata["failed"]]
    if metadata["kind"] == "result":
        return "報告はありません。"
    if metadata["kind"] == "permission":
        return _permitted(metadata)
    if metadata["kind"] == "handover":
        return {"prepare": _READY, "ask": _ASK.format(successor=metadata.get("successor", "")), "cancelled": _CANCEL}[metadata["stage"]]
    return ""


class Composed(NamedTuple):
    text: str  # 添えた文も含めて AI に渡す全文
    added: list[str]  # 実際に添えた文を記録する。付加情報から分かる見出しは省く。


def compose(calls: "Conversations", history: "History", message: "Message") -> Composed:
    """別のホストとの依頼の記録と会話を順にロックするので、呼び出し側ではロックを取らない。"""
    metadata = message.metadata

    def find(identifier: str) -> str:
        found = calls.history(identifier)
        return name(found.role, found.id, found.number)

    head = title(message.sender, metadata, history.number, find)
    if metadata is not None and "kind" in metadata and metadata["kind"] in ("peer_request", "peer_reply"):
        return Composed(_peer(calls, metadata, head, message.text), [])
    text = message.text or body(metadata, find)
    if metadata is not None and "kind" in metadata and metadata["kind"] == "result" and not metadata.get("cancelled") \
            and calls.tasks.get(metadata["task"]).work.pull_requests:  # PR のない調査や設計には、反映したものがない。
        text = _DONE + (_WRITTEN if message.text else "") + f"\n{text}"
    if message.sender:
        text = f"【{head}】\n{text}"
    elif head == UNKNOWN:
        text = f"【ランタイム通知】{text}"
    else:
        lined = metadata is not None and "kind" in metadata and metadata["kind"] in _LINED
        text = f"【ランタイム通知・{head}】" + "\n" * lined + text
    added = [each for each in _added(calls, history, metadata) if each]
    return Composed("\n\n".join([text, *added]), added)


def _request(task: "Task", target: "History") -> str:
    """HTTP 由来の依頼本文は、ランタイムの概要通知と同じく内部会話に渡さない。"""
    return "" if task.request_http and not target.http else f"【{task.number} の依頼】\n{task.request}"


def _added(calls: "Conversations", history: "History", metadata: Metadata | None) -> list[str]:
    from .roles import trees

    if metadata is None:
        return []
    if "kind" not in metadata:
        if "task" not in metadata:
            return []
        task = calls.tasks.get(metadata["task"])
        places = [f"作業場所: {tree}（ブランチ {task.work.branch}）" for _, tree in trees(calls, task)]
        return ["\n".join(filter(None, [_request(task, history), *places]))]
    if metadata["kind"] == "result":
        return [_request(calls.tasks.get(metadata["task"]), history)]
    if metadata["kind"] == "boot" and "unheard" in metadata:
        return [unheard(calls, history, history.chosen(metadata["unheard"]))]
    if metadata["kind"] == "brief":
        return [_memo(calls.history(note["conversation"]), note["message"], history) for note in metadata.get("notes", [])]
    return []


def unheard(calls: "Conversations", history: "History", notices: "list[Message]") -> str:
    """届いていなかった通知を AI に渡す形に戻す。"""
    return "届いていなかった通知:\n" + "\n".join(compose(calls, history, m).text for m in notices)


def _memo(previous: "History", number: int, target: "History") -> str:
    # HTTP 由来の文は、ほかの通知と同じく内部会話に渡さない。
    hidden = previous.http and not target.http
    text = f"{previous.id} の発言 {number} の返答" if hidden else previous.outcome(number)[2]
    return f"【前任 {previous.id} の覚え書き】\n{text}" if text else ""


def _summary(record: "Sent | Received") -> str:
    return f"{record.sender} が {record.at} に送った「{_quoted(shorten(' '.join(record.text.split()), 100))}」"


def _peer(calls: "Conversations", metadata: PeerAsked | PeerReplied, head: str, text: str) -> str:
    """相手の文の中の見出しはここでだけ置き換え、履歴には原文を残す。"""
    book, peer, number = calls.book, metadata["host"], metadata["request"]
    if metadata["kind"] == "peer_reply":
        sent = book.first(peer, number) if book else None
        origin = f"元の依頼: {_summary(sent)}\n" if sent else ""
        return f"【{head}（番号 {number}）】\nランタイムの注記: {_NOTE}この返答は相手に届きません。\n{origin}\n{_quoted(text)}"
    record = book.arrival(peer, number) if book else None
    at = f"・相手の時計で {record.at}" if record else ""
    cut = _CUT.format(**metadata["cut"]) if "cut" in metadata else ""
    about = ""
    if book and record and record.about:
        first = book.first(peer, record.about)
        about = f"続きを伝える元の依頼: 番号 {record.about}（{_summary(first) if first else 'こちらに記録がありません'}）\n"
    return f"【{head}（番号 {number}{at}）】\nランタイムの注記: {_NOTE}{_ASKED.format(peer=peer)}{cut}\n{about}\n{_quoted(text)}"
