# MLX Web Chat

### A wrapper for `mlx_lm` chat that prompts models to use web tools in terminal chat.

## Facilitating the minimalist use of the MLX framework

A terminal chat client that sits on top of `mlx_lm.server` to automate web search during local MLX inference in the terminal. It behaves like a lightweight `mlx_lm.chat`, but with two tools added:

- `search_web`
- `open_url`

It is customizable through startup options and in-chat commands. The default model is `mlx-community/GLM-4.7-Flash-8bit`.

## Install

### From a local checkout:

```bash
python3 -m pip install .
```

### For development:

```bash
python3 -m pip install -e .
```

Once installed, the console command is:

```bash
mlx-webchat
```

This package depends only on `mlx-lm>=0.31.1` beyond the Python standard library.

## Why `mlx-webchat` exists

This project began as a local modification that made terminal-only MLX usage much more practical for web-grounded queries without relying on a separate GUI app. It is meant to survive `mlx_lm` upgrades cleanly. A PyPI package can safely install its own console script on top of `mlx-lm`, but it cannot reliably inject a new `mlx_lm webchat` subcommand unless `mlx_lm` itself adds a public plugin mechanism. Tool use belongs at the chat orchestration layer, not the low-level token generator:

- `mlx_lm.generate` is just generation.
- `mlx_lm.chat` is closer, but the stock REPL does not execute tool calls.
- `mlx_lm.server` already accepts `tools` and parses tool-call output, so the cleanest path is a terminal client on top of the server.

# Getting Started

## Before You Run

Set any startup options you want with command-line arguments:

- `--model` (default: `mlx-community/GLM-4.7-Flash-8bit`)
- `--host`
- `--port`
- `--system-prompt` 
- `--max-tokens`
- `--temperature`
- `--top-p`
- `--max-tool-rounds`
- `--chat-template-kwargs` (for example: `{"enable_thinking": true}`)
- `--prompt` (for One-Shot Mode, see below)
- `--no-web` (disable tools and use the client as a plain terminal chat)
- `--always-web` (deprecated no-op, kept for backward compatibility)
- `--always-web-results` (deprecated no-op, kept for backward compatibility)
- `--always-web-open-results` (deprecated no-op, kept for backward compatibility)
- `--always-web-max-chars` (deprecated no-op, kept for backward compatibility)
- `--no-auto-server`
- `--server-start-timeout`
- `--server-log-file`
- `--server-extra-args` (passes arguments to the `mlx_lm server` process, such as `--trust-remote-code` or `--log-level DEBUG`)
- `--quiet-tools`

`--chat-template-kwargs` and `--server-extra-args` go to different layers. `--chat-template-kwargs` is parsed as JSON and passed into the chat template for the current request. `--server-extra-args` is shell-split and appended to the `mlx_lm server` process itself. In short: one affects prompt formatting for this client’s requests, the other affects server startup and defaults.

## Run in Interactive Chat Mode:

```zsh
mlx-webchat
```

## Run in one-shot mode: 

```zsh
mlx-webchat \
  --prompt "What is the latest mlx-lm release? Use web search if needed."
```

One-shot mode is best for single tasks, with results being closer to those which you get for `mlx_lm generate` with internet search use (i failed to patch it to mlx_lm generate directly). Interactive mode is better when you want conversation memory across turns with full and adequate follow-ups and context handled properly.

## REPL commands (use them straightforwardly in chat for >>messages)

- `/quit`
- `/reset`
- `/web on`
- `/web off`
- `/max-tokens N`
- `/multiline`
- `/file PATH`
- `/help`

When web tools are enabled, the client now forces model-led tool use by default. There is no separate `/alwaysweb` mode anymore. Older `--always-web*` flags are still accepted so older launch commands do not break, but they are retained only for compatibility.

To use a different port or model:

```zsh
mlx-webchat \
  --model mlx-community/GLM-4.7-Flash-8bit \
  --port 8090
```
## Notes

- By default the client auto-starts `python -m mlx_lm server` if it is not already running.
- Server logs are written to `~/.cache/mlx_webchat/server.log`.
- When web tools are enabled, the model is instructed to call `search_web` and `open_url` before answering.
- DuckDuckGo HTML search is best-effort and may need small maintenance updates if their markup changes.
