"""A ChatGPT subscription as a provider: sign in with a code in the browser, models over the Responses API of Codex.

It brings the provider `codex`, and serves any provider with `"api": "codex"`. The tokens are kept in `.env` like API keys.
"""

import asyncio
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from core import config
from core.extensions import Call, after, before, extensible

from extensions import chat, llm
from extensions.input import Box, draw, run
from extensions.responses import stream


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


async def responses(provider: llm.Provider, model: str, messages: list[dict], on_text, tools) -> dict:
    body = {"stream": True, **provider.body}
    body["reasoning"] = {"summary": "auto", **body.get("reasoning", {})}
    headers = {"OpenAI-Beta": "responses_websockets=2026-02-06"}
    return await stream(provider, model, messages, on_text, tools, body, "codex.reasoning", headers)


llm.PRESETS["codex"] = PRESET
llm.APIS["codex"] = responses
