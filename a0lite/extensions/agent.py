"""The agent: what the user says goes to the model together with the conversation so far.

The conversation is kept in the chat's folder as `messages.jsonl`, one message per line, so a resumed
chat goes on where it stopped.
"""

import asyncio
import hashlib
import shutil

from core import config, kernel, ui
from core.commands import command
from core.extensions import Call, after, before, extensible

from . import chat, llm, session, tools
from . import input as box

messages: list[dict] = []  # the conversation of the current chat, as chat-completions messages
RELOADED = "A0 Lite was reloaded: extensions, skills, context files and settings are read again"
CHANGED = "The <{name}> section of your system prompt changed. This replaces the earlier one:"
CUTS = 3  # replies in a row that may break off and are asked for again
GONE = "The <{name}> section of your system prompt no longer applies."
attachments: list[dict] = []  # content parts that wait to join the conversation
working: asyncio.Task | None = None  # a turn or a standalone compaction
finished = asyncio.Event()


def section(name: str, text: str) -> str:
    """A named part of the system prompt."""
    return f"\n\n<{name}>\n{text}\n</{name}>"


@extensible
def sections() -> dict[str, str]:
    """The parts of the system prompt that depend on where and how A0 Lite runs, by name. Extensions add theirs to the result.

    One that changes during a chat is told to the model again, see `renew`.
    """
    return {}


@extensible
def system_prompt(parts: dict[str, str] | None = None) -> str:
    """What the model is told ahead of the conversation: `prompts/system.md` of the closest config root, then the sections."""
    if parts is None:
        parts = sections()
    return config.prompt("system") + "".join(section(name, text) for name, text in parts.items())


def told(parts: dict[str, str]) -> None:
    """Note in the chat what the model knows of the sections: a checksum of each."""
    sums = {name: hashlib.sha256(text.encode()).hexdigest()[:16] for name, text in parts.items()}
    if chat.meta and sums != chat.meta.get("sections"):
        chat.update("sections", sums)


@extensible
def opening() -> dict:
    """The system message that starts a conversation, as things are now."""
    parts = sections()
    prompt = system_prompt(parts)
    told(parts)
    return {"role": "system", "content": prompt}


@extensible
def renew() -> None:
    """Attach the sections that are not as the model was told them: after a reload, a resume elsewhere, a changed file.

    The system prompt stays as it was sent, so what the provider has cached of the conversation stays valid.
    """
    if not chat.meta:  # without a chat nothing is noted, and nothing outlives the process
        return
    parts, known = sections(), chat.meta.get("sections", {})
    told(parts)
    for name in [*parts, *(name for name in known if name not in parts)]:
        if chat.meta["sections"].get(name) != known.get(name):
            text = CHANGED.format(name=name) + section(name, parts[name]) if name in parts else GONE.format(name=name)
            attach({"type": "text", "text": text})


@extensible
def keep(message: dict) -> None:
    """Add a finished message to the conversation, and to its file when the chat is on disk."""
    messages.append(message)
    if chat.saved:
        with (chat.folder() / "messages.jsonl").open("a", encoding="utf-8") as file:
            file.write(chat.line(message))


@extensible
def restart(start: list[dict]) -> None:
    """Begin the conversation again from these messages; the file of the old one stays as `messages.<n>.jsonl`."""
    if chat.saved:
        file = chat.folder() / "messages.jsonl"
        if file.is_file():
            number = 1
            while (archive := file.with_name(f"messages.{number}.jsonl")).exists():
                number += 1
            shutil.copy(file, archive)
        config.write(file, "".join(map(chat.line, start)))
    messages[:] = start


@extensible
def content(text: str) -> str | list[dict]:
    """What the model gets for an input: the text itself. Extensions put in what the text only stands for."""
    return text


@extensible
def attach(part: dict) -> None:
    """Hand the model a content part, such as an image. It joins the conversation with the user's next message,
    or during a turn as a message of its own behind the results of the tools that are running."""
    attachments.append(part)


@extensible
def note(command: str, result: str) -> None:
    """A command of the user that the conversation should know of, as `/name arguments`, and what came of it.

    It is shown as an input with the result under it, and the model gets both with the next message.
    Asked from outside the session it is only answered: whoever asked reads the result.
    """
    if session.local():
        box.echo(command)
        chat.record("in", command)
        attach({"type": "text", "text": f"The user ran `{command}`:\n{box.CODE.sub('', result)}".strip()})
    if result:
        ui.write(result)


@extensible
async def more(calls: bool) -> list[str]:
    """Messages that join the turn behind a step, upon which the model is asked again; `calls` says whether
    the step called tools. None here: `steer.py` adds what the user sent meanwhile."""
    return []


def take(content: str | list[dict]) -> str | list[dict]:
    """The content with what is attached behind it; nothing stays attached."""
    if not attachments:
        return content
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
    waiting = attachments[:]
    attachments.clear()
    return [*parts, *waiting]


@extensible
def state(text: str) -> None:
    """The model does this now, such as "Thinking"; "" while it waits for its tools. Nothing here: whoever shows a turn extends it."""


@extensible
def stream(text: str) -> None:
    """A piece of a reply arrived."""


@extensible
def say(text: str) -> None:
    """A reply of the model is over: its text, or of one that broke off what came of it."""


@extensible
def count(usage: dict) -> None:
    """A request to the model was answered, with the tokens the provider counted for it."""


@extensible
async def turn(text: str) -> str:
    """Answer a message: the model is asked, its tools run, and it is asked again until it answers without calling one.

    Extensions run around it: behind it `call.exception` says how the turn ended, None, a `CancelledError` when it
    was interrupted, or the error it failed with.
    """
    if not messages:  # the system prompt is built once per conversation and stays as it was sent
        keep(opening())
    else:
        renew()
    if text or attachments:  # `/continue` says nothing
        keep({"role": "user", "content": take(content(text) if text else [])})
    return await work(respond)


@extensible
async def work(job, *args):
    """The model works until `job(*args)` is done: the steps of a turn, a compaction. Whoever shows that extends it;
    behind it `call.exception` says how the work ended, as behind `turn`."""
    global working
    previous, working = working, asyncio.current_task()
    finished.clear()
    try:
        return await job(*args)
    finally:
        working = previous
        if not working:
            finished.set()


@extensible
async def ask(conversation: list[dict], *, internal: bool = False) -> dict:
    """Retry a broken reply whole. Internal requests have no tools and their text stays private."""
    for cuts in range(CUTS + 1):
        said = []
        try:
            if internal:
                answer = await llm.complete(conversation, said.append)
            else:
                state("Thinking")
                answer = await llm.complete(conversation, lambda text: said.append(text) or stream(text), tools.schemas())
        except BaseException as e:
            if not said or not isinstance(e, llm.LOST) or cuts == CUTS:
                if said and not internal:
                    keep({"role": "assistant", "content": "".join(said)})
                raise
            if not internal:
                say("".join(said))
            llm.waiting(e)
        else:
            count(llm.usage)
            return answer


async def respond() -> str:
    """Ask the model, run the tools it calls, and ask it again until it answers without calling one."""
    while True:  # until the model answers without calling a tool
        answer = await ask(messages)
        keep(answer)
        if answer["content"]:
            say(answer["content"])
        state("")
        calls = answer.get("tool_calls", [])
        tools.group(len(calls))
        running = [asyncio.create_task(tools.run(call)) for call in calls]  # all at the same time
        try:
            if running:
                await asyncio.wait(running)
        finally:  # every call keeps a result, in the order asked: one that was cut off, what it had so far
            for task in running:
                task.cancel()
            for call, result in zip(calls, await asyncio.gather(*running, return_exceptions=True)):
                kept = result if isinstance(result, str) else tools.INTERRUPTED  # cut off before it began
                keep({"role": "tool", "tool_call_id": call["id"], "content": kept})
        if attachments:  # what the tools attached comes behind all their results
            keep({"role": "user", "content": take([])})
        joined = await more(bool(calls))  # what the user sent meanwhile comes behind the results too
        for message in joined:
            keep({"role": "user", "content": content(message)})
        if not calls and not joined:
            return answer["content"]


@after("core.kernel.message")
async def reply(call: Call) -> None:
    call.result = await turn(call.args[0])


@before("core.kernel.answer")
@extensible
async def ready(call: Call | None = None) -> None:
    """Wait for any turn or standalone compaction to finish before taking the next message."""
    while working or kernel.busy():
        if kernel.busy():
            await asyncio.wait([kernel.turn])
        else:
            await finished.wait()


@before("extensions.chat.change", order=-1)
@before("extensions.compact.compact")
@before("core.kernel.message", order=-1)
def idle(call: Call | None = None) -> None:
    """Only the task working on the conversation may change it."""
    if kernel.busy() and kernel.turn is not asyncio.current_task():
        raise RuntimeError("A message is being answered. Press Esc to interrupt it first.")
    if working and working is not asyncio.current_task():
        raise RuntimeError("The agent is working on the conversation")


@extensible
def save_attachments() -> None:
    """Keep pending input when the next turn will run in a different process."""
    if attachments:
        if not messages:
            keep(opening())
        keep({"role": "user", "content": take([])})


@before("extensions.commands.reload", order=-2)  # ahead of all that takes the session down
def reloading(call: Call) -> None:
    """A reload leaves the conversation whole and told of it. One during an answer goes on with that answer afterwards."""
    if not chat.saved or not session.server:
        return
    note("/reload", RELOADED)
    calls = next((message.get("tool_calls", []) for message in reversed(messages) if message["role"] == "assistant"), [])
    answered = {message.get("tool_call_id") for message in messages}
    for cut in calls:  # the calls that run now end with the process
        if cut["id"] not in answered:
            keep({"role": "tool", "tool_call_id": cut["id"], "content": f"[{RELOADED}. What the tools had running has ended.]"})
    save_attachments()
    if kernel.busy():
        call.args = ("continue reloaded",)  # what the new session runs first


@extensible
async def final(turn: asyncio.Task) -> asyncio.Task:
    """Wait for a live session's answer on behalf of a blocking caller."""
    await asyncio.wait([turn])
    return turn


@extensible
async def prompt(text: str) -> None:
    """Return this turn's final answer to a waiting caller, or stream it to the session."""
    idle()
    local = not session.server
    if local:
        await session.serve()
    output = session.waiting()
    turn = await kernel.answer(text)
    if output is not None and not turn.done():
        turn = await final(turn)
    if not turn.done():  # a live reader owns streaming and interruption
        return
    if turn.cancelled():
        raise RuntimeError("Interrupted")
    answer = turn.result()
    if output is not None:
        output.append(answer + "\n")
    elif local:
        ui.write(answer)


@command("continue", "Go on with the conversation where it stopped")
@extensible
async def go_on(args: str = "") -> None:
    """The model is asked again without a message: after an interruption, or in a chat that was resumed."""
    idle()
    if not messages:
        raise RuntimeError("There is no conversation to go on with")
    if not args:  # the user's own; after a reload the conversation says what happened
        note("/continue", "")
    if not session.server:
        return await prompt("")
    await kernel.answer("")


@after("extensions.chat.load")
def read(call: Call) -> None:
    if call.exception:
        return
    id = call.args[0]
    file = chat.folder(id) / "messages.jsonl"
    if file.is_file():
        loaded = chat.lines(file)
        if any(not isinstance(message, dict) or not isinstance(message.get("role"), str) or "content" not in message for message in loaded):
            raise ValueError(f"Invalid messages for chat {id}")
        if not call.kwargs.get("check"):
            messages[:] = loaded
