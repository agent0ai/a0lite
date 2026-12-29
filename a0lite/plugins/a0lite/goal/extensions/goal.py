"""`/goal`: an objective the agent keeps working on.

While the goal is active the agent is asked again after each turn without pending work, with `prompts/goal.md`, until the
goal rests: the agent finishes it, fails it or pauses it from its own shell, or the user does.
"""

import time

from core import config, kernel, ui
from core.commands import command, literal
from core.extensions import Call, after, before, extensible

from extensions import agent, background, chat, session, steer, wait
from extensions import input as box
from extensions.statusline import Item

RESTS = {"pause": "paused", "finish": "finished", "fail": "failed"}  # what the agent or the user ends the work with
WORDS = (*RESTS, "resume", "clear", "edit")  # the whole argument is one of them, or it is the text of a goal
OPTIONS = {
    "pause": "Let the goal rest until it is resumed",
    "resume": "Work on the goal again",
    "finish": "The goal is reached",
    "fail": "The goal cannot be reached",
    "edit": "Put the goal into the input box to change it",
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


def limit() -> int:
    return config.load().get("goal", {}).get("limit", LIMIT)


def describe() -> str:
    return f"Goal {goal()['state']}: {goal()['text']}" if goal() else "No goal"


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
    if goal().get("state") != "active" or wait.timer or steer.waiting or steer.queued:
        return
    if idle >= STALLED or rounds >= limit():
        put("paused")
        why = "no progress" if idle >= STALLED else f"{limit()} rounds"
        return ui.write(f"Goal paused after {why}. It goes on with /goal resume.")
    rounds += 1
    idle += 1
    ui.write(ui.paint(f"Goal round {rounds}", "muted"))
    chat.start(kernel.answer(config.prompt("goal").replace("{goal}", goal()["text"])), turn=True)


@after("extensions.agent.turn")
def watch(call: Call) -> None:
    """An interrupted or failed turn pauses the goal."""
    if call.exception and goal().get("state") == "active":
        put("paused")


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
    text, state = goal().get("text", ""), goal().get("state", "")
    short = " ".join(text.split())[:30] + "…" * (len(text) > 30)
    call.result["goal"] = Item(text and f"◎ {state.capitalize()}: {short}", "Goal")


@command("goal", "Keep the agent working on a goal: goal <text>", options=OPTIONS)
def set_goal(args: str = "") -> None:
    word, amount = args.strip(), args.strip().removeprefix("limit ").strip()
    if not chat.meta:
        raise RuntimeError("There is no chat to give a goal outside a session")
    if not word:
        return ui.write(describe())
    if word.startswith("limit ") and amount.isdigit():
        config.save({"goal": {"limit": int(amount)}})
        return agent.note(f"/goal {word}", f"A goal is paused after {amount} rounds in a row")
    if word in WORDS and not goal():
        raise RuntimeError("There is no goal")
    if word == "edit":  # the goal comes into the input box as the command that sets it
        if session.local():
            box.boxes[0].edit(0, len(box.boxes[0].text), "/goal " + goal()["text"])
            box.draw(box.boxes[-1])
        return None
    if word not in (*RESTS, "clear"):  # a text is a new goal; it and a resumed one are worked on from now
        reset()
        put("active", "" if word == "resume" else literal(word))
    else:
        put(RESTS.get(word, ""))
    agent.note(f"/goal {word}", describe() if goal() else "Goal cleared")
    if not kernel.busy():
        ask()
