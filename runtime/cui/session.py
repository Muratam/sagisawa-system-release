"""表の統括の会話を追い、画面に出すものを順に決める。端末の操作と描画は知らない。

画面に確定して出すもの（Block）は発言の番号の順に一度だけ渡し、後から変わり得るものは Live に置く。
"""
import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from runtime import notices
from runtime.metadata import parsed

from .client import Client, Json, Lost, Offline, Refused

_RECENT = 20  # 最初に出す発言の数
_FAR = 50  # 離れている間に進んだ発言がこれより多ければ、直近だけを出す。
_STEPS = 10  # 途中から見る返答で、さかのぼって出す経過の数

_REASONS = {
    "limit": "利用上限に達しました", "auth": "AI の認証に失敗しました", "busy": "AI が混み合っています",
    "interrupted": "中断されました", "rejected": "AI に断られました", "closed": "途中で接続が切れました",
    "wake": "会話を復帰できませんでした",
}


@dataclass(frozen=True)
class Block:
    """確定した表示の 1 つ。text は発言や返答の本文で、制御文字を含み得る。

    端末に流した後は折りたためないため、notice は描くときに要点だけにし、ツールの実行は返答ごとに work の 1 つにまとめる。
    """
    kind: Literal["user", "notice", "text", "work", "answer", "ask", "mark", "error"]
    text: str
    note: str = ""
    number: int = 0  # notice と work の、発言の番号。詳細の画面で探すために添える。
    title: str = ""  # 通知の見出しか、畳んだ返答の宛先
    bad: bool = False  # 失敗の知らせ


@dataclass(frozen=True)
class Live:
    """返答の途中の様子。"""
    draft: str = ""
    tool: str = ""
    tools: int = 0  # 終えたものを含む、ツールの数
    since: str | None = None  # 返答を始めた時刻
    waiting: tuple[str, ...] = ()  # 順番を待つ発言


@dataclass(frozen=True)
class Turn:
    """詳細の画面に出す、発言 1 件の全部。"""
    front: str
    total: int  # その会話の発言の数
    message: Json
    progress: Json
    title: str = ""  # ユーザー以外の発言の種類


@dataclass(frozen=True)
class Outcome:
    """sent が None なら、届いたか分からない。"""
    sent: bool | None
    note: str = ""


def failure(message: Json) -> str:
    if message["status"] == "unknown":
        return "返答を確認できませんでした。処理が進んでいることもあります"
    text = _REASONS.get(message["reason"] or "", "返答に失敗しました")
    if message["resets_at"]:
        text += f"（{datetime.fromisoformat(message['resets_at']).astimezone():%m/%d %H:%M} に戻る見込み）"
    return text


def failed(step: Json) -> bool:
    return step["kind"] == "tool" and (step["state"] == "failed" or bool(step["returncode"]))


def span(start: str, end: str | None = None) -> str:
    """かかった時間。end がなければ今まで。"""
    until = datetime.fromisoformat(end) if end else datetime.now(timezone.utc)
    seconds = max(0, int((until - datetime.fromisoformat(start)).total_seconds()))
    hours = f"{seconds // 3600}:{seconds // 60 % 60:02}" if seconds >= 3600 else str(seconds // 60)
    return f"{hours}:{seconds % 60:02}"


def _bad(metadata: Json) -> bool:
    return bool(metadata.get("returncode") or metadata.get("failed") or metadata.get("failure") or metadata.get("kind") == "unrevived")


def _late(number: int, step: Json) -> Block:
    return Block("answer", step["text"], f"#{number} に遅れて届いた返答")


def _rest(answer: str, shown: Iterable[str]) -> str:
    """追加指示があった返答は、途中の文から始まることがある。もう出した段落を除く。"""
    rest = answer.strip()
    for text in shown:
        if text and rest.startswith(text + "\n"):
            rest = rest[len(text):].strip()
    return rest or answer


class Session:
    def __init__(self, client: Client, show: Callable[[list[Block]], None], update: Callable[[], None]) -> None:
        self._client = client
        self._show = show  # 確定した表示を加える。
        self._update = update  # front・status・live が変わったかもしれない。
        self.front = ""
        self.provider = ""
        self.status = "接続しています"
        self.live = Live()
        self.fronts = list[str]()  # 開いてからの表の統括。詳細の画面で、交代の前にも戻れるようにする。
        self.asks = dict[str, str]()  # ユーザーの答えを待っているタスクと、その質問
        self._stale = True  # asks を読み直す。
        self.past = list[str]()  # 前からあるユーザーの発言。入力の履歴に使う。
        self._link = ""
        self._names = dict[str, Json]()  # 一度調べた会話の役割とタスク番号は変わらない。
        self._cursor: int | None = None
        self._changed = asyncio.Event()
        self._connected = False
        self._next = 1  # まだ出し終えていない最初の発言
        self._headed = False  # _next の発言の本文を出した。以下の 6 つは、そのときに初めの値へ戻す。
        self._steps = 0  # _next の返答の、出した経過の数
        self._texts = list[str]()  # そのうち途中の文
        self._tools = 0  # そのうちツールの実行
        self._failed = 0  # そのうち失敗
        self._steered = False  # そのうちに追加指示がある。
        self._fresh = True  # 経過をまだ読んでいない。
        self._late = dict[int, int]()  # 出し終えた発言の経過の数。遅れた返答は、この後に加わる。
        self._answered = set[int]()  # 遅れた返答が届いた発言

    async def run(self) -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(self._follow())
            group.create_task(self._refresh())

    async def _follow(self) -> None:
        """イベントは、読み直すきっかけにだけ使う。切れたら、最後に読んだ番号からつなぎ直す。"""
        delay = 0.5
        while True:
            try:
                if self._cursor is None:
                    self._cursor = await self._client.end()  # 履歴より先に読み、間のイベントを落とさない。
                async for event in self._client.events(self._cursor):
                    self._cursor = int(event["id"])
                    self._hear(event)
                    delay = 0.5
            except Refused as error:
                if error.code == 409:
                    self._cursor = None  # 記録が別のものに替わった。
            except OSError:
                pass
            self._connected, self._stale = False, True
            self._state("つながりません。つなぎ直しています")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5)
            self._changed.set()

    def _hear(self, event: Json) -> None:
        kind = str(event["type"])
        if event["conversation_id"] == self.front and kind == "message.late":
            self._answered.add(event["message_id"])
        if kind in ("task.question", "task.resumed", "task.completed", "task.cancelled"):
            self._stale = True
            self._changed.set()
        if kind.startswith(("supervisor.", "system.")) or (
                event["conversation_id"] == self.front and kind.startswith(("message.", "conversation."))):
            self._changed.set()

    def _state(self, status: str) -> None:
        if status != self.status:
            self.status = status
            self._update()

    async def _refresh(self) -> None:
        """画面に出すのはここだけで、順番と一度だけであることを保つ。"""
        self._changed.set()
        while True:
            try:
                # 経過はイベントに流れないため、返答中は 1 秒ごとに読む。
                await asyncio.wait_for(self._changed.wait(), 1 if self.live.since or not self._connected else None)
            except TimeoutError:
                pass
            whole = self._changed.is_set() or not self._connected
            self._changed.clear()
            try:
                await (self._sync() if whole else self._progress())
                self._connected = True
            except (OSError, Refused):
                self._connected, self._stale = False, True
                self._state("つながりません。つなぎ直しています")
            self._update()

    async def _sync(self) -> None:
        status = await self._client.get("/status")
        self._names.update({call["id"]: call for call in status["conversations"]})
        supervisor = status["supervisor"]
        front = supervisor["front_id"] or ""
        if front:
            detail = await self._client.get(f"/conversations/{front}")
            if (front, detail["link"]) != (self.front, self._link):
                await self._switch(front, detail)
            await self._read(detail["message_count"])
        if self._stale:
            await self._ask()
        handover = supervisor["handover"]
        if status["restarting"]:
            self._state("再起動を待っています。発言は再起動の後に送れます")
        elif not front:
            self._state("統括がいません" + ("。使える AI がないため、sagisysctl status で直し方を確認してください" if supervisor["start_failure"] else ""))
        elif not supervisor["front_running"]:
            self._state("統括は終了しています。発言は送れません")
        elif handover:
            self._state(f"{handover['successor_id']} への交代を準備しています")
        else:
            self._state("")

    async def _ask(self) -> None:
        """ユーザー宛ての質問。全文を一度だけ流し、答えが済むまで asks に残す。"""
        self._stale = False
        tasks = await self._client.get("/tasks?completed=false")
        asks = {task["id"]: task["work"]["question"] for task in tasks["items"]
                if task["work"]["question"] and task["work"]["question_target"] == "user"}
        self._show([Block("ask", f"{number} があなたの答えを待っています\n{text}")
                    for number, text in asks.items() if self.asks.get(number) != text])
        self.asks = asks

    async def _switch(self, front: str, detail: Json) -> None:
        if self.front:
            await self._leave()
            self._show([Block("mark", f"統括が {self.front} から {front} に交代しました")])
        total = detail["message_count"]
        self.front, self._link, self.provider = front, detail["link"], detail["provider"]
        self.fronts = [*(name for name in self.fronts if name != front), front]
        self._next, self._headed = max(1, total - _RECENT + 1), False
        self._late.clear()
        self._answered.clear()
        self.live = Live()
        if self._next > 1:
            self._show([Block("mark", f"{front} の直近の {_RECENT} 件（前に {self._next - 1} 件）")])

    async def _leave(self) -> None:
        """前任の最後の返答を出し終える。交代の直後は、まだ閉じている途中のことがある。"""
        for _ in range(10):
            try:
                await self._read((await self._client.get(f"/conversations/{self.front}"))["message_count"])
            except Refused:  # 記録が別のものに替わり、前の会話がない。
                return
            if not self._headed and not self.live.waiting:
                return
            await asyncio.sleep(0.5)
        self._show([Block("error", f"{self.front} の返答を確認できないまま交代しました")])

    async def _read(self, total: int) -> None:
        if total - self._next >= _FAR:
            skipped = total - _RECENT + 1 - self._next
            self._show([Block("mark", f"離れている間の {skipped} 件を省きました")])
            self._next, self._headed = self._next + skipped, False
        first = not self.past
        messages = list[Json]()
        if self._next <= total:
            numbers = ",".join(str(n) for n in range(self._next, total + 1))
            messages = (await self._client.get(f"/conversations/{self.front}/messages?message={numbers}"))["items"]
        if first:
            self.past = [m["text"] for m in messages if m["source"] == "user"]
        for index, message in enumerate(messages):
            followed = self._headed  # 返答の途中から見ていた。
            if not self._headed:
                self._show([await self._head(message)])
                self._headed, self._steps, self._steered, self._fresh = True, 0, False, True
                self._tools = self._failed = 0
                self._texts.clear()
            if message["status"] == "pending":
                before = self.live if followed else Live()
                self.live = Live(before.draft, before.tool, before.tools, message["started_at"] or message["received_at"],
                                 tuple(m["text"] for m in messages[index + 1:]))
                await self._progress()
                break
            await self._close(message, followed)
        else:
            self.live = Live()
        await self._overdue()

    async def _learn(self, identifier: str) -> Json:
        if identifier not in self._names:
            self._names[identifier] = await self._client.get(f"/conversations/{identifier}")
        return self._names[identifier]

    async def _entitle(self, front: str, message: Json) -> tuple[str, str]:
        """ユーザー以外の発言に見出しを付ける。本文が空なら metadata から補う。"""
        metadata = message.get("metadata") or {}
        peer = str(metadata.get("kind", "")).startswith("peer_")  # 別のホストの会話 ID は手元で引かない。
        for identifier in (message["sender_id"], None if peer else metadata.get("conversation_id")):
            if identifier:
                await self._learn(identifier)

        def find(identifier: str) -> str:
            found = self._names[identifier]
            return notices.name(found["role"], identifier, found["task_id"] or found["partner_id"] or identifier)

        known = parsed(metadata)
        return notices.title(message["sender_id"], known, front, find), message["text"] or notices.body(known, find)

    async def _head(self, message: Json) -> Block:
        if message["source"] == "user" and not message["sender_id"]:
            return Block("user", message["text"])
        title, text = await self._entitle(self.front, message)
        return Block("notice", text, number=message["id"], title=title, bad=_bad(message.get("metadata") or {}))

    async def _addressee(self, message: Json) -> str:
        """ホームの replyTo と同じ規則で返送先を示す。統括からの依頼には返送しない。届いたか分からないものは区別する。"""
        metadata, reply = message.get("metadata") or {}, message["reply"]
        if metadata.get("kind") == "peer_request":
            return f"→ {metadata['host']} 統括"
        if not message["sender_id"] or reply and reply["state"] == "unneeded":
            return ""
        sender = await self._learn(message["sender_id"])
        if sender["role"] == "supervisor":
            return ""
        state = {"waiting": " 返送中", "missed": " 届いていない"}.get(reply["state"], "") if reply else ""
        return f"→ {sender['task_id'] or sender['partner_id'] or sender['id']}{state}"

    async def _close(self, message: Json, followed: bool) -> None:
        """返答を終えた発言の残りを出す。ツールの実行と、見ていなかった返答の経過は、件数だけを出す。"""
        number, done, late = message["id"], message["status"] == "completed", list[Json]()
        folded = ""
        to = await self._addressee(message) if done else ""
        steered = self._steered
        if message["step_count"] > self._steps:
            count = message["step_count"]
            if followed or not done or to:  # 失敗した発言には、遅れた返答が届いていることがある。
                steps = (await self._client.get(f"/conversations/{self.front}/messages/{number}/progress"))["steps"][:count]
                steered = steered or any(step["kind"] == "steer" for step in steps)
                late = [step for step in steps[self._steps:] if step["kind"] == "late"]
                if followed:
                    self._pass([step for step in steps if step not in late], closed=True)
                count -= len(late)
            if not followed and count:
                folded = f"途中の経過 {count} 件"
        if self._tools:
            folded = f"ツール {self._tools} 件" + (f"（うち失敗 {self._failed} 件）" if self._failed else "")
        if folded:
            if message["started_at"] and message["finished_at"]:
                folded += f" · {span(message['started_at'], message['finished_at'])}"
            self._show([Block("work", folded, number=number)])
        if done:
            answer = message["answer"] or ""
            if to and not steered and not message.get("response_metadata"):  # 全文は詳細画面で読める。
                self._show([Block("notice", answer, number=number, title=to)])
            else:
                self._show([Block("answer", _rest(answer, self._texts) if self._steered else answer, to)])
        else:
            self._show([Block("error", f"#{number} {failure(message)}")])
        self._show([_late(number, step) for step in late])
        self._late[number] = message["step_count"]
        self._next, self._headed = number + 1, False

    async def _progress(self) -> None:
        """_next の返答の経過。終わっていれば、次の _sync が閉じる。"""
        progress = await self._client.get(f"/conversations/{self.front}/messages/{self._next}/progress")
        if progress["status"] != "pending":
            self._changed.set()
            return
        steps = progress["steps"]
        if self._fresh and len(steps) > _STEPS * 2:
            self._steps = len(steps) - _STEPS
            self._count(steps[:self._steps])
            self._show([Block("work", f"これまでの経過 {self._steps} 件", number=self._next)])
        self._fresh = False
        self._pass(steps)
        left = steps[self._steps:]  # 実行中のツールと、それを待って確定して出せない後の経過
        running = [step for step in left if step["kind"] == "tool" and step["state"] == "running"]
        draft = "\n\n".join([*(step["text"] for step in left if step["kind"] == "text"), progress["draft"]])
        self.live = Live(draft, str(running[-1]["text"] or running[-1]["tool"]) if running else "",
                         self._tools + sum(step["kind"] == "tool" for step in left), self.live.since, self.live.waiting)

    def _count(self, steps: list[Json]) -> None:
        self._tools += sum(step["kind"] == "tool" for step in steps)
        self._failed += sum(failed(step) for step in steps)

    def _pass(self, steps: list[Json], *, closed: bool = False) -> None:
        """状態の決まった経過を、番号の順に出す。ツールの実行は数えておき、返答を閉じるときにまとめる。"""
        blocks = list[Block]()
        for step in steps[self._steps:]:
            if step["state"] == "running" and not closed:
                break
            self._steps += 1
            if step["kind"] == "tool":
                self._count([step])
            elif step["kind"] == "steer":
                self._steered = True
                blocks.append(Block("user", step["text"], "追加指示" if step["state"] == "done" else "追加指示（届いたか不明）"))
            else:
                blocks.append(Block("text", step["text"]))
                self._texts.append(step["text"].strip())
        if blocks:
            self._show(blocks)

    async def _overdue(self) -> None:
        """返答を閉じた後に届いた文。"""
        for number in sorted(self._answered):
            if number >= self._next:
                continue
            if number in self._late:  # 出していない古い発言への返答は省く。
                progress = await self._client.get(f"/conversations/{self.front}/messages/{number}/progress")
                self._show([_late(number, step) for step in progress["steps"][self._late[number]:] if step["kind"] == "late"])
                self._late[number] = len(progress["steps"])
            self._answered.discard(number)

    async def turn(self, front: str, number: int) -> Turn | None:
        """詳細の画面のために読む。number が範囲の外なら最後の発言にし、発言がなければ None を返す。"""
        total = (await self._client.get(f"/conversations/{front}"))["message_count"]
        if not total:
            return None
        number = number if 0 < number <= total else total
        message = await self._client.get(f"/conversations/{front}/messages/{number}")
        progress = await self._client.get(f"/conversations/{front}/messages/{number}/progress")
        if message["source"] == "user" and not message["sender_id"]:
            return Turn(front, total, message, progress)
        title, text = await self._entitle(front, message)
        return Turn(front, total, {**message, "text": text}, progress, title)

    async def send(self, text: str) -> Outcome:
        """その時点の表に送る。断られたことが確かなときだけ宛先を選び直し、成否が分からなければ送り直さない。"""
        target, reason = ("", ""), ""
        while True:
            try:
                status = await self._client.get("/status")
            except (OSError, Refused):
                return Outcome(False, "ランタイムにつながらないため、送っていません")
            front, instance = status["supervisor"]["front_id"], str(status["instance"])
            last = next((c["message_count"] for c in status["conversations"] if c["id"] == front), None)
            if last is None:
                return Outcome(False, "統括が動いていないため、送っていません")
            if target == (front, instance):  # 宛先は変わっていないのに断られた。
                return Outcome(False, f"送っていません: {reason}")
            target = front, instance
            try:
                await self._client.request("POST", f"/conversations/{front}/messages", {"text": text}, instance=instance)
            except Offline:
                return Outcome(False, "ランタイムにつながらないため、送っていません")
            except Refused as error:
                reason = str(error)  # 直前に交代したか、再起動した。
                continue
            except Lost:
                return await self._find(front, last, text)
            self._changed.set()
            return Outcome(True)

    async def _find(self, front: str, last: int, text: str) -> Outcome:
        """応答を読めなかった発言を、last 番より後の履歴から探す。つながるまで待つ。"""
        while True:
            try:
                total = (await self._client.get(f"/conversations/{front}"))["message_count"]
                numbers = ",".join(str(n) for n in range(last + 1, total + 1))
                found = ((await self._client.get(f"/conversations/{front}/messages?message={numbers}"))["items"]
                         if numbers else [])
            except Refused:
                return Outcome(None, "届いたか確かめられません。履歴を読めませんでした")
            except OSError:
                await asyncio.sleep(1)
                continue
            self._changed.set()
            same = next((m["id"] for m in found if m["source"] == "user" and not m["sender_id"] and m["text"] == text), None)
            if same is None:
                return Outcome(None, "応答がなく、履歴にも見当たりません。Enter で送り直せます")
            return Outcome(True, f"応答はありませんでしたが、同じ本文の発言が {front} の #{same} にあります")
