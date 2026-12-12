"""`/reasoning`: how much the current model thinks, as the level its provider is sent with every request."""

from core import config, ui
from core.commands import command
from core.extensions import extensible

from . import agent, llm, params
from .input import Box, asking, run

FIELD = "reasoning_effort"  # where most providers take the level
LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
DEFAULT = "default"  # no level is sent: the model thinks as much as it does by itself
OPTIONS = {DEFAULT: "As much as the model thinks by itself"} | dict.fromkeys(LEVELS, "")  # what is offered where the command is typed


@extensible
def known() -> tuple[str, list[str]]:
    """Where the current provider takes the level, as a path of `/params`, and the levels to offer: `reasoning` of the provider in the config."""
    said = config.load()["providers"][llm.current()[0].name].get("reasoning", {})
    return said.get("field", FIELD), said.get("levels", LEVELS)


def level() -> str:
    """The level the current model is sent."""
    found = llm.current()[0].body
    for key in known()[0].split("/"):
        found = found.get(key) if isinstance(found, dict) else None
    return found or DEFAULT


@command("reasoning", "How much the model thinks: reasoning, or reasoning <level>", "thinking", "effort", options=OPTIONS)
async def reasoning(args: str) -> None:
    field, levels = known()
    if not args and not asking():
        return ui.write(level())
    choices = [(DEFAULT, OPTIONS[DEFAULT]), *((name, "") for name in levels)]
    pick = [DEFAULT, *levels].index(level()) if level() in levels else 0
    label = "Reasoning, and /reasoning <level> for a level that is not listed"
    if not (chosen := args.strip() or await run(Box(label=label, choices=choices, pick=pick))):
        return None
    value = None if chosen == DEFAULT else chosen  # nothing takes the parameter back
    for key in reversed(params.keys(field)):
        value = {key: value}
    config.save(value)
    agent.note(f"/reasoning {chosen}", f"Reasoning changed to {chosen}")
