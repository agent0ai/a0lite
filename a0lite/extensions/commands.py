"""Built-in commands."""

import atexit
import os
import sys
from pathlib import Path

from core import config, paths, ui
from core.commands import command, list_commands
from core.extensions import Call, after, extensible

from . import agent, header, session
from . import input as box


@after("core.commands.list_commands", order=1000)  # behind all that add theirs
def sort(call: Call) -> None:
    """Commands are listed in alphabetical order wherever they are listed."""
    call.result = dict(sorted(call.result.items()))


@command("help", "List commands", "?")
def help(args: str) -> None:
    ui.write("""Launch options before the command
  --chat=<id>                  Use the running chat or load it from disk
  --session=<id>               Target a running session only
  --config='{"model":"..."}'   Override settings for this process
  --isolated                   Save overrides, settings and secrets in the chat""")
    for cmd in list_commands().values():
        names = ", ".join("/" + name for name in (cmd.name, *cmd.aliases))
        ui.write(f"  {ui.paint(f'{names:<20}', 'highlight')} {cmd.description}" + f" [{' | '.join(cmd.options)}]" * bool(cmd.options))


@command("init", "Custom config for this dir", options={"shared": "Put the config into the dir itself, to share with the project"})
def init(args: str) -> None:
    if args not in ("", "shared"):
        raise ValueError("It is init, or init shared")
    home = Path.cwd() / ".a0lite" == paths.HOME  # the home folder: its config is the global one
    if home and args:
        raise FileExistsError(f"{paths.HOME} is A0 Lite's own folder. Config files of this directory are stored in {paths.personal()}")
    root = Path.cwd() / ".a0lite" if args else paths.personal(*[Path.cwd()] * (not home))
    for name in ("extensions", "skills"):
        (root / name).mkdir(parents=True, exist_ok=True)
    paths.hierarchy.cache_clear()
    if args:
        paths.set_trust(Path.cwd(), True)  # the user's own folder needs no question
    rows = [f"Directory specific configuration initialized for {Path.cwd()}.", f"Config files stored in {root}", "Current configs hierarchy:"]
    agent.note(f"/init {args}".strip(), "\n".join(rows + [f" - {row}" for row in header.hierarchy()]))


@command("cleanup", "Delete old A0 Lite files such as chats: cleanup <days>, 7 by default")
async def tidy(args: str) -> None:
    if args and not args.isdigit():
        raise ValueError("It is cleanup, or cleanup <days>")
    days = int(args or 7)
    label = f"Delete A0 Lite files older than {days} days? This does not mean projects or other files created by the agent, only history, caches etc."
    if not box.asking() or await box.run(box.Box(label=label, choices=[("delete", ""), ("cancel", "")])) == "delete":
        cleanup(days)


@extensible
def cleanup(days: int) -> None:
    """Delete what A0 Lite keeps and nobody used for this many days. Empty: whoever keeps files deletes
    its own in an `@after`, and says what it deleted."""


@extensible
def shutdown(reloading: bool) -> None:
    """Release process resources on exit and before a reload replaces the process."""


atexit.register(shutdown, False)


@command("reload", "Restart A0 Lite and load extensions again", "restart")
@extensible
def reload(args: str) -> None:
    """Replace the process by a new one, started with these arguments: `chat.py` gives those that resume the chat."""
    if args or session.server:
        restart([args] if args else [], resume=True)


@extensible
def restart(argv: list[str], *, resume: bool = False) -> None:
    """Restart with the given arguments, optionally in the current session."""
    shutdown(True)
    os.execve(sys.executable, [sys.executable, sys.argv[0], *argv], config.started)


@command("exit", "Exit A0 Lite", "quit")
def exit(args: str) -> None:
    sys.exit()
