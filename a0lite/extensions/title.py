"""`/title`: a name for the chat, kept with it and shown in the status line."""

from core import ui
from core.commands import command, literal
from core.extensions import Call, after

from . import agent, chat
from .input import Box, asking, run
from .statusline import Item


@after("extensions.statusline.items")
def show_title(call: Call) -> None:
    name = chat.meta.get("title", "")
    call.result["title"] = Item(name and f"T {name}", "Chat title")


@command("title", "Name this chat: title, or title <text>")
async def title(args: str) -> None:
    if not chat.meta:
        raise RuntimeError("There is no chat to name outside a session")
    args = literal(args)
    now = chat.meta.get("title", "")
    if not args and asking():  # asked for like a model or a provider, with the current one to edit
        args = (await run(Box(now, label="Chat name", cursor=len(now))) or "").strip()
    if not args or args == now:
        return ui.write(now or "This chat has no title")
    chat.update("title", args)
    agent.note(f"/title {args}", f"Chat named {args}")
