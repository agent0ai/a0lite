"""Config files, and a conversation with a model served from this process."""

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl

from core import config, extensions, paths


class Model(BaseHTTPRequestHandler):
    """A chat-completions endpoint that streams the last message back in two pieces."""

    down = 0  # requests it still answers with 503
    empty = 0  # requests it still answers with nothing

    def do_GET(self):
        self.answer(json.dumps({"data": [{"id": "b"}, {"id": "a"}]}))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers["Authorization"] != "Bearer secret":
            return self.answer("wrong key", 401)
        if Model.down:
            Model.down -= 1
            return self.answer("overloaded", 503)
        if Model.empty:
            Model.empty -= 1
            return self.answer("data: [DONE]\n\n")
        Model.sent, text = body["messages"], body["messages"][-1]["content"]
        pieces = [{"choices": [{"delta": {"content": part}}]} for part in (text[:2], text[2:])]
        self.answer("".join(f"data: {json.dumps(piece)}\n\n" for piece in pieces) + "data: [DONE]\n\n")

    def answer(self, text: str, status: int = 200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *args):
        pass



class Picky(BaseHTTPRequestHandler):
    """A model that refuses a conversation with more images than `limit`, or every one while `broken`; else it counts them."""

    limit, broken, asked = 0, False, 0

    def do_POST(self):
        Picky.asked += 1
        text = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.send_response(400 if Picky.broken or text.count("image_url") // 2 > Picky.limit else 200)
        self.end_headers()
        self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': str(text.count('data:image'))}}]})}\n\n".encode())

    def log_message(self, *args):
        pass


def token(expires: float) -> str:
    """An access token of the account `acct` the way ChatGPT signs them, without the signature."""
    said = {"exp": expires, "https://api.openai.com/auth": {"chatgpt_account_id": "acct"}}
    return "h." + base64.urlsafe_b64encode(json.dumps(said).encode()).decode().rstrip("=") + ".s"


class Codex(BaseHTTPRequestHandler):
    """The Codex backend and its sign-in: a reasoning item and a tool call first, then text once the result is there."""

    fresh = token(time.time() + 3600)
    asked: list[dict] = []
    failing: list[dict] = []  # errors it still streams instead of a reply, one per request

    def do_GET(self):
        self.answer({"models": [{"slug": "b"}, {"slug": "a"}]})

    def do_POST(self):
        text = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/oauth/token":
            return self.answer({"access_token": Codex.fresh, "refresh_token": dict(parse_qsl(text))["refresh_token"] + "+"})
        if (self.headers["Authorization"], self.headers["chatgpt-account-id"]) != (f"Bearer {Codex.fresh}", "acct"):
            return self.answer({}, 401)
        if Codex.failing:
            return self.answer(f"data: {json.dumps({'type': 'error', 'error': Codex.failing.pop(0)})}\n\n")
        Codex.asked.append(json.loads(text))
        call = {"type": "function_call", "call_id": "c1", "name": "terminal", "arguments": "{}"}
        events = [{"item": {"type": "reasoning", "id": "r1", "encrypted_content": "x", "summary": [{"type": "summary_text", "text": "hm"}]}}, {"item": call}]
        if len(Codex.asked) > 1:
            events = [{"type": "response.output_text.delta", "delta": part} for part in ("\nhe", "llo")]
        usage = {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}
        events.append({"type": "response.completed", "response": {"error": None, "usage": usage}})
        lines = (json.dumps({"type": "response.output_item.done", **event}) for event in events)
        self.answer("".join(f"data: {line}\n\n" for line in lines))

    def answer(self, body, status: int = 200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write((body if isinstance(body, str) else json.dumps(body)).encode())

    def log_message(self, *args):
        pass


def socket_pair():
    reader, writer = mock.Mock(), mock.Mock()
    reader.at_eof.return_value = writer.is_closing.return_value = False
    return reader, writer


class SocketCodex(Codex):
    """One upgrade, a fragmented call, a continuation, then a stale id to recover over HTTP."""

    def do_GET(self):
        self.server.headers = self.headers
        key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + base64.b64encode(hashlib.sha1(key.encode()).digest()) + b"\r\n\r\n")

        def read():
            opcode, size = self.rfile.read(2)
            assert size & 128
            size &= 127
            if size > 125:
                size = int.from_bytes(self.rfile.read(2 if size == 126 else 8))
            mask = self.rfile.read(4)
            return opcode, bytes(b ^ mask[i % 4] for i, b in enumerate(self.rfile.read(size)))

        def send(frame, data):
            size = len(data)
            length = bytes([size]) if size < 126 else b"\x7e" + size.to_bytes(2)
            self.wfile.write(bytes([frame]) + length + data)

        for i in range(4):
            opcode, data = read()
            assert opcode == 129
            self.server.frames.append(json.loads(data))
            if not i:
                item = {"type": "function_call", "name": "terminal", "call_id": "c", "arguments": "{}"}
                event = json.dumps({"type": "response.output_item.done", "item": item}).encode()
                send(1, event[:5])
                send(137, b"ping")
                assert read() == (138, b"ping")
                send(128, event[5:])
            elif i == 3:
                send(129, b'{"type":"error","error":{"code":"previous_response_not_found"}}')
                return
            else:
                send(129, b'{"type":"response.output_text.delta","delta":"ok"}')
            usage = {"input_tokens": 9, "output_tokens": 1, "total_tokens": 10, "input_tokens_details": {"cached_tokens": 5}}
            send(129, json.dumps({"type": "response.completed", "response": {"id": str(i), "usage": usage}}).encode())


class Claude(BaseHTTPRequestHandler):
    """The Messages API: thinking and a tool call first, then text once the result is there; thinking of an edited history is refused."""

    asked: list[dict] = []

    def do_GET(self):
        self.answer({"max_tokens": 9} if self.path == "/models/a" else {"data": [{"id": "b"}, {"id": "a"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (self.headers["Authorization"], self.headers["anthropic-version"]) != ("Bearer secret", "v"):
            return self.answer({}, 401)
        Claude.asked.append(body)
        if "edited" in body["system"] and "thinking" in json.dumps(body["messages"]):
            return self.answer("messages.1.content.0: Invalid `signature` in `thinking` block.", 400)
        blocks = [({"type": "text", "text": ""}, {"text": "\nhe"}, {"text": "llo"})]
        if len(Claude.asked) == 1:
            thought = {"type": "thinking", "thinking": "", "signature": ""}, {"thinking": "hm"}, {"signature": "s"}
            blocks = [thought, ({"type": "tool_use", "id": "t1", "name": "terminal", "input": {}}, {"partial_json": '{"command":'}, {"partial_json": ' "ls"}'})]
        usage = {"input_tokens": 2, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 1, "output_tokens": 0}
        events = [{"type": "message_start", "message": {"usage": usage}}]
        for index, (start, *deltas) in enumerate(blocks):
            events.append({"type": "content_block_start", "index": index, "content_block": start})
            events += [{"type": "content_block_delta", "index": index, "delta": delta} for delta in deltas]
        events.append({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 4}})
        self.answer("".join(f"data: {json.dumps(event)}\n\n" for event in events))

    answer, log_message = Codex.answer, Codex.log_message


class Gemini(BaseHTTPRequestHandler):
    """The Gemini API: a signed function call first, then text once the result is there."""

    asked: list[dict] = []

    def do_GET(self):
        made = [("models/b", ["generateContent"]), ("models/a", ["generateContent"]), ("models/voice", [])]
        self.answer({"models": [{"name": name, "supportedGenerationMethods": does} for name, does in made]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (self.headers["Authorization"], self.headers["x-goog-api-key"]) != (None, "secret") or "/models/a:stream" not in self.path:
            return self.answer({}, 401)
        Gemini.asked.append(body)
        chunks = [[{"text": "\nhe"}], [{"text": "llo"}]]
        if len(Gemini.asked) == 1:
            chunks = [[{"functionCall": {"name": "terminal", "args": {"command": "ls"}}, "thoughtSignature": "s"}]]
        events = [{"candidates": [{"content": {"role": "model", "parts": parts}}]} for parts in chunks]
        events.append({"usageMetadata": {"promptTokenCount": 5, "cachedContentTokenCount": 3, "totalTokenCount": 9}})
        self.answer("".join(f"data: {json.dumps(event)}\n\n" for event in events))

    answer, log_message = Codex.answer, Codex.log_message


class LlmTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(paths, "HOME", self.home / ".a0lite"))
        self.enterContext(mock.patch.object(config, "layers", None))  # a process that has read no config yet
        self.enterContext(mock.patch.dict(sys.modules))
        self.enterContext(mock.patch.dict(os.environ))
        self.addCleanup(extensions._before.clear)
        self.addCleanup(extensions._after.clear)
        self.addCleanup(extensions._wrap.clear)
        self.addCleanup(os.chdir, os.getcwd())
        self.project = self.home / "work" / ".a0lite"
        self.project.mkdir(parents=True)
        self.saved = paths.personal(self.project.parent)  # where settings of the project go
        paths.personal().mkdir(parents=True)
        paths.set_trust(self.project.parent, True)
        os.chdir(self.project.parent)
        extensions.load()
        import extensions.llm as llm

        self.config, self.llm = config, llm

    def test_closest_config_wins_key_by_key_and_is_the_one_saved_to(self):
        (paths.personal() / "config.json").write_text('{"model": "far/x", "providers": {"far": {"url": "u"}}}')
        (self.project / "config.json").write_text('{"model": "near/y"}')
        config.layers = None  # as a restart: the files are read
        self.assertEqual(self.config.load()["model"], "near/y")
        self.assertEqual(self.config.load()["providers"]["far"], {"url": "u"})
        self.config.save({"providers": {"far": {"key": "$K"}}})
        self.assertEqual(json.loads((self.saved / "config.json").read_text())["providers"], {"far": {"key": "$K"}})
        self.assertEqual((self.project / "config.json").read_text(), '{"model": "near/y"}')  # the project is not written
        self.config.save({"plugins": {"a/b": False}})
        self.config.forget("plugins", "a/b")  # the further roots decide it again
        self.assertEqual(json.loads((self.saved / "config.json").read_text())["plugins"], {})
        self.assertEqual(self.llm.providers()["far"].key, "$K")
        self.assertEqual(self.llm.providers()["openrouter"].key, "$OPENROUTER_API_KEY")  # a bundled preset

    def test_cache_breakpoints_match_models_and_mark_only_the_request(self):
        llm = self.llm
        providers = llm.providers()
        for name, model in (("openrouter", "anthropic/claude"), ("openrouter", "~anthropic/alias"), ("a0", "claude-x"), ("venice", "claude-x")):
            self.assertTrue(llm.cache_breakpoints(providers[name], model))
            self.assertFalse(llm.cache_breakpoints(providers[name], "other/claude-x"))
        config.save({"provider": "mine", "model": "v1-fast", "providers": {"mine": {"url": "u", "cache_breakpoints": ["*-fast"]}}})
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"},
                    {"role": "tool", "content": [{"type": "text", "text": "result"}, {"type": "image_url"}]}]
        tools = [{"type": "function"}, {"type": "function"}]
        with mock.patch.object(llm, "fetch", return_value=io.BytesIO()) as fetch:
            asyncio.run(llm.chat_completions(*llm.current(), messages, None, tools))
        body = fetch.call_args.args[2]
        system, user, result = body["messages"]
        self.assertEqual(user, messages[1])
        for marked in (body["tools"][-1], system["content"][0], result["content"][0]):
            self.assertEqual(marked["cache_control"], {"type": "ephemeral"})
        self.assertEqual(json.dumps(body).count("cache_control"), 3)
        self.assertNotIn("cache_control", json.dumps([messages, tools]))

    def test_rejected_cache_markers_do_not_disable_tools_or_replay(self):
        llm = self.llm
        config.save({"provider": "openrouter", "model": "anthropic/claude"})
        messages = [{"role": "user", "content": "go"}]
        tools = [{"type": "function", "function": {"name": "test"}}]
        event = b'data: {"choices":[{"delta":{"reasoning":"why","content":"yes"}}]}\n'
        rejected = RuntimeError("openrouter answered 400: Unknown field tools.0.cache_control")
        responses = [io.BytesIO(event), rejected, io.BytesIO(event), io.BytesIO(event)]
        with mock.patch.object(llm, "fetch", side_effect=responses) as fetch:
            messages.append(asyncio.run(llm.complete(messages, mock.Mock())))
            messages.append({"role": "user", "content": "again"})
            for _ in range(2):
                asyncio.run(llm.complete(messages, mock.Mock(), tools))
        first, retry, later = [call.args[2] for call in fetch.call_args_list[1:]]
        self.assertIn("cache_control", first["tools"][0])
        self.assertEqual(retry, later)
        self.assertNotIn("cache_control", json.dumps(retry))
        self.assertEqual(retry["tools"], tools)
        self.assertEqual(retry["messages"][1]["reasoning"], "why")

    def test_chat_streams_text_blocks_and_keeps_thinking_in_the_transcript(self):
        llm = self.llm
        thinking = {"type": "thinking", "thinking": [{"type": "text", "text": "why"}]}

        async def events(provider, path, body):
            for content in ([thinking], [thinking, {"type": "text", "text": " Hi"}], "!"):
                yield {"choices": [{"delta": {"content": content}}]}
            yield {"choices": [{"delta": extra}]}

        self.enterContext(mock.patch.object(llm, "events", events))
        for extra in ({}, {"reasoning_opaque": "sig"}, {"reasoning": " more"}):
            shown = []
            reply = asyncio.run(llm.chat_completions(llm.Provider("local", "u", ""), "m", [], shown.append, None))
            self.assertEqual(shown, ["Hi", "!"])
            self.assertEqual(reply["content"], "Hi!")
            self.assertEqual(reply["_extras"]["llm.reasoning"], "whywhy" + extra.get("reasoning", ""))
            self.assertEqual(reply["_extras"].get("llm.replay"), next(iter(extra.items()), None))

    def test_chat_replays_the_original_reasoning_only_to_its_source(self):
        llm = self.llm
        provider = llm.Provider("local", "u", "")
        sent = []
        details = [{"type": "reasoning.text", "index": 0, "text": "ab", "signature": "sig"},
                   {"type": "reasoning.encrypted", "index": 1, "data": "xyz"}]

        async def events(provider, path, body):
            sent.append(body["messages"])
            for delta in deltas:
                yield {"choices": [{"delta": delta}]}

        self.enterContext(mock.patch.object(llm, "events", events))
        history = []

        def ask(model="m"):
            return asyncio.run(llm.chat_completions(provider, model, history, None, None))

        deltas = [{"reasoning": "ab", "reasoning_details": [{"type": "reasoning.text", "index": 0, "text": "a"}]},
                  {"reasoning_details": [{"type": "reasoning.text", "index": 0, "text": "b"}, details[1]]},
                  {"reasoning_details": [{"type": "reasoning.text", "index": 0, "signature": "sig"}]}]
        history.append(ask())
        self.assertEqual(history[0]["_extras"]["llm.reasoning"], "ab")
        for field in ("reasoning_content", "reasoning", "reasoning_text", "reasoning_opaque"):
            deltas = [{field: " a"}, {field: "b "}]
            history.append(ask())
        history = json.loads(json.dumps(history))  # resume
        ask()
        self.assertEqual(sent[-1][0], {"role": "assistant", "content": "", "reasoning_details": details})
        for message, key in zip(sent[-1][1:], (*llm.TEXT_FIELDS, "reasoning_opaque"), strict=True):
            self.assertEqual(message[key], " ab ")
        ask("other")
        self.assertEqual(sent[-1], llm.plain(history))
        provider.url = "another endpoint"
        ask()
        self.assertEqual(sent[-1], llm.plain(history))

    def test_only_explicit_replay_rejection_retries_and_is_remembered(self):
        llm = self.llm
        config.save({"provider": "deepseek", "model": "m"})
        event = b'data: {"choices":[{"delta":{"reasoning_content":"why","content":"yes"}}]}\n'
        bad = RuntimeError("deepseek answered 400: reasoning_content is required")
        rejected = RuntimeError("deepseek answered 422: unknown field reasoning_content")
        responses = [io.BytesIO(event), bad, rejected, io.BytesIO(event), io.BytesIO(event)]
        with mock.patch.object(llm, "fetch", side_effect=responses) as fetch:
            history = [asyncio.run(llm.complete([], mock.Mock()))]
            with self.assertRaisesRegex(RuntimeError, "required"):
                asyncio.run(llm.complete(history, mock.Mock()))
            asyncio.run(llm.complete(history, mock.Mock()))
            asyncio.run(llm.complete(history, mock.Mock()))
        self.assertEqual(fetch.call_count, 5)
        for call in fetch.call_args_list[-2:]:
            self.assertEqual(call.args[2]["messages"], llm.plain(history))

    def test_provider_headers_follow_the_session_on_resume(self):
        from extensions import chat, session

        providers = self.llm.providers()
        send = self.enterContext(mock.patch("urllib.request.urlopen"))

        def check(id):
            for name in ("opencode", "opencode-go", "openrouter"):
                header = "X-session-id" if name == "openrouter" else "X-opencode-session"
                self.llm.fetch(providers[name], "/chat/completions", {"model": "test"})
                self.assertEqual(send.call_args.args[0].get_header(header), id)

        async def switch():
            os.environ["A0LITE_SESSION"] = "parent"
            await session.serve(None)
            id = os.environ["A0LITE_SESSION"]
            self.assertNotEqual(id, "parent")
            self.assertTrue(session.running(id))
            check(id)
            chat.end()
            self.assertFalse((paths.HOME / "chats").exists())
            chat.write(chat.fresh("saved"), [], [])
            chat.new("other")
            await session.serve(None)
            check("other")
            chat.end()
            with mock.patch.object(sys, "stdin", io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                await chat.resume("saved")
            check("saved")
            chat.end()

        asyncio.run(switch())

    def test_plugin_defaults_survive_overrides_and_changes_to_a_copy(self):
        from plugins.a0lite.anthropic.extensions import anthropic
        from plugins.a0lite.codex.extensions import codex
        from plugins.a0lite.gemini.extensions import gemini

        for plugin in (anthropic, codex, gemini):
            name = plugin.PRESET["api"]
            self.assertIs(self.llm.PRESETS[name], plugin.PRESET)
            self.assertEqual(config.load()["providers"][name], plugin.PRESET)
        config.save({"providers": {"codex": {"reasoning": {"levels": ["high"]}}}})
        reasoning = config.load()["providers"]["codex"]["reasoning"]
        self.assertEqual(reasoning, {"field": "reasoning/effort", "levels": ["high"]})
        reasoning.clear()
        config.forget("providers", "codex", "reasoning", "levels")
        self.assertEqual(config.load()["providers"]["codex"]["reasoning"], {"field": "reasoning/effort"})

    def test_bedrock_suggests_models_without_fetching_a_catalog(self):
        provider = self.llm.providers()["bedrock"]
        self.assertEqual((provider.api, provider.key), ("chat", "$BEDROCK_API_KEY"))
        with mock.patch.object(self.llm, "fetch", side_effect=AssertionError):
            self.assertIn("openai.gpt-oss-120b-1:0", asyncio.run(self.llm.models(provider)))

    def test_provider_dialog_asks_for_the_fields_a_provider_names(self):
        import extensions.model as model

        boxes, answers = [], ["Ollama", "http://box:11434/v1", "Custom provider", "http://mine/v1", ""]
        ask = mock.AsyncMock(side_effect=lambda box: boxes.append(box) or answers.pop(0))
        self.config.save({"providers": {"zz": {"url": "u", "placement": "first"}}})
        with mock.patch.object(model, "run", ask):
            self.assertEqual(asyncio.run(model.choose_provider()), "ollama")  # no key: its `key` is empty
            self.assertEqual([boxes[0].choices[at][0] for at in (0, 1, -1)], ["zz", "Agent Zero", "Custom provider"])  # placed
            self.assertEqual((boxes[1].label, boxes[1].text), ("API URL for Ollama", "http://localhost:11434/v1"))
            self.assertEqual(self.llm.providers()["ollama"].url, "http://box:11434/v1")  # saved, and shown next time
            self.assertEqual(asyncio.run(model.choose_provider()), "custom")  # a secret left empty is no key
        self.assertEqual((boxes[-1].secret, os.environ["CUSTOM_API_KEY"]), (True, ""))
        self.assertEqual(json.loads((self.saved / "config.json").read_text())["providers"]["custom"], {"url": "http://mine/v1"})
        with mock.patch.object(model, "run", mock.AsyncMock(side_effect=["Ollama", None])):
            self.assertIsNone(asyncio.run(model.choose_provider()))  # left

    def test_settings_are_the_process_own_until_it_starts_again(self):
        mine = self.saved / "config.json"
        self.config.save({"model": "mine", "status": {"order": ["a"]}})
        mine.write_text(json.dumps(json.loads(mine.read_text()) | {"model": "theirs", "update": "off"}))  # another process saves
        self.assertEqual((self.config.load()["model"], self.config.load().get("update")), ("mine", None))
        self.config.load()["status"]["order"].append("b")  # a dict of the caller's own
        self.assertEqual(self.config.load()["status"]["order"], ["a"])
        self.config.save({"status": {"order": ["a", "c"]}})  # saved beside what the other one saved, not over it
        self.assertEqual(json.loads(mine.read_text()), {"model": "theirs", "status": {"order": ["a", "c"]}, "update": "off"})
        self.assertEqual((self.config.load()["model"], self.config.load()["status"]), ("mine", {"order": ["a", "c"]}))
        self.config.save({"model": None})
        self.config.forget("model")
        self.assertNotIn("model", self.config.load() | json.loads(mine.read_text()))
        config.layers = None  # as a restart
        paths.hierarchy.cache_clear()
        self.assertEqual(self.config.load()["update"], "off")

    def test_failed_writes_leave_settings_and_environment_alone(self):
        before = config.load()
        with mock.patch.object(config, "write", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                config.save({"model": "lost"})
            with self.assertRaises(OSError):
                config.set_env("TEST_FAILED_SAVE", "lost")
        self.assertEqual(config.load(), before)
        self.assertNotIn("TEST_FAILED_SAVE", os.environ)

    def test_concurrent_processes_keep_each_others_settings(self):
        env = dict(os.environ, A0LITE_HOME=str(paths.HOME), PYTHONPATH=str(paths.ROOT))
        code = """import sys, time
from core import config, extensions
extensions.before("core.config.write")(lambda call: time.sleep(0.01))
for i in range(5):
    config.save({sys.argv[1]: i})
"""
        writers = [subprocess.Popen([sys.executable, "-c", code, name], env=env) for name in ("one", "two")]
        self.assertEqual([writer.wait(timeout=10) for writer in writers], [0, 0])
        self.assertEqual(json.loads((self.saved / "config.json").read_text()), {"one": 4, "two": 4})

    def test_env_files_merge_and_stand_behind_config_values(self):
        (paths.personal() / ".env").write_text("# keys\nFAR=1\nBOTH=far\n")
        (self.project / ".env").write_text("export BOTH='near'")
        found = self.config.env()
        self.assertEqual((found["FAR"], found["BOTH"]), ("1", "near"))
        self.config.set_env("BOTH", "new")
        self.config.set_env("MORE", "2")
        self.assertEqual((paths.personal() / ".env").read_text(), "# keys\nFAR=1\nBOTH=new\nMORE=2\n")  # secrets stay at home
        self.assertEqual((paths.personal() / ".env").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.config.resolve("$MORE"), self.config.resolve("plain")), ("2", "plain"))

    def test_conversation_with_a_model(self):
        server = HTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        self.config.save({"provider": "test", "model": "a", "providers": {"test": {"url": url}}})
        provider, model = self.llm.current()
        self.assertEqual((provider.key, model), ("$TEST_API_KEY", "a"))
        self.assertEqual(asyncio.run(self.llm.models(provider)), ["a", "b"])
        with self.assertRaisesRegex(RuntimeError, "test answered 401: wrong key"):
            asyncio.run(self.llm.complete([{"role": "user", "content": "hello"}]))
        os.environ["TEST_API_KEY"] = "secret"
        pieces = []
        extensions.before("extensions.llm.stream")(lambda call: setattr(call, "result", pieces.append(call.args[0])))
        reply = asyncio.run(self.llm.complete([{"role": "user", "content": "hello", "_extras": {"test.note": 1}}]))
        self.assertEqual((reply, pieces), ({"role": "assistant", "content": "hello"}, ["he", "llo"]))
        self.assertEqual(Model.sent, [{"role": "user", "content": "hello"}])  # what extensions keep in a message is not sent
        Model.down, said = 3, []  # unavailable: tried again at once, then at the pace of WAITS, and said once
        extensions.before("extensions.llm.waiting")(lambda call: setattr(call, "result", said.append(str(call.args[0]))))
        with mock.patch.object(self.llm, "WAITS", ((0, 0.01),)):
            reply = asyncio.run(self.llm.complete([{"role": "user", "content": "hello"}]))
        self.assertEqual((reply["content"], Model.down, said), ("hello", 0, ["test answered 503: overloaded"]))
        from plugins.a0lite.heal.extensions.heal import EMPTY

        Model.empty, asked = 1, [{"role": "user", "content": "hello"}]  # an empty reply: asked for again as it was
        self.assertEqual(asyncio.run(self.llm.complete(asked))["content"], "hello")
        Model.empty = 2  # empty again: asked with a notice behind the conversation, which stays as it was
        self.assertEqual((asyncio.run(self.llm.complete(asked))["content"], len(asked)), (EMPTY, 1))
        Model.empty = 3
        with self.assertRaisesRegex(RuntimeError, "three empty replies"):
            asyncio.run(self.llm.complete(asked))

    def test_openai_resumes_chat_over_responses_and_recovers_the_full_input_over_http(self):
        from extensions import _ws, chat

        posts = []

        class OpenAI(Model):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                posts.append((self.path, self.headers["Authorization"], body))
                self.answer('data: {"type":"response.output_text.delta","delta":"ok"}\n\ndata: {"type":"response.completed"}\n\n')

        url = self.serve(OpenAI)
        os.environ["OPENAI_API_KEY"] = "secret"
        body = {"reasoning_effort": "low", "max_completion_tokens": 500, "stream": True, "stream_options": {"include_usage": True}}
        self.config.save({"provider": "openai", "model": "gpt-4.1", "providers": {"openai": {"url": url, "body": body}}})
        provider, _ = self.llm.current()
        self.assertEqual((provider.api, provider.key), ("responses", "$OPENAI_API_KEY"))
        self.assertEqual(asyncio.run(self.llm.models(provider)), ["a", "b"])
        self.enterContext(mock.patch("urllib.request.getproxies", return_value={}))
        reader, writer = socket_pair()
        connect = self.enterContext(mock.patch.object(_ws, "connect", side_effect=[(reader, writer), ConnectionError()]))
        send = self.enterContext(mock.patch.object(_ws, "send"))
        thought = {"type": "reasoning", "encrypted_content": "cipher", "summary": []}
        call = {"type": "function_call", "name": "lookup", "arguments": "{}", "call_id": "c"}
        usage = {"input_tokens": 7, "output_tokens": 2, "total_tokens": 9, "input_tokens_details": {"cached_tokens": 3}}
        events = [{"type": "response.output_item.done", "item": item} for item in (thought, call)]
        events += [{"type": "response.completed", "response": {"id": "r", "usage": usage}}, EOFError()]
        self.enterContext(mock.patch.object(_ws, "receive", side_effect=events))
        tools = [{"type": "function", "function": {"name": "lookup", "parameters": {}}}]
        history = [{"role": "system", "content": "short"}, {"role": "user", "content": "hi"},
                   {"role": "assistant", "content": "hello", "_extras": {"codex.reasoning": [thought]}},
                   {"role": "user", "content": "look up"}]
        shown = []

        async def run():
            history.append(await self.llm.complete(history, shown.append, tools))
            self.assertEqual(history[-1]["tool_calls"][0]["id"], "c")
            self.assertEqual(self.llm.usage["prompt_tokens_details"]["cached_tokens"], 3)
            history.append({"role": "tool", "tool_call_id": "c", "content": "value"})
            await self.llm.complete(json.loads(json.dumps(history)), shown.append, tools)
            self.config.save({"model": "other"})
            await self.llm.complete(history, shown.append, tools)
            chat.end()

        asyncio.run(asyncio.wait_for(run(), 5))
        self.assertEqual(shown, ["ok", "ok"])
        self.assertEqual(connect.await_args.args, (url + "/responses", {"Authorization": "Bearer secret", "User-Agent": "a0lite"}))
        writer.close.assert_called_once()
        first, delta = [json.loads(c.args[1]) for c in send.await_args_list]
        self.assertFalse({"stream", "stream_options", "background", "reasoning_effort", "max_completion_tokens"}.intersection(first))
        self.assertEqual((first["store"], first["reasoning"], first["max_output_tokens"]), (False, {"effort": "low"}, 500))
        self.assertEqual(first["include"], ["reasoning.encrypted_content"])
        self.assertEqual(first["input"][0], {"role": "developer", "content": "short"})
        self.assertEqual(first["input"][2], {"role": "assistant", "content": [{"type": "output_text", "text": "hello"}]})
        self.assertEqual(first["tools"], [{"type": "function", "name": "lookup", "strict": False, "parameters": {}}])
        result = {"type": "function_call_output", "call_id": "c", "output": "value"}
        self.assertEqual((delta["previous_response_id"], delta["input"]), ("r", [result]))
        (path, auth, full), (_, _, changed) = posts
        self.assertEqual((path, auth, full["stream"]), ("/responses", "Bearer secret", True))
        self.assertNotIn("previous_response_id", full)
        self.assertEqual(full["input"], [*first["input"], thought, call, result])
        self.assertEqual(changed["input"], [*first["input"], call, result])
        self.assertEqual(self.llm.current()[0].body, body)

    def test_responses_replaces_old_or_closed_sockets_on_the_next_request(self):
        from extensions import _ws, responses

        self.enterContext(mock.patch("urllib.request.getproxies", return_value={}))
        self.addCleanup(responses.disconnect)
        clock = self.enterContext(mock.patch.object(responses, "time")).monotonic
        reader, writer = socket_pair()
        connect = self.enterContext(mock.patch.object(_ws, "connect", return_value=(reader, writer)))
        send = self.enterContext(mock.patch.object(_ws, "send"))
        done = {"type": "response.completed", "response": {"id": "r"}}
        self.enterContext(mock.patch.object(_ws, "receive", return_value=done))
        provider = self.llm.Provider("test", "http://localhost", "")
        messages = []

        async def run():
            for minute in (0, 44, 45, 46):
                clock.return_value = minute * 60
                reader.at_eof.return_value = minute == 46
                messages.append({"role": "user", "content": "hi"})
                await responses.stream(provider, "a", messages, None, None, {}, "")
                frame = json.loads(send.await_args.args[1])
                self.assertEqual("previous_response_id" in frame, minute == 44)
                self.assertEqual(len(frame["input"]), 1 if minute == 44 else len(messages))

        asyncio.run(run())
        self.assertEqual((connect.await_count, writer.close.call_count), (3, 2))

    def test_openai_translates_saved_parameters_without_overriding_native_fields(self):
        from extensions import reasoning, responses

        body = {"reasoning_effort": "low", "reasoning": {"effort": "high", "summary": "auto"}, "max_tokens": 100,
                "verbosity": "low", "response_format": {"type": "json_schema", "json_schema": {"name": "x", "schema": {}}},
                "tool_choice": {"type": "function", "function": {"name": "lookup"}}}
        self.assertEqual(responses.options(body), {
            "reasoning": {"effort": "high", "summary": "auto"}, "max_output_tokens": 100,
            "text": {"verbosity": "low", "format": {"type": "json_schema", "name": "x", "schema": {}}},
            "tool_choice": {"type": "function", "name": "lookup"},
        })

        self.config.save({"provider": "openai", "model": "gpt-5", "providers": {"openai": {"body": body}}})
        self.assertEqual(reasoning.level(), "high")
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(reasoning.reasoning("medium"))
        self.assertEqual(responses.options(self.llm.current()[0].body)["reasoning"], {"effort": "medium", "summary": "auto"})

    def test_legacy_models_chat_parameters_and_explicit_chat_keep_chat_completions(self):
        sent = []

        async def events(provider, path, body):
            sent.append((path, body))
            yield {"choices": [{"delta": {"content": "ok"}}]}

        self.enterContext(mock.patch.object(self.llm, "events", events))
        self.assertEqual(self.llm.providers()["openrouter"].api, "chat")
        for model, extra in (("gpt-3.5-turbo", {}), ("gpt-4-0613", {}), ("gpt-4o", {"body": {"stop": "end"}}),
                             ("gpt-4o", {"api": "chat", "body": {"stop": None, "reasoning_effort": "low"}})):
            self.config.save({"provider": "openai", "model": model, "providers": {"openai": {"headers": {"X-Test": "1"}, **extra}}})
            asyncio.run(self.llm.complete([{"role": "user", "content": "hi"}], lambda _: None))
            self.assertEqual(sent[-1][0], "/chat/completions")
        self.assertEqual(sent[-2][1]["stop"], "end")
        self.assertEqual(sent[-1][1]["reasoning_effort"], "low")

    def test_openai_does_not_switch_apis_on_errors_or_accept_a_truncated_stream(self):
        seen, shown = [], []

        async def events(provider, path, body):
            seen.append(path)
            yield {"type": "response.refusal.delta", "delta": "no"}
            if error:
                yield error

        self.enterContext(mock.patch.object(self.llm, "events", events))
        self.config.save({"provider": "openai", "model": "gpt-4o", "providers": {"openai": {"headers": {"X-Test": "1"}}}})
        error = {"type": "error", "status": 400, "message": "model does not support images in Responses"}
        with self.assertRaisesRegex(RuntimeError, "does not support images"):
            asyncio.run(self.llm.complete([], shown.append))
        error = None
        with self.assertRaises(self.llm.Unavailable):
            asyncio.run(self.llm.complete([], shown.append))
        self.assertEqual((seen, shown), (["/responses", "/responses"], ["no", "no"]))

    def test_chatgpt_subscription_signs_requests_renews_its_token_and_sends_reasoning_back(self):
        import plugins.a0lite.codex.extensions.codex as codex

        server = HTTPServer(("127.0.0.1", 0), Codex)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        self.enterContext(mock.patch.object(codex, "AUTH", url))
        self.config.save({"provider": "sub", "model": "a", "providers": {"sub": {"url": url, "api": "codex", "key": ""}}})
        provider, tools = self.llm.current()[0], [{"type": "function", "function": {"name": "terminal", "parameters": {}}}]
        with self.assertRaisesRegex(RuntimeError, "Not signed in"):
            asyncio.run(self.llm.models(provider))
        self.config.set_env(codex.ACCESS, token(time.time() - 1))  # ran out: renewed with the refresh token, both kept
        self.config.set_env(codex.REFRESH, "old")
        self.assertEqual(asyncio.run(self.llm.models(provider)), ["a", "b"])
        self.assertEqual((self.config.env()[codex.ACCESS], self.config.env()[codex.REFRESH]), (Codex.fresh, "old+"))
        messages = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
        Codex.failing = [{"type": "invalid_request_error", "message": "bad input"}]  # raised at once, by its message
        with self.assertRaisesRegex(RuntimeError, "^sub: bad input$"):
            asyncio.run(self.llm.complete(messages, tools=tools))
        busy = {"type": "service_unavailable_error", "code": "server_is_overloaded", "message": "overloaded"}
        Codex.failing = [busy, {"type": "server_error", "message": "try again"}]  # the backend was busy: tried again
        with mock.patch.object(self.llm, "WAITS", ((0, 0.01),)):
            messages.append(asyncio.run(self.llm.complete(messages, tools=tools)))
        call = {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}
        thought = {"codex.reasoning": [{"type": "reasoning", "id": "r1", "encrypted_content": "x", "summary": [{"type": "summary_text", "text": "hm"}]}], "llm.reasoning": "hm"}  # kept with the reply, so with the chat: the summary to read too
        self.assertEqual(messages[-1], {"role": "assistant", "content": "", "tool_calls": [call], "_extras": thought})
        messages.append({"role": "tool", "tool_call_id": "c1", "content": "done"})
        reply = asyncio.run(self.llm.complete(messages, lambda text: None, tools))
        self.assertEqual((reply, self.llm.usage["total_tokens"]), ({"role": "assistant", "content": "hello"}, 7))
        first, second = Codex.asked
        self.assertNotIn("instructions", first)
        self.assertEqual((first["store"], first["tools"][0]["name"]), (False, "terminal"))
        self.assertIs(first["tools"][0]["strict"], False)
        self.assertEqual(first["reasoning"], {"summary": "auto"})
        self.assertEqual(first["input"], [
            {"role": "developer", "content": "be brief"},
            {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        ])
        self.assertEqual(second["input"], [
            *first["input"],
            {"type": "reasoning", "id": "r1", "encrypted_content": "x", "summary": [{"type": "summary_text", "text": "hm"}]},
            {"type": "function_call", "call_id": "c1", "name": "terminal", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "c1", "output": "done"},
        ])
        self.config.save({"providers": {"sub": {"body": {"instructions": "custom"}}}})
        asyncio.run(self.llm.complete(messages, lambda text: None, tools))
        self.assertEqual(Codex.asked[-1]["instructions"], "custom")
        self.assertEqual(Codex.asked[-1]["input"], second["input"][1:])

    def test_codex_sends_only_new_items_on_the_same_socket(self):
        from extensions import chat
        server = HTTPServer(("127.0.0.1", 0), SocketCodex)
        server.frames = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.enterContext(mock.patch.object(Codex, "asked", []))
        self.enterContext(mock.patch("urllib.request.getproxies", return_value={}))
        self.config.set_env("CODEX_ACCESS_TOKEN", Codex.fresh)
        url = f"http://127.0.0.1:{server.server_port}"
        self.config.save({"provider": "codex", "model": "a", "providers": {"codex": {"url": url}}})
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 70000}}
        messages = [{"role": "user", "content": [image]}]

        async def run():
            try:
                messages.append(await self.llm.complete(messages))
                messages.append({"role": "tool", "tool_call_id": "c", "content": "result"})
                messages.append(await self.llm.complete(messages, lambda _: None))
                self.assertEqual(self.llm.usage["prompt_tokens_details"]["cached_tokens"], 5)
                messages[0] = {"role": "user", "content": "edited"}
                messages.append(await self.llm.complete(messages, lambda _: None))
                messages.append({"role": "user", "content": "next"})
                await self.llm.complete(messages)
            finally:
                chat.end()

        asyncio.run(asyncio.wait_for(run(), 5))
        self.assertEqual(server.headers["Authorization"], f"Bearer {Codex.fresh}")
        self.assertEqual(server.headers["OpenAI-Beta"], "responses_websockets=2026-02-06")
        first, delta, edited, stale = server.frames
        self.assertEqual((first["type"], first["stream"]), ("response.create", True))
        self.assertNotIn("previous_response_id", first)
        self.assertEqual(delta["previous_response_id"], "0")
        self.assertEqual(delta["input"], [{"type": "function_call_output", "call_id": "c", "output": "result"}])
        self.assertNotIn("previous_response_id", edited)
        self.assertEqual(stale["previous_response_id"], "2")
        self.assertNotIn("previous_response_id", Codex.asked[0])
        self.assertEqual(len(Codex.asked[0]["input"]), len(messages))

    def test_codex_removes_refused_images_but_keeps_them_on_broken_streams(self):
        from extensions import _ws, agent, chat, paste
        from plugins.a0lite.codex.extensions import codex

        self.config.set_env(codex.ACCESS, Codex.fresh)
        self.config.save({"provider": "codex", "model": "a"})
        self.enterContext(mock.patch("urllib.request.getproxies", return_value={}))
        self.enterContext(mock.patch.object(_ws, "connect", return_value=socket_pair()))
        send = self.enterContext(mock.patch.object(_ws, "send"))
        refused = {"type": "error", "status": 400, "error": {"message": "bad image"}}
        partial = {"type": "response.output_text.delta", "delta": "cut"}
        calling = {"type": "response.output_item.added", "item": {"type": "function_call"}}
        ok = [{"type": "response.output_text.delta", "delta": "ok"}, {"type": "response.completed", "response": {"id": "r"}}]
        events = [*ok, refused, *ok, partial, ConnectionError(), *ok, calling, EOFError(), *ok, refused, *ok, *ok]
        self.enterContext(mock.patch.object(_ws, "receive", side_effect=events))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        chat.new()
        chat.save()
        log = chat.folder() / "messages.jsonl"

        async def run():
            try:
                for data, kept in ((b"good", 1), (b"bad", 1), (None, 1), (None, 1), (None, 0), (None, 0)):
                    agent.keep({"role": "user", "content": [paste.picture("image/png", data)] if data else "next"})
                    self.assertEqual(await agent.respond(), "ok")
                    self.assertEqual(log.read_text().count("data:image/"), kept)
            finally:
                chat.end()

        asyncio.run(asyncio.wait_for(run(), 5))
        frames = [json.loads(call.args[1]) for call in send.await_args_list]
        self.assertEqual([i for i, frame in enumerate(frames) if "previous_response_id" in frame], [1, 3, 5, 7, 9])
        self.assertEqual(log.read_text().count("An image was here"), 2)
        self.assertNotIn('"cut"', log.read_text())

    def serve(self, handler) -> str:
        """Start a server of the handler; its address."""
        server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_claude_gets_its_thinking_back_as_it_came_until_the_history_is_edited(self):
        own = {"url": self.serve(Claude), "api": "anthropic", "key": "secret", "headers": {"anthropic-version": "v"}}
        self.config.save({"provider": "own", "model": "a", "providers": {"own": own}})
        tools = [{"type": "function", "function": {"name": "terminal", "parameters": {"type": "object"}}}]
        self.assertEqual(asyncio.run(self.llm.models(self.llm.current()[0])), ["a", "b"])
        messages = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
        messages.append(asyncio.run(self.llm.complete(messages, tools=tools)))
        call = {"id": "t1", "type": "function", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}}
        came = [{"type": "thinking", "thinking": "hm", "signature": "s"}, {"type": "tool_use", "id": "t1", "name": "terminal", "input": {"command": "ls"}}]
        self.assertEqual(messages[-1], {"role": "assistant", "content": "", "tool_calls": [call], "_extras": {"anthropic.content": came, "llm.reasoning": "hm"}})
        picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,eA=="}}
        messages += [{"role": "tool", "tool_call_id": "t1", "content": "done"}, {"role": "user", "content": [picture]}]
        reply = asyncio.run(self.llm.complete(messages, lambda text: None, tools))
        self.assertEqual(reply, {"role": "assistant", "content": "hello"})
        counted = {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10, "prompt_tokens_details": {"cached_tokens": 3}}
        self.assertEqual(self.llm.usage, counted)  # what was read from the cache and written there is part of the prompt
        first, second = Claude.asked
        self.assertEqual((first["system"], first["max_tokens"], first["cache_control"]), ("be brief", 9, {"type": "ephemeral"}))
        self.assertEqual(first["tools"], [{"name": "terminal", "description": "", "input_schema": {"type": "object"}}])
        self.assertEqual(first["messages"], [{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        result = {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "done"}]}
        image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "eA=="}}
        self.assertEqual(second["messages"][1:], [{"role": "assistant", "content": came}, {"role": "user", "content": [result, image]}])
        messages[0]["content"] = "edited"  # as a compaction does: the thinking is refused, and the conversation goes on without it
        self.assertEqual(asyncio.run(self.llm.complete(messages, lambda text: None, tools))["content"], "hello")
        self.assertEqual((len(Claude.asked), messages[2]["_extras"], Claude.asked[-1]["messages"][1]["content"]), (4, {"llm.reasoning": "hm"}, came[1:]))  # what was read of it stays

    def test_gemini_takes_its_key_in_its_own_header_and_gets_what_it_signed_back(self):
        own = {"url": self.serve(Gemini), "api": "gemini", "key": "secret"}
        self.config.save({"provider": "own", "model": "a", "providers": {"own": own}})
        tools = [{"type": "function", "function": {"name": "terminal", "parameters": {"type": "object"}}}]
        self.assertEqual(asyncio.run(self.llm.models(self.llm.current()[0])), ["a", "b"])  # those that write text
        messages = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
        messages.append(asyncio.run(self.llm.complete(messages, tools=tools)))
        call = {"id": "call_1", "type": "function", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}}
        came = [{"functionCall": {"name": "terminal", "args": {"command": "ls"}}, "thoughtSignature": "s"}]
        self.assertEqual(messages[-1], {"role": "assistant", "content": "", "tool_calls": [call], "_extras": {"gemini.parts": came}})
        picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,eA=="}}
        messages += [{"role": "tool", "tool_call_id": "call_1", "content": "done"}, {"role": "user", "content": [picture]}]
        reply = asyncio.run(self.llm.complete(messages, lambda text: None, tools))
        self.assertEqual(reply, {"role": "assistant", "content": "hello"})
        counted = {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9, "prompt_tokens_details": {"cached_tokens": 3}}
        self.assertEqual(self.llm.usage, counted)
        first, second = Gemini.asked
        self.assertEqual(first["systemInstruction"], {"parts": [{"text": "be brief"}]})
        declared = [{"name": "terminal", "description": "", "parametersJsonSchema": {"type": "object"}}]
        self.assertEqual((first["tools"], first["contents"]), ([{"functionDeclarations": declared}], [{"role": "user", "parts": [{"text": "hi"}]}]))
        result = {"functionResponse": {"name": "terminal", "response": {"output": "done"}}}
        image = {"inlineData": {"mimeType": "image/png", "data": "eA=="}}
        self.assertEqual(second["contents"][1:], [{"role": "model", "parts": came}, {"role": "user", "parts": [result, image]}])

    def test_images_a_model_refuses_are_removed_the_newest_first_and_the_request_is_sent_again(self):
        import extensions.agent as agent
        import extensions.chat as chat
        import plugins.a0lite.image.extensions.refused as refused
        from extensions.paste import picture

        server = HTTPServer(("127.0.0.1", 0), Picky)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.config.save({"provider": "test", "model": "a", "providers": {"test": {"url": f"http://127.0.0.1:{server.server_port}", "key": ""}}})
        written = []
        extensions.before("core.ui.write")(lambda call: setattr(call, "result", written.append(call.args[0])))
        shown = {"role": "user", "content": [{"type": "text", "text": "see"}, picture("image/png", b"x")]}
        removed = [{"type": "text", "text": "see"}, {"type": "text", "text": refused.REMOVED}]

        def ask(limit: int, broken: bool = False) -> tuple:
            """A conversation of an image, a reply and two more images, sent to a model that takes `limit` of them."""
            Picky.limit, Picky.broken, Picky.asked = limit, broken, 0
            agent.messages.clear()
            chat.new()
            chat.save()
            for message in (shown, {"role": "assistant", "content": "ok"}, shown, shown):
                agent.keep(json.loads(json.dumps(message)))
            try:
                reply = asyncio.run(self.llm.complete(agent.messages, lambda text: None))["content"]
            except RuntimeError as error:
                reply = str(error)[:21]
            saved = [message["content"] for message in chat.lines(chat.folder() / "messages.jsonl")]
            return reply, Picky.asked, [message["content"] == removed for message in agent.messages if message["role"] == "user"], saved

        reply, asked, gone, saved = ask(3)  # takes them all
        self.assertEqual((reply, asked, gone, written), ("3", 1, [False, False, False], []))
        reply, asked, gone, saved = ask(1)  # too many: without those since its last reply it answers, and the older one stays
        self.assertEqual((reply, asked, gone), ("1", 2, [False, True, True]))
        self.assertEqual((saved, written), ([shown["content"], "ok", removed, removed], ["The model refused the images of this conversation: 2 removed."]))
        self.assertEqual(len(list(chat.folder().glob("messages.*.jsonl"))), 1)  # the conversation with them is kept beside
        reply, asked, gone, saved = ask(0)  # takes none: the older one goes too
        self.assertEqual((reply, asked, gone, saved), ("0", 3, [True, True, True], [removed, "ok", removed, removed]))
        reply, asked, gone, saved = ask(3, broken=True)  # refused for another reason: nothing is removed
        self.assertEqual((reply, asked, gone), ("test answered 400: da", 3, [False, False, False]))
        self.assertEqual((saved[0], len(written)), (shown["content"], 2))

    def test_params_of_provider_and_model_merge_across_roots_and_are_set_by_path(self):
        import extensions.params as params

        far = {"url": "u", "body": {"keep": 1, "drop": 2, "deep": {"a": 1}}, "models": {"org/m.1": {"body": {"deep": {"b": 2}}}}}
        (paths.personal() / "config.json").write_text(json.dumps({"providers": {"far": far}}))
        config.layers = None  # as a restart: the file is read
        self.config.save({"provider": "far", "model": "org/m.1"})
        with contextlib.redirect_stdout(io.StringIO()):
            params.params("temperature=0.7 deep/c=high drop= providers/far/body/top=true providers/far/models/other/body/x=1")
        self.assertEqual(self.llm.current()[0].body, {"keep": 1, "deep": {"a": 1, "b": 2, "c": "high"}, "top": True, "temperature": 0.7})
        saved = json.loads((self.saved / "config.json").read_text())["providers"]["far"]
        own = {"body": {"temperature": 0.7, "deep": {"c": "high"}, "drop": None}}
        self.assertEqual(saved, {"body": {"top": True}, "models": {"org/m.1": own, "other": {"body": {"x": 1}}}})
        self.config.save({"model": "other"})
        self.assertEqual(self.llm.current()[0].body, {"keep": 1, "drop": 2, "deep": {"a": 1}, "top": True, "x": 1})
        with self.assertRaisesRegex(ValueError, "full path"):
            params.params("providers/far/top=1")

    def test_reasoning_is_a_level_in_the_field_the_provider_names_and_default_takes_it_back(self):
        import extensions.reasoning as reasoning

        far = {"url": "u", "reasoning": {"field": "think/effort", "levels": ["low", "high"]}}
        self.config.save({"provider": "far", "model": "m", "providers": {"far": far, "plain": {"url": "u"}}})
        self.assertEqual((reasoning.known(), reasoning.level()), (("think/effort", ["low", "high"]), "default"))
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            asyncio.run(reasoning.reasoning("high"))
            asyncio.run(reasoning.reasoning(""))  # no terminal to ask in: it says what is set
        self.assertEqual((self.llm.current()[0].body, shown.getvalue()), ({"think": {"effort": "high"}}, "Reasoning changed to high\nhigh\n"))
        asyncio.run(reasoning.reasoning("default"))
        self.assertEqual((self.llm.current()[0].body, reasoning.level()), ({}, "default"))
        self.config.save({"provider": "plain"})  # a provider that names nothing: the usual field, every level, and any other value
        asyncio.run(reasoning.reasoning("extreme"))
        self.assertEqual((reasoning.known(), self.llm.current()[0].body), (("reasoning_effort", reasoning.LEVELS), {"reasoning_effort": "extreme"}))

    def test_conversation_is_kept_with_the_chat_and_comes_back_with_it(self):
        import extensions.agent as agent
        import extensions.chat as chat

        chat.new()
        chat.save()
        said = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
        for message in said:
            agent.keep(message)
        id = chat.meta["id"]
        agent.messages.clear()
        chat.load(id)
        self.assertEqual(agent.messages, said)

    def test_pastes_are_markers_that_go_as_one_and_reach_the_model_in_full(self):
        import extensions.agent as agent
        import extensions.input as box
        import extensions.paste as paste

        import extensions.chat as chat

        chat.new()
        shot = self.home / "shot.png"
        shot.write_bytes(b"\x89PNG")
        self.enterContext(mock.patch.object(paste.sys, "platform", "linux"))
        self.enterContext(mock.patch.object(paste, "CLIPBOARD", [["cat", str(shot)]]))
        field = box.Box()
        for text in ("see ", "x" * 3000, " and ", str(shot)):  # the path of an image stays text
            box.insert(field, text)
        box.press(field, "paste")
        box.insert(field, " now")
        self.assertEqual(field.text, f"see [Pasted 2kb: {'x' * 24}…] and {shot}[Image] now")
        file = chat.folder() / "uploads" / "1.png"
        self.assertEqual(file.read_bytes(), b"\x89PNG")
        picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw=="}}
        marked = {"type": "text", "text": f"[Image {file}]"}
        again = {"type": "text", "text": f" and again [Image {file}]"}
        self.assertEqual(agent.content("[Image] and again [Image]"), [marked, picture, again])  # behind its marker, once
        text = {"type": "text", "text": f"see {'x' * 3000} and {shot}[Image {file}]"}
        self.assertEqual(agent.content(field.text), [text, picture, {"type": "text", "text": " now"}])
        field.cursor = field.text.index(" and")
        box.press(field, "backspace")
        self.assertEqual(field.text, f"see  and {shot}[Image] now")
        field.cursor = field.text.index("[Image")
        box.press(field, "delete")
        self.assertEqual(field.text, f"see  and {shot} now")
        box.press(field, "paste")
        self.assertEqual(field.text, f"see  and {shot}[Image #2] now")
        self.assertEqual(paste.mark("y" * 3000), f"[Pasted 2kb #2: {'y' * 24}…]")

    def test_paste_previews_keep_the_original_text_distinct(self):
        from extensions import agent, paste

        text = " \r\nHello,\t now   we\nwill do something " + "x" * 1100
        first, second = paste.shorten(text), paste.shorten(text + "!")
        self.assertEqual(first, "[Pasted 1kb: Hello, now we will do so…]")
        self.assertEqual(second, "[Pasted 1kb #2: Hello, now we will do so…]")
        self.assertEqual(paste.shorten(text), first)
        self.assertEqual(agent.content(first + second), text + text + "!")
        self.assertEqual(paste.preview("x" * 25 + "  \n"), "x" * 25)
        self.assertEqual(paste.preview("\t \n"), "")
        lines = "\n" * 12 + "[a].* [b]  \t "
        marker = paste.shorten(lines)
        self.assertEqual(marker, "[Pasted 1kb #3: [a].* [b]]")
        self.assertEqual(paste.expand_text(marker + "]"), lines + "]")

    def test_terminal_paste_uses_clipboard_for_empty_paste_or_ctrl_v(self):
        import extensions.input as box
        import extensions.chat as chat
        import extensions.paste as paste

        chat.new()
        field = box.Box()
        png = b"\x89PNG"
        start, end = b"\x1b[200~", b"\x1b[201~"

        with (
            mock.patch.object(box, "boxes", [field]),
            mock.patch.object(box, "draw"),
            mock.patch.object(paste, "clipboard_image", side_effect=[png, png, None]) as clipboard,
        ):
            box.on_input(start + b"hello" + end)
            self.assertEqual(field.text, "hello")
            box.on_input(start)
            clipboard.assert_not_called()
            box.on_input(end)
            self.assertEqual(field.text, "hello[Image]")
            box.on_input(b"\x16")
            self.assertEqual(field.text, "hello[Image][Image #2]")
            box.on_input(start + end)
            self.assertEqual(field.text, "hello[Image][Image #2]")
            self.assertEqual(clipboard.call_count, 3)

            clipboard.reset_mock()
            dialog = box.Box(label="Name")
            box.boxes.append(dialog)
            box.on_input(start + end)
            self.assertEqual(dialog.text, "")
            clipboard.assert_not_called()

    def test_mac_clipboard_image_uses_a_temporary_file(self):
        import extensions.paste as paste

        png = b"\x89PNG\r\n\x1a\n"

        def osascript(command, **kwargs):
            nonlocal image
            image = Path(command[-1])
            self.assertEqual(command[0], "/usr/bin/osascript")
            image.write_bytes(png)

        image = None
        with mock.patch.object(paste.sys, "platform", "darwin"), mock.patch.object(paste.subprocess, "run", osascript):
            self.assertEqual(paste.clipboard_image(), png)
        self.assertFalse(image.parent.exists())

    def test_command_sent_to_a_session_runs_there_and_its_output_comes_back(self):
        import extensions.chat as chat
        import extensions.input as box
        import extensions.session as session
        from core import commands, kernel, ui

        os.environ["HOME"] = str(self.home)  # kernel.run discovers ~/.agents/skills
        commands.command("ping", "Ping")(lambda args: ui.write(f"pong {args} {box.asking()}") or 3)
        self.enterContext(mock.patch.object(box, "on_terminal", lambda: True))
        self.assertTrue(box.asking())  # the user is at the keyboard, whoever sends a command is not
        chat.new()

        async def both() -> tuple:
            await session.serve(None)
            self.assertTrue(session.running(chat.meta["id"]))
            with contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()):
                argv = ["--session=" + chat.meta["id"], "ping", "x"]
                code = await extensions.configure(argv)
                argv = ["--session=nobody", "ping"]
                missing = await extensions.configure(argv)
            chat.end()
            return code, missing, printed.getvalue()

        self.assertEqual(asyncio.run(both()), (3, 1, "pong x False\n"))
        self.assertFalse(session.running("nobody"))

    def test_cache_hits_use_all_prompt_tokens(self):
        import extensions.statusline as statusline
        import extensions.cache as cache
        import extensions.agent as agent
        import extensions.compact as compact
        import extensions.input as box

        def request(prompt: int, hit: int | None) -> str:
            self.llm.usage.clear()
            self.llm.usage.update(prompt_tokens=prompt, total_tokens=prompt + 10)
            if hit is not None:
                self.llm.usage["prompt_tokens_details"] = {"cached_tokens": hit}
            cache.count(None)
            return statusline.items()["cache"].text

        self.assertEqual(request(1000, 0), "↺ 0.0%")
        self.assertEqual(request(1500, 1000), "↺ 66.7%")
        self.assertEqual(request(2100, None), "↺ 66.7%")  # no cache usage reported
        self.assertEqual(compact.report()[-3:], [
            "Prompt cache hits:",
            "Last request   66.7% 1.0K of 1.5K",
            "Conversation   40.0% 1.0K of 2.5K",
        ])
        self.assertIn("cache", statusline.arranged()[1])  # counted, and shown only once the user turns it on
        with mock.patch.object(statusline, "items", wraps=statusline.items) as items:
            box.refresh()
            items.assert_called_once()
        self.assertNotIn("↺ 66.7%", "".join(box.above(box.Box())))
        self.assertRegex(box.above(box.Box())[0], r"^\S+m/\x1b\[39;2m\S+/work\x1b\[22m  \S+m⊞\x1b\[39;2m 0\x1b\[22m$")  # the status line: an item's mark stands out
        agent.restart([])
        self.assertEqual(statusline.items()["cache"].text, "")
        self.assertNotIn("Prompt cache", "\n".join(compact.report()))

    def test_status_items_fill_rows_without_being_broken(self):
        from extensions.statusline import pack

        self.assertEqual(pack(["aaa", "bbb"], 20), [["aaa", "bbb"]])
        self.assertEqual(pack(["aaaa", "bbbbbbbb", "cc"], 10), [["aaaa", "cc"], ["bbbbbbbb"]])  # a short one fills the gap
        self.assertEqual(pack(["aaaaaaaaaaaaaa", "bb"], 10), [["aaaaaaaaaaaaaa"], ["bb"]])  # too wide: its own row, which the box cuts

    def test_automatic_compaction_distinguishes_tool_results_from_an_answer(self):
        from extensions import agent, compact

        with mock.patch.object(compact, "size", return_value=150_000), mock.patch.object(compact, "compact", mock.AsyncMock()) as ask:
            asyncio.run(agent.more(True))
            asyncio.run(agent.more(False))
        self.assertEqual(ask.await_args_list, [mock.call(config.prompt("compaction-midturn")), mock.call(config.prompt("compaction-replied"))])

    def test_compaction_retries_broken_summaries_without_showing_or_keeping_the_pieces(self):
        from extensions import agent, compact

        self.config.save({"context": {"compact": 1}})
        agent.keep({"role": "user", "content": "continue the task"})
        asked = []

        async def summary(messages, on_text):
            asked.append(messages[:])
            if len(asked) == 2:
                return {"content": "whole handoff"}
            on_text("partial handoff")
            raise self.llm.Unavailable("WebSocket interrupted")

        with mock.patch.object(self.llm, "complete", summary), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(asyncio.run(agent.more(True)), [config.prompt("compaction-continue")])
            self.assertEqual(asked[0], asked[1])
            self.assertTrue(agent.messages[-1]["content"].endswith("whole handoff"))
            previous = agent.messages[:]
            with self.assertRaises(self.llm.Unavailable):
                asyncio.run(compact.compact())
        self.assertEqual(len(asked) - 2, agent.CUTS + 1)
        self.assertEqual(agent.messages, previous)
        self.assertNotIn("partial handoff", out.getvalue())

    def test_compaction_counts_tokens_and_starts_the_conversation_over(self):
        import extensions.agent as agent
        import extensions.chat as chat
        import extensions.compact as compact

        self.config.save({"context": {"compact": 10}})
        self.assertEqual(compact.limits(), {"compact": 10, "limit": 200_000})
        self.assertEqual((compact.tokens("150k"), compact.tokens("1.5K"), compact.tokens("900")), (150_000, 1500, 900))
        compact.show_context("10 200k")
        self.assertRaisesRegex(ValueError, "the smaller first", compact.show_context, "200k 10")
        chat.new()
        self.assertNotIn(".jsonl", compact.prompt())
        chat.save()
        self.assertTrue(compact.summary("handoff").endswith("handoff"))
        agent.keep({"role": "system", "content": "s" * 400})
        agent.keep({"role": "user", "content": "u" * 400})
        self.assertEqual(compact.size(), compact.estimate(agent.messages))
        compact.counted = (1, 5000)  # the provider counted the first message; the second is estimated on top
        self.assertEqual(compact.size(), 5000 + compact.estimate(agent.messages[1:]))
        agent.restart(agent.messages[:1])
        self.assertEqual(sorted(file.name for file in chat.folder().glob("messages*")), ["messages.1.jsonl", "messages.jsonl"])
        self.assertEqual(len((chat.folder() / "messages.jsonl").read_text().splitlines()), 1)
        log = chat.folder() / "messages.jsonl"
        previous = agent.messages[:]
        archive = chat.folder() / "messages.3.jsonl"
        archive.write_text("older")
        with mock.patch.object(config, "write", side_effect=OSError), self.assertRaises(OSError):
            agent.restart([])
        self.assertEqual((agent.messages, chat.lines(log), archive.read_text()), (previous, previous, "older"))

        import extensions.llm as llm

        told, written = [], []  # a compaction is work of the model: it says so, and whoever shows a turn shows it
        extensions.before("core.ui.write")(lambda call: setattr(call, "result", written.append(call.args[0])))
        extensions.before("extensions.agent.work")(lambda call: told.append("began"))
        extensions.after("extensions.agent.state")(lambda call: told.append(call.args[0]))
        extensions.after("extensions.agent.count")(lambda call: told.append(call.args[0]))
        extensions.after("extensions.agent.work")(lambda call: told.append(call.exception))
        llm.usage = {"prompt_tokens": 7}
        location = str(chat.folder() / "messages.<n>.jsonl")

        async def summary(messages, on_text):
            self.assertIn(location, messages[-1]["content"])
            self.assertTrue(messages[-1]["content"].endswith("keep the results"))

            async def replace():
                chat.change()

            with self.assertRaisesRegex(RuntimeError, "working on the conversation"):
                await asyncio.create_task(replace())
            return {"content": "the summary"}

        with mock.patch.object(llm, "complete", summary):
            asyncio.run(compact.compact("keep the results"))
        self.assertEqual(told, ["began", "Compacting", {"prompt_tokens": 7}, None])
        self.assertEqual([message["role"] for message in agent.messages], ["system", "user"])
        handoff = agent.messages[1]["content"]
        self.assertIn("the summary", handoff)
        self.assertIn(location, handoff)
        self.assertEqual(chat.lines(log)[1]["content"], handoff)
        self.assertRegex("".join(written[-2:]), r"^Context compacted \d+ to \d+ tokens\n✔ Done .* ↻1 ↑7 ↓0$")  # with the line of a response


if __name__ == "__main__":
    unittest.main()
