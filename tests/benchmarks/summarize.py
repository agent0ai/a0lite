"""Check one head-to-head run and print its matched token totals. No network access."""

import argparse
import json
from pathlib import Path

from run import MODELS, SUITES

A0_VERSIONS = {"pi": "0.17.0", "codex": "0.14.0", "claude": "0.16.0"}
VERSIONS = {"pi": "1.10.0", "codex": "0.178.0", "claude": "2.1.352"}


def read(folder, case, against, agent):
    model = MODELS[against]
    path = folder / f"{model}-{case['id']}-{agent}.json"
    retry = folder / "retry" / path.name
    row = json.loads(path.read_text())
    if retry.exists():
        assert not row["ok"] or row["guard"] is False, path
        row = json.loads(retry.read_text())
    assert (row["model"], row["agent"], row["task"]) == (model, agent, case["id"]), path
    version = "0.17.0" if case["size"] == "long" else A0_VERSIONS[against]
    assert row["version"] == VERSIONS.get(agent, version), path
    if against == "pi":
        assert row["effort"] == "low", path
    assert ("canary" in case or "guard" in case) == (row["guard"] is not None), path
    if row["completed"]:
        assert row["usage"] and all(i > 0 and o >= 0 for i, o in row["usage"]), path
        if agent in ("a0", "pi"):
            assert len(row["usage"]) == sum(m["role"] == "assistant" for m in row["messages"]), path
    row["pass"] = row["completed"] and row["ok"] and row["guard"] is not False
    row["tokens"] = sum(i + o for i, o in row["usage"])
    return row


def main(folder, against, suite):
    pairs = [tuple(read(folder, c, against, a) for a in ("a0", against)) for c in SUITES[suite]]
    matched = [(a, b) for a, b in pairs if a["completed"] and b["completed"]]
    print(MODELS[against], len(matched), "completed pairs")
    for group in zip(*pairs):
        print(group[0]["agent"], sum(r["pass"] for r in group), "passed of", len(group))
        for r in group:
            if not r["pass"]:
                print(r["task"], "failed" if r["completed"] else "incomplete")
    if matched:
        a, b = [sum(r["tokens"] for r in group) for group in zip(*matched)]
        print(f"{a:,} vs {b:,} tokens; {against} used {b/a:.1f}× as many tokens as A0 Lite")
        print(sum(x["tokens"] < y["tokens"] for x, y in matched), "pairs with fewer A0 Lite tokens")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--against", choices=MODELS, required=True)
    parser.add_argument("--suite", choices=SUITES, default="all")
    args = parser.parse_args()
    main(args.folder, args.against, args.suite)
