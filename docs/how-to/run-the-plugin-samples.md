# Run the plugin samples

DocKitchen has several kinds of plugin: model backends, destinations, step plugins, image makers and notification
rules. The plugin samples run one working sample of each kind, end to end, with no new accounts. Maintainers run them
before each release; a plugin author can run them to see each kind working.

**The rule:** every sample runs DocKitchen's own code, the same `dockitchen` commands a person runs. Only the last hop
to an outside service points at something on your computer, which the samples command starts in a temp folder and
stops at the end.

## Run them

From a clone of the repository:

```sh
uv run --extra litellm python scripts/samples.py
```

Each sample prints one line, `PASS`, `FAIL` or `SKIP`, then a count. The command exits 1 when a sample failed. It
takes about 20 seconds on the fake model. Without `--extra litellm` the litellm sample is skipped; `--strict` makes a
skip fail the run (CI uses it).

`--model` picks the model behind the drafts and the sample step:

| `--model` | Model | Needs |
| --- | --- | --- |
| `fake` (default) | canned answers, no network | nothing |
| `claude-cli` | Claude Code | Claude Code installed and signed in |
| `anthropic` | the Anthropic API | `ANTHROPIC_API_KEY` in the environment or the keychain, and `--extra anthropic` |
| `all` | all three, one after the other | the above |

```sh
uv run --extra litellm --extra anthropic python scripts/samples.py --model all
```

A real model makes two small calls per option (the draft and the sample step). Run real models on your own machine
only, never in CI. No key is printed or written anywhere.

`--keep` keeps the temp folder and prints where it is, so you can look at what each sample wrote.

## What runs

The samples workspace is `samples/` in the repository. The command copies it into a temp folder and runs it there;
the original is never written.

| Kind | Sample | Stands in for |
| --- | --- | --- |
| Model backend | `fake`, `claude-cli`, `anthropic` (with `--model`) | the real model path |
| Model backend | `litellm`, sent to a local OpenAI-compatible stand-in, with a made-up key | OpenAI, Gemini and every other litellm provider |
| Model backend | `codex-cli`, with a fake `codex` program on `PATH` | the Codex CLI |
| Step plugin | `sample-step`, loaded from the workspace's `plugins:` manifest; it makes one model call through the engine | outside step plugins |
| Image maker | `sample-image-maker`, which draws a grey placeholder PNG | Gemini and other image services |
| Destination | `file` (Markdown), `file` as HTML (the Markdown to HTML converter), a LinkedIn preview (the Publish box's preview of a `preview: linkedin` destination), `local-site` | already need no account |
| Destination | `website`, through the publish queue (`dockitchen publish --pending`), which commits the page and pushes to a bare git repo in the temp folder | GitHub Pages and other site repos |
| Destination | `webhook`, posting to a local receiver that saves what it gets | Slack, Zapier, any webhook service |
| Destination | `command`, running `samples/scripts/save_to_folder.py`, which writes the document to a folder | custom publish scripts |
| Destination | `wordpress` (built in), sent to a local stand-in that answers from DocKitchen's recorded WordPress tapes (`tests/tapes/wordpress`) with their made-up application password; it makes a draft, uploads the picture, and keeps the post in `published.json` | a WordPress site |
| Destination | `ghost`, the `dockitchen-ghost` plugin: pip-installed from `plugins/dockitchen-ghost` into a folder in the temp dir (never your environment), listed by `dockitchen plugins`, then sent to a stand-in that answers from the plugin's own tapes with a made-up Admin API key. Installing builds the package with hatchling, which needs the network the first time; when it can't be installed the sample is skipped and says why | a Ghost site |
| Notification | a `slack` and a `webhook` rule in the workspace file, sent to the local receiver on every publish; the check fails if a message holds the receiver's address or its made-up token | Slack channels and webhooks |
| Notification | a server's alert rules (`job_failed`, Slack and webhook) through the code the server sends them with; no server runs | admin alerts |

The temp folder holds its own user config, cache and code approvals. The samples command approves the workspace's
step plugins and command destination with `dockitchen trust approve` in that folder only. Nothing in `samples/`
approves code, so a copy of it trusts nothing. Publishes run as the person who started the command
(`DOCKITCHEN_PERSON_ASKED`), so they go live on the local destinations.

## The demo blog

`--demo-blog PATH` copies a real workspace into the temp folder, gives the copy a fresh git of its own with no
remotes, and publishes one of its documents to a local site there. Use it to check a release on your own content:

```sh
uv run python scripts/samples.py --no-samples --demo-blog ~/my-workspace
```

- It reads the workspace at `PATH` and never writes it. At the end it checks that the workspace's `HEAD`, refs,
  remotes and `git status` are as they were.
- It copies the files, never the workspace's `.git` (a worktree's or submodule's `.git` points at the real repo)
  and never a symlink as it is: a linked folder such as `docs/` is copied as the files it holds, so nothing is written
  through it.
- The copy has no remote, git sync is off, its notification rules are off, and none of its own code runs
  (`DOCKITCHEN_TRUST=refuse`).
- `--doc NAME` picks the document; by default it is the first one that publishes.
- A workspace built on a server keeps its runs there (`build/` is not committed), so its documents cannot publish
  from a copy. The demo then makes a new document in the copy from the document's current text and pictures, drafts it
  on the fake model, and publishes that; its line says "replayed".

The script only takes a path: keep your own content out of the DocKitchen repository.

## Add a sample

Each new destination (Ghost, WordPress, Confluence, HubSpot, Notion and the rest) adds its sample here as part of its
own work: a destination file in `samples/destinations/`, a local fake of the service's API in `scripts/samples.py`
(like the webhook receiver), and one `run_sample` line. A sample proves that DocKitchen's side works; it does not prove
that the real service still accepts the calls, which needs a real account.

Not covered here: Google sign-in (an account by nature) and Windows (the command destination's sample runs `sh`).
