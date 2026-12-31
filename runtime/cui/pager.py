"""発言 1 件の全文と経過を、端末の別の画面に出す。閉じると、会話と入力中の文がそのまま戻る。"""
import asyncio
import sys
from contextlib import suppress

from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import ANSI, AnyFormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.output import ColorDepth, Output

from .client import Refused
from .render import BODY, Renderer, fit
from .session import Session, Turn, span

RESIZE = 0.5 if sys.platform == "win32" else None  # 大きさの変更を見に行く秒数。Linux と macOS では SIGWINCH で届く。
_HINTS = ("Home・End 端へ", "PageUp・PageDown 送る", "↑↓ 移動", "←→ 前後の発言", "q 戻る")


class Pager:
    def __init__(self, session: Session, renderer: Renderer, output: Output) -> None:
        self._session = session
        self._renderer = renderer
        self._at = session.fronts[-1], 0  # 会話と発言の番号。0 は最後の発言
        self._turn: Turn | None = None
        self._total: int | None = None  # 会話の発言の数。読むまでは None
        self._note = "読んでいます"
        self._lines = list[str]()
        self._width = 0  # _lines を整形した幅。0 なら整形し直す。
        self._top = 0
        self._moved = asyncio.Event()
        self._new = 0  # 開いている間に会話に加わった表示の数
        self.app = Application[None](
            Layout(HSplit([
                Window(FormattedTextControl(self._head), height=2),
                Window(FormattedTextControl(self._body, show_cursor=False)),
                Window(FormattedTextControl(self._foot), height=2),
            ])),
            key_bindings=self._keys(), output=output, color_depth=ColorDepth.from_env(), full_screen=True,
            terminal_size_polling_interval=RESIZE)

    async def run(self) -> None:
        loading = asyncio.create_task(self._load())
        try:
            await self.app.run_async()
        finally:
            loading.cancel()
            with suppress(asyncio.CancelledError):
                await loading

    async def _load(self) -> None:
        """返答中の発言は、1 秒ごとに読み直す。"""
        while True:
            self._moved.clear()
            at = self._at
            try:
                turn = await self._session.turn(*at)
            except (OSError, Refused):
                self._note = "読めません。つなぎ直しています"
            else:
                if at != self._at:  # 読む間に移った。
                    continue
                bottom = self._turn is not None and self._top >= self._last()
                self._turn, self._total, self._width = turn, turn.total if turn else 0, 0
                self._note = "" if turn else "まだ発言がありません"
                if turn:
                    self._at = turn.front, turn.message["id"]
                if turn and bottom and turn.message["status"] == "pending":  # 末尾を見ていたら、伸びた分を追う。
                    self._top = self._last()
            self.app.invalidate()
            busy = self._note or self._turn and self._turn.message["status"] == "pending"
            with suppress(TimeoutError):
                await asyncio.wait_for(self._moved.wait(), 1 if busy else None)

    def _size(self) -> tuple[int, int]:
        size = self.app.output.get_size()
        return size.columns - 1, max(1, size.rows - 4)

    def _last(self) -> int:
        """最も下まで送ったときの、先頭の行。"""
        width, rows = self._size()
        if self._width != width:
            self._lines = self._renderer.turn(self._turn, width) if self._turn else []
            self._width = width
        return max(0, len(self._lines) - rows)

    def _head(self) -> AnyFormattedText:
        width, _ = self._size()
        text = self._at[0]
        if self._turn is not None:
            message = self._turn.message
            text = f"{self._turn.front} #{message['id']}（全 {self._turn.total} 件）"
            if message["started_at"] and (message["finished_at"] or message["status"] == "pending"):
                text += f" · {span(message['started_at'], message['finished_at'])}"
        return ANSI("\n".join([*self._renderer.line(f"{text} {self._note}", width, "cyan"), self._renderer.rule(width)]))

    def _body(self) -> AnyFormattedText:
        self._top = max(0, min(self._top, self._last()))
        return ANSI("\n".join(self._lines[self._top:self._top + self._size()[1]]))

    def _foot(self) -> AnyFormattedText:
        width, rows = self._size()
        count = len(self._lines)
        place = f"{min(count, self._top + rows)}/{count} 行" + (f" · 会話に新着 {self._new} 件" if self._new else "")
        hints = fit((*_HINTS, place), min(width, BODY))
        return ANSI("\n".join([self._renderer.rule(width), *self._renderer.line(hints, width, "dim")]))

    def _step(self, by: int) -> None:
        """前後の発言に移る。会話の端では、交代の前後の会話に移る。"""
        if self._total is None:
            return
        front, number = self._at
        fronts, number = self._session.fronts, number + by
        if not 0 < number <= self._total:
            index = fronts.index(front) + by
            if not 0 <= index < len(fronts):
                return
            front, number = fronts[index], 1 if by > 0 else 0
        self._at, self._turn, self._total, self._top, self._width = (front, number), None, None, 0, 0
        self._note = "読んでいます"
        self._moved.set()

    def _keys(self) -> KeyBindings:
        keys = KeyBindings()

        def scroll(amount: int, *names: str, page: bool = False) -> None:
            def move(_: KeyPressEvent) -> None:
                self._top += amount * (max(1, self._size()[1] - 2) if page else 1)
            for name in names:
                keys.add(name)(move)

        scroll(-1, "up", "k")
        scroll(1, "down", "j", "enter")
        scroll(-1, "pageup", "b", page=True)
        scroll(1, "pagedown", "space", page=True)
        scroll(-10 ** 9, "home", "g")
        scroll(10 ** 9, "end", "G")
        for name, by in (("left", -1), ("right", 1)):
            keys.add(name)(lambda _, by=by: self._step(by))
        for name in ("q", "escape", "c-o", "c-c", "c-d", "<sigint>"):
            keys.add(name)(lambda _: self.close())
        return keys

    def arrive(self, count: int) -> None:
        """会話に表示が加わった。発言の数を読み直し、→ で進めるようにする。"""
        self._new += count
        self._moved.set()
        self.app.invalidate()

    def close(self) -> None:
        if self.app.is_running and not self.app.is_done:
            self.app.exit()
