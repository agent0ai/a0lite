"""Kernel: boots extensions and dispatches. Everything else is an extension."""

import asyncio
import sys

from core import commands, extensions, ui
from core.extensions import extensible


def main() -> None:
    argv = sys.argv[1:]
    try:
        sys.exit(asyncio.run(extensions.load(argv) or run(argv)))
    except (ValueError, OSError) as error:
        ui.fail(error)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)


turn: asyncio.Task | None = None  # the message that is being answered, or was last


@extensible
async def run(argv: list[str]) -> int | None:
    """`a0lite command args` runs one command and exits with its code; bare `a0lite` is interactive."""
    if not argv:
        return await session()
    try:
        return await commands.run(" ".join(argv))
    except Exception as e:  # reported as in a session, without the traceback
        ui.fail(e)
        return 1


@extensible
async def session() -> None:
    """The interactive session: it starts, then every input is handled until there is no more."""
    await start()
    while (text := await ui.read()) is not None:
        await attempt(text)


@extensible
async def answer(text: str) -> asyncio.Task:
    """Serialize literal messages. The returned task carries the answer or its exception."""
    global turn
    while busy():
        await asyncio.wait([turn])
    turn = task = asyncio.create_task(message(text))
    await answered()
    return task


@extensible
def busy() -> bool:
    """Whether a message is being answered."""
    return turn is not None and not turn.done()


@extensible
async def attempt(text: str) -> None:
    """Handle one input; what it raises is written as an error and the session goes on."""
    try:
        await handle(text)
    except Exception as e:
        ui.fail(e)


@extensible
async def answered() -> None:
    """Wait until the message is answered, so inputs are handled one after another.

    A reader that can read during an answer skips this; commands then run while the answer is made.
    """
    await asyncio.wait([turn])


@extensible
async def start() -> None:
    """The interactive session begins."""


@extensible
async def handle(text: str) -> None:
    """Dispatch one user input."""
    if text.startswith("/"):
        await commands.run(text)
    else:
        task = await answer(text)
        if task.done() and not task.cancelled():
            task.result()


@extensible
async def message(text: str) -> None:
    """The user said something to the agent."""
