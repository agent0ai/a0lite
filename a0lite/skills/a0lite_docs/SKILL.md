---
name: a0lite_docs
description: How A0 Lite works; control, configure, extend it from inside; its commands, showing yourself an image file, its docs. Read before changing, configuring or explaining A0 Lite.
---

# Agent Zero Lite from the inside

You run inside Agent Zero Lite (A0 Lite). This file tells you how to control the running session and where to read more. Read the linked files only as far as the task needs.

## Commands

Every command the user types as `/name` you run with your terminal tool:

```sh
$A0LITE <name> [arguments]
```

It runs inside this very session, which `$A0LITE_SESSION` names, and prints what the command wrote. A command that would ask the user something fails: give it arguments.

`$A0LITE help` lists all commands with their arguments. The ones you need most:

| Command | What it does |
| --- | --- |
| `help` | List all commands |
| `info` | What this A0 Lite is and what applies here: version, session, config roots with their paths, context files, plugins, skills. Start here when something is not as expected |
| `plugins`, `plugins on\|off <name>` | The plugins with their state and any problems; turn one on or off. It applies after `reload` |
| `plugins check <author/repo>`, `plugins install -y <author/repo>` | Show a plugin on GitHub with what it depends on; install it. Only when the user asked for the plugin |
| `image <absolute path>` | Show yourself an image file (png, jpg, jpeg, gif, webp). You get it right after the result of the tool call. The model must be able to see images |
| `title <text>` | Name this chat; shown in the status above the input |
| `context` | Context in use, its limits, and what takes how much |
| `model`, `provider`, `statusline`, `resume` | Without arguments: the current model, provider, status line, or the saved chats |
| `reasoning`, `reasoning <level>` | How much the model thinks: the level that is set, or set it: `default`, `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`. Not every model takes every level; a wrong one fails your next request, `default` takes it back |
| `params`, `params <path>=<value> ...` | What the model is sent with every request, or set it, see "Model parameters" below |
| `statusline <item> ...` | Show these status items in this order and turn the others off |
| `verbosity`, `verbosity <mode>` | How much of your tool calls the user sees: `minimal` none, `compact` a mark each, `default` the command, `preview` also the first lines of output |
| `stop`, `pause` | Interrupt your own turn now, or hold it once the running tools are done until the user lets it go on |
| `goal`, `goal finish \| fail \| pause` | The goal you are working on, if any; end it as reached or unreachable, or hold it to ask the user something |
| `wait <minutes>` | Pause after this batch of tools. Resume automatically or on a message. Background terminals already notify on completion |
| `cwd`, `cwd <path>` | The working directory of the session, or move the session to another one: A0 Lite reloads there, this chat goes on, and you are told the instructions that apply in the new place |
| `message [--queue | --wait] <text>` | Send a message into this conversation from outside, see "Messages from outside" below |
| `terminals`, `terminals kill <session> \| all` | Your terminal sessions that run a command, each with how long and what; end one or all, the one you call it from included: to end a session of yours use `reset` |
| `sessions` | Ids of the running sessions |
| `update check`, `update -y` | Whether a newer A0 Lite is released; install it and restart into it, this chat goes on. `update on \| off` sets whether a start looks for one. Update only when the user asks for it |
| `goal finish`, `goal fail`, `goal pause` | Rest the goal the user gave you: done and checked, impossible, or you need the user. `goal` shows it |
| `reload` | Restart A0 Lite so that changed extensions, skills and prompts are loaded. This chat goes on: the call returns a note that it was reloaded, your shell sessions are reset, and you continue your turn |

Refused while you are answering, as they would replace the conversation under your turn: `clear`, `new`, `resume <id>`, `compact`, `model <id>` and `provider <name>`. The user runs them between turns.

`exit` ends the session and your turn with it. Run it only when the user asked for it, and say first what will happen.

## Model parameters

`$A0LITE params` prints the parameters sent with every request to the current model, as JSON. Set them with `<path>=<value>`, several in one call; they apply from the next request, also within your turn:

```sh
$A0LITE params temperature=0.7                 # for the current model
$A0LITE params reasoning/effort=high           # a nested field: {"reasoning": {"effort": "high"}}
$A0LITE params temperature=                    # take it back
$A0LITE params providers/venice/body/top_p=0.9                          # for all models of a provider
$A0LITE params providers/openrouter/models/org/model-1.5/body/seed=7    # for another model
```

- Path parts are separated by `/`. A path that does not start with `providers/` is a parameter of the current model. In a full path the model id may hold slashes itself; it ends at `/body/`.
- A value is JSON (`0.7`, `true`, `'{"a": 1}'` in quotes), or plain text when it is not.
- The parameters of a model are merged over those of its provider. They are kept in `config.json` of the closest config root as `providers.<name>.body` and `providers.<name>.models.<model id>.body`.
- Names are the provider's own, nothing is checked: how much a model reasons is set with `reasoning <level>`, which knows the field of each provider. A parameter the provider does not take fails your next request with its error; take it back then.

`openai` uses Responses with `OPENAI_API_KEY`. Legacy models and Chat-only parameters use Chat Completions; force it with `"providers": {"openai": {"api": "chat"}}`. `codex` uses a ChatGPT subscription: only the user can sign in, in `/provider`. `anthropic` and `gemini` speak their own APIs. Custom endpoints default to Chat Completions: `"providers": {"mine": {"url": "https://host/v1"}}`, with `MINE_API_KEY` in `.env`, or `"key": ""` for none.

## Messages from outside

`$A0LITE message <text>` puts a message into this conversation without adding a source label. While you are answering you get it behind the tool calls that run; with `--queue` only when your turn is done. While you are idle it starts a new turn. Quote free text as one argument. To send text beginning with an option, use `message -- <text>` or `message --wait -- <text>`. Use `goal -- <text>` for a literal goal like `pause`.

Use it to be told of something you would otherwise have to keep checking: leave a script running that watches, and have it call you when there is news.

- Start every such message with a short prefix in square brackets that says what sends it and why, such as `[disk watch] /data is 95% full`, so that you know later, in a long conversation, why you are being called.
- Report what changed, not every check: each message costs a turn.
- The script ends when the call fails: the session is gone then.
- A script started plainly, or with `&`, lives as long as your shell sessions: until a reload, a new chat or the end of A0 Lite. Start it with `nohup <command> >/dev/null 2>&1 &` when it has to outlive those. After a reload the same call still reaches this chat.
- From a place that does not have your environment, such as cron, name the session and the command in full: the values of `$A0LITE` and `$A0LITE_SESSION`, as `<A0LITE> --session=<A0LITE_SESSION> message <text>`.

## Documentation

The paths are relative to the installation, the folder two levels above this file. `README.md` and the project's `AGENTS.md` are one folder further up, where A0 Lite was installed by its installer or runs from a checkout.

| File | What it covers |
| --- | --- |
| `../README.md` | Short introduction for users |
| `../AGENTS.md` | The project: its rules (Zen), layout, config hierarchy, boot, installation |
| `core/AGENTS.md` | The kernel: the extension system (`@extensible`, `@before`, `@after`, `@wrap`), commands, text in and out |
| `extensions/AGENTS.md` | Every bundled extension and the rules for writing one: input box and dialogs, chats, config, models, agent, tools, skills, sessions, compaction, the status line and how a plugin adds an item to it |
| `plugins/AGENTS.md` | How a plugin is laid out, turned on and off, and installed |
| `plugins/a0lite/AGENTS.md` | The bundled plugins: `acp`, `anthropic`, `codex`, `gemini`, `goal`, `transcript`, `image`, `heal`, `update`, `tips` |
| `prompts/` | The prompts that are sent: `system.md`, the sections of the system prompt, `compaction.md` and what follows a compaction, `tools.md`, `steer.md`; a plugin brings its own, as `goal` does |

## Changing A0 Lite

- A config root is a folder named `.a0lite`. `info` lists the ones that apply here with their paths, closest first, and marks the one settings are saved to. The user's own are in `~/.a0lite/config`, which mirrors the file system: `~/.a0lite/config/.a0lite` is the global one, `~/.a0lite/config/<path of a folder>/.a0lite` is for that folder, made by `init`. A `.a0lite` inside a project is what the project shares (`init shared`); it and a project's `AGENTS.md` are used only after the user trusted the folder: they are asked at the start, never trust it for them. The closest root wins. Change things in a root of the user, or in the project's when it is meant for everyone, not in the installation.
- An extension is a Python file in `<config root>/extensions/`. Read `core/AGENTS.md` and the section "Any extension file" of `extensions/AGENTS.md` before you write one. A file of the same name as a bundled one replaces it.
- A skill is `skills/<name>/SKILL.md` with `name` and `description` between `---` lines at its start. Put it in a config root or, to share across agents, in `~/.agents` or a trusted project's `.agents`. Closest wins, A0 Lite's own first at the same level.
- A prompt is replaced by a file of the same name in `<config root>/prompts/`.
- Launch a separate process with `--config='{"model":"..."}'` for temporary overrides. `--isolated` saves overrides and edits in the chat’s `config.json` and secrets in its `.env`. Read-only commands create no chat. Resume restores saved settings. `/new` and `/clear` copy them into a fresh chat.
- `$A0LITE --session= message --wait "task"` waits for a new agent’s answer and exits. Use `$A0LITE --chat=<id> message --wait "task"` for an existing chat. It uses the running session or loads the saved chat. `--session=<id>` requires a running session. A busy session rejects `--wait`; use `message` for delivery without waiting.
- Normally settings are in `<config root>/config.json`, secrets in the `.env` of the global root. Commands save to the user's own root, never into a project's `.a0lite`; edit that by hand when a setting is meant for everyone. A session reads config roots, trust and settings when it starts: a command changes them for the session it runs in at once, while a `config.json` edited by hand, or changed by another session, applies after `reload`.
- Publish: see `plugins/AGENTS.md`. For GitHub `owner/repo`, put `[![A0 Lite Plugin](https://api.agent-zero.ai/lite/plugins/badge.svg?repo=owner/repo)](https://www.agent-zero.ai/p/lite/plugins/?repo=owner/repo)` in `README.md`. Replace both coordinates. Publish only when asked.
- A plugin is a folder `plugins/<author>/<repo>/` with extensions, skills and prompts that is turned on and off as one. `plugins` lists them, `plugins on|off <name>` toggles one, `plugins check <author/repo>` shows a plugin on GitHub with what it depends on and any warnings, `plugins install -y <author/repo>` installs it. A plugin is code of someone else that runs with the user's permissions: install one only when the user asked for it.
- Changes take effect after `reload`.

A small extension that adds a command:

```python
from core import ui
from core.commands import command


@command("hello", "Say hello")
def hello(args: str) -> None:
    ui.write(f"Hello {args or 'world'}")
```

Fixed first arguments: `@command("hello", "Say hello", options={"loud": "In capitals"})`; the input box offers them behind `/hello `.

## Working on A0 Lite itself

When the task is to change A0 Lite's own source, in a checkout of its repository, read that checkout's `AGENTS.md` first, its section "Developing A0 Lite" above all. In short:

- Never try your change in the A0 Lite you run in, and not with its state: `~/.a0lite` holds the user's config, keys and chats.
- Run the checkout as an instance of its own, from its folder:

  ```sh
  env -u A0LITE_SESSION A0LITE_HOME=$PWD/tmp/home uv run python -m a0lite <command>
  ```

  `A0LITE_HOME` gives it its own state folder. Without `env -u A0LITE_SESSION` the command would be sent to your own session and run by the installed code, not by the checkout.
- `$A0LITE` is the installed A0 Lite: use it to control your session, never to test the checkout.
- Run its tests with `uv run python -m unittest discover -t . tests`; they use a temporary home.
