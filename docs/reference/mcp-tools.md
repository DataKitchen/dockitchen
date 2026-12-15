# MCP tools

`dockitchen mcp` serves the workspace to an MCP client over stdin and stdout (see [`dockitchen mcp`](commands.md#dockitchen-mcp)
and [Using it from AI tools](../how-to/use-it-from-ai-tools.md)). It has 29 tools. Each one runs a
`dockitchen` command with `--json` and answers that command's JSON object, as text and as `structuredContent`. A tool
that fails answers `isError: true` and the error object `{"error": "...", "code": 2}`. Only an unknown tool or a
malformed request is a JSON-RPC error.

## Tools

An argument with no "(optional)" is required. The last column says how the tool answers: at once, or by starting a
[background job](#background-jobs).

| Tool | What it does | Arguments | Command | Answers |
| --- | --- | --- | --- | --- |
| `workspace` | The workspace: its root, documents folder, version and settings. | none | `dockitchen workspace` | at once |
| `list_documents` | Every document: its template, main and current step, published targets, claim. | none | `dockitchen docs` | at once |
| `status` | A document's steps, which are stale, and which is current. | `doc` | `dockitchen status <doc>` | at once |
| `list_templates` | The templates a new document can start from. | none | `dockitchen template list` | at once |
| `show_template` | A template's inputs, steps and review panel. | `template` | `dockitchen template show <template>` | at once |
| `diff` | The change a step made (against the step before it), or the difference between two steps. | `doc`, `a`, `b` (optional) | `dockitchen diff <doc> <a> [<b>]` | at once |
| `review_points` | A review step's numbered points: who made each, its number, severity, text, and whether the meta-reviewer picked it. Read them to choose what `apply_points` applies. | `doc`, `step` | `dockitchen review-points <doc> <step>` | at once |
| `new_document` | Start a new document from a template, with the template's inputs. | `doc`, `template`, `inputs` (optional) | `dockitchen new <doc> --template <template>` | at once |
| `draft` | Draft the whole document from an instruction: adds a draft step and runs it as a background job (returns a job id; poll job_status, then read job_result). | `doc`, `instruction` | `dockitchen add <doc> draft --scope document, then run` | starts a job |
| `run_step` | Run (or re-run) one step as a background job. | `doc`, `step`, `no_review` (optional) | `dockitchen run <doc> <step>` | starts a job |
| `review` | Have the review panel read the whole document: adds a review step and runs it as a background job. | `doc`, `after` (optional), `reviewers` (optional) | `dockitchen add <doc> review --scope document, then run` | starts a job |
| `apply_points` | Apply chosen review points: adds an apply-review step from a review step and runs it as a background job. Take the points from `review_points`. | `doc`, `review_step`, `points` | `dockitchen add <doc> apply-review --from-review <review_step>, then run` | starts a job |
| `branch` | Try versions from a step (each from its own instruction), then review or loop them and pick one. yes: false shows the plan; yes: true runs it as a background job. | `doc`, `step`, `versions` (optional), `then` (optional), `pick` (optional), `resume` (optional), `yes` | `dockitchen branch <doc> <step>` | job with `yes: true` |
| `loop` | Review and revise from a step until a condition holds. yes: false shows the plan; yes: true runs it as a background job. | `doc`, `step`, `until`, `max_rounds` (optional), `panel` (optional), `yes` | `dockitchen loop <doc> <step> --until <until>` | job with `yes: true` |
| `replay` | Re-run a step and everything after it. yes: false shows the plan; yes: true runs it as a background job. | `doc`, `step`, `stale_only` (optional), `yes` | `dockitchen replay <doc> <step>` | job with `yes: true` |
| `pick_version` | Make a step or a named version the document's current one. | `doc`, `version` | `dockitchen checkout <doc> <version>` | at once |
| `add_image` | Put an image you have into the document at the target: its bytes (`data`, base64) or an https `url`. No model call; an edit step puts it in the current draft at once. | `doc`, `target`, `alt`, `caption` (optional), `where` (optional), `step` (optional), `filename` (optional, ignored), and one of `url` or `data` | `dockitchen add-image <doc> --target <target> (--file \| --url)` | at once |
| `make_image` | Have the document's image maker draw an image from a description and put it at the target: adds the maker's step and runs it as a background job. | `doc`, `target`, `description`, `where` (optional), `step` (optional) | `dockitchen make-image <doc> --target <target>, then run` | starts a job |
| `remove_image` | Take an image (or a Missing image placeholder) out of the document: an edit step with no model call, at once. A text paragraph is refused; the image's file stays. | `doc`, `target`, `step` (optional) | `dockitchen remove-image <doc> --target <target>` | at once |
| `request_publish` | Ask for a publish: the request is pinned to a step and processed by the publish server. | `doc`, `target` (optional), `step` (optional), `settings` (optional) | `dockitchen publish-queue request <doc> [<target>]` | at once |
| `comment_add` | Comment on a document (or a request: someone is asked to act). | `doc`, `body`, `step` (optional), `target` (optional), `quote` (optional), `request` (optional), `assign` (optional), `due` (optional) | `dockitchen comment add <doc>` | at once |
| `comment_list` | List comments: open ones by default. | `doc` (optional), `all` (optional), `resolved` (optional), `assigned_to` (optional), `requests` (optional) | `dockitchen comment list` | at once |
| `comment_reply` | Reply to a comment. | `doc`, `id`, `body` | `dockitchen comment reply <doc> <id>` | at once |
| `comment_resolve` | Mark a comment resolved. | `doc`, `id`, `note` (optional) | `dockitchen comment resolve <doc> <id>` | at once |
| `claim` | Claim a document: tell others you are working on it. | `doc`, `note` (optional), `hours` (optional), `force` (optional) | `dockitchen claim <doc>` | at once |
| `unclaim` | Remove a claim on a document. | `doc`, `force` (optional) | `dockitchen unclaim <doc>` | at once |
| `claims` | Every claim in the workspace. | none | `dockitchen claims` | at once |
| `job_status` | A background job's status (running, done, failed or lost) and its last log lines. | `job` | `dockitchen job status <job>` | at once |
| `job_result` | A finished job's result: the JSON object of its last command (its step, path, lines). | `job` | `dockitchen job result <job>` | at once |

Arguments in more detail:

- `apply_points` `points` is the text of the chosen points, one per line: the `text` of what `review_points` answers for
  `review_step`.
- `new_document` `inputs` is an object of the template's inputs (`show_template` lists them).
- `branch` `versions` is a list of `{name, instruction}`; `then` is `review` (the default), `none` or
  `loop:<until>[:<rounds>]`; `pick` is `human` or `judge`.
- `loop` `until` is `ai_score<X`, `score>=N[:rubric]` or `no_high_points`.
- `request_publish` `settings` is an object of publish settings such as `slug`, `description` and `tags`.
- `comment_add` `request: true` needs `assign`, a list of people.

- `remove_image` `target` is the image's id (`p3`, `img:hero`); `step` works as below. It answers the edit step
  and `removed`.
- `add_image` and `make_image` `target` is a paragraph id such as `p3` (the image goes after it) or an image or
  placeholder id such as `img:hero` (the image replaces it); `where` (`after` or `replace`) overrides that. `step` is
  the draft you looked at: when it is no longer the current one the tool is refused ("the draft changed") and nothing
  changes.
- `add_image` takes exactly one of `url` (an https address, at most 2048 characters, that resolves only to public
  addresses) and `data` (the image file as base64: a PNG, JPEG, WebP or GIF of at most 10 MB; SVG is refused). Line
  breaks and a `data:image/...;base64,` prefix in `data` are fine. `filename` may be given and is ignored: the type
  is sniffed from the bytes. Bad base64, an image over the limit, or both or neither of `url` and `data` is refused
  naming the field. For a big picture `url` is the practical route: base64 makes the message a third larger. `alt` and
  `caption` go to the command through files. It answers the edit step (`step`, `path`) and `image`, the stored file
  under `images/out/`.
- `make_image` runs the document's image maker: the template's `image_maker`, else `defaults.image_maker` in the
  workspace file or org pack (`status` shows it as `image_maker`). A document with none fails the job with "this
  document has no image maker". One run may make up to the maker's `max_calls` model calls. A maker from the
  workspace or an org pack runs only once approved ([`dockitchen trust`](commands.md#dockitchen-trust-approve)); an unapproved
  one fails the job with `unapproved code: ...`, which names the `dockitchen trust approve` command, as any job does.
  See [Make an image maker](../how-to/write-a-step.md#make-an-image-maker).

## Background jobs

A step-making tool starts a job and answers `{job, status, doc, estimate_calls, next}` at once. `draft`, `run_step`,
`review`, `apply_points` and `make_image` always start one. `branch`, `loop` and `replay` start one when `yes` is
`true`; with `yes: false` they answer the plan (what would run, how many model calls) and change nothing. Show the
plan to the person and wait for their yes before you call again with `yes: true`.

Then call `job_status` with the job's id until `status` is not `running`: `done` (the last command exited 0 or 1),
`failed` (a command exited 2) or `lost` (the job's process stopped before it finished). Call `job_result` for the
last command's object: its `step`, `path` and `lines`. `estimate_calls` is `null`: a job does not run the plan first.

- One job at a time runs on a document. Starting another is refused, and the error names the first job.
- `pick_version`, `new_document`, `add_image` and `remove_image` wait for a job on the document: they are refused, naming the job, until it has
  finished.
- Jobs live in `.dockitchen/jobs/` under the workspace root. The folder ignores itself, so git never shows it.
- A job needs a local disk. A network or synced folder (a network share, a cloud-synced folder) can break the lock
  that keeps a job's files safe. Keep the workspace on the machine's own disk.

## Arguments are data

A client may pass any text, so the server treats every argument as data:

- A name (a document, template, step, version, comment id, target or reviewer) must match its pattern. None of them
  can start with `-`, so none can be taken for an option. A document and a template are lowercase letters, digits
  and dashes; a step is an id such as `s001` or `s202612121530-ab12`, or `seed`.
- Free text (an instruction, review points, a comment body, template inputs, a branch version's instruction) goes
  to the command through a file, never through a shell.
- A note, a quote or a publish setting may not hold `{step}` or `{file:`, which a job replaces in its commands.
- A refused argument is an `isError` result that names the field, such as `arguments.doc: '--yes' does not match
  ^[a-z0-9][a-z0-9-]*$`. Nothing has run.

Outside a workspace the server starts and lists its tools; each tool then answers `no workspace: <why>`.

## Git and notifications

A tool that makes steps, comments or claims behaves as the command does when a person runs it. With
`git.sync: auto` it pulls, commits its own files and pushes. A comment or a claim is always committed. A
[`notify:`](workspace-file.md#notify) rule sends its message as usual. The server sets nothing to turn these off.
