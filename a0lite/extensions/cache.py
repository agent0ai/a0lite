"""Share of prompt tokens served from cache."""

from core import ui
from core.extensions import Call, after

from . import llm
from .statusline import Item

total = cached = 0
last = (0, 0)


@after("extensions.llm.complete")
def count(call: Call) -> None:
    global total, cached, last
    prompt = llm.usage.get("prompt_tokens")
    details = llm.usage.get("prompt_tokens_details") or {}
    hit = details.get("cached_tokens", llm.usage.get("prompt_cache_hit_tokens"))  # OpenAI's name, then DeepSeek's
    if prompt and hit is not None:
        last = (prompt, hit)
        total += prompt
        cached += hit


@after("extensions.agent.restart")  # a compaction: the conversation begins again, and with it its cache
def reset(call: Call) -> None:
    global total, cached, last
    if not call.exception:
        total = cached = 0
        last = (0, 0)


@after("extensions.compact.report")
def report(call: Call) -> None:
    """`/context` tells the hits of the last request and of the conversation, once there is something counted."""
    if total:
        call.result += ["", "Prompt cache hits:"]
        for name, (of, hit) in ("Last request", last), ("Conversation", (total, cached)):
            call.result.append(f"{name}  {hit / of:>6.1%} {ui.number(hit)} of {ui.number(of)}")


@after("extensions.statusline.items", order=-1)
def item(call: Call) -> None:
    prompt, hit = last
    call.result["cache"] = Item(f"↺ {hit / prompt:.1%}" if prompt else "", "Cache hits", off=True)
