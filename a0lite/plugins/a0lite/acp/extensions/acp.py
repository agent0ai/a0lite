"""ACP: A0 Lite as an agent of the Agent Client Protocol, version 1. A client starts `a0lite acp` and talks
JSON-RPC with it, one object a line, on its standard input and output.

That process is the router. A0 Lite holds one chat per process, so every ACP session is a process of its
own, a worker (`a0lite --isolated acp worker`): a session without a terminal that takes the messages of its ACP
session over its socket, as type `acp`, and answers there. The router starts the workers and passes lines on.
"""

import asyncio
import inspect
import itertools
import json
import os
import sys

import core
from core import config, kernel, paths
from core.commands import command
from core.extensions import Call, after, before, extensible
from extensions import chat, llm, session
from extensions import input as box

VERSION = 1  # of the protocol
working = False  # whether this process is a worker
client = None  # in a worker: what sends a message to the ACP client, once the router has connected
numbers = itertools.count(1)  # for the tool calls of this worker
workers: dict[str, tuple[asyncio.subprocess.Process, asyncio.StreamWriter, asyncio.Task]] = {}  # in the router: by session id, with what passes its messages on


# The worker: one ACP session


def update(kind: str, **fields) -> None:
    """Tell the client what happens in the session."""
    client({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": chat.meta["id"], "update": {"sessionUpdate": kind, **fields}}})


def say(text: str) -> None:
    update("agent_message_chunk", content={"type": "text", "text": text})


def model_option() -> dict:
    """The model in use as a session config option: `provider/model id`, the provider up to the first slash."""
    settings = config.load()
    current = f"{settings['provider']}/{settings['model']}" if settings.get("provider") and settings.get("model") else ""
    choices = [{"value": current, "name": current}] * bool(current)
    return {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": current, "options": choices}


@extensible
def opened(params: dict) -> dict:
    """`session/new` and `session/resume`: the worker was started for it, in `cwd`, with the chat. Of `mcpServers` nothing is used here."""
    return {"sessionId": chat.meta["id"], "configOptions": [model_option()]}


@extensible
def set_option(params: dict) -> dict:
    """`session/set_config_option`: the model, for this session only."""
    name, _, model = params["value"].partition("/")
    if params["configId"] != "model" or name not in llm.providers() or not model:
        raise ValueError(f"The model is set as <provider>/<model id>, with one of the providers {', '.join(llm.providers())}")
    config.save({"provider": name, "model": model})
    return {"configOptions": [model_option()]}


@extensible
async def prompt(params: dict) -> dict:
    """`session/prompt`: a message is answered and a command is run, as in a session. What a command writes is the reply."""
    if kernel.busy():
        raise RuntimeError("A message is being answered")
    text = "\n".join(block.get("text") or block.get("uri", "") for block in params["prompt"]).strip()
    if text.startswith("/"):
        output = session.collect()
        await kernel.handle(text)
        say(box.CODE.sub("", "".join(output)))
        return {"stopReason": "end_turn"}
    turn = await kernel.answer(text)
    if turn.cancelled():
        return {"stopReason": "cancelled"}
    if error := turn.exception():
        raise error
    return {"stopReason": "end_turn"}


@extensible
def cancel(params: dict) -> None:
    """`session/cancel`: the answer that is being made is interrupted."""
    if kernel.busy():
        kernel.turn.cancel()


METHODS = {"session/new": opened, "session/resume": opened, "session/set_config_option": set_option, "session/prompt": prompt, "session/cancel": cancel}


@before("extensions.session.receive")
async def receive(call: Call) -> None:
    """A message of the ACP session that the router passed on: its method runs, and a request is answered."""
    global client
    message, reply = call.args
    if not (working and message.get("type") == "acp"):
        return
    call.result, client, message = None, reply, message["message"]
    answer = {"jsonrpc": "2.0", "id": message.get("id")}
    try:
        if message["method"] not in METHODS:
            raise NotImplementedError(f"A0 Lite has no {message['method']}")
        result = METHODS[message["method"]](message.get("params") or {})
        answer["result"] = await result if inspect.isawaitable(result) else result
    except Exception as e:
        answer["error"] = {"code": -32601 if isinstance(e, NotImplementedError) else -32603, "message": str(e)}
    if "id" in message:
        reply(answer)


@before("extensions.chat.change")
def fixed(call: Call) -> None:
    if working and chat.meta:
        raise RuntimeError("Start or resume another ACP session to change chats")


@before("extensions.progress.begin")
def unseen(call: Call) -> None:
    if client:  # no terminal shows the turn: the client is told of it as it happens
        call.result = None


@after("extensions.agent.stream")
def streamed(call: Call) -> None:
    if client:
        say(call.args[0])


@after("extensions.tools.start")
def started(call: Call) -> None:
    if client:
        step = call.result
        step._extras["acp.id"] = str(next(numbers))
        update("tool_call", toolCallId=step._extras["acp.id"], title=step.text, status="in_progress")


@after("extensions.tools.finish")
def finished(call: Call) -> None:
    if client:
        step, ok = call.args
        update("tool_call_update", toolCallId=step._extras["acp.id"], title=step.text, status="failed" if ok is False else "completed")


async def lines() -> asyncio.StreamReader:
    """What arrives on standard input."""
    reader = asyncio.StreamReader(limit=session.LIMIT)
    await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    return reader


async def work() -> None:
    """Be the worker of an ACP session until the router is gone: one of a saved chat, or of a new one."""
    global working
    if not config.local:
        raise ValueError("An ACP worker needs --isolated")
    working = True
    if not session.server:
        await kernel.start()
    if not chat.saved:
        chat.save()
    os.write(1, (chat.meta["id"] + "\n").encode())  # which the router waits for
    os.dup2(2, 1)  # nothing else is for the router to read
    await (await lines()).read()


# The router: the process the client started


@extensible
def initialize(params: dict) -> dict:
    """`initialize`: what this agent can do. Sessions are resumed without their history being sent again."""
    capabilities = {"loadSession": False, "sessionCapabilities": {"resume": {}}}
    info = {"name": "a0lite", "title": "A0 Lite", "version": core.VERSION}
    return {"protocolVersion": VERSION, "agentCapabilities": capabilities, "agentInfo": info, "authMethods": []}


async def worker(id: str, cwd: str, out) -> asyncio.StreamWriter:
    """The connection to the worker of a session, which is started when the session is new or resumed."""
    if id in workers:
        return workers[id][1]
    environment = {name: value for name, value in config.started.items() if name != "A0LITE_SESSION"}
    if id and not id.isalnum():
        raise ValueError("Invalid session id")
    arguments = [sys.executable, str(paths.ROOT / "__main__.py"), "--isolated"]
    if id:
        arguments.append("--chat=" + id)
    arguments.extend(["acp", "worker"])
    process = await asyncio.create_subprocess_exec(*arguments, cwd=cwd, env=environment, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    try:
        if not (id := (await process.stdout.readline()).decode().strip()):
            raise RuntimeError("The session could not be started")  # why, it wrote itself
        reader, writer = await session.connect(id)
    except BaseException:
        process.stdin.close()
        await process.wait()
        raise

    async def relay() -> None:
        try:
            while line := await reader.readline():
                out(line)
        finally:
            writer.close()
            process.stdin.close()
            await process.wait()
            del workers[id]

    workers[id] = process, writer, asyncio.create_task(relay())
    return writer


async def route(message: dict, out) -> None:
    """One message of the client: answered here, or passed on to the worker of its session."""
    method, params = message.get("method"), message.get("params") or {}
    try:
        if method == "initialize":
            return out(chat.line({"jsonrpc": "2.0", "id": message["id"], "result": initialize(params)}).encode())
        if method not in ("session/new", "session/resume") and params.get("sessionId") not in workers:
            raise LookupError(f"No session for {method}")
        writer = await worker(params.get("sessionId", ""), params.get("cwd"), out)
        writer.write(chat.line({"type": "acp", "message": message}).encode())
    except Exception as e:
        if "id" in message:
            out(chat.line({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32603, "message": str(e)}}).encode())


async def serve() -> None:
    """Be the agent of the client on standard input and output until it is done."""
    client = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # whatever else is printed, here or by a worker, must not reach the client as protocol
    try:
        reader = await lines()
        async with asyncio.TaskGroup() as routing:
            while line := await reader.readline():
                routing.create_task(route(json.loads(line), lambda line: client.write(line) and client.flush()))
    finally:
        running = list(workers.values())
        for process, _, _ in running:
            process.stdin.close()  # the workers end by themselves
        await asyncio.gather(*(relay for _, _, relay in running))
        client.close()


@command("acp", "Be an agent of the Agent Client Protocol on standard input and output; a client starts this")
async def acp(args: str) -> None:
    if box.on_terminal() or session.captured.get() is not None:
        raise RuntimeError("acp is started by an ACP client, which talks to it; it is not for a terminal")
    await (work() if args == "worker" else serve())
