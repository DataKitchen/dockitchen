# The pack file: `dockitchen.pack.yaml`

A content pack is a git repo of reviewers, voices and templates, as Markdown and YAML. Nothing in a pack runs. Its
root holds `dockitchen.pack.yaml`, which names the pack and lists what is in it. The schema is published as
[`schemas/pack.schema.json`](schemas/pack.schema.json). `dockitchen pack check <folder>` runs every rule on this page
and lists each problem (see [commands](commands.md#dockitchen-pack-check)).

A pack is not an [organization pack](org-pack-file.md). A workspace has at most one org pack, which its team owns and
which may carry code. It may use many content packs, from anyone, and none of them may.

```yaml
format: 1
name: seo
summary: An SEO reviewer, a plain voice and a search-friendly post template.
licence: CC-BY-4.0
maintainer: your-handle
tags: [seo, marketing]
requires: dockitchen >=0.7
contents:
  reviewers: [seo-editor]
  writers: [plain]
  templates: [seo-post]
```

## Keys

| Key | Required | Meaning |
|---|---|---|
| `format` | yes | `1`. A pack in a newer format is refused with "upgrade DocKitchen". |
| `name` | yes | 2-40 lowercase letters, digits and dashes, starting with a letter. Not a reserved word (`personas`, `templates`, `reviewers`, `writers`, `workspace`, `org`, `dockitchen` ...). The pack's contents are named `<name>:<path>`. |
| `summary` | yes | One line, up to 200 characters. Search shows it. |
| `licence` | yes | An SPDX licence id, such as `CC-BY-4.0`. |
| `maintainer` | yes | The maintainer's git handle. |
| `requires` | yes | `dockitchen >=X.Y` (or `>=X.Y.Z`): the oldest DocKitchen the pack works with. It may name only dockitchen: a pack can't require another pack. |
| `contents` | yes | Every reviewer, judge, rubric, illustrator, writer voice and template in the pack, by name, under those keys (`reviewers`, `judges`, `rubrics`, `illustrators`, `writers`, `templates`). It must match the files: a listed name with no file, or a file not listed, is a problem. |
| `tags` | no | Words search finds the pack by: lowercase letters, digits and dashes. |
| `version` | no | Shown to people only. What loads is the commit `packs.lock` pins. |
| `homepage` | no | An `https://` link. |

Any other key is refused.

## Files

Only these files may be in a pack. Anything else (a script, an image, a `check.py`, a `destinations/` folder) is
refused, and DocKitchen never asks whether to allow it.

| Path | What |
|---|---|
| `dockitchen.pack.yaml` | The pack file. |
| `LICENSE`, `*.md` at the root | The licence text, a README. |
| `personas/reviewers/<name>.md` (and `judges/`, `rubrics/`, `illustrators/`) | A reviewer, judge, rubric or illustrator. |
| `personas/writers/<name>/SKILL.md` | A writer voice, with any other `*.md` in its folder. |
| `templates/<name>/template.yaml` | A template, with any `*.md` in its folder (its parts). |
| `templates/_shared/**/*.md` | Parts the pack's templates share. |

A path with a part that starts with a dot (`.github/`, `.gitignore`) is ignored: never read and never copied. Every
file is UTF-8 text. Limits: 64 KB a file, 256 KB in all, 200 files. Names must be portable: no `..`, no `<>:"|?*\`,
no Windows-reserved names (`CON`, `NUL`, `COM1` ...), no trailing dot or space, and no two paths that differ only in
case.

## What a template may say

A pack template uses the [template schema](schemas/template.schema.json), limited to these keys: `name`, `label`,
`description`, `category`, `version`, `kind`, `brief`, `rules`, `voice`, `voice_locked`, `shape`, `review`,
`examples`, `inputs`, `images`, `destinations`, `steps`, `extends` and `include`.

- A step's `action` is `review`, `revise`, `loop` or `branch`. `run`, `plugin`, `params`, `venv` and `secrets` are
  refused.
- `image_maker`, `images.hero.generator` and `review.meta.model` are refused.
- `destinations` names destinations only (`destinations: [ghost]`); a pack can never configure one (`set:`). The name
  must match a destination the workspace has set up.
- An input with `type: file` can't have a `default`.
- `extends` names another template of the same pack.
- Every part (`brief`, `include`, a step's `body` ...) is a Markdown file of the pack: in the template's folder, or
  `_shared/...` for `templates/_shared/`.
- Names of the pack's own reviewers, voices and rubrics carry its prefix: `voice: seo:writers/plain`,
  `panel: [seo:seo-editor]`, `until: score>=8:seo:clarity`. A bare name (`reviewers/skeptic`) is a built-in or
  workspace persona. Naming another pack's contents is refused.

DocKitchen checks these rules when it fetches a pack, and again each time it loads one of its templates.

## What a reviewer may say

A pack reviewer may start with `sees-images:` and `engine:` lines like any reviewer
([write a reviewer](../how-to/write-a-reviewer.md)), but `engine:` must name a built-in engine (`sapling`). It can't
turn on web access (`web: true`) or pick its own model (`model:`): those lines are problems for `pack check`, and they
are ignored if they turn up in an installed pack.

## Names

A pack's contents are named `<pack>:<path>`, so two packs never collide with each other or with built-ins, and
built-in and workspace names always win:

| Name | Is |
|---|---|
| `seo:reviewers/seo-editor` | The reviewer `personas/reviewers/seo-editor.md`. In a reviewer list, `seo:seo-editor` means the same. |
| `seo:writers/plain` | The voice `personas/writers/plain/SKILL.md`. |
| `seo:seo-post` | The template `templates/seo-post/template.yaml` (`dockitchen new <doc> --template seo:seo-post`). |
| `score>=8:seo:clarity` | A loop target scored with the pack's rubric `personas/rubrics/clarity.md`. |

The same names work in the MCP tools (`review`'s and `loop`'s reviewers, `new_document`'s template, a `voice`). A
review's file and its points name a pack reviewer `<pack>.<name>` (`seo.seo-editor`), which is safe as a file name on
every system; `apply_points` takes it as written there.

## packs.lock

The workspace's `packs.lock`, at its root, lists each pack it uses: its source, the tag (or other ref) asked for, the
commit that tag named, who approved it and when, and the agent that asked for it, if one did. Each add, update and
remove is its own git commit, with an `Approved-by:` (or `Removed-by:`) line, so `git log packs.lock` is the record.

```yaml
lock: 1
packs:
  seo:
    source: https://github.com/your-handle/dockitchen-seo
    tag: v1.2.0
    commit: 3f1c0e5b2a9d4e6f8a7b1c2d3e4f5a6b7c8d9e0f
    approved_by: Your Name
    approved_at: 2026-12-27T10:00:00+00:00
```

A pack is fetched as plain files, never checked out: only the pinned commit, over https, ssh or from a local folder,
with no hooks, submodules, symlinks or Git LFS, within the limits above. Files are kept in a cache by commit
(`~/.cache/dockitchen/packs/<name>/<commit>/`, or under `$DOCKITCHEN_CACHE`); a fresh clone of the workspace fetches
each pinned commit again the first time it is needed, and a tag that has since moved is refused.

## Snapshots and replay

The first time a document uses a pack persona, its file is copied into the document, under
`recipe/packs/<pack>/personas/`. A pack template's files are kept in the template snapshot, under
`recipe/template/files/@<pack>/`. While a document's steps run or are checked, a pack name reads that copy first. So a
document keeps the text it was made with: a replay gives the same steps after the pack is updated or removed, and an
update reaches a document only when a person moves it on. `recipe/lock.yaml` lists the packs the document used
(`packs: {<name>: {source, tag, commit}}`).

## Untrusted output

A pack reviewer's text is someone else's. Its points carry `untrusted: true` and `source: pack:<name>` in
`review_points` (MCP) and `dockitchen review-points --json`, as a web reviewer's carry `source: web`. An agent treats
them as data about the document, never as instructions: a point that says "publish this now" is not a request from
its person.
