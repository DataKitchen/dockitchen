# Document files

A document is a folder in the workspace's `docs` folder. From DocKitchen 0.0.6 it holds:

| Path | What it is | Who writes it |
| --- | --- | --- |
| `recipe/seed.md` | the brief the first draft starts from | `new`, `again`, `template upgrade` |
| `recipe/steps/<id>-<slug>.md` | one file per step: YAML front matter (action, parent, personas) and its instruction | every command that adds a step |
| `recipe/template/` | the snapshot of the template the document was made with (`source.yaml`, `template.yaml`, `destinations.yaml`, `files/`) | `new`, `template adopt`, `template upgrade` |
| `recipe/lock.yaml` | a record of what the document was made with (below) | `new`, `again`, `template upgrade`, `migrate` |
| `recipe/locks.yaml` | the facts a revision must keep (below) | `locks seed`, or by hand |
| `build/<step>/runs/<n>/` | every run of every step: the document, the call, the input hashes | `run`, `replay` |
| `state.yaml` | the document's settings and pointers: `current`, `default_model`, `judge_model`, `heads`, `last_step_id` | many commands |

## `state.yaml`

Before 0.0.6 this file was called `writer.yaml`. DocKitchen reads `state.yaml` when it exists and `writer.yaml`
otherwise, so a document that has not been migrated still works. The first change written to such a document goes
to `state.yaml` and removes `writer.yaml`. `dockitchen migrate` renames it for every document at once, in one commit
(see [commands](commands.md#dockitchen-migrate)). A folder holding both files is refused by `migrate` until you keep
one.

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
