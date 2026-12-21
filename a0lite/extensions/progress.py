"""Progress: the work of the model, written as it happens, over one line that says where it stands.

A reply of the model goes into the scrollback line by line as it arrives, a row per tool call when
the call ends, or as much of a call as `/verbosity` asks for. What is not whole yet, the last line of a reply or a step that runs, changes above the
input box, and under it the line: what the model does now, the model, the time taken and the tokens sent and
received. The line is written once, when the response ends, with how it ended.
"""

import asyncio
import shutil
import time

from core import config, kernel, ui
from core.commands import command
from core.extensions import UNSET, Call, after, before, extensible

from . import chat, markdown, tools
from . import input as box
from .tools import Step

SHINE = (3, 12, 10)  # of the light that runs over what the model does now: characters from its middle to its edge,
# characters it moves in a second, and characters of rest between two runs
ENDS = {  # how a response ended, and with "Paused" where one stands still
    "Done": ("✔", "primary"),
    "Interrupted": ("■", "primary"),
    "Failed": ("▲", "error"),
    "Paused": ("‖", "primary"),
}
BEAT = 1.6  # seconds of a heartbeat, the glow of a running step: two beats in its first half, then rest
ICONS = {True: ("⬢", "success"), False: ("⬢", "error"), None: ("⬢", "highlight")}  # how a step ended; None: it goes on
SLOW = 10  # seconds from which a step's time is shown
MODES = {  # how much of a tool call is shown, from the least to the most
    "minimal": "No tool calls, only what the model does now",
    "compact": "A mark per tool call, in one row",
    "default": "A row per tool call, with what it runs",
    "preview": "The row and the first lines of the output",
}
PEEK = 5  # lines of a step's output that `preview` shows
WIDE = 400  # characters of a line that are kept for a row that is cut: more than a window shows


steps: list[Step] = []  # the ones that run
marks: list[Step] = []  # in `compact`, the ones that ended and are not written yet: their row of marks still grows
together = [0, 0]  # the steps that were started together: how many they are, and how many of them are written
reply = ""  # of the reply that is arriving, what is not written yet
partial = False  # whether a reply is arriving
fenced = False  # whether what is written of it ends inside a code block
doing = ""  # what the model does now, such as "Thinking"; empty while it waits for its steps
tail = "blank"  # how the output ends: with a "blank" line, a "step", a "reply" that goes on, or something "other"
model = ""
started = 0.0
held = 0.0  # when the response came to stand still, as paused: that time is not counted
tokens = [0, 0, 0]  # in this response: requests to the model, tokens sent, tokens received
last_outcome = ""  # how the last response ended
ticker: asyncio.Task | None = None
works = 0  # of the model that run, one inside the other: the outermost is the response


def span(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


@extensible
def tint(step: Step, text: str) -> str:
    """What is shown of a step's text, in its colors: here muted. A tool that knows what its text is colors the parts."""
    return ui.paint(text, "muted")


def lit(color: str, light: float) -> str:
    """The SGR codes of a color of `ui.COLORS`, moved toward white by `light`, 0 to 1."""
    kind, _, parts = ui.COLORS[color].partition(";2;")  # only a color given as red, green and blue can be moved
    return f"{kind};2;" + ";".join(str(round(int(part) + (255 - int(part)) * light)) for part in parts.split(";")) if parts else kind


@extensible
def shine(text: str, now: float) -> str:
    """Text in bold highlight with a light running over it from left to right, as over metal: strongest in its middle."""
    reach, speed, rest = SHINE
    at = now * speed % (len(text) + 2 * reach + rest) - reach  # the middle of the light: it comes in, leaves, and rests
    return "".join(ui.paint(char, lit("highlight", max(0, 1 - abs(index - at) / reach)), bold=True) for index, char in enumerate(text))


@extensible
def glow(now: float) -> str:
    """The mark of a step that runs: the hexagon in blue, lit toward white and fading back, twice and then at rest."""
    beat = now % BEAT / BEAT * 4  # the first two quarters are the beats
    light = 0.6 * (1 - beat % 1) ** 2 if beat < 2 else 0  # lit at once, most of the way to white, fading ever slower
    return ui.paint("⬢", lit("blue", light))


@extensible
def mode() -> str:
    """How much of a tool call is shown, one of MODES: `verbosity` in the config."""
    found = config.load().get("verbosity")
    return found if found in MODES else "default"


def mark(step: Step) -> str:
    """The state of a step: the hexagon, glowing while the step runs, then in the color of how it ended."""
    return glow(time.monotonic()) if step.took is None else ui.paint(*ICONS[step.ok])


def clock(step: Step) -> str:
    """The time a step takes or took, once that is SLOW."""
    took = time.monotonic() - step.began if step.took is None else step.took
    return span(took) if took >= SLOW else ""


@extensible
def row(step: Step) -> str:
    """A step as one row: its state, its text as `tint` colors it, cut where the window ends, and behind it its time once that is SLOW."""
    took = clock(step)
    return f"{mark(step)} {tint(step, step.text[:WIDE])}{ui.CUT}" + ("  " + ui.paint(took, "muted")) * bool(took)


def place(step: Step) -> tuple[int, int]:
    """Where a step stands among those started together, and how many they are: as it ended, or as it runs now."""
    return step._extras.get("progress.place") or (together[1] + steps.index(step), together[0])


@extensible
def dots(shown: list[Step], width: int) -> list[str]:
    """Steps as marks side by side, each with its time behind it once that is SLOW, in as many rows as they need.

    A line in place of the space joins the steps started together, and leads the row their group goes on in.
    """
    rows, room = [], 0
    for step in shown:
        took, (at, count) = clock(step).replace(" ", ""), place(step)
        joined = count > 1 and at > 0
        if room < 2 + len(took):
            rows.append("")
            room = width + (not joined)  # the first mark of a row has nothing before it, unless its group goes on there
        lead = ui.paint("─", "muted") if joined else " " * bool(rows[-1])
        rows[-1] += lead + mark(step) + ui.paint(took, "muted") * bool(took)
        room -= 2 + len(took)
    return rows


@extensible
def peek(step: Step) -> list[str]:
    """The first PEEK lines of a step's output as muted rows under its row: `└` leads the first, `…` the last when more follow."""
    lines = step.output.strip("\n").splitlines()
    leads = ["└", *" " * (PEEK - 2), "…" if len(lines) > PEEK else " "]
    clean = ["".join(char for char in line.expandtabs() if char.isprintable()) for line in lines[:PEEK]]
    return [ui.paint(lead + line[:WIDE], "muted") + ui.CUT for lead, line in zip(leads, clean)]


def width() -> int:
    return max(1, shutil.get_terminal_size().columns - 2)  # a column of padding on each side


@extensible
def line(text: str, final: bool = False) -> str:
    """The line of the response: `text` is what the model does now, with a light running over it, or with `final`
    how the response ended, behind the mark of that end in `ENDS`, and the time of day when it did."""
    if final or text in ENDS:
        icon, color = ENDS.get(text, ("✻", "highlight"))
        head = ui.paint(f"{icon} {text}", color, bold=True)
    else:
        head = shine(text + "...", time.monotonic())
    facts = [time.strftime("%H:%M") * final, model, span((held if doing in ENDS else time.monotonic()) - started)]
    requests, sent, received = tokens
    if requests:
        facts.append(f"↻{ui.number(requests)}")
    if sent or received:
        facts.append(f"↑{ui.number(sent)} ↓{ui.number(received)}")
    return f"{head} {ui.paint(' '.join(filter(None, facts)), 'muted')}"


@extensible
def rows() -> list[str]:
    """What still changes, as lines: the running steps, the arriving reply, and last the line of the response."""
    if not ticker:
        return []
    shown = mode()
    calls = dots(marks + steps * (shown == "compact"), width())
    if shown in ("default", "preview"):
        calls += [bracket(together[1] + at) + row(step) for at, step in enumerate(steps)]
    lines = calls + [""] * bool(calls and reply) + render(reply) * bool(reply)
    apart = tail != "blank" and not (calls and tail == "step") and tail != "reply"  # no gap between steps, none in a reply
    return [""] * apart + lines + [""] * bool(lines) + [line(doing or "Working")]


def update() -> None:
    """Draw what changes again; of more than the terminal has room for, the end."""
    box.live[:] = rows()[-max(3, shutil.get_terminal_size().lines - 12) :]
    if box.boxes:
        box.draw(box.boxes[-1])


def source(text: str) -> str:
    """Part of a reply as markdown that reads by itself behind what is written of the reply."""
    apart = tail == "reply" and not fenced and text.lstrip(" ").startswith(("|", "```"))  # a block right under a written row of the reply
    return "\n" * apart + "```\n" * fenced + text


def render(text: str) -> list[str]:
    """Part of a reply as rows for the window as it is now."""
    return [*markdown.render(source(text), width())]


def put(lines: list[str], kind: str, mark: str = "") -> None:
    """Write lines that are whole as output, laid out as `mark` says; `kind` is what `tail` is after them. A "blank" line ends a reply."""
    global tail
    if marks:  # their row is whole: something follows it
        ended = dots(marks, width())
        marks.clear()
        put(ended, "step")
    apart = tail not in ("blank", "reply") and (kind, tail) != ("step", "step")
    tail = kind
    box.live[:] = rows()  # as it is under the new rows: the output draws it
    tail = "blank"  # spacing for this write is already handled here
    ui.write("\n" * apart + "\n".join(lines + [""] * (kind == "blank")), mark=mark * bool(lines))
    tail = kind


def flow() -> None:
    """Write what is whole of the arriving reply: its lines that ended, but no empty lines at the end,
    which the end of the reply drops, no rows of a table, whose columns depend on the rows to come,
    and not the end of a code block, which is set apart from what follows it."""
    global reply, fenced
    lines = reply.split("\n")[:-1]
    inside = fenced ^ sum(line.lstrip().startswith("```") for line in lines) % 2 == 1
    while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith(("|", "```")) and not inside):
        inside ^= lines.pop().lstrip().startswith("```")
    if lines:
        text = "\n".join(lines)
        piece, reply, fenced = source(text), reply[len(text) + 1 :], inside
        put([piece], "reply", "md")


@before("core.ui.write")
def wrote(call: Call) -> None:
    global tail
    if call.result is UNSET:  # it reaches the screen
        text = call.args[0] if call.args else call.kwargs.get("text", "")
        if tail == "step" and text and not text.startswith("\n"):
            call.args = ("\n" + text, *call.args[1:])
            call.kwargs.pop("text", None)
        tail = "blank" if not text or text.endswith("\n") else "other"


@after("extensions.input.echo")
def echoed(call: Call) -> None:
    global tail
    tail = "blank"  # an input in the scrollback has an empty line under it


@after("extensions.input.trace")
def traced(call: Call) -> None:
    global tail
    tail = "other"  # what the command wrote stands under its echo


async def animate() -> None:
    while True:
        await asyncio.sleep(0.1)
        flow()
        update()


@extensible
def status() -> str:
    """The response's activity, independent of the current step."""
    if ticker:
        return "Paused" if doing == "Paused" else "Working"
    return "Failed" if last_outcome == "Failed" else "Idle"


@extensible
def begin() -> None:
    """A response starts, and its clock runs."""
    global ticker, started
    started, tokens[:] = time.monotonic(), [0, 0, 0]
    ticker = asyncio.create_task(animate())


@extensible
def state(text: str) -> None:
    """Say what the model does now, such as "Thinking"; nothing with an empty text. The model is the one in use then."""
    global doing, started, held, model
    now, model = time.monotonic(), config.load().get("model", "").rpartition("/")[2]
    started += (now - held) * (doing in ENDS)  # the clock stood still meanwhile
    doing, held = text, now
    update()


@extensible
def stream(text: str) -> None:
    """A piece of a reply arrived. It is written or drawn with the next redraw, so at most ten times a second."""
    global doing, reply, partial
    doing, reply = "Writing", reply + (text if partial else text.lstrip())
    partial = bool(reply)


@extensible
def calling() -> None:
    """A piece of a tool call arrived: the model writes, though none of it is shown."""
    global doing
    doing = "Writing"


@extensible
def count(usage: dict) -> None:
    """A request to the model was answered: count it, and the tokens the provider counted for it."""
    tokens[0] += 1
    tokens[1] += usage.get("prompt_tokens", 0)
    tokens[2] += usage.get("completion_tokens", 0)


@extensible
def say(text: str) -> None:
    """A reply of the model is over: write it, or what is not written of the one that arrived."""
    global reply, partial, fenced
    rest = reply.rstrip() if partial else text.strip()  # an empty line above what `flow` left stays
    piece = [source(rest)] * bool(rest)  # nothing is left of a reply that `flow` wrote to its end
    reply, partial, fenced = "", False, False
    put(piece, "blank", "md")


@extensible
def start(step: Step) -> None:
    """A step runs from now on."""
    steps.append(step)
    update()


@extensible
def group(count: int) -> None:
    """The next `count` steps run at the same time: a bracket holds their rows together."""
    together[:] = [count, 0]


def bracket(at: int, under: bool = False) -> str:
    """The piece of the bracket beside the row at this place in the group, or with `under` beside the rows under it;
    nothing beside a step that runs alone.

    It stands in the column of padding in front of the row, which the backspace gives up.
    """
    if together[0] < 2:
        return ""
    last = at == together[0] - 1
    return "\b" + ui.paint((" " if last else "│") if under else "┌" if at == 0 else "└" if last else "│", "muted")


@extensible
def finish(step: Step, ok: bool | None) -> None:
    """A step ended, well or not, and is written as `mode` says; with None it is left going on."""
    steps.remove(step)
    shown, at = mode(), together[1]
    step._extras["progress.place"] = (at, together[0])
    if shown == "compact":
        marks.append(step)
    elif shown != "minimal":
        under = peek(step) * (shown == "preview")
        put([bracket(at) + row(step), *(bracket(at, True) + line for line in under)], "step")
    together[1] += 1


@extensible
def end(outcome: str = "Done") -> None:
    """The response is over: its line is written with how it ended, under the steps that still ran."""
    global ticker, last_outcome
    if not ticker:
        return
    ticker.cancel()
    for step in steps[:]:  # cut short
        tools.finish(step, False)
    ticker = None
    last_outcome = outcome
    state("")
    if partial:  # a reply that was cut off stays as far as it came
        say("")
    put([line(outcome, final=True)], "other")


@before("extensions.agent.work")
def began(call: Call) -> None:
    global works
    works += 1
    if works == 1 and (chat.interactive or not kernel.busy()):  # non-interactive sessions supply their own output
        begin()


@after("extensions.agent.work")
def ended(call: Call) -> None:
    global works
    works -= 1
    if works:
        return
    failed = "Interrupted" if isinstance(call.exception, asyncio.CancelledError) else "Failed"
    end(failed if call.exception else "Done")


@after("extensions.tools.start")
def started(call: Call) -> None:
    if ticker:
        start(call.result)


SHOWN = {"agent.state": state, "agent.stream": stream, "agent.count": count, "agent.say": say}
SHOWN |= {"tools.group": group, "tools.finish": finish, "llm.calling": calling}
for target, show in SHOWN.items():  # what the agent and its tools tell is shown, of a response that began
    after(f"extensions.{target}")(lambda call, show=show: ticker and show(*call.args, **call.kwargs))


@command("verbosity", "How much of a tool call is shown", "verbose", options=MODES)
async def verbosity(args: str) -> None:
    if not args and not box.asking():
        return ui.write(mode())
    pick = [*MODES].index(mode())
    if not (chosen := args.strip() or await box.run(box.Box(label="Verbosity", choices=[*MODES.items()], pick=pick))):
        return None
    if chosen not in MODES:
        raise ValueError(f"No verbosity {chosen}. They are: {' '.join(MODES)}")
    config.save({"verbosity": chosen})
    if box.typed.get():  # picked in the dialog too, the echo says which
        box.typed.set(f"/verbosity {chosen}")
    ui.write(f"Verbosity changed to {chosen}: applies from the next tool call")
