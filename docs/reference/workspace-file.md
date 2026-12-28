# The workspace file: `dockitchen.workspace.yaml`

A workspace is a folder holding `dockitchen.workspace.yaml`. DocKitchen finds it at `$DOCKITCHEN_WORKSPACE`, else in
the current folder or the nearest folder above it. Every path in the file is relative to the folder that holds it. An
empty file is a valid workspace: each key below has a neutral default, or the feature it drives is off.

`dockitchen workspace` prints the settings the current command sees; `dockitchen workspace --json` prints them as
JSON, with the package `version` and a `requires` check (see [`requires`](#requires)).

Keys this version does not read are kept, unused, so a newer workspace file still loads.

## Folders

### `docs`

The documents, one folder per document. Default: `docs`.

### `state`

Built files: `flow_canvases.json`, `library.json` and `library/`. Default: `.dockitchen`.

### `templates`

The templates folder. Default: `templates` at the workspace root.

The template schema ships inside the package. A workspace needs no `templates/schema.json`, and `init` writes none, so
an upgrade brings the new schema. A `schema.json` in the workspace's (or the org pack's) templates folder is used
instead of the packaged one.

### `personas`

The personas folder (`writers/`, `reviewers/`, `judges/`, ...). Default: `personas` at the workspace root.

### `destinations`

The publish destinations folder. Default: `destinations` at the workspace root.

A destination file (`<destinations>/<name>.yaml`) also reads these keys, besides `label`, `how` and `settings`:

- `runs`: who publishes to it. `server-queue` (the publish server, from a request), `local` (this computer, by
  `dockitchen publish --to` or the app's Publish box). A program is `how: command`; `runs: claude-session` was retired
  and a destination naming it does not load.
- `preview`: `linkedin` shows the Publish box a LinkedIn preview of the text, cut with "…see more" at 210
  characters. Default: no preview.
- `website`: `true` makes a `how: command` destination's publish lock the document against deletes as a website
  publish does. Default `false`. See [Command destinations](../server/publishing.md#command-destinations).

When `$WRITER_DOCS` is set (a test sandbox), `$WRITER_DOCS/templates`, `$WRITER_DOCS/personas` and
`$WRITER_DOCS/destinations` win over these three keys. Production never sets it.

### `actions`

`run: actions/x.py` steps resolve under `<actions>/actions/`. Default: the package's own `actions/`.

### `site_repo`

The website repo the website publishers write into. No default: a website publish without it, and without
`--set site_repo=<path>`, stops and says so. On a server, the server configuration's `publish.site_repo` replaces it
(see [Publishing](../server/publishing.md#publish-to-the-website-from-the-server)).

### `procedures`

A map from a procedure's name to its file, for example
`{canvas: docs/flow-canvas.md, library: docs/library.md, geo: docs/geo-step.md}`. Default: none.

- `canvas`: every request a flow canvas button sends ends with "Follow <canvas> "<section>"."
- `library`: the Library hook and `delete` name it when the Library must be republished.
- `geo`: `check-shape` names it in the GEO step command it suggests.

Without a name, the text names no file.

### `agent_rules`

A file of workspace rules for the agent. Default: none.

### `instructions`

An HTML fragment the Instructions panel shows as an extra tab. Default: none.

## Template plugins

### `plugin_deps`

A list of files hashed into a template plugin's `deps` input, so a change to one of them reruns the plugin. Default:
none.

### `plugin_pythonpath`

A list of folders put on `PYTHONPATH` for template plugins that run in another venv. Default: none.

### `venvs`

A map from a name to a Python interpreter, for a template plugin's `venv:`. Default: none.

## Version

### `requires`

The dockitchen version this workspace needs, as `dockitchen>=X.Y.Z` or `dockitchen==X.Y.Z` (the `dockitchen` prefix
may be left out). No other form is accepted; `~=`, ranges and two-part versions are refused. Default: none (any
version).

When the installed package does not satisfy it, every command except `workspace`, `--version`, `--help`, `init`,
`clone`, `connect` and `hook` prints one line and exits 2:

```
this workspace requires dockitchen>=0.0.7; installed 0.0.6. Upgrade: <upgrade_hint>
```

`dockitchen workspace --json` still runs and reports `"requires": {"spec": ..., "ok": false, "message": ...}`.
Versions before 0.0.6 do not read this key. A workspace with no `templates/schema.json` of its own needs 0.0.9 or later, the first version that
ships the schema in the package: set `requires: dockitchen>=0.0.9`.
A workspace that uses `plugins:`, a step `plugin:`, `models:` roles, `publisher_kinds`, `voice_references` or
`site_hero_script` needs 0.0.10 or later: set `requires: dockitchen>=0.0.10`.
A workspace that uses `type: file` template inputs, template test cases (`templates/<t>/tests/`), a destination with
`runs: server-queue` processed by `publish --pending`, or the GitHub Action needs 0.0.11 or later: set
`requires: dockitchen>=0.0.11`.
A workspace that uses comments (`dockitchen comment`), claims, `notify:` or `git: {sync: auto}` for step commands
needs 0.1.0 or later: set `requires: dockitchen>=0.1.0`. On 0.0.11 `notify:` is kept as an unknown key and does
nothing, and step commands do not commit themselves.

### `upgrade_hint`

The text after `Upgrade:` in the message above, for example `see dockitchen/README.md "Upgrading dockitchen"`.
Default: none (the message ends after the installed version).

## Defaults and labels

### `defaults`

Workspace defaults for the engine, as a map. Default: `{}`.

- `voice: writers/<name>`: the writer persona a writing step uses when the step names none, no voice was picked for
  the document (`new --voice`, the person's favorite) and the document's template names none. The full order: a
  template with `voice_locked: true` keeps its voice; else the voice picked for the document; else the starting
  person's favorite; else the template's `voice`; else this. Unset, such a step stops with `set defaults.voice in dockitchen.workspace.yaml (or give the template a
  voice)`.
- `meta_review: {persona, model, priorities, max_picks, auto}`: the meta-review settings before a template's
  `review.meta`. Unset keys keep the engine's defaults (`judges/meta-reviewer`, the engine's judge model, no
  priorities, no cap, on). With `auto` off a review round does not apply the meta-reviewer's picks on its own; the
  app's **Review this draft** still runs the meta-review to get the picks, and only the apply waits for Rebuild.
- `attribution: true` or `attribution: {on: true, model: <model>}` (0.6.2): paid attribution, off by default; a
  mapping turns it on only with `on: true` (`{model: <model>}` alone leaves it off). After
  an apply step, or a revise that applied comments, one model call matches each change that no free cause explains
  to the review point or comment that asked for it, or marks it "No point or comment asked for this". It uses
  `model` when given (a cheaper one), else the workspace's review model. On a server the admin's review model is
  used and `model` here is ignored. It runs after the step commits and after
  its job has let go of the document; replay, loop and branch plans count its calls. See
  [`dockitchen attribute`](commands.md#dockitchen-attribute).
- `models: {template: <model>}`: the model `dockitchen save-template --from` asks for a template's shape and rules.
  Unset, it uses the engine's judge model.
- `image_maker: <step plugin>`: the step plugin the app's **Make image** runs, company-wide (newer than 0.2.8). It names a plugin
  from `plugins:`, an installed entry point or a bundled one (`dockitchen plugins` lists them). A template's top-level
  `image_maker:` wins over it. A document reads its template's setting from its template snapshot
  (`recipe/template/`), so adding `image_maker:` to a template reaches documents made earlier only after their
  template is upgraded (`dockitchen template upgrade`); `defaults.image_maker` reaches every document at once. With
  neither, the app's Image dialog has no Make one choice. The org pack's `defaults` may set it too; the workspace file wins.
  The long form `image_maker: {plugin: <step plugin>, params: {image_style: sketch}}` (0.2.11 and later) also tells the
  maker how to draw: Make image passes each param to the maker's step as `--set key=value` (before `where`), and the
  maker reads it in `ctx.params`. A param is a lowercase word (letters, digits, `_`) mapped to a text, a number or
  true/false; `where` is Make image's own and is refused, as are nested values and a text that would not be recorded
  as itself through `--set` (`"3"`, `"true"`, `"null"`, a date: write the number or true/false itself, or reword it).
  Whichever setting wins (the template's over this one) is used whole: params are never merged. A malformed setting
  never stops the workspace from loading: documents read it as having no image maker, and `dockitchen status`
  (a warning and a `problems` entry), `dockitchen make-image` and `dockitchen plugin check <maker>` say what is wrong.

### `audiences`

Named audiences a document can be written for, as a map from the audience name to its rules:

```yaml
audiences:
  <name>:
    seed: '<regex>'          # a seed matching it is written for this audience
    match: {site: <name>}    # template or destination fields that mark it
    name_prefix: <prefix>-   # a destination named with this prefix is for it
    reviewers: [<reviewer>]  # reviewers who join the panel only for it
```

The `seed` regexes are case-insensitive. Default: `{}` (no audiences).

### `legacy_kinds`

How documents made before templates are labeled: `flags` maps a flag name to a seed regex, and `rows` is a list of
`{when: [<flags or audiences>], label: ..., target: ...}`; the first row whose `when` all match wins.

```yaml
legacy_kinds:
  flags: {<flag>: '<regex>'}
  rows:
    - {when: [<flag>], label: <label>, target: <publish target>}
    - {when: [], label: Document, target: ""}
```

`published` maps a document's publish record to the template `template backfill` proposes: a list of
`{when: {site: <name>, kind: blog|answer}, target: <template>}` rows; the first row whose `kind` matches the record
and whose `site` (optional) is the record's site, the `/sites/<site>/` of its path, or one of the seed's audiences wins.
`rows` also gives the starter template `check-shape` loads for a document with no template yet.

```yaml
  published:
    - {when: {site: <name>, kind: blog}, target: <template>}
    - {when: {kind: blog}, target: <template>}
```

The `flags` regexes are case-insensitive. Default: `{}` (every legacy document is a `Document`, and backfill makes no
guess).

### `publisher_kinds`

A map from a publisher name to the kind its publish records show, `blog` or `answer`: the `kind` a `legacy_kinds`
`published` row matches. A record whose publisher is not in the map gives no guess.

```yaml
publisher_kinds: {site_post: blog, site_answer: answer}
```

Default: `{}` (backfill makes no guess from publish records).

### `voice_references`

A list of files, relative to each writer voice's folder (the folder that holds its `SKILL.md`), appended to the
voice's text in this order, each after a `# <path>` heading line. A voice without one of the files skips it. The
files are part of the voice's text, so they are part of its hash: editing one marks the steps that used the voice
stale.

```yaml
voice_references: [references/examples.md]
```

Default: `[]` (the voice is its `SKILL.md` alone).

### `publish_labels`

A map from a publisher, or `publisher:destination`, to the label the pages show. Default: `{}` (a
destination's own label, else the key itself).

### `reviewer_labels`

A map from a reviewer to the short label the pages show. Default: `{}` (the reviewer's name).

### `title_words`

A map from a word in a document's name to how a page title spells it, for example `{ai: AI, dbt: dbt}`. Other words
are capitalized. Canvas pages are titled `<words> · DocKitchen`. Default: `{}`.

### `site_repo_url`

The clone URL of the website repo in `site_repo`, for messages that tell someone how to get it. Default: none.

### `include_labels`

A map from an include file's name (without `.md`) to the label the pages show, for example
`{house: House rules, partner: Partner rules}`. The first entry names the organization's house-rules include, which every
template shares: "make this a rule" never targets it. Default: `{}`.

### `library_title`

The Library page's title and heading, for example `Acme Writing Library`. Default: `DocKitchen Writing Library`.

### `kind_accent`

A regular expression: the Library marks a card whose kind matches it with the accent color, for example
`^Partner`. Default: none (no card is marked).

### `site_hero_script`

The website's hero image script, a path inside `site_repo` (for example `scripts/hero.mjs`). A template image step
with the website hero generator hashes the script's file name and bytes, so changing the script marks the step stale.
A string, never resolved against the workspace or pack root. Default: none (the image step hashes no hero script).

## Publishers

### `publishers`

A map from a publisher name to the Python file that implements it, relative to the file that names it (the workspace
root, or the org pack's root). Default: `{}`.

### `plugins`

A map from a plugin name to its `plugin.yaml` manifest, relative to the file that names it (the workspace root, or the
org pack's root). Only `kind` is required by the manifest's schema, and a manifest may be a `step` or a
`destination` (the other kinds come only as installed packages). It must also declare the plugin API it supports:
`api`, a range such as `">=1,<2"`, or the older `api_version`, the exact integer `1`. With both, each must hold. A
manifest with neither, or whose range leaves out the plugin API this DocKitchen runs, is refused, and `dockitchen
plugins` names it with the reason. See [the plugin API](plugin-api.md) for the other keys. A built-in plugin of the same kind
and name always wins: the entry is refused, and `dockitchen plugins` says so. Otherwise a workspace entry beats a pack
entry of the same name, which beats an installed entry point. `dockitchen plugins` shows which one won. On a server
this code runs once a person approves it, or without approval under `code_approval: off`. Default: `{}`.

## Org pack

### `org`

An organization pack that the organization's workspaces share. Default: none. It has two forms. `name` is letters,
digits, `-`, `_` and `.` in both.

A pack in its own git repo, pinned by commit:

```yaml
org:
  name: acme
  repo: git@example.com:acme/dockitchen-acme.git
  rev: "3f2a9c1"
```

`repo` is a git URL or a path (relative to the workspace root). `rev` is a commit sha. Write it in quotes: a sha of
only digits would parse as a number. DocKitchen checks the commit out into `~/.cache/dockitchen/orgs/<name>/<rev>/`
(`$XDG_CACHE_HOME`, or `$DOCKITCHEN_CACHE` in place of `~/.cache/dockitchen`) and reuses it. The user config's
`orgs` can point the pack at a local clone instead.

A pack in a folder inside the workspace:

```yaml
org:
  name: acme
  path: org/acme
```

`path` is relative to the workspace root; an absolute path or one that leaves the workspace is refused. Giving
`repo` or `rev` with `path` is an error. Nothing is cached or fetched: the workspace's own commit pins the pack, and
DocKitchen writes its files like any workspace file. The folder must hold `dockitchen.org.yaml`.

The pack's root holds `dockitchen.org.yaml` and the content folders `templates/`, `personas/` and `destinations/`.
The keys a pack file may set, and the rules for combining it with this file, are in
[the pack file](org-pack-file.md). In short, this file wins over the pack.

When the pinned commit can't be checked out (offline with no cache, a rev the repo no longer has), every command
stops and names `dockitchen org fetch`; nothing runs on the product's defaults. See
[`dockitchen org`](commands.md#dockitchen-org-status).

## Git

### `git`

How DocKitchen shares its commits: `{sync: manual}` (the default) commits and leaves pulling and pushing to you;
`{sync: auto}` pulls (`--ff-only`, rebasing local commits when the branch has diverged) before a change and pushes the one commit it just made, never other local commits. On a server, after
such a rebase it pushes every local commit the remote lacks, so the clone catches up.
With `auto`, every command that makes steps, `comment add|reply|resolve` and `claim|unclaim` do this themselves: they
commit only their own files, so a session no longer commits after them. A push that is rejected while other work
is staged in the checkout is not retried: the commit stays local until you push it. See
[Git sync](commands.md#git-sync).

### `team_documents`

The documents only the server changes: a list of document names, or `all`. Default: none (the M2 default, because
the watcher still runs local commands on the organization's documents until the cutover). A local step-making
command on a team document is refused (exit 2) unless it runs in a server worker. `dockitchen check-writer --base <rev>
--head <rev> [--signers <file>] [--enforce]` warns about each commit that changes a team document's files without a
good SSH signature; `--enforce` makes any finding exit 1.

### `publish`

`{agents_live: true|false}`. Default `true` (0.6.5): an agent (Claude through MCP, a command run with no terminal, a
request file an agent queued) may publish live and take a live post down, and each publish or unpublish it makes
records the agent, the person it acted for and the step. `false` brings back 0.6.2's gate: an agent publishes drafts
only, and publishing live, or taking a live post down, needs a person. A server's config has the same key
(`publish: agents_live`); when both say, `false` wins. Any other key under `publish:`, or a value that is not `true` or
`false`, stops every command. Org packs do not carry it. See
[Agents can publish live](../server/publishing.md#agents-can-publish-live).

### `notify`

A list of notification rules, each `{on: [...], kind: slack|webhook, secret: <name>}`. `on` names the events:
`request` (a comment with assignees), `mention` (a comment naming someone with `@name`), `publish` and
`publish_failed`, and (0.7) `review_requested`, `review_accepted` and `review_changes` for a human review; a rule that
hears `request` hears those three too. A review's Slack message tags the person by the Slack member ID on their server
account (`<@U...>`), else names them. `kind: slack` posts `{"text": ...}` to a Slack incoming webhook; `kind: webhook` posts the JSON
payload. `kind` names a notifier plugin: `slack` and `webhook` are built in, and an installed package can add one (see
[the plugin API](plugin-api.md#notifier)). Any well-formed name loads; a rule whose notifier is unknown or blocked
sends nothing, and `dockitchen doctor` and `dockitchen plugins` name it. The URL comes only from the key `secret` names (an environment variable or
keychain entry); a `url`, `webhook` or `webhook_url` key, or a URL as the secret's name, is refused. Messages name a
rule by its secret and never show the URL. The webhook payload is `{event, doc, step, by, text}` plus `comment` or
`publish`; `publish.target` is the publisher's name for a publish step run by hand and the destination's name for a
queued publish. A failed send is a warning; `DOCKITCHEN_NOTIFY=off` turns sending off. `workspace --json` does not
list the rules.
See [Tell a channel about requests and publishes](../how-to/workspaces.md#tell-a-channel-about-requests-and-publishes).
