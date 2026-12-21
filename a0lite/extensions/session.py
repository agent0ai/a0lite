"""Sessions: a running session takes messages from outside, such as commands from the shell of its own agent.

Each session listens on a private Unix socket under `/tmp`. A connection carries JSON objects, one a line, in
both directions. `{"command": line}` runs the command inside the session and is answered with what it wrote:
`a0lite --session=<id> <command>` and `A0LITE_SESSION=<id> a0lite <command>` send that. A message with a
`type` is an extension's, see `receive`.
"""

import asyncio
import contextvars
import hashlib
import json
import os
import socket
import stat
from pathlib import Path
from typing import Callable

from core import commands, config, paths, ui
from core.commands import command
from core.extensions import Call, after, before, extensible

from . import chat
from . import input as box

INSTANCE = hashlib.sha256(os.fsencode(paths.HOME.resolve())).hexdigest()[:16]
LIMIT = 16 * 2**20  # bytes one message may have
server: asyncio.Server | None = None  # what this session listens with
listener: socket.socket | None = None  # claimed before reading a saved chat
listening: Path | None = None  # its socket
connections: set[asyncio.StreamWriter] = set()
# Command output and, for a socket request, where to return it. Streaming clients already see the turn.
captured: contextvars.ContextVar[tuple[list[str], Callable | None] | None] = contextvars.ContextVar("captured", default=None)


def local() -> bool:
    """Whether what runs now was asked for in the session itself: not from outside, and not in a one-shot command."""
    return bool(box.boxes) and captured.get() is None


def collect(reply: Callable | None = None) -> list[str]:
    """Collect this command's output; a streaming client needs no socket reply callback."""
    output = []
    captured.set((output, reply))
    return output


def waiting() -> list[str] | None:
    """The caller's output buffer, only when it needs the answer rather than a stream."""
    if (current := captured.get()) and current[1]:
        return current[0]


@extensible
def folder() -> Path:
    """Only use a private directory owned by this user, never a symlink in shared /tmp."""
    path = Path(f"/tmp/a0lite-{os.geteuid()}-{INSTANCE}")
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if info.st_uid != os.geteuid() or info.st_mode != (stat.S_IFDIR | 0o700):
        raise PermissionError(f"Unsafe session directory: {path}")
    return path


def file(id: str) -> Path:
    if "/" in id:
        raise ValueError("Invalid session id")
    return folder() / f"{id}.sock"


def running(id: str) -> bool:
    """Whether a session answers under this id. The socket of one that does not is removed."""
    with config.locked():
        return probe(file(id))


@extensible
def probe(path: Path) -> bool:
    """Whether the session answers. Remove a stale endpoint."""
    with socket.socket(socket.AF_UNIX) as client:
        client.setblocking(False)
        try:
            client.connect(str(path))
            return True
        except BlockingIOError:  # a full queue is still a live session
            return True
        except FileNotFoundError:
            return False
        except ConnectionRefusedError:
            path.unlink(missing_ok=True)
            return False


@after("extensions.chat.old")
def kept(call: Call) -> None:
    """A chat that is open in a running session is not old, however long nothing was written to it."""
    call.result = [folder for folder in call.result if not running(folder.name)]


@extensible
async def receive(message: dict, reply: Callable[[dict], None], *, stream: bool = False) -> None:
    """One message from outside. Here `{"command": line}`: it runs, and what it wrote goes back with its exit code.

    An extension takes the messages of its own `type` in a `@before` that sets the result, and answers with
    `reply(message)`, as often as it likes and for as long as the connection is open.
    """
    output = collect(None if stream else reply)
    try:
        code = await commands.run(message["command"])
    except SystemExit:
        reply({"output": "".join(output), "code": 0})
        raise
    except Exception as e:
        output.append(f"Error: {e}\n")
        code = 1
    reply({"output": "".join(output), "code": code if isinstance(code, int) else 0})
    box.refresh()  # the command may have changed what is shown around the box


async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """A connection from outside: each line is a message, handled on its own, so one can arrive while another is answered."""
    handling: set[asyncio.Task] = set()
    connections.add(writer)
    try:
        while (line := await reader.readline()) and not writer.is_closing():
            handling.add(task := chat.start(receive(json.loads(line), lambda message: writer.write(chat.line(message).encode()))))
            task.add_done_callback(handling.discard)
        await asyncio.gather(*handling, return_exceptions=True)  # what is still answered when the other side is done sending
    except ConnectionError:  # the other side is gone before its answer, as when a command ended the shell it was sent from
        pass
    finally:
        connections.discard(writer)
        writer.close()


@extensible
async def connect(id: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a connection to a running session."""
    return await asyncio.open_unix_connection(str(file(id)), limit=LIMIT)


async def send(id: str, line: str) -> int:
    """Run a command line in the session with this id and print what it wrote; its exit code."""
    try:
        reader, writer = await connect(id)
    except OSError:
        ui.write(f"No running session {id}", error=True)
        return 1
    try:
        writer.write(json.dumps({"command": line}).encode() + b"\n")
        await writer.drain()
        data = await reader.readline()
        if not data:
            ui.write("Session closed before replying", error=True)
            return 1
        reply = json.loads(data)
    finally:
        writer.close()
    ui.write(reply["output"], end="")
    return reply["code"]


@before("core.extensions.configure")
def launch(call: Call) -> None:
    """Route one launch to a running session or configure this process before loading plugins."""
    argv = call.args[0]
    named, saved, isolated, overrides = None, "", False, None
    while argv:
        arg = argv[0]
        if arg.startswith("--session="):
            named = arg.partition("=")[2]
        elif arg.startswith("--chat="):
            saved = arg.partition("=")[2]
            if not saved.isalnum():
                raise ValueError("Use --chat=<id>")
        elif arg == "--isolated":
            isolated = True
        elif arg.startswith("--config="):
            overrides = config.merge(overrides or {}, config.parse(arg.partition("=")[2], "--config"))
        elif arg in ("--config", "--chat", "--session") or arg.startswith("--isolated="):
            raise ValueError("Use --session=<id>, --chat=<id>, --isolated or --config='{...}'")
        else:
            break
        argv.pop(0)
    if named and not argv:
        raise ValueError("A running session requires a command")
    if saved:
        if named:
            raise ValueError("Choose --chat or --session, not both; --session targets a running session")
        named = saved if argv and running(saved) else ""
    if isolated or overrides is not None:
        if named:
            raise ValueError("Launch options cannot change a running session")
        named = ""
    target = os.environ.get("A0LITE_SESSION", "") if named is None else named
    if target and argv:
        call.result = send(target, " ".join(argv))
        return
    os.environ.pop("A0LITE_SESSION", None)
    chat.launch(argv, isolated, overrides or {}, saved)


@before("core.ui.write", order=-1000)  # ahead of all that reacts to output on the screen
def capture(call: Call) -> None:
    if current := captured.get():
        output, _ = current
        text = str(call.args[0] if call.args else call.kwargs.get("text", "")) + call.kwargs.get("end", "\n")
        output.append(ui.MARK.sub("", text))  # as it is, like all that is written where nobody lays it out
        call.result = None


@before("extensions.commands.shutdown")
def restarting(call: Call) -> None:
    """Acknowledge the request causing exec, not other requests cut off by it."""
    if call.args[0] and (current := captured.get()):
        output, reply = current
        if reply:
            reply({"output": "".join(output), "code": 0})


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


@extensible
def bind(path: Path) -> socket.socket:
    """Reserve a private session endpoint under the instance lock."""
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
    path.chmod(0o600)
    sock.listen()
    return sock


def claim(id: str, *, check: bool = False) -> None:
    """Check and listen together: asyncio would otherwise replace another process's socket."""
    global listening, listener
    with config.locked():
        path = file(id)
        if probe(path):
            raise RuntimeError(f"The chat {id} is open in another session")
        if check:
            return
        listener = bind(path)
        listening = path


@before("extensions.chat.load")
def in_use(call: Call) -> None:
    id = call.args[0]
    if id.isalnum() and id != chat.meta.get("id"):
        claim(id, check=call.kwargs.get("check", False))


@after("extensions.chat.end")
def leave(call: Call | None = None) -> None:
    global server, listening, listener
    if not listener:
        return
    if listening:
        listening.unlink(missing_ok=True)
    if server:
        server.close()
        for writer in connections:
            writer.close()
    else:
        listener.close()
    server = listening = listener = None
    os.environ.pop("A0LITE_SESSION", None)


@after("core.kernel.start")
@extensible
async def serve(call: Call | None = None) -> None:
    """Even an in-memory conversation has a session for shell callbacks and provider headers."""
    global server
    if server:
        return
    if not chat.meta:
        chat.new()
    id = chat.meta["id"]
    if not listener:
        claim(id)
    server = await asyncio.start_server(answer, sock=listener, limit=LIMIT)
    os.environ["A0LITE_SESSION"] = id
    os.environ["A0LITE"] = paths.COMMAND  # how a shell reaches a0lite, also where it is not on PATH


@command("sessions", "List the running sessions")
def sessions(args: str) -> None:
    ids = [found.stem for found in sorted(folder().glob("*.sock")) if running(found.stem)]
    ui.write("\n".join(ids) or "No running sessions")
