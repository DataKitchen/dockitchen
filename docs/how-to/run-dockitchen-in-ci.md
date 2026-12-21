# Run DocKitchen in CI

Three jobs fit in a GitHub workflow, and the DocKitchen action runs each one:

**Where this is done.** In the content repo's GitHub workflow. A team server can run the same `ci` job itself, on a
schedule; see [Publishing and CI](../server/publishing.md#ci-on-the-server).

| `mode` | What it runs | Needs a model |
| --- | --- | --- |
| `test` | `dockitchen test --all`: every template's test cases, the result table in the job summary | no |
| `publish` | `dockitchen publish --pending`: publish the requests waiting in the repo, commit them, push once | no |
| `ci` | `dockitchen ci --yes --pr`: regenerate the documents whose source files changed and open a pull request | yes |

Every `console` block on this page runs in the package's tests (`...` stands for a path or an id that differs on your
machine). None of them makes a model call.

## Where the action comes from

While the DocKitchen repo is private, a workflow checks it out into the workspace and uses that copy. The folder
must be ignored by git, or `dockitchen ci` will refuse the tree as dirty (an untracked folder counts). Add this line to
the workspace's `.gitignore`:

```text
.dockitchen-action/
```

In the workflow, check the workspace out, then DocKitchen's repo (with a token that can read it) into that folder, and
use it as a local action:

```yaml
- uses: actions/checkout@v4
- uses: actions/checkout@v4
  with:
    repository: DataKitchen/dockitchen
    ref: main
    path: .dockitchen-action
    token: ${{ secrets.DOCKITCHEN_READ_TOKEN }}
- uses: ./.dockitchen-action
  with:
    mode: test
```

Once the repo is public, the first two steps shrink to the checkout and one line, pinned to a release:

```yaml
- uses: actions/checkout@v4
- uses: DataKitchen/dockitchen@vX
  with:
    mode: test
```

(Replace `vX` with a release tag.) The examples below use the first form; swap the lines when you move to the second.
The action installs DocKitchen with `uv`.

The action's inputs:

| Input | Meaning | Default |
| --- | --- | --- |
| `mode` | `test`, `publish` or `ci` (required) | |
| `args` | extra arguments for the command, for example `--base main` | none |
| `git-name`, `git-email` | the identity for the commits the action makes (set repo-locally, never globally) | `DocKitchen`, `dockitchen@users.noreply.github.com` |
| `backend` | the model backend for `ci` (sets `WRITER_BACKEND`); empty keeps the workspace's | none |
| `trust` | `all` or `refuse`: sets `DOCKITCHEN_TRUST` for the commands the action runs | `all` |

Secrets reach DocKitchen only as environment variables on the step. The action passes `mode` and `args` through the
environment too, so a pull request's text can never become shell code. DocKitchen never prints a key.

## Approve the code a workspace runs

A workspace can run code: python steps, plugins, a `command` destination. On a computer, DocKitchen asks you first.
A CI job cannot answer, so it refuses unapproved code and exits 2 (a replay exits 1).

The action checks the repo's own code, so it sets `DOCKITCHEN_TRUST=all` for the DocKitchen commands it runs
(`test`, `publish`, `ci`). To opt out, set its `trust` input to `refuse`; the default is `all`. There is no terminal in CI, so any other value (`ask`)
behaves like `refuse`:

```yaml
- uses: ./.dockitchen-action
  with:
    mode: test
    trust: refuse
```

If you call `dockitchen` yourself in a workflow (`dockitchen check-replay`, say), set `DOCKITCHEN_TRUST=all` on that
step with `env:`. Do it only for a workspace whose pull requests you review: it lets every piece of code in the
checkout run. Run `dockitchen audit` to see what that is. See [SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md).

## Test the templates on every pull request

No secret is needed: the tests make no model call. The job writes the result table into the job summary and exits 1
when a case fails, which turns the check red. See [test a template](test-a-template.md).

```yaml
name: Template tests
on: pull_request
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/checkout@v4
        with:
          repository: DataKitchen/dockitchen
          path: .dockitchen-action
          token: ${{ secrets.DOCKITCHEN_READ_TOKEN }}
      - uses: ./.dockitchen-action
        with:
          mode: test
```

## Publish the waiting requests on a schedule

A publish request is a small file in the repo (`dockitchen publish-queue request <doc> <target>` writes one).
`dockitchen publish --pending` pulls, publishes each request, writes the result back into the request file, makes one
commit per request and pushes once. Run it by hand on a workspace to see what it does. A `--dry-run` first lists the
requests:

```console
$ dockitchen init site
created workspace .../site
added workspace 'site': .../site
$ cd site
$ mkdir -p templates/note personas/writers/house
$ printf 'Write short, plain sentences.\n' > personas/writers/house/SKILL.md
$ printf 'name: note\nlabel: Note\nversion: 1\nvoice: writers/house\ninputs:\n  - {key: title, label: Title, required: true}\nbrief: brief.md\n' > templates/note/template.yaml
$ printf '# {title}\n' > templates/note/brief.md
$ printf 'name: out\nlabel: Out\nruns: server-queue\nhow: file\nsettings:\n  path: out/{slug}.md\n' > destinations/out.yaml
$ printf '["<text>\\n# Release notes\\n\\nVersion 2 is out.\\n</text>"]\n' > answers.json
$ printf 'answers.json\n' >> .gitignore
$ dockitchen new notes --template note --input title="Release notes"
created ...
...
$ dockitchen add notes draft --body "Draft it."
.../recipe/steps/...-draft.md
$ WRITER_BACKEND=fake WRITER_FAKE_RESPONSES=answers.json dockitchen run notes "$(dockitchen status notes | head -n 1 | cut -d' ' -f1)" --no-review
...
1 model call
...
$ dockitchen publish-queue request notes out --set slug=release-notes --by ana
docs/notes/publish_requests/...-out.yaml
$ git add -A && git commit -qm 'Request: publish notes'
$ dockitchen publish --pending --dry-run
would publish notes -> out
$ dockitchen publish --pending --no-push
done notes -> out: out/release-notes.md
$ git log --format=%B -2
Publish notes step ..., requested by ana
...
Requested-by: ana
...
Request: publish notes
...
$ dockitchen publish --pending --no-push
```

The last command finds nothing to do and prints nothing. `--no-push` keeps the commit local and `--no-pull` skips the
pull. A checkout with no upstream (a detached `HEAD`, a branch that tracks nothing) stops with exit 2 before anything
is published, unless you pass `--no-push`. The exit code is 0 when every request was published or none was
waiting, 1 when a request failed (the others still run, and the failed one is committed as `failed`, so a daily job
does not fail forever on it), and 2 when the pull, a commit or the push failed.

**The push sends the whole branch.** `publish --pending` pushes the current branch's `HEAD`, so commits that were
already on the branch and not yet pushed go out with the publish commits. Run it on a branch where that is what you
want. A rejected push gets one `pull --rebase` and one more push, and never a force push. A rebase that would clash
with uncommitted changes is refused, and what was done stays local.

```yaml
name: Publish
on:
  schedule:
    - cron: "17 * * * *"
  workflow_dispatch:
permissions:
  contents: write
jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/checkout@v4
        with:
          repository: DataKitchen/dockitchen
          path: .dockitchen-action
          token: ${{ secrets.DOCKITCHEN_READ_TOKEN }}
      - uses: ./.dockitchen-action
        with:
          mode: publish
        env:
          WEBHOOK_SECRET: ${{ secrets.WEBHOOK_SECRET }}
```

The workflow's own `GITHUB_TOKEN` is enough to push; give the job `contents: write`. A destination that needs a key
(a `webhook` destination's `secret`, say) reads it from an environment variable of the name the destination file
gives: pass each one from a repository secret, as `WEBHOOK_SECRET` above. The job summary holds a table with each
request's file (relative to the workspace), document, target, status and path. The `schedule` trigger runs on the
default branch only, and a publish commit pushed with `GITHUB_TOKEN` starts no other workflow (your pages or ci
workflow): push with a personal access token or a GitHub App token if it should. The checkout must be on a branch that
tracks origin; a detached checkout stops with exit 2 before anything is published.

## Regenerate documents when their files change

A template input of `type: file` names a file in the workspace. The document's seed holds the file's text as it was
when the document was made. When the file changes, `dockitchen ci` makes the seed again from the document's own
template snapshot and the file as it is now, and replays the document's steps that went stale with the workspace's
model backend. See [`dockitchen ci`](../reference/commands.md#dockitchen-ci).

The job needs a model key, full git history (`fetch-depth: 0`, because `ci` compares the pushed commit with the one
before it) and rights to push a branch and open a pull request:

```yaml
name: Regenerate documents
on:
  push:
    branches: [main]
permissions:
  contents: write
  pull-requests: write
jobs:
  regenerate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: actions/checkout@v4
        with:
          repository: DataKitchen/dockitchen
          path: .dockitchen-action
          token: ${{ secrets.DOCKITCHEN_READ_TOKEN }}
      - run: npm install -g @anthropic-ai/claude-code
      - uses: ./.dockitchen-action
        with:
          mode: ci
          backend: claude-cli
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
          GH_TOKEN: ${{ github.token }}
```

- The action installs DocKitchen with no model packages. Pick a backend that is on the runner: here the `claude`
  command, installed by the step before the action, reads `ANTHROPIC_API_KEY`. `dockitchen connect model` lists the
  backends and what each one needs.
- The action takes the push event's earlier commit as `--since`, falls back to `HEAD~1` for a first push, and stops
  with a message when the commit is not in the checkout (a shallow clone, or a force-push that replaced it).
- `ci` mode runs on `push`, `schedule` and `workflow_dispatch` only. On any other event, `pull_request` included, it
  stops with exit 2: a pull request's checkout is its merge commit, and a ci pull request cut from it would carry the
  first pull request's unreviewed changes.
- A `schedule` trigger runs on the default branch only.
- Commits pushed and pull requests opened with `GITHUB_TOKEN` start no other workflow: the ci pull request gets no
  `test` check, and a publish commit does not start your pages or ci workflow. Use a personal access token or a
  GitHub App token for the push if you need them to.
- The pull request opens from a branch `dockitchen-ci/<date>-<time>`. `ci` never pushes the branch you ran it on. For
  `GITHUB_TOKEN` to open a pull request, turn on "Allow GitHub Actions to create and approve pull requests" in the
  repository's Actions settings.
- `ci` refuses a working tree with uncommitted or untracked files and returns to the branch it started on on every
  exit, so keep the `.dockitchen-action/` line in `.gitignore`. When the push fails, the regenerated commits stay on
  the local `dockitchen-ci/...` branch, and `ci` prints its name.
- On a detached `HEAD` (a `workflow_dispatch` on a tag or sha), give `--base` in `args`, the branch the pull request
  goes to.

Keep the model key out of every workflow that does not need it, and set it as a repository secret, never in the file.
