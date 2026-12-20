import json
from pathlib import Path

import core
from core import config
from core.extensions import after
from extensions import agent, llm


@after("extensions.agent.count")
def counted(call):
    u = call.args[0]
    p, m = llm.current()
    record = [u["prompt_tokens"], u["completion_tokens"]]
    effort = p.body.get("reasoning_effort", p.body.get("reasoning", {}).get("effort"))
    with Path("/lab/count").open("a") as f:
        print(json.dumps([record, p.name, m, effort, core.VERSION]), file=f)


@after("extensions.agent.turn", order=9)
def done(call):
    messages = [{k: m[k] for k in ("role", "tool_calls", "content") if k in m} for m in agent.messages]
    Path("/lab/result").write_text(json.dumps([str(call.exception or ""), messages]))


credentials = config.env()
Path("/lab/home/config/.a0lite/.env").unlink()


@after("core.config.env")
def auth(call):
    call.result.update(credentials)


@after("extensions.terminal.spawn")
def strip(call):
    for k in credentials:
        call.result[1].pop(k, None)
