"""Interactive input box, standard library only. Takes over core.ui.read on a terminal.

Every row written holds only the text itself; the background comes from erase-to-end-of-line.
A terminal re-wraps only rows wider than a narrowed window, and the width of every row drawn is
remembered, so the box can be found again, erased and redrawn after a resize (see `erase`). Terminals
that count an erased cell with a background as text re-wrap every row of the band: there the box is
lost until the window rests and all is drawn again (see `resized`).
"""

import asyncio
import codecs
import os
import re
import signal
import sys
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable

from core import commands, kernel, ui
from core.extensions import Call, after, before, extensible

history: list[str] = []  # submitted inputs of this session
boxes: list["Box"] = []  # the open boxes; the last one is on screen and has the keyboard
line = ""  # output that has not reached its line break yet, drawn above the box
handlers: dict[str, list[Callable]] = {}  # by key name, what `on` registered
live: list[str] = []  # rows that may still change, drawn above the box until their owner writes them as output
stale = 0  # rows on screen, from the cursor down, that hold an old drawing: `draw` writes over them and clears the rest
typed: ContextVar[str] = ContextVar("typed", default="")  # the command the box took, until it is echoed: kept by task, so only what it writes itself echoes it
spaced = True  # whether the output ends with an empty line, so the next thing needs none before it
restore: Callable[[], None] | None = None  # give the keyboard back at exit
window: os.terminal_size | None = None  # last settled size while the keyboard is taken
settling: asyncio.TimerHandle | None = None  # the wait for a window that changes size to rest
pending, decode = "", codecs.getincrementaldecoder("utf-8")("ignore").decode  # keyboard input not yet complete

STYLE = {  # SGR codes, a color as its role in `ui.COLORS`, looked up when something is painted
    "band": "{userbg};{primary}",
    "selection": "7;{highlight}",  # reversed: a cell filled with the highlight, for the cursor too
    "pick": "1;{highlight}",
    "hint": "{muted}",
    "label": "{highlight}",
    "question": "{primary}",
    "track": "{muted}",  # a list's scrollbar, and the part of it that stands for what is in view
    "thumb": "{highlight}",
}
RESET, CLEAR_RIGHT, CLEAR_DOWN = "\x1b[0m", "\x1b[K", "\x1b[J"
ENTER = "\x1b[?2004h\x1b[>4;1m\x1b[?25l"  # paste as one piece, report Shift+Enter, hide the real cursor
LEAVE = "\x1b[?2004l\x1b[>4;0m\x1b[?25h"
MENU_ROWS = 20  # at most; a low terminal shows fewer
SETTLE = 0.1  # seconds a window keeps its size before it counts as resized: a drag is one resize

# What terminals send, by key name. A "shift+" key moves like the key without it and extends the selection.
KEYS = {
    "\r": "enter",
    "\n": "newline",  # Ctrl+J
    "\x1b\r": "newline",  # Alt+Enter
    "\x1b[27;2;13~": "newline",  # Shift+Enter, modifyOtherKeys
    "\x1b[13;2u": "newline",  # Shift+Enter, kitty
    "\t": "tab",
    "\x1b": "escape",
    "\x03": "cancel",  # Ctrl+C
    "\x04": "cancel",  # Ctrl+D
    "\x1a": "undo",  # Ctrl+Z
    "\x19": "redo",  # Ctrl+Y
    "\x1b[27;6;90~": "redo",  # Ctrl+Shift+Z, modifyOtherKeys
    "\x1b[27;6;122~": "redo",
    "\x1b[122;6u": "redo",  # Ctrl+Shift+Z, kitty
    "\x7f": "backspace",
    "\x1b[3~": "delete",
    "\x08": "ctrl+backspace",
    "\x1b\x7f": "ctrl+backspace",  # Alt+Backspace
    "\x1b[27;5;127~": "ctrl+backspace",
    "\x1b[27;5;8~": "ctrl+backspace",
    "\x1b[127;5u": "ctrl+backspace",
    "\x1b[3;5~": "ctrl+delete",
    "\x0b": "ctrl+k",
    "\x1b[1~": "home",
    "\x1b[4~": "end",
}
for code, name in {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}.items():
    for modifier, prefix in {"": "", "1;2": "shift+", "1;5": "ctrl+", "1;6": "shift+ctrl+"}.items():
        KEYS[f"\x1b[{modifier}{code}"] = prefix + name

CODE = re.compile(r"\x1b\[[\d;]*m")  # a color or style code, which takes no room
PIECE = re.compile(CODE.pattern + "|.")  # what a row may be broken between

# One piece of input: a whole paste, an escape sequence, or a single character
TOKEN = re.compile(r"\x1b\[200~(.*?)\x1b\[201~|\x1b\[[\d;]*[@-~]|\x1bO.|\x1b.|.", re.S)
Snapshot = tuple[str, int, int | None]  # text, cursor, selection anchor


@dataclass
class Box:
    """The state of one prompt: the session's input box, or a dialog with a label, choices or a secret."""

    text: str = ""
    label: str = ""  # a dialog's question, shown above the text
    choices: list[tuple[str, str]] | None = None  # (text, description) entries to pick one from
    note: str = ""  # shown where the menu goes while it has no entries, such as "Loading..."
    secret: bool = False  # show dots in place of the text
    keys_only: bool = False  # a dialog that takes keys, not text: its label alone, plain, under an empty line
    on_key: Callable[["Box", str], bool] | None = None  # gets every key and typed text first; True when it took it
    history: list[str] = field(default_factory=list)  # earlier inputs to step through
    cursor: int = 0
    anchor: int | None = None  # where the selection started
    pick: int | None = None  # highlighted menu entry
    past: int | None = None  # history entry being shown
    draft: tuple[str, list[Snapshot], list[Snapshot]] | None = None  # text and edits before browsing history
    undo: list[Snapshot] = field(default_factory=list)
    redo: list[Snapshot] = field(default_factory=list)
    typing: bool = False  # the next character continues this word
    done: bool = False
    result: str | None = None
    width: int = 80  # of the text area, set on every draw
    top: int = 0  # first visible row when the text is taller than the terminal
    first: int = 0  # first visible menu entry
    drawn: list[int] = field(default_factory=list)  # columns used by each row of the box on screen
    finished: asyncio.Future | None = None  # resolved with the result for whoever waits for the box
    _extras: dict = field(default_factory=dict)  # free space for extensions

    def selection(self) -> tuple[int, int]:
        anchor = self.cursor if self.anchor is None else self.anchor
        return min(anchor, self.cursor), max(anchor, self.cursor)

    def picked(self) -> int | None:
        """The highlighted menu entry; among choices there always is one."""
        return self.pick if self.choices is None else self.pick or 0

    def edit(self, start: int, end: int, new: str = "", *, typing: bool = False) -> None:
        """Replace a stretch of the text and leave the cursor behind it."""
        text = self.text[:start] + new + self.text[end:]
        if not self.secret and text != self.text:
            if not (typing and self.typing):
                self.undo.append((self.text, self.cursor, self.anchor))
                del self.undo[:-100]
            self.redo.clear()
        self.typing = typing and not new.isspace()
        self.text = text
        self.cursor, self.anchor, self.pick = start + len(new), None, None

    def reset(self, text: str = "") -> None:
        """Forget edits and history position on submission, including a queued message."""
        self.text, self.cursor, self.typing = text, len(text), False
        self.anchor = self.pick = self.past = self.draft = None
        self.undo.clear()
        self.redo.clear()


def on_terminal() -> bool:
    """Whether input and output are a terminal: a session has its box then, a one-shot command its dialogs."""
    return sys.stdin.isatty() and ui.terminal.isatty()


@extensible
def asking() -> bool:
    """Whether a dialog can be opened now. A command that cannot ask takes arguments, or only reports."""
    return on_terminal()


def cells(text: str) -> int:
    """Terminal columns the text takes."""
    return sum(
        -1 if char == "\b" else 0 if unicodedata.category(char) in ("Mn", "Me", "Cf") else 1 + (unicodedata.east_asian_width(char) in "WF")
        for char in CODE.sub("", text)
    )


@extensible
@lru_cache(maxsize=4096)
def wrap(line: str, width: int) -> list[int]:
    """Columns where the rendered rows of one text line start: after a space, or inside a word too long to fit."""
    starts, used, word = [0], 0, 0
    for piece in PIECE.finditer(line):
        column, size = piece.start(), cells(piece[0])
        if used + size > width:
            starts.append(word if word > starts[-1] else column)
            used = cells(line[starts[-1] : column])
        used += size
        if piece[0] == " ":
            word = piece.end()
    return starts + [len(line)] * (used == width)  # a full last row gets an empty one for the cursor


def rows(text: str, width: int) -> list[tuple[int, int]]:
    """Every rendered row as (start, end) positions in the text."""
    table, offset = [], 0
    for line in text.split("\n"):
        starts = [offset + start for start in wrap(line, width)]
        table += zip(starts, [*starts[1:], offset + len(line)])
        offset += len(line) + 1
    return table


def cut(line: str, width: int) -> str:
    """A line in `width` columns: what is before `ui.CUT` ends in `…` where it has no room, what is behind it is kept."""
    head, _, tail = line.partition(ui.CUT)
    room, used, kept = width - cells(tail), 0, ""
    if cells(head) <= room:
        return head + tail
    for piece in PIECE.finditer(head):
        if (used := used + cells(piece[0])) >= room:
            break
        kept += piece[0]
    return f"{kept}…{RESET}{tail}"


@extensible
def layout(text: str, width: int, mark: str = "") -> list[str]:
    """Output as rows no wider than `width`: every line wrapped at spaces, or cut where it holds `ui.CUT`.

    Text written with a mark is laid out by whoever owns the mark, in a `@before`; with a mark nobody owns it is laid out as this.
    """
    out = []
    for full in text.split("\n"):
        out += [cut(full, width)] if ui.CUT in full else [full[a:b] for a, b in rows(full, width) if a < b or not a]  # not the empty row kept for a cursor
    return out


def row_of(table: list[tuple[int, int]], position: int) -> int:
    return max(i for i, (start, _) in enumerate(table) if start <= position)


@extensible
def completions(box: Box) -> list[tuple[str, str]]:
    """Menu entries as (text, description): the choices holding every typed word, commands for a `/prefix`,
    or behind a command and a space its options for the word that is typed."""
    text = box.text
    if box.choices is not None:
        words = text.lower().split()
        return [entry for entry in box.choices if all(word in " ".join(entry).lower() for word in words)]
    if not text.startswith("/") or "\n" in text:
        return []
    if box.past is not None and text == box.history[box.past]:
        return []
    name, space, word = text[1:].partition(" ")
    if space:
        options = cmd.options if (cmd := commands.find(name)) else {}
        return [(option, about) for option, about in options.items() if option.startswith(word)]
    found = []
    for cmd in commands.list_commands().values():
        if name := next((n for n in (cmd.name, *cmd.aliases) if n.startswith(text[1:])), None):
            found.append(("/" + name, cmd.description))
    return found


def word_start(box: Box) -> int:
    match = re.search(r"\S+\s*$", box.text[: box.cursor])
    return match.start() if match else 0


def word_end(box: Box) -> int:
    match = re.match(r"\s*\S+", box.text[box.cursor :])
    return box.cursor + match.end() if match else len(box.text)


def recall(box: Box, step: int) -> None:
    """Show the previous (-1) or next (1) history entry; past the newest comes the draft again."""
    now = len(box.history) if box.past is None else box.past
    if not 0 <= now + step <= len(box.history):
        return
    if box.draft is None:
        box.draft = box.text, box.undo, box.redo
    box.past = now + step
    if box.past == len(box.history):
        box.text, box.undo, box.redo = box.draft
        box.past = box.draft = None
    else:
        box.text, box.undo, box.redo = box.history[box.past], [], []
    box.cursor = 0 if step < 0 else len(box.text)


def vertical(box: Box, step: int) -> int:
    """The position one rendered row up (-1) or down (1), in the same column.

    On the first or last row it is the first or last character, and from there history.
    """
    table = rows(box.text, box.width)
    here = row_of(table, box.cursor)
    if not 0 <= here + step < len(table):
        edge = 0 if step < 0 else len(box.text)
        if box.cursor == edge and box.anchor is None:
            recall(box, step)
            return box.cursor
        return edge
    column = cells(box.text[table[here][0] : box.cursor])
    start, end = table[here + step]
    if end < len(box.text) and box.text[end] != "\n":
        end -= 1  # the row continues: its last position belongs to the next row
    position = start
    while position < end and cells(box.text[start : position + 1]) <= column:
        position += 1
    return position


MOVES = {  # key -> new cursor position
    "left": lambda box: box.cursor - 1,
    "right": lambda box: box.cursor + 1,
    "home": lambda box: box.text.rfind("\n", 0, box.cursor) + 1,
    "end": lambda box: len(box.text) if (found := box.text.find("\n", box.cursor)) < 0 else found,
    "ctrl+left": word_start,
    "ctrl+right": word_end,
    "up": lambda box: vertical(box, -1),
    "down": lambda box: vertical(box, 1),
    "ctrl+up": lambda box: 0,
    "ctrl+down": lambda box: len(box.text),
}

DELETES = {  # key -> the stretch it removes when nothing is selected
    "backspace": lambda box: (box.cursor - 1, box.cursor),
    "delete": lambda box: (box.cursor, box.cursor + 1),
    "ctrl+backspace": lambda box: (word_start(box), box.cursor),
    "ctrl+delete": lambda box: (box.cursor, word_end(box)),
    "ctrl+k": lambda box: (box.cursor, max(box.cursor + 1, MOVES["end"](box))),
}


@extensible
def insert(box: Box, text: str, *, paste: bool = False) -> None:
    """Type or paste text at the cursor, replacing the selection."""
    if box.on_key and box.on_key(box, text):
        return
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    text = "".join(char for char in text if char == "\n" or char.isprintable())
    box.edit(*box.selection(), text, typing=not paste and len(text) == 1 and text != "\n")


def on(key: str) -> Callable:
    """Register a handler of a key, named as in KEYS: `@on("f6")` over a function that gets the box and
    the key and returns True when it took the key. The handler registered last is asked first; a key nobody took
    is applied as `press` knows it."""

    def register(handler: Callable[[Box, str], bool | None]) -> Callable:
        handlers.setdefault(key, []).insert(0, handler)
        return handler

    return register


@extensible
def press(box: Box, key: str) -> None:
    """Apply one key, named as in KEYS: the box's own `on_key` first, then the handlers of the key, then what follows."""
    box.typing = False
    if box.on_key and box.on_key(box, key) or any(handler(box, key) for handler in handlers.get(key, ())):
        return
    menu, pick = completions(box), box.picked()
    start = 0 if box.choices is not None else box.text.rfind(" ") + 1  # an entry takes the place of the word it was listed for
    move = key.removeprefix("shift+")
    if menu and key in ("up", "down"):
        step = 1 if key == "down" else -1
        box.pick = ((step > 0) - 1 if pick is None else pick + step) % len(menu)
    elif key in ("undo", "redo"):
        take, keep = (box.undo, box.redo) if key == "undo" else (box.redo, box.undo)
        if take:
            keep.append((box.text, box.cursor, box.anchor))
            box.text, box.cursor, box.anchor = take.pop()
            box.pick = None
    elif move in MOVES:
        box.anchor = None if key == move else box.cursor if box.anchor is None else box.anchor
        box.cursor = min(max(MOVES[move](box), 0), len(box.text))
    elif key in DELETES:
        start, end = box.selection() if box.anchor is not None else DELETES[key](box)
        box.edit(max(start, 0), end)
    elif key == "newline":
        insert(box, "\n")
    elif key == "tab" and menu:
        box.edit(start, len(box.text), menu[pick or 0][0])
    elif key == "enter" and (box.text.strip() or box.label if box.choices is None else menu):
        box.result = box.text if pick is None else box.text[:start] + menu[pick][0]
        box.reset(box.result)
        box.done = True


@on("escape")
def leave(box: Box, key: str) -> bool:
    """Escape leaves a dialog."""
    box.done = box.done or bool(box.label)
    return box.done


@on("cancel")
def clear(box: Box, key: str) -> bool:
    """Ctrl+C and Ctrl+D clear a draft first, and end the session when the box is empty."""
    box.done = not box.text
    box.edit(0, len(box.text))
    return True


def style(name: str) -> str:
    """The SGR codes of a style, in the colors as they are now."""
    return STYLE[name].format_map(ui.COLORS)


def paint(name: str, text: str) -> str:
    return f"\x1b[{style(name)}m{text}"


def erase(box: Box) -> str:
    """Codes that move to the top of the box as it sits on screen now. Its rows stay, as `stale`: cleared first, the box would flash.

    The cursor rests in the first column of the last row. A terminal that re-wraps lines turns a row
    wider than a narrowed window into several, so each row above counts for as many as it became.
    Such rows are cleared: written over, they would stay joined.
    """
    global stale
    columns = os.get_terminal_size().columns
    up = sum(max(1, -(-used // columns)) for used in box.drawn[:-1])
    wrapped = any(used > columns for used in box.drawn)
    stale = 0 if wrapped else max(stale, up + 1)
    return "\r" + (f"\x1b[{up}A" if up else "") + CLEAR_DOWN * wrapped


@extensible
def listing(box: Box, columns: int, height: int) -> list[tuple[int, str]]:
    """The menu as rows of (columns used, text), no more than `height` of them.

    The highlighted entry shows its description in full where there is room to read it, on rows of its own, at most
    half of the height. The entries furthest from it give up their rows; what the list scrolled to stays.
    """
    menu, pick = completions(box), box.picked()
    at, first = pick or 0, box.first
    if not first - 1 <= at <= first + height:  # a jump, as to the entry a dialog opens on, lands in the middle
        first = min(at - height // 2, len(menu) - height)
    first = box.first = max(0, min(max(first, at - height + 1), at))  # keep the highlight in view
    names = max((cells(text) for text, _ in menu), default=0)
    room = max(1, columns - 5 - names)  # for a description: behind a space, the name and two more, a space ahead of the scrollbar
    full = [menu[at][1][a:b] for a, b in rows(menu[at][1], room) if a < b][: 1 + height // 2] if menu and pick is not None and room >= 20 else []
    last = min(first + height, len(menu))
    over = max(0, last - first + len(full) - 1 - height)  # rows too many: entries below the highlight go first, then those above
    last -= (below := min(over, last - 1 - at))
    first += over - below
    lines = []
    for index, (text, description) in enumerate(menu[first:last], first):
        entry = f" {text}{' ' * (names - cells(text))}  "
        for part in full if index == pick and full else [cut(description, room)]:
            lines.append((cells(entry + part), paint("pick", entry + part) if index == pick else entry + paint("hint", part)))
            entry = " " * cells(entry)
    if len(menu) > height:  # more than fits: a scrollbar in the last column
        size = max(1, len(lines) * height // len(menu))
        top = (len(lines) - size) * box.first // (len(menu) - height)
        bar = [paint("thumb", "┃") if top <= row < top + size else paint("track", "│") for row in range(len(lines))]
        lines = [(columns, f"{text}{RESET}{' ' * (columns - 1 - used)}{mark}") for (used, text), mark in zip(lines, bar)]
    return lines


@extensible
def draw(box: Box, final: bool = False) -> None:
    """Write the box over the one on screen; `final` is what stays in the scrollback."""
    global stale
    before = erase(box)
    size = os.get_terminal_size()
    box.width = max(1, size.columns - 2)  # one column of padding on each side
    table = rows(box.text, box.width)
    while final and len(table) > 1 and not box.text[slice(*table[-1])].strip():
        table.pop()  # what stays ends with its text: no row of trailing space, none kept for a cursor
    at = row_of(table, box.cursor)
    height = len(table) if final else max(1, size.lines - 2)
    box.top = 0 if final else min(max(box.top, at - height + 1), at)  # keep the cursor row in view
    low, high = box.selection()
    alone = bool(box.label) and (boxes == [box] or box.keys_only)  # a dialog outside the session: a plain question, not an input box
    band = "" if alone else paint("band", "")
    labels = [" " + row[a:b] for row in box.label.split("\n") for a, b in rows(row, box.width)] or [""]
    lines = [(cells(row), band + paint("question" if alone else "label", row)) for row in labels]  # (columns used, text) per row; first the padding row
    if not final:  # above the box: unfinished output, an empty line unless the output ends with one, the notes, the rows of `above`
        waiting = [(1 + cells(line[a:b]), " " + line[a:b] + RESET) for a, b in rows(line, box.width)] if line else []
        fit = lambda found: [cut(row, box.width) for row in found]  # a row around the box ends in `…` where it has no room
        state = [] if box.keys_only else [(1 + cells(row), " " + row) for row in fit(above(box))]
        changing = [(1 + cells(row), " " + row) for row in fit(live)]
        noted = [] if box.keys_only else [(1 + cells(row), " " + paint("hint", row)) for row in fit(notes())]
        lines = waiting + changing + [(0, "")] * bool(line or live or not spaced or alone) + noted + [(0, "")] * bool(noted) + state + lines
    for row, (start, end) in enumerate([] if box.keys_only else table[box.top : box.top + height], box.top):
        body = "•" * (end - start) if box.secret else box.text[start:end]
        a, b = min(max(low, start), end) - start, min(max(high, start), end) - start  # the selected part
        if low == high and row == at and not final:  # the cursor is drawn: the real one stays parked
            a, b, body = box.cursor - start, box.cursor - start + 1, body + " " * (box.cursor == end)
        marked = paint("selection", body[a:b]) + f"\x1b[27;{ui.COLORS['primary']}m" if a < b else ""
        lines.append((1 + cells(body), band + " " + body[:a] + marked + body[b:]))
    lines += [] if box.keys_only else [(0, band)]
    if not final:
        menu = completions(box)
        lines += listing(box, size.columns, max(1, min(MENU_ROWS, size.lines - 10)))
        if box.note and not menu:
            lines.append((1 + cells(box.note), " " + paint("hint", box.note)))
        elif not menu and (keys := cut("  ".join(hints(box)), box.width)):
            split = (hint.partition(" ") for hint in keys.split("  "))  # the key, then what it does
            lines.append((1 + cells(keys), " " + "  ".join(key + paint("hint", f" {text}\x1b[22m") for key, _, text in split)))
    clear = lambda used: CLEAR_RIGHT * (used < size.columns)  # a full row has nothing beside it, and its last cell would go
    lines = [(used, f"{line}{clear(used)}{RESET}") for used, line in lines]  # every row clears what an older drawing left beside it
    below = "\x1b[B\x1b[J\x1b[A" * (stale > len(lines))  # what is left of a taller drawing
    after = f"\r\n{CLEAR_DOWN}\r\n" if final else "\r" + below  # an empty line sets the finished box apart from what follows
    stale = 0
    ui.terminal.write(before + "\r\n".join(line for _, line in lines) + after)
    ui.terminal.flush()
    box.drawn = [] if final else [used for used, _ in lines]


def hide(clear: bool = False) -> None:
    """Go to the top of the box on screen, for output and the next `draw` to write over it; `clear` when no box follows."""
    global stale
    if boxes:
        ui.terminal.write(erase(boxes[-1]))
        boxes[-1].drawn = []
    if clear:
        ui.terminal.write(CLEAR_DOWN)
        stale = 0


@extensible
def show(text: str) -> None:
    """Write output above the open box, wrapped at spaces with one column of padding on each side.

    Text that has not reached its line break yet waits in `line` and is drawn with the box.
    """
    global line, spaced, stale
    if command := typed.get():
        trace(command)
    width = max(1, os.get_terminal_size().columns - 2)
    if (found := ui.MARK.match(text)) and found[1]:  # written with a mark: laid out whole
        laid = layout(text[found.end() :].removesuffix("\n"), width, found[1])
    else:
        *whole, line = (line + text).split("\n")
        laid = layout("\n".join(whole), width, "") if whole else []
    hide()
    out = [f" {row}".rstrip(" ") for row in laid]
    ui.terminal.write("".join(row + CLEAR_RIGHT + "\r\n" for row in out))
    stale = max(0, stale - len(out))
    spaced = laid[-1] == "" if laid else spaced
    draw(boxes[-1]) if boxes else ui.terminal.flush()


@extensible
def echo(text: str) -> None:
    """Leave an input in the scrollback as a finished box, above the open box."""
    global spaced
    typed.set("")  # whoever echoes an input while a command runs has said what there is to say
    if line:
        show("\n")
    hide()
    ui.terminal.write((CLEAR_RIGHT + "\r\n") * (not spaced))  # an empty line between output and the input
    draw(Box(text), final=True)
    spaced = True
    if boxes:
        draw(boxes[-1])


@extensible
def trace(command: str) -> None:
    """A command entered in the box shows something for the first time: its call is echoed above that."""
    echo(command)


class Screen:
    """Stands in for sys.stdout and sys.stderr during a session, so all that is printed goes through `show`."""

    def write(self, text: str) -> int:
        show(text)
        return len(text)

    def __getattr__(self, name: str):
        return getattr(ui.terminal, name)


def on_input(data: bytes) -> None:
    """Keys go to the box on top. Without one that takes them, Ctrl+C interrupts what is running."""
    global pending
    pending += decode(data)
    if "\x1b[200~" in pending and "\x1b[201~" not in pending:
        return  # a paste still arriving
    keys, pending = pending, ""
    box = boxes[-1] if boxes else None
    if box is None or box.done:  # a submitted box waits untouched to be collected
        if "\x03" in keys or not data:
            signal.raise_signal(signal.SIGINT)
        return
    for token in TOKEN.finditer(keys):
        if token[0] in KEYS:
            press(box, KEYS[token[0]])
        elif token[1] or not token[0].startswith("\x1b"):
            insert(box, token[1] or token[0], paste=bool(token[1]))
    box.done = box.done or not data
    if not box.done:
        draw(box)
    elif box.finished and not box.finished.done():
        box.finished.set_result(box.result)
    elif box.result is None:  # left while its last input is still being handled
        signal.raise_signal(signal.SIGINT)


@extensible
def keyboard() -> Callable[[], None]:
    """Feed keys to on_input and size changes to resizing. Return how to release the keyboard."""
    import termios
    import tty

    fd, loop = sys.stdin.fileno(), asyncio.get_running_loop()
    saved = termios.tcgetattr(fd)
    mode = saved.copy()
    tty.cfmakeraw(mode)
    mode[1] |= termios.OPOST  # output keeps turning line breaks into new lines
    loop.add_reader(fd, lambda: on_input(os.read(fd, 65536)))
    loop.add_signal_handler(signal.SIGWINCH, resizing)
    termios.tcsetattr(fd, termios.TCSANOW, mode)
    return lambda: termios.tcsetattr(fd, termios.TCSADRAIN, saved)


@extensible
def open_box(box: Box) -> None:
    """Put a box on top of the others. The first one takes the keyboard, until `close` at exit."""
    global restore, window
    if restore is None:
        window = os.get_terminal_size()
        restore = keyboard()
        ui.terminal.reconfigure(line_buffering=False)  # an update reaches the screen whole, on flush, or the box flashes
        ui.terminal.write(ENTER)
    hide()
    boxes.append(box)
    draw(box)


@extensible
def close_box(box: Box) -> None:
    hide(clear=len(boxes) == 1)
    boxes.remove(box)
    draw(boxes[-1]) if boxes else ui.terminal.flush()


@before("extensions.commands.shutdown")
def close(call: Call | None = None) -> None:
    """Give the terminal back as it was."""
    global restore
    if restore is not None:
        hide(clear=True)
        ui.terminal.write(LEAVE)
        ui.terminal.reconfigure(line_buffering=True)
        restore()
        restore = None


@extensible
async def run(box: Box) -> str | None:
    """Show a box on top of any other until it is submitted or left, then take it away; the submitted text, or None."""
    box.finished = asyncio.get_running_loop().create_future()
    open_box(box)
    try:
        return await box.finished
    finally:
        close_box(box)


@extensible
def above(box: Box) -> list[str]:
    """Rows drawn right above the box, each styled by whoever adds it and cut where it is wider than `box.width`: here none."""
    return []


@extensible
def notes() -> list[str]:
    """Rows drawn in the hint style over those of `above`, such as messages that wait to be sent. Extensions add theirs to the result."""
    return []


@extensible
def hints(box: Box) -> list[str]:
    """What the keys do now, in a row under the session's box while no menu is there: each a key, a space and a text. Extensions change the result."""
    if box.label or box.choices is not None:
        return []
    keys = ["↵ Send", "⇧↵ Line"] if box.text else ["/ Commands"]
    if not box.text and box.history and box.past != 0:
        keys.append("↑ Previous")
    if box.undo:
        keys.append("^Z Undo")
    if box.redo:
        keys.append("^Y Redo")
    return keys


def resizing() -> None:
    """The window changes size: wait for it to keep one size for SETTLE seconds."""
    global settling
    if settling:
        settling.cancel()
    settling = asyncio.get_running_loop().call_later(SETTLE, settled)


def settled() -> None:
    """Redraw after rewrapping or when the top of the box has scrolled out of reach."""
    global window
    previous, window = window, os.get_terminal_size()
    if window == previous:
        return
    if previous is None or window.columns != previous.columns or (boxes and len(boxes[-1].drawn) > window.lines):
        resized()
    else:
        refresh()


@extensible
def resized() -> None:
    """The screen needs a full redraw. Whoever keeps what was written above it draws that again first."""
    refresh()


@extensible
def refresh() -> None:
    """Draw the box on screen again. Call it after anything that changes what is shown around the box;
    an extension that keeps what it shows there asks for it again in a `@before`."""
    if boxes:
        draw(boxes[-1])


@extensible
async def prompt() -> str | None:
    """The next input from the session's box; None ends the session.

    The box stays open while the input is handled: output lands above it, and what is typed meanwhile waits in it.
    """
    if not boxes:
        open_box(Box(history=history))
    box = boxes[0]
    refresh()
    if not box.done:
        box.finished = asyncio.get_running_loop().create_future()
        await box.finished
    if box.result and not box.result.startswith("/") and kernel.busy():  # a message waits for the one being answered
        await asyncio.wait([kernel.turn])
    close_box(box)
    if box.result:
        history.append(box.result)
        name = box.result.strip().partition(" ")[0].lstrip("/-")
        if not box.result.startswith("/") or not commands.find(name):
            echo(box.result)
        else:
            typed.set(box.result)  # a command is echoed once it shows something: one that shows nothing leaves no trace
        open_box(Box(history=history))
    return box.result


@before("core.kernel.start", order=-1)  # ahead of anything else that wraps the streams
def take_screen(call: Call) -> None:
    if on_terminal() and sys.stdout is ui.terminal:
        sys.stdout = sys.stderr = Screen()
        ui.marked = True


@after("core.ui.clear")
def cleared(call: Call) -> None:
    global line, spaced, stale
    line, spaced, stale = "", True, 0
    typed.set("")  # the command that cleared the screen is gone with it
    for box in boxes:
        box.drawn = []


@before("core.kernel.answered")
def read_on(call: Call) -> None:
    """The box takes input during an answer: a command entered then runs at once.

    What is shown around it is from when the answer began, and is asked for again at the end.
    """
    def finished(turn):
        if not turn.cancelled() and (error := turn.exception()):
            ui.fail(error)
        refresh()

    if boxes:
        kernel.turn.add_done_callback(finished)
        call.result = None


@before("core.ui.read")
async def read(call: Call) -> None:
    if on_terminal():  # piped input stays with the core line reader
        call.result = await prompt()
