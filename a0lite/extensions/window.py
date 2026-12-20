"""Terminal window title and agent state, outside the scrollback."""

from core import ui
from core.extensions import Call, after, extensible

from . import chat, input, progress

last = None


@extensible
def codes(title: str, status: str) -> str:
    """Window title (OSC 2) and agent state (OSC 7501)."""
    state = {"Paused": "blocked", "Failed": "error"}.get(status, status.lower())
    return f"\x1b]2;{title} - {status}\x1b\\\x1b]7501;state={state}:app=a0lite\x1b\\"


@after("core.kernel.start")
@after("extensions.chat.update")
@after("extensions.input.open_box")
@after("extensions.input.close_box")
@after("extensions.progress.begin")
@after("extensions.progress.state")
def refresh(call: Call) -> None:
    global last
    if not ui.marked:
        return
    title = "".join(filter(str.isprintable, chat.meta.get("title", ""))).strip() or "A0 Lite"
    status = "Blocked" if input.boxes and input.boxes[-1].label else progress.status()
    if last != (title, status):
        if last is None:
            ui.terminal.write("\x1b[22;2t")  # save the previous title
        ui.terminal.write(codes(title, status))
        ui.terminal.flush()
        last = title, status


@after("extensions.commands.shutdown")
def restore(call: Call) -> None:
    global last
    if last:
        ui.terminal.write("\x1b]7501;state=clear\x1b\\\x1b[23;2t")
        ui.terminal.flush()
        last = None
