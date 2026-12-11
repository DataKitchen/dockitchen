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

### `personas`

The personas folder (`writers/`, `reviewers/`, `judges/`, ...). Default: `personas` at the workspace root.

### `destinations`

The publish destinations folder. Default: `destinations` at the workspace root.

When `$WRITER_DOCS` is set (a test sandbox), `$WRITER_DOCS/templates`, `$WRITER_DOCS/personas` and
`$WRITER_DOCS/destinations` win over these three keys. Production never sets it.

### `actions`

`run: actions/x.py` steps resolve under `<actions>/actions/`. Default: the package's own `actions/`.

### `site_repo`

The website repo the website publishers write into. No default: a website publish without it, and without
`--set site_repo=<path>`, stops and says so.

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
Versions before 0.0.6 do not read this key.

### `upgrade_hint`

The text after `Upgrade:` in the message above, for example `see dockitchen/README.md "Upgrading dockitchen"`.
Default: none (the message ends after the installed version).

## Defaults and labels

### `defaults`

Workspace defaults for the engine, as a map. Default: `{}`.

- `voice: writers/<name>`: the writer persona a writing step uses when neither the step nor the document's template
  names one. Unset, such a step stops with `set defaults.voice in dockitchen.workspace.yaml (or give the template a
  voice)`.
- `meta_review: {persona, model, priorities, max_picks, auto}`: the meta-review settings before a template's
  `review.meta`. Unset keys keep the engine's defaults (`judges/meta-reviewer`, the engine's judge model, no
  priorities, no cap, on).
- `models: {template: <model>}`: the model `dockitchen save-template --from` asks for a template's shape and rules.
  Unset, it uses the engine's judge model.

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

The website's hero image script, a path inside `site_repo` (for example `scripts/generate-blog-hero.mjs`). A template
image step with the website hero generator hashes the script's file name and bytes, so changing the script marks the step
stale. A string, never resolved against the workspace or pack root. Default: none (hashed as missing).

## Publishers

### `publishers`

A map from a publisher name to the Python file that implements it, relative to the file that names it (the workspace
root, or the org pack's root). Default: `{}`.

## Org pack

### `org`

`{name, repo, rev}`: an organization pack, a git repo pinned by commit, that the organization's workspaces share.
`name` is letters, digits, `-`, `_` and `.`; `repo` a git URL or a path (relative to the workspace root); `rev` a
commit sha. Default: none.

`{name, path}` is the other form: the pack is a folder inside the workspace (`path: org/acme`, relative to the
workspace root; absolute paths and paths that leave the workspace are refused). It needs no `repo` or `rev`
(giving either with `path` is an error), and nothing is cached or fetched: the workspace's own commit pins it, and
DocKitchen writes its files like any workspace file. The folder must hold `dockitchen.org.yaml`.

The pack's root holds `dockitchen.org.yaml` and the content folders `templates/`, `personas/` and `destinations/`.
The pack file may set `name` and these keys: `actions`, `plugin_deps`, `plugin_pythonpath`, `agent_rules`,
`instructions`, `procedures`, `defaults`, `audiences`, `legacy_kinds`, `publish_labels`, `reviewer_labels`,
`title_words`, `include_labels`, `site_repo_url`, `publishers`, `kind_accent`, `site_hero_script` and `library_title`. Its paths are relative to the pack
root. `venvs` and `site_repo` name paths on one machine, so a pack that sets them is refused. Other keys are kept,
unused.

The workspace file wins over the pack: a scalar or path the workspace sets replaces the pack's, a map is merged entry
by entry (the workspace's entry wins), and a list the workspace sets replaces the pack's. A template, persona or
destination file found in both the workspace's folder and the pack's comes from the workspace.

DocKitchen checks the pinned commit out into `~/.cache/dockitchen/orgs/<name>/<rev>/` (`$XDG_CACHE_HOME`, or
`$DOCKITCHEN_CACHE` in place of `~/.cache/dockitchen`) and reuses it after that. The user config's `orgs` can point
the pack at a local clone instead. When the pinned commit can't be checked out (offline with no cache, a rev the repo
no longer has), every command stops and names `dockitchen org fetch`; nothing runs on the product's defaults. See
[`dockitchen org`](commands.md#dockitchen-org-status).

## Git

### `git`

How DocKitchen shares its commits: `{sync: manual}` (the default) commits and leaves pulling and pushing to you;
`{sync: auto}` pulls (`--ff-only`) before a change and pushes the one commit it just made, never other local commits.
See [Git sync](commands.md#git-sync).
