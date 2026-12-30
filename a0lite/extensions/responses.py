"""OpenAI Responses over WebSocket or HTTP, shared with subscription providers."""

import asyncio
import copy
import json
import re
import time
import urllib.request

from core.extensions import Call, after, extensible

from . import _ws, llm


CHAT_FIELDS = {"messages", "stop", "n", "frequency_penalty", "presence_penalty", "logit_bias", "seed", "logprobs",
               "audio", "modalities", "prediction", "web_search_options", "functions", "function_call"}
BUSY = {"server_error", "server_is_overloaded", "service_unavailable_error"}  # errors in the stream another try gets past


@extensible
def part(piece: dict, role: str) -> dict:
    """A content part of a message the way the Responses API names it."""
    if piece["type"] == "image_url":
        return {"type": "input_image", "image_url": piece["image_url"]["url"]}
    return {"type": "output_text" if role == "assistant" else "input_text", "text": piece["text"]}


@extensible
def items(messages: list[dict], key: str) -> list[dict]:
    """The conversation behind its system prompt as input of the Responses API."""
    found = []
    for message in messages:
        role, content, calls = message["role"], message.get("content") or "", message.get("tool_calls") or []
        found += message.get("_extras", {}).get(key, [])  # ahead of the calls it led to
        if role == "tool":
            found.append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": content})
        elif role != "system" and content:
            parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
            found.append({"role": role, "content": [part(piece, role) for piece in parts]})
        for call in calls:
            found.append({"type": "function_call", "call_id": call["id"], **call["function"]})
    return found


last = None  # route, reader, writer, expiry, settings, expected input prefix, response id
http_until = {}  # endpoint -> when to try the upgrade again


@after("extensions.chat.end")
def disconnect(call: Call | None = None) -> None:
    global last
    if last:
        last[2].close()
        last = None


@extensible
async def events(provider: llm.Provider, body: dict, reply: dict, key: str, headers: dict):
    """Only a completed response on this connection can stand in for an unchanged prefix."""
    global last
    url = provider.url.rstrip("/") + "/responses"
    direct = not provider.headers and not {"http", "https", "all"}.intersection(urllib.request.getproxies())
    custom = {"input", "previous_response_id", "background"}.intersection(provider.body)
    if direct and not custom and time.monotonic() >= http_until.get(url, 0):
        auth = await asyncio.to_thread(llm.auth, provider)
        route = provider.name, url, auth, headers
        settings = body.copy()
        inputs = settings.pop("input")
        frame = {"type": "response.create", **body}
        writer, started = None, False
        try:
            if last:
                saved, reader, writer, expires, options, prefix, previous = last
                last = None
                if saved != route or time.monotonic() >= expires or reader.at_eof() or writer.is_closing():
                    writer.close()
                    writer = None
                elif settings == options and len(inputs) > len(prefix) and inputs[:len(prefix)] == prefix:
                    frame.update(previous_response_id=previous, input=inputs[len(prefix):])
            if writer is None:
                async with asyncio.timeout(10):
                    reader, writer = await _ws.connect(url, {**auth, "User-Agent": "a0lite", **headers})
                    expires = time.monotonic() + 45 * 60  # leave room for a full request before the one-hour limit
            async with asyncio.timeout(600):
                await _ws.send(writer, json.dumps(frame).encode())
                while True:
                    event = await _ws.receive(reader, writer)
                    kind, response = event["type"], event.get("response") or {}
                    error = event.get("error") or response.get("error") or event
                    if not started and error.get("code") in ("previous_response_not_found", "websocket_connection_limit_reached"):
                        break
                    started |= kind.startswith(("response.output_", "response.function_call", "response.refusal"))
                    yield event
                    if kind == "response.completed":
                        if previous := response.get("id"):
                            options, prefix = copy.deepcopy((settings, inputs + items([reply], key)))
                            last = route, reader, writer, expires, options, prefix, previous
                            writer = None  # handed off to the next request
                        return
                    if kind in ("response.failed", "error", "response.incomplete"):
                        return
        except (OSError, EOFError, ValueError, asyncio.LimitOverrunError) as e:
            if started:
                raise llm.Unavailable(f"{provider.name}: WebSocket interrupted") from e
            if writer is None:
                http_until[url] = time.monotonic() + 300
        finally:
            if writer:
                writer.close()
    async for event in llm.events(provider, "/responses", {**body, "stream": True}):
        yield event


@extensible
async def stream(provider: llm.Provider, model: str, messages: list[dict], on_text, tools,
                 options: dict, key: str, headers: dict | None = None) -> dict:
    """`/responses`, streamed. Nothing is stored there, so the reasoning comes back encrypted and is sent again."""
    llm.usage.clear()
    system = "\n\n".join(message["content"] for message in messages if message["role"] == "system")
    asked = {"model": model, "input": items(messages, key), "store": False}
    if system and "instructions" not in options:  # GPT-6.2+ appends instructions after the cacheable input
        asked["input"].insert(0, {"role": "developer", "content": system})
    if tools:
        asked["tools"] = [{"type": "function", "strict": False, **tool["function"]} for tool in tools]
    body = {**asked, "include": ["reasoning.encrypted_content"], **options}
    reply, reasoning = {"role": "assistant", "content": ""}, []
    finished = False
    async for event in events(provider, body, reply, key, headers or {}):
        kind, item, response = event.get("type"), event.get("item") or {}, event.get("response") or {}
        if error := (event.get("error") or event) if kind == "error" else response.get("error"):
            busy = llm.passing(event.get("status")) or BUSY & {error.get("type"), error.get("code")}
            raise (llm.Unavailable if busy else RuntimeError)(f"{provider.name}: {error.get('message') or error}")
        if kind == "response.failed":
            raise RuntimeError(f"{provider.name}: response failed")
        finished = kind in ("response.completed", "response.incomplete")
        text = event["delta"] if kind in ("response.output_text.delta", "response.refusal.delta") else ""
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
                reply["_extras"] = {key: reasoning}
        if counted := response.get("usage"):
            tokens = counted["input_tokens"], counted["output_tokens"], counted["total_tokens"]
            llm.usage.update(zip(("prompt_tokens", "completion_tokens", "total_tokens"), tokens))
            llm.usage["prompt_tokens_details"] = counted.get("input_tokens_details")
    if not finished:
        raise llm.Unavailable(f"{provider.name}: Responses stream interrupted")
    return llm.thought(reply, "\n\n".join(piece.get("text", "") for item in reasoning for piece in item.get("summary") or []))


@after("extensions.reasoning.known")
def effort(call: Call) -> None:
    """Edit an explicit native effort in place; otherwise keep the existing Chat setting."""
    if not call.exception and call.result[0] == "reasoning_effort":
        provider, _ = llm.current()
        if provider.api == "responses" and "effort" in provider.body.get("reasoning", {}):
            call.result = "reasoning/effort", call.result[1]


@extensible
def options(body: dict) -> dict:
    """Accept saved Chat Completions parameters without rewriting the user's settings."""
    sent = body.copy()
    sent.pop("stream", None)  # implicit on the socket, set on the HTTP request
    if "stream_options" in sent:
        sent["stream_options"] = {k: v for k, v in sent["stream_options"].items() if k != "include_usage"}
        if not sent["stream_options"]:
            del sent["stream_options"]
    for old in ("max_completion_tokens", "max_tokens"):
        if old in sent:
            sent.setdefault("max_output_tokens", sent.pop(old))
    if "reasoning_effort" in sent:
        sent["reasoning"] = {"effort": sent.pop("reasoning_effort"), **sent.get("reasoning", {})}
    if "verbosity" in sent:
        sent["text"] = {"verbosity": sent.pop("verbosity"), **sent.get("text", {})}
    if "response_format" in sent:
        fmt = sent.pop("response_format")
        sent["text"] = {"format": {"type": fmt["type"], **fmt.get("json_schema", {})}, **sent.get("text", {})}
    choice = sent.get("tool_choice")
    if isinstance(choice, dict) and "function" in choice:
        sent["tool_choice"] = {"type": "function", "name": choice["function"]["name"]}
    return sent


@extensible
def chat_only(model: str, body: dict) -> bool:
    """Use Chat Completions directly for legacy models and parameters unique to it."""
    base = model.removeprefix("ft:").split(":", 1)[0]
    legacy = r"(gpt-3\.5|gpt-4|o1-mini|o1-preview|chatgpt-4o|gpt-audio|gpt-4o(-mini)?-(audio|search)|gpt-5-search)(-|$)"
    return bool(CHAT_FIELDS.intersection(body) or re.match(legacy, base))


async def responses(provider: llm.Provider, model: str, messages: list[dict], on_text, tools) -> dict:
    model = provider.body.get("model", model)
    if chat_only(model, provider.body):
        return await llm.chat_completions(provider, model, messages, on_text, tools)
    key = f"responses.{llm.fingerprint(provider, model)}"
    return await stream(provider, model, messages, on_text, tools, options(provider.body), key)


llm.APIS["responses"] = responses
