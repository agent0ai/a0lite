"""Background terminals: the agent is told when one ends, and the status line counts the terminal sessions that run."""

import asyncio
import contextvars

from core import kernel, ui
from core.extensions import Call, after

from . import input as box
from . import terminal
from .statusline import Item

watch: asyncio.Task | None = None  # set while background sessions are waited for between turns


async def ended() -> list[str]:
    """A message for the agent from every background session that ended: that it did, and its output as a call would
    have returned it."""
    texts = []
    for number, shell in list(terminal.shells.items()):
        shell.absorb()
        if shell.background and (not shell.busy or shell.exited() is not None):
            async with shell.turn:
                if shell.background:  # not handed over by a call meanwhile
                    shell.background = False
                    texts.append(f"[system] Background session {number} has finished\n{(await terminal.follow(shell, 'run')).text}")
    return texts


@after("extensions.agent.more")
async def join(call: Call) -> None:
    """During a turn the messages join it behind a step, like what the user sends meanwhile."""
    call.result += await ended()


async def wake() -> None:
    """Between turns: when a background session ends, the agent is told and goes on; the screen says why, the first line."""
    global watch
    while any(shell.background for shell in terminal.shells.values()):
        await asyncio.sleep(0.5)
        if not kernel.busy() and (texts := await ended()):
            for text in texts:
                ui.write(ui.paint(text.partition("\n")[0], "muted"))
            box.refresh()
            await kernel.answer("\n\n".join(texts))
    watch = None


@after("extensions.agent.turn")
def waited(call: Call) -> None:
    """A turn that leaves background sessions running has them watched."""
    global watch
    if not watch and any(shell.background for shell in terminal.shells.values()):
        watch = asyncio.create_task(wake(), context=contextvars.Context())  # it belongs to the session, not to the turn


@after("extensions.statusline.items", order=-2)
def item(call: Call) -> None:
    running = len(terminal.running())
    call.result["terminals"] = Item(f"❯ {running}" if running else "", "Running terminals")
