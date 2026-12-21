"""`/wait`: pause a turn after its tools, or schedule a turn when idle."""

import asyncio
import math
import time

from core import kernel, ui
from core.commands import command
from core.extensions import Call, after, before

from . import agent, chat, steer
from . import input as box
from .statusline import Item

timer: asyncio.Task | None = None
until = 0.0
held = 0.0  # minutes while this wait owns the pause, including before the tools finish


async def wake(minutes: float) -> None:
    global timer
    try:
        await asyncio.sleep(minutes * 60)
        if not held:
            await agent.ready()
    except asyncio.CancelledError:
        if not held and timer and timer is not asyncio.current_task():
            return  # replaced, not interrupted
        raise
    timer = None
    ui.write(ui.paint(f"Waited {minutes:g} minutes", "muted"))
    box.refresh()
    if held:
        steer.pause()  # resume the same turn
    else:
        await kernel.answer(f"The wait of {minutes:g} minutes is over. Continue.")


def schedule(minutes: float) -> None:
    global timer, until
    if timer:
        timer.cancel()
    until = time.time() + minutes * 60
    timer = chat.start(wake(minutes), turn=not held) if minutes else None


@before("extensions.steer.stop_now")
def stop(call: Call) -> None:
    if timer and not kernel.busy():
        schedule(0)
        call.result = None


@before("extensions.agent.more", order=-1)
def ready(call: Call) -> None:
    if held and call.args[0]:
        schedule(held)


@after("extensions.steer.add")
def incoming(call: Call) -> None:
    if held and steer.waiting:
        steer.pause()


@after("extensions.steer.pause")
def released(call: Call) -> None:
    """A manual resume or interruption must not leave a second wakeup behind."""
    global held
    if held and not steer.paused:
        held = 0
        schedule(0)


@after("extensions.agent.turn", order=-1)
def ended(call: Call) -> None:
    """A wait requested during a final reply has no next step to hold. Keep it as an idle timer."""
    if held:
        minutes = held
        steer.pause()
        if not call.exception:
            schedule(minutes)


@after("extensions.statusline.items", order=-2)
def item(call: Call) -> None:
    call.result["wait"] = Item(f"◷ {max(1, round((until - time.time()) / 60))}m" if timer else "", "Wait")


@command("wait", "Pause after running tools or start a turn when idle: wait <minutes>; wait 0 cancels")
def wait(args: str) -> None:
    global held
    try:
        minutes = float(args)
    except ValueError:
        minutes = -1
    if not math.isfinite(minutes) or minutes < 0 or not chat.meta:
        raise ValueError("Usage, inside a session: wait <N>")
    if minutes and kernel.busy():
        if steer.waiting:
            return ui.write("Message waiting; continuing now")
        if steer.paused and not held:
            return ui.write("Already paused")
        counting = held and timer
        steer.pause_now("")
        held = minutes
        schedule(minutes if counting else 0)  # otherwise start after the tools
    elif held:
        steer.pause()
    else:
        schedule(minutes)
    agent.note(f"/wait {args}", f"Waiting {minutes:g} minutes, then continuing automatically" if minutes else "Wait cancelled")
    box.refresh()
