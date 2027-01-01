"""`/goal`: an objective the agent keeps working on.

While the goal is active the agent is asked again after each turn without pending work, with `prompts/goal.md`, until the
goal rests: the agent finishes it, fails it or pauses it from its own shell, or the user does.
"""

import time

from core import config, kernel, ui
from core.commands import command, literal
from core.extensions import Call, after, before, extensible

from extensions import agent, background, chat, paste, steer, wait
from extensions import input as box
from extensions.statusline import Item

RESTS = {"pause": "paused", "finish": "finished", "fail": "failed"}  # what the agent or the user ends the work with
WORDS = (*RESTS, "resume", "clear", "edit")  # commands that need an existing goal
OPTIONS = {
    "status": "Show the goal and its state",
    "set": "Set or replace the goal: set <text>",
    "pause": "Let the goal rest until it is resumed",
    "resume": "Work on the goal again",
    "finish": "The goal is reached",
    "fail": "The goal cannot be reached",
    "edit": "Edit the goal text",
    "clear": "Take the goal away",
    "limit": "Rounds in a row after which the goal is paused: limit <rounds>",
}
LIMIT = 50  # rounds in a row, unless `goal.limit` in the config says otherwise
STALLED = 2  # rounds in a row without a tool call that pause the goal
rounds = 0  # asked in a row since the goal was set or resumed
idle = 0  # consecutive rounds started since the last tool call


def goal() -> dict:
    """The goal of the chat, empty without one."""
    return chat.meta.get("goal", {})


def unfinished() -> bool:
    return goal().get("state") not in (None, "finished")


def limit() -> int:
    return config.load().get("goal", {}).get("limit", LIMIT)


def preview() -> str:
    return paste.preview(goal().get("text", ""), 30)


def describe(*, compact: bool = False) -> str:
    if not goal():
        return "No goal"
    text = preview() if compact else goal()["text"]
    return f"Goal {goal()['state']}: {text}"


def finished() -> str:
    return f"Goal finished in {chat.age(goal().get('elapsed', 0))}"


def reset() -> None:
    global rounds, idle
    rounds = idle = 0


@extensible
def put(state: str, text: str = "") -> None:
    """Give the goal a state; "" takes the goal away. It is kept with the chat."""
    current = {"text": text} if text else goal().copy()
    if state == "active" and "started" not in current:
        current["started"] = time.time() - current.pop("elapsed", 0)
    elif state != "active" and "started" in current:
        current["elapsed"] = max(0, time.time() - current.pop("started"))
    chat.update("goal", dict(current, state=state) if state else None)
    box.refresh()


@after("extensions.tools.run")
def progress(call: Call) -> None:
    global idle
    idle = 0


@extensible
def ask() -> None:
    """Have the agent work on the goal for another round: when it is active, and nothing else is going on or comes first."""
    global rounds, idle
    if goal().get("state") != "active" or wait.timer or steer.waiting:
        return
    if idle >= STALLED or rounds >= limit():
        put("paused")
        why = "no progress" if idle >= STALLED else f"{limit()} rounds"
        return ui.write(f"Goal paused after {why}. It goes on with /goal resume.")
    rounds += 1
    idle += 1
    ui.write(ui.paint(f"Goal round {rounds}", "muted"))
    chat.start(kernel.answer(config.prompt("goal").replace("{goal}", goal()["text"])), turn=True)


@before("extensions.agent.turn")
def remember(call: Call) -> None:
    call._extras["goal.previous"] = goal()


@after("extensions.agent.turn")
def watch(call: Call) -> None:
    """An interrupted or failed turn pauses the goal."""
    if goal().get("state") == "finished" and goal() != call._extras["goal.previous"]:
        return ui.write(ui.paint(finished(), "muted"))
    if call.exception and goal().get("state") == "active":
        put("paused")


@after("extensions.steer.queue_held")
def hold(call: Call) -> None:
    if unfinished():
        call.result = True


@before("extensions.steer.advance")
def resume(call: Call) -> None:
    """The queue can end with a command instead of a turn. Background results wake the agent themselves."""
    if goal().get("state") == "active" and not background.pending():
        ask()


@after("extensions.progress.line")
def duration(call: Call) -> None:
    started = goal().get("started")
    if started is not None and not call.exception:
        call.result += " " + ui.paint("◎" + chat.age(max(0, time.time() - started)), "muted")


@after("extensions.statusline.items", order=1)  # behind the title
def show(call: Call) -> None:
    text = preview()
    call.result["goal"] = Item(text and f"◎ {goal()['state'].capitalize()}: {text}", "Goal")


@command("goal", "Keep the agent working on a goal: goal <text>", options=OPTIONS)
async def set_goal(args: str = "") -> None:
    if not chat.meta:
        raise RuntimeError("There is no chat to give a goal outside a session")
    word = args.strip()
    if word in ("", "status"):
        return ui.write(describe())
    action, _, value = word.partition(" ")
    value = value.strip()
    if action == "limit" and value.isdigit():
        config.save({"goal": {"limit": int(value)}})
        return agent.note(f"/goal {word}", f"A goal is paused after {value} rounds in a row")
    if word in WORDS and not goal():
        raise RuntimeError("There is no goal")

    was_unfinished = unfinished()
    text = ""
    if word == "edit":
        if not box.asking():
            raise RuntimeError("Editing a goal needs an interactive session")
        current = goal()["text"]
        text = await box.run(box.Box(current, label="Edit goal", cursor=len(current)))
        if not text or not text.strip() or text == current:
            return
    elif word not in WORDS:
        if action != "set" and was_unfinished:
            raise RuntimeError("A goal already exists. Use 'goal' to inspect it or 'goal set <text>' to replace it.")
        text = paste.expand_text(literal(value if action == "set" else word))
        if not text.strip():
            raise RuntimeError("Usage: goal set <text>")

    if word in (*RESTS, "clear"):
        put(RESTS.get(word, ""))
    else:
        reset()
        put("active", text)
    result = describe(compact=True) if goal() else "Goal cleared"
    if word == "finish" and not kernel.busy():
        result = f"{finished()}: {preview()}"
    agent.note(f"/goal {word}", result)
    if not kernel.busy():
        if was_unfinished and word in ("finish", "clear"):
            steer.advance()
        elif goal().get("state") == "active":
            ask()
