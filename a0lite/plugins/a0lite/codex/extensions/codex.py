"""A ChatGPT subscription as a provider: sign in with a code in the browser, models over the Responses API of Codex.

It brings the provider `codex`, and serves any provider with `"api": "codex"`. The tokens are kept in `.env` like API keys.
"""

import asyncio
import base64
import copy
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from core import config
from core.extensions import Call, after, before, extensible

from extensions import chat, llm
from extensions.input import Box, draw, run

from . import _ws


PRESET = {
    "title": "OpenAI Codex",
    "description": "ChatGPT Plus/Pro subscription",
    "url": "https://chatgpt.com/backend-api/codex",
    "api": "codex",
    "key": "",
    "reasoning": {"field": "reasoning/effort"},
}
AUTH = "https://auth.openai.com"
CLIENT = "app_EMoamEEZ73f0CkXaXp7hrann"  # the Codex command line's, which the subscription is open to
VERSION = "1.0.0"  # the client version the list of models is asked for
VALID = 15 * 60  # seconds a code to sign in with can be used
ACCESS, REFRESH = "CODEX_ACCESS_TOKEN", "CODEX_REFRESH_TOKEN"
SIGN_IN = "Not signed in to ChatGPT. Run /provider and choose it again."
BUSY = {"server_error", "server_is_overloaded", "service_unavailable_error"}  # errors in the stream another try gets past

def post(url: str, values: dict, form: bool = False) -> dict:
    """The JSON answer to values posted as JSON or as a form; blocks."""
    data = urllib.parse.urlencode(values) if form else json.dumps(values)
    kind = "application/x-www-form-urlencoded" if form else "application/json"
    request = urllib.request.Request(url, data.encode(), {"Content-Type": kind, "User-Agent": "a0lite"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def claims(token: str) -> dict:
    """What an access token says: when it expires, and the account it is for."""
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


@extensible
def grant(values: dict) -> str:
    """Trade a code or a refresh token for new tokens and keep them; the access token."""
    tokens = post(f"{AUTH}/oauth/token", {"client_id": CLIENT, **values}, form=True)
    config.set_env(REFRESH, tokens["refresh_token"])
    config.set_env(ACCESS, tokens["access_token"])
    return tokens["access_token"]


@extensible
async def login() -> bool:
    """Show the address and the code to sign in with and wait until that is done; False when the dialog is left."""
    device = await asyncio.to_thread(post, f"{AUTH}/api/accounts/deviceauth/usercode", {"client_id": CLIENT})
    asked = {"device_auth_id": device["device_auth_id"], "user_code": device["user_code"]}
    label = f"Open {AUTH}/codex/device and enter the code {device['user_code']}"
    box = Box(label=label, choices=[], note="Waiting for you to sign in...")

    async def wait() -> None:
        try:
            code, until = None, time.monotonic() + VALID
            while not code:
                if time.monotonic() > until:
                    raise TimeoutError("the code is no longer valid. Leave with Esc and choose the provider again")
                await asyncio.sleep(int(device["interval"]))
                try:
                    code = await asyncio.to_thread(post, f"{AUTH}/api/accounts/deviceauth/token", asked)
                except urllib.error.HTTPError as e:
                    if e.code not in (403, 404):  # which say: not signed in yet
                        raise
            code = {"code": code["authorization_code"], "code_verifier": code["code_verifier"]}
            direct = {"grant_type": "authorization_code", "redirect_uri": f"{AUTH}/deviceauth/callback"}
            await asyncio.to_thread(grant, {**direct, **code})
            box.finished.set_result("done")
        except Exception as e:
            box.note = f"Error: {e}"
            draw(box)

    waiting = asyncio.create_task(wait())
    try:
        return bool(await run(box))
    finally:
        waiting.cancel()


@after("extensions.model.choose_provider")
async def sign_in(call: Call) -> None:
    """Choosing the provider in the dialog signs in, unless the user keeps a sign-in that is there."""
    if call.exception or not call.result or llm.providers()[call.result].api != "codex":
        return
    answer = "again"
    if config.env().get(REFRESH):
        choices = [("keep", "Stay signed in"), ("again", "Sign in again")]
        answer = await run(Box(label="Signed in to ChatGPT", choices=choices))
    if not answer or answer == "again" and not await login():
        call.result = None


@before("extensions.llm.auth")
def sign(call: Call) -> None:
    """Every request goes out with the access token, its account and the chat; a token that ran out is renewed first."""
    provider = call.args[0]
    if provider.api != "codex":
        return
    kept = config.env()  # read anew: another session may have renewed the tokens
    if not (access := kept.get(ACCESS)):
        raise RuntimeError(SIGN_IN)
    if claims(access)["exp"] < time.time() + 60:
        try:
            access = grant({"grant_type": "refresh_token", "refresh_token": kept[REFRESH]})
        except urllib.error.HTTPError:
            raise RuntimeError(SIGN_IN) from None
    account = claims(access)["https://api.openai.com/auth"]["chatgpt_account_id"]
    session = chat.meta.get("id", "a0lite")  # requests that name the same session find the prompt cached
    call.result = {"Authorization": f"Bearer {access}", "chatgpt-account-id": account, "session-id": session}


@before("extensions.llm.models")
async def models(call: Call) -> None:
    provider = call.args[0]
    if provider.api == "codex":
        with await asyncio.to_thread(llm.fetch, provider, f"/models?client_version={VERSION}") as response:
            call.result = sorted(model["slug"] for model in json.load(response)["models"])


def part(piece: dict, role: str) -> dict:
    """A content part of a message the way the Responses API names it."""
    if piece["type"] == "image_url":
        return {"type": "input_image", "image_url": piece["image_url"]["url"]}
    return {"type": "output_text" if role == "assistant" else "input_text", "text": piece["text"]}


def items(messages: list[dict]) -> list[dict]:
    """The conversation behind its system prompt as input of the Responses API."""
    found = []
    for message in messages:
        role, content, calls = message["role"], message.get("content") or "", message.get("tool_calls") or []
        found += message.get("_extras", {}).get("codex.reasoning", [])  # ahead of the calls it led to
        if role == "tool":
            found.append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": content})
        elif role != "system" and content:
            parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
            found.append({"role": role, "content": [part(piece, role) for piece in parts]})
        for call in calls:
            found.append({"type": "function_call", "call_id": call["id"], **call["function"]})
    return found


last = None  # route, reader, writer, settings, expected input prefix, response id
http_until = {}  # endpoint -> when to try the upgrade again


@after("extensions.chat.end")
def disconnect(call: Call | None = None) -> None:
    global last
    if last:
        last[2].close()
        last = None


@extensible
async def events(provider: llm.Provider, body: dict, reply: dict):
    """Only a completed response on this connection can stand in for an unchanged prefix."""
    global last
    url = provider.url.rstrip("/") + "/responses"
    direct = not provider.headers and not {"http", "https", "all"}.intersection(urllib.request.getproxies())
    if direct and time.monotonic() >= http_until.get(url, 0) and not {"input", "previous_response_id"}.intersection(provider.body):
        auth = await asyncio.to_thread(llm.auth, provider)
        route = provider.name, url, auth
        if last and last[0] != route:
            disconnect()
        settings = body.copy()
        inputs = settings.pop("input")
        frame = {"type": "response.create", **body}
        writer, started = None, False
        try:
            if last:
                _, reader, writer, options, prefix, previous = last
                last = None
                if settings == options and len(inputs) > len(prefix) and inputs[:len(prefix)] == prefix:
                    frame.update(previous_response_id=previous, input=inputs[len(prefix):])
            else:
                headers = {**auth, "User-Agent": "a0lite", "OpenAI-Beta": "responses_websockets=2026-02-06"}
                async with asyncio.timeout(10):
                    reader, writer = await _ws.connect(url, headers)
            async with asyncio.timeout(600):
                await _ws.send(writer, json.dumps(frame).encode())
                while True:
                    event = await _ws.receive(reader, writer)
                    kind, response = event["type"], event.get("response") or {}
                    error = event.get("error") or response.get("error") or event
                    if not started and error.get("code") in ("previous_response_not_found", "websocket_connection_limit_reached"):
                        break
                    started |= kind.startswith(("response.output_", "response.function_call"))
                    yield event
                    if kind == "response.completed":
                        if previous := response.get("id"):
                            options, prefix = copy.deepcopy((settings, inputs + items([reply])))
                            last = route, reader, writer, options, prefix, previous
                        return
                    if kind in ("response.failed", "error", "response.incomplete"):
                        return
        except (OSError, EOFError, ValueError, asyncio.LimitOverrunError) as e:
            if started:
                raise llm.Unavailable(f"{provider.name}: WebSocket interrupted") from e
            if writer is None:
                http_until[url] = time.monotonic() + 300
        finally:
            if writer and not last:
                writer.close()
    async for event in llm.events(provider, "/responses", body):
        yield event


async def responses(provider: llm.Provider, model: str, messages: list[dict], on_text, tools) -> dict:
    """`/responses`, streamed. Nothing is stored there, so the reasoning comes back encrypted and is sent again."""
    llm.usage.clear()
    system = "\n\n".join(message["content"] for message in messages if message["role"] == "system")
    asked = {"model": model, "input": items(messages), "stream": True, "store": False}
    if system and "instructions" not in provider.body:  # GPT-6.2+ appends instructions after the cacheable input
        asked["input"].insert(0, {"role": "developer", "content": system})
    if tools:
        asked["tools"] = [{"type": "function", "strict": False, **tool["function"]} for tool in tools]
    body = {**asked, "include": ["reasoning.encrypted_content"], **provider.body}
    body["reasoning"] = {"summary": "auto", **body.get("reasoning", {})}  # the reasoning itself stays with the provider
    reply, reasoning = {"role": "assistant", "content": ""}, []
    async for event in events(provider, body, reply):
        kind, item, response = event.get("type"), event.get("item") or {}, event.get("response") or {}
        if error := (event.get("error") or event) if kind == "error" else response.get("error"):
            busy = llm.passing(event.get("status")) or BUSY & {error.get("type"), error.get("code")}
            raise (llm.Unavailable if busy else RuntimeError)(f"{provider.name}: {error.get('message') or error}")
        text = event["delta"] if kind == "response.output_text.delta" else ""
        if text := text if reply["content"] else text.lstrip():  # a reply does not start with white space
            reply["content"] += text
            on_text(text)
        if kind == "response.output_item.added" and item["type"] == "function_call":
            llm.calling()
        if kind == "response.output_item.done" and item["type"] == "reasoning":
            reasoning.append(item)
        if kind == "response.output_item.done" and item["type"] == "function_call":
            function = {"name": item["name"], "arguments": item["arguments"]}
            reply.setdefault("tool_calls", []).append({"id": item["call_id"], "type": "function", "function": function})
            if reasoning:
                reply["_extras"] = {"codex.reasoning": reasoning}
        if counted := response.get("usage"):
            tokens = counted["input_tokens"], counted["output_tokens"], counted["total_tokens"]
            llm.usage.update(zip(("prompt_tokens", "completion_tokens", "total_tokens"), tokens))
            llm.usage["prompt_tokens_details"] = counted.get("input_tokens_details")
    return llm.thought(reply, "\n\n".join(piece.get("text", "") for item in reasoning for piece in item.get("summary") or []))


llm.PRESETS["codex"] = PRESET
llm.APIS["codex"] = responses
