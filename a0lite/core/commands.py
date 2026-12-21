"""Commands: `/name args` in the interactive session, `a0lite name args` from a shell."""

import inspect
import shlex
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Callable

from core.extensions import after, extensible


@dataclass
class Command:
    name: str
    description: str
    run: Callable[[str], Any]  # sync or async, receives the argument string, returns an exit code or None
    aliases: tuple[str, ...] = ()
    options: dict[str, str] = field(default_factory=dict)  # what its first argument may be, each with what it does: offered where a command is typed
    _extras: dict[str, Any] = field(default_factory=dict)  # free space for extensions


@extensible
def list_commands() -> dict[str, Command]:
    """All commands by name. Extensions add theirs to the result."""
    return {}


def command(name: str, description: str, *aliases: str, options: dict[str, str] | None = None):
    """Register the decorated `fn(args: str)` as a command by extending list_commands."""

    def register(fn: Callable[[str], Any]) -> Callable[[str], Any]:
        cmd = Command(name, description, fn, aliases, options or {})

        @after("core.commands.list_commands")
        @wraps(fn)
        def add(call):
            call.result[name] = cmd

        return fn

    return register


def literal(text: str) -> str:
    """Unquote one whole free-text argument, never split prose or interpret shell syntax in it."""
    if text.startswith("-- "):
        return text[3:]
    if len(text) > 1 and text[0] in "\"'" and text[-1] == text[0]:
        try:
            words = shlex.split(text)
        except ValueError:
            return text
        if len(words) == 1:
            return words[0]
    return text


@extensible
def find(name: str) -> Command | None:
    """Command with this name or alias."""
    commands = list_commands()
    return commands.get(name) or next((c for c in commands.values() if name in c.aliases), None)


@extensible
async def run(line: str) -> Any:
    """Run a command line such as `help` or `/init`. Returns the command's exit code."""
    name, _, args = line.strip().partition(" ")
    if not (cmd := find(name.lstrip("/-"))):
        raise LookupError(f"Unknown command: {name}")
    result = cmd.run(args.strip())
    return await result if inspect.isawaitable(result) else result
