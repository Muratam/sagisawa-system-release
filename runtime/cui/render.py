"""本文を、端末を操作できない文字列にしてから整形する。"""
import re
from collections.abc import Iterable
from datetime import datetime
from io import StringIO

import rich._wrap
from markdown_it import MarkdownIt
from markdown_it.token import Token
from pygments.token import Comment, Generic, String
from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.markdown import CodeBlock, Heading, HorizontalRule, ListItem, Markdown, Paragraph, TableElement
from rich.measure import Measurement
from rich.padding import Padding
from rich.rule import Rule
from rich.segment import Segment
from rich.style import Style
from rich.syntax import ANSISyntaxTheme, Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from .client import Json
from .session import Block, Turn, failed, failure, span

BODY = 88  # 文の幅の上限。全角で 43 字ほど
_TABLE = 120  # 表の幅の上限。コードは写し取りやすいように、端末の幅まで使う。
_CELL = 14  # 表の 1 列に使える幅がこれより狭ければ、表にせず 1 行ずつ項目を並べる。

# 太字は使わない。太字の色を別に決めている端末では、背景に紛れて読めなくなる。青・白・黒と明るい色も、背景によって
# 読めなくなるので避け、シアン（強調）・緑（コード、返答の印）・黄（知らせ）・赤（失敗）だけを使う。
_STYLES = {
    "markdown.strong": "cyan", "markdown.em": "underline", "markdown.code": "green", "markdown.block_quote": "none",
    "markdown.link": "none", "markdown.link_url": "underline", "markdown.item.number": "none",
    "markdown.table.border": "dim", "markdown.table.header": "cyan",
    **{f"markdown.h{level}": "cyan underline" for level in range(1, 7)},
}
_CODE = ANSISyntaxTheme({
    Comment: Style(dim=True), String: Style(color="green"),
    Generic.Inserted: Style(color="green"), Generic.Deleted: Style(color="red"),
})

_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
# 幅を持たないか、見た目の順を変える文字。端末によって幅が違い、行がずれる。異体字の指定も除く。
_HIDDEN = re.compile("[\xad\u061c\u200b\u200c\u200e\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb\U000e0000-\U000e0fff]")
_BREAK = re.compile("\r\n?")

# 既定の折り返しは空白だけで区切るため、日本語の行が途中で大きく空く。全角の文字の間でも区切り、
# 句読点と閉じ括弧を行頭に、開き括弧を行末に置かない。
_WIDE = "\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe6f\uff00-\uff60\uffe0-\uffe6\U00020000-\U0003fffd"
rich._wrap.re_word = re.compile(
    f"\\s*[（「『【〈《［｛〔]*(?:[{_WIDE}]|[^\\s{_WIDE}]+)[、。，．・：；！？ー）」』】〉》］｝〕]*\\s*")


def typed(text: str) -> str:
    """入力する文。改行とタブのほかの制御文字を除く。"""
    return _CONTROL.sub("", _BREAK.sub("\n", text))


def clean(text: str) -> str:
    """表示する文。"""
    return _HIDDEN.sub("", typed(text)).expandtabs(4)


_MARKUP = re.compile(r"\*\*|`|^(?:#+|[-*>])\s+")


def _gist(title: str, text: str) -> str:
    """通知の 1 行の要点。全文は詳細の画面で読める。"""
    line = next((line for line in text.splitlines() if line.strip()), "").strip()
    return f"{title}: {_MARKUP.sub('', line)}" if line else title


def fit(hints: tuple[str, ...], width: int) -> str:
    """操作の案内。幅が足りなければ、前から省く。"""
    while hints and cell_len(" · ".join(hints)) > width:
        hints = hints[1:]
    return " · ".join(hints)


def _narrow(options: ConsoleOptions) -> ConsoleOptions:
    return options.update(width=min(options.max_width, BODY - 2))


class _Code(CodeBlock):
    """枠も背景も付けず、写し取りやすくする。"""

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        yield Syntax(str(self.text).rstrip(), self.lexer_name, theme=_CODE, word_wrap=True,
                     background_color="default", padding=(0, 0, 0, 2))


class _Paragraph(Paragraph):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        self.text.justify = self.justify
        yield from console.render(self.text, _narrow(options))


class _Heading(Heading):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        self.text.justify = "left"
        yield from console.render(self.text, _narrow(options))


class _Rule(HorizontalRule):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        options = options.update(width=min(options.max_width, 24))
        for item in super().__rich_console__(console, options):
            assert isinstance(item, (Rule, Text))
            yield from console.render(item, options)


class _Item(ListItem):
    def render_number(self, console: Console, options: ConsoleOptions, number: int, last_number: int) -> RenderResult:
        """番号に点を付け、色がなくても本文の数字と見分けられるようにする。"""
        numeral = f" {number}. ".rjust(len(str(last_number)) + 3)
        lines = console.render_lines(self.elements, options.update(width=options.max_width - len(numeral)), style=self.style)
        for index, line in enumerate(lines):
            yield Segment(" " * len(numeral) if index else numeral)
            yield from line
            yield Segment.line()


class _Table(TableElement):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        options = options.update(width=min(options.max_width, _TABLE))
        table, = super().__rich_console__(console, options)
        assert isinstance(table, Table)
        names = [cell.content for cell in self.header.row.cells] if self.header and self.header.row else []
        natural = Measurement.get(console, options.update(width=10000), table).maximum
        if natural <= options.max_width or options.max_width >= _CELL * len(names):
            yield from console.render(table, options)
            return
        for row in self.body.rows if self.body else []:
            for index, (name, cell) in enumerate(zip(names, row.cells)):
                if cell.content:
                    label = Text.assemble((name.plain, "markdown.table.header"), ": ") if name else Text()
                    yield Padding(label + cell.content, (0, 0, 0, 2 if index else 0))
            yield Text()


class _Markdown(Markdown):
    elements = {**Markdown.elements, "fence": _Code, "code_block": _Code, "heading_open": _Heading, "hr": _Rule,
                "paragraph_open": _Paragraph, "table_open": _Table, "list_item_open": _Item}

    def __init__(self, text: str, *, plain: bool) -> None:
        # リンクは宛先を見せる。端末のリンク機能を使うと、文と違う宛先に気付けない。
        super().__init__("", hyperlinks=False)
        # 既定の読み方では、<番号> のような文が HTML として消える。
        self.parsed = MarkdownIt("commonmark", {"html": False}).enable(["strikethrough", "table"]).parse(text)
        for token in self.parsed:
            for child in token.children or []:
                if child.type == "softbreak":  # 書かれた改行を残す。
                    child.type = "hardbreak"
                elif child.type == "code_inline" and plain:
                    child.content = f"`{child.content}`"


def _trim(line: list[Segment]) -> list[Segment]:
    """右端までの空白を除く。端末の幅を変えたときの折り返しと、写し取った文に残さない。"""
    while line and not line[-1].text.strip():
        line.pop()
    return line


class Renderer:
    def __init__(self) -> None:
        # 色は端末の配色に任せ、背景は塗らない。
        self._console = Console(file=StringIO(), force_terminal=True, highlight=False, emoji=False)
        self._plain = self._console.no_color or self._console.color_system is None
        self._console.push_theme(Theme({**_STYLES, **({"markdown.strong": "underline"} if self._plain else {})}))

    def _lines(self, item: RenderableType, width: int, first: str = "", mark: str = "", style: str = "",
               rest: str = "") -> list[str]:
        """1 行ずつの、色の指定を含む文字列。first は最初の行の頭、rest は続きの行の頭に付け、rest がなければ同じ幅だけ下げる。"""
        console = self._console
        options = console.options.update(width=max(1, width - len(first)), height=None)
        lines = console.render_lines(item, options, style=console.get_style(style) if style else None, pad=False)
        result = list[str]()
        for index, line in enumerate(lines):
            head = (Segment(" " * len(first)) if index and not rest else
                    Segment(rest if index else first, console.get_style(mark) if mark else None))
            # 整形の途中で生じたものも含め、制御文字は最後にもう一度除く。
            safe = [Segment(clean(s.text), s.style) for s in _trim(list(line)) if not s.control]
            result.append(self._paint([head, *safe]))
        return result

    def _paint(self, line: Iterable[Segment]) -> str:
        console, plain = self._console, Style(bold=False)
        styles = ((s.text, (s.style or Style.null()) + plain) for s in line)
        return "".join((style.without_color if console.no_color else style).render(text, color_system=console._color_system)
                       for text, style in styles).rstrip()

    def markdown(self, text: str, width: int, first: str = "", mark: str = "") -> list[str]:
        lines = self._lines(_Markdown(clean(text).strip(), plain=self._plain), width, first, mark)
        return [line for index, line in enumerate(lines) if line or index and lines[index - 1]]  # 続く空行は 1 つにする。

    def plain(self, text: str, width: int, style: str = "", first: str = "", *, mark: str = "", rest: str = "") -> list[str]:
        return self._lines(Text(clean(text).strip("\n"), overflow="fold"), min(width, BODY), first, mark or style, style, rest)

    def line(self, text: str, width: int, style: str = "", first: str = "", rows: int = 1) -> list[str]:
        """rows 行に収まる分だけ。省いたら … を付ける。"""
        width = min(width, BODY)
        short = Text(" ".join(clean(text[:2000]).split()))
        # 折り返しで行の終わりに空く分を引いておく。
        short.truncate(max(1, (width - len(first)) * rows - (rows - 1) * 12), overflow="ellipsis")
        return self.plain(short.plain, width, style, first)[:rows]

    def rule(self, width: int) -> str:
        return self.plain("─" * min(width, BODY), width, "dim")[0]

    def flow(self, blocks: Iterable[Block], width: int, above: Block | None) -> list[str]:
        """続けて流す表示。above は、すぐ上にあるもの。短くまとめたものどうしの間は空けない。"""
        lines = list[str]()
        for block in blocks:
            folded = above and above.kind in ("notice", "work") and block.kind == "work"
            lines += [*([] if folded else [""]), *self._block(block, width)]
            above = block
        return lines

    def _block(self, block: Block, width: int) -> list[str]:
        text, note = block.text, self.plain(block.note, width, "dim", "  ") if block.note else []
        if block.kind == "user":
            return [*self.plain(text, width, first="❯ ", mark="cyan", rest="│ "), *note]
        if block.kind == "notice":
            bad = block.bad
            return self.line(f"#{block.number} {_gist(block.title, text)}", width, "red" if bad else "dim", "! " if bad else "▸ ",
                             rows=1 if width >= 60 else 2)
        if block.kind == "work":
            return self.plain(f"#{block.number} {text}", width, "dim", "▸ ")
        if block.kind == "answer":
            return [*note, *self.markdown(text or "（空の返答）", width, "● ", "green")]
        if block.kind == "text":
            return self.markdown(text, width, "○ ", "dim")
        first, style = {"error": ("! ", "red"), "ask": ("? ", "yellow")}.get(block.kind, ("── ", "yellow"))
        return self.plain(text, width, style, first)

    def turn(self, turn: Turn, width: int) -> list[str]:
        """発言 1 件の全文と、経過のすべて。受けた文は、書かれたとおりに出す。"""
        message, progress = turn.message, turn.progress
        own = message["source"] == "user" and not message["sender_id"]
        head = self.plain(turn.title, width, "dim", "▸ ") if turn.title else []
        lines = [*head, *self.plain(message["text"], width, first="❯ " if own else "  " if head else "▸ ", mark="cyan" if own else "dim")]
        if progress["steps"]:
            lines += ["", *self.plain(f"経過 {len(progress['steps']) + progress['omitted_count']} 件", width, "cyan underline")]
        for step in progress["steps"]:
            lines += self._step(step, width)
        if progress["omitted_count"]:
            lines += self.plain(f"ほか {progress['omitted_count']} 件は記録にありません", width, "dim", "  ")
        if message["status"] == "pending":
            return [*lines, "", *self.markdown(progress["draft"] or "（返答の途中）", width, "○ ", "dim")]
        if message["status"] != "completed":
            return [*lines, "", *self.plain(failure(message), width, "red", "! ")]
        return [*lines, "", *self.markdown(message["answer"] or "（空の返答）", width, "● ", "green")]

    def _step(self, step: Json, width: int) -> list[str]:
        at = f"{datetime.fromisoformat(step['at']).astimezone():%H:%M:%S}"
        if step["kind"] != "tool":
            name = {"text": "途中の文", "steer": "追加指示", "late": "遅れて届いた返答"}.get(step["kind"], step["kind"])
            state = "（届いたか不明）" if step["kind"] == "steer" and step["state"] != "done" else ""
            return ["", *self.plain(f"{at} {name}{state}", width, "dim", "○ "), *self.markdown(step["text"], width, "  "), ""]
        label = f"{at} {step['tool']}{': ' + step['text'] if step['text'] else ''}"
        if failed(step):
            label += "（失敗）" if step["returncode"] is None else f"（終了コード {step['returncode']}）"
        label += {"running": "（実行中）", "unknown": "（結果は不明）"}.get(step["state"], "")
        if step["ended_at"]:
            label += f" {span(step['at'], step['ended_at'])}"
        return self.plain(label, width, "red" if failed(step) else "", "! " if failed(step) else "- ")
