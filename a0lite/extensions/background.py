"""Background terminals: the agent is told when one ends, and the status line counts the terminal sessions that run."""

import asyncio
import time

from core import config, kernel, ui
from core.extensions import Call, after, extensible

from . import input as box
from . import agent, chat, terminal, wait
from .statusline import Item

REMINDER = config.prompt("terminal-reminder")
HOUR = 3600
GROUP = 5  # seconds after the last completion while another one can still join it
remind_at = 0.0
watch: asyncio.Task | None = None  # set while background sessions are waited for between turns


@extensible
def pending() -> bool:
    """A background terminal still owes the agent a result."""
    return any(shell.background for shell in terminal.shells.values())


def ended() -> list[str] | None:
    """Group nearby completions. Leave results in their shells until delivery, so an explicit wait can take one."""
    jobs = [(n, shell) for n, shell in terminal.shells.items() if shell.background and not shell.turn.locked()]
    done = [(n, shell) for n, shell in jobs if not shell.busy or shell.exited() is not None]
    if done and len(done) < len(jobs) and time.monotonic() - max(shell.last for _, shell in done) < GROUP:
        return None  # a result is already due; no idle reminder
    texts = []
    for number, shell in done:
        result = terminal.collect(shell, number, "run", time.monotonic())
        texts.append(f"[system] Background session {number} has finished\n{result.text}")
    return texts


@after("extensions.agent.more")
def join(call: Call) -> None:
    """During a turn the messages join it behind a step, like what the user sends meanwhile."""
    if texts := ended():
        call.result.append("\n\n".join(texts))


async def wake() -> asyncio.Task | None:
    """Between turns: when a background session ends, the agent is told and goes on; the screen says why, the first line."""
    answer = None
    while pending():
        await asyncio.sleep(0.5)
        await agent.ready()
        texts = ended()
        if texts == [] and pending() and not wait.timer and time.monotonic() >= remind_at:
            texts = [REMINDER]
        if texts:
            if chat.interactive:
                for text in texts:
                    ui.write(ui.paint(text.partition("\n")[0], "muted"))
                box.refresh()
            answer = await kernel.answer("\n\n".join(texts))
            await agent.ready()  # a live reader returns before the follow-up can start more jobs
    return answer


@after("core.kernel.answer")
@after("extensions.agent.final")
async def finish(call: Call) -> None:
    """Blocking callers need the last answer, not the one announcing a wait. Live readers keep control."""
    if call.exception or not watch or watch is asyncio.current_task() or not pending():
        return
    turn = call.result
    if turn.done() and not turn.cancelled() and not turn.exception():
        call.result = await asyncio.shield(watch) or turn


@after("extensions.agent.turn")
def waited(call: Call) -> None:
    """A turn that leaves background sessions running has them watched."""
    global watch, remind_at
    if pending():
        remind_at = time.monotonic() + HOUR
        if not watch or watch.done():
            watch = chat.start(wake(), turn=True)


@after("extensions.statusline.items", order=-2)
def item(call: Call) -> None:
    running = len(terminal.running())
    call.result["terminals"] = Item(f"❯ {running}" if running else "", "Running terminals")
