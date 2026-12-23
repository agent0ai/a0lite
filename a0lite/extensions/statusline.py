"""The status line: short items above the input box, and `/statusline` to choose and order them."""

import asyncio
from dataclasses import dataclass, field

from core import config, ui
from core.commands import command
from core.extensions import Call, after, before, extensible

from . import chat
from . import input as box

LINE = ""  # stands for the line in the dialog: what is under it is not shown
draft: list[str] | None = None  # the dialog's rows while it is open: the status shows them as they would be saved
bar: list[str] = []  # the visible texts in order


@dataclass
class Item:
    """One item of the status line."""

    text: str  # what is shown, one short line that starts with the item's mark; nothing is shown while it is empty
    title: str = ""  # what it is called where items are listed; its name in `items` when empty
    off: bool = False  # not shown until the user turns it on
    _extras: dict = field(default_factory=dict)  # free space for extensions


@extensible
def items() -> dict[str, Item]:
    """All status items by name: here none. Extensions add theirs to the result, each what it has to show."""
    return {}


@extensible
def arranged(available: dict[str, Item] | None = None) -> tuple[list[str], list[str]]:
    """Shown and hidden names in order. New items follow the saved ones, on unless marked off."""
    if draft is not None:
        split = draft.index(LINE)
        return draft[:split], draft[split + 1 :]
    if available is None:
        available = items()
    settings = config.load().get("status", {})
    off = [name for name in settings.get("off", []) if name in available]
    on = [name for name in settings.get("order", []) if name in available and name not in off]
    for name, item in available.items():
        if name not in on and name not in off:
            (off if item.off else on).append(name)
    return on, off


@extensible
def pack(texts: list[str], width: int) -> list[list[str]]:
    """Texts as rows, each the texts of it, no wider than width with two spaces between them. A text is never
    broken: it joins the first row that has room for it, or starts a new one, which the box cuts if it is too wide."""
    packed: list[list[str]] = []
    for text in texts:
        room = next((row for row in packed if box.cells("  ".join(row)) + 2 + box.cells(text) <= width), None)
        if room is None:
            packed.append([text])
        else:
            room.append(text)
    return packed


def visible() -> list[str]:
    available = items()
    on, _ = arranged(available)
    return [available[name].text for name in on if available[name].text]


@before("extensions.input.refresh")
def ask(call: Call) -> None:
    bar[:] = visible()


@after("core.kernel.start")
def start(call: Call) -> None:
    if box.on_terminal():
        chat.start(poll())


async def poll() -> None:
    while True:
        await asyncio.sleep(1)
        if box.boxes and (texts := visible()) != bar:
            bar[:] = texts
            box.draw(box.boxes[-1])


@extensible
def look(text: str) -> str:
    """An item as it is drawn: muted, its first character, the mark, in highlight."""
    return f"\x1b[{ui.COLORS['highlight']}m{text[:1]}\x1b[39;{box.style('hint')}m{text[1:]}\x1b[22m"


@after("extensions.input.above")
def draw(call: Call) -> None:
    """The status line right above the box."""
    for row in pack(bar, call.args[0].width):
        call.result.append("  ".join(map(look, row)))


def choices(rows: list[str], available: dict[str, Item]) -> list[tuple[str, str]]:
    """The dialog's entries: items by title, a shown one with its position beside it, and the line as wide as they are."""
    titles = {name: item.title or name for name, item in available.items()}
    width = max(map(len, titles.values()))
    line = f"\x1b[{box.style('hint')}m{' off below '.center(width + 7, '─')}\x1b[22m"  # muted: it is not an item
    return [
        (f"{titles[name]:<{width}}  ‹ {at + 1} ›" if at < rows.index(LINE) else titles[name] if name else line, "")
        for at, name in enumerate(rows)
    ]


@command("statusline", "Choose and order the items of the status line: statusline [<item> ...]")
async def statusline(args: str) -> None:
    global draft
    available = items()
    if names := args.split():  # the items to show, in order; the others are turned off
        if unknown := [name for name in names if name not in available]:
            raise ValueError(f"No status item {' '.join(unknown)}. The items are: {' '.join(available)}")
        config.save({"status": {"order": names, "off": [name for name in available if name not in names]}})
        box.refresh()
    on, off = arranged(available)
    if names or not box.asking():
        return ui.write(" ".join(on) + (f"  off: {' '.join(off)}" if off else ""))
    rows = draft = [*on, LINE, *off]

    def move(dialog: box.Box, key: str) -> bool:
        """Left and Right carry the highlighted item up and down, across the line too. The line stays."""
        if key not in ("left", "right") or dialog.text:  # while a filter is typed, they move in it
            return False
        at = dialog.picked()
        to = at + (1 if key == "right" else -1)
        if rows[at] != LINE and 0 <= to < len(rows):
            rows[at], rows[to] = rows[to], rows[at]
            dialog.choices, dialog.pick = choices(rows, available), to
            box.refresh()
        return True

    try:
        if await box.run(box.Box(label="Status line: ← → move, Enter saves", choices=choices(rows, available), on_key=move)):
            config.save({"status": dict(zip(("order", "off"), arranged()))})
    finally:
        draft = None
        box.refresh()  # as saved, or as it was
