# Comment on a document and claim it

Two people (or a person and an agent) can work on one workspace. Comments say what needs doing. A claim says who is
doing it now. Both are small files in git, so they travel with `git pull` and `git push`.

This page walks through one round: Bob asks Ana a question about a document, Ana claims the document, Bob's command
warns him, and Ana lets the claim go and resolves the question. Every `console` block runs in the package's tests, so
the commands and the lines they print are the real ones (`...` stands for a path, a time or an id that differs on your
machine). The model is the fake one: no model call is made.

## A workspace with one document

`DOCKITCHEN_USER` names the person for one command. Without it, DocKitchen uses the first word of your git name.

```console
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

Each command that makes a step ends with the line `step <id>: <folder>`. An agent reads the step's files there.

## Ask a question

`comment add` writes one file, `docs/install/comments/<id>.yaml`, and commits it. A comment with `--request` and
`--assign` is a request: someone is asked to act. `--target p1` or `--quote "..."` ties a comment to a paragraph or to
words; `--due 2026-12-20` sets a date.

```console
$ DOCKITCHEN_USER=bob dockitchen comment add install --body "Which systems does this cover?" --request --assign ana
comment ... on install (seed)
committed ...
$ dockitchen comment list
c...-bob  install  seed  request  open  bob: Which systems does this cover?
```

`comment list` shows the open comments. `--all` adds the resolved ones; `--assigned-to ana` and `--requests` narrow
the list. `comment reply <doc> <id> --body "..."` answers in the thread.

## Claim the document

Ana says she is working on it. A claim is one file, `.claims/install.yaml`, committed at once. It lasts 24 hours
unless `--hours` says otherwise. `claim` on a document someone else holds is refused; `--force` takes it over.

```console
$ DOCKITCHEN_USER=ana dockitchen claim install --note "rewriting the intro"
claimed install until ...
committed ...
$ dockitchen claims
install  ana  since ...  until ...  rewriting the intro
```

## Bob runs a step anyway

A claim is a sign, not a lock. A command that makes steps on a claimed document warns and goes on:

```console
$ DOCKITCHEN_USER=bob WRITER_BACKEND=fake WRITER_FAKE_RESPONSES=answers.json \
>   dockitchen run install "$(dockitchen status install | head -n 1 | cut -d' ' -f1)" --no-review
warning: install is claimed by ana until ...: rewriting the intro
...
1 model call
...
```

An agent should not go on. Put `--respect-claims` before the command (or set `DOCKITCHEN_RESPECT_CLAIMS=1`, which
child processes inherit) and the command stops with exit 2 before it writes anything:

```console
$ DOCKITCHEN_USER=bob dockitchen --respect-claims \
>   run install "$(dockitchen status install | head -n 1 | cut -d' ' -f1)" --no-review
error: install is claimed by ana until ...: rewriting the intro; see dockitchen claims
[exit 2]
```

## Let go and resolve

Ana finishes. She removes her claim and resolves the question, each with a commit of its own file:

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

`dockitchen docs` shows `claimed by <who>` beside a document that has a live claim. A claim that runs out (24 hours)
stops counting, so a forgotten one never blocks anyone.

## Two clones

Comments and claims are files, so two people use them through git. Under `git.sync: auto` the commands pull before
they write and push after, so each person sees the other's comments and claims at once. Under `manual` the commands
commit and you push and pull yourself. A comment or a claim is always committed, in both modes: the record of who
said what is the point.

## Tell a channel

Add `notify:` to the workspace file to send a message when a request is made for someone, when someone is mentioned
with `@name`, and when a document is published (or fails to):

```yaml
notify:
  - on: [request, mention, publish_failed]
    kind: slack          # a Slack incoming webhook
    secret: SLACK_HOOK   # the name of the key that holds the webhook URL
```

The URL is in the key named by `secret` (an environment variable or the keychain), never in the workspace file.
A failed send is a warning and changes no exit code. See [`notify`](../reference/workspace-file.md#notify) for every
field and [Tell a channel about requests and publishes](workspaces.md#tell-a-channel-about-requests-and-publishes) for
the payload.

## From an agent

An agent does the same through `--json` or the MCP tools `comment_add`, `comment_list`, `comment_reply`,
`comment_resolve`, `claim`, `unclaim` and `claims` ([MCP tools](../reference/mcp-tools.md)). Before it changes a
document it should run `claims`, and it should set `--respect-claims` or call `claim` itself.
