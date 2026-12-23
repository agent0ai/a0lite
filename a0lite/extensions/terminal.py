"""The terminal tool: shell commands in a bash that stays between calls, in a pseudo-terminal of its own.

The shell's prompt is a marker no output can hold, so the end of a command and its exit code are known
and not guessed. A command that runs long or asks something does not hang the agent: control goes back
with what was printed so far, and the agent waits on, types an answer or resets the session.
"""

import asyncio
import codecs
import contextlib
import os
import re
import secrets
import shlex
import signal
import tempfile
import time
from pathlib import Path

from core import config, ui
from core.commands import command
from core.extensions import Call, after, before, extensible

from . import agent, session, steer, tools
from . import input as box
from .progress import WIDE, span
from .tools import Result, shorten, tool

SILENCE = 60
MAX_RUN = 300
QUESTION = 3
WAIT = 300
REWAIT = 900
BACKGROUND_ON_SILENCE = False
QUESTION_HINT = config.prompt("terminal-question")
SILENCE_HINT = config.prompt("terminal-silence")
TIMEOUT_HINT = config.prompt("terminal-timeout")
BACKGROUND_HINT = config.prompt("terminal-background")
SHOWN = 100  # characters of a command in the list of sessions, where no window cuts it
HEAD = "#   BG  Time      Command"  # of that list
GRACE = 3  # maximum seconds of initial output for a background command
DIALOG = re.compile(r"y/n|yes/no|:\s*$|\?\s*$", re.I)  # what a last line looks like when a program asks
ESCAPED = re.compile(r"\\u00(?:[01][0-9a-f]|7f)", re.I)
CODES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f]")

shells: dict[int, "Shell"] = {}  # by session number


def clean(text: str) -> str:
    """Terminal output as plain text: without control codes, and of a line that was redrawn only its last state."""
    return "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in CODES.sub("", text).split("\n"))


def keystrokes(text: str) -> str:
    """Add Enter to plain text only. Models sometimes double-escape control keys."""
    if text in ("^C", "^D"):
        return "\x03" if text == "^C" else "\x04"
    if ESCAPED.match(text):
        return chr(int(text[2:6], 16)) + text[6:]
    if re.search(r"[\x00-\x1f\x7f]", text):
        return text
    return text.removesuffix(r"\n") + "\n"


@extensible
def spawn(marker: str) -> tuple[list[str], dict[str, str]]:
    """What a session runs, and its environment: a bash whose prompt is `marker`, the exit code and `]`."""
    env = os.environ | {"PS1": marker + "$?]", "PS2": "", "HISTFILE": "/dev/null", "PAGER": "cat", "GIT_PAGER": "cat"}
    # Discard answers the program did not read before bash can mistake them for commands.
    env["PROMPT_COMMAND"] = "while IFS= read -rt .001 _; do :; done"
    return ["bash", "--noprofile", "--norc", "--noediting"], env


class Shell:
    """A bash in a pseudo-terminal. It is busy from a command until its prompt comes back."""

    def __init__(self) -> None:
        import pty
        import termios

        marker = f"[a0:{secrets.token_hex(4)}:"
        self.prompt = re.compile(re.escape(marker) + r"(\d+)\]$")
        with tempfile.NamedTemporaryFile(prefix="a0lite-", suffix=".sh", delete=False) as script:
            self.script = Path(script.name)
        self.raw = self.pending = self.text = ""  # output: not looked at yet, the unfinished last line, for the model
        self.busy, self.status, self.code = True, "0", None  # the first prompt ends the start
        self.turn = asyncio.Lock()  # calls to one shell take turns, in the order they came
        self.started = False  # whether its first prompt was waited for
        self.background = False  # whether the agent was promised a message when what runs here ends
        self.waited = False  # a full deadline has elapsed on this command
        self.command = ""  # kept until the result is delivered, even after the program exits
        self.since = self.last = 0.0  # command start and most recent output
        argv, env = spawn(marker)
        self.pid, self.master = pty.fork()
        if not self.pid:  # the child becomes the shell, with the pseudo-terminal as its terminal
            try:
                mode = termios.tcgetattr(0)
                mode[3] &= ~termios.ECHO  # what is typed is not printed back
                termios.tcsetattr(0, termios.TCSANOW, mode)
                termios.tcsetwinsize(0, (25, 80))
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        os.set_blocking(self.master, False)
        self.decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        self.loop = asyncio.get_running_loop()
        self.loop.add_reader(self.master, self.receive)

    def receive(self) -> None:
        try:
            data = os.read(self.master, 65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        self.last = time.monotonic()
        self.raw += self.decode(data)
        if not data:  # the shell and all that it started are gone
            self.loop.remove_reader(self.master)

    def run(self, command: str) -> None:
        self.script.write_text(command + "\n", encoding="utf-8")
        self.send(f". {shlex.quote(str(self.script))}\n")  # typed as one short line, whatever the command holds

    def send(self, text: str) -> None:
        os.write(self.master, text.encode())

    def absorb(self) -> None:
        """Take in what arrived: whole lines are kept for the model."""
        came, self.raw = self.raw, ""
        *lines, self.pending = (self.pending + came).split("\n")
        self.text = shorten(self.text + "".join(clean(line) + "\n" for line in lines))
        tail = clean(self.pending)
        if found := self.prompt.search(tail):
            self.busy, self.status, self.pending = False, found[1], tail[: found.start()]
        if len(self.pending) > tools.LIMIT:
            self.pending = shorten(self.pending)  # keep the tail, where a prompt may have begun

    def exited(self) -> int | None:
        """The exit code of the shell once it is gone."""
        if self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            self.code = os.waitstatus_to_exitcode(status) if pid else None
        return self.code

    def close(self) -> None:
        """End the shell: it is asked to hang up, which it passes on to what it started, then killed. A shell that
        waits for a command ends without telling it, so what runs in the foreground is told here, once the shell is
        gone and cannot go on with the rest of the script."""
        job = None
        with contextlib.suppress(OSError):
            job = os.tcgetpgrp(self.master)
        for sign in (signal.SIGHUP, signal.SIGKILL):
            for _ in range(20):
                if self.exited() is not None:
                    break
                os.kill(self.pid, sign)
                time.sleep(0.05)
        with contextlib.suppress(OSError):
            job and os.killpg(job, signal.SIGHUP)
        self.loop.remove_reader(self.master)
        os.close(self.master)
        self.script.unlink(missing_ok=True)


@extensible
def create_shell() -> Shell:
    """Open a persistent shell for a new terminal session."""
    return Shell()


def collect(shell: Shell, session: int, mode: str, start: float) -> Result | None:
    """Take output only when ready to hand it over, so waiting for any leaves the others untouched."""
    shell.absorb()
    tail = clean(shell.pending)
    now = time.monotonic()
    elapsed = now - start
    quiet = now - (shell.last or shell.since)
    if not shell.busy:
        ok = shell.status == "0"
        note = "[Finished]" if mode == "wait" else ""
        if not ok:
            note = f"[exit code {shell.status}]"
    elif (code := shell.exited()) is not None:
        ok = False
        note = f"[The shell exited with code {code}. The next command starts a new one.]"
    else:
        ok = None
        limit = (REWAIT if shell.waited else WAIT) if mode == "wait" else MAX_RUN
        if mode == "peek" or mode == "background" and elapsed >= GRACE:
            note = BACKGROUND_HINT.format(session=session)
        elif elapsed >= limit:
            shell.waited = shell.background = True
            note = TIMEOUT_HINT.format(session=session, minutes=limit / 60, next=REWAIT / 60)
        elif quiet >= QUESTION and DIALOG.search(tail.strip() or shell.text.strip().rpartition("\n")[2]):
            note = QUESTION_HINT.format(session=session)
        elif mode == "run" and min(elapsed, quiet) >= SILENCE:
            shell.background |= BACKGROUND_ON_SILENCE
            note = (BACKGROUND_HINT if shell.background else SILENCE_HINT).format(session=session)
        else:
            return None
        note += f" [Elapsed {span(now - shell.since)}; quiet {span(quiet)}]"
    text, shell.text, shell.pending = (shell.text + tail).strip("\n"), "", ""
    if ok is not None:
        shell.command, shell.background = "", False
    return Result(f"{text}\n{note}".strip() or "[no output]", ok)


async def follow(shell: Shell, session: int, mode: str) -> Result:
    start = time.monotonic()
    while (result := collect(shell, session, mode, start)) is None:
        await asyncio.sleep(0.05)
    return result


async def wait_any() -> str | Result:
    start = time.monotonic()
    while True:
        jobs = [(n, shell) for n, shell in shells.items() if shell.command and not shell.turn.locked()]
        if not jobs:
            return "[No terminals to wait for.]"
        notes = []
        for number, shell in jobs:
            if result := collect(shell, number, "wait", start):
                if result.ok is not None:
                    result.text = "\n".join([*notes, f"[Session {number}]", result.text])
                    return result
                notes.append(result.text)  # hand back all jobs reaching the deadline together
        if notes:
            return Result("\n".join(notes), None)
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            for _, shell in jobs:
                if not shell.turn.locked() and shell.command:
                    if steer.sending_now:
                        shell.background = True
                    elif not shell.background:
                        shell.send("\x03")
            raise


PARAMETERS = {
    "type": "object",
    "properties": {
        "command": {"type": "string"},
        "session": {"type": "integer"},
        "background": {"type": "boolean"},
        "reset": {"type": "boolean"},
    },
}


WORDS = re.compile(r"""'[^']*'?|"(?:\\.|[^"\\])*"?|&&|[^\s|;&()'"]+|\s+|.""")  # of a command line: quoted text, words, and what parts them


def colored(text: str) -> str:
    """A command in its colors: what is run in blue, options in purple, quoted text in green, the rest muted."""
    out, lead = [], True  # lead: the next word is what is run
    for word in WORDS.findall(text):
        quoted, option = word[0] in "'\"", word[0] == "-"
        named = lead and not quoted and not option and "=" not in word and word[0] not in "|;&()"
        color = "green" if quoted else "blue" if named else "purple" if option else "muted"
        lead = word in ("|", ";", "(", "&&") or lead and (word.isspace() or "=" in word)  # behind `A=1` it still comes
        out.append(word if word.isspace() else ui.paint(word, color))
    return "".join(out)


@after("extensions.tools.title")
def title(call: Call) -> None:
    name, args = call.args
    if name == "terminal" and not args.get("command"):
        action = "Reset" if args.get("reset") else "Inspect" if args.get("background") else "Waiting for"
        target = "any session" if action == "Waiting for" and "session" not in args else f"session {args.get('session', 0)}"
        call.result = f"{action} {target}"


@after("extensions.progress.tint")
def syntax(call: Call) -> None:
    """A command in its step's row is colored."""
    step, text = call.args
    if step.tool == "terminal":
        call.result = colored(text)


@tool("terminal", config.prompt("terminal"), PARAMETERS)
async def terminal(command: str = "", session: int | None = None, background: bool = False, reset: bool = False) -> str | Result:
    reset = str(reset).lower() == "true"
    background = str(background).lower() == "true"
    if session is None and not (command or background or reset):
        return await wait_any()
    session = 0 if session is None else int(str(session))
    while True:
        if session not in shells:
            if not command:
                return "[The session was reset.]" if reset else "[Nothing is running in this session.]"
            shells[session] = create_shell()
            reset = False
        shell = shells[session]
        async with shell.turn:
            if shells.get(session) is not shell:
                continue  # reset while queued
            if reset or not shell.command and shell.exited() is not None:
                shell.close()
                del shells[session]
                continue
            return await call(shell, session, command, background)


async def call(shell: Shell, session: int, command: str, background: bool) -> str | Result:
    """A command is a script at the shell prompt, keystrokes inside a running program."""
    if not shell.started:
        shell.since = time.monotonic()
        ready = await follow(shell, session, "run")
        if not ready.ok:
            shell.background = False
            return ready
        shell.started = True
    if shell.busy:
        shell.receive()  # take a prompt that arrived before the event loop dispatched the reader
    shell.absorb()
    if shell.command and (not shell.busy or shell.exited() is not None):
        result = await follow(shell, session, "wait")
        if command:
            result.text += "\n[Program ended. Text not sent.]"
        return result
    if command:
        if shell.busy:
            shell.send(keystrokes(command))
        elif command in ("^C", "^D", r"\n", "\n", "\r") or ESCAPED.match(command) or command.startswith("\x1b") or CODES.match(command):
            return "[Nothing is running in this session.]"
        else:
            shell.run(command)
            shell.busy, shell.command = True, command
            shell.since, shell.last, shell.waited = time.monotonic(), 0.0, False
    elif not shell.busy:
        return "[Nothing is running in this session.]"
    shell.background |= background
    try:
        if background:
            mode = "background" if command else "peek"
        else:
            mode = "run" if command else "wait"
        return await follow(shell, session, mode)
    except asyncio.CancelledError:
        if steer.sending_now:  # F2 leaves the command and its output for background delivery
            shell.background = True
            return Result(BACKGROUND_HINT.format(session=session), None)
        shell.send("\x03")
        shell.absorb()
        text, shell.text, shell.pending = (shell.text + clean(shell.pending)).strip("\n"), "", ""
        raise asyncio.CancelledError(*[text] * bool(text)) from None


@extensible
def running() -> dict[int, Shell]:
    """The sessions in which a command runs, by number."""
    for shell in shells.values():
        if not shell.turn.locked():  # leave fresh output for follow to recognize questions
            shell.absorb()
    return {number: shell for number, shell in sorted(shells.items()) if shell.started and shell.busy and shell.exited() is None}


def label(command: str, expand: bool = False) -> str:
    """Show the executable, never arbitrary arguments. For collisions allow script names and known subcommands."""
    words = command.split(maxsplit=2)
    if not words or not re.fullmatch(r"(?:\./)?[a-zA-Z][\w.-]{0,23}|\$A0LITE", words[0], re.ASCII):
        return ""
    name = words[0]
    if expand and len(words) > 1:
        prefix = f"{name} {words[1]}"
        if len(prefix) <= 36 and re.fullmatch(
            r"(?:python3?|node|bash|sh) (?:\./)?[\w.-]+\.(?:py|js|mjs|sh)"
            r"|(?:git|npm|cargo|go|uv) (?:build|test|run|install|fetch|pull|push|clone|status|check|sync)", prefix, re.ASCII
        ):
            return prefix
    return name


@extensible
def snapshot() -> str:
    active = running()
    if not active:
        return ""
    names = [label(shell.command) for shell in active.values()]
    jobs = []
    for (number, shell), name in zip(active.items(), names):
        if names.count(name) > 1:
            name = label(shell.command, expand=True)
        jobs.append(f"{number} {'bg' if shell.background else 'fg'} {name}".rstrip())
    return "[Busy: " + ", ".join(jobs) + "]"


@before("extensions.llm.complete")
def inform(call: Call) -> None:
    """Once per decision, not per tool result or in saved history."""
    if call.args and call.args[0] is agent.messages and (text := snapshot()):
        call.args = ([*agent.messages, {"role": "user", "content": text}], *call.args[1:])


@extensible
def listing(screen: bool = False) -> list[str]:
    """The sessions in which a command runs as a table, under HEAD: the number, `Y` when in the background, how long
    it has run, and the command on one line as a step shows it. Plain, the command is its first SHOWN characters;
    for the `screen` it has its colors and is cut where the window ends."""
    rows = []
    for number, shell in running().items():
        text, lead = tools.flat(shell.command), f" {'NY'[shell.background]:<3} {span(time.monotonic() - shell.since):<9} "
        if screen:
            rows.append(ui.paint(f"{number:<3}", "1") + lead + colored(text[:WIDE]) + ui.CUT)
        else:
            rows.append(f"{number:<3}" + lead + (text if len(text) <= SHOWN else text[:SHOWN] + "…"))
    return [ui.paint(HEAD, "highlight", True) if screen else HEAD] * bool(rows) + rows


@after("extensions.compact.summary")
def remind(call: Call) -> None:
    """A compaction: the summary is followed by the sessions that still run, which it may not name."""
    if lines := listing():
        call.result += "\n\nterminal sessions still running:\n" + "\n".join(lines)


@command("terminals", "List the terminal sessions that run a command", "terminal", options={"kill": "End one or all of them: kill <session>|all"})
def terminals(args: str) -> None:
    if not args:
        return ui.write("\n".join(listing(session.local())) or "No running terminals")
    verb, _, which = args.partition(" ")
    ended = [number for number in running() if which.strip() in ("all", str(number))]
    if verb == "kill" and which.strip() == "all" and not ended:
        return ui.write("No running terminals")
    if verb != "kill" or not ended:
        raise ValueError("Give a session that runs a command: terminals kill <session>|all")
    for number in ended:
        shells.pop(number).close()
    agent.note(f"/terminals {args}", f"Ended terminal session{'s' * (len(ended) > 1)} {', '.join(map(str, ended))}")
    box.refresh()


@after("extensions.chat.end")
def close(call=None) -> None:
    """Shells end with the chat they belong to, and with the process."""
    while shells:
        shells.popitem()[1].close()
