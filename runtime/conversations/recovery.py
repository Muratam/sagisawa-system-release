from collections.abc import Callable, Sequence

from ..history import History, Message, Reply
from ..jobs import Job
from ..notices import Composed
from ..places import Places
from ..steps import shorten


UNRETURNED = "\n返答か失敗をまだ知らせていない依頼（送り直す前に履歴と実際の状態を確認）: "
UNSENT = "\n依頼元にまだ返送していない、完了・取りやめの結果（送り直す前に依頼元の履歴を確認）: "
UNTOLD = "\n終了を知らせていないジョブ: "


def cut_jobs(jobs: list[Job], *, owner: bool = False) -> str:
    """再起動のために止めたコマンド。本文は載せない。owner なら起動した会話を添える。"""
    if not jobs:
        return ""
    label = "再起動で止めた（起動した会話は動いていない）" if owner else "再起動で止めた"
    return f"\n{label}: " + "、".join(
        f"#{job.number} {shorten(' '.join(job.description.split()), 100)}" + (f"（{job.origin}）" if owner else "")
        for job in jobs) + (
        "\nランタイムは再実行しません。途中で切れているため、作業場所の状態（git の index.lock など）を確かめてから、"
        "要るものだけ自分で起動し直してください。")


def refer(history: History, message: Message, attached: int = 0) -> str:
    """本文は載せず、後任が履歴を読んで判断できる参照だけを伝える。"""
    if message.status == "completed":
        state = "交代の準備中に回答済み"
    elif history.interrupted(message):
        state = "返答を中断。明示の指示があるまで再開しないでください"
    else:
        state = "未送信" if not message.sent else "途中で失敗" if message.status == "failed" else "届いたか不明"
    if attached:
        state += f"・添付 {attached} 件は引き継いでいません。必要なら添付し直しを頼んでください"
    return f"{history.id} の発言 {message.id}（{state}）"


def unreturned(history: History, message: Message) -> str:
    """返送していない依頼や結果の参照。返答や失敗の本文は載せない。"""
    state = ("返答あり" if message.status == "completed" else "返答を中断" if history.interrupted(message)
             else "未送信" if not message.sent else "途中で失敗" if message.status == "failed" else "結果不明")
    return f"{history.id} の発言 {message.id}（{state}）"


def resumed(
    history: History, front: str, jobs: list[int], cut: list[Job], replies: list[tuple[History, Message, Reply]],
    noted: Sequence[Message], places: Places,
) -> str:
    """再開後の最初の発言に添える。中断した発言は自動で送り直さない。"""
    text = ("【ランタイム通知・再開】終了していた会話を再開しました。止まっている間の変化は届いていません。"
            "実行中だったコマンドやタスクは、続ける前に今の状態を確かめてください。"
            f"今の作業場所は {places.room(history.role, history.number)} です。")
    if history.role == "worker":
        text += f"ここはタスクの完了後に中身ごと消えるので、残すものは {places.kept(history.role, history.number)} に置いてください。"
    if history.role == "supervisor" and history.number != front:
        text += f"今の表は {front} です。以前の担当は移っている場合があります。"
    if left := history.unanswered():
        text += ("返答を確認できていない発言があります。自動では送り直していません: "
                 + "、".join(refer(history, m) for m in left))
    if noted:
        text += ("統括の交代は中止になりました。このまま仕事を続け、覚え書きを頼んだ後に届いた発言で、"
                 "後任に任せるつもりだったものにも対応してください。")
        if noted[1:]:
            text += "該当する発言: " + "、".join(refer(history, m) for m in noted[1:])
    if replies:
        text += UNRETURNED + "、".join(unreturned(h, m) for h, m, _ in replies)
    if jobs:
        text += UNTOLD + "、".join(f"#{number}" for number in jobs)
    return text + cut_jobs(cut)


def recalled(
    history: History, jobs: list[int], stopped: list[Job], replies: list[tuple[History, Message, Reply]],
    compose: Callable[[Message], Composed],
) -> str:
    """休止から復帰した発言に添える。ふだんは空で、AI に届いていないものがあるときだけ伝える。"""
    unheard, cut = history.unheard()
    text = ""
    if unheard:
        text += "\n復帰に失敗するなどして、届いていなかった通知:\n" + "\n".join(compose(m).text for m in unheard)
    if cut:
        text += "\n返答の途中で接続が切れた発言（自動では送り直していません）: " + "、".join(refer(history, m) for m in cut)
    if replies:
        text += UNRETURNED + "、".join(unreturned(h, m) for h, m, _ in replies)
    if jobs:
        text += UNTOLD + "、".join(f"#{number}" for number in jobs)
    text += cut_jobs(stopped)
    return f"【ランタイム通知】{text}" if text else ""
