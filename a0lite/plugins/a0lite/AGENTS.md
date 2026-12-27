# Bundled plugins DOX

## Purpose

The plugins A0 Lite ships with, under the author `a0lite`: features that work like any bundled extension and can be turned off with `/plugins`.

## Ownership

| Plugin | Files in its `extensions/` | Owns |
| --- | --- | --- |
| `acp` | `acp.py` | `acp`: A0 Lite as an agent of the Agent Client Protocol: the router a client starts and the worker of each session |
| `pipe` | `pipe.py` | One steerable turn over JSON lines and provider/model discovery |
| `anthropic` | `anthropic.py` | Claude as a provider: the Messages API of Anthropic |
| `bedrock` | `bedrock.py` | Amazon Bedrock Runtime over Chat Completions |
| `codex` | `codex.py`, `_ws.py` | A ChatGPT subscription as a provider: the sign-in, its tokens, the Responses API of Codex |
| `gemini` | `gemini.py` | Gemini as a provider: the Gemini API of Google |
| `goal` | `goal.py`, and `prompts/goal.md` | `/goal`: an objective the agent is asked about after every turn until it rests |
| `transcript` | `transcript.py` | `/transcript`: the whole conversation with tool calls and results |
| `image` | `image.py`, `refused.py`, and `prompts/image.md` | `/image`: show the model an image file; images a model refuses are taken out of the conversation |
| `heal` | `heal.py` | Replies a model gets wrong, asked for again: an empty reply |
| `update` | `update.py` | `/update`: a newer A0 Lite is looked for in the background of a session, announced above the input box and installed |
| `tips` | `tips.py`, and `tips.txt` | `/tips`: a tip under the line of a running answer |

## Local Contracts

- The rules of [../AGENTS.md](../AGENTS.md) and of [../../extensions/AGENTS.md](../../extensions/AGENTS.md) apply. A plugin here imports bundled extensions (`from extensions import agent`) and its own siblings (`from . import sibling`), never another plugin without naming it in `dependencies`.
- A feature belongs here, not in `extensions/`, when A0 Lite is complete without it and no bundled extension imports it. `wait.py` stays an extension for that reason: background timers and terminal reminders coordinate with it.
- A hook target in here is `plugins.a0lite.<plugin>.extensions.<file>.<function>`.
- Each provider plugin registers its defaults in `llm.PRESETS` and any new API in `llm.APIS`.
- Each plugin has a `plugin.json` with `name`, `title`, `description`, `version` and `a0lite`.
- A tip about what a plugin brings is a line of that plugin's own `tips.txt`, so it is shown only while the plugin is on; see Tips.

### ACP (`acp/extensions/acp.py`)

- `a0lite acp` is an agent of the Agent Client Protocol, version 1: JSON-RPC, one object a line, on standard input and output. A client starts it: an editor, or an orchestrator such as Spynel (custom ACP command `a0lite`, argument `acp`). On a terminal the command refuses.
- A0 Lite holds one chat per process, so the process the client started is only the router, and every ACP session is a worker of its own, `a0lite --isolated [--chat=<id>] acp worker`, started in the session's `cwd`. Workers inherit `config.started` without `A0LITE_SESSION` and read their own config roots and `.env`. The chat id is the session id for the worker's lifetime. Change chats through `session/new` or `session/resume`.
- The router (`serve`, `route`) answers `initialize` itself (`initialize(params)`), starts a worker for `session/new` and `session/resume` (`worker`), and passes every other message on to the worker its `sessionId` names; one for a session without a worker is answered with an error. It never reads what a worker sends back: those lines go to the client as they are. On client EOF it finishes pending starts, closes worker input and waits for all relays and workers.
- Router and worker talk over the worker's session socket (`session.connect(id)` in `extensions/session.py`): the router sends `{"type": "acp", "message": <the client's JSON-RPC object>}`, and the worker replies with JSON-RPC objects for the client. A worker writes its chat id as its one line of standard output, which the router waits for before it connects, and lives until its standard input closes.
- Standard output is the protocol's. Router and worker point file descriptor 1 at standard error as soon as they have what they need of it, so nothing that is printed, by them or by what they start, reaches the client.
- A worker refuses `chat.change`: changing chats requires another ACP session. A worker (`work`) is a session without a terminal: settings and secrets are saved in the isolated chat; the chat is new or loaded, `core.kernel.start` makes it listen, and from the first `acp` message on `client` is the way to the ACP client. Its methods are in `METHODS`, each `@extensible` and given the request's `params`: `opened` (`session/new`, `session/resume`), `set_option`, `prompt`, `cancel`. An extension that wants more of a request, such as the `mcpServers` of `session/new`, extends the method; one that adds a method puts it into `METHODS`.
- `prompt` joins the text and the links of the prompt and hands it on as a session does: a message to `kernel.answer(text)`, a line that starts with `/` to `kernel.handle` as a command, collecting its reply with `session.collect()`. It checks the task returned by `kernel.answer` for completion, cancellation or failure, even if another turn has started. Failures become request errors. One prompt at a time per session.
- The turn is told as it happens, in place of being drawn: a worker skips `progress.begin`, and follows the agent and its tools as `progress.py` does. A piece of a reply (`agent.stream`) is an `agent_message_chunk`, a step a `tool_call` with status `in_progress` (`tools.start`) and then a `tool_call_update` with `completed` or `failed` (`tools.finish`). What else a turn writes goes to standard error.
- The model is the session config option `model`, of category `model`: `<provider>/<model id>`, the provider up to the first slash, so `openrouter/openai/gpt-5` is the model `openai/gpt-5` of `openrouter`. `set_option` sets provider and model for the worker alone. Only the current value is offered as a choice; any model of a known provider is accepted. A resumed worker restores the chat’s selection.
- Not there: the client's file system and terminal (A0 Lite works in its own shell), permission requests (it asks for none), MCP servers, history sent again on `session/load` (so only `session/resume` is offered), images. Nobody can be asked in a worker, so a command takes arguments or reports, as from a shell without a terminal.
- A worker that ends by itself, as on `/reload` or `/exit`, takes its session with it: the router forgets it, and a request it had not answered stays open. Workers are not stopped while the client runs, also when their session rests.

### Pipe (`pipe/extensions/pipe.py`)

- `a0lite --session= pipe catalog` prints one JSON object with the configured `provider` and `model` (empty if unset) and `providers` (id to title, including presets, not a sign-in check). `pipe catalog <provider>` returns its configured `model` (empty for other providers) and `models` (ids from `llm.models` for that provider only). Neither starts a turn, creates a chat nor selects anything.
- `a0lite --session= pipe --check` reports `a0lite pipe 1`. `a0lite [--chat=<id>] pipe` serves one request on pipes, not a terminal. Add `--isolated` before the command to keep settings private. Do not start another transport inside a session. Each direction carries UTF-8 JSON objects, one per line. Stdout is protocol only.
- Read `{"session":"<id>"}`. Send `{"message":"literal prompt"}` once. Before or during the answer send session commands as on the socket: `{"command":"/reasoning high"}` before starting, `/message <text>` to steer, `/stop` to cancel. Wait for `code` (zero on acceptance) before the next request. The controller is trusted like a socket client. A command starting work (including `/continue`) adds `turn: true` to its reply; its code acknowledges the command, not the answer. Follow completion of turns and their scheduled follow-ups, including background terminal deliveries and socket requests while stdin is idle. Replacing a timer is not an interruption. Start a new Pipe to change chats.
- `delta` streams text, `assistant` is a complete reply item, `tool` its next action. Only `{"done":true}` succeeds; `error` includes interruption. EOF on input lets the work finish and saves pending attachments on command-only requests. Reload restores the original pipes and resumes the same chat without repeating the session event or prompt. An idle reload acknowledges after restarting. The process exits; resume its chat for another turn.

### Anthropic (`anthropic/extensions/anthropic.py`)

- A provider with `"api": "anthropic"` is served over the Messages API; the plugin brings the provider `anthropic` itself (titled `Anthropic API`, at `https://api.anthropic.com/v1` with the header `anthropic-version`), whose key is `$ANTHROPIC_API_KEY`. Its reasoning level is `output_config/effort`, from `low` to `max`. The key goes as the bearer token every provider gets.
- Models come from `GET /models?limit=1000`. `max_tokens`, which the API requires, is the most the model can write, asked once per model from `GET /models/<id>` and kept in `limits`.
- `claude` is the API (`llm.APIS["anthropic"]`): `POST /messages`, streamed. System messages go as `system`, the rest as messages of user and assistant by turns (`turns`): what follows of the same side joins it, so the results of a turn's tool calls and what the user sent behind them are one message. Tool calls are `tool_use` blocks, results `tool_result`, images `image` with a base64 source. A tool call that starts to arrive is told to `llm.calling()`.
- Thinking is left to the model, nothing asks for it or turns it off. A reply that holds thinking keeps its content blocks as they came in `_extras["anthropic.content"]`, and they are sent back in place of what would be built from the message: the API wants them unchanged. The text of the thinking is also kept as `llm.reasoning`, to be read; it stays when the blocks are dropped.
- Thinking holds only for the conversation it came from: after a compaction or another change of what was sent before, the API refuses it with a 400 that names the `thinking` block. `claude` then drops what was kept from every message and asks once more; the conversation goes on without that thinking.
- Cache: every request has `cache_control` at its top, so the API reads what was sent before from the cache and writes the rest there.
- Usage is counted the way `llm.usage` has it: the prompt is `input_tokens` plus what was read from the cache and written to it, and what was read is `cached_tokens`.
- A reply that stops with `refusal`, and an error inside the stream, are raised; an overloaded or rate-limited one as `llm.Unavailable`.

### Amazon Bedrock (`bedrock/extensions/bedrock.py`)

- `bedrock` uses the built-in Chat Completions API. `/provider` asks for the regional Runtime URL (default Stockholm, `eu-north-1`) and `BEDROCK_API_KEY`. Replace short-term keys when they expire.
- Runtime has no `GET /models`. `/model` suggests GPT-OSS 120B and 20B or accepts a typed Chat Completions model ID for the region.

### Gemini (`gemini/extensions/gemini.py`)

- A provider with `"api": "gemini"` is served over the Gemini API; the plugin brings the provider `gemini` itself (titled `Google Gemini`, at `https://generativelanguage.googleapis.com/v1beta`), whose key is `$GEMINI_API_KEY`. Its reasoning level is `generationConfig/thinkingConfig/thinkingLevel`, from `minimal` to `high`. Thought summaries the model sends are kept as `llm.reasoning`; it sends them when asked: `params generationConfig/thinkingConfig/includeThoughts=true`.
- `key` (`@before` of `llm.auth`) sends the key as `x-goog-api-key`: Google refuses a request that has a key as bearer token.
- Models come from `GET /models?pageSize=1000`: those that support `generateContent`, without the `models/` in front.
- `generate` is the API (`llm.APIS["gemini"]`): `POST /models/<model>:streamGenerateContent?alt=sse`. System messages go as `systemInstruction`, the rest as contents of `user` and `model` by turns (`contents`), joined like the turns of Anthropic. Tool calls are `functionCall` parts, results `functionResponse` parts that name the function, and its id when the model gave one, images `inlineData`. Tools are declared with `parametersJsonSchema`.
- A call the model gave no id gets `call_<n>`, counted within the reply.
- What the model signs: a reply with a `thoughtSignature` keeps its parts as they came in `_extras["gemini.parts"]`, and they are sent back in place of what would be built from the message. Gemini 3 and newer refuse the result of a tool call whose signature is missing.
- Usage: `promptTokenCount` is the prompt, everything else of `totalTokenCount` the completion, thoughts included; `cachedContentTokenCount` is `cached_tokens`.
- A prompt that is blocked (`promptFeedback.blockReason`) and an error inside the stream are raised.

### ChatGPT subscription (`codex/extensions/codex.py`)

- A provider with `"api": "codex"` is served by a ChatGPT subscription; the plugin brings the provider `codex` itself (titled `OpenAI Codex`, at `https://chatgpt.com/backend-api/codex` with `"key": ""` and the reasoning level in `reasoning/effort`). The backend is the one the Codex command line uses and is not a documented API: `CLIENT` is that command line's client id.
- Sign-in: choosing the provider in the `/provider` dialog runs `login()`, the device code flow. A dialog shows the address to open and the code to enter there, and closes by itself once the user has signed in; after `VALID` (15 minutes) it says that the code is no longer valid. Esc leaves it and the provider is not chosen. With a sign-in already there the dialog asks first whether to keep it. `provider codex` by name does not sign in.
- Tokens: `CODEX_ACCESS_TOKEN` and `CODEX_REFRESH_TOKEN` in the isolated chat’s or global root’s `.env`, written by `grant(values)` with `config.set_env`. They are read from the files on every request, not from the environment, so a token another session renewed is the one used.
- `sign` (`@before` of `llm.auth`) puts the access token, its account id and `session-id` (the chat id or `a0lite` without a chat) in the headers for either transport. An access token that runs out within a minute is renewed first. Without tokens, or when renewing is refused, the request fails with `SIGN_IN`.
- Models come from `GET /models?client_version=<VERSION>`, by `slug`.
- `responses` streams `/responses` with `store: false`. System messages join in one leading `developer` input so the prompt can be cached across turns. An explicit `body.instructions` replaces that message. GPT-6.2 and later place this field after the cacheable input.
- `events` tries an uncompressed WebSocket (`_ws.py`) for direct requests without custom headers or input overrides. Keep one connection for the same provider, endpoint and authentication headers until `chat.end`. On unchanged settings and a strict extension of the last completed input plus the replayable reply, send `previous_response_id` and only the new items. Other requests use the full input. Keep all history locally; never persist the connection or id.
- Fall back to the full HTTP POST on a refused upgrade, lost connection or missing response id before output. Retry upgrades after five minutes. A broken stream after output or a transient HTTP status in a WebSocket error raises `llm.Unavailable`: use normal retries, not image removal. Never replay a partial stream at the transport layer.
- An error in the stream (an `error` event or a failed response) raises its message. One that names a busy backend (`BUSY`: `server_error`, `server_is_overloaded`, `service_unavailable_error`) raises `llm.Unavailable`, so the request is retried only before any reply text arrives; any other is a `RuntimeError`.
- `items` converts the remaining messages to `input_text`, `output_text` and `input_image` parts, calls to `function_call` and results to `function_call_output`. Tools go flat, without the `function` level. They default to `strict: false` so Codex can omit optional arguments. The provider's `body` is merged last. A tool call that starts to arrive is told to `llm.calling()`.
- Reasoning: since nothing is stored at the backend, the reasoning of a reply comes back encrypted (`include: ["reasoning.encrypted_content"]`) and is sent again ahead of that reply's tool calls. It is kept with the reply, as `codex.reasoning` in the message's `_extras`, so it is saved and resumed with the chat, and any other provider gets the message without it. A summary of it is asked for (`reasoning: {summary: "auto"}`, which a `reasoning` of the provider's `body` adds to) and kept as `llm.reasoning`, to be read.

### Goal (`goal/extensions/goal.py`)

- A chat has at most one goal, kept in its `meta` as `goal`: `text`, `state` and a timer (`started` while active, `elapsed` seconds at rest), saved and resumed with the chat. The state is `active`, `paused`, `finished` or `failed`; `goal()` returns it, empty without one, and `put(state, text)` saves it through `chat.update`. Omit the text to keep the goal.
- `goal <text>` sets a goal and makes it active. Quote reserved words or use `goal -- <text>` to make them literal. `goal pause`, `finish` and `fail` let it rest in that state (`RESTS`), `goal resume` makes it active again, `goal clear` takes it away, `goal edit` puts `/goal <text>` into the session's input box to be changed, `goal limit <rounds>` saves `goal.limit` to the config, and `goal` alone writes the goal and its state. `OPTIONS` names these words for the command's menu. A whole argument that is one of these words (`WORDS`) is the word; anything else is the text of a new goal. Without a goal the words raise. The agent rests its own goal from its shell with the same command.
- While the goal is active, `ask()` has the agent answer `config.prompt("goal")`, its `{goal}` replaced by the text, after every turn that ends: a round, written as `Goal round 3`. It asks nothing while a message is being answered, a wait runs, or messages of `steer.py` wait or are queued, which come first. While `extensions.background.pending()` is true, the end of a turn defers the next round to a terminal completion or hourly idle reminder. Waiting this way spends neither rounds nor the no-progress allowance. Setting or resuming a goal explicitly still works. `$A0LITE wait <minutes>` pauses within the same round.
- The goal is paused, with a line saying why, after `limit()` rounds in a row (`LIMIT`, 50, or `goal.limit` in the config) and after `STALLED` (2) rounds in a row that were answered without a tool call. A turn that is interrupted or fails pauses it too (`@after` of `agent.turn`). Setting or resuming a goal resets both counters.
- It adds the item `goal`, `◎ <State>: <start of the text>` (e.g. `◎ Active: Fix the tests`), to the status line (`extensions.statusline.items`). While active it appends only the duration (`◎1h 35m`) to `extensions.progress.line`, counting across rounds but not time at rest.

### Transcript (`transcript/extensions/transcript.py`)

- `text()` is the conversation in full, without the system prompt: each message under a heading in plain words (`User`, `Assistant`, `Tool call: <name>` with its arguments one per line, `Tool result`), so it reads as text when copied. User messages are in `primary`, the model's in `highlight`, tool calls and results in `muted`; nothing is shortened or rendered as markdown. Control characters other than tab and line break are written as text (`tools.CONTROL`), so nothing a model or a tool gave reaches the terminal as a command. Behind the first heading of a message is the time it joined the conversation, `muted`, as `YYYY-MM-DD HH:MM:SS` local time: `stamp` keeps it in `_extras["transcript.time"]` ahead of `agent.keep` and `agent.restart`, preserving existing timestamps. A message kept without the plugin has none. What the model let read of its reasoning (`llm.reasoning`) is shown ahead of its reply and calls, under `Thinking`, `muted`.
- `/transcript` in a session clears the screen and writes it into the scrollback without recording it, with `Press any key to exit` under it, a `keys_only` dialog that any key leaves; then the chat is drawn again (`chat.redraw`). While it is open (`viewing`) the screen takes the conversation only: every message that joins it (`agent.keep`) is written under the transcript, and what a running turn writes meanwhile (`input.show`, `input.echo`, the rows of `progress.rows`) is held back, recorded as ever and drawn with the chat afterwards. A full redraw replays the open transcript (`@after` of `input.resized`). Asked from outside (`a0lite --session=<id> transcript`, or with `A0LITE_SESSION`), it writes the text as the command's output and leaves the session's screen alone; a plain `a0lite transcript` has no conversation to show.

### Image (`image/extensions/image.py`)

- `image <path>` attaches an image file (the types of `IMAGES`: png, jpg, jpeg, gif, webp) for the model with `agent.attach`: a line of text naming the path, then the image. Typed by the user it goes with the next message; called by the agent from its shell it arrives behind the tool result. A relative path is relative to the working directory of the session, not of the shell that calls.
- The `image` section of the system prompt (`agent.sections`) is `config.prompt("image")`: how the model calls it from its shell.

### Refused images (`image/extensions/refused.py`)

- A model that takes no images, or only a few, refuses every request of a conversation that holds one too many, so the conversation would be stuck from that image on, however it got there: pasted or attached with `image`. `recover` (`@after` of `llm.complete`, ahead of the other extensions behind it) gets such a conversation going again.
- It acts on a request that failed because the provider turned it down (`refusal`: a `RuntimeError` that is not `llm.Unavailable`) while its messages hold images. It takes out the images of the messages since the model's last reply and sends the request again with `call.func`; when that is refused too, it takes out the older ones as well and sends it once more. The newer ones go first because that leaves the conversation as the provider has cached it, and is all a model needs that only had one image too many.
- Each image is replaced where it was by the text `REMOVED`, which tells the model that the image is gone and that it should load no more. Nothing else is added to the conversation.
- When the request is answered, the user reads how many messages lost their images, and a chat that is on disk gets the conversation without them (`agent.restart`, which keeps the file with them beside it as `messages.<n>.jsonl`).
- A request that is refused without any image as well was not refused for the images: they are put back and the first error is raised. So are they when the retry is interrupted or the provider cannot be reached. At most two further requests are sent, which matters where a provider limits failed requests per minute.

### Heal (`heal/extensions/heal.py`)

- The one place for what repairs a reply so a turn goes on. Each fault has its own `@after` of `llm.complete`, which counts its tries itself, within the one request.
- Empty replies (`answered`): a reply with neither text nor a tool call (`empty`), as a request that stalled returns, would end the turn as done. It is asked for again as it was; when that comes empty too, once more with `EMPTY` as a user message behind the conversation, which goes with that request only and is not kept; a third empty reply raises `The model sent three empty replies in a row.`

### Update (`update/extensions/update.py`)

- `kind()` says how this A0 Lite was installed, from where it runs: `script` when the installation is `~/.a0lite/app`, as `install.sh` leaves it; `pypi` inside a Python environment (`site-packages` or `dist-packages`); empty for anything else, a checkout, which git updates and which is never offered an update.
- `latest()` is the newest release as a dict with `version`, `published`, its date, and `notice` when the release has a text for the user. For `script` it is `releases/latest/download/release.json` of the repository (`REPO`), one request; for `pypi` the version PyPI names.
- `mode()` says whether a start looks for updates: `on`, unless `update` in the config is `off`; a checkout is always `off`. Nothing about updates is kept on disk but this setting.
- The first start of a session (`started`, behind `core.kernel.start`, only where the user can be asked) looks in the background, once for a process (`check`, the task `looking`), so no start waits for the network. A newer release than `core.VERSION` becomes `notice`, a row among the box's `notes`: a `▲` in the `warning` color and `Update available: v<this> -> v<new>, run /update (F8 dismiss)`. It is drawn with the box and is no part of the chat. A look that fails says nothing.
- F8 (`dismiss`, a key handler of the box) takes the notice away for this process, and hands the key on (it returns False), so everyone who shows a notice of its own can listen to the same key.
- `update` writes `Checking for updates...` before it looks, so the command is echoed at once, then `A0 Lite update available: v<this> -> v<new>` with the release's notice under it, and asks `Update now?` over `Update` and `Not now`. What it wrote stays as the trace of a dialog that was left. Where the user cannot be asked, and as `update check`, it writes how to install instead; `update -y` installs without asking. `update on | off` saves the mode (`MODES`, each with what it means; with `check` and `-y` the command's `OPTIONS`).
- `update(found)` runs `install(version)` for the release shown. Installer output is captured. Only success reloads the session and resumes the chat.
- For `script`, feed the tag's `install.sh` (`RAW`) to `sh` with `A0LITE_VERSION`, `A0LITE_HOME`, the launcher's folder as `A0LITE_BIN` and the installer's uv on `PATH`.
- For `pypi`, `package_install` runs in a worker thread. Use the uv tool receipt or pipx metadata in `sys.prefix` for managed tools. Otherwise use the distribution's `INSTALLER` and target the running Python with pip or uv pip. Preserve pip's user site and uv's launcher directory. Verify the version imported by a fresh interpreter. On failure report the error and manual alternatives.

## Verification

- `uv run python -m unittest discover -t . tests`, from the repository

### Tips (`tips/extensions/tips.py`)

- A tip is a line of a `tips.txt`: in a config root, beside its `config.json`, or in a plugin's folder, beside its `plugin.json`. `tips()` returns the lines of all of them, the config roots first, closest first, then the plugins that are on: ends trimmed, spaces inside reduced to one, empty lines left out, a line that is there twice once. Nothing replaces anything: unlike a prompt or an extension, a closer file adds to the further ones.
- They are read at first use and kept in `found`; a changed file applies from the next start or `/reload`.
- `under` (`@after` of `progress.rows`) adds the tip of the moment under what a running answer shows, `└ Tip: <text>` in `muted`, wrapped at the width of the terminal onto two rows at most. Which one is the time of day in steps of `EVERY` (10) seconds, so a tip stays that long and short answers do not all show the first. It is among the rows that change above the input box and never in the scrollback.
- `/tips` writes them all, one per line.
- The plugin's own `tips.txt` holds the tips on what A0 Lite does without plugins.
