"""Steering: messages entered while a message is being answered.

Enter sends one into the turn: it joins the conversation behind the results of the tools that run,
without interrupting anything. Tab completes or queues the input, commands included, for later.
Both lists are shown above the input box, and four keys move what is in them.
"""

import asyncio
import sys

from core import config, kernel, ui
from core.commands import command, literal
from core.extensions import Call, after, before, extensible

from . import agent, chat, session
from . import input as box

waiting: list[str] = []  # join the turn behind its next tool calls
queued: list[str] = []  # sent after a successful turn unless held
sending_now = False  # F2 is interrupting the turn, not stopping its commands
paused: asyncio.Event | None = None  # set when a turn that is asked to pause may go on
LISTS = (("Sent after next tool call (F2 send immediately, F3 edit):", waiting), ("Queued messages (F4 send now, F5 edit):", queued))

box.KEYS.update({"\x1bOQ": "f2", "\x1bOR": "f3", "\x1bOS": "f4", "\x1b[12~": "f2", "\x1b[13~": "f3", "\x1b[14~": "f4"})
box.KEYS.update({"\x1b[15~": "f5", "\x1b[17~": "f6", "\x1b[18~": "f7"})


class QueuedCommand(str):
    """Only a command queued at the keyboard runs. A message can also start with /."""


def take(texts: list[str]) -> list[str]:
    """All of a list, which is empty from then on: a message is in one place only."""
    taken, texts[:] = texts[:], []
    return taken


@extensible
def add(*texts: str) -> None:
    """Send messages into this turn, not the queue behind it."""
    waiting.extend(texts)


@before("extensions.agent.more")
async def hold(call: Call) -> None:
    """Hold after all tools, before even a compaction can ask the model again."""
    if paused and (call.args[0] or waiting):
        agent.state("Paused")
        await paused.wait()


@after("extensions.agent.more")
def join(call: Call) -> None:
    """Echo the messages that join this turn and give each to the model inside `prompts/steer.md`."""
    for text in (texts := take(waiting)):
        box.echo(text)
        chat.record("in", text)
    call.result += [config.prompt("steer").strip().replace("{message}", text) for text in texts]


@extensible
async def send(text: str, interrupt: bool = False) -> None:
    """Have a message answered. Only an explicit send-now interrupts another answer."""
    global sending_now
    if interrupt and kernel.busy():
        sending_now = True
        try:
            kernel.turn.cancel()
            await asyncio.wait([kernel.turn])
        finally:
            sending_now = False
    box.echo(text)
    chat.record("in", text)
    turn = await kernel.answer(text)  # a message beginning with / is still text
    if turn.done() and not turn.cancelled() and (error := turn.exception()):
        ui.fail(error)


@extensible
def queue_held() -> bool:
    """Whether queued inputs must wait even between turns."""
    return False


@box.on("enter")
@box.on("tab")
def enter(target: box.Box, key: str) -> bool:
    """Tab queues what it cannot complete. Enter still runs commands immediately."""
    text = target.text.strip()
    if target.label or target.choices is not None or not text:
        return False
    if not kernel.busy() and not (key == "tab" and queue_held()):
        return False
    if target.text.startswith("/"):
        if key == "enter":
            return False
        menu = box.completions(target)
        if menu and menu[target.picked() or 0][0] != target.text.rpartition(" ")[2]:
            return False
        text = QueuedCommand(text)
    (add if key == "enter" else queued.append)(text)
    box.history.append(text)
    target.reset()
    return True


@box.on("f2")
@box.on("f3")
@box.on("f4")
@box.on("f5")
def move(target: box.Box, key: str) -> bool:
    """F2 sends what waits at once, F4 sends the queue now, F3 and F5 take a list back into the box to be edited."""
    text = target.text.strip()
    if key == "f2" and waiting:
        chat.start(send("\n\n".join(take(waiting)), interrupt=True), turn=True)
    elif key == "f4":
        for item in take(queued):
            if isinstance(item, QueuedCommand):
                chat.start(execute(item, now=True))
            else:
                add(item)
        if waiting and not kernel.busy():
            advance()
    elif key != "f2" and not target.label:
        target.edit(0, len(target.text), "\n\n".join([*take(waiting if key == "f3" else queued), *[text] * bool(text)]))
    return True


@box.on("f6")
@extensible
def pause(target: box.Box | None = None, key: str = "") -> bool:
    """F6 pauses the answer that is being made once its tools are done, and lets a paused one go on."""
    global paused
    if paused:
        paused.set()
    paused = None if paused or not kernel.busy() else asyncio.Event()
    return True


@box.on("f7")
@box.on("cancel")
def stop(target: box.Box | None = None, key: str = "") -> bool:
    """F7, and Ctrl+C on the session's empty box, interrupt the answer that is being made, now."""
    if key == "cancel" and (target.label or target.text or not kernel.busy()):
        return False
    if kernel.busy():
        kernel.turn.cancel()
    return True


def answering() -> None:
    if not kernel.busy():
        raise RuntimeError("No message is being answered")


@command("pause", "Pause the answer once its running tools are done; continue lets it go on")
def pause_now(args: str) -> None:
    answering()
    if not paused:
        pause()


OPTIONS = {"--queue": "Send after the current task", "--wait": "Wait for the final answer"}


@command("message", "Send a message: message [option] <text>", options=OPTIONS)
@extensible
async def message(args: str) -> None:
    """Deliver now or queue for later. With --wait, run one turn and return its answer."""
    flag, _, rest = args.partition(" ")
    text = (rest if flag in OPTIONS else args).strip()
    if (flag in OPTIONS and text.partition(" ")[0] in OPTIONS) or not (text := literal(text)):
        raise ValueError("Usage: message [--queue | --wait] <text>")
    if flag == "--wait":
        return await agent.prompt(text)
    if not session.server:
        raise ValueError("Use message inside a session or message --wait <text> to start one")
    if flag == "--queue" and (kernel.busy() or queue_held()):
        queued.append(text)
    elif kernel.busy():
        add(text)
    else:
        chat.start(send(text), turn=True)


@command("stop", "Interrupt the answer that is being made")
@extensible
def stop_now(args: str) -> None:
    answering()
    stop()


@before("extensions.agent.go_on")
def resume(call: Call) -> None:
    """`/continue` lets a paused answer go on."""
    if paused and kernel.busy():
        pause()
        call.result = None


async def ask() -> None:
    choices = [("Stop", "Interrupt it now (F7)"), ("Pause", "Hold it once the running tools are done (F6)"), ("Continue", "")]
    answer = await box.run(box.Box(label="A message is being answered", choices=choices[: 1 + (not paused)] + choices[2:]))
    {"Stop": stop, "Pause": pause, "Continue": pause if paused else bool}.get(answer, bool)()


@box.on("escape")
def interrupt(target: box.Box, key: str) -> bool:
    """During an answer Escape asks what to do with it, in place of ending anything."""
    if target.label or not kernel.busy():
        return False
    chat.start(ask())
    return True


@after("extensions.agent.turn", order=1000)
def follow(call: Call) -> None:
    """A turn that ended well is followed by what waits: a message that came too late to join it, or the next queued one."""
    global paused
    paused = None
    if call.exception is None:
        advance()


@extensible
def advance() -> None:
    """Give late messages priority, then take one queued input."""
    if waiting or (queued and not queue_held()):
        text = "\n\n".join(take(waiting)) or queued.pop(0)
        chat.start(execute(text) if isinstance(text, QueuedCommand) else send(text), turn=True)


@extensible
async def execute(text: str, now: bool = False) -> None:
    """Run a queued command like Enter. If it starts no turn, continue the queue ourselves."""
    if not now:
        await agent.ready()
    previous = kernel.turn
    box.typed.set(text)
    try:
        await kernel.attempt(text)
    except SystemExit as e:
        asyncio.get_running_loop().call_soon(sys.exit, e.code)  # exit outside the background task
        return
    box.refresh()
    if not now:
        await asyncio.sleep(0)  # let a command like /goal start its scheduled turn
        if kernel.turn is previous:
            advance()


@after("extensions.input.notes")
def show(call: Call) -> None:
    call.result += ["Pauses once the running tools are done (F6 resume)"] * bool(paused and kernel.busy())
    for title, texts in LISTS:
        call.result += [title] * bool(texts) + [f" {'├└'[at == len(texts)]} " + " ".join(text.split()) for at, text in enumerate(texts, 1)]


@after("extensions.input.hints")
def hint(call: Call) -> None:
    target = call.args[0]
    if call.result and target.text.strip() and (kernel.busy() or queue_held()):
        call.result.insert(0, "⇥ Queue")
    elif call.result and kernel.busy():
        call.result[:0] = ["F6 Resume" if paused else "F6 Pause", "F7 Stop"]
