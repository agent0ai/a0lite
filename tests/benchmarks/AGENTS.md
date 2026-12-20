# Benchmarks

## Purpose

Reproduce the README comparison in disposable Docker containers. Live runs are opt-in and separate from unit tests.

## Ownership

This directory owns the task fixtures, graders, Docker images, token and RAM measurements, installation and source comparisons and [report](REPORT.md).

## Local Contracts

- Compare A0 Lite separately with Pi on Gemini 4 Neon, Codex CLI on GPT-6.3 Astra and Claude Code on Opus 5.5. Use identical fixtures within each pair and keep native prompts and tools. Record runtime versions, provider differences and model settings.
- For Neon, use the pinned runtime and default prompts in the report. Both agents use the Agent Zero API with low reasoning effort and no extra Venice system message. Enable reasoning on Pi’s custom model.
- `run.py` and `summarize.py` default to all 30 tasks. `--suite standard` selects 11 short and 14 medium tasks (180 seconds); `--suite long` selects the five seven-ticket applications in `longcases.py` (600 seconds). Use the report’s pinned `-long` images for the latter. Keep public ticket files, seeded cases and grading consistent across models.
- Count first-request system text, default skill listings and tool definitions with the same tokenizer. Keep this separate from provider-reported task usage.
- Measure full installs in the `idle` Docker stage, including shipped assets, dependencies, runtimes and package managers. Keep the release file list in `Dockerfile.dockerignore` current.
- Count A0 Lite's `@extensible` functions and Pi's named `ExtensionAPI.on` events separately.
- Keep credentials, raw runs and screenshots outside the repository. Never put credentials into build contexts, images or command arguments.
- Retry an unsuccessful task once in a fresh container. Preserve the first attempt and use the retry for scoring. Count incomplete runs as non-passes. Compare tokens only on mutually completed pairs, including incorrect answers. Explain historical differences in retry policy.
- Measure RAM in fresh installs at the signed-in prompt, during the same task and after it. Keep the full process tree and sampling window consistent.

## Work Guidance

Use the report's commands from the repository root. Update the report and README together when results change. Show peak RAM, installed size and token multipliers relative to the same-model A0 Lite baseline in the README. Keep the full measurements in the report.

## Verification

Run `python3 tests/benchmarks/run.py validate --against <agent>` after building each task image (`pi`, `codex`, `claude`). Check each pair of harnesses with `summarize.py <folder> --against <agent>`. Use the report's offline `prompt.py` capture and installation commands to verify the README figures. The separate `idle.py` run checks startup and the expected task answer before reporting RAM.
