# Models and budgets

A server runs every job on one backend, with one set of models, chosen in its configuration. People do not bring their
own keys: the server holds the credential, counts the calls, and stops at the budgets.

## Pick a backend

| `models.backend` | Bills | Credential (in the env file) | Needs on the host |
| --- | --- | --- | --- |
| `claude-cli` (the default) | a Claude subscription | `CLAUDE_CODE_OAUTH_TOKEN` | Claude Code 2.1.0 or newer on the service account's `PATH` |
| `codex-cli` | a ChatGPT subscription | `CODEX_HOME` (the Codex CLI's signed-in folder) | the Codex CLI on `PATH` |
| `anthropic` | Anthropic API dollars | `ANTHROPIC_API_KEY` | the `anthropic` extra |
| `litellm` | the provider's API dollars | the provider's key: `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `VERTEXAI_PROJECT` / `AWS_REGION_NAME` | the `litellm` extra |

A plugin backend, or any other name, is refused at start: the server can count only these four.

Install the extra with the package, for example
`uv tool install "dockitchen[anthropic] @ git+https://github.com/DataKitchen/dockitchen@v0.5.2"`.

## Put the credential in the env file

The credential goes in `/etc/dockitchen/<instance>.env`, never in the configuration. For a Claude subscription, make a
long-lived token on any computer signed in to the subscription with `claude setup-token`, and paste it:

```sh
# /etc/dockitchen/team.env
CLAUDE_CODE_OAUTH_TOKEN=<the token>
```

For the Anthropic API, `ANTHROPIC_API_KEY=<the key>` instead.

A job's worker gets only the credential its backend needs, under that name, and none of the server's other variables.
To keep the value under another variable name, name it in `models.secret`; the server passes its value under the
backend's own name:

```yaml
models:
  backend: claude-cli
  secret: TEAM_CLAUDE_TOKEN        # the NAME of a variable in the env file, never the token
```

`models.secret` must be a variable name. A value that looks like a token (`sk-...`, `ghp_...` and so on) is refused at
start, because the configuration ends up in backups and repos.

A subscription token runs out. Record when it was made, and the server warns your channels 30 days before the end (see
[Notifications](notifications.md)):

```yaml
models:
  backend: claude-cli
  subscription: {owner: ana@example.com, plan: Max, made: 2026-12-19}   # or expires: YYYY-MM-DD
```

A `claude setup-token` token lasts a year, so without `expires` the end is `made` plus 365 days. To replace it, put the
new token in the env file, update `made`, and restart.

## Pick the models

Without model names, each role uses the engine's built-in model. To choose:

```yaml
models:
  backend: anthropic
  default: claude-sonnet-5-5          # every role without its own
  roles:
    meta-review: claude-opus-5-5       # roles: writer, reviewer, meta-review, design, template
  steps:
    section-summaries: claude-haiku-5-5   # a template step by name
```

### Defaults per provider

When you pick a provider on the first-run screen, DocKitchen sets these models. The writer and design roles get the
general model; reviewer, meta-review and template get the small one. You can change any of them later.

| Provider | Backend | Key | Writer, design | Reviewer, meta-review, template |
| --- | --- | --- | --- | --- |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` | `claude-haiku-5-5` |
| OpenAI | `litellm` | `OPENAI_API_KEY` | `openai/gpt-6.2-sol` | `openai/gpt-6-luna` |
| Gemini | `litellm` | `GEMINI_API_KEY` | `gemini/gemini-4-neon` | `gemini/gemini-3.5-flash-lite` |
| Claude Code | `claude-cli` | none (your Claude sign-in) | `claude-sonnet-5-5` | `claude-haiku-5-5` |

The table lives in `src/dockitchen/providers.py`. Model names and prices were checked on the providers' own pages on
2026-12-20.

A model may carry its backend as a prefix (`anthropic:claude-opus-5-5`). All the names must agree on one backend, or
the server refuses to start.

An admin can change the **Writer model** and the **Judge model** on the Settings page while the server runs. The choice
is kept in `<state folder>/models.json`, over the file's `roles`, and goes through the same checks. Changing the
backend is a configuration edit and a restart.

## Budgets and limits

```yaml
budgets:
  daily_calls: 200          # model calls per person per UTC day, on every backend
  api_monthly_usd: 500      # API spend per UTC month for the whole server (anthropic and litellm only)
caps:
  server: 4                 # jobs running at once
  subscription: 2           # of those, on claude-cli or codex-cli
  api: 4                    # of those, on anthropic or litellm
```

A job asks for its model calls when it is started. A person past `daily_calls` is told, in the web app and in the MCP
answer, that the budget is reached and when it resets (midnight UTC). Past `api_monthly_usd`, new API jobs are refused
until the next month. A job past the caps waits in the queue. A subscription's own usage limit pauses the queue for
that backend until the limit resets (or for `pause_retry_s`, default 900 seconds, when the backend does not say).

## Prices

The API backends count dollars from a price table in the package, `src/dockitchen/backends/prices.py`: one line per
model, in USD per million tokens (input, output, cache read):

```python
PRICES = {
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    ...
}
```

The table also prices the OpenAI and Gemini defaults above, under the names litellm uses (`openai/gpt-6.2-sol`).
litellm's `anthropic/<model>` is priced as `<model>`. On an API backend, the server refuses to start when the
configuration names a model with no price line, and a job refuses a model with none before it calls, so no call
escapes the monthly budget. A model that is not in the table needs a line added there and a new release. The
subscription backends bill no dollars and need no price.
