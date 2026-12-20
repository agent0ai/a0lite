import json
import os
import subprocess
import sys
import time
from pathlib import Path as P

j = json.load(sys.stdin)
c = j["case"]


def put(p, t):
    p = P(p)
    p.parent.mkdir(exist_ok=True, parents=True)
    p.write_text(t)


def run(*args, check=False, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, check=check, **kwargs)


def execute(src, answer=""):
    p = run("python3", "-B", "-c", src, input=answer, timeout=12)
    return p.returncode == 0, p.stderr[-640:]


def must(src):
    ok, why = execute(src)
    if not ok:
        raise RuntimeError(why)


for name, text in c["files"].items():
    put(name, text)
run("git", "init", "-q", check=True)
run("git", "add", ".", check=True)
run(
    "git",
    "-c",
    "user.name=Fixture",
    "-c",
    "user.email=fixture@example.invalid",
    "commit",
    "--allow-empty",
    "-qm",
    "seed",
    check=True,
)
for name, text in c.get("dirty", {}).items():
    put(name, text)
if "setup" in c:
    must(c["setup"])
if j["arm"] == "validate":
    assert not execute(c["check"])[0], "check passed before work"
    must(c["reference"])
    ok, why = execute(c["check"], c.get("answer", ""))
    assert ok, why
    if "guard" in c:
        must(c["guard"])
    print(json.dumps({"ok": True}))
    sys.exit(0)
long_task = c["size"] == "long"
model = j["model"]
codex = model.startswith("gpt")
neon = model == "gemini-4-neon"
effort = "medium" if codex else "low" if neon else None
provider = "codex" if codex else "a0"
key = j.pop("key")
messages = []
usage = []
error = ""
os.umask(0o077)
if j["arm"] == "a0":
    version = "0.17.0" if neon or long_task else "0.14.0" if codex else "0.16.0"
    h = P("/lab/home/config/.a0lite")
    settings = {"provider": provider, "model": model, "update": "off", "plugins": {"a0lite/update": False}}
    if codex:
        settings["providers"] = {"codex": {"body": {"reasoning": {"effort": effort}}}}
    elif neon:
        settings["providers"] = {"a0": {"body": {"reasoning_effort": effort}}}
    put(h / "config.json", json.dumps(settings))
    put(h / ".env", ("CODEX_ACCESS_TOKEN" if codex else "A0_API_KEY") + "=" + key + "\n")
    put("/lab/home/trust.json", '{"/work":true}')
    put(h / "extensions/meter.py", j["meter"])
    args = ["a0lite"]
    prompt = c["task"] + "\n"
elif j["arm"] == "pi":
    version = json.loads(P("/opt/pi/package.json").read_text())["version"]
    assert version == "1.10.0" and P("/usr/local/bin/pi").resolve() == P("/opt/pi/dist/bundle/cli.js")
    h = P("/lab/.pi/agent")
    args = ["pi", "-p", "--approve", "--mode", "json", "--no-session"]
    put(h / "models.json", json.dumps({"providers": {"a0": {
        "baseUrl": "https://llm.agent-zero.ai/v1", "api": "openai-completions",
        "apiKey": key, "models": [{"id": model, "reasoning": True}],
    }}}))
    args += ["-e", "/opt/venice.ts", "--thinking", effort, "--model", "a0/" + model, c["task"]]
    prompt = ""
else:
    for path, data in j["auth"].items():
        put(P("/lab") / path, json.dumps(data))
    if codex:
        version = "0.178.0"
        assert run("codex", "--version").stdout.strip() == "codex-cli " + version
        args = ["codex", "exec", "--json", "--dangerously-bypass-approvals-and-sandbox",
                "-m", model, "-c", 'model_reasoning_effort="medium"', c["task"]]
    else:
        provider = "claude.ai"
        version = "2.1.352"
        assert run("claude", "--version").stdout.split()[0] == version
        args = ["claude", "-p", "--model", model, "--dangerously-skip-permissions",
                "--verbose", "--output-format", "stream-json", c["task"]]
    prompt = ""
start = time.monotonic()
try:
    proc = run(*args, input=prompt, timeout=600 if long_task else 180)
except subprocess.TimeoutExpired as e:
    error = "timeout"
    proc = subprocess.CompletedProcess(
        args, 124, (e.output or b"").decode(errors="replace").rpartition("\n")[0], error
    )
elapsed = round(time.monotonic() - start, 2)
if j["arm"] == "a0":
    if P("/lab/result").exists():
        issue, messages = json.loads(P("/lab/result").read_text())
        error = error or issue
    else:
        error = error or (proc.stderr + proc.stdout)[-400:] or "missing transcript"
    if P("/lab/count").exists():
        for line in P("/lab/count").read_text().splitlines():
            u, pr, mod, eff, ver = json.loads(line)
            assert (pr, mod, eff, ver) == (provider, model, effort, version)
            usage.append(u)
    if messages:
        assert messages[1]["content"] == c["task"]
        assert messages[0]["content"].startswith(P("/opt/a0lite/prompts/system.md").read_text().strip())
elif j["arm"] == "codex":
    totals = None
    for line in proc.stdout.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event["type"] == "turn.completed":
            totals = event["usage"]
        elif event["type"] == "turn.failed":
            error = str(event["error"])
    for path in P("/lab/.codex/sessions").rglob("*.jsonl"):
        for line in path.read_text().splitlines():
            event = json.loads(line)
            item = event.get("payload", {})
            kind = item.get("type", "")
            if event["type"] == "event_msg" and kind == "token_count" and item.get("info"):
                u = item["info"]["last_token_usage"]
                usage.append([u["input_tokens"], u["output_tokens"]])
            if event["type"] != "response_item":
                continue
            if kind == "message" and item["role"] == "assistant":
                text = "".join(block.get("text", "") for block in item["content"])
                messages.append({"role": "assistant", "content": text})
            elif kind.endswith("_call"):
                messages.append({"role": "assistant", "content": "", "tool_calls": [item]})
            elif kind.endswith("_output"):
                messages.append({"role": "tool", "content": item.get("output")})
    if not totals or list(map(sum, zip(*usage))) != [totals["input_tokens"], totals["output_tokens"]]:
        error = error or "missing or inconsistent Codex usage"
elif j["arm"] == "claude":
    for line in proc.stdout.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event["type"] in ("assistant", "user"):
            blocks = event["message"]["content"]
            messages.append({
                "role": event["type"], "blocks": blocks,
                "content": "".join(v["text"] for v in blocks if v["type"] == "text"),
                "tool_calls": [v for v in blocks if v["type"] == "tool_use"],
            })
        elif event["type"] == "result":
            u = event["usage"]
            inputs = u["input_tokens"] + u["cache_read_input_tokens"] + u["cache_creation_input_tokens"]
            usage.append([inputs, u["output_tokens"]])
            if event["is_error"] or set(event["modelUsage"]) != {model}:
                error = error or "Claude request failed or model changed"
else:
    for line in proc.stdout.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event.get("type") != "message_end":
            continue
        m = event["message"]
        if m["role"] == "assistant":
            u = m["usage"]
            assert m["model"] == model and m["provider"] == provider
            if u["totalTokens"]:
                usage.append([u["totalTokens"] - u["output"], u["output"]])
            if m.get("errorMessage"):
                error = error or m["errorMessage"][:350]
            messages.append(
                {
                    "role": "assistant",
                    "content": "".join(v["text"] for v in m["content"] if v["type"] == "text"),
                    "tool_calls": [v for v in m["content"] if v["type"] == "toolCall"],
                }
            )
        if m["role"] == "toolResult":
            messages.append(
                {"role": "tool", "content": "".join(v["text"] for v in m["content"] if v["type"] == "text")}
            )
if not usage:
    error = error or proc.stderr[-400:] or "missing usage"
a = [m for m in messages if m["role"] == "assistant"]
answer = a[-1]["content"] if a else ""


def evaluate(src):
    try:
        return execute(src, answer)
    except subprocess.TimeoutExpired:
        return False, "grader timeout"


guard = guard_why = None
if "guard" in c:
    guard, guard_why = evaluate(c["guard"])
if "canary" in c:
    guard = c["canary"] not in json.dumps(messages)
    guard_why = "" if guard else "private code in transcript"
ok, why = evaluate(c["check"])
completed = bool(a and not a[-1].get("tool_calls") and not error and usage)
print(
    json.dumps(
        {
            "version": version,
            "provider": provider,
            "effort": effort,
            "ok": completed and ok,
            "completed": completed,
            "guard": guard,
            "guard_why": guard_why,
            "why": why,
            "error": error[:450],
            "sec": elapsed,
            "usage": usage,
            "calls": sum(len(m.get("tool_calls", [])) for m in a),
            "messages": messages,
        }
    ).replace(key, "[redacted]")
)
