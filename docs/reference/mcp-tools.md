# MCP tools

`dockitchen serve` serves its workspace to MCP clients over streamable HTTP at `<public_url>/mcp` (on a single-user
server on this computer, `http://127.0.0.1:8765/mcp`). A client signs in with OAuth, or sends a personal access token
as its bearer; see [Use it from Claude Code](../how-to/use-it-from-ai-tools.md). Each tool runs a `dockitchen` command
with `--json` and answers that command's JSON object, as text and as `structuredContent`. A tool that fails answers
`isError: true` and the error object `{"error": "...", "code": 2}`. Only an unknown tool or a malformed request is a
JSON-RPC error.

Every result on a server also carries `instance` (the server's instance name) and `tool_set`, a 12-digit fingerprint
of the tools the server lists to everyone (names and argument schemas; a tool's own description is left out, but
its arguments' descriptions are inside the schema and count). The server's MCP instructions name the tool set they
were sent with, and `workspace` adds `tools`, the names the server offers this caller. A `tool_set` that differs from the instructions', or a name in `tools` the client did not list, means the
server was upgraded after the client loaded its tools: the client has to reconnect (Claude Code: `/mcp`, then
Reconnect). A restart ends every MCP session, so a request on a session id from before answers 404 and the client has
to initialize again, as the Streamable HTTP transport requires.

## Tools

The table is the server's own `tools/list`, written by `scripts/build_mcp_docs.py`. A write on an existing document
requires its `version`; see [Document versions](#document-versions).

<!-- BEGIN tools: written by scripts/build_mcp_docs.py from the server's tools/list; do not edit by hand -->
It has 43 tools. An argument with no "(optional)" is required. "Reads only" is the tool's `readOnlyHint`. The last column says how the tool answers: at once, or by starting a [background job](#background-jobs).

| Tool | What it does | Arguments | Reads only | Answers |
| --- | --- | --- | --- | --- |
| `workspace` | The workspace: its root, documents folder, version and settings. | none | yes | at once |
| `list_documents` | Every document: its template, main and current step, published targets, claim. | none | yes | at once |
| `status` | A document's steps, which are stale, and which is current. | `doc` | yes | at once |
| `open_document` | Get a link to the whole document, rendered with its images. | `doc`, `step` (optional) | yes | at once |
| `list_templates` | The templates a new document can start from. | none | yes | at once |
| `show_template` | A template's inputs, steps and review panel. | `template` | yes | at once |
| `diff` | The change a step made (against the step before it), or the difference between two steps. | `doc`, `a`, `b` (optional), `paragraphs` (optional) | yes | at once |
| `review_points` | A review step's numbered points: for each, who made it, its number, severity, its text, whether the meta-reviewer picked it, and settled: true when a revert on the current version took it back (it stays out: do not apply it again unless the person asks). | `doc`, `step` | yes | at once |
| `new_document` | Start a new document from a template, with the template's inputs. | `doc`, `template`, `inputs` (optional), `voice` (optional) | no | at once |
| `draft` | Draft the whole document from an instruction: adds a draft step and runs it as a background job (returns a job id; poll job_status, then read job_result). | `doc`, `instruction`, `voice` (optional), `version` | no | starts a job |
| `run_step` | Run (or re-run) one step as a background job. | `doc`, `step`, `no_review` (optional), `version` | no | starts a job |
| `review` | Have the review panel read the whole document: adds a review step and runs it as a background job. | `doc`, `after` (optional), `reviewers` (optional), `version` | no | starts a job |
| `apply_points` | Apply chosen review points: adds an apply-review step from a review step and runs it as a background job (returns a job id; poll job_status, then read job_result). | `doc`, `review_step`, `points`, `version` | no | starts a job |
| `edit` | Change one paragraph of the document. | `doc`, `version`, `paragraph`, `text`, `on_conflict` (optional) | no | starts a job |
| `edit_many` | Change several paragraphs of the document in one step: use it, not `edit`, for two or more paragraph changes. | `doc`, `version`, `edits`, `on_conflict` (optional) | no | starts a job |
| `rebuild` | Rebuild the document from its comments: a revise step that makes the changes the open comments ask for (all of them, or the ones named in `comments`), then those comments are resolved. | `doc`, `version`, `comments` (optional) | no | starts a job |
| `branch` | Try versions from a step (each from its own instruction), then review or loop them and pick one. | `doc`, `step`, `versions` (optional), `then` (optional), `pick` (optional), `resume` (optional), `yes`, `version` | no | job with `yes: true` |
| `loop` | Review and revise from a step until a condition holds. | `doc`, `step`, `until`, `max_rounds` (optional), `panel` (optional), `yes`, `version` | no | job with `yes: true` |
| `replay` | Re-run a step and everything after it. | `doc`, `step`, `stale_only` (optional), `yes`, `version` | no | job with `yes: true` |
| `pick_version` | Make a step or a named version the document's current one. | `doc`, `version`, `document_version` | no | at once |
| `image_upload` | Get a short-lived, single-use link to send a picture on this machine to the server with one curl command, so its bytes never pass through you: answers the upload id and the exact curl command (replace FILE with the picture's path, keep the @). | `doc` | no | at once |
| `add_image` | Put an image you have into the document at the target: give an upload id from image_upload (a file on this machine), a public https url, or, for very small images only, its bytes (data, base64). | `doc`, `target`, `alt`, `caption` (optional), `where` (optional), `step` (optional), `url` (optional), `data` (optional), `upload` (optional), `filename` (optional), `version` | no | at once |
| `make_image` | Have the document's image maker draw an image from a description and put it in the document at the target, as the app's Make image does: adds the maker's step and runs it as a background job (returns a job id; poll job_status, then read job_result). | `doc`, `target`, `description`, `where` (optional), `step` (optional), `version` | no | starts a job |
| `remove_image` | Take an image (or a Missing image placeholder) out of the document, as the app's Remove image does: an edit step with no model call, at once (answers its step, path and removed). | `doc`, `target`, `step` (optional), `version` | no | at once |
| `revert` | Take back changes a step made, as the app's Revert paragraph and Revert whole step do: one new revert step with no model call, at once (answers its step and what it reverted). | `doc`, `step`, `paragraphs` (optional), `all` (optional), `version` | no | at once |
| `request_publish` | Publish the document at once, live unless the settings, the destination or the template say draft: true. | `doc`, `target` (optional), `step` (optional), `settings` (optional), `version` | no | starts a job |
| `unpublish` | Take the document off a destination; its file is kept (a website page gets draft: true). | `doc`, `target`, `head` (optional) | no | starts a job |
| `request_pack` | Ask for a content pack (reviewers, voices, templates as Markdown and YAML) to be added, updated or removed. | `action`, `pack`, `ref` (optional), `name` (optional) | no | at once |
| `comment_add` | Comment on a document (or a request: someone is asked to act). | `doc`, `body`, `step` (optional), `target` (optional), `quote` (optional), `request` (optional), `assign` (optional), `due` (optional) | no | at once |
| `request_review` | Ask a person to review the document before it is published live to a destination. | `doc`, `reviewer`, `to`, `due` (optional), `note` (optional), `settings` (optional) | no | at once |
| `reviews_waiting` | The review requests waiting for the user (for_you) and those the user asked (asked_by_you): document, destination, who asked, who reviews, due date. | none | yes | at once |
| `review_cancel` | Cancel a review request the user asked: the post is no longer held for it. | `doc`, `id` | no | at once |
| `review_move` | Ask someone else to do a review the user asked for (the request stays open). | `doc`, `id`, `reviewer` | no | at once |
| `comment_list` | List comments: open ones by default. | `doc` (optional), `all` (optional), `resolved` (optional), `assigned_to` (optional), `requests` (optional) | yes | at once |
| `comment_reply` | Reply to a comment. | `doc`, `id`, `body`, `version` (optional) | no | at once |
| `comment_resolve` | Mark a comment resolved. | `doc`, `id`, `note` (optional), `outcome` (optional), `version` (optional) | no | at once |
| `comment_reopen` | Try a resolved comment again (the app's "Try again…"): open it again with a hint, what to do differently this time. | `doc`, `id`, `hint`, `version` | no | at once |
| `claim` | Claim a document: tell others you are working on it. | `doc`, `note` (optional), `hours` (optional), `force` (optional), `version` (optional) | no | at once |
| `unclaim` | Remove a claim on a document. | `doc`, `force` (optional), `version` (optional) | no | at once |
| `claims` | Every claim in the workspace. | none | yes | at once |
| `job_status` | A background job's status (running, done, failed or lost), its last log lines, and while it runs its `phase` in plain words ("Reviewing (2 of 3)", "Applying 4 points") and progress. | `job` | yes | at once |
| `job_result` | A finished job's result: the JSON object of its last command (its step, path, lines). | `job` | yes | at once |
| `job_cancel` | Cancel a queued or running background job: a queued one never runs; a running one is stopped and the steps it had not finished are dropped. | `job` | no | at once |
<!-- END tools -->

Arguments in more detail:

- `apply_points` `points` is the text of the chosen points, one per line: the `text` of what `review_points` answers for
  `review_step`.
- `new_document` `inputs` is an object of the template's inputs (`show_template` lists them).
- `new_document` and `draft` `voice` is a writer voice, `writers/<name>`: the voice the document is written in from
  then on. Without it, `new_document` uses the person's favorite voice (Settings, **Your voice**), else the template's,
  else the workspace's default. A template with `voice_locked: true` refuses any other voice (`show_template` says
  "locked"). Each writing step records the voice it used (`persona`) and where it came from (`voice_from`: `document`,
  `favorite`, `template`, `locked` or `workspace`).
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
- `add_image` takes exactly one of `upload` (the id `image_upload` answered, once its curl command has sent the file),
  `url` (an https address, at most 2048 characters, that resolves only to public addresses) and `data` (the image
  file as base64, for very small images only: a request to the MCP is at most 1 MB). The image is a PNG, JPEG, WebP or
  GIF of at most 10 MB, by its bytes; SVG is refused. Line breaks and a `data:image/...;base64,` prefix in `data` are
  fine. `filename` may be given and is ignored: the type is sniffed from the bytes. Bad base64, an image over the
  limit, or more or none of `upload`, `url` and `data` is refused naming the field. `alt` and
  `caption` go to the command through files. It answers the edit step (`step`, `path`) and `image`, the stored file
  under `images/out/`.
- `image_upload` is how a picture on the agent's machine reaches the server without passing through the model. It
  answers `upload` (an id), `url` (`<public_url>/mcp/upload/<id>`), `expires_in_s` (600) and `curl`, the exact command
  that sends a file there: replace `FILE` with the picture's path, keep the `@`. The command sends the single-use token
  in the `X-DocKitchen-Upload-Token` header, never in the URL, so no access log records it; the upload route takes no
  session and no MCP token, only that one. The link is tied to the signed-in person and that one document, lasts 10
  minutes and sends one file; the server checks the bytes as `add_image` does (10 MB; PNG, JPEG, WebP or GIF; no SVG).
  Then `add_image` with `upload: <id>` puts it in: someone else, or another document, is refused, and once the image
  is in the upload is gone (a refused add keeps it for another try until it expires). Unused uploads are deleted. A
  person has at most 5 links waiting. It needs an agent that can run a command; a chat-only client uses `url`, or the
  web app's **Image** button.
- `make_image` runs the document's image maker: the template's `image_maker`, else `defaults.image_maker` in the
  workspace file or org pack (`status` shows it as `image_maker`). A document with none fails the job with "this
  document has no image maker". One run may make up to the maker's `max_calls` model calls. A maker from the
  workspace or an org pack runs only once approved ([`dockitchen trust`](commands.md#dockitchen-trust-approve)); an unapproved
  one fails the job with `unapproved code: ...`, which names the `dockitchen trust approve` command, as any job does.
  See [Make an image maker](../how-to/write-a-step.md#make-an-image-maker).

## Admin tools

A team server gives an admin four more tools, for the accounts on the server (a single-user server, with its one
account, has none). They are admin-only: a user's
`tools/list` does not have them, and a user who calls one by name gets the error `<tool> needs the admin role`, which
the audit log records as `denied`. The role is read from the database on every call, so a role change counts from the
next call. Each tool does what the Admin page's button does, with the same rules (the last admin cannot be disabled
or deleted, nor can your own account) and the same audit row naming you and the account. `account` is the account's
user id or its email.

<!-- BEGIN admin tools: written by scripts/build_mcp_docs.py from server/mcp_admin.py; do not edit by hand -->
An admin's `tools/list` adds these 4, so an admin sees 47 tools. Everyone else sees none of them, and calling one is refused and audited as `denied`.

| Tool | What it does | Arguments | Reads only | Answers |
| --- | --- | --- | --- | --- |
| `admin_list_accounts` | List the server's accounts (admin only): each one's user id, email, name, sign-in method, role, state (pending, active or disabled), who approved it, when it last signed in and how many live tokens it has. | `state` (optional) | yes | at once |
| `admin_approve_request` | Approve a pending request to join (admin only): the account becomes an active user, approved by you. | `account`, `user_id` (optional) | no | at once |
| `admin_disable_account` | Disable an account (admin only): it can no longer sign in, and its sessions, personal access tokens and OAuth tokens end at once. | `account` | no | at once |
| `admin_delete_account` | Delete an account (admin only), once the person confirms: its sessions and tokens go with it; the audit log and its jobs keep its user id. | `account`, `confirm_token` (optional) | no | at once |
<!-- END admin tools -->

`admin_delete_account` deletes only once the person confirms. A client that supports form elicitation shows them the
question, a checkbox checked by default; declining, or clearing the box, deletes nothing. Any other client gets an
`isError` result saying `Confirmation required. Nothing was deleted.`, the question, and a token: show the question to
the person and, only if they say yes, call again with the same arguments and `confirm_token` set to that token. A
token works once, for that account and that admin, for 5 minutes, and only while the account's role and state are as
they were when it was issued.

## Document versions

A write on an existing document names the document's **version**: its `main` step, which
`status` reports as `main` and every result about a document carries as `version`. `comment_add` and `new_document`
take none. A write whose version is not the current one is refused, changing nothing: `this document changed since
your last read (<name>'s <action> at <time>); read it again`. `pick_version` already has a `version` (what to pick), so
it names the document's version as `document_version`. `claim`, `unclaim`, `comment_reply` and `comment_resolve`
change no text and never need one; they take it, and check it when given. `comment_reopen` changes no text either,
but needs it: its hint is about the change the person read.

`edit` is checked per paragraph. `version` is the step the paragraph was read at. When that paragraph is the same in
the current draft, the edit applies to the current draft even though other paragraphs have changed since. When it
changed, or is gone, nothing is written and the answer is

```json
{"conflict": true, "paragraph": "p12", "current_text": "...", "base_text": "...", "version": "s...", "line": "p12 changed while you were editing; read it again"}
```

with `current_text` `null` for a paragraph that is gone and `base_text` the paragraph as it was at `version`'s base step (`null` if it was not there). It is a result, not an error: read the paragraph again and
decide.

`edit_many` (0.7) does the same for several paragraphs in one call: `edits` is a list of `{paragraph, text}` (at most
50, each paragraph once; an `img:` id is fine). Every entry is checked as `edit` checks one. When none conflicts, they
are written as one edit step and run as one job. When any does, nothing is written and the answer lists each:

```json
{"conflict": true, "conflicts": [{"paragraph": "p12", "current_text": "...", "base_text": "...", "line": "p12 changed while you were editing; read it again"}], "version": "s..."}
```

Send the same batch again with `on_conflict`, a map from each conflicting paragraph to `keep` (apply this text anyway),
`take` (keep the current text: the entry is dropped) or `comment` (a comment asking for the change, on the paragraph or
its `offer.comment_on`). Until every conflict has a choice nothing is written; entries that do not conflict apply as
usual. The job's answer adds `taken` and `comments` (`{paragraph, comment, target}`) when there are any; when every
entry was taken or turned into a comment, no job starts and the answer is just those and `version`.

## Background jobs

A step-making tool starts a job and answers `{job, status, doc, estimate_calls, next}` at once. `draft`, `run_step`,
`review`, `apply_points`, `edit`, `edit_many`, `rebuild`, `make_image` and `request_publish` (on a server) always start one. `branch`, `loop` and `replay` start one when `yes` is
`true`; with `yes: false` they answer the plan (what would run, how many model calls) and change nothing. Show the
plan to the person and wait for their yes before you call again with `yes: true`.

Then call `job_status` with the job's id until `status` is neither `queued` nor `running`: `done` (the last command exited 0 or 1),
`failed` (a command exited 2) or `lost` (the job's process stopped before it finished). Call `job_result` for the
last command's object: its `step`, `path` and `lines`. `estimate_calls` is `null`: a job does not run the plan first.

- One job at a time runs on a document. Starting another answers that the document is busy, names the first job, and
  starts nothing.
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
- Free text (an instruction, review points, a comment body, a `comment_reopen` hint, template inputs, a branch
  version's instruction) goes to the command through a file, never through a shell.
- A note, a quote or a publish setting may not hold `{step}` or `{file:`, which a job replaces in its commands.
- A refused argument is an `isError` result that names the field, such as `arguments.doc: '--yes' does not match
  ^[a-z0-9][a-z0-9-]*$`. Nothing has run.

Every tool works on the server's own workspace (its config's `workspace:`) and nothing outside it.

## Git and notifications

A tool that makes steps, comments or claims behaves as the command does when a person runs it. With
`git.sync: auto` it pulls, commits its own files and pushes. A comment or a claim is always committed. A
[`notify:`](workspace-file.md#notify) rule sends its message as usual. The server sets nothing to turn these off.
