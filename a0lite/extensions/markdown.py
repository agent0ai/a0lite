"""Markdown: a reply of the model as rows for the terminal, in the colors of `core.ui.COLORS`.

Covers what replies are made of: headings, lists, tables, code, quotes, rules, and bold, italic,
code and links inside a line. Anything else stays as it was written.
"""

import re
from functools import lru_cache

from core import ui
from core.extensions import Call, after, before, extensible

from . import input as box

INLINE = re.compile(
    r"`([^`]+)`|\*\*(.+?)\*\*|__(.+?)__|(?<![\w*])[*_](?=\S)(.+?)(?<=\S)[*_](?!\w)|\[([^\]]+)\]\(([^)\s]+)\)"
)
HEADING = re.compile(r"#{1,6}\s+(.*)")
ITEM = re.compile(r"(\s*)([-*+]|\d+[.)])\s+(.*)")
RULE = re.compile(r"\s*([-*_])\s*(\1\s*){2,}$")
DIVIDER = re.compile(r"\s*\|?\s*:?-+[\s:|-]*$")  # the row under a table's head
NARROW = 12  # columns of a table's column at least, unless it needs fewer


def each(text: str, color: str, bold: bool = False) -> str:
    """Paint every word by itself, so a style survives the text being broken into rows at its spaces."""
    return " ".join(word and ui.paint(word, color, bold) for word in text.split(" "))


@extensible
def inline(text: str) -> str:
    """The styles inside a line: code in highlight, bold, italic, and a link as its text with the address muted."""

    def styled(found: re.Match) -> str:
        code, strong, strong_too, slanted, label, address = found.groups()
        if code:
            return each(code, "highlight")
        if strong or strong_too:
            return each(strong or strong_too, "primary", bold=True)
        if slanted:
            return each(slanted, "3")  # italic
        return f"{label} {each(f'({address})', 'muted')}"

    return INLINE.sub(styled, text)


def plain(text: str) -> str:
    return box.CODE.sub("", inline(text))


def wrapped(text: str, width: int, first: str = "", rest: str | None = None) -> list[str]:
    """One line as rows no wider than `width`, behind `first` on the first row and `rest` on the others."""
    rest, width = first if rest is None else rest, max(1, width - box.cells(first))
    spans = [(a, b) for a, b in box.rows(text, width) if a < b] or [(0, 0)]
    return [(rest if index else first) + text[a:b].rstrip() for index, (a, b) in enumerate(spans)]


def cells(line: str) -> list[str]:
    """Split a table row at unescaped pipes outside inline code."""
    line = line.strip().removeprefix("|")
    row, start = [], 0
    for found in re.finditer(r"`[^`]+`|\\[\\|]|\|", line):
        if found[0] == "|":
            row.append(line[start:found.start()])
            start = found.end()
    if start < len(line) or not row:
        row.append(line[start:])
    return [cell.strip().replace(r"\|", "|") for cell in row]


def table(lines: list[str], width: int) -> list[str]:
    """A table with its columns aligned, the cells broken into rows where it is wider than `width`.

    Columns give way down to NARROW; a table that still does not fit is written record by record,
    every cell beside the head of its column.
    """
    grid = [cells(line) for line in lines]
    head, count = [each(plain(cell), "highlight", bold=True) for cell in grid[0]], len(grid[0])
    body = [[inline(cell) for cell in (row + [""] * count)[:count]] for row in grid[2:]]
    widths = [max(1, *(box.cells(row[column]) for row in [head, *body])) for column in range(count)]
    while sum(widths) + 2 * (count - 1) > width and max(widths) > NARROW:  # the widest column gives way first
        widths[widths.index(max(widths))] -= 1
    out = []
    if sum(widths) + 2 * (count - 1) > width:
        labels = max(map(box.cells, head))
        for row in body:
            for label, cell in zip(head, row):
                label += " " * (labels - box.cells(label) + 2)
                out += wrapped(cell, width, label, " " * (labels + 2))
            out.append(ui.paint("─" * min(width, 40), "rule"))
        return out[:-1]
    strong, thin = (ui.paint("  ".join(line * size for size in widths), "rule") for line in "━─")
    tall = False
    for row in [head, *body]:
        columns = [wrapped(cell, size) for cell, size in zip(row, widths)]
        tall = tall or max(map(len, columns)) > 1
        for index in range(max(map(len, columns))):
            texts = [column[index] if index < len(column) else "" for column in columns]
            out.append("  ".join(text + " " * (size - box.cells(text)) for text, size in zip(texts, widths)).rstrip())
        out.append(strong if row is head else thin)
    return [row for row in out[:-1] if tall or row is not thin]  # thin lines only between rows of several lines


@extensible
@lru_cache(maxsize=64)
def render(text: str, width: int) -> tuple[str, ...]:
    """Markdown as rows no wider than `width`."""
    out, lines, at, block = [], text.split("\n"), 0, False
    gutter = ui.paint("│ ", "muted")
    bar = ui.paint(" ", "bar") + " "  # a filled cell in place of a character: what is copied is the code alone
    while at < len(lines):
        line, at = lines[at], at + 1
        code = line.lstrip().startswith("```")
        grid = line.lstrip().startswith("|") and at < len(lines) and DIVIDER.match(lines[at])
        if block and line.strip() or (code or grid) and out and out[-1]:  # a block is set apart, by one empty row
            out.append("")
        block = bool(code or grid)
        if code:  # code stays as written, beside a bar
            while at < len(lines) and not lines[at].lstrip().startswith("```"):
                out += wrapped(lines[at], width, bar)
                at += 1
            at += 1
        elif grid:
            end = next((n for n in range(at, len(lines)) if not lines[n].lstrip().startswith("|")), len(lines))
            out += table(lines[at - 1 : end], width)
            at = end
        elif found := HEADING.match(line):
            out += wrapped(each(plain(found[1]), "highlight", bold=True), width)
        elif RULE.match(line):
            out.append(ui.paint("─" * min(width, 40), "muted"))
        elif line.startswith(">"):
            out += wrapped(inline(line[1:].strip()), width, gutter)
        elif found := ITEM.match(line):
            mark = "•" if found[2] in "-*+" else found[2]
            first = found[1] + ui.paint(mark, "highlight") + " "
            out += wrapped(inline(found[3]), width, first, " " * box.cells(first))
        else:
            out += wrapped(inline(line), width)
    return tuple(out)


@after("core.ui.clear")
def cleared(call: Call) -> None:
    """What is drawn again is rendered again, in the colors as they are then."""
    render.__wrapped__.cache_clear()


@before("extensions.input.layout")
def laid(call: Call) -> None:
    """Output written with the mark `md` is laid out as markdown."""
    if call.args[2:] == ("md",):
        call.result = [*render(*call.args[:2])]
