"""Steering: messages entered while a message is being answered.

Enter sends one into the turn: it joins the conversation behind the results of the tools that run,
without interrupting anything. Tab queues one: it is sent when the turn is done, one message a turn.
Both lists are shown above the input box, and four keys move what is in them.
"""

import asyncio

from core import config, kernel
from core.commands import command
from core.extensions import Call, after, before, extensible

from . import agent, chat, session
from . import input as box

waiting: list[str] = []  # join the turn behind its next tool calls
queued: list[str] = []  # sent when the turn is done
tasks: set[asyncio.Task] = set()  # what the keys started
paused: asyncio.Event | None = None  # set when a turn that is asked to pause may go on
OUTSIDE = "[Sent to this session from outside, not typed by the user]\n"  # ahead of a message that `message` brings from there
LISTS = (("Sent after next tool call (F2 send immediately, F3 edit):", waiting), ("Queued messages (F4 send now, F5 edit):", queued))

box.KEYS.update({"\x1bOQ": "f2", "\x1bOR": "f3", "\x1bOS": "f4", "\x1b[12~": "f2", "\x1b[13~": "f3", "\x1b[14~": "f4"})
box.KEYS.update({"\x1b[15~": "f5", "\x1b[17~": "f6", "\x1b[18~": "f7"})


def take(texts: list[str]) -> list[str]:
    """All of a list, which is empty from then on: a message is in one place only."""
    taken, texts[:] = texts[:], []
    return taken


@after("extensions.agent.more")
async def join(call: Call) -> None:
    """The messages that waited for this point of the turn join it, shown as inputs from now on.

    The model gets each inside `prompts/steer.md`, which tells it to go on with its work afterwards.
    A paused turn is held here until it may go on, where it has more to do or messages wait."""
    if paused and (call.args[0] or waiting):
        agent.state("Paused")
        await paused.wait()
    for text in (texts := take(waiting)):
        box.echo(text)
    call.result += [config.prompt("steer").strip().replace("{message}", text) for text in texts]


@extensible
async def send(text: str) -> None:
    """Have a message answered now; an answer that is being made is interrupted for it."""
    pause() if paused else None
    if kernel.busy():
        kernel.turn.cancel()
        await asyncio.wait([kernel.turn])
    box.echo(text)
    await kernel.answer(text)


def start(work) -> None:
    tasks.add(task := asyncio.create_task(work))
    task.add_done_callback(tasks.discard)


@box.on("enter")
@box.on("tab")
def enter(target: box.Box, key: str) -> bool:
    """During an answer Enter sends a message into the turn and Tab queues it."""
    text = target.text.strip()
    if target.label or not text or text.startswith("/") or not kernel.busy():
        return False
    (waiting if key == "enter" else queued).append(text)
    box.history.append(text)
    target.edit(0, len(target.text))
    return True


@box.on("f2")
@box.on("f3")
@box.on("f4")
@box.on("f5")
def move(target: box.Box, key: str) -> bool:
    """F2 sends what waits at once, F4 moves the queue to what waits, F3 and F5 take a list back into the box to be edited."""
    text = target.text.strip()
    if key == "f2" and waiting:
        start(send("\n\n".join(take(waiting))))
    elif key == "f4":
        waiting.extend(take(queued))
    elif key != "f2" and not target.label:
        target.edit(0, len(target.text), "\n\n".join([*take(waiting if key == "f3" else queued), *[text] * bool(text)]))
    return True


@box.on("f6")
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


@command("message", "Send the agent a message, also from outside the session: message <text>", options={"--queue": "Send it when the answer is done: --queue <text>"})
def message(args: str) -> None:
    """A message for the agent, as if it was entered: during an answer it joins the turn behind its next tool calls,
    or with `--queue` waits for the turn to end; otherwise it starts a turn. One from outside the session is marked."""
    flag, _, rest = args.partition(" ")
    text = (rest if flag == "--queue" else args).strip()
    if not text or not chat.meta:
        raise ValueError("Usage, inside a session: message [--queue] <text>")
    text = text if session.local() else OUTSIDE + text
    if kernel.busy():
        (queued if flag == "--queue" else waiting).append(text)
    else:
        start(send(text))


@command("stop", "Interrupt the answer that is being made")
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
    start(ask())
    return True


@after("extensions.agent.turn", order=1000)
def follow(call: Call) -> None:
    """A turn that ended well is followed by what waits: a message that came too late to join it, or the next queued one."""
    if call.exception is None:
        asyncio.current_task().add_done_callback(lambda turn: (waiting or queued) and start(send("\n\n".join(take(waiting)) or queued.pop(0))))


@after("extensions.chat.new")
@after("extensions.chat.load")
def forget(call: Call) -> None:
    take(waiting), take(queued)


@before("core.kernel.message")
def unpaused(call: Call) -> None:
    global paused
    paused = None  # a pause is of one turn


@after("extensions.input.notes")
def show(call: Call) -> None:
    call.result += ["Pauses once the running tools are done (F6 resume)"] * bool(paused and kernel.busy())
    for title, texts in LISTS:
        call.result += [title] * bool(texts) + [f" {'├└'[at == len(texts)]} " + " ".join(text.split()) for at, text in enumerate(texts, 1)]


@after("extensions.input.hints")
def hint(call: Call) -> None:
    target = call.args[0]
    if call.result and kernel.busy():
        typed = target.text.strip() and not target.text.startswith("/")
        call.result[:] = ["⇥ Queue", *call.result] if typed else ["F6 Resume" if paused else "F6 Pause", "F7 Stop", *call.result]
