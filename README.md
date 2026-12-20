<p align="center">
  <a href="https://youtu.be/ekjWZNXcfCk"><img src="https://raw.githubusercontent.com/agent0ai/a0lite/main/.github/assets/banner.svg" alt="Watch the Agent Zero Lite launch video on YouTube" width="100%"></a>
</p>

<p align="center">
  <a href="https://agent-zero.ai"><img alt="Website" src="https://img.shields.io/badge/www-agent--zero.ai-0A192F?style=flat&amp;logo=googlechrome&amp;logoColor=white"></a>
  &nbsp;
  <a href="https://discord.gg/B8KZKNsPpj"><img alt="Discord" src="https://img.shields.io/badge/Discord-5865F2?style=flat&amp;logo=discord&amp;logoColor=white"></a>
  &nbsp;
  <a href="https://x.com/Agent0ai"><img alt="X" src="https://img.shields.io/badge/X-000000?style=flat&amp;logo=x&amp;logoColor=white"></a>
  &nbsp;
  <a href="https://www.youtube.com/@AgentZeroFW"><img alt="YouTube" src="https://img.shields.io/badge/YouTube-FF0000?style=flat&amp;logo=youtube&amp;logoColor=white"></a>
  &nbsp;
  <a href="https://github.com/sponsors/agent0ai"><img alt="GitHub Sponsors" src="https://img.shields.io/badge/Sponsors-FF69B4?style=flat&amp;logo=githubsponsors&amp;logoColor=white"></a>
</p>

# Agent Zero Lite - smaller than Pi, more extensible

<img src="https://raw.githubusercontent.com/agent0ai/a0lite/main/.github/assets/benchmark.svg" width="100%" alt="Peak RAM during a print quote task — A0 Lite 34 MiB, Pi 122 MiB, Claude Code 184 MiB, Codex CLI 372 MiB. A0 Lite has zero runtime dependencies and one tool. A0 Lite has 96% fewer lines of code than Pi and used 62% fewer tokens on Gemini 4 Neon.">

Agent Zero’s extension system, plugins and code execution, rebuilt into the smallest possible terminal agent.

- **One tool, the terminal.** More efficiency, freedom, power.
- **Zero runtime dependencies.** A0 Lite runs on the Python standard library.
- **Extensible all the way down.** Extensions can wrap or replace core functions and extend each other.
- **Settings at every level.** Configure globally, per folder or per chat. The closest setting wins.
- **Zero telemetry.** Your agent, not ours.

Watch the launch <a href="https://youtu.be/ekjWZNXcfCk">YT video</a>.

<p align="center">
  <img src="https://raw.githubusercontent.com/agent0ai/a0lite/main/.github/assets/session.webp" alt="A0 Lite building a bakery website on desktop and checking system health on an iPhone" width="100%"><br>
  <em>A0 Lite running in a desktop terminal and on an iPhone 17 via Pocket Distro. Fully functional, no jailbreak required.</em>
</p>

## Install

```sh
curl -LsSf https://a0lite.agent-zero.ai/install.sh | sh
```

Or with Python 3.12 or newer:

```sh
pip install a0lite
```

Or clone the repository and run `install.sh`:

```sh
git clone https://github.com/agent0ai/a0lite.git
cd a0lite
./install.sh
```

On Windows, run the same commands inside WSL.

Then run `a0` or `a0lite`.

## Contributing with plugins

[Explore community plugins or publish your own](https://www.agent-zero.ai/p/lite/plugins/).

## A0 Lite vs Pi, Codex CLI and Claude Code

A0 Lite passed **90/90 tasks** and used fewer tokens in **all 90 head-to-head comparisons**. We ran the same 30 tasks on three models, each time comparing A0 Lite with one other agent. The suite includes 11 short tasks, 14 medium tasks and five long tasks with seven stages each.

<img src="https://raw.githubusercontent.com/agent0ai/a0lite/main/.github/assets/token-comparison.svg" width="100%" alt="Tokens on matched tasks: A0 Lite vs Pi on Gemini 4 Neon, 306k vs 806k; vs Codex CLI on GPT-6.3 Astra, 202k vs 1.75m; vs Claude Code on Opus 5.5, 430k vs 3.12m.">

| Metric | A0 Lite | Pi | Codex CLI | Claude Code |
|---|---:|---:|---:|---:|
| Model | All three | Gemini 4 Neon | GPT-6.3 Astra | Opus 5.5 |
| Tasks passed | **90/90** | 30/30 | 29/30 | 30/30 |
| Tokens spent vs A0 Lite | **1×** | 2.6× | 8.7× | 7.3× |
| Tokens spent | **202k–430k** | 806k | 1.75m | 3.12m |
| Peak RAM during task | **34 MiB** | 122 MiB | 372 MiB | 184 MiB |
| Installed size including runtime | **139 MiB** | 262 MiB | 474 MiB | 291 MiB |
| Source lines excluding tests | **5,049** | 119,199 | ~950,000 | Undisclosed |

Each multiplier uses A0 Lite’s token total on the **same model and completed tasks**: 306k on Neon, 202k on Astra and 430k on Opus. Both agents used low reasoning effort on Neon. Counts include cached input and do not measure cost.

We measured RAM and installed size separately. See the [full benchmark report](https://github.com/agent0ai/a0lite/blob/main/tests/benchmarks/REPORT.md) for versions, providers, retries, task results and reproduction steps.

---

<p align="center">
  Made by <a href="https://agent-zero.ai">Agent Zero</a>
</p>
<p align="center">
  <a href="https://agent-zero.ai">Website</a> ·
  <a href="https://github.com/agent0ai">GitHub</a> ·
  <a href="https://discord.gg/B8KZKNsPpj">Discord</a> ·
  <a href="https://x.com/Agent0ai">X</a> ·
  <a href="https://www.youtube.com/@AgentZeroFW">YouTube</a> ·
  <a href="https://github.com/sponsors/agent0ai">Sponsor</a>
</p>
