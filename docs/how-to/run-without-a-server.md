# Running without a server (advanced)

Most people use DocKitchen through a team's server: the [web app](use-the-app.md) and
[Claude Code](use-it-from-ai-tools.md). This page is for the other way: the `dockitchen` command on your own
computer, in a clone of a workspace. Use it to try DocKitchen alone, to author templates and plugins, and in CI.

A workspace whose `team_documents:` names a document refuses a local step on it (exit 2): on such a workspace, change
those documents through the server. The pages that work this way are [Set up and share a workspace](workspaces.md),
[Make many documents](make-many-documents.md), [Test a template](test-a-template.md),
[Connect a model](connect-a-model.md) and [Run DocKitchen in CI](run-dockitchen-in-ci.md).

Every `console` block on this page runs in the package's tests, so the commands and the lines they print are the real
ones (`...` stands for a path, a time or an id that differs on your machine). None of them makes a model call.

## Install the command

```
uv tool install git+https://github.com/DataKitchen/dockitchen@v0.7.4
```

The same release is on PyPI, so `uv tool install dockitchen` works too. Check it with `dockitchen --version`. To
move to another release later: `uv tool install --force git+https://github.com/DataKitchen/dockitchen@v<version>`.

## The app on your own computer

The same web app runs for one person with `dockitchen serve --single-user`. Write a config file for your workspace
(any name; `~/.config/dockitchen/serve/default.yaml` is the one the first run writes for the example):

```yaml
instance: default
workspace: ~/my-workspace
single_user: true
port: 8765
```

and start the server with it:

```text
$ dockitchen serve --config ~/.config/dockitchen/serve/default.yaml --single-user
Owner email: you@example.com
...
ready default 8765
```

The first start asks for the owner account: your email, your name and a password, typed twice. Then open
`http://127.0.0.1:8765` and sign in with that email and password.

- It listens on this computer only (127.0.0.1). Nobody else can open it.
- When the workspace has a `site/` folder, the server builds it and serves a preview at `/preview/`, behind the same
  sign-in; the Documents page links to it.
- Press Ctrl-C to stop it. A job that is running is not stopped: it runs in its own process and goes on. Its result
  shows in Jobs the next time you start the app.
- To keep it running in the background, run `dockitchen serve service install --config <file>` once. It prints the
  commands that start the service.

While the app runs on a workspace, the commands that make a step print one more line, `open: <link>`, and their
`--json` output has a `url`. `dockitchen app`, which earlier versions used, is retired.

Code a workspace runs asks first, on your computer: `dockitchen audit` lists it without running it,
`dockitchen trust list --pending` shows what is waiting, and `dockitchen trust approve <path>` (or
`dockitchen trust approve --pending`) approves it. `dockitchen doctor` checks git, the version the workspace needs
and the settings.

Two workspaces are two instances: give each config its own `instance` name and `port`, and start each with its own
file. Each has its own state folder (`~/.dockitchen/<instance>`), owner account, sessions and jobs.

## Start from the example

The example workspace has three finished documents with recorded runs, so you can look at a whole document before
you make one.

1. `dockitchen clone example-site` clones it into `~/example-site` and names it. If git cannot clone it, start your
   own with `dockitchen init <folder>`.
2. `cd ~/example-site && dockitchen doctor`.
3. `dockitchen status <doc>` on each document shows its steps and what is current.
4. The example has a check script of its own, and code asks before it runs. Read it and approve it with
   `dockitchen trust approve org/dockitchen-labs/skills/writing-editor/check.py`. Then `dockitchen check-replay`
   replays the recorded runs with no model and tells you whether they still match.
5. Start the app and look at the three documents there: see
   [On your own computer](start-from-the-example.md#on-your-own-computer).
6. `git log` shows every step as a commit: that is the history of the work.

Running `dockitchen` with no workspace yet offers the same clone, writes the config above for it, and starts
`dockitchen serve --config <it> --single-user` on it.

## Agents and `--json`

An agent that can run commands needs nothing else. Put `--json` on a command and stdout is one JSON object. On
failure it is `{"error": "...", "code": 2}` and the command exits 2. Read [`--json` output](../reference/json-output.md)
for each command's keys.

```console
$ dockitchen init notes
created workspace .../notes
added workspace 'notes': .../notes
$ cd notes
$ dockitchen docs --json
{"code": 0, "lines": ["no documents yet: dockitchen new <doc> --template <name>"], "warnings": [], "documents": []}
```

A command that makes a step ends with one line, `step <id>: <folder>`. The agent reads the step's files in that
folder.

`dockitchen init` writes two files for agents into a new workspace: `AGENTS.md`, a short guide most coding agents
read on their own, and `.agents/skills/dockitchen/SKILL.md`, the skill (the same text as the plugin's; it drives the
MCP tools). For a workspace made before they existed, run `dockitchen init --agent-files` in it. It writes the two
files when they are missing, never overwrites one, and does not commit; it prints the `git add` line.

```console
$ dockitchen init --agent-files
...AGENTS.md exists; left as it is
....agents/skills/dockitchen/SKILL.md exists; left as it is
```

DocKitchen never reads `AGENTS.md` into a prompt. The step commands themselves are in the
[commands reference](../reference/commands.md).

## Comment and claim from the command line

The same comments and claims the web app and the MCP tools make, as files in git. Bob asks Ana a question, Ana claims
the document, Bob's command warns him, and Ana lets the claim go and resolves the question. `DOCKITCHEN_USER` names
the person for one command; without it, DocKitchen uses the first word of your git name. The model is the fake one.

```console
$ cd ..
$ dockitchen init site
created workspace .../site
added workspace 'site': .../site
$ cd site
$ mkdir -p templates/howto personas/writers/house
$ printf 'Write short, plain sentences.\n' > personas/writers/house/SKILL.md
$ printf 'name: howto\nlabel: How-to\nversion: 1\nvoice: writers/house\ninputs:\n' > templates/howto/template.yaml
$ printf '  - {key: title, label: Title, required: true}\n' >> templates/howto/template.yaml
$ printf '  - {key: tool, label: Tool}\n' >> templates/howto/template.yaml
$ printf 'brief: brief.md\n' >> templates/howto/template.yaml
$ printf '# {title}\n\nA how-to for {tool} users.\n' > templates/howto/brief.md
$ printf '["<text>\\n# Install git\\n\\n<!-- p:p1 -->\\n' > answers.json
$ printf 'Install git from your package manager.\\n</text>"]\n' >> answers.json
$ printf 'answers.json\n' >> .gitignore
$ dockitchen new install --template howto --input title="Install git" --input tool=git
created ...
...
step seed: docs/install/recipe
$ dockitchen add install draft --body "Draft it."
.../recipe/steps/...-draft.md
step ...: docs/install/build/...
$ git add -A && git commit -qm 'Add the install document'
```

`comment add` writes one file, `docs/install/comments/<id>.yaml`, and commits it. `--request` with `--assign` asks
someone to act; `--target p1` or `--quote "..."` ties it to a paragraph or to words; `--due 2026-12-20` sets a date.

```console
$ DOCKITCHEN_USER=bob dockitchen comment add install --body "Which systems does this cover?" --request --assign ana
comment ... on install (seed)
committed ...
$ dockitchen comment list
c...-bob  install  seed  request  open  bob: Which systems does this cover?
```

A claim is one file, `.claims/install.yaml`, committed at once. It lasts 24 hours unless `--hours` says otherwise;
`--force` takes over someone else's.

```console
$ DOCKITCHEN_USER=ana dockitchen claim install --note "rewriting the intro"
claimed install until ...
committed ...
$ dockitchen claims
install  ana  since ...  until ...  rewriting the intro
```

A command that makes steps on a claimed document warns and goes on:

```console
$ DOCKITCHEN_USER=bob WRITER_BACKEND=fake WRITER_FAKE_RESPONSES=answers.json \
>   dockitchen run install "$(dockitchen status install | head -n 1 | cut -d' ' -f1)" --no-review
warning: install is claimed by ana until ...: rewriting the intro
...
1 model call
...
```

`--respect-claims` before the command (or `DOCKITCHEN_RESPECT_CLAIMS=1`) makes it stop with exit 2 before it writes
anything:

```console
$ DOCKITCHEN_USER=bob dockitchen --respect-claims \
>   run install "$(dockitchen status install | head -n 1 | cut -d' ' -f1)" --no-review
error: install is claimed by ana until ...: rewriting the intro; see dockitchen claims
[exit 2]
```

Ana removes her claim and resolves the question, each with a commit of its own file:

```console
$ DOCKITCHEN_USER=ana dockitchen unclaim install
unclaimed install
committed ...
$ DOCKITCHEN_USER=ana dockitchen comment resolve install "$(dockitchen comment list | cut -d' ' -f1)" \
>   --note "Linux and macOS"
comment ... on install (seed)
committed ...
$ dockitchen comment list
no open comments
```

Under `git.sync: auto` the commands pull before they write and push after; under `manual` they commit and you push
and pull yourself.
