"""One steerable turn for a program. Session commands and their replies are the same as on the socket."""

import asyncio
import json
import os
import sys

from core import config, kernel, ui
from core.commands import command
from core.extensions import Call, after, before, extensible
from extensions import agent, chat, llm, session

output = None
pending: set[asyncio.Task] = set()
completed: asyncio.Queue[asyncio.Task] = asyncio.Queue()


def write(event: dict) -> None:
    if output:
        output.write(chat.line(event).encode())
        output.flush()


@before("extensions.progress.begin")
@before("extensions.input.echo")
@before("core.kernel.answered")
@before("core.ui.read")
def read_on(call: Call) -> None:
    if output:
        call.result = None


@after("extensions.agent.stream")
def streamed(call: Call) -> None:
    if output:
        write({"delta": call.args[0]})


@after("extensions.agent.say")
def said(call: Call) -> None:
    if output:
        write({"assistant": call.args[0]})


@after("extensions.tools.start")
def started(call: Call) -> None:
    if output:
        write({"tool": call.result.text})


@before("extensions.commands.restart", order=-1)  # before chat selects the saved conversation
def restart(call: Call) -> None:
    """Keep the controller's original pipes across exec, including an open stdin."""
    if output and call.kwargs.get("resume"):
        call.args[0][:] = ["pipe", "continue" if kernel.busy() else "reload"]
        os.dup2(output.fileno(), 1)


@before("extensions.chat.change")
def fixed(call: Call) -> None:
    if output:
        raise RuntimeError("Start another Pipe to change chats")


@after("core.kernel.answer")
def follow(call: Call) -> None:
    if output and not call.exception:
        pending.add(call.result)
        call.result.add_done_callback(completed.put_nowait)


@after("extensions.chat.start")
def scheduled(call: Call) -> None:
    if call.kwargs.get("turn"):  # steering, goals and timers can start a turn later
        follow(call)


async def request(data: dict) -> None:
    if "message" in data:
        if pending:
            raise ValueError("Pipe accepts one message; use /message to steer")
        await kernel.answer(data["message"])
        return write({"code": 0})
    active = bool(pending)

    def reply(event):
        if not active and pending:
            event["turn"] = True
        write(event)

    await session.receive(data, reply, stream=True)


@extensible
async def catalog(name: str) -> dict:
    """List providers locally. Only ask for models when a provider is named."""
    providers = llm.providers()
    settings = config.load()
    if name:
        if name not in providers:
            raise LookupError(f"Unknown provider: {name}")
        model = settings.get("model", "") if name == settings.get("provider") else ""
        return {"model": model, "models": await llm.models(providers[name])}
    return {"provider": settings.get("provider", ""), "model": settings.get("model", ""),
            "providers": {name: p.title for name, p in providers.items()}}


@command("pipe", "One steerable turn over JSON lines: [--chat=<id>] pipe; discovery: pipe catalog [provider]")
async def pipe(args: str) -> None:
    global output
    if args == "--check":
        return ui.write("a0lite pipe 1")
    action, _, name = args.partition(" ")
    if action == "catalog":
        return ui.write(json.dumps(await catalog(name.strip())))
    if args not in ("", "continue", "reload") or sys.stdin.isatty() or session.captured.get() is not None or output:
        raise ValueError("Use [--chat=<id>] pipe with piped input")
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # only protocol on stdout, including when a tool prints
    if not session.server:
        await kernel.start()
    if not chat.saved:
        chat.save()  # the id sent to the controller must be resumable even after just a command
    reader = asyncio.StreamReader(limit=session.LIMIT)
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(os.dup(0), "rb"))
    line = None
    try:
        if args == "continue":
            await agent.go_on("reloaded")
        elif args == "reload":
            write({"code": 0, "output": ""})
        else:
            write({"session": chat.meta["id"]})
        line = asyncio.create_task(reader.readline())
        line.add_done_callback(completed.put_nowait)
        while True:
            task = await completed.get()  # includes turns started by socket commands while stdin is idle
            if task is line:
                if data := line.result():
                    await request(json.loads(data))
                    line = asyncio.create_task(reader.readline())
                    line.add_done_callback(completed.put_nowait)
                else:
                    line = None  # EOF ends input, not a turn or its follow-ups
                    if not pending:
                        agent.save_attachments()
                        return
            else:
                pending.remove(task)
                task.result()
                if not pending:
                    break
        write({"done": True})
    except asyncio.CancelledError:
        write({"error": "Interrupted"})
    except Exception as error:
        write({"error": str(error) or type(error).__name__})
    finally:
        if line:
            line.cancel()
        transport.close()
