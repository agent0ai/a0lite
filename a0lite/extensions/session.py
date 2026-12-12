"""Sessions: a running session takes messages from outside, such as commands from the shell of its own agent.

Each session listens on `~/.a0lite/sessions/<chat id>.sock`. A connection carries JSON objects, one a line, in
both directions. `{"command": line}` runs the command inside the session and is answered with what it wrote:
`a0lite --session=<id> <command>` and `A0LITE_SESSION=<id> a0lite <command>` send that. A message with a
`type` is an extension's, see `receive`.
"""

import asyncio
import atexit
import contextvars
import json
import os
import socket
from pathlib import Path
from typing import Callable

from core import commands, paths, ui
from core.commands import command
from core.extensions import Call, after, before, extensible

from . import chat
from . import input as box

FOLDER = paths.HOME / "sessions"
LIMIT = 16 * 2**20  # bytes one message may have
server: asyncio.Server | None = None  # what this session listens with
listening: Path | None = None  # its socket
captured: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("captured", default=None)  # output of a command from outside


def local() -> bool:
    """Whether what runs now was asked for in the session itself: not from outside, and not in a one-shot command."""
    return bool(box.boxes) and captured.get() is None


def file(id: str) -> Path:
    return FOLDER / f"{id}.sock"


def running(id: str) -> bool:
    """Whether a session answers under this id. The socket of one that does not is removed."""
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.connect(str(file(id)))
            return True
        except OSError:
            file(id).unlink(missing_ok=True)
            return False


@after("extensions.chat.old")
def kept(call: Call) -> None:
    """A chat that is open in a running session is not old, however long nothing was written to it."""
    call.result = [folder for folder in call.result if not running(folder.name)]


@extensible
async def receive(message: dict, reply: Callable[[dict], None]) -> None:
    """One message from outside. Here `{"command": line}`: it runs, and what it wrote goes back with its exit code.

    An extension takes the messages of its own `type` in a `@before` that sets the result, and answers with
    `reply(message)`, as often as it likes and for as long as the connection is open.
    """
    output: list[str] = []
    captured.set(output)
    try:
        code = await commands.run(message["command"])
    except Exception as e:
        output.append(f"Error: {e}\n")
        code = 1
    reply({"output": "".join(output), "code": code if isinstance(code, int) else 0})
    box.refresh()  # the command may have changed what is shown around the box


async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """A connection from outside: each line is a message, handled on its own, so one can arrive while another is answered."""
    handling: set[asyncio.Task] = set()
    try:
        while line := await reader.readline():
            handling.add(task := asyncio.create_task(receive(json.loads(line), lambda message: writer.write(chat.line(message).encode()))))
            task.add_done_callback(handling.discard)
        await asyncio.gather(*handling, return_exceptions=True)  # what is still answered when the other side is done sending
    except ConnectionError:  # the other side is gone before its answer, as when a command ended the shell it was sent from
        pass
    finally:
        writer.close()


async def send(id: str, line: str) -> int:
    """Run a command line in the session with this id and print what it wrote; its exit code."""
    try:
        reader, writer = await asyncio.open_unix_connection(str(file(id)), limit=LIMIT)
    except OSError:
        ui.write(f"No running session {id}", error=True)
        return 1
    writer.write(json.dumps({"command": line}).encode() + b"\n")
    await writer.drain()
    reply = json.loads(await reader.readline() or '{"output": "", "code": 0}')  # nothing comes from one that restarted or left
    writer.close()
    ui.write(reply["output"], end="")
    return reply["code"]


@before("core.kernel.run")
async def forward(call: Call) -> None:
    """A command goes to the session named by `--session=<id>` or A0LITE_SESSION; without one it runs here."""
    named = [arg.partition("=")[2] for arg in call.args[0] if arg.startswith("--session=")]
    argv = [arg for arg in call.args[0] if not arg.startswith("--session=")]
    call.args = (argv,)
    if argv and (id := named[-1] if named else os.environ.get("A0LITE_SESSION", "")):
        call.result = await send(id, " ".join(argv))


@before("core.ui.write", order=-1000)  # ahead of all that reacts to output on the screen
def capture(call: Call) -> None:
    if (output := captured.get()) is not None:
        text = str(call.args[0] if call.args else call.kwargs.get("text", "")) + call.kwargs.get("end", "\n")
        output.append(ui.MARK.sub("", text))  # as it is, like all that is written where nobody lays it out
        call.result = None


@before("extensions.input.asking")
def no_asking(call: Call) -> None:
    if captured.get() is not None:
        call.result = False  # whoever sent the command is not at the session's keyboard


@before("extensions.input.run")
def no_dialog(call: Call) -> None:
    if captured.get() is not None:
        raise RuntimeError("This command asks something, which it cannot do from outside the session. Give it arguments.")


@before("core.kernel.answer")
@before("core.kernel.start")
def own(call: Call) -> None:
    captured.set(None)  # an answer or a session start asked for from outside is the session's from here on, and is shown there


@before("extensions.chat.load")
def in_use(call: Call) -> None:
    id = call.args[0]
    if id.isalnum() and id != chat.meta.get("id") and running(id):
        raise RuntimeError(f"The chat {id} is open in another session")


@atexit.register
@before("extensions.commands.reload")
def leave(call: Call | None = None) -> None:
    if listening:
        listening.unlink(missing_ok=True)


@after("core.kernel.start")
async def serve(call: Call) -> None:
    """A session listens under the id of its chat, and gives the id to all it starts as A0LITE_SESSION."""
    global server, listening
    if not chat.meta:  # no session: input is piped
        return
    if server:
        server.close()
        leave()
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    listening = file(chat.meta["id"])
    server = await asyncio.start_unix_server(answer, path=str(listening), limit=LIMIT)
    listening.chmod(0o600)
    os.environ["A0LITE_SESSION"] = chat.meta["id"]
    os.environ["A0LITE"] = paths.COMMAND  # how a shell reaches a0lite, also where it is not on PATH


@command("sessions", "List the running sessions")
def sessions(args: str) -> None:
    ids = [found.stem for found in sorted(FOLDER.glob("*.sock")) if running(found.stem)]
    ui.write("\n".join(ids) or "No running sessions")
