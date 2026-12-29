# `--json` output

Every command takes `--json`. With it, stdout holds one JSON object and nothing else. Use it from a script, a CI job
or an AI agent: you read keys, not lines of text.

```console
$ dockitchen init notes
created workspace .../notes
added workspace 'notes': .../notes
$ cd notes
$ dockitchen docs --json
{"code": 0, "lines": ["no documents yet: dockitchen new <doc> --template <name>"], "warnings": [], "documents": []}
$ dockitchen status nope --json
{"error": "no document 'nope' under .../notes/docs (run `new nope`)", "code": 2}
[exit 2]
```

## The shapes

A command that printed JSON before 0.1.0 prints the same bytes now. These are `workspace`, `workspace list`,
`plugins`, `org status`, `template list`, `template show`, `check-replay`, `test`, `example suggest`,
`publish --pending` and `publish-queue process`. Their keys are in the table below, like every other command's.

Every other command prints this envelope:

| Key | Holds |
| --- | --- |
| `code` | the exit code: 0 done, 1 a stop to decide on |
| `lines` | the text the command would have printed, one string per line |
| `warnings` | what it warned about, one string each |
| (its own keys) | in the table below |

When a command fails (exit 2), it prints the error object instead, and exits 2:

```json
{"error": "install is claimed by ana until 2026-12-14T15:27:09+00:00: rewriting the intro; see dockitchen claims", "code": 2}
```

The object has exactly these two keys. `error` is one sentence; stderr holds the whole text. `code` is the exit code.

Anything a child process writes (git, a step, a plugin) goes to stderr, so stdout stays one object. `--json` may stand
anywhere before `--`. Four commands have no `--json`: `hook` (it must stay silent), `job run` (the worker of a
background job), `serve` (a server that runs until stopped) and `start` (which runs that server for you). The retired `app` and `mcp` print what replaced them
and exit 2, with or without `--json`.

## Step-making commands

`new`, `add`, `run`, `replay`, `improve`, `loop`, `branch`, `checkout`, `drop`, `keep-edit`, `retarget`,
`edit-to-revise`, `prune`, `delete`, `again`, `batch` and `publish` (of a step or `--to`) make steps. `publish-queue request` is synced to git like them but is not one of them. Each ends, with or
without `--json`, with one line:

```
step <id>: <folder>
```

`<id>` is the document's current step after the command. `<folder>` is the step's folder relative to the workspace
root (`<docs>/<doc>/build/<id>`; `<docs>/<doc>/recipe` for `seed`), or absolute when the documents folder is outside
the root. The line is printed on exit 0 and 1. With `--json` the same facts are the keys `doc`, `step` and `path`.
When `git.sync` is `auto`, `commit` (the sha) and `pushed` are there too. A push that did not happen is also in
`warnings`.
While `dockitchen serve --single-user` runs on the workspace, the line `open: <link>` comes just before
`step <id>: <folder>`, and `--json` adds `url` (the same link, which opens the app on that step). With no server running
neither is there.

## Every command's keys

Each shape has a JSON Schema file in the package, `src/dockitchen/schemas/json/<file>`; the file `error.json` is the
error object's. The table lists the keys each command adds to the envelope (a native shape has no envelope).

| Command | Schema file | Keys |
| --- | --- | --- |
| `add` | `add.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `add-image` | `add-image.json` | `doc`, `step`, `path`, `url`, `image` (the stored file), `commit`, `pushed` |
| `make-image` | `make-image.json` | `doc`, `step`, `path`, `url`, `commit`, `pushed` |
| `remove-image` | `remove-image.json` | `doc`, `step`, `path`, `url`, `removed` (the image's id), `commit`, `pushed` |
| `revert` | `revert.json` | `doc`, `step` (the revert step), `path`, `url`, `reverts`, `reverted` (the paragraphs), `settled`, `unsettled`, `declined`, `reopened`, `commit`, `pushed` |
| `attribute` | `attribute.json` | `doc`, `attribution`: per step `step`, `run`, `model`, `state` (`done`, `failed`), `calls`, `error`, `changes` (`key`, `refs`) |
| `remove-slot` | `remove-slot.json` | `doc`, `step`, `path`, `url`, `removed` (the paragraph's id), `taken` (the sentences taken out), `text` (its new text), `commit`, `pushed` |
| `again` | `again.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `audit` | `audit.json` | `workspace`, `runs_code`, `hosts`, `notes` |
| `batch` | `batch.json` | `doc`, `step`, `path`, `calls`, `stop`, `created`, `failed`, `commit`, `pushed` |
| `branch` | `branch.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `canvas` | `canvas.json` | `path` |
| `canvases` | `canvases.json` | `docs` |
| `check-replay` | `check-replay.json` | `documents`, `differ` |
| `check-shape` | `check-shape.json` | `doc`, `step`, `problems` |
| `check-writer` | `check-writer.json` | `findings` |
| `checkout` | `checkout.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `ci` | `ci.json` | `items`, `pr` |
| `claim` | `claim.json` | `claim`, `commit`, `pushed` |
| `claims` | `claims.json` | `claims` |
| `clone` | `clone.json` | `root`, `name` |
| `comment add` | `comment-add.json` | `comment`, `commit`, `pushed` |
| `comment list` | `comment-list.json` | `comments` |
| `comment reply` | `comment-reply.json` | `comment`, `commit`, `pushed` |
| `comment resolve` | `comment-resolve.json` | `comment`, `commit`, `pushed` |
| `comment reopen` | `comment-reopen.json` | `comment`, `commit`, `pushed` |
| `commit` | `commit.json` | `sha`, `commit` (the same as `sha`), `pushed` |
| `connect git` | `connect-git.json` | `root`, `name` |
| `connect model` | `connect-model.json` | (none) |
| `delete` | `delete.json` | `doc`, `step`, `path`, `calls`, `stop`, `deleted`, `commit`, `pushed` |
| `diff` | `diff.json` | `a`, `b`, `diff`; with `--paragraphs`, `paragraphs` (each `para`, `kind`, `old`, `new`, `causes`); `untrusted`, `source` (0.7) for one step written in a pack's voice |
| `review-points` | `review-points.json` | `doc`, `step`, `points` (each with `settled`, among others), `picked`, `held` |
| `docs` | `docs.json` | `documents`: a list of rows: `name`, `template`, `main`, `current`, `published`, `claimed_by` (a row that could not be read in full adds `error`) |
| `doctor` | `doctor.json` | `checks` |
| `drop` | `drop.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `edit-to-revise` | `edit-to-revise.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `example add` | `example-add.json` | `template`, `doc`, `version`, `examples`, `commit`, `pushed` |
| `example remove` | `example-remove.json` | `template`, `doc`, `version`, `examples`, `commit`, `pushed` |
| `example suggest` | `example-suggest.json` | `best`, `since`, `docs` |
| `gdoc-export` | `gdoc-export.json` | `path`, `sha256` |
| `github-action` | `github-action.json` | `mode` |
| `graph` | `graph.json` | `path` |
| `human-review` | `human-review.json` | `comment`, `answer`, `step` (accept, changes), `change_comment` (changes) |
| `improve` | `improve.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `init` | `init.json` | `root`, `name` |
| `job cancel` | `job-cancel.json` | `job`, `status`, `dropped` |
| `job list` | `job-list.json` | `jobs` |
| `job result` | `job-result.json` | `doc`, `step`, `path`, `job`, `tool`, `status`, `started_at`, `finished_at`, `elapsed_s`, `progress`, `job_code` |
| `job status` | `job-status.json` | `job`, `tool`, `doc`, `status`, `started_at`, `finished_at`, `elapsed_s`, `step`, `path`, `progress`, `job_code`, `done_calls`, `estimate_calls`, `percent`, `left_s`, `phase`, `label`, `added_steps`, `ran_steps` |
| `keep-edit` | `keep-edit.json` | `doc`, `step`, `path`, `calls`, `dropped`, `stop`, `commit`, `pushed` |
| `leaks` | `leaks.json` | `hits` |
| `library` | `library.json` | `path` |
| `locks seed` | `locks-seed.json` | `path` |
| `loop` | `loop.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `meta-review` | `meta-review.json` | `picks`, `path`, `held` |
| `migrate` | `migrate.json` | `changed`, `refused`, `dry_run` |
| `new` | `new.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `org fetch` | `org-fetch.json` | `rev` |
| `org status` | `org-status.json` | `name`, `repo`, `rev`, `path`, `root`, `override`, `head`, `warning`, `error`, `shadowed` |
| `org update` | `org-update.json` | `rev` |
| `pack add` | `pack-add.json` | `preview`, `added`, `entry` |
| `pack approve` | `pack-approve.json` | `request`, `approved`, `approved_by`, `entry` |
| `pack check` | `pack-check.json` | `path`, `name`, `ok`, `problems` |
| `pack new` | `pack-new.json` | `name`, `folder`, `files`, `took_out`, `notes`, `leaks`, `problems`, `ok`, `saved`, `commit` |
| `pack share` | `pack-share.json` | `name`, `repo`, `branch`, `tag`, `commit`, `changed`, `record_commit`, `entry`, `entry_path`, `pr`, `notes`, `problems` |
| `pack decline` | `pack-decline.json` | `request`, `declined` |
| `pack list` | `pack-list.json` | `packs`, `requests` |
| `pack remove` | `pack-remove.json` | `name`, `used_by`, `removed`, `removed_by`, `entry` |
| `pack request` | `pack-request.json` | `request`, `pending` |
| `pack update` | `pack-update.json` | `packs`, `updated` |
| `pack use` | `pack-use.json` | `doc`, `name`, `from_commit`, `to_commit`, `changed`, `moved`, `stale`, `model_calls`, `commit` |
| `plugin check` | `plugin-check.json` | `name`, `problems`, `notes` |
| `plugin new` | `plugin-new.json` | `path`, `kind`, `name`, `files` |
| `plugins` | `plugins.json` | `plugins`, `shadowed`, `refused` |
| `prune` | `prune.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `publish-queue process` | `publish-queue-process.json` | a list: `file`, `doc`, `target`, `status`, and more as they apply |
| `publish-queue request` | `publish-queue-request.json` | `file`, `doc`, `target`, `step`, `doc_sha`, `saved_with`, `commit`, `pushed` |
| `publish` | `publish.json` | `file`, `doc`, `target`, `status`, `step`, `path`, `calls`, `stop`, `record`, `commit`, `pushed` |
| `replay` | `replay.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed`; the plan (no `--yes`) also `steps`, the steps it would run |
| `retarget` | `retarget.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed` |
| `run` | `run.json` | `doc`, `step`, `path`, `calls`, `stop`, `commit`, `pushed`, and `untrusted`, `source` (0.7) for a step written in a pack's voice |
| `save-template` | `save-template.json` | `template`, `version`, `commit`, `pushed` |
| `search` | `search.json` | `words`, `kind`, `results`, `indexes` |
| `set-inputs` | `set-inputs.json` | `doc`, `step`, `path`, `seed_changed`, `stale` |
| `site build` | `site-build.json` | `pages`, `out` |
| `site check` | `site-check.json` | `ok`, `problems`, `unchecked` |
| `site workflow` | `site-workflow.json` | (none) |
| `status` | `status.json` | `doc`, `current`, `main`, `steps`, `placeholders`, `image_maker`, `image_maker_params`, `problems` |
| `sync` | `sync.json` | `branch`, `pulled`, `pushed`, `ahead`, `behind` |
| `template adopt` | `template-adopt.json` | `doc`, `step`, `path`, `template`, `version`, `mode`, `from`, `stale`, `replay_calls`; `--plan`: `plan: true` and no `step` |
| `template apply-edit` | `template-apply-edit.json` | `template`, `version`, `commit`, `pushed`, `changed`, `files`, `push_error`, `note`, `rebuilt`, `switch` |
| `template backfill` | `template-backfill.json` | `csv`, `rows`, `adopted` |
| `template diff` | `template-diff.json` | `doc`, `template`, `version`, `latest_version`, `changed` |
| `template list` | `template-list.json` | a list of rows: `name`, `label`, `version`, `extends`, `description`, `calls`, `destinations`, `documents` (a row that failed to load: `name`, `error`) |
| `template repick` | `template-repick.json` | (none) |
| `template rule` | `template-rule.json` | `template`, `version`, `commit`, `pushed`, `changed`, `files`, `push_error`, `note`, `rebuilt`, `switch` |
| `template show` | `template-show.json` | `name`, `label`, `description`, `version`, `extends`, `template`, `files`, `sources`, `destinations`, `calls`, `documents` |
| `template upgrade` | `template-upgrade.json` | `doc`, `template`, `version`, `upgraded` |
| `test` | `test.json` | `cases`, `failed`; with `--live`, `live` instead |
| `think` | `think.json` | `kind`, `items` (`suggest-template`: at most two `{template, reason}`; `angles`: four `{title, why}`; `questions`: four questions; `reader`: one paragraph; `outline`: five to seven headings) |
| `trust approve` | `trust-approve.json` | `approved` (each `sha256`, `kind`, `name`, `source`, `path`), `refused` (each `path`, `reason`) |
| `trust forget` | `trust-forget.json` | `forgot` |
| `trust list` | `trust-list.json` | `items`: `sha256`, `kind`, `name`, `source`, `path`, `status` (`approved` or `pending`) |
| `unclaim` | `unclaim.json` | `doc`, `commit`, `pushed` |
| `unpublish` | `unpublish.json` | `doc`, `step`, `path`, `target`, `record` (`status`, `path`, `url`, and `pushed`, `site_commit`, `branch` when pushed), `commit`, `pushed` |
| `view` | `view.json` | (none) |
| `workspace add` | `workspace-add.json` | `name`, `path` |
| `workspace list` | `workspace-list.json` | `config`, `current`, `workspaces` |
| `workspace remove` | `workspace-remove.json` | `name`, `path` |
| `workspace use` | `workspace-use.json` | `name`, `path` |
| `workspace` | `workspace.json` | `version`, `root`, `docs`, `state`, `requires`, `git`, `org`, `org_root` |

## When nothing was committed

The `commit` key says "no commit" in three ways, kept as they are so existing scripts keep working:

- Left out: the step-making commands (`new`, `add`, `run`, `publish`, `batch`, `delete` and the rest) and
  `publish-queue request` have `commit` only when `git.sync` is `auto` and they made one.
- `null`: `comment add|reply|resolve|reopen`, `claim`, `unclaim` and `commit` (also `sha`) when the workspace is not in a git
  repo or nothing changed.
- `""` (empty): `save-template`, `example add|remove`, `template apply-edit` and `template rule` when they did not
  commit; their `commit` is a short sha when they did.

`tests/test_json_schemas.py` runs every command with `--json` on the fake model and checks its output against its
schema file, so the files and the commands cannot drift apart.
