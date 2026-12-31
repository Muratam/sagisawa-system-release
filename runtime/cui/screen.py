"""端末の表示と入力。確定した分は端末の履歴に流し、下の数行だけを描き直す。"""
import asyncio
import signal
import sys
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

from prompt_toolkit.application import Application, in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import ANSI, AnyFormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (
    BufferControl, ConditionalContainer, Dimension, FormattedTextControl, HSplit, Layout, VerticalAlign, VSplit, Window,
)
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.output.vt100 import Vt100_Output

from .client import Client
from .pager import RESIZE, Pager
from .render import BODY, Renderer, fit, typed
from .session import Block, Outcome, Session, span

_RULED = 12  # 端末がこれより低ければ、入力の上下の線を出さない。
_HINTS = ("Enter 送信", "Ctrl+J 改行", "Ctrl+D 終了", "Ctrl+O 詳細")


@contextmanager
def _drawable() -> Iterator[None]:
    """Windows の端末に、描画の制御文字を解釈させる。終わったら元に戻す。"""
    if sys.platform != "win32":
        yield
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    output, before = kernel.GetStdHandle(-11), wintypes.DWORD()  # STD_OUTPUT_HANDLE
    kernel.GetConsoleMode(output, ctypes.byref(before))
    kernel.SetConsoleMode(output, before.value | 0x5)  # PROCESSED_OUTPUT、VIRTUAL_TERMINAL_PROCESSING
    try:
        yield
    finally:
        kernel.SetConsoleMode(output, before)


class _Output(Vt100_Output):
    def erase_down(self) -> None:
        """行の削除で消す。画面全体を消すと、消す前の内容を履歴に残す端末がある（tmux など）。"""
        self.write_raw(f"\x1b[{self.get_size().rows}M")


class _Application(Application[None]):
    def __init__(self, layout: Layout, keys: KeyBindings, output: Vt100_Output, resized: Callable[[], None]) -> None:
        super().__init__(layout=layout, key_bindings=keys, output=output, color_depth=ColorDepth.from_env(), erase_when_done=True,
                         terminal_size_polling_interval=RESIZE)
        self._resized = resized

    def _on_resize(self) -> None:
        self._resized()
        self._redraw()


class Screen:
    def __init__(self, client: Client) -> None:
        self._renderer = Renderer()
        self._session = Session(client, self._show, self._update)
        self._shown = deque[Block](maxlen=200)  # 流した表示。大きさが変わったときに描き直す。
        self._held = list[Block]()  # まだ流していない表示
        self._pager: Pager | None = None
        self._note = ""  # 送信の結果など、次の操作まで出す知らせ
        self._sending: asyncio.Task[Outcome] | None = None  # 送るのは 1 つずつにし、順番を保つ。
        self._outbox = list[str]()  # 先頭が、そのとき送っている文
        self._seeded = False
        self._draft = ("", 0, list[str]())  # 途中の文の整形は重いため、変わったときだけ行う。
        # 入力の履歴は、ランタイムに残っている発言から作る。端末の側にはファイルを残さない。
        self._history = InMemoryHistory()
        self._input = Buffer(multiline=True, history=self._history)
        entry = Window(BufferControl(self._input), wrap_lines=True, dont_extend_height=True,
                       height=lambda: Dimension(min=1, max=max(1, self._size()[1] // 3)),
                       get_line_prefix=lambda line, wrap: [("ansicyan", "  " if line or wrap else "❯ ")])
        # 位置の問い合わせ（CPR）は、遅い接続で応答が入力に混ざるため使わない。
        output = _Output.from_pty(sys.stdout)
        output.enable_cpr = False
        def rule() -> ConditionalContainer:
            return ConditionalContainer(Window(FormattedTextControl(lambda: ANSI(self._renderer.rule(self._width()))), height=1),
                                        Condition(lambda: self._size()[1] >= _RULED))

        column = HSplit([
            ConditionalContainer(Window(FormattedTextControl(self._above), dont_extend_height=True),
                                 Condition(lambda: self._size()[1] > 4)),
            rule(), entry, rule(),
            Window(FormattedTextControl(self._below), height=Dimension(min=0, max=4), dont_extend_height=True),
        ], align=VerticalAlign.TOP, width=lambda: Dimension.exact(self._width()))
        self._app = _Application(Layout(VSplit([column, Window()]), focused_element=entry), self._keys(), output, self._repaint)

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        if sys.platform != "win32":
            for number in (signal.SIGTERM, signal.SIGHUP):
                loop.add_signal_handler(number, self._quit)
        following = list[asyncio.Task[None]]()

        def start() -> None:
            following.append(asyncio.create_task(self._session.run()))
            following[0].add_done_callback(lambda _: self._quit())  # 想定外の失敗。端末を戻してから伝える。

        try:
            await self._app.run_async(pre_run=start)
        finally:
            sending, unsent = self._sending, len(self._outbox) - 1
            for task in (*following, *([sending] if sending else [])):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        if sending is not None:
            print("最後の発言は、届いたか確かめていません。" + (f"続きの {unsent} 件は送っていません。" if unsent else ""))
        return 0

    def _quit(self) -> None:
        if self._pager is not None:
            self._pager.close()
        if self._app.is_running and not self._app.is_done:
            self._app.exit()

    def _size(self) -> tuple[int, int]:
        size = self._app.output.get_size()
        return size.columns, size.rows

    def _width(self) -> int:
        """下の部分の幅。右端の 1 桁は、折り返しを避けるために空ける。"""
        return max(1, min(self._size()[0] - 1, BODY))

    def _update(self) -> None:
        if not self._seeded and self._session.front:
            self._seeded = True
            for text in self._session.past:
                self._history.append_string(typed(text))
            self._input.reset(self._input.document)  # 入力中の文を残して、履歴を読み直させる。
        self._app.invalidate()

    def _show(self, blocks: list[Block]) -> None:
        self._held += blocks
        if self._pager is None:
            self._flush()
        else:  # 会話の画面に戻ってから流す。
            self._pager.arrive(len(blocks))

    def _flush(self) -> None:
        """描き直す部分を消し、確定した表示を流す。次の描画が、その下に描き直す。"""
        if self._held and self._app.is_running and not self._app.is_done:
            self._app.renderer.erase()
            self._print(self._renderer.flow(self._held, self._size()[0] - 1, self._shown[-1] if self._shown else None))
            self._shown.extend(self._held)
            self._held.clear()
            self._app.invalidate()

    async def _browse(self) -> None:
        """詳細の画面を開き、閉じるまで待つ。その間も会話は追い続ける。"""
        before = self._size()
        async with in_terminal():
            self._pager = Pager(self._session, self._renderer, self._app.output)
            try:
                await self._pager.run()
            finally:
                self._pager = None
                self._flush()
                if self._size() != before:
                    self._repaint()

    def _print(self, lines: list[str]) -> None:
        self._app.output.write_raw("".join(f"{line}\r\n" for line in lines))
        self._app.output.flush()

    def _repaint(self) -> None:
        """画面を消し、直近の会話を新しい幅で描く。

        幅を変えたときの行の折り返し方とカーソルの行は端末によって違い、描いた場所だけを消すことはできない。
        """
        width, rows = self._size()
        drawn = self._app.renderer.last_rendered_screen
        room = rows - 2 - (drawn.height if drawn else 0)
        lines = list[str]()
        above: Block | None
        for block, above in zip(reversed(self._shown), [*list(reversed(self._shown))[1:], None]):
            if len(lines) >= room:
                break
            lines[:0] = self._renderer.flow([block], width - 1, above)
        self._app.renderer.reset()
        self._app.output.write_raw(f"\x1b[0m\x1b[H\x1b[{rows}M")
        self._print(lines[-room:] if room > 0 else [])

    def _above(self) -> AnyFormattedText:
        """入力の上。途中の文の末尾、今の作業、待っている発言、答えを待つ質問を、高さに収まるだけ出す。"""
        rows, width = self._size()[1], self._width()
        live = self._session.live
        tail = list[str]()
        if live.since is not None:
            count = f" · ツール {live.tools} 件" if live.tools else ""
            tail += self._line(f"作業中 {span(live.since)}{count}{' · ' + live.tool if live.tool else ''}", "yellow", "○ ")
        for text in live.waiting[:2]:
            tail += self._line(f"待ち: {text}", "dim")
        if len(live.waiting) > 2:
            tail += self._line(f"待ち: ほか {len(live.waiting) - 2} 件", "dim")
        if self._outbox:
            tail += self._line(f"送信中: {' / '.join(self._outbox)}", "dim")
        for number, text in list(self._session.asks.items())[:2]:
            tail += self._line(f"答え待ち {number}: {text}", "yellow", "? ")
        # 画面の半分ほどに抑える。幅を狭めて行が増えたときに画面の外へ出た分は、消せずに履歴に残る。
        room = max(0, min(rows // 3, rows - rows // 3 - (5 if rows >= _RULED else 3) - len(tail)))
        if self._draft[:2] != (live.draft, width):  # 見えるのは末尾だけなので、長い文は後ろの分だけを整形する。
            lines = self._renderer.markdown(live.draft[-8000:], width, "○ ", "dim") if live.draft.strip() else []
            self._draft = live.draft, width, lines
        draft = self._draft[2][-room:] if room else []
        if draft:
            tail = ["", *draft, "", *tail] if room > 2 else tail
        elif room:
            tail = ["", *tail]
        return ANSI("\n".join(tail))  # 何もなければ空の 1 行

    def _line(self, text: str, style: str, first: str = "  ") -> list[str]:
        return self._renderer.line(text, self._width(), style, first)

    def _below(self) -> AnyFormattedText:
        session, width = self._session, self._width()
        name = f"{session.front} · {session.provider}" if session.front else "鷺沢システム"
        text = "送っています · Ctrl+C 待つのをやめる" if self._sending is not None else self._note or session.status
        if not text:
            return ANSI(self._line(f"{name} · {fit(_HINTS, width - len(name) - 5)}", "dim")[0])
        if self._note and self._size()[1] > 8:  # 送信の結果は、狭い端末でも最後まで見せる。
            return ANSI("\n".join(self._renderer.plain(f"{name} · {text}", width, "yellow", "  ")))
        return ANSI(self._line(f"{name} · {text}", "yellow")[0])

    def _keys(self) -> KeyBindings:
        keys = KeyBindings()
        keys.add("enter")(lambda _: self._submit())
        for newline in (("escape", "enter"), ("c-j",)):  # Alt+Enter を端末が使うときのために、Ctrl+J でも改行できる。
            keys.add(*newline)(lambda _: self._input.newline(copy_margin=False))
        keys.add(Keys.BracketedPaste)(lambda event: self._input.insert_text(typed(event.data)))
        for cancel in ("c-c", "<sigint>"):
            keys.add(cancel)(self._cancel)
        keys.add("c-d")(lambda _: self._quit())
        keys.add("c-o")(self._details)
        return keys

    def _details(self, event: KeyPressEvent) -> None:
        if self._pager is None and self._session.fronts:
            event.app.create_background_task(self._browse())

    def _submit(self) -> None:
        text = typed(self._input.text)
        if text.strip():
            self._note = ""
            self._outbox.append(text)
            self._input.reset(append_to_history=True)
            if self._sending is None:
                self._send()

    def _send(self) -> None:
        self._sending = asyncio.create_task(self._session.send(self._outbox[0]))
        self._sending.add_done_callback(self._settle)

    def _cancel(self, _: KeyPressEvent) -> None:
        """入力を取り消す。送信中なら、結果を待つのをやめる。"""
        if self._sending is not None:
            self._sending.cancel()
            return
        self._note = ""
        self._input.reset()

    def _settle(self, task: asyncio.Task[Outcome]) -> None:
        self._sending = None
        outcome = Outcome(None, "届いたか確かめていません。履歴を見てから送り直してください") if task.cancelled() else task.result()
        self._note = outcome.note
        if outcome.sent:
            del self._outbox[0]
            if self._outbox and self._app.is_running:
                self._send()
        else:  # 送るかどうかを選べるように、後に続く文と一緒に入力へ戻す。
            self._input.reset(Document("\n".join(filter(None, (*self._outbox, self._input.text)))))
            self._outbox.clear()
        self._update()


def chat(client: Client) -> int:
    with _drawable():
        return asyncio.run(Screen(client).run())
