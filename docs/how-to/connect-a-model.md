# Connect a model

DocKitchen makes every model call through a backend. This page shows which backends there are, how to connect one,
where keys live, and how to pick a model for each kind of call.

This page is for the `dockitchen` command on your own computer (see
[Running without a server](run-without-a-server.md)). On a team server, the admin sets one backend and its key for
everyone; see [Models and budgets](../server/models.md).

## The backends

| Backend | What it runs | Needs |
| --- | --- | --- |
| `claude-cli` | `claude -p`, using your Claude Code login (the default) | Claude Code 2.1.0 or newer on `PATH` |
| `anthropic` | the Anthropic API | the `anthropic` extra (below) and `ANTHROPIC_API_KEY` |
| `litellm` | any provider LiteLLM supports | the `litellm` extra (below) and that provider's key |
| `codex-cli` | `codex exec` | the Codex CLI on `PATH` |
| `fake` | canned answers, for tests | `WRITER_FAKE_RESPONSES` |

An extra is installed with the command, from the repo (the package is not on PyPI yet; run `gh auth
setup-git` first while the repo is private), naming the extras you want:

```
uv tool install "dockitchen[anthropic,keyring] @ git+https://github.com/DataKitchen/dockitchen@v0.5.1"
```

`dockitchen connect model` lists every backend and whether it is ready, with no network call. `dockitchen doctor`
prints the same lines in its `backends` block.

```text
claude-cli ok (2.1.346)
anthropic skipped: install dockitchen[anthropic]
litellm skipped: install dockitchen[litellm]
codex-cli skipped: codex not on PATH
fake ok (test backend)
```

`skipped` means the backend is not set up here; nothing is wrong. A missing `claude` is skipped too
(`claude-cli skipped: claude not on PATH; ...`), so `doctor` passes on a machine with no Claude Code. `failed` means
it is set up and broken, with the reason. Only a failed `claude-cli` (too old or broken) that the writer role uses
makes `doctor` exit 1.

## Store a key

```text
dockitchen connect model anthropic --key
```

It asks for the key (the input is hidden) and stores it in the OS keychain under the service `dockitchen` and the
variable's name. The keychain needs the `keyring` extra. For `litellm`, `--key-name` picks the
variable: `OPENAI_API_KEY` (the default), `GEMINI_API_KEY` or `OPENROUTER_API_KEY`.

Keys never go in a workspace, a template or a document. DocKitchen looks a key up in the environment first, then in
the keychain, so a variable you export always wins. For `litellm`, DocKitchen passes the key the model's provider needs
with that one call (`api_key=`; `api_base=` from `OLLAMA_API_BASE` for `ollama/...`). A model with no provider prefix
(`gpt-5` rather than `openai/gpt-5`) gets no key from DocKitchen: LiteLLM uses its own lookup. It never writes a keychain key
into the environment, so no program DocKitchen starts inherits one: not `claude -p` (which would switch from your
subscription login to API billing), not `codex exec`, not a step. A step plugin never sees a backend key: a manifest
that declares one in `secrets:` is refused.

## Test a backend

```text
dockitchen connect model anthropic --test
```

This makes one real call and costs a few tokens: `max_tokens` 1 for `anthropic` and `litellm`, a one-word prompt for
the CLIs. It prints the reply and the token counts (and the cost, when the backend knows it). Without `--model` it
uses the writer model if that runs on this backend, else a small one; `litellm` and `codex-cli` need `--model`.
`codex-cli` reports no token counts and no cost.

## Pick a model

A model string is `provider:model`, where the provider is a backend name: `anthropic:claude-sonnet-5-5`,
`litellm:<provider>/<model>`. A bare id (`claude-sonnet-5-5`) goes to the default backend, `claude-cli` unless your
user config says otherwise. The environment variable `WRITER_BACKEND` overrides everything, the prefix too.

Each call has a role: `writer`, `reviewer`, `meta-review`, `design` (a reviewer that looks at images) or `template`.
Set a model per role in the user config, `~/.config/dockitchen/config.yaml`, which holds no secrets:

```yaml
backend: claude-cli
models:
  writer: anthropic:claude-sonnet-5-5
  reviewer: claude-haiku-5-5
```

A workspace or org pack can set the same under `defaults: {models: {<role>: <model>}}`. For one call the order is: the
step's or reviewer's own `model:`, then your user config, then the workspace's defaults, then the built-in.

Two things the order does not cover:

- A document remembers the models it was made with (`default_model`, `judge_model` in `state.yaml`), so recorded
  documents replay the same way. A review step writes no `model:` unless one is given, so your `models.reviewer` (or `models.design` for a reviewer that looks at images) reaches it when it
  runs. Review steps that review rounds, loops and branches make record the document's default model, so the role
  setting does not reach them.
- Score and judge steps use the step's own `model:`, then the document's `judge_model`. Role settings do not change
  them.

## What each backend reports

`anthropic` reports tokens and a cost for the models whose prices it knows (`claude-sonnet-5-5`, `claude-opus-5-5`,
`claude-haiku-5-5`, `claude-fable-5-2`); an unknown model reports tokens with cost unknown. `claude-cli` reports tokens
and `litellm` reports tokens and the cost LiteLLM computes. `codex-cli` reports neither; its command-line flags are
checked against the Codex CLI by hand before a release.

## When a call fails

A step on a backend that is not ready stops with a message that names `dockitchen connect model`, not a traceback.
Run it, fix the line that says `skipped` or `failed`, and run the step again.

To use a different backend, write a plugin: see [the plugin API](../reference/plugin-api.md#backend).
