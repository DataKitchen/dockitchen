# The pack index

An index is a git repo that lists packs and plugins: one short YAML file per entry. `dockitchen search` and the web
app's **Settings, Packs, Browse** page read it. An index holds no packs and no code; each entry points at a pack's own
git repo or a plugin's PyPI name.

The public index is `DataKitchen/dockitchen-index`. A team can run its own private index with the same layout.

## Layout

```
dockitchen.index.yaml       index_version: 1, name, description
entries/<name>.yaml         one entry per file
```

DocKitchen reads only these files. Anything else in the repo (a README, workflows, the schema) is never read.

`dockitchen.index.yaml`:

```yaml
index_version: 1
name: public
description: Packs and plugins people shared for DocKitchen.
```

DocKitchen reads `index_version: 1`. A newer version is refused with "upgrade DocKitchen".

## Entries

A pack entry lists the pack's git repo. People get its tagged releases, so an author's new tag needs no index change:

```yaml
kind: pack
name: seo
summary: An SEO reviewer, a plain search-friendly voice and a post template.
licence: CC-BY-4.0
maintainer: your-handle
contact: you@example.com
tags: [seo, marketing, reviewer]
repo: https://github.com/your-handle/dockitchen-seo
samples:                                  # optional: what each reviewer or voice made of the built-in text
  reviewers/seo-editor: The title doesn't say what a searcher would type...
sample_model: anthropic:claude-sonnet-5-5
sample_tag: v1.0.0
```

A plugin entry lists the plugin's PyPI name:

```yaml
kind: plugin
name: ghost
summary: Publish documents to a Ghost site, as a draft by default.
licence: Apache-2.0
maintainer: your-handle
contact: https://github.com/your-handle/dockitchen-ghost/issues
package: dockitchen-ghost
source: https://github.com/your-handle/dockitchen-ghost
plugin_kinds: [destination]
api: ">=1,<2"
```

The schema is [index-entry.schema.json](schemas/index-entry.schema.json).

| Field | Packs | Plugins | What |
| --- | --- | --- | --- |
| `kind` | `pack` | `plugin` | |
| `name` | required | required | Lowercase letters, digits and dashes; the file is `entries/<name>.yaml` |
| `summary` | required | required | One line, at most 200 characters |
| `licence` | required | required | An SPDX id; a pack's must match its `dockitchen.pack.yaml` |
| `maintainer` | required | required | A git handle: who answers breakage reports |
| `contact` | required | required | An email address or an https URL |
| `tags` | optional | optional | Up to 12 words search finds the entry by |
| `repo` | required | | The pack's git repo: `https://`, `ssh://`, `git@host:path`, or `file:///` (a private index on a shared folder) |
| `samples` | optional | | `reviewers/<name>` or `writers/<name>` to text, at most 1500 characters each, at most 12 |
| `sample_model`, `sample_tag` | optional | | The model and pack tag the samples came from |
| `package` | | required | `dockitchen-<name>` on PyPI |
| `source` | | required | The plugin's source repo (https) |
| `plugin_kinds` | | required | `backend`, `step`, `destination`, `image_maker`, `notification` |
| `api` | | optional | The plugin API versions it supports |
| `status` | optional | optional | `active` (the default), `unmaintained` or `withdrawn` |
| `reason`, `since` | with a status | with a status | Why, and the date (`YYYY-MM-DD`) |

A withdrawn entry is left out of search (`dockitchen search --all` shows it), and `pack add` refuses it. An
unmaintained entry is shown with a mark; anyone may take it over with a pull request that changes `maintainer:`.

## Which indexes are read

1. The public index, unless it is turned off. On a server the config's `packs: public_index:` replaces its URL (a
   mirror) or turns it off with `off`; elsewhere `DOCKITCHEN_PUBLIC_INDEX` does (a mirror, or a local folder's full
   path). A team server trusts a `file://` repo only from a private index, never from the public one.
2. The `indexes:` list of the workspace file, then the org pack's. Each item is a git URL or `{name, url}`. The name
   defaults to the URL's last part; `public` is reserved.

`pack add <name>` looks a bare name up in the private indexes (the workspace's, then the org pack's) before the public
one. When more than one index lists a pack by that name it is refused, with the choices: name the index, as
`<index>:<name>` (`dockitchen pack add team:seo`, `public:seo`).

```yaml
# dockitchen.workspace.yaml or dockitchen.org.yaml
indexes:
  - https://git.example.com/team/dockitchen-index.git
  - {name: team, url: git@git.example.com:team/dockitchen-index.git}
```

A server reads the `indexes:` of the workspace it serves (and its org pack). Only `https://`, `ssh://`,
`git@host:path`, `file://` and full local paths are allowed: never `http://` or `git://`.

## How an index is fetched

The same way a pack is: a throwaway bare repo fetches the default branch at depth 1, with only the one protocol the
URL needs, no tags, no submodules and no hooks; nothing is checked out. Only `dockitchen.index.yaml` and
`entries/*.yaml` are read, each at most 16 KB, at most 5000 entries. An entry that fails the schema is left out and
named in the index's `problems` (in `--json`).

What was read is kept in `<cache>/indexes/` (the cache is `$DOCKITCHEN_CACHE`, else `~/.cache/dockitchen`). A copy
younger than a day is used as it is; `--refresh` (or **Check for updates** in Browse) fetches again. When a fetch
fails, the last copy is used and a warning says how old it is.

## Newest release

For each pack in the results, DocKitchen asks the pack's repo for its tags (`git ls-remote`, cached for a day) and
shows the highest release tag: `v1.2.3`, `1.2.3`, `v1.2` or `1`. Pre-release and other tags (`v2.0.0-rc1`, `latest`)
are never offered. `pack add` takes that tag and pins its commit in `packs.lock`.

## Samples

Browse shows each pack's samples next to the short built-in text every sample starts from, so people can compare
reviewers and voices before adding one. The author makes them, one model call per reviewer and voice, with their own
model:

```
python -I -m dockitchen.packs.index_ci sample <pack folder> --entry entries/<name>.yaml --yes
```

Without `--yes` it says how many calls it would make. A sample is the author's text: Browse shows it as text, labelled
as the author's, never as instructions.

## The index repo's CI

`python -I -m dockitchen.packs.index_ci` holds the checks an index repo runs. The public index's starting files (the
README for contributors, the workflows, an issue form and example entries) are in the DocKitchen repo under `index/`.

| Command | What |
| --- | --- |
| `check <folder> [--base <folder>] [--only NAME ...] [--offline]` | Each entry against the schema; that the repo answers; that a pack has a release tag and its newest tag passes the pack rules (the allowlist `pack check` runs) and names itself as the entry does; that its licence matches. `--base` flags a changed repo, source, package or maintainer for a second look. Exit 1 on a problem. |
| `stale <folder> --issues <json> [--today] [--write]` | The 90-day rule: an open `breakage` issue whose title starts with `<name>:`, older than 90 days, that the maintainer never commented on, marks the entry `status: unmaintained`. |
| `plugins <folder> [--run]` | The weekly check: each plugin is installed into its own virtual environment with the newest DocKitchen and `dockitchen plugin check` runs. |
| `sample <pack folder> [--entry] [--yes]` | The samples, above. |
