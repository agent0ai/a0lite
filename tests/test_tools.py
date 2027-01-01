"""Tool calls with and without function calling, and the terminal tool in a real shell."""

import asyncio
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from core import config, extensions, paths, ui

CALL = {"name": "shout", "arguments": {"text": "hi"}}


class Model(BaseHTTPRequestHandler):
    """A chat-completions endpoint that calls the tool `shout` once and then repeats its result.

    The model `plain` turns the `tools` field down and reads the tools from the system prompt instead.
    """

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = body["messages"][-1]
        if body["model"] == "plain" and "tools" in body:
            return self.answer("this model does not support tools", 400)
        if last["role"] == "tool" or last["content"].startswith("<tool_response>"):
            deltas = [{"content": "it said " + last["content"]}]
        elif "tools" in body:
            pieces = ('{"text"', ': "hi"}')
            deltas = [{"reasoning": "why"}, {"content": "\n\n"}]  # as some models send ahead of a call; neither is a reply
            deltas.append({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "shout", "arguments": pieces[0]}}]})
            deltas.append({"tool_calls": [{"index": 0, "function": {"arguments": pieces[1]}}]})
        else:
            assert "<tools>" in body["messages"][0]["content"]
            deltas = [{"content": text} for text in ("On it. <tool", f"_call>\n{json.dumps(CALL)}\n</tool_call>")]
        self.answer("".join(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n" for delta in deltas))

    def answer(self, text: str, status: int = 200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *args):
        pass


class ToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(paths, "HOME", self.home / ".a0lite"))
        self.enterContext(mock.patch.object(config, "layers", None))  # a process that has read no config yet
        self.enterContext(mock.patch.dict(sys.modules))
        self.addCleanup(extensions._before.clear)
        self.addCleanup(extensions._after.clear)
        self.addCleanup(extensions._wrap.clear)
        self.addCleanup(os.chdir, os.getcwd())
        paths.personal().mkdir(parents=True)
        os.chdir(self.home)
        (paths.personal() / "config.json").write_text('{"plugins": {"a0lite/tips": false}}')  # a running answer is shown without a tip
        extensions.load()
        import extensions.agent as agent
        import extensions.terminal as terminal
        import extensions.tools as tools

        self.agent, self.config, self.terminal, self.tools = agent, config, terminal, tools
        self.addCleanup(terminal.close)
        self.written = []
        extensions.before("core.ui.write")(lambda call: setattr(call, "result", self.written.append(call.args[:1])))

    async def test_model_calls_a_tool_by_function_calling_or_in_text(self):
        server = HTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        self.config.save({"provider": "test", "providers": {"test": {"url": url, "key": ""}}})

        schema = {"type": "object", "properties": {"text": {"type": "string"}}}

        @self.tools.tool("shout", "Say it loud", schema)
        async def shout(text: str) -> str:
            return text.upper()

        import extensions.progress as progress

        doing = []  # what the line says when a piece of the call arrives
        extensions.after("extensions.llm.calling")(lambda call: doing.append(progress.doing))
        for model in ("native", "plain"):
            self.config.save({"model": model})
            self.agent.messages.clear()
            self.written.clear()
            await self.agent.turn("go")
            system, user, call, result, answer = self.agent.messages
            self.assertEqual(json.loads(call["tool_calls"][0]["function"]["arguments"]), {"text": "hi"})
            self.assertEqual(result["content"], "HI")
            self.assertEqual(result["tool_call_id"], call["tool_calls"][0]["id"])
            self.assertTrue(answer["content"].endswith("HI\n</tool_response>" if model == "plain" else "HI"))
            self.assertEqual(call["content"], "On it." if model == "plain" else "")
            self.assertEqual(call.get("_extras", {}).get("llm.reasoning"), "why" if model == "native" else None)  # kept to be read
            self.assertEqual((set(doing), bool(doing.clear())), ({"Writing"}, False))  # a call that arrives is written, as a reply is
            turn = "\n".join(text for (text,) in self.written).replace(ui.CUT, "✂")  # replies and steps as they come, then the line
            self.assertRegex(turn, rf"^\n?(On it\.\n\n)?⬢ hi✂\n\nit said [^✔]*\n\n✔ Done \d\d:\d\d {model} 0s ↻2$")
        import extensions.compact as compact

        self.config.save({"context": {"compact": 1}})  # reached at once: compacted behind a step with tool calls and behind a reply
        with mock.patch.object(compact, "compact", mock.AsyncMock()) as compacted:  # the model is told to go on where it was at work
            joined = await self.agent.more(True), await self.agent.more(False)
        self.assertEqual((compacted.await_count, joined), (2, ([config.prompt("compaction-continue")], [])))
        self.config.save({"context": {"compact": 150_000}})
        self.agent.messages.clear()
        self.written.clear()
        replies = [ConnectionResetError("reset"), {"role": "assistant", "content": "Whole."}]

        async def breaking(messages, on_text, tools):  # a reply that breaks off is asked for again, whole
            if isinstance(replies[0], Exception):
                on_text("Half")
                raise replies.pop(0)
            return replies.pop(0)

        with mock.patch.object(self.agent.llm, "complete", breaking):
            await self.agent.turn("go")
        self.assertEqual([message["content"] for message in self.agent.messages[1:]], ["go", "Whole."])
        self.assertRegex("\n".join(text for (text,) in self.written), r"Half\n\n.*reset\. Trying again.*\n\nWhole\.\n")
        import extensions.tooltext as tooltext

        loose = tooltext.read({"content": '<tool_call>{"name": "shout", "text": "hi"}</tool_call>'})["tool_calls"][0]
        self.assertEqual(json.loads(loose["function"]["arguments"]), {"text": "hi"})
        self.assertIn("Unknown tool", await self.tools.run({"function": {"name": "none", "arguments": ""}}))

    async def test_a_call_that_is_cut_off_or_returns_too_much_still_has_a_result(self):
        @self.tools.tool("wait", "Wait", {"type": "object", "properties": {}})
        async def wait() -> str:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                raise asyncio.CancelledError("so far") from None

        @self.tools.tool("much", "Say much", {"type": "object", "properties": {}})
        async def much() -> str:
            return "a" * self.tools.LIMIT + "b" * self.tools.LIMIT

        running = asyncio.create_task(self.tools.run({"function": {"name": "wait", "arguments": ""}}))
        await asyncio.sleep(0)
        running.cancel()
        self.assertEqual(await running, "so far\n" + self.tools.INTERRUPTED)
        result = await self.tools.run({"function": {"name": "much", "arguments": ""}})
        self.assertRegex(result, r"^a{%d}\n\[.*shortened.*\]\nb{%d}$" % (self.tools.LIMIT // 2, self.tools.LIMIT // 2))

    async def test_an_extension_stands_between_the_model_and_a_tool(self):
        @self.tools.tool("write", "Write", {"type": "object", "properties": {}})
        async def write(path: str) -> str:
            return f"wrote {path}"

        @extensions.before("extensions.tools.invoke")
        def guard(call):
            if call.args[1]["path"] == "/":
                raise PermissionError(f"{call.args[0].name} may not go there")

        run = lambda path: self.tools.run({"function": {"name": "write", "arguments": json.dumps({"path": path})}})
        self.assertEqual((await run("/"), await run("/tmp")), ("Error: write may not go there", "wrote /tmp"))

    async def test_busy_sessions_only_on_the_outgoing_request(self):
        from extensions import llm

        terminal = self.terminal
        sent = []

        @extensions.before("extensions.llm.complete", order=1)
        def capture(call):
            sent.append(call.args[0])
            call.result = {"content": "ok"}

        messages = self.agent.messages
        messages.append({"role": "user", "content": "go"})
        await llm.complete(messages)
        self.assertIs(sent[-1], messages)
        with mock.patch.object(terminal, "GRACE", 0.05):
            await terminal.terminal(command="sleep 60", background=True)
        shell = terminal.shells[0]
        shell.command = "python one.py --key private"
        await llm.complete(messages)
        self.assertEqual(sent[-1][-1]["content"], "[Busy: 0 bg python]")
        self.assertEqual(len(messages), 1)
        with mock.patch.dict(terminal.shells, {2: mock.Mock(command="python two.py", background=False, exited=lambda: None)}):
            await llm.complete(messages)
            self.assertEqual(sent[-1][1:], [{"role": "user", "content": "[Busy: 0 bg python one.py, 2 fg python two.py]"}])
            shell.command = "python two.py private"
            self.assertEqual(terminal.snapshot(), "[Busy: 0 bg python two.py, 2 fg python two.py]")
            self.assertNotIn("private", terminal.snapshot())
        async with shell.turn:
            shell.pending = "Continue?"
            terminal.running()
            self.assertEqual(shell.pending, "Continue?")

    async def test_terminal_keeps_its_session_and_hands_control_back(self):
        async def run(**arguments) -> str:
            result = await self.terminal.terminal(**arguments)
            states.append(getattr(result, "ok", True))
            return getattr(result, "text", result)

        states = []
        self.assertEqual(await run(command="cd /tmp\nX=5"), "[no output]")
        self.assertEqual(await run(command="pwd; echo $X; printf 'no line break'"), "/tmp\n5\nno line break")
        self.assertIn("unexpected EOF", await run(command="echo 'never closed"))
        self.assertTrue((await run(command="ls /nowhere")).endswith("[exit code 2]"))
        self.assertEqual(await run(command="cat <<'END'\n$HOME \"quoted\"\nEND"), '$HOME "quoted"')
        with mock.patch.multiple(self.terminal, SILENCE=0.2, QUESTION=0.1):
            asked = await run(command="read -p 'Continue? ' answer; echo got $answer")
            self.assertTrue(asked.startswith("Continue? \n[Session 0 may need an answer"), asked)
            self.assertEqual(await run(command="yes"), "got yes")
            self.assertIn("not backgrounded", await run(command="sleep 0.6; echo late"))
            self.assertEqual(await run(session=0), "late\n[Finished]")
            self.assertEqual(await run(session=0), "[Nothing is running in this session.]")
            self.assertIn("early\n[Session 3 still running", await run(command="echo early; sleep 0.4; echo late; false", session=3))
            await asyncio.sleep(0.4)
            self.assertNotIn(3, self.terminal.running())
            self.assertEqual(await run(session=3), "late\n[exit code 1]")
        self.assertIn("exited with code 3", await run(command="exit 3"))
        self.assertEqual(states[5:], [None, True, None, True, True, None, False, False])
        self.assertEqual(self.tools.title("terminal", {"command": "a", "session": 2}), "a")
        self.assertEqual(self.tools.title("terminal", {}), "Waiting for any session")
        self.assertEqual(self.tools.title("terminal", {"session": 1}), "Waiting for session 1")
        self.assertEqual(self.tools.title("terminal", {"background": True, "session": 2}), "Inspect session 2")
        self.assertEqual(self.tools.title("terminal", {"reset": True}), "Reset session 0")
        self.assertEqual(await run(command="echo $X", session=1), "[no output]")
        self.assertEqual(await run(command="echo $X"), "[no output]")
        self.assertEqual(await run(reset=True), "[The session was reset.]")
        with mock.patch.object(self.terminal, "GRACE", 0):
            await run(command="printf '%0200000d' 0; false", background=True)
        shell = self.terminal.shells[0]
        async with asyncio.timeout(2):
            while shell.busy:
                await asyncio.sleep(0.01)
        self.assertLess(len(shell.pending), 2 * self.tools.LIMIT)
        long = await run(session=0)
        self.assertIn("output shortened", long)
        self.assertTrue(long.endswith("[exit code 1]"))
        self.assertEqual(await run(command="echo ready"), "ready")

    def test_terminal_keystrokes(self):
        keys = self.terminal.keystrokes
        for text in ("yes", "yes\n", r"yes\n"):
            self.assertEqual(keys(text), "yes\n")
        for key in ("\x04", "\t", "\x1b", "\x1b[A", "\x7f", "\n", "\r"):
            self.assertEqual(keys(key), key)
            self.assertEqual(keys(r"\u%04x" % ord(key[0]) + key[1:]), key)

    async def test_terminal_control_keys_preserve_exit_status(self):
        run = self.terminal.terminal
        with mock.patch.object(self.terminal, "QUESTION", 0.1):
            for key in ("^C", "\x03", r"\u0003"):
                await run(command="X=kept; bash -c 'trap \"exit 7\" INT; read -p \"Ready? \" answer'")
                self.assertEqual((await run(command=key)).text, "[exit code 7]")
                self.assertEqual(await run(command=key), "[Nothing is running in this session.]")
            for key in ("^D", "\x04", r"\u0004"):
                await run(command="read -p 'Ready? ' answer || false")
                self.assertEqual((await run(command=key)).text, "[exit code 1]")
            await run(command="read -p 'Ready? ' answer; echo got $answer")
            self.assertEqual((await run(command="\n")).text, "got")
        self.assertEqual((await run(command="\necho $X ^C ^D")).text, "kept ^C ^D")
        self.assertEqual((await run(command="echo $X fresh", reset=True)).text, "fresh")

    async def test_expired_answer_is_not_a_command(self):
        run = self.terminal.terminal
        with mock.patch.object(self.terminal, "QUESTION", 0.1):
            await run(command="read -t 0.4 -p 'Name? ' name || echo expired")
        await asyncio.sleep(0.5)
        self.assertFalse(self.terminal.running())
        late = await run(command="touch stale")
        self.assertIn("expired\n[Finished]\n[Program ended. Text not sent.]", late.text)
        with mock.patch.object(self.terminal, "GRACE", 0.1):
            await run(command="sleep 0.5; bash -c 'exit 7'", background=True)
        unread = await run(command="touch stale\necho wrongly-executed\n")
        self.assertEqual(unread.text, "[exit code 7]")
        self.assertFalse(Path("stale").exists())
        self.assertEqual((await run(command="echo ready")).text, "ready")

    async def test_enter_waits_and_f2_backgrounds_the_command(self):
        from core import kernel
        from extensions import background, chat, steer

        run = self.terminal.terminal
        turn = asyncio.create_task(run(command="echo early; sleep 1; echo late", session=5))
        with mock.patch.object(kernel, "turn", turn), mock.patch.object(self.terminal, "GRACE", 0.1):
            steer.box.press(steer.box.Box("question"), "enter")
            await asyncio.sleep(0.3)
            self.assertEqual(steer.waiting, ["question"])
            self.assertFalse(turn.done())
            self.assertFalse(self.terminal.shells[5].background)
            with mock.patch.object(steer.box, "echo"), mock.patch.object(kernel, "answer", return_value=turn) as answer:
                steer.box.press(steer.box.Box(""), "f2")
                await asyncio.gather(*chat.tasks)
                answer.assert_awaited_once_with("question")
            self.assertEqual(steer.waiting, [])
            self.assertFalse(steer.sending_now)
            self.assertEqual(chat.events, [{"kind": "in", "text": "question"}])
            self.assertIn(self.terminal.BACKGROUND_HINT.format(session=5), turn.result().text)
            await asyncio.sleep(1)
            self.assertEqual(background.ended(), ["[system] Background session 5 has finished\nearly\nlate"])
            self.assertEqual(background.ended(), [])

    async def test_terminal_wait_any_takes_only_the_first_result(self):
        from extensions import background

        terminal = self.terminal
        run = terminal.terminal
        schema = self.tools.list_tools()["terminal"].parameters["properties"]
        self.assertEqual({k: v["type"] for k, v in schema.items()},
                         dict(command="string", session="integer", background="boolean", reset="boolean"))
        with mock.patch.object(terminal, "GRACE", 0.1):
            await asyncio.gather(run(command="echo a; sleep 0.8; echo zero", background=True),
                                 run(command="sleep 0.3; echo one", session=1, background=True))
            self.assertEqual((await run()).text, "[Session 1]\none\n[Finished]")
            self.assertEqual((await run(session=0)).text, "zero\n[Finished]")
            self.assertEqual(background.ended(), [])
            await run(command="sleep 0.4; false", session=1, background=True)
            self.assertIsInstance(await run(session=0), str)
            self.assertEqual((await run()).text, "[Session 1]\n[exit code 1]")
            self.assertIsInstance(await run(), str)
        a, b = await asyncio.gather(run(command="sleep 0.2; X=ok"), run(command="echo $X"))
        self.assertEqual((a.text, b.text), ("[no output]", "ok"))

    async def test_explicit_waits_lengthen_only_for_the_same_command(self):
        from extensions import background

        t = self.terminal
        run = t.terminal
        self.assertEqual((t.SILENCE, t.MAX_RUN, t.QUESTION, t.GRACE, t.WAIT, t.REWAIT), (60, 300, 3, 3, 300, 900))
        with mock.patch.multiple(t, SILENCE=0.2, MAX_RUN=0.4, WAIT=0.2):
            preview = await run(command="for i in {1..12}; do echo tick; sleep .08; done")
            self.assertIn("automatically backgrounded", preview.text)
            self.assertIn("reply without tool calls", preview.text)
            self.assertIn("wait up to 15 minutes", preview.text)
            self.assertTrue((await run(session=0)).text.endswith("[Finished]"))
            quiet = await run(command="sleep 1; echo done")
            self.assertIn("not backgrounded", quiet.text)
            self.assertFalse(background.pending() or t.shells[0].waited)
            self.assertIn("wait up to 15 minutes", (await run(session=0)).text)
            self.assertTrue(background.pending())
            await run(session=0, background=True)
            self.assertEqual((await run(session=0)).text, "done\n[Finished]")
            self.assertEqual(background.ended(), [])
            with mock.patch.object(t, "BACKGROUND_ON_SILENCE", True):
                self.assertIn(t.BACKGROUND_HINT.format(session=0), (await run(command="sleep 5")).text)
                self.assertFalse(t.shells[0].waited)

    async def test_wait_any_backgrounds_all_expired_jobs_and_keeps_unclaimed_exit_status(self):
        from extensions import background

        run = self.terminal.terminal
        with mock.patch.multiple(self.terminal, SILENCE=0.1, WAIT=0.2):
            await asyncio.gather(*(run(session=i, command="sleep 1; false") for i in [0, 1]))
            self.assertFalse(background.pending())
            self.assertEqual((await run()).text.count("automatically backgrounded"), 2)
            self.assertTrue(all(shell.waited and shell.background for shell in self.terminal.shells.values()))
            self.assertEqual((await run(session=0)).text, "[exit code 1]")
            await asyncio.sleep(0.2)
            self.assertFalse(self.terminal.running())
            self.assertEqual(background.ended(), ["[system] Background session 1 has finished\n[exit code 1]"])
            self.assertFalse(background.pending())

    async def test_completions_extend_the_five_second_group(self):
        from extensions import background

        self.assertEqual(background.GROUP, 5)
        with mock.patch.object(self.terminal, "GRACE", 0.05):
            await asyncio.gather(*(self.terminal.terminal(command="sleep 60", session=i, background=True) for i in range(3)))
        first, second, last = self.terminal.shells.values()
        first.busy, first.text, first.last = False, "a", 100
        with mock.patch.object(background, "time") as clock:
            clock.monotonic.return_value = 104
            self.assertIsNone(background.ended())
            second.busy, second.text, second.last = False, "b", 104
            clock.monotonic.return_value = 108
            self.assertIsNone(background.ended())
            clock.monotonic.return_value = 109
            joined = await self.agent.more(True)
            self.assertEqual(joined, ["[system] Background session 0 has finished\na\n\n[system] Background session 1 has finished\nb"])
            self.assertTrue(last.background)
            self.assertEqual(background.ended(), [])

    async def drain(self, chat):
        """Wait through turns that schedule more turns."""
        while chat.tasks:
            done, _ = await asyncio.wait(chat.tasks)
            for task in done:
                task.result()

    async def test_background_result_does_not_hide_goal_progress(self):
        from extensions import chat, llm
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.addCleanup(chat.end)
        answer = {"role": "assistant", "content": "ok"}
        call = {"id": "1", "function": {"name": "terminal", "arguments": '{"command":"true"}'}}
        replies = [answer, dict(answer, tool_calls=[call]), answer, answer, answer]
        notice = "[system] Background session 0 has finished"
        with mock.patch.object(llm, "complete", side_effect=replies), mock.patch.object(
            self.agent, "more", side_effect=lambda calls: [notice] if calls else []
        ):
            await goal.set_goal("Check the results")
            await self.drain(chat)
        self.assertEqual((goal.rounds, goal.goal()["state"]), (4, "paused"))  # idle, tool, idle, idle

    async def test_idle_background_wakes_once_per_hour_instead_of_goal_rounds(self):
        from core import kernel
        from extensions import background, chat
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.addCleanup(chat.end)
        goal.put("active", "Check the results")
        reminded = asyncio.Event()
        turns = []

        @extensions.before("extensions.llm.complete", order=1)
        def answer(call):
            turns.append(self.agent.messages[-1]["content"])
            if turns[-1] == background.REMINDER:
                reminded.set()
            if "has finished" in turns[-1]:
                goal.put("finished")
            call.result = {"role": "assistant", "content": "ok"}

        with mock.patch.object(self.terminal, "GRACE", 0.1):
            await self.terminal.terminal(command="while [ ! -f done ]; do sleep 0.05; done; echo ready", background=True)
        caller = asyncio.create_task(kernel.answer("start"))
        async with asyncio.timeout(2):
            while not background.watch:
                await asyncio.sleep(0.01)
        self.assertTrue(background.pending())
        self.assertEqual((goal.rounds, goal.idle), (0, 0))
        self.assertEqual(background.HOUR, 3600)
        background.remind_at = 0  # an hour has passed
        with mock.patch.object(background.wait, "timer", object()):
            await asyncio.sleep(0.6)
            self.assertFalse(reminded.is_set())
        await asyncio.wait_for(reminded.wait(), 2)
        self.assertEqual((goal.rounds, goal.idle), (0, 0))
        self.assertGreater(background.remind_at, background.time.monotonic() + 3590)
        Path("done").touch()
        await asyncio.wait_for(caller, 2)
        self.assertEqual(turns, ["start", background.REMINDER, "[system] Background session 0 has finished\nready"])
        self.assertFalse(background.pending())

    async def test_wait_holds_the_same_turn_after_all_tools(self):
        from core import kernel
        from extensions import chat, llm, steer, wait

        chat.new()
        self.addCleanup(chat.end)
        paused = asyncio.Event()
        extensions.after("extensions.agent.state")(lambda call: paused.set() if call.args[0] == "Paused" else None)

        @self.tools.tool("hold", "Hold", {})
        async def hold():
            wait.wait("10")
            return "scheduled"

        calls = [
            {"id": "1", "function": {"name": "hold", "arguments": "{}"}},
            {"id": "2", "function": {"name": "terminal", "arguments": '{"command":"echo done"}'}},
        ]
        replies = [{"role": "assistant", "content": "", "tool_calls": calls}, {"role": "assistant", "content": "finished"}]
        with mock.patch.object(llm, "complete", side_effect=replies) as model:
            task = asyncio.create_task(kernel.answer("go"))
            await asyncio.wait_for(paused.wait(), 2)
            self.assertEqual([m["content"] for m in self.agent.messages[-2:]], ["scheduled", "done"])
            self.assertEqual(model.await_count, 1)
            first = wait.timer
            self.assertIsNotNone(first)
            wait.wait("0.001")  # replace the timer without releasing the pause
            turn = await asyncio.wait_for(task, 2)
            await turn
            self.assertTrue(first.cancelled())
            self.assertEqual((model.await_count, wait.timer, steer.paused), (2, None, None))
            self.assertEqual([m["role"] for m in self.agent.messages], ["system", "user", "assistant", "tool", "tool", "assistant"])

    async def test_timed_pause_wakes_on_steering_but_not_queued_messages(self):
        from core import kernel
        from extensions import chat, steer, wait

        chat.new()
        self.addCleanup(chat.end)
        with mock.patch.object(kernel, "busy", return_value=True), mock.patch.object(steer.session, "server"), mock.patch.object(steer.box, "echo"):
            for resume in ("enter", "message", "continue", "cancel"):
                wait.wait("10")
                joining = asyncio.create_task(self.agent.more(True))
                await asyncio.sleep(0)
                timer = wait.timer
                await steer.message("--queue later")
                self.assertFalse(joining.done())
                if resume == "enter":
                    steer.box.press(steer.box.Box("hello"), "enter")
                elif resume == "message":
                    await steer.message("hello")
                elif resume == "continue":
                    await self.agent.go_on()
                else:
                    wait.wait("0")
                joined = await asyncio.wait_for(joining, 1)
                self.assertEqual("hello" in "".join(joined), resume in ("enter", "message"))
                self.assertTrue(timer.cancelled())
                self.assertEqual((wait.timer, steer.paused, steer.queued.pop()), (None, None, "later"))

    async def test_stop_cancels_the_timed_pause(self):
        from core import kernel
        from extensions import chat, steer, wait

        chat.new()
        self.addCleanup(chat.end)
        paused = asyncio.Event()

        async def work(job):
            wait.wait("10")
            paused.set()
            await self.agent.more(True)

        with mock.patch.object(self.agent, "work", work):
            task = asyncio.create_task(kernel.answer("go"))
            await asyncio.wait_for(paused.wait(), 1)
            timer = wait.timer
            steer.stop()
            turn = await task
            self.assertTrue(turn.cancelled() and timer.cancelled())
            self.assertEqual((wait.timer, wait.held, steer.paused), (None, 0, None))

    async def test_timer_and_background_output_wait_for_standalone_compaction(self):
        from extensions import background, chat, compact, llm, wait

        chat.new()
        self.agent.keep(self.agent.opening())
        self.agent.keep({"role": "user", "content": "original"})
        with mock.patch.object(self.terminal, "GRACE", 0.05):
            await self.terminal.terminal(command="sleep 0.2; echo done", background=True)
        background.waited(None)
        wait.wait("0.001")
        pending = [wait.timer, background.watch]

        async def answer(messages, *args):
            if messages is not self.agent.messages:
                await asyncio.sleep(0.7)  # both wake while the summary is being written
                return {"content": "summary"}
            return {"role": "assistant", "content": "ok"}

        with mock.patch.object(llm, "complete", answer):
            await compact.compact()
            await asyncio.wait_for(asyncio.gather(*pending), 2)
        texts = [m["content"] for m in self.agent.messages if m["role"] == "user"]
        self.assertTrue(texts[0].endswith("summary"))
        self.assertCountEqual(texts[1:], ["The wait of 0.001 minutes is over. Continue.", "[system] Background session 0 has finished\ndone"])
        chat.end()

    async def test_background_terminal_returns_at_once_and_tells_the_agent_when_it_ends(self):
        import extensions.background as background
        import extensions.statusline as statusline

        async def run(**arguments) -> tuple:
            result = await self.terminal.terminal(**arguments)
            return getattr(result, "text", result), getattr(result, "ok", True)

        shown = lambda: statusline.items()["terminals"].text
        with mock.patch.object(self.terminal, "GRACE", 0.2), mock.patch.object(background.ui, "write") as wrote:
            self.assertEqual(await run(command="echo quick", background=True), ("quick", True))  # ended at once: answered at once
            self.assertEqual((background.ended(), shown()), ([], ""))
            preview, ok = await run(command="echo first; sleep 0.4; echo middle; sleep 1.2; echo done; false", session=5, background=True)
            self.assertTrue(preview.startswith("first\n[Session 5 running."))
            self.assertIn("session=5 and background=true", preview)
            self.assertEqual((ok, shown()), (None, "❯ 1"))
            await asyncio.sleep(0.4)
            sample, ok = await run(session=5, background=True)
            self.assertTrue(sample.startswith("middle\n["))
            self.assertIsNone(ok)
            await asyncio.sleep(1.2)
            self.assertEqual(background.ended(), ["[system] Background session 5 has finished\ndone\n[exit code 1]"])
            wrote.assert_not_called()  # during a turn the screen stays quiet
            self.assertEqual((background.ended(), shown()), ([], ""))  # told once
            await run(command="sleep 0.5; echo read", session=6, background=True)
            self.assertEqual(await run(session=6), ("read\n[Finished]", True))  # a call that waited for it got the output: no message
            self.assertEqual(background.ended(), [])
            with mock.patch.object(background.kernel, "answer", mock.AsyncMock()) as answered, mock.patch.object(background.chat, "interactive", True):
                await run(command="sleep 0.4; echo bye", session=7, background=True)
                background.waited(None)  # as behind a turn that leaves it running
                await background.watch
                self.assertEqual(answered.call_args.args[0], "[system] Background session 7 has finished\nbye")
                self.assertIn("[system] Background session 7 has finished", wrote.call_args.args[0])  # between turns the first line says why the agent goes on
            with mock.patch.object(self.terminal, "SILENCE", 0.3):
                await run(command="sleep 5", session=9)
                self.assertIn("not backgrounded", (await run(command="sleep 1.5; echo moved\necho more", session=8))[0])
                self.assertIn(self.terminal.BACKGROUND_HINT.format(session=8), (await run(session=8, background=True))[0])
            self.assertRegex("\n".join(self.terminal.listing()), r"^#   BG  Time      Command\n8   Y   \ds        sleep 1.5; echo moved echo more\n9   N   \ds        sleep 5$")
            with mock.patch.object(self.terminal, "SHOWN", 7), mock.patch.object(self.terminal.ui, "paint", lambda text, color, bold=False: f"<{color}{'!' * bold}>{text}"):
                self.assertTrue(self.terminal.listing()[1].endswith(" sleep 1…"))
                head, row, _ = self.terminal.listing(True)  # for the screen: in colors, cut by whoever lays it out
                self.assertEqual((head, row[:6], row[21:]), ("<highlight!>#   BG  Time      Command", "<1>8  ", "<blue>sleep <muted>1.5<muted>; <blue>echo <muted>moved <muted>echo <muted>more" + self.terminal.ui.CUT))
            import extensions.compact as compact

            told = compact.summary("was done")  # a compaction: the model is told what still runs
            self.assertRegex(told, r"was done\n\nterminal sessions still running:\n#   BG  Time      Command\n8   Y   \ds        sleep 1.5; echo moved echo more\n9 ")
            await asyncio.sleep(1.5)
            self.assertEqual(background.ended(), ["[system] Background session 8 has finished\nmoved\nmore"])
            self.assertEqual(await run(session=8, background=True), ("[Nothing is running in this session.]", True))
            with self.assertRaises(ValueError):
                self.terminal.terminals("kill 8")
            await run(command="sh -c 'trap \"touch hung; exit\" HUP; sleep 5 & wait'", session=10, background=True)
            self.terminal.terminals("kill all")
            self.assertEqual((self.terminal.listing(), list(self.terminal.shells), wrote.call_args.args[0]), ([], [0, 5, 6, 7, 8], "Ended terminal sessions 9, 10"))
            self.terminal.terminals("kill all")  # with none left it says so, and is no error
            self.assertEqual(wrote.call_args.args[0], "No running terminals")
            await asyncio.sleep(0.2)
            self.assertTrue((self.home / "hung").exists())  # what ran in a session that ended was told to hang up

    async def test_output_between_steps_is_set_apart_once(self):
        from extensions import progress

        progress.put(["one"], "step")
        progress.put(["two"], "step")
        ui.write("notice")
        progress.put(["three"], "step")
        ui.write("\nalready padded")
        self.assertEqual([text for text, in self.written], ["one", "two", "\nnotice", "\nthree", "\nalready padded"])

    async def test_messages_entered_during_an_answer_wait_or_queue_and_move_by_key(self):
        import extensions.input as box
        import extensions.steer as steer
        from core import kernel

        target = box.Box()

        def enter(text: str, key: str) -> None:
            target.edit(0, len(target.text), text)
            box.press(target, key)

        with mock.patch.object(kernel, "busy", lambda: True), mock.patch.object(box, "echo") as echoed:
            enter("one", "enter"), enter("two", "tab"), enter("three", "tab")
            self.assertEqual((steer.waiting, steer.queued, target.text), (["one"], ["two", "three"], ""))
            self.assertEqual(box.notes(), [steer.LISTS[0][0], " └ one", steer.LISTS[1][0], " ├ two", " └ three"])
            self.assertEqual(box.hints(box.Box("x")), ["⇥ Queue", "↵ Send", "⇧↵ Line"])
            self.assertEqual(box.hints(target), ["F6 Pause", "F7 Stop", "/ Commands"])
            box.press(target, "undo")
            self.assertEqual(target.text, "")
            enter("draft", "f5")  # a list goes back into the box whole, and is in no list then
            self.assertEqual((target.text, steer.queued), ("two\n\nthree\n\ndraft", []))
            box.press(target, "tab"), box.press(target, "f4")
            self.assertEqual((steer.waiting, steer.queued), (["one", "two\n\nthree\n\ndraft"], []))
            box.press(target, "f6")  # the turn is held where its messages join, until the key is pressed again
            joining = asyncio.create_task(self.agent.more(True))
            await asyncio.sleep(0)
            self.assertEqual((joining.done(), box.notes()[0][:6], echoed.call_count), (False, "Pauses", 0))
            box.press(target, "f6")
            joined = await joining  # the model gets each message with the note that the work goes on
            self.assertEqual(([text.split("\n\n[")[0] for text in joined], steer.waiting), (["one", "two\n\nthree\n\ndraft"], []))
            self.assertEqual(([text.endswith("]") for text in joined], echoed.call_args_list), ([True, True], [mock.call("one"), mock.call("two\n\nthree\n\ndraft")]))
            self.assertEqual(steer.chat.events, [{"kind": "in", "text": "one"}, {"kind": "in", "text": "two\n\nthree\n\ndraft"}])
            self.assertEqual((steer.pause_now(""), bool(steer.paused)), (None, True))
            await self.agent.go_on()  # `continue` lets the paused answer go on and asks the model nothing
            self.assertEqual((steer.paused, self.agent.messages), (None, []))

        import extensions.progress as progress

        progress.begin()
        progress.state("Thinking")
        progress.say("Looking.")
        step = self.tools.start("a\n  long \x03\u200b" + "x" * 80)
        self.assertEqual(step.text, "a long ^C" + "x" * 80)  # one line, a control character as its key
        step.began -= 75  # a slow step shows its time, which takes room from the text
        progress.count({"prompt_tokens": 2300, "completion_tokens": 40})
        self.tools.finish(step, False)
        progress.state("Paused")
        progress.started, progress.held = progress.started - 50, progress.held - 50  # as if paused for 50 seconds: not counted
        progress.state("Thinking")
        progress.stream("\nOne\n\n```\ncode\n\n| a | b |\nmore\n```\n| a | b |\n|---|---|\n| 1 ")
        progress.flow()  # what is whole is written: not the end of the code and the table that may grow
        self.assertRegex("\n".join(progress.rows()), r"^\na +b\n━+ +━+\n1 *\n\nWriting\.\.\. 0s ↻1 ↑2\.3K ↓40$")
        progress.end("Interrupted")
        said, row, code, table, ended = (text for text, *_ in self.written[-5:])  # written as they are, to be laid out for any window
        self.assertEqual((said, row), ("Looking.\n", "⬢ a long ^C" + "x" * 80 + ui.CUT + "  1m 15s"))
        self.assertEqual((code, table), ("\nOne\n\n```\ncode\n\n| a | b |\nmore", "```\n```\n| a | b |\n|---|---|\n| 1\n"))
        self.assertRegex(ended, r"^■ Interrupted \d\d:\d\d 0s ↻1 ↑2\.3K ↓40$")
        layout = progress.box.layout
        self.assertEqual(layout(row, 30), ["⬢ a long ^C" + "x" * 10 + "…\x1b[0m  1m 15s"])  # cut where the window ends, the time kept
        self.assertEqual(layout(row, 200), [row.replace(ui.CUT, "")])
        self.assertRegex("\n".join(layout(code, 40, "md")), r"^\nOne\n\n  code\n  ?\n  \| a \| b \|\n  more$")
        self.assertRegex("\n".join(layout(table, 40, "md")), r"^\na +b\n━+ +━+\n1 *\n$")
        self.assertEqual((progress.rows(), progress.steps), ([], []))
        progress.stream("Whole.\n\n")
        progress.flow()
        progress.say("")  # a reply written to its end leaves one empty line, not a row of its own
        self.assertEqual(self.written[-1][0], "")
        for pieces in (["One.\n\n", "Two."], ["One.\n```\nx\n```\n", "Two."], ["One.\n", "```\nx\n```\n", "\nTwo."]):
            self.written.clear()
            for piece in pieces:  # however a reply is cut into pieces, one empty row stands between its parts
                progress.stream(piece)
                progress.flow()
            progress.say("")
            rows = [row for text, *_ in self.written for row in layout(text, 40, "md")]
            self.assertEqual(rows, ["One.", "", "Two.", ""] if len(rows) < 5 else ["One.", "", "  x", "", "Two.", ""])

        async def call(shown: str, output: str = "", took: int = 0) -> None:
            await progress.verbosity(shown)  # how much of a call is shown applies from the next call
            step = self.tools.start("ls")
            step.began, step.output = step.began - took, output
            self.tools.finish(step, True)

        progress.begin()
        await call("minimal"), await call("compact"), await call("compact", took=75)
        self.written.clear()  # nothing of the calls is written yet: the marks stand in one row that grows, until something follows it
        self.assertEqual(progress.rows()[:2], ["", "⬢ ⬢1m15s"])
        self.tools.group(3)  # those started together are joined by a line, which leads the row the group goes on in
        trio = [self.tools.start("ls") for _ in range(3)]
        trio[0].began -= 75
        self.assertEqual(progress.dots(progress.marks + trio, 9), ["⬢ ⬢1m15s", "⬢1m15s─⬢", "─⬢"])
        for step in trio:
            self.tools.finish(step, True)
        self.tools.group(1)
        await call("preview", "a\n\tb\nc\nd\ne\nf\n"), await call("default")
        progress.end()
        written = "\n".join(text for text, *_ in self.written if not text.lstrip("\n").startswith("Verbosity")).replace(ui.CUT, "✂")
        self.assertRegex(written, r"^\n⬢ ⬢1m15s ⬢1m15s─⬢─⬢\n⬢ ls✂\n└a✂\n {9}b✂\n c✂\n d✂\n…e✂\n\n⬢ ls✂\n\n✔ Done ")
        with self.assertRaisesRegex(ValueError, "No verbosity loud"):
            await progress.verbosity("loud")
        for command in (steer.stop_now, steer.pause_now):
            self.assertRaisesRegex(RuntimeError, "No message is being answered", command, "")
        with self.assertRaisesRegex(ValueError, "inside a session"):
            await steer.message("cold")
        with mock.patch.object(steer.session, "server"), mock.patch.object(steer, "send", mock.AsyncMock()) as sent:
            for args in ("--queue ", "--wait", "--wait --queue both", "--queue --wait both"):
                with self.assertRaisesRegex(ValueError, "Usage"):
                    await steer.message(args)
            with mock.patch.object(kernel, "busy", lambda: True):
                await steer.message('"3 degrees"')  # during an answer it joins the turn, or waits for its end
                await steer.message("--queue '1 degree'")
            self.assertEqual(steer.take(steer.waiting), ["3 degrees"])
            self.assertEqual(steer.take(steer.queued), ["1 degree"])
            await steer.message("2 degrees")  # otherwise it starts one
            await asyncio.sleep(0)
            sent.assert_awaited_once_with("2 degrees")

    async def test_tab_completes_then_queues_commands_but_external_messages_stay_literal(self):
        from core import kernel
        from extensions import chat, steer
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.addCleanup(chat.end)
        box = steer.box
        target = box.Box("/goa")
        with mock.patch.object(kernel, "busy", return_value=True), mock.patch.object(steer.session, "server"):
            box.press(target, "tab")
            self.assertEqual((target.text, steer.queued), ("/goal", []))
            target.reset("/goal r")
            box.press(target, "tab")
            self.assertEqual(target.text, "/goal resume")
            target.reset("/goal Check the results")
            self.assertEqual(box.hints(target)[0], "⇥ Queue")
            box.press(target, "tab")
            box.press(box.Box("/goal Report"), "tab")
            await steer.message("--queue /goal clear")
            self.assertEqual((target.text, goal.goal()), ("", {}))
            self.assertEqual(steer.queued, ["/goal Check the results", "/goal Report", "/goal clear"])

        turns = []

        async def respond():
            if goal.unfinished():
                turns.append(goal.goal()["text"])
                if goal.rounds == 2:
                    await goal.set_goal("finish")
            else:
                turns.append(self.agent.messages[-1]["content"])

        with mock.patch.object(box, "echo"), mock.patch.object(self.agent, "respond", respond):
            await kernel.answer("first")
            await self.drain(chat)
        self.assertEqual(turns, ["first", "Check the results", "Check the results", "Report", "Report", "/goal clear"])
        self.assertEqual((goal.describe(), steer.queued), ("Goal finished: Report", []))

    async def test_unfinished_goal_holds_the_queue_even_between_turns(self):
        from extensions import chat, steer
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.addCleanup(chat.end)
        self.enterContext(mock.patch.object(steer.session, "server"))
        self.enterContext(mock.patch.object(steer.box, "echo"))
        self.enterContext(mock.patch.object(self.agent, "respond", mock.AsyncMock()))
        await goal.set_goal("Check the results")
        await steer.message("--queue later")
        await self.drain(chat)
        self.assertEqual((goal.rounds, goal.goal()["state"], steer.queued), (2, "paused", ["later"]))
        steer.box.press(steer.box.Box(), "f4")
        await self.drain(chat)
        self.assertEqual(self.agent.messages[-1]["content"], "later")
        await goal.set_goal("fail")
        await steer.message("--queue after")
        steer.box.press(steer.box.Box("last"), "tab")
        await steer.message("now")
        await self.drain(chat)
        self.assertEqual(steer.queued, ["after", "last"])
        await goal.set_goal("finish")
        await self.drain(chat)
        self.assertEqual([m["content"] for m in self.agent.messages[-3:]], ["now", "after", "last"])

    async def test_late_steering_precedes_the_goal_and_interruption_holds_the_queue(self):
        from core import kernel
        from extensions import chat, steer
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.enterContext(mock.patch.dict(os.environ))
        self.addCleanup(chat.end)
        await kernel.start()
        chat.meta["goal"] = {"text": "finish", "state": "active"}
        steer.waiting.append("next")
        steer.queued.append("later")
        started = asyncio.Event()

        async def work(job):
            if self.agent.messages[-1]["content"] == "next":
                started.set()
                await asyncio.sleep(60)

        with mock.patch.object(self.agent, "work", work), mock.patch.object(steer.box, "echo"):
            first = await kernel.answer("one")
            await asyncio.wait_for(started.wait(), 1)
            self.assertTrue(first.done() and kernel.busy())
            self.assertEqual((goal.rounds, steer.queued), (0, ["later"]))
            steer.pause()
            for command in ("/clear", "/new", "/resume other"):
                with self.assertRaisesRegex(RuntimeError, "being answered"):
                    await kernel.handle(command)
            steer.stop()
            with self.assertRaises(asyncio.CancelledError):
                await kernel.turn
            self.assertEqual((steer.paused, goal.goal()["state"], steer.queued), (None, "paused", ["later"]))
            await goal.set_goal("clear")
            await self.drain(chat)
            self.assertEqual(self.agent.messages[-1]["content"], "later")

    @mock.patch("sys.stdout.isatty", lambda: False)
    async def test_markdown_becomes_rows(self):
        import extensions.markdown as markdown

        text = "# Title\n**bold** and `code`, a_b stays\n- one two three\n```\nx = 1\n```\n| A | B |\n|---|---|\n| 1 | long words here |"
        self.assertEqual(
            list(markdown.render(text, 40)),
            ["Title", "bold and code, a_b stays", "• one two three", "", "  x = 1", "", "A  B", "━  ━━━━━━━━━━━━━━━", "1  long words here"],
        )
        apart = ["a", "", "  x", "", "b", "", "A", "━", "1", "", "c"]  # one empty row around a block, added or as written
        for text in ("a\n```\nx\n```\nb\n| A |\n|---|\n| 1 |\nc", "a\n\n```\nx\n```\n\nb\n\n| A |\n|---|\n| 1 |\n\nc"):
            self.assertEqual(list(markdown.render(text, 40)), apart)
        self.assertEqual(markdown.render("- one two three", 10), ("• one two", "  three"))
        narrow = markdown.render("| Name | Words |\n|---|---|\n| first | " + "word " * 6 + "|", 15)  # no room for columns
        self.assertEqual(narrow[:3], ("Name   first", "Words  word", "       word"))

    @mock.patch("sys.stdout.isatty", lambda: False)
    async def test_literal_pipes_in_table_cells(self):
        import extensions.markdown as markdown

        for union in (r"int\|float", "int|float"):
            text = f"| Parameter | Supported |\n|---|---|\n| `vars:var<{union}>[]` | yes |"
            self.assertEqual(markdown.render(text, 40)[-1], "vars:var<int|float>[]  yes")
        text = "| A\\|B | C |\n|---|---|\n" r"| x\|y | z\|"
        self.assertEqual(markdown.render(text, 40)[::2], ("A|B  C", "x|y  z|"))

    async def test_transcript_names_every_part(self):
        import extensions.agent as agent
        import plugins.a0lite.transcript.extensions.transcript as transcript

        call = {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": '{"command": "ls", "input": "\\u0003"}'}}
        agent.messages[:] = [
            {"role": "system", "content": "hidden"},
            {"role": "user", "content": "list"},
            {"role": "assistant", "content": "", "tool_calls": [call], "_extras": {"llm.reasoning": "which files?"}},
            {"role": "tool", "tool_call_id": "c1", "content": "a\nb\r\x1b[2J\x9b"},
            {"role": "assistant", "content": "Two files."},
        ]  # control characters are written as text, whatever the model and its tools gave
        shown = "User\nlist\n\nThinking\nwhich files?\n\nTool call: terminal\ncommand: ls\ninput: ^C\n\nTool result\na\nb^M^[[2J\\x9b\n\nAssistant\nTwo files."
        self.assertEqual(transcript.text(), shown)
        with mock.patch.object(transcript, "viewing", True), mock.patch.object(transcript, "show") as show:
            with mock.patch.object(transcript.ui, "clear") as clear:
                transcript.box.resized()  # a window with a new width gets the transcript again, not the chat
            self.assertEqual((clear.call_count, show.call_args.args[0]), (1, shown))
            agent.keep({"role": "user", "content": "more"})  # an open transcript grows by what joins the conversation
            self.assertIsNone(transcript.box.show("a step of the turn\n"))  # and takes nothing else
        self.assertRegex(show.call_args.args[0], r"^\nUser \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\nmore$")  # with the time it was kept
        agent.messages.clear()

    async def test_unfinished_goal_needs_explicit_replacement(self):
        from extensions import chat
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.addCleanup(chat.end)
        ask = self.enterContext(mock.patch.object(goal, "ask"))
        await goal.set_goal("status")
        self.assertEqual(self.written[-1], ("No goal",))
        await goal.set_goal("original")
        for action in ("resume", "pause", "fail"):
            await goal.set_goal(action)
            before = goal.goal().copy()
            ask.reset_mock()
            await goal.set_goal("status")
            self.assertEqual(self.written[-1], (goal.describe(),))
            for text in ("inspect", "other task", "-- pause", "set", 'set ""'):
                with self.assertRaisesRegex(RuntimeError, "goal set <text>"):
                    await goal.set_goal(text)
            self.assertEqual(goal.goal(), before)
            ask.assert_not_called()
        await goal.set_goal("set pause")
        self.assertEqual(goal.describe(), "Goal active: pause")
        await goal.set_goal("finish")
        await goal.set_goal("next task")
        self.assertEqual(goal.describe(), "Goal active: next task")

    async def test_multiline_goal_confirmation_matches_the_status_line(self):
        from extensions import chat, statusline
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.addCleanup(chat.end)
        text = "Review the code and docs.\nLook for inconsistencies."
        with mock.patch.object(goal, "ask"):
            await goal.set_goal(text)
        self.assertEqual(self.written[-1], ("Goal active: Review the code and docs. Loo…",))
        self.assertEqual(statusline.items()["goal"].text, "◎ Active: Review the code and docs. Loo…")
        self.assertEqual(goal.goal()["text"], text)

    async def test_goal_edit_uses_literal_text_in_a_dialog(self):
        from extensions import chat, paste
        from plugins.a0lite.goal.extensions import goal

        chat.new()
        self.addCleanup(chat.end)
        ask = self.enterContext(mock.patch.object(goal, "ask"))
        text = "line\n" * 300
        await goal.set_goal("fix: " + paste.mark(text))
        self.assertEqual(self.written[-1], ("Goal active: fix: line line line line line…",))
        self.assertEqual(len(paste.pastes), 1)  # a confirmation is not another paste
        await goal.set_goal("status")
        self.assertEqual(self.written[-1], ("Goal active: fix: " + text,))
        paste.pastes.clear()  # the text must survive a restart
        await goal.set_goal("pause")
        before = goal.goal().copy()
        ask.reset_mock()
        self.enterContext(mock.patch.object(goal.box, "asking", return_value=True))
        dialog = self.enterContext(mock.patch.object(goal.box, "run", side_effect=[None, " ", before["text"], "clear"]))
        for _ in range(3):
            await goal.set_goal("edit")
            self.assertEqual(goal.goal(), before)
        ask.assert_not_called()
        await goal.set_goal("edit")
        field = dialog.call_args.args[0]
        self.assertEqual((field.label, field.text, field.cursor), ("Edit goal", "fix: " + text, len("fix: " + text)))
        self.assertEqual(goal.describe(), "Goal active: clear")
        ask.assert_called_once()

    @mock.patch("sys.stdout.isatty", lambda: False)
    async def test_goal_is_set_rested_and_cleared_by_one_command(self):
        from extensions import chat, progress, statusline
        import plugins.a0lite.goal.extensions.goal as goal

        chat.new()
        clock = self.enterContext(mock.patch.object(goal, "time")).time
        clock.return_value = 1000
        asked = []
        with mock.patch.object(goal, "ask", lambda: asked.append(goal.goal().get("state"))):
            await goal.set_goal("pause the old cron job")  # more than the word: a text
            self.assertEqual(goal.goal(), {"text": "pause the old cron job", "state": "active", "started": 1000})
            self.assertEqual(statusline.items()["goal"].text, "◎ Active: pause the old cron job")
            clock.return_value += 5700
            progress.begin()
            progress.state("Thinking")
            progress.count({"prompt_tokens": 2300, "completion_tokens": 40})
            self.assertRegex(progress.rows()[-1], r" ↻1 ↑2\.3K ↓40 ◎1h 35m$")
            await goal.set_goal("finish")
            self.assertEqual(self.written[-1], ("Goal finished in 1h 35m: pause the old cron job",))
            self.assertEqual(goal.describe(), "Goal finished: pause the old cron job")
            self.assertEqual(statusline.items()["goal"].text, "◎ Finished: pause the old cron job")
            self.assertNotIn("◎", progress.line("Thinking"))
            clock.return_value += 3600
            await goal.set_goal("resume")
            self.assertEqual(goal.goal()["state"], "active")
            self.assertRegex(progress.line("Working"), r" ◎1h 35m$")
            progress.end()
            clock.return_value += 60
            with mock.patch.object(self.agent, "respond", mock.AsyncMock(side_effect=lambda: goal.put("finished"))):
                await self.agent.turn("go")
                self.assertIn("✔ Done", self.written[-2][0])
                self.assertEqual(self.written[-1], ("Goal finished in 1h 36m",))
                await self.agent.turn("next")
                self.assertEqual(self.written.count(("Goal finished in 1h 36m",)), 1)
            await goal.set_goal("clear")
            self.assertEqual(goal.goal(), {})
            self.assertEqual(statusline.items()["goal"].text, "")
            with self.assertRaisesRegex(RuntimeError, "There is no goal"):
                await goal.set_goal("pause")
            await goal.set_goal('"pause"')
            self.assertEqual(goal.goal(), {"text": "pause", "state": "active", "started": clock.return_value})
            with mock.patch.object(self.agent.llm, "complete", mock.AsyncMock(side_effect=RuntimeError("no model"))):
                with self.assertRaisesRegex(RuntimeError, "no model"):
                    await self.agent.turn("go")
            self.assertEqual(goal.goal()["state"], "paused")  # a turn that fails is not followed by another round
            await goal.set_goal("clear")
        self.agent.messages.clear()
        self.assertEqual(asked, ["active", "active", "active"])
        chat.meta.clear()
