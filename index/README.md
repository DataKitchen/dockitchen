# The DocKitchen index

This repo lists packs and plugins people shared for [DocKitchen](https://github.com/DataKitchen/dockitchen). It holds
no packs or code, only one short YAML file per entry. `dockitchen search` and the app's **Settings, Packs, Browse**
page read it.

- **Packs** hold reviewers, voices and templates as Markdown and YAML. Nothing in a pack runs, and DocKitchen adds one
  only after a person reads its preview and says yes. A pack lives in its author's own git repo; the index lists
  that repo.
- **Plugins** are Python code (model backends, steps, destinations, image makers, notification channels). A person
  installs one with pip, and a server runs it only if its config allows it. The index lists a plugin by its PyPI name.

## Add your pack

1. Put your pack in a git repo you own and check it: `dockitchen pack check <folder>`.
2. Tag a release: `git tag v1.0.0 && git push --tags`.
3. Fork this repo and copy `examples/seo.yaml` to `entries/<your pack's name>.yaml`. The file name, `name:` in the
   entry and `name:` in your pack's `dockitchen.pack.yaml` must all match.
4. Fill in every field (see "Entry fields" below). `maintainer:` is your git handle: you answer breakage reports.
5. Optional, and worth it: add samples, so people can see what your reviewers and voices do before they add them.
   This makes one model call per reviewer and voice, with your own model:

   ```
   python -I -m dockitchen.packs.index_ci sample <your pack folder> --entry entries/<name>.yaml --yes
   ```

   Every sample starts from the same short built-in text, so people can compare packs side by side.
6. Open a pull request. CI checks the entry (below), and a DataKitchen index reviewer merges it.

`dockitchen pack share --list` (DocKitchen 0.7) does steps 3 to 6 for you.

**Updates need no change here.** Tag a new release in your repo (`v1.1.0`) and DocKitchen offers it to everyone who
has your pack, with a diff they approve. Pre-release tags (`v2.0.0-rc1`) are never offered.

## Add your plugin

1. Publish it to PyPI as `dockitchen-<name>`, with
   [trusted publishing](https://docs.pypi.org/trusted-publishers/) from its source repo, so each release carries an
   attestation that ties it to that repo. `dockitchen plugin new` makes a package set up this way.
2. Check it: `dockitchen plugin check <name>`.
3. Copy `examples/ghost.yaml` to `entries/<name>.yaml`, fill it in and open a pull request.

## Entry fields

The schema is [`schema/index-entry.schema.json`](schema/index-entry.schema.json).

| Field | Packs | Plugins | What |
| --- | --- | --- | --- |
| `kind` | `pack` | `plugin` | |
| `name` | yes | yes | Lowercase letters, digits and dashes; the file is `entries/<name>.yaml` |
| `summary` | yes | yes | One line, at most 200 characters; search reads it |
| `licence` | yes | yes | An SPDX id. For packs we suggest `CC-BY-4.0`; it must match the pack's own |
| `maintainer` | yes | yes | Your git handle |
| `contact` | yes | yes | An email address or an https URL |
| `tags` | optional | optional | Up to 12 words search finds the entry by |
| `repo` | yes | | The pack's git repo (https or ssh) |
| `samples` | optional | | `reviewers/<name>` or `writers/<name>` to sample text, made by `index_ci sample` |
| `package` | | yes | The PyPI name, `dockitchen-<name>` |
| `source` | | yes | The plugin's source repo (https); its PyPI attestation must point here |
| `plugin_kinds` | | yes | `backend`, `step`, `destination`, `image_maker`, `notification` |
| `api` | | optional | The plugin API versions it supports, such as `">=1,<2"` |
| `status` | optional | optional | `active` (the default), `unmaintained` or `withdrawn`, with `reason` and `since` |

The index's own file, `dockitchen.index.yaml`, says `index_version: 1`. DocKitchen reads older versions and says
exactly what to do about a newer one.

## What CI checks

On every pull request (`.github/workflows/check-entries.yml`), for each entry it adds or changes:

- the entry against the schema, and that its file name matches its name;
- that the repo (a pack's `repo`, a plugin's `source`) exists and answers;
- for a pack: that it has a release tag, and that its newest tag passes the pack rules (the allowlist that
  `dockitchen pack check` runs: Markdown and YAML only, no scripts, symlinks or submodules, size limits) and names
  itself as the entry does;
- a change of `repo`, `source`, `package` or `maintainer` is flagged in the job summary for the reviewer's second
  look. A new maintainer on an unmaintained entry is a takeover and is expected.

The same check runs on every entry on `main` and once a week. Two more workflows run weekly:

- **Plugins** (`weekly-plugins.yml`): every plugin is installed with the newest DocKitchen and its contract checks run,
  so a break shows before a DocKitchen release. A failure opens an issue.
- **The 90-day rule** (`unmaintained.yml`): an entry whose maintainer hasn't commented on a breakage report in 90
  days is marked `status: unmaintained` by a pull request. Anyone may then take it over with a pull request that
  changes `maintainer:`.

## Breakage reports, withdrawal and complaints

- Something broken? Open a **Breakage report** issue. Start its title with the entry's name and a colon.
- A maintainer can withdraw an entry: set `status: withdrawn`, `reason:` and `since:`. DocKitchen warns everyone who
  has it and refuses new installs. Removing it from their machines stays their call.
- A pack that copies someone's work or imitates a real person's voice without consent is withdrawn on a valid
  complaint. Open an issue, or write to dockitchen@datakitchen.io.

There are no download counts or ratings for now.

## Private indexes

A team can run its own index: a private copy of this repo, with the same layout and CI. List it in the workspace
file or the org pack and DocKitchen searches it next to this one:

```yaml
indexes:
  - https://git.example.com/team/dockitchen-index.git
  - {name: team, url: git@git.example.com:team/dockitchen-index.git}
```

The same rules apply: packs still need a person's yes, and plugins still need the server's allowlist.
