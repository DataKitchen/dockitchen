# Document files

A document is a folder in the workspace's `docs` folder. From DocKitchen 0.0.6 it holds:

| Path | What it is | Who writes it |
| --- | --- | --- |
| `recipe/seed.md` | the brief the first draft starts from | `new`, `again`, `template upgrade` |
| `recipe/steps/<id>-<slug>.md` | one file per step: YAML front matter (action, parent, personas) and its instruction | every command that adds a step |
| `recipe/template/` | the snapshot of the template the document was made with (`source.yaml`, `template.yaml`, `destinations.yaml`, `files/`) | `new`, `template adopt`, `template upgrade` |
| `recipe/lock.yaml` | a record of what the document was made with (below) | `new`, `again`, `template upgrade`, `migrate` |
| `recipe/locks.yaml` | the facts a revision must keep (below) | `locks seed`, or by hand |
| `build/<step>/runs/<run>/` | every run of every step: the document, the call, the input hashes | `run`, `replay` |
| `state.yaml` | the document's settings: `default_model`, `judge_model`, `auto_review`, `auto_meta` | `new`, or by hand |
| `heads.yaml` | the shared version `main` and the named versions (`heads`); below | every command that adds or runs a step, `checkout <version>`, `branch`, `prune`, `drop` |
| `.state/<user>.yaml` | one person's own pointer: the step they checked out (`current`) and the hash of their `current.md`; never shared | `checkout`, and every command that writes `current.md` |
| `current.md`, `current.html`, `current.files.json`, `graph.md` | your working copy: your current version's document, as a page, its images, and the step graph; never committed (below) | every command on the document; any command rebuilds a missing one |

**Your working copy is not in git.** `current.md`, `current.html`, `current.files.json` and `graph.md` show *your*
current version, so they differ from person to person. A fresh clone has none: the next command on the document writes
them (a `current.md` you edited by hand is never overwritten). What every machine shows (the canvas, the Library card
and its word count, the publish description, the template a document looks like, the Google Doc export) reads `main`'s
document from `build/`, never a `current.md`.

## Ids

Every step has an id; it names the step's file (`recipe/steps/<id>-<slug>.md`), its folder in `build/`, and the step in
every command (`run <doc> <id>`, `checkout <doc> <id>`, `--after <id>`).

| Made | Step id | Run folder |
| --- | --- | --- |
| before 0.0.6 | `s001`, `s002`, … | `001`, `002`, … |
| from 0.0.6 | `s<yymmddHHMMSS>-<user>`, e.g. `s261211142233-gil` (the time is UTC) | `<n>-<user>-<yymmddHHMMSS>`, e.g. `3-ana-261211142233` |

- `<user>` is who made it: `$DOCKITCHEN_USER`, else the first word of `git config user.name`,
  else `$USER`, in lowercase letters and digits, at most 16 characters. So two people adding steps to one document never
  pick the same id, and no counter in `state.yaml` has to be shared.
- Old ids are never renamed. A document can hold both kinds.
- **Order.** Old ids come first, by number; new ids follow, by time: `seed`, `s014`, `s015`, `s261211142233-gil`,
  `s261211142234-ana`. Every place that orders steps uses this order: the graph, the latest step, `view`, the canvas,
  and a template's `adopted_after` (a template adopted after `s010` applies to `s014` and to every new id).
- **Two steps in one second** never collide: the id is moved on by a second until it is free and sorts after every step
  the document has. A step id is never reused while its file or its `build/` folder exists.
- **Runs** are ordered by their leading number. `step@3`, `step@003` and `step@3-ana-261211142233` all name a run;
  a bare number finds the old `003` or the new run numbered 3.
- **Who made a step.** A new step's file has `by: <user>`, or `by: <user> (for <name>)` when
  `$DOCKITCHEN_REQUESTED_BY` is set (a session acting on someone's request). Old step files are never rewritten to add it.
- **Labels.** The canvas shows steps as Step 1, Step 2, … in that order (creation order, not graph order), so adding a
  step under an earlier branch never renumbers the others. The ids stay in the canvas data and in every command.

## `state.yaml`

Before 0.0.6 this file was called `writer.yaml`. DocKitchen reads `state.yaml` when it exists and `writer.yaml`
otherwise, so a document that has not been migrated still works. The first change written to such a document goes
to `state.yaml` and removes `writer.yaml`. `dockitchen migrate` renames it for every document at once, in one commit
(see [commands](commands.md#dockitchen-migrate)). A folder holding both files is refused by `migrate` until you keep
one.

## `heads.yaml` and `.state/<user>.yaml`: main and your current version

```yaml
# heads.yaml (shared)
main: s261211142233-gil
heads:
  short: {step: s261211150102-ana, label: Short, slug: my-post-short, trail: [s261211150102-ana]}
```

```yaml
# .state/ana.yaml (one person's own: .state/<user>.yaml)
current: s014
current_md_sha: 3f1c0a9b2e7d
```

- **`main`** is the shared version: what the canvas, the Library card, the word count and publishing show, on every
  machine, whoever built them.
- **Your current version** is the step your `current.md`, `status` and the next `add` start from. It is `current` in
  your own `.state/<user>.yaml` (`<user>` as in step ids, below), else `main`. You are **on main** while you have no
  `current`, or it is `main`'s step.
- **What moves what.**
  - A command that moves you (`add`, a loop or branch ending, a template step) moves `main` too while you are on main,
    and only you otherwise. Two runs on main move `main` twice.
  - `checkout <doc> <step>` moves only you. Checking out `main`'s step puts you back on main, so you follow it when
    someone else moves it.
  - `checkout <doc> <version>` is a pick (the canvas's "Pick this version" sends it; a branch's judge does the same):
    `main` moves to that version for everyone, and you are on main.
  - `prune` and `drop` move `main` up to the cut step's parent when they delete it. A `current` naming a step that is
    gone counts as none: that person is back on main.
  - `improve` pins `main` before its loop, so its steps never move it.
- `heads` are the named versions a branch makes (`step`, `label`, `destination`, `slug`, `trail`, and `picked` after a
  pick); see `branch`. A branch's `pick` is `judge` (a model picks), `human` (you pick) or none. An older value is
  still read as `human`.
- `.state/` is each person's: it is never committed.
- **Before migrating** a document keeps `current` and `heads` in its state file. DocKitchen reads them from there
  while there is no `heads.yaml`; the first change writes `heads.yaml` and takes them out of the state file.
  `dockitchen migrate` does it for every document (`split_heads_and_user_state`): `current` becomes `main` (the latest
  step when there is none), `heads` move, `current_md_sha` goes to the migrating person's `.state/<user>.yaml`, and
  `last_step_id` is dropped. Every other key stays in `state.yaml`.

## `recipe/lock.yaml`

```yaml
lock: 1
template: {name: dk-blog, version: 4, snapshot: recipe/template, hash: 3f1c0a9b2e7d}
personas: {reviewers/editor: 9a0b1c2d3e4f, writers/house: 0f1e2d3c4b5a}
destinations: {blog: 5a6b7c8d9e0f}
saved_with: dockitchen 0.0.6
```

- `template`: the template's name and version, where its snapshot lives, and a hash over every file in the snapshot
  (the sorted `<path>:<sha>` lines). It is absent when the document has no template snapshot.
- `personas`: every persona the document's steps use, plus the template's voice, review panel and meta-review persona,
  each with the hash its text has today (`missing` when the file is gone).
- `destinations`: each destination in the snapshot, with the hash of its `destinations/<name>.yaml`.
- `saved_with`: the DocKitchen version that wrote the file.

It is a record only. No step hashes it, so writing or changing it never makes a step stale.

## `lock.yaml` is not `locks.yaml`

The two files sit side by side in `recipe/` and differ by one letter:

| | `recipe/lock.yaml` | `recipe/locks.yaml` |
| --- | --- | --- |
| Holds | which template, personas and destinations the document was made with, by hash | the facts (numbers, names, claims) a revision must keep |
| Read by | people and future tooling; no step | `improve` and every guard step: its hash is a guard step's `locks` input |
| Changing it | makes nothing stale | makes guard steps stale |
| Written by | `new`, `again`, `template upgrade`, `migrate` | `locks seed`, or by hand |

`migrate` and the commands that write `lock.yaml` never read or write `locks.yaml`.
