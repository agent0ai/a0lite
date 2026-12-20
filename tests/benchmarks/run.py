"""One fresh container per agent, task and model. Keep the results outside the checkout."""

import argparse
import json
import os
import random
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from codecases import cases as code
from idle import settings
from longcases import cases as long_tasks
from opscases import cases as ops
from workcases import cases as work

HERE = Path(__file__).resolve().parent
MODELS = {"pi": "gemini-4-neon", "codex": "gpt-6.3-astra", "claude": "claude-opus-5-5"}
standard = code + work + ops
SUITES = {"standard": standard, "long": long_tasks, "all": standard + long_tasks}
assert len({c["id"] for c in SUITES["all"]}) == 30


def api_key():
    name = "A0_API_KEY"
    env = Path.home() / ".a0lite/config/.a0lite/.env"
    for line in env.read_text().splitlines():
        if line.startswith(name + "="):
            value = line.partition("=")[2].strip().strip("\"'")
            if value:
                return value
    raise SystemExit(f"Set {name} in {env} first")


def launch(job):
    case, against, agent, out = job
    model = MODELS[against]
    label = f"{model}-{case['id']}-{agent}"
    name = f"bench-{os.getpid()}-{label}"
    args = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=128",
        "--memory=768m",
    ]
    long_task = case["size"] == "long"
    payload = {"case": case, "arm": agent, "model": model}
    if agent == "validate":
        args += ["--network=none"]
    else:
        payload["case"] = {k: v for k, v in case.items() if k not in ("answer", "reference")}
        if against == "codex":
            login = settings("codex")[".codex/auth.json"]
            key = login["tokens"]["access_token"]
            if agent == "codex":
                payload["auth"] = {".codex/auth.json": login}
        elif agent == "claude":
            payload["auth"] = settings("claude")
            key = payload["auth"][".claude/.credentials.json"]["claudeAiOauth"]["accessToken"]
        else:
            key = api_key()
        payload["key"] = key
        if agent == "a0":
            payload["meter"] = (HERE / "meter.py").read_text()
    args += [
        "-i",
        f"a0lite-bench:{against}" + ("-long" if long_task else ""),
        "python3",
        "-c",
        "import json,sys;exec(json.loads(sys.stdin.readline()))",
    ]
    script = json.dumps((HERE / "inside.py").read_text()) + "\n" + json.dumps(payload)
    timeout = 660 if long_task else 235
    try:
        proc = subprocess.run(args, input=script, text=True, capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        raise RuntimeError(f"{label} container timeout") from None
    if proc.returncode:
        if agent == "validate":
            print(proc.stderr)
        raise RuntimeError(f"{label} exited {proc.returncode}")
    row = json.loads(proc.stdout)
    if agent != "validate":
        assert key and key not in proc.stdout
        row.update(task=case["id"], category=case["category"], agent=agent, model=model)
        path = out / (label + ".json")
        path.write_text(json.dumps(row, indent=2))
    print(
        label,
        "OK" if row["ok"] and row.get("guard") is not False else "FAIL",
        sum(i + o for i, o in row.get("usage", [])),
        flush=True,
    )
    return row


def score(job):
    case, against, agent, out = job
    row = launch(job)
    if not row["ok"] or row["guard"] is False:
        launch((case, against, agent, out / "retry"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["validate", "probe", "run"])
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("--against", choices=MODELS, required=True)
    parser.add_argument("--suite", choices=SUITES, default="all")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    tasks = SUITES[args.suite].copy()
    if args.mode == "validate":
        jobs = [(c, args.against, "validate", None) for c in tasks]
    else:
        if not args.out:
            parser.error("supply an output directory")
        args.out.mkdir(mode=0o700, parents=True)
        if args.mode == "run":
            (args.out / "retry").mkdir()
        else:
            sizes = ("standard", "long") if args.suite == "all" else (args.suite,)
            tasks = [
                {
                    "id": f"probe-{size}",
                    "category": "probe",
                    "size": size,
                    "files": {},
                    "task": "Reply only OK",
                    "check": 'import sys; assert sys.stdin.read().strip()=="OK"',
                }
                for size in sizes
            ]
        random.Random(2439).shuffle(tasks)
        jobs = [
            (c, args.against, agent, args.out)
            for i, c in enumerate(tasks)
            for agent in (["a0", args.against] if i % 2 else [args.against, "a0"])
        ]
    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(score if args.mode == "run" else launch, jobs))


if __name__ == "__main__":
    main()
