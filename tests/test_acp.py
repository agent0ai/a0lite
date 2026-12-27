"""ACP and pipe clients against real CLI processes and a local model."""


import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ENTRY = Path(__file__).resolve().parent.parent / "a0lite" / "__main__.py"


class Model(BaseHTTPRequestHandler):
    """Calls the terminal first, then says which model it is and what the terminal wrote. One asked to wait never answers."""

    waiting = threading.Event()
    started = threading.Event()

    def do_GET(self):
        if self.path != "/models":
            return self.send_error(404)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"org/model"}]}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = body["messages"][-1]
        if last["content"] == "fail":
            return self.send_error(400, "Model refused")
        if last["content"] == "wait":
            self.started.set()
            return self.waiting.wait(30)
        if "correction" in last["content"]:
            last = body["messages"][-2]
        command = "echo $A0LITE_SESSION in $PWD $TEST_SCOPE"
        if last["content"] == "reload now":
            command = '$A0LITE reload'
        if last["content"] == "/literal\ntext":
            command = 'for i in {1..100}; do test -f "$HOME/steered" && break; sleep .05; done; ' + command
        call = {"index": 0, "id": "c1", "function": {"name": "terminal", "arguments": json.dumps({"command": command})}}
        deltas = [{"content": body["model"] + ": " + last["content"].strip()}] if last["role"] == "tool" else [{"content": "On it."}, {"tool_calls": [call]}]
        if last["content"] == "dispatch":
            call["function"]["arguments"] = json.dumps({"command": "sleep 0.6; echo receipt", "background": True})
        if last["content"].startswith("[Busy:"):
            deltas = [{"content": "Submitted"}]
        if last["content"].endswith("has finished\nreceipt"):
            deltas = [{"content": "Delivered"}]
        if last["content"] in ("first", "second", "third"):
            prompts = ",".join(m["content"] for m in body["messages"] if m["role"] == "user")
            deltas = [{"content": prompts + ": ok"}]
        self.send_response(200)
        self.end_headers()
        self.wfile.write("".join(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n" for delta in deltas).encode())

    def log_message(self, *args):
        pass


class AcpTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Model.waiting.clear()
        Model.started.clear()
        self.addCleanup(Model.waiting.set)
        self.config = self.home / ".a0lite/config/.a0lite/config.json"
        self.config.parent.mkdir(parents=True)
        self.settings = {"provider": "test", "model": "users", "providers": {"test": {"url": f"http://127.0.0.1:{server.server_port}", "key": ""}}}
        self.config.write_text(json.dumps(self.settings))
        (self.home / "work").mkdir()
        self.config.with_name(".env").write_text("TEST_SCOPE=global")
        local = self.home / ".a0lite/config" / str(self.home / "work").lstrip("/") / ".a0lite"
        local.mkdir(parents=True)
        (local / ".env").write_text("TEST_SCOPE=local")
        self.sent = 0

    def client(self, *args) -> subprocess.Popen:
        environment = {**os.environ, "HOME": str(self.home), "A0LITE_HOME": str(self.home / ".a0lite")}
        environment.pop("A0LITE_SESSION", None)
        environment.pop("TEST_SCOPE", None)
        agent = subprocess.Popen([sys.executable, str(ENTRY), *(args or ["acp"])], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment, text=True)
        self.addCleanup(agent.wait)
        self.addCleanup(agent.stdout.close)
        self.addCleanup(agent.stdin.close)
        return agent

    def send(self, agent: subprocess.Popen, method: str, **params) -> int:
        self.sent += 1
        agent.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.sent, "method": method, "params": params}) + "\n")
        agent.stdin.flush()
        return self.sent

    def answer(self, agent: subprocess.Popen, id: int) -> tuple[dict, list[dict]]:
        """The answer to a request, and the session updates that came ahead of it. Every line the agent writes is protocol."""
        updates = []
        while (message := json.loads(agent.stdout.readline())).get("id") != id:
            updates.append(message["params"])
        return message, updates

    def ask(self, agent: subprocess.Popen, method: str, **params) -> dict:
        return self.answer(agent, self.send(agent, method, **params))[0]

    def test_piped_input_is_resumable_and_listed(self):
        for flags in (["--session="], ["--isolated"]):
            target = self.client(*flags)
            output, _ = target.communicate("/sessions\nfirst\n", timeout=8)
            chat = output.splitlines()[0]
            self.assertIn("first: ok", output)
            saved = "--chat=" + chat
            child = self.client(saved, "message", "--wait", '"second"')
            self.assertEqual(child.wait(8), 0)
            self.assertEqual(child.stdout.read(), "first,second: ok\n")
            listing = self.client("resume").communicate(timeout=5)[0]
            self.assertRegex(listing, chat + r" +\d+s +second")

    def test_background_result_before_one_shot_and_pipe_exit(self):
        probe = self.config.parent / "extensions" / "preview.py"
        probe.parent.mkdir()
        probe.write_text("from extensions import terminal\nterminal.GRACE = 0.05\n")
        plain = self.client("message", "--wait", "dispatch")
        self.assertEqual(plain.communicate(timeout=8)[0], "Delivered\n")
        pipe = self.client("pipe")
        out = pipe.communicate('{"message":"dispatch"}\n', timeout=8)[0]
        events = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([e["assistant"] for e in events if "assistant" in e], ["On it.", "Submitted", "Delivered"])
        self.assertEqual(events[-1], {"done": True})

        live = self.client("pipe")
        chat = json.loads(live.stdout.readline())["session"]
        caller = self.client("--chat=" + chat, "message", "--wait", "dispatch")
        self.assertEqual(caller.communicate(timeout=8)[0], "Delivered\n")
        self.assertEqual(live.wait(5), 0)

        acp = self.client()
        session = self.ask(acp, "session/new", cwd=str(self.home), mcpServers=[])["result"]["sessionId"]
        prompt = self.send(acp, "session/prompt", sessionId=session, prompt=[{"type": "text", "text": "dispatch"}])
        answer, updates = self.answer(acp, prompt)
        self.assertEqual(answer["result"]["stopReason"], "end_turn")
        self.assertEqual(updates[-1]["update"]["content"]["text"], "Delivered")

    def test_idle_pipe_finishes_a_socket_turn_with_stdin_open(self):
        agent = self.client("pipe")
        chat = json.loads(agent.stdout.readline())["session"]
        self.config.write_text("invalid caller config")  # only the destination executes this command
        caller = self.client("--chat=" + chat, "message", "--wait", "first")
        self.assertEqual(caller.wait(8), 0)
        self.assertEqual(caller.stdout.read(), "first: ok\n")
        self.assertEqual(agent.wait(5), 0)
        self.assertEqual(json.loads(agent.stdout.readlines()[-1]), {"done": True})

    def test_pipe_replaces_an_idle_wait(self):
        agent = self.client("pipe")
        output, _ = agent.communicate('{"command":"/wait 10"}\n{"command":"/wait 0.001"}\n', timeout=10)
        self.assertEqual(json.loads(output.splitlines()[-1]), {"done": True})

    def test_pipe_steers_and_resumes(self):
        def request(**fields):
            agent.stdin.write(json.dumps(fields) + "\n")
            agent.stdin.flush()
            self.assertEqual(read()["code"], 0)

        def read():
            return json.loads(agent.stdout.readline())

        agent = self.client("--isolated", '--config={"model":"child"}', "pipe")
        chat = read()["session"]
        request(command="/reasoning high")
        request(message="/literal\ntext")
        self.assertEqual(read(), {"delta": "On it."})
        self.assertEqual(read(), {"assistant": "On it."})
        self.assertIn("tool", read())
        request(command="/message correction")
        (self.home / "steered").touch()
        while not (event := read()).get("done"):
            self.assertNotIn("error", event)
            if "assistant" in event:
                final = event["assistant"]
        self.assertIn("child: " + chat, final)
        self.assertEqual(agent.wait(5), 0)
        folder = self.home / ".a0lite/chats" / chat
        history = [json.loads(line) for line in (folder / "messages.jsonl").read_text().splitlines()]
        self.assertEqual(history[1]["content"], "/literal\ntext")
        self.assertTrue(history[4]["content"].startswith("correction\n"))
        self.assertEqual(json.loads(self.config.read_text()), self.settings)
        agent = self.client("--isolated", "--chat=" + chat, "pipe")
        self.assertEqual(read()["session"], chat)
        request(message="wait")
        request(command="/stop")
        self.assertEqual(read(), {"error": "Interrupted"})
        self.assertEqual(agent.wait(5), 0)

    def test_message_requires_a_running_session_unless_waiting(self):
        env = dict(os.environ, HOME=str(self.home), A0LITE_HOME=str(self.home / ".a0lite"))
        env.pop("A0LITE_SESSION", None)
        env.pop("TEST_SCOPE", None)
        for flags in ([], ["--isolated"]):
            args = [sys.executable, ENTRY, *flags, '--config={"model":"child"}']
            result = subprocess.run([*args, "message", "--wait", "go"], cwd=self.home, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex(result.stdout, r"^child: [a-z0-9]{10} in " + str(self.home) + " global$")
            self.assertEqual(json.loads(self.config.read_text()), self.settings)
            result = subprocess.run([*args, "message", "go"], cwd=self.home, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("inside a session", result.stderr)

    def test_message_wait_survives_reload_without_reading_stdin(self):
        for flags in ([], ["--isolated"]):
            child = self.client(*flags, "message", "--wait", "reload now")
            self.assertEqual(child.wait(12), 0)
            result = child.stdout.read()
            self.assertIn("reloaded", result)
            self.assertNotIn("On it.", result)

    def test_live_and_saved_message_wait(self):
        for flags in ([], ["--isolated"]):
            target = self.client(*flags, "pipe")
            chat = json.loads(target.stdout.readline())["session"]
            remote = "--session=" + chat
            target.stdin.close()
            self.assertEqual(target.wait(5), 0)
            target = self.client("resume", chat)
            target.stdin.write("/sessions\n")
            target.stdin.flush()
            self.assertIn(chat, target.stdout.readline())
            self.assertEqual(self.client("--chat=" + chat, "model").wait(5), 0)
            self.assertEqual(self.client("--chat=" + chat, "--isolated", "model").wait(5), 1)
            first = self.client("--chat=" + chat, "message", "--wait", "first")
            self.assertEqual(first.wait(8), 0)
            self.assertEqual(first.stdout.read(), "first: ok\n")
            second = self.client(remote, "/message", "--wait", "second")
            self.assertEqual(second.wait(8), 0)
            self.assertEqual(second.stdout.read(), "first,second: ok\n")
            self.assertIsNone(target.poll())
            target.stdin.close()
            self.assertEqual(target.wait(5), 0)
            shown = target.stdout.read()
            self.assertEqual(shown.count("first: ok"), 1)
            self.assertEqual(shown.count("first,second: ok"), 1)
            self.assertEqual(self.client(remote, "model").wait(5), 1)
            third = self.client("--chat=" + chat, "--message", "--wait", "third")
            self.assertEqual(third.wait(8), 0)  # stdin still open
            self.assertEqual(third.stdout.read(), "first,second,third: ok\n")
            self.assertEqual(self.client("--chat=" + chat, "message", "--wait", "fail").wait(8), 1)

    def test_live_message_wait_errors_and_interruption(self):
        target = self.client("--isolated")
        target.stdin.write("/sessions\n")
        target.stdin.flush()
        chat = target.stdout.readline().strip()
        remote = "--chat=" + chat
        failed = self.client(remote, "message", "--wait", "fail")
        self.assertEqual(failed.wait(8), 1)
        self.assertIn("400", failed.stdout.read())
        waiting = self.client(remote, "message", "--wait", "wait")
        try:
            self.assertTrue(Model.started.wait(8))
            busy = self.client(remote, "message", "--wait", "busy")
            self.assertEqual(busy.wait(5), 1)
            self.assertIn("being answered", busy.stdout.read())
            self.assertEqual(self.client(remote, "message", "later").wait(5), 0)
            self.assertIsNone(waiting.poll())
            self.assertEqual(self.client(remote, "stop").wait(5), 0)
            self.assertEqual(waiting.wait(5), 1)
            self.assertIn("Interrupted", waiting.stdout.read())
        finally:
            Model.waiting.set()
        target.stdin.close()
        self.assertEqual(target.wait(8), 0)

    def test_live_message_wait_requires_a_reply(self):
        target = self.client("--isolated")
        target.stdin.write("/sessions\n")
        target.stdin.flush()
        remote = "--session=" + target.stdout.readline().strip()
        waiting = self.client(remote, "message", "--wait", "wait")
        try:
            self.assertTrue(Model.started.wait(8))
            self.assertEqual(self.client(remote, "exit").wait(5), 0)
            self.assertEqual(waiting.wait(5), 1)
        finally:
            Model.waiting.set()

    def test_pipe_catalog(self):
        def catalog(*args):
            return json.loads(self.client("--session=", "pipe", "catalog", *args).communicate(timeout=5)[0])

        self.settings["providers"]["other"] = dict(self.settings["providers"]["test"], title="Other API")
        self.config.write_text(json.dumps(self.settings))
        listing = catalog()
        self.assertEqual(listing.pop("providers")["other"], "Other API")
        self.assertEqual(listing, {"provider": "test", "model": "users"})
        self.assertEqual(catalog("other"), {"model": "", "models": ["org/model"]})
        self.assertEqual(catalog("test")["model"], "users")
        self.assertEqual(self.client("pipe", "catalog", "missing").wait(5), 1)
        self.assertEqual(json.loads(self.config.read_text()), self.settings)
        self.assertFalse((self.home / ".a0lite/chats").exists())

    def test_pipe_commands_and_reload(self):
        def run(*args, **request):
            agent = self.client(*args, "pipe")
            output, _ = agent.communicate(json.dumps(request) + "\n", timeout=12)
            self.assertEqual(agent.returncode, 0)
            return list(map(json.loads, output.splitlines()))

        for flags in ([], ["--isolated"]):
            events = run(*flags, message="reload now")
            start = events[0]
            self.assertEqual(events.count(start), 1)
            self.assertIn("reloaded", events[-2]["assistant"])
            self.assertEqual(events[-1], {"done": True})
            resume = [*flags, "--chat=" + start["session"]]
            self.assertEqual(run(*resume, command="/reload"), [start, {"code": 0, "output": ""}])
            for command in ("/continue", "/message hello", "/message --wait hello", "/wait 0.001"):
                events = run(*resume, command=command)
                self.assertEqual(events[0], start)
                self.assertTrue(events[1]["turn"])
                self.assertIn(start["session"], events[-2]["assistant"])
                self.assertEqual(events[-1], {"done": True})

            for option in ("", "--queue ", "--wait "):
                events = run(*resume, command="/message " + option + "/help")
                self.assertEqual(events[-1], {"done": True})
                history = self.home / ".a0lite/chats" / start["session"] / "messages.jsonl"
                users = [m["content"] for m in map(json.loads, history.read_text().splitlines()) if m["role"] == "user"]
                self.assertEqual(users[-1], "/help")
            self.assertEqual(run(*resume, command="/goal limit 2")[1]["code"], 0)
            events = run(*resume, command="/goal verify")
            self.assertTrue(events[1]["turn"])
            self.assertEqual(sum("tool" in e for e in events), 2)
            self.assertEqual(events[-1], {"done": True})

    def test_pipe_keeps_input_after_reload_and_waits_for_command_turns(self):
        def request(**fields):
            agent.stdin.write(json.dumps(fields) + "\n")
            agent.stdin.flush()
            return json.loads(agent.stdout.readline())

        agent = self.client("pipe")
        start = json.loads(agent.stdout.readline())
        self.assertEqual(request(command="/restart"), {"code": 0, "output": ""})
        self.assertEqual(request(command="/continue")["code"], 1)
        self.assertTrue(request(command="/message --wait wait")["turn"])
        self.assertEqual(request(command="/stop")["code"], 0)
        self.assertEqual(json.loads(agent.stdout.readline()), {"error": "Interrupted"})
        self.assertEqual(agent.wait(5), 0)
        agent = self.client("--chat=" + start["session"], "pipe")
        self.assertEqual(json.loads(agent.stdout.readline()), start)
        self.assertTrue(request(command="/wait 10")["turn"])
        self.assertEqual(request(command="/stop")["code"], 0)
        self.assertEqual(json.loads(agent.stdout.readline()), {"error": "Interrupted"})
        self.assertEqual(agent.wait(5), 0)

    def test_pipe_preserves_command_attachments(self):
        image = self.home / "sample.png"
        image.write_bytes(b"pixels")
        agent = self.client("pipe")
        output, _ = agent.communicate(json.dumps({"command": f"/image {image}"}) + "\n", timeout=10)
        start, reply = map(json.loads, output.splitlines())
        self.assertEqual(reply["code"], 0)
        history = self.home / ".a0lite/chats" / start["session"] / "messages.jsonl"
        system, user = map(json.loads, history.read_text().splitlines())
        self.assertEqual((system["role"], user["role"]), ("system", "user"))
        self.assertEqual(user["content"][-1]["type"], "image_url")

    def test_sessions_run_side_by_side_each_with_its_own_saved_model(self):
        agent = self.client()
        self.assertEqual(self.ask(agent, "initialize", protocolVersion=1)["result"]["agentCapabilities"]["sessionCapabilities"], {"resume": {}})
        one, two = (self.ask(agent, "session/new", cwd=str(self.home / folder), mcpServers=[])["result"] for folder in ("work", ""))
        self.assertEqual((one["configOptions"][0]["category"], one["configOptions"][0]["currentValue"]), ("model", "test/users"))
        one, two = one["sessionId"], two["sessionId"]
        self.assertEqual(self.client("sessions").communicate()[0].split(), sorted([one, two]))
        changed = self.ask(agent, "session/set_config_option", sessionId=one, configId="model", value="test/org/other")
        self.assertEqual(changed["result"]["configOptions"][0]["currentValue"], "test/org/other")
        self.assertIn("<provider>/<model id>", self.ask(agent, "session/set_config_option", sessionId=one, configId="model", value="nobody/x")["error"]["message"])

        held = self.send(agent, "session/prompt", sessionId=two, prompt=[{"type": "text", "text": "wait"}])  # is answered while the other runs
        done, updates = self.answer(agent, self.send(agent, "session/prompt", sessionId=one, prompt=[{"type": "text", "text": "go"}]))
        self.assertEqual((done["result"], {update["sessionId"] for update in updates}), ({"stopReason": "end_turn"}, {one}))
        kinds = [update["update"]["sessionUpdate"] for update in updates]
        self.assertEqual(kinds, ["agent_message_chunk", "tool_call", "tool_call_update", "agent_message_chunk"])
        self.assertEqual((updates[1]["update"]["status"], updates[2]["update"]["status"]), ("in_progress", "completed"))
        self.assertEqual(updates[3]["update"]["content"]["text"], f"org/other: {one} in {self.home / 'work'} local")
        agent.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": two}}) + "\n")
        agent.stdin.flush()
        self.assertEqual(self.answer(agent, held)[0]["result"], {"stopReason": "cancelled"})

        said, updates = self.answer(agent, self.send(agent, "session/prompt", sessionId=one, prompt=[{"type": "text", "text": "/model"}]))
        self.assertEqual((said["result"]["stopReason"], updates[0]["update"]["content"]["text"]), ("end_turn", "org/other\n"))  # a command answers
        self.assertEqual(self.ask(agent, "session/prompt", sessionId=one, prompt=[{"type": "text", "text": "/nope"}])["error"]["message"], "Unknown command: /nope")
        for command in ("/clear", f"/resume {one}"):
            self.assertIn("ACP session", self.ask(agent, "session/prompt", sessionId=one, prompt=[{"type": "text", "text": command}])["error"]["message"])
        self.assertIn("No session", self.ask(agent, "session/prompt", sessionId="nobody", prompt=[])["error"]["message"])
        self.assertEqual(json.loads(self.config.read_text()), self.settings)  # what the client set was the session's alone
        agent.stdin.close()
        self.assertEqual(agent.wait(), 0)
        self.assertEqual(self.client("sessions").communicate()[0].strip(), "No running sessions")  # the workers went with it

        agent = self.client()  # another one goes on with the chat
        self.assertEqual(self.ask(agent, "session/resume", sessionId=one, cwd=str(self.home / "work"), mcpServers=[])["result"]["sessionId"], one)
        done, updates = self.answer(agent, self.send(agent, "session/prompt", sessionId=one, prompt=[{"type": "text", "text": "go"}]))
        self.assertEqual(updates[-1]["update"]["content"]["text"], f"org/other: {one} in {self.home / 'work'} local")
        messages = (self.home / ".a0lite/chats" / one / "messages.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(line)["role"] for line in messages], ["system", *["user", "assistant", "tool", "assistant"] * 2])


if __name__ == "__main__":
    unittest.main()
