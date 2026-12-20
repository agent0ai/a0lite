"""Skills from config roots, .agents and plugins, read once at boot."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from core import config, paths, plugins
from core.extensions import Call, after, before, extensible

from . import agent


@dataclass
class Skill:
    path: Path  # of its SKILL.md
    title: str
    description: str
    _extras: dict = field(default_factory=dict)  # for extensions, keys start with the extension's name


skills: dict[str, Skill] = {}  # by folder name, filled at boot
DESCRIPTION = 500  # characters of a description that are kept


def frontmatter(text: str) -> dict[str, str]:
    """The `key: value` pairs between the `---` lines a markdown file starts with; indented lines continue a value."""
    found, key = {}, ""
    for line in text.split("---", 2)[1].splitlines() if text.startswith("---") else ():
        if line[:1].isspace() and key:
            found[key] += " " + line
        elif ":" in line:
            key, _, value = line.partition(":")
            found[key] = "" if re.fullmatch(r"\s*[>|][+-]?\s*", value) else value  # a block marker is not text
    return {key.strip(): " ".join(value.split()).strip("\"'") for key, value in found.items()}


@extensible
def discover() -> dict[str, Skill]:
    """Top-level skills by folder name. Closer roots win over farther ones and plugins."""
    folders = plugins.folders("skills") + [root / "skills" for root in reversed(paths.roots(skills=True))]
    found = {}
    for file in (file for folder in folders for file in sorted(folder.glob("*/SKILL.md"))):
        meta = frontmatter(file.read_text(encoding="utf-8"))
        if meta.get("disable-model-invocation", "").lower() == "true":
            found.pop(file.parent.name, None)  # a closer hidden skill also hides the farther copy
            continue
        title, description = meta.get("name") or file.parent.name, meta.get("description", "")[:DESCRIPTION]
        found[file.parent.name] = Skill(file, title, description)
    return found


@extensible
def listing() -> str:
    """The skills as text for the system prompt, one per line: path of the SKILL.md, title, description."""
    return "\n".join(f"{skill.path} | {skill.title} | {skill.description}" for skill in skills.values())


@after("extensions.agent.sections")
def prompt(call: Call) -> None:
    if skills:
        call.result["skills"] = config.prompt("skills").replace("{skills}", listing())


@before("core.kernel.run")
def load(call: Call) -> None:
    skills.update(discover())
