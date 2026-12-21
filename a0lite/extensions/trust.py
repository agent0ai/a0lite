"""Trust: use project instructions, config and skills only with the user's consent."""

import sys

from core import paths, ui
from core.commands import command
from core.extensions import UNSET, Call, before

from . import commands
from . import input as box


@before("core.kernel.run", order=1)  # before opening the chat
async def ask(call: Call) -> None:
    """The project folders that were not decided on yet are asked about, all in one question, or named where nobody can be asked."""
    argv = call.args[0]
    if call.result is not UNSET or "".join(argv[:1]).lstrip("/-") == "trust" or not (new := [d for d in paths.projects() if paths.trust(d) is None]):
        return
    if not box.asking():
        return ui.write(f"Not trusted yet, so not used: {', '.join(map(str, new))}. `{paths.COMMAND} trust` accepts.", error=True)
    label = "\n".join(["Trust these folders? AGENTS.md and .agents/skills instruct the agent. .a0lite can run code.", *(f"  {d}" for d in new)])
    choices = [("trust", "Use their instructions, extensions, skills and settings"), ("skip", "Go on without them")]
    answer = await box.run(box.Box(label=label, choices=choices))
    for project in new if answer else ():  # left without an answer: asked again next time
        paths.set_trust(project, answer == "trust")
    if answer == "trust":
        commands.restart(sys.argv[1:])  # what was asked for starts again, with the folders in use


@command("trust", "Use this project's AGENTS.md, .a0lite and .agents/skills", options={"off": "Take the trust back"})
def trust(args: str) -> None:
    if args not in ("", "off"):
        raise ValueError("Usage: trust [off]")
    if not (projects := paths.projects()):
        raise LookupError("No AGENTS.md, .a0lite or .agents/skills here or in a folder above")
    for project in projects:
        paths.set_trust(project, args != "off")
        ui.write(f"{'Not trusted' if args == 'off' else 'Trusted'}: {project}")
    if box.boxes:  # in a session: it starts again with what changed
        commands.reload("")
