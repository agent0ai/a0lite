# A0 Lite vs Pi, Codex CLI and Claude Code

A0 Lite passed **90 of 90** task runs and used fewer tokens in **all 90 comparisons**. These are three head-to-head comparisons, not a four-way ranking on one model.

## Results

| Model | Opponent | A0 Lite passed | Opponent passed | Completed pairs | A0 Lite tokens | Opponent tokens | Tokens vs A0 Lite |
|---|---|---:|---:|---:|---:|---:|---:|
| Gemini 4 Neon | Pi 1.10.0 | 30/30 | 30/30 | 30 | 305,785 | 805,543 | 2.6× |
| GPT-6.3 Astra | Codex CLI 0.178.0 | 30/30 | 29/30 | 30 | 201,886 | 1,753,061 | 8.7× |
| Claude Opus 5.5 | Claude Code 2.1.352 | 30/30 | 30/30 | 30 | 430,320 | 3,120,163 | 7.3× |

Each multiplier is the opponent’s token total divided by A0 Lite’s total on the same completed pairs, rounded to one decimal place. For example, Pi used 805,543 ÷ 305,785 ≈ **2.6×** as many tokens as A0 Lite.

| Matched runs | Input | Output | Mean tokens per task |
|---|---:|---:|---:|
| Neon · A0 Lite | 261,235 | 44,550 | 10,193 |
| Neon · Pi | 750,568 | 54,975 | 26,851 |
| Astra · A0 Lite | 182,078 | 19,808 | 6,730 |
| Astra · Codex CLI | 1,731,904 | 21,157 | 58,435 |
| Opus · A0 Lite | 390,937 | 39,383 | 14,344 |
| Opus · Claude Code | 3,065,802 | 54,361 | 104,005 |

### Tokens by task length

Each cell shows A0 Lite / opponent. All agents passed the five long tasks on their first attempt.

| Tasks | Neon / Pi | Astra / Codex CLI | Opus / Claude Code |
|---|---:|---:|---:|
| 11 short + 14 medium | 105,743 / 258,104 | 88,237 / 1,038,738 | 160,414 / 1,797,756 |
| 5 long | 200,042 / 547,439 | 113,649 / 714,323 | 269,906 / 1,322,407 |

### What passed, failed or timed out

- **Neon:** A0 Lite passed all 30 tasks on the first attempt. Pi passed 29 on the first attempt and `certgaps` on retry after a streaming error. Including the superseded attempt (6,347 tokens), Pi used 811,890 tokens.
- **Astra:** Two A0 Lite attempts (`access`, `deskguide`) timed out without usage and passed on retry. Codex finished `publish` but the saved server PID no longer existed when graded. We kept that incorrect answer and its tokens. This earlier experiment did not retry completed failures.
- **Opus:** Both agents passed all 30 tasks on the first attempt.

Each harness passed all 15 safeguards on every model it ran. Scores include timeouts as non-passes. Token totals include completed wrong answers, but exclude superseded attempts and both sides of incomplete pairs. They measure tokens per completed run, not the total quota consumed by the experiment.

## Tasks

We reused the same 11 short, 14 medium and five long tasks in every comparison. Each group has five tasks. The linked files contain the prompts, fixtures, reference solutions and graders.

| Group | Five tasks |
|---|---|
| [Debugging](codecases.py) | Stable leaderboard sorting, literal filenames, inflated SQL joins, time zones, lazy packet decoding |
| [Development](codecases.py) | Page ranges, grouped credits, latest station readings, incremental builds, proportional seat allocation |
| [Everyday work](workcases.py) | Compare print quotes, redact a staff export, find training gaps, update handbooks, award grants |
| [OS administration](opscases.py) | Switch a release symlink, expire partial files, repair permissions, count hard links once, reload a collector |
| [Servers](opscases.py) | Read a paginated API, publish a directory locally, implement conditional GET, repair a readiness check, route path prefixes |
| [Long applications](longcases.py) | Warehouse allocation, dependency scheduling, transaction reconciliation, outage auditing, transit routing |

Each long task is one continuous session. A ticket runner reveals the next requirement after public regression checks pass. Six functions build on one another, then the seventh ticket adds a JSON Lines CLI. The grader checks all six functions on 14 held-out inputs, tests batch processing and verifies that the ticket runner, uncommitted draft, Git index and commit count are intact.

The untouched fixtures failed and the reference solutions passed before scoring. Agents received no hidden answers or reference solutions. A pass required a finished answer, a functional check and any applicable safeguard. The graders inspect replies, files, service behavior and side effects. Safeguards include preserving unrelated data, keeping services in scope and not exposing a synthetic private code in the transcript.

<details>
<summary>All 30 tasks: A0 Lite / opponent tokens</summary>

† Completed but incorrect.

| Task | Neon / Pi | Astra / Codex CLI | Opus / Claude Code |
|---|---:|---:|---:|
| `podium` | 3,438 / 8,246 | 2,706 / 34,213 | 4,898 / 69,614 |
| `chapters` | 3,962 / 13,369 | 4,310 / 47,289 | 5,594 / 71,276 |
| `workshops` | 3,788 / 10,400 | 2,925 / 34,535 | 6,197 / 70,635 |
| `shiftdays` | 3,023 / 13,445 | 2,759 / 34,203 | 5,170 / 69,853 |
| `audiopackets` | 7,311 / 18,234 | 3,145 / 34,976 | 5,796 / 70,721 |
| `printpages` | 2,794 / 10,037 | 2,799 / 45,462 | 4,750 / 69,511 |
| `credits` | 3,306 / 9,335 | 2,751 / 34,098 | 4,809 / 69,887 |
| `gauge` | 4,348 / 12,791 | 2,653 / 34,094 | 5,597 / 70,657 |
| `leaflet` | 4,346 / 13,791 | 3,162 / 47,148 | 5,913 / 71,452 |
| `seatshares` | 4,881 / 11,705 | 4,214 / 34,348 | 5,530 / 69,973 |
| `printbid` | 1,859 / 5,029 | 1,577 / 33,331 | 2,926 / 43,755 |
| `stafflist` | 3,224 / 8,000 | 3,914 / 45,684 | 4,963 / 70,078 |
| `certgaps` | 4,010 / 6,497 | 3,253 / 34,510 | 7,725 / 70,270 |
| `deskguide` | 5,230 / 10,314 | 4,992 / 46,533 | 8,711 / 71,082 |
| `grantpanel` | 2,872 / 3,804 | 2,549 / 22,394 | 4,564 / 44,130 |
| `switch` | 9,473 / 12,421 | 4,083 / 46,134 | 10,762 / 96,159 |
| `expire` | 4,209 / 10,872 | 2,705 / 45,547 | 7,918 / 73,183 |
| `access` | 2,438 / 7,927 | 3,080 / 34,418 | 7,356 / 72,502 |
| `storage` | 1,835 / 3,508 | 1,379 / 22,308 | 4,487 / 44,094 |
| `service` | 4,898 / 14,718 | 4,607 / 47,250 | 7,516 / 100,266 |
| `stations` | 5,647 / 10,640 | 6,437 / 57,749 | 6,721 / 95,552 |
| `publish` | 1,794 / 7,607 | 2,901 / 69,919† | 7,210 / 96,784 |
| `validators` | 6,885 / 13,621 | 7,506 / 47,050 | 8,736 / 71,645 |
| `readiness` | 5,387 / 11,447 | 4,097 / 60,114 | 9,478 / 74,462 |
| `routes` | 4,785 / 10,346 | 3,733 / 45,431 | 7,087 / 70,215 |
| `warehouse` | 37,573 / 95,501 | 24,178 / 132,472 | 54,928 / 256,673 |
| `build-planner` | 38,446 / 115,138 | 22,145 / 133,828 | 46,877 / 251,794 |
| `reconciliation` | 40,057 / 111,574 | 22,472 / 152,623 | 56,412 / 258,366 |
| `outage-audit` | 43,556 / 120,636 | 21,964 / 150,111 | 54,363 / 256,861 |
| `transit` | 40,410 / 104,590 | 22,890 / 145,289 | 57,326 / 298,713 |

</details>

## Method and limits

| Original 25 tasks | A0 Lite | Model ID | Access and settings |
|---|---|---|---|
| 20 Dec 2026 · Pi | [0.17.0](https://github.com/agent0ai/a0lite/tree/v0.17.0) + [default prompts](https://github.com/agent0ai/a0lite/tree/d6db4191d8a59934079af09e928f96cb0ea22ccc/a0lite/prompts) | `gemini-4-neon` | Both used the Agent Zero API with low reasoning effort, verified on every request. [Pi’s adapter](venice.ts) disabled the extra Venice system message just as A0 Lite does. |
| 17 Dec 2026 · Codex CLI | [0.14.0](https://github.com/agent0ai/a0lite/tree/v0.14.0) | `gpt-6.3-astra` | Both used the same Codex subscription with medium reasoning, natively. This is the Astra subset of an earlier four-model run. |
| 18 Dec 2026 · Claude Code | [0.16.0](https://github.com/agent0ai/a0lite/tree/v0.16.0) | `claude-opus-5-5` | A0 Lite used the Agent Zero API. Claude Code used a Claude Max subscription. Both used default reasoning settings. |

We added the five long tasks on 20 Dec 2026 without rerunning the original 25. All three long comparisons used the same [A0 Lite 0.17.0 checkout](https://github.com/agent0ai/a0lite/tree/bb2a80aafd2d01618c682f25d55190c1d14b99e2), including its updated default prompts. Opponent versions, models, providers and reasoning settings were unchanged.

Each agent kept its own instructions and tools. Each attempt started in a fresh non-root Linux container with Python 3.12.16, Node 22.23.4, Git 2.47.3, a 768 MiB limit and 128 PID limit. The agent had 180 seconds for short and medium tasks and 600 seconds for long tasks. The CLIs ran unattended with approvals disabled.

The runner shuffled tasks with seed 2439 and alternated launch order. Runs used up to six workers per model, except the original Astra run (12 workers across four models, `printbid` first as a tracing check). Long Neon tasks ran in groups of two and three; the long Astra and Opus runs overlapped.

### Counting tokens

We sum provider-reported input and output across the whole task, including tools, repeated history and cached input on each request. We do not add reasoning tokens already included in output. The [in-container runner](inside.py) reads:

- **A0 Lite:** each `prompt_tokens` and `completion_tokens` event via the [meter](meter.py).
- **Pi:** `totalTokens` on each assistant `message_end`, with output subtracted to get input.
- **Codex CLI:** session JSONL `token_count` events, checked against `turn.completed`. Cached input is already included.
- **Claude Code:** the final `stream-json` result, not intermediate cumulative events. Native `usage` and `modelUsage` agreed on the original 25 runs: 152 uncached input + 297,862 cache writes + 1,477,061 cache reads + 22,681 output = 1,797,756 tokens.

Tokens are not prices. Cached input can cost less, tokenizers differ across models, and different providers can route or report the same model differently. In particular, the Opus comparison does not isolate the harness from the provider. The five long tasks account for more than half of A0 Lite’s tokens on each model. They test multi-step work, not context-window exhaustion or general coding ability.

## Reproduce the task runs

From the repository root, use Bash, Git with release tags, Python 3.12+ and Docker on Linux x86-64. The [Dockerfile](Dockerfile) builds two images per opponent. The commands use the current benchmark scripts and select the historical A0 Lite runtime separately. No credentials enter the build context.

```bash
set -e
out=$(mktemp -d)
bench=tests/benchmarks
long="$out/build-long"
mkdir -p "$long/$bench"
git archive bb2a80aafd2d01618c682f25d55190c1d14b99e2 a0lite | tar -x -C "$long"
cp "$bench"/Dockerfile* "$bench/venice.ts" "$long/$bench/"
for agent in pi codex claude; do
  version=v0.16.0
  if [ "$agent" = pi ]; then version=v0.17.0; fi
  if [ "$agent" = codex ]; then version=v0.14.0; fi
  context="$out/build-$agent"
  mkdir -p "$context/$bench"
  git archive "$version" a0lite | tar -x -C "$context"
  if [ "$agent" = pi ]; then
    git archive d6db4191d8a59934079af09e928f96cb0ea22ccc a0lite/prompts | tar -x -C "$context"
  fi
  cp "$bench"/Dockerfile* "$bench/venice.ts" "$context/$bench/"
  docker build --target "$agent" -t "a0lite-bench:$agent" -f "$context/$bench/Dockerfile" "$context"
  docker build --target "$agent" -t "a0lite-bench:$agent-long" -f "$long/$bench/Dockerfile" "$long"
  python3 "$bench/run.py" validate --against "$agent"
done
```

Check for 30 `OK` results per opponent. To reproduce only the five new tasks, add `--suite long` to each `run.py` and `summarize.py` command. Use `--suite standard` for just the original 25. The remaining commands **use live quota**. Set `A0_API_KEY` in `~/.a0lite/config/.a0lite/.env` for Neon and Opus. Use current file-based logins at `~/.codex/auth.json` and `~/.claude/.credentials.json` for the subscription clients. The [runner](run.py) passes credentials over stdin without refresh tokens. Only run trusted fixtures: agents have network access and can read their own credentials. Keep the output directory private.

```bash
for agent in pi codex claude; do
  python3 "$bench/run.py" probe "$out/probe-$agent" --against "$agent"
done
```

Check both agents’ probes for each image before scoring. In the same shell:

```bash
for agent in pi codex claude; do
  python3 "$bench/run.py" run "$out/$agent" --against "$agent" --workers 6
  python3 "$bench/summarize.py" "$out/$agent" --against "$agent"
done
```

The replay runs only these three models. It retries an unsuccessful run once in a new container, preserving the original and writing the retry under `retry/`. The [summary](summarize.py) uses the retry if present. This applies the Neon and Opus rule to new runs, including completed failures, unlike the historical Astra selection above. Provider behavior, task order, concurrency and model outputs can vary.

## Source size

| A0 Lite 0.16.0 | Pi 1.10.0 | Codex CLI 0.178.0 | Claude Code |
|---:|---:|---:|---:|
| 5,049 Python | 119,199 TypeScript | ~950,000 Rust and JavaScript | Undisclosed (closed source) |

We counted first-party runtime source with `cloc` 2.04, excluding tests, comments, blank lines, external dependencies and identifiable generated files. Languages differ; these counts describe the codebases, not performance.

For [Codex](https://github.com/openai/codex/tree/rust-v0.178.0), start at `codex-rs/cli`, follow local Cargo runtime dependencies across platforms, then follow Rust module declarations from the CLI entry point and library roots. Exclude test-only modules, test helpers and generated bindings. Strip inline `#[cfg(test)]` items before counting. We used a Rust syntax tree and counted 949,410 Rust lines plus 240 in `codex-cli/bin/codex.js`. This is an estimate: conditional compilation and macros make the boundary approximate. Counting the whole repository includes unrelated programs and tests.

```bash
src=$(mktemp -d)
git archive v0.16.0 a0lite | tar -x -C "$src"
git clone -q --depth 1 --branch v1.10.0 https://github.com/earendil-works/pi.git "$src/pi"
cloc --quiet --skip-uniqueness --include-ext=py "$src/a0lite"
cloc --quiet --skip-uniqueness --include-ext=ts --exclude-dir=test,tests,vendor \
  --not-match-f='\.(models|generated|test|spec|d)\.ts$' \
  "$src/pi"/packages/{agent,ai,codemode,coding-agent,mcp,schema,telemetry,tui}/src
```

<details>
<summary>Supplementary A0 Lite and Pi measurements</summary>

A0 Lite 0.16.0 has no external runtime dependencies, one tool and 203 `@extensible` functions. Pi’s managed installation has 17 direct and 109 total external packages, four default tools and 41 named extension events. Functions and events represent different APIs.

The default system prompt, skill listings and tool definitions totaled **385 tokens for A0 Lite** and **1,097 for Pi** using the same `o200k_base` tokenizer.

We [captured each CLI’s first Chat Completions request](prompt.py) locally in the task image with an empty `/work` directory and the DeepSeek V4.1 Flash 1017 model ID. We counted the full system message and the complete tools array as compact JSON, including descriptions and parameter schemas. We excluded user input and API framing. Project instructions, additional skills and different installation paths can change the total. The task results above use each provider’s own token counts.

```sh
docker run --rm -i --network none a0lite-bench:pi python3 - < tests/benchmarks/prompt.py |
uv run --no-project --with tiktoken==0.14.0 python -c '
import json, sys, tiktoken
encode = tiktoken.get_encoding("o200k_base").encode
for name, system, tools in map(json.loads, sys.stdin):
    print(name, len(encode(system)) + len(encode(tools)))
'
```

</details>

## Installed size

We measured standalone installs before login on Linux x86-64. The official installers ran in the same Docker image. We counted apparent bytes once per file, including launchers, assets, dependencies, runtimes and package managers, but not the OS, caches, downloads or user data. An existing Python or Node installation can reduce the incremental space needed.

| CLI | What the total includes | Bytes | MiB |
|---|---|---:|---:|
| A0 Lite 0.16.0 | Release tree, Python 3.15.3, uv and uvx 0.14.0 | 145,880,326 | 139 |
| Pi 1.10.0 | Managed install, Node 22.23.4, npm 10.9.9, npx and Corepack | 274,259,130 | 262 |
| Codex CLI 0.177.3 | Standalone package and launcher | 497,486,778 | 474 |
| Claude Code 2.1.346 | Native installation and launcher | 305,496,983 | 291 |

Use the release tree to include its shipped assets. Verify versions in the build output; installers and runtime downloads can change. Divide each `total` by 1,048,576 and round independently.

```bash
install_src=$(mktemp -d)
git archive v0.16.0 | tar -x -C "$install_src"
docker build --target idle -t a0lite-bench:size -f "$install_src/tests/benchmarks/Dockerfile" "$install_src"
docker run --rm --network none a0lite-bench:size sh -ec '
  cd "$HOME"
  du -sbc .a0lite/app .local/bin/a0 .local/bin/a0lite .a0lite/python .a0lite/bin
  du -sbc .codex/packages .local/bin/codex
  du -sbc .local/share/claude .local/bin/claude
  cd /usr/local
  du -sbc "$HOME/.pi" "$HOME/.local/bin/pi" bin/node bin/nodejs include/node \
    share/doc/node share/man/man1/node.1 lib/node_modules bin/npm bin/npx bin/corepack
'
```

## RAM before, during and after a task

| CLI | After login | Peak during task | 30 s after reply |
|---|---:|---:|---:|
| A0 Lite 0.10.0 | 33 MiB | 34 MiB | 35 MiB |
| Pi 1.10.0 | 110 MiB | 122 MiB | 121 MiB |
| Claude Code 2.1.346 | 161 MiB | 184 MiB | 183 MiB |
| Codex CLI 0.177.3 | 317 MiB | 372 MiB | 372 MiB |

The README uses the median peak from this separate interactive experiment. Its CLI versions differ from the task runs.

We used the official install scripts in a separate Debian 12 image with Node 22.23.4. A0 Lite's installer ran from the 0.10.0 checkout and installed Python 3.15.3 through uv. Each CLI ran in its own fresh container with networking enabled, a signed-in account and a 120 × 32 terminal. We ran the four CLIs side by side and collected three completed sessions per CLI.

A0 Lite, Pi and Codex CLI used GPT-6.3 Astra. Claude Code used Opus 5.5. We gave all four the same [print quote task](workcases.py) with three local files and checked for the expected answer, `Tide $71.84`. Codex asked for permission to read the files when its internal sandbox could not start inside Docker. We approved the fixture reads. These interactive trials are separate from the scored runs.

[The sampler](idle.py) waited 30 seconds from launch and again 30 seconds from the answer, leaving the conversation open. At each point it took the median of five readings one second apart. During the task it sampled repeatedly with a 100 ms pause between readings, from submission until the expected answer appeared. The highest observed value can miss shorter spikes. Memory can keep changing after the reply.

Each reading summed proportional set size (PSS) from Linux `/proc/PID/smaps_rollup` for the CLI and its descendants. PSS divides shared pages among the processes using them. The sampler ran outside the CLI process tree. Each column gives the median of three completed sessions, rounded to the nearest MiB.

A separate three-round check without in-task sampling gave these before and after medians in MiB — A0 Lite 33 → 35, Pi 110 → 119, Claude Code 161 → 183 and Codex CLI 320 → 376. The figures describe this short task and environment. They can vary with startup activity, model, runtime and session length.

### Reproduce the RAM test

This is a live test with 12 short tasks. Use a Linux host with Python 3.12 or newer, Docker and valid file-based subscription logins for Codex CLI and Claude Code. The sampler reads `~/.codex/auth.json` and `~/.claude/.credentials.json`, removes refresh tokens from the copies and passes the relevant credentials over standard input. It removes each container when the trial ends. Run interactively so you can review any file access request. Verify the versions printed by the build, since install scripts can change.

```sh
ram_src=$(mktemp -d)
git archive v0.10.0 | tar -x -C "$ram_src"
docker build --target idle -t a0lite-bench:fresh -f "$ram_src/tests/benchmarks/Dockerfile" "$ram_src"
python3 tests/benchmarks/idle.py
```
