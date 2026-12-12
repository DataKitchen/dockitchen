# The organization pack file: `dockitchen.org.yaml`

An organization pack is a folder (in the workspace, or a git repo pinned by commit). Its root holds
`dockitchen.org.yaml` and the content folders `templates/`, `personas/` and `destinations/`. A workspace names it in
[`org`](workspace-file.md#org). A missing or empty pack file is valid.

Every path in the pack file is relative to the pack root and stays inside it. An absolute path, or one that leaves
the pack with `..`, is refused.

## Keys a pack may set

| Key | Kind | Meaning |
|---|---|---|
| `name` | text | Must equal the workspace's `org.name`. |
| `actions`, `agent_rules`, `instructions` | path | As in the [workspace file](workspace-file.md). |
| `plugin_deps`, `plugin_pythonpath` | list of paths | As in the workspace file. |
| `procedures`, `publishers` | map to paths | A name to its file. |
| `defaults`, `audiences`, `legacy_kinds` | map | As in the workspace file. |
| `publish_labels`, `reviewer_labels`, `title_words`, `include_labels`, `publisher_kinds` | map of text | As in the workspace file. |
| `voice_references` | list of relative paths | As in the workspace file (relative to each voice's folder). |
| `site_repo_url`, `kind_accent`, `site_hero_script`, `library_title` | text | As in the workspace file. |

Keys this version does not read are kept, unused.

## A `skills/` folder is a writer voice

A pack (or a workspace) may hold `skills/<name>/SKILL.md`, an Agent Skills folder, beside its `personas/` folder. A
`skills/<name>/` folder counts as a voice only when a `personas/` folder exists in the same layer: a workspace root
with a `skills/` folder and no `personas/` folder (the owner's own Claude skills, say) adds no voices. The writer ref
`writers/<name>` then resolves layer by layer, in the order the content layers go: the workspace's own `personas/`
first and then the pack's, except that a `path:` pack inside the workspace comes first when the workspace has no
`personas/` folder of its own. In each layer it is `personas/writers/<name>/SKILL.md`, and otherwise
`skills/<name>/SKILL.md`. So a generic writing skill is also a
voice: a template says `voice: writers/<name>`, and the voice pickers and the flow canvas list it like any other. The
voice's hash is the hash of the `SKILL.md` text and the [`voice_references`](workspace-file.md#voice_references)
files appended to it. `check.py` and those files come from the folder that holds the `SKILL.md`. When both folders exist in one layer, `personas/` wins.

## Keys a pack may not set

`venvs` and `site_repo` name paths on one machine. A pack that sets either is refused with an error. Set them in the
workspace file. `docs`, `state`, `templates`, `personas`, `destinations`, `requires`, `upgrade_hint`, `git` and `org`
are ignored in a pack: they are kept but unused. A pack's content folders are the fixed folders above.

## Example

```yaml
name: acme
library_title: Acme Writing Library
defaults:
  voice: writers/acme
  meta_review: {max_picks: 5}
reviewer_labels:
  legal: Legal
procedures:
  canvas: docs/flow-canvas.md
publishers:
  intranet: publishers/intranet.py
```

## How a pack and a workspace combine

The workspace file wins over the pack, and the pack wins over the product's defaults.

- A text or path the workspace sets replaces the pack's.
- A list the workspace sets replaces the pack's list.
- A map is merged one level deep: the workspace's entries win, and the pack's other entries stay.
- A template, persona or destination file found in both the workspace's folder and the pack's comes from the
  workspace. Folders are searched workspace first, then pack.
- A whole template is workspace-only. The pack supplies the shared parts in `templates/_shared/`.

`dockitchen org status` lists the pack files a workspace's own files shadow.

## Pack files are read-only when the pack is a cached repo

- **A pack folder in the workspace:** its files are ordinary workspace files. Pages and commands may write them, and
  the change is committed with the workspace.
- **A pack from a repo:** DocKitchen reads a cache checkout, and a page or command that would write one of its files
  stops: `<file> belongs to the <name> pack; edit it in the pack repo and run dockitchen org update`.
- **A pack from a repo, with a local clone in the user config:** the write goes to the clone, and the message says to
  commit and push it there. See [`orgs`](user-config.md#orgs).
