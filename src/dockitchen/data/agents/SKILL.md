---
name: dockitchen
description: Drive DocKitchen, the replayable document engine behind the `dockitchen` command, from chat. Use this when the user says "new doc", "draft it", comments on a paragraph or heading ("p1 is too slow"), asks to rewrite something, says "have the reviewers look at", "apply engineer 2 and buyer 1", "go back to sN", "try a version that...", "loop this until the AI score is under 0.3", "make a shorter cut", "pick the short version", "replay", "prune", "publish", names a document in the workspace's documents folder, or asks to do from chat anything a DocKitchen canvas or Library button does. Maps each request to dockitchen commands, shows diffs and reviews, and asks before anything expensive or destructive.
---

# DocKitchen

DocKitchen builds a document through recorded steps. The user talks; you turn each request into one step file and run
it. Every command is `dockitchen <command> ...`, run from inside the workspace (the folder that holds
`dockitchen.workspace.yaml`, or any folder below it).

## Before anything

Run `dockitchen workspace --json` once at the start of a session. This skill is version 0.3.0.

- If the shell says `dockitchen` is not found, tell the user to install it with
  `uv tool install git+https://github.com/DataKitchen/dockitchen@v0.3.0` (or `uv tool install --editable <path>` for a
  local checkout), and stop. The repo is private: if git asks for credentials, run `gh auth setup-git` first.
- If its `version` is not this skill's version, tell the user both versions and how to bring them in line:
  `uv tool install --force git+https://github.com/DataKitchen/dockitchen@v<version>` for the command, and
  `claude plugin marketplace update dockitchen` then `claude plugin update dockitchen@dockitchen` (and a restart) for
  this skill. The workspace may pin its own copy as well (its rules say where). Ask whether to go on before doing
  anything else.
- With no workspace (it says there is no `dockitchen.workspace.yaml`): run `dockitchen workspace list`, then offer
  `dockitchen connect git`, which names a workspace in a folder (`--here`, `--path`), clones one (`--url`) or makes
  a new one (`--new`). Or the user can `cd` into a workspace, pass `--workspace <name|path>`, set
  `DOCKITCHEN_WORKSPACE`, or `dockitchen workspace use <name>`. Stop until there is one.
- Its `docs` is the documents folder (`<docs>` below): each document in `<docs>/<doc>/`, plus `templates/`,
  `personas/` and `destinations/`. Its `state` (`<state>` below) holds the canvas and Library links and the Library
  page. `site_repo` is the website repo the website publishers write into.
- If `agent_rules` is set, read that file and follow it; its rules win over this skill. Below, "the workspace's
  rules" means that file. Where it says nothing, ask the user. If `agent_rules` is set but the file does not exist,
  tell the user the path, and ask before doing anything that commits, pushes or publishes.

## First run

With no workspace (`dockitchen workspace list` is empty too), offer the example workspace first:
`dockitchen clone example-site` clones DataKitchen/example-site into `~/example-site` and names it. It is private
until DocKitchen goes public; if the clone fails, say so and offer `dockitchen init <folder>`. Then walk through its
three documents in chat: `dockitchen status <doc>` on each, what each one shows (steps, reviews, picks), and
`dockitchen check-replay` to prove the recorded runs replay. Do not clone without the user's yes. The full tour is in
`docs/how-to/start-from-the-example.md`. When the user runs `dockitchen` with no workspace, the first run offers the
same clone and then writes a single-user server config for it and starts the app with
`dockitchen serve --config <it> --single-user` (port 8765; it asks for an owner account the first time).

## The app

`dockitchen serve --config <file> --single-user` serves the workspace as a local web app on 127.0.0.1 (the user signs
in at `http://127.0.0.1:<port>`) and serves the MCP at `/mcp` on the same port; the plugin's MCP entry reaches it at
`${DOCKITCHEN_URL:-http://127.0.0.1:8765}/mcp`. The old `app` and `mcp` commands are retired and only say so. A
user with two instances (two servers, each its own config, port and tools) gets the one `DOCKITCHEN_URL` names from
the plugin; tell them to add the second by hand under its own name
(`claude mcp add --transport http dockitchen-<instance> http://127.0.0.1:<port>/mcp`). While the app runs on this
workspace, a step-making command prints `open: <link>` (JSON `url`): give the user that link to look at the step. Code a workspace runs (python steps, plugins, `command` destinations) needs the
user's approval on their computer: `dockitchen audit` lists it without running it, `dockitchen trust list`,
`trust approve` and `trust forget` manage approvals, and an unapproved item makes a command exit 2 with "unapproved
code". Never approve for the user and never set `DOCKITCHEN_TRUST=all` yourself; ask. A destination that runs a
program (`how: command`) is published by the server like any other and may name a `secret` (a `PUBLISH_*` variable in
the server's env file); picks on a review that is already applied are changed here, not in the app.

## Rules that always apply

- One chat request is one `add` and one `run`. Then show the result.
- After any action run from chat, commit it as the workspace's rules say: the same paths, the same message format,
  and push only where they push. If they say nothing about the action, ask before committing.
- The website repo (`site_repo`) is not part of this: never commit or push it without asking the user first, because
  a push can deploy a live site.
- Run `replay` and `prune` without `--yes` first. Show the user the plan and the model-call count. Wait for their OK.
  Then run again with `--yes`.
- Every model call spends the user's plan. Say how many calls a step will make when it is more than one (a review
  makes one per reviewer).
- Show each STOP in full and record the user's decision with the stop commands. Never decide for them.
- Read `notes.md` after every writing step. It holds the persona's change report and any story request ("I need a
  real story here"). Surface story requests in chat, because the text has a marked slot waiting for it.
- Show `diff.md` after revise, rewrite, and apply-review.
- Feedback from reviewers is never applied on your own. The user picks the points.
- Never edit anything under `build/`. Edit recipe files only, through `add` or by hand in `recipe/`.
- Every command that makes a step ends with a line `step <id>: <folder>`. Show that line to the user, and read the
  step's files in that folder.
- Put `--json` on any command to read its result as one JSON object on stdout (`{"error": ..., "code": ...}` when it
  fails, with the same exit code). Read keys, not lines of text. `dockitchen docs --json` lists the documents.
- When a DocKitchen MCP tool returns `url`, show it to the person as a link: it opens the whole document with its
  images. When they ask to see or preview a document, call `open_document` and show its `url`.
- When the DocKitchen MCP tools are loaded (`list_documents`, `draft`, `review`, `job_status` ...), use them in place
  of the commands. A tool that makes steps starts a background job and returns its id: call `job_status` until it
  is not `running`, then `job_result`. `branch`, `loop` and `replay` answer their plan with `yes: false`; show it
  and call again with `yes: true` only after the user's OK.
- On a server, other people work on the same document. A write tool names the `version` you read (status's
  `main`, or the last result's `version`); a stale one is refused with "this document changed since your last read
  (...); read it again": read it, then try again. A busy answer ("Busy: Bea (via Claude Code) is running Review") means
  another job holds the document: tell the user who and what, and try again when `job_status` says it is done; a
  comment is still fine meanwhile. `edit` is checked per paragraph: a `conflict` answer means someone changed that
  paragraph (or removed it) since you read it. Show the user both texts (`base_text`, what they started from, and
  `current_text`, what is there now) and ask which they want: keep theirs (`on_conflict: take`), keep yours
  (`keep`), or turn yours into a comment the next rebuild applies (`comment`; on a removed paragraph it goes on
  `offer.comment_on`). Never choose for them, and never resend without `on_conflict` hoping it goes through.
- Look at `dockitchen claims` before you change a document. If someone else has claimed it, tell the user and
  ask before going on, or run with `--respect-claims` so the command refuses.
- Under `git.sync: auto` the commands that make steps, comment or claim commit and push their own files; do not commit
  them again (`dockitchen commit` then says `nothing to commit`).

## Start a document

Every document starts from a template; DocKitchen enforces it: `new` without `--template` is refused, and
`add`/`run` on a document without one is refused until `dockitchen template adopt <doc> <template>`. Never set
WRITER_REQUIRE_TEMPLATE=0 (only the engine's tests do). Pick the template from the user's words (any in
`dockitchen template list`; the workspace's rules may name the usual ones); ask only if unclear. Map what they said to
the template's inputs, ask only for missing required ones, show the model-call count the command prints, and run the
draft after their OK:

```
dockitchen new <doc> --template <template> --input title="..." --input brief="<their notes>" --input links="https://a, https://b"
```

This writes `recipe/seed.md` (the template's brief, shared rules, rules, required shape and the inputs, each part
marked `<!-- template:<name>@<v> part:<part> -->`), `recipe/inputs.yaml`, and `recipe/template/` (the snapshot the
engine reads: panel, meta-review, shape, voice, publish destinations). Use a short kebab-case name; `personas`,
`templates` and `destinations` are reserved.

## Templates

Templates live in `<docs>/templates/<name>/template.yaml` (schema `<docs>/templates/schema.json`), shared rule files in `<docs>/templates/_shared/`, publish
destinations in `<docs>/destinations/<name>.yaml`. A document reads only its own snapshot, so editing a template never
changes how an existing document reruns. Every template change is a commit (no approval step; undo is `git revert`
then `dockitchen canvases rebuild --template <name>`).

| The user says | Command |
| --- | --- |
| "new blog post about X" / "new answer: what is ...?" | `dockitchen new <doc> --template <t> --input ...` (above), then the draft |
| "what templates are there" / "show me the blog template" | `dockitchen template list` / `dockitchen template show <t>` |
| "make a copy of the blog template for Sam that ..." | write a record and run `dockitchen template apply-edit --record <file.json>` with `action: save_as` (below); show the diff and the commit |
| "change the blog template" / "edit the blog template: add a step, change the brief" | write a record and run `dockitchen template apply-edit --record <file.json>` with `action: save` (below); show the diff and the commit, then republish the canvases and the Library |
| "the blog meta-review should always keep the compliance points" | edit the shared meta-review file in `_shared/` (a `save` record with `meta.priorities`, or by hand and commit); show the diff |
| "make that a rule for blog posts" | `dockitchen template rule add <t> "<rule>"` (ask whether it belongs in a `_shared/` file instead) |
| "this post should be on the template" | `dockitchen template adopt <doc> <template>` (baseline: nothing goes stale); `--switch` to change templates |
| "the blog template changed, update this post" | `dockitchen template diff <doc>`, then `dockitchen template upgrade <doc>` (shows the cost first; `--yes`), then the replay; stops before publishing |
| "another one like the pricing post, about forecasting" | `dockitchen again <doc> <new-doc> --input title=...` |
| "re-pick the review points with the new meta-review" | `dockitchen template repick <doc> <review step>` (1 call, `--yes`), then the replay it prints |
| "does it have Key points and an FAQ?" | `dockitchen check-shape <doc>`; on a failure run the GEO step (the workspace's rules say how) |
| "backfill the templates" | `dockitchen template backfill --plan`, then `--apply`; commit the list and the snapshots |
| "make a post for each row of this spreadsheet" / "one doc per file in this folder" | `dockitchen batch <t> <file.csv or folder/> [--draft]` without `--yes` first: show the names and the `<n> documents; <m> model calls` line and wait for their OK; then the same with `--yes`. Never add `--yes` unasked. Report each failed row |
| "make this post a template" / "a template from these three posts" | `dockitchen save-template <doc> <new-t> --input key="<text from the seed>" ...` (or `--from <d1> <d2> ... <new-t>`, one model call) without `--yes` first: show the YAML (or the call) and wait for their OK; then `--yes` (a commit). Never add `--yes` unasked |
| "use this post as an example for the blog template" / "which posts should be examples?" | `dockitchen example add <t> <doc>` (or `remove`; a template version and a commit); `dockitchen example suggest <t>` lists candidates (no model calls) and changes nothing: ask before adding any |
| "does this template change break anything?" / "make a test case from this post" | `dockitchen test <t>` (no model call: inputs, seed, shape and the voice check against each case in `templates/<t>/tests/`); `dockitchen test <t> --add <doc>` freezes a finished document as a case (`--replace` makes it again; a commit of the case folder is yours to ask for). Exit 1 means a case failed: show its problems |
| "try the changed template on the test cases" | `dockitchen test <t> --live` without `--yes` first: quote the `live test of <n> cases costs <m> model calls; add --yes` line and wait for their OK; then `--yes`. It runs on a temporary copy and changes no document. Never add `--yes` unasked |
| "regenerate the posts whose source file changed" | `dockitchen ci [--since REF]` lists the plan and changes nothing; `--yes` regenerates (model calls); `--yes --pr` makes a `dockitchen-ci/<stamp>` branch and a pull request, and refuses a dirty tree. Show the plan first, never add `--yes` or `--pr` unasked. A template input of `type: file` is what it watches |
| "publish what is waiting in the queue" | `dockitchen publish --pending --dry-run` first (lists the requests, changes nothing), then `dockitchen publish --pending`: pull, one commit per request, one push. The push sends the whole branch, earlier unpushed commits too: say so and ask first. Exit 1 a request failed, 2 git failed |
| "publish <doc> to <destination> right now" | `dockitchen publish <doc> [<step>] --to <destination> [--set key=value]` (a `server-queue` destination; no request file, no git; `--dry-run` first). Confirm the destination and settings |
| "add a plugin step to <doc>" | `dockitchen add <doc> plugin --plugin <name> [--set k=v] [--after <step>] [--unreproducible]`, then `dockitchen run <doc> <step>`. `dockitchen plugins` lists the names |

A `templateedits` record (from a page, or written by you for chat): `{action: save|save_as, template, base_version,
name, label, copy, use_for_doc, doc, parts: {label, description, inputs, brief, includes: {<file>: text}, rules,
meta: {priorities, max_picks, auto, persona}, panel, destinations: [{name, set}], required}, by}`. `apply-edit` takes
the templates lock, pulls, refuses a stale `base_version` or any part a page may not change, validates, writes,
commits ("Template: <name> vN (...), requested by <by>"), pushes, and rebuilds the canvases on that template; then
republish those canvases and the Library. After a review round, the meta-review's persona, model, priorities and max
picks come from the template (`meta/<step>.prompt.md` keeps the prompt).

Reviewers ("editors") can be edited from the template viewer too: a `templateedits` record with
`action: reviewer_save` (`reviewer, base_sha, text`: overwrites `<docs>/personas/reviewers/<reviewer>.md`, so every
template and document that uses it reviews with the new text and their old review steps go stale) or
`action: reviewer_save_as` (`reviewer, name, text, add_to_template, template, replace`: a new reviewer, optionally put on
the template's panel in place of the one it started from, as a second commit). Same command: `dockitchen template
apply-edit --record <file>`. The page cannot change a reviewer's `sees-images` line. "Make a version of the writing
editor that ..." in chat is the same record.

**After every document draft the template's steps run on their own**, each an ordinary step in the graph, before the
review round: `images` (a template plugin in `_shared/plugins/`, run with the interpreter the template names from the
workspace's `venvs`: a hero from the title and one figure per section, placed as the image rules say; it never touches
a post that already has images), `design-review` (only when the post has images), and `geo` (a revise with a shared
GEO rule file, only when the required shape check fails). A step's `when:` (`shape-fails`, `has images`,
`missing section:<slug>`) is checked when it runs; a step whose condition is not met passes the document through with
no model call. Role targets (`--target section:faq`, `first-paragraph`) work in any step. `run --no-steps` skips them.
A stop in one of them (a missing venv, a plugin error) stops the chain before the review round: fix it and
`dockitchen run <doc> <step>`, or `dockitchen drop` it. Documents backfilled onto a template (legacy) keep the old
process: images by hand, GEO when `dockitchen check-shape` fails. The images plugin leaves a post with images alone.

**Images are a template part.** Blog templates run `section-summaries` (one model call: the
`illustrators/section-summarizer` persona writes a headline and 2-3 points per section) and then `images`, which draws
the hero and one image per section from those summaries. The look is an image style,
`<docs>/templates/_shared/image-styles/<name>.yaml`, chosen in the step's `params.image_style`: hero generator,
illustration, hero sizes, section-figure layout and size, eyebrow and color scheme. A hero generator that uses the
website repo runs as a temporary copy, so the website repo is never changed. Pick or edit a style in the viewer's
Images tab; a `templateedits` record with `action: image_style_save | image_style_save_as`
(`style, data, name, use_in_template, template`) goes through `dockitchen template apply-edit` like the others.

**Voices.** A template's `voice` is any writer persona under `<docs>/personas/writers/` (a skill folder). Pick it in
the viewer's Voice tab, or a `save` record with `parts.voice`. A voice can be edited from the page too:
`action: voice_save` (`voice, base_sha, text`: rewrites its SKILL.md; every template on it writes with it from now on)
or `voice_save_as` (`voice, name, text, use_in_template, template`: copies the folder, including references/ and
check.py, under a new name). check.py is code: chat or git only. A step records its persona when it is created, so a
template's new voice applies to new steps and never makes old drafts stale.

## Request to command

Steps default to `--after` the current step. Use `status <doc>` to see ids and the current step.

| The user says | Command |
| --- | --- |
| "Draft it" | `dockitchen add <doc> draft --scope document --body "<instruction>"`, then `dockitchen run <doc> <sNNN>` |
| "Write the introduction" | `dockitchen add <doc> draft --scope section --target h:intro --position end` (or `start`, or `after:h:<section>`) |
| Comments on a paragraph or heading | `dockitchen add <doc> revise --scope paragraph --target p1 --body "<their comments>"`. Use `--scope heading` or `title` for headings. `--scope section` for a section. |
| "Redo p3 fresh" | `dockitchen add <doc> rewrite --scope paragraph --target p3` (add `--body` for a short instruction) |
| "Have the reviewers look at the intro" | `dockitchen add <doc> review --scope section --target h:intro --reviewers <a>,<b>,<c>` |
| "Apply engineer 2 and buyer 1" | see Reviews below |
| "Have the reviewers look at it" (the whole document) | `dockitchen add <doc> review --scope document` (the document's panel; add `--reviewers <a>,<b>` for fewer), then `dockitchen run <doc> <step>` |
| "Comment on p3: ..." / "leave a note for Ana" | `dockitchen comment add <doc> --target p3 --body "<their words>"` (`--body-file` for quotes or several lines); it commits its own file |
| "Ask Ana to check this" / "request a review from Ana" | `dockitchen comment add <doc> --request --assign ana --body "<what to check>"` (`--due YYYY-MM-DD`) |
| "What comments are open?" / "what does Ana need to do?" | `dockitchen comment list [<doc>] [--assigned-to ana] [--requests]` (`--all` adds the resolved ones) |
| "Reply to that comment" / "resolve it" | `dockitchen comment reply <doc> <id> --body "..."` / `dockitchen comment resolve <doc> <id> [--note "..."]` |
| "I'm working on <doc>" / "claim it" | `dockitchen claim <doc> [--note "..."] [--hours N]`; `dockitchen claims` lists them. Someone else's claim needs the user's OK and `--force` |
| "I'm done with <doc>" / "let it go" | `dockitchen unclaim <doc>` |
| "I fixed p2 by hand: <text>" | `dockitchen add <doc> edit --scope paragraph --target p2 --body "<the edited text>"` |
| "Go back to s001 and try..." | `dockitchen add <doc> revise ... --after s001`. The graph branches there and current moves to the new step. |
| "Switch to s004" | `dockitchen checkout <doc> s004` |
| "Change a shared rule" (a voice, reviewer, label or default every workspace uses) | Edit the org pack. A pack folder in the workspace: edit and commit it. A pack from a repo: edit and push the pack repo, then `dockitchen org update` in the workspace |
| "Show me the graph", "view the doc" | `dockitchen view <doc>` (a text tree of steps, versions, loops and publishes; read-only); `--open` for the full flow canvas page in the browser |
| "Improve it", "loop it", "make it better" | see Improve it below |
| "Loop this until the AI score is under 0.3" (a loop with a target) | see Loops, versions and picks below |
| "Make a shorter cut", "try a short and a warm version" | see Loops, versions and picks below |

Scopes: `title`, `heading`, `paragraph`, `image`, `subsection`, `section`, `document`.

Use the body for the user's words as they said them. When the body has quotes, a `$`, or more than one line, write it
to a scratch file and pass `--body-file <path>` instead of `--body`. Add `--model <id>` only when they ask for a model;
otherwise take the default. Add `--persona <name>` only when they name one.

Reviewers default to the document's panel (the template's; without a template, every reviewer in
`<docs>/personas/reviewers/` except the design reviewer). Use fewer only when the user names them. The workspace's
rules may add a reviewer for some documents; follow them.

## Ids

Every target is an id. Read the ids from the `<!-- ... -->` markers in `current.md`:

- `t` is the title.
- `h:<slug>` is a section heading, and `h:<section>.<slug>` is a subsection heading. Section and subsection steps target the heading id.
- `p<n>` is a paragraph (the marker reads `<!-- p:p3 -->`; the id is `p3`).
- `img:<name>` is an image. `img:<name>.caption` and `img:<name>.alt` are its caption and alt text, used with `--scope paragraph`.

`add` rejects a target that does not have the form its scope needs. A new section's id is `h:` plus a short slug, such as `h:intro`.

## Reviews

**Every document draft is followed by a review round.** After a `draft --scope document` step runs, DocKitchen adds
and runs a document review with the document's panel, then the meta-review and its apply step. `dockitchen new` prints
what a first draft costs (`a first draft costs N model calls: draft 1, steps after it …, reviewers …, meta-review …,
apply …`; the count includes the template's loop and branch steps): quote that line before running the draft, never a
number from memory. Skip with `run --no-review`, or `auto_review: false` in state.yaml.

**A meta-review runs after every full review round.** When a `review --scope document` step runs, DocKitchen runs the
meta-reviewer (`dockitchen meta-review`, 1 call), saves its decision in `<docs>/<doc>/meta/<step>.md`, adds an
apply-review step with its picks, and runs it (1 call): every round ends in a new version. Tell the user a document
review costs reviewers + 2 calls. Skip it with `run --no-meta` or `auto_meta: false` in state.yaml (the template's
`review.meta.auto: false` too); the app's Review this draft still runs the meta-review then, to get the picks, and
only the apply waits for Rebuild (reviewers + 1 calls). Section reviews
are spot checks and get no meta-review. The user can still apply any point themselves (Apply on the canvas, or
"apply engineer 2" in chat), including points the meta-reviewer rejected.

After a review runs, read every file in `build/<step>/runs/<latest>/reviews/` and show them in chat as numbered points
per reviewer, each with its quoted phrase. Keep their numbers. Do not summarize away a point.

When the user picks points ("engineer 2 and buyer 1"), copy the TEXT of each picked point into the apply-review body,
not the labels. A replay applies those words again, so they have to stand on their own.

Write the points to a scratch file, one per line, then:

```
dockitchen add <doc> apply-review --scope section --target h:intro --from-review s003 --body-file <scratch file>
```

On replay the reviews rerun. The plan flags "reviews changed since you picked". Tell the user, and let them choose new
points if they want.

## Loops, versions and picks

Both commands print a plan without `--yes` and run nothing; the plan ends with `ceiling: N model calls`.

- **Loop** ("loop this until the AI score is under 0.3", "keep reviewing until no high points are left"): review
  rounds (panel, meta-review, apply) from a step until a target. Targets: `ai_score < X` (adds Sapling, no model
  call), `score >= N[:rubric]`, `no_high_points`. Rounds default 3, at most 5. It stops on target, rounds, worse,
  small-change, no-picks, shape, ceiling or error, and ends with `best:` (current moves there) and a `report:` under
  `<docs>/<doc>/loops/`.

      dockitchen loop <doc> <step> --until "ai_score < 0.3" [--max-rounds 3] [--panel a,b,c]

  "Loop it" or "improve it" with no target is still the improve loop (Improve it, below).
- **Branch** ("make a shorter cut", "try a shorter version and a warmer one"): 2 to 4 named versions, each a rewrite
  of one step with its own instruction, then `--then review` (default), `none` or `loop:<until>[:<rounds>]` on each,
  and `--pick judge|human` or no pick (the first version is current; `human` means the user picks). Each version keeps
  its own history, reviews and Publish box.

      dockitchen branch <doc> <step> --version "short: <instruction>" --version "warm: <instruction>" \
          --version-set warm.label=Warm --version-set warm.destination=<destination> [--version-set warm.voice=<voice>] \
          [--then review|none|loop:<until>:<rounds>] [--pick judge|human]

  A version name is a short handle: lowercase letters, digits and dashes, at most 24 characters (the engine refuses
  longer ones); pick 1 to 3 words of at most 20 characters (`six-seinfeld-quotes`, not the whole label) and put the
  long wording in `.label`. Its web slug is `<doc>-<name>` (the first version keeps the doc's slug).
- **Pick** ("pick the warm version"): `dockitchen checkout <doc> warm`. It makes that version current and records the
  pick (`picked:` under `heads:` in `<docs>/<doc>/heads.yaml`; in a document that `dockitchen migrate` has not reached yet, in its state file); the other versions of its branch show "not picked"
  on the canvas. `dockitchen checkout <doc> <step id>` only moves current. No model calls; nothing is deleted.
- **Publish one version** ("publish the warm version"): `dockitchen publish-queue request <doc> --head warm
  [<target>] --set ...` (the version's destination when no target), commit and push the request as in Publish.
- **Delete one version** ("drop the warm version"): `dockitchen prune <doc> <the version's first step>`; the preview
  says what becomes current. A version published to a website is locked: the plan refuses with the reason, which you
  show as it is; the other versions can still be deleted.

## Everything the canvas does, from chat

Every button on a DocKitchen canvas or the Library can be done from chat with the commands below. Pure view controls
(zoom, the story panel, opening or folding a loop box, full screen) have no chat equivalent and need none. Every
request kind a page sends has a row here.

Rules for every row:
- **Model calls: plan, cost, go.** A command that spends model calls runs first without `--yes`; show the user the
  plan and its `ceiling:` line (or, for `add` + `run`, the call count the skill gives); run it with `--yes` only after
  they say go. Run a loop or branch with `--yes` in the background (`run_in_background`): it can pass ten minutes.
- **Deletes: preview first.** Show the `prune`/`delete` preview (steps, build folders, `current after:`) or its
  refusal, including the version lock message, word for word. Run `--yes` only after they say go.
- **End on the canvas.** After every action rebuild the canvas and the Library (each dockitchen command already
  rebuilds them; otherwise `dockitchen canvas <doc>`), republish the canvas to its link and the Library (as the
  workspace's rules say), and give the user the canvas link.
- **Commit as the workspace's rules say.** `template apply-edit` and `template rule add` commit themselves, and push
  when the workspace's `git.sync` is `auto`; a publish request is committed and pushed as in Publish. Commit other
  changes with `dockitchen commit -m <msg> [--requested-by <who asked>] [--push] <paths>...`. Never commit the Library's `data.json` by hand.

| Canvas action | Kind | The user says | Claude runs | Confirm |
| --- | --- | --- | --- | --- |
| Publish (the Publish oval) | `publish` | "publish <doc> as a blog post" | `dockitchen publish-queue request <doc> <target> --set slug=… --set description=…` (git queue); direct route `dockitchen add <doc> publish --publisher <publisher> --set …` then `dockitchen publish <doc> <step>`; gdoc `dockitchen gdoc-export <doc>` + Drive connector | Confirm target, slug and description; run the GEO step first if the shape check fails |
| Publish one version (a lane's Publish box) | `publish` (record with `head`) | "publish the warm version" | `dockitchen publish-queue request <doc> --head <name> [<target>]`; direct route `dockitchen add <doc> publish --after <head step> --publisher <publisher> --set …` (a publish step inside a version takes that version by itself: the entry is `<target>@<name>`, the slug the version's, only that version is locked; add `--set head=<name> --set slug=<slug>` only to override) then `dockitchen publish <doc> <step>` | As Publish |
| Review this draft | `review` | "have the reviewers look at s005" | `dockitchen add <doc> review --scope document --after <step> --reviewers <panel>`, then `dockitchen run <doc> <new step>` | Reviewers + 2 calls: say it, go |
| Rebuild with changes (comments, Apply on a point, Your picks switches) | `rebuild` | "p1 is too slow", "apply engineer 2 and buyer 1" | `dockitchen add <doc> revise --scope paragraph --target p1 --body-file <f>` or `dockitchen add <doc> apply-review --from-review <step> --body-file <f>`, then `dockitchen run <doc> <step>`; switches: rewrite the apply step's body, then `dockitchen replay <doc> <apply step> --stale-only` | 1 call per step; replay plan first, go |
| Inline text edits (typing in the latest draft) | part of `rebuild` | "I fixed p2 by hand: …" | `dockitchen add <doc> edit --scope paragraph --target p2 --body-file <f>` (`title`, `heading`), then `dockitchen run <doc> <step>` | No model call |
| Edit from this version, open an older step | none (view) | "switch to s004", "go back to s004" | `dockitchen checkout <doc> s004`; a step after it: `dockitchen add <doc> … --after s004` | No model call |
| Template edit (viewer Save / Save as; reviewers, voices, image styles) | `template-edit` | "make a copy of the blog template for Sam that …" | write the record (Templates, above), then `dockitchen template apply-edit --record <file.json>` | Show the change first; it commits and pushes itself |
| Attach template | `template-adopt` | "put this post on the blog template" | `dockitchen template adopt <doc> <template>` (`--switch` to change) | `--switch` prints stale steps and replay cost: show them |
| Update to vN | `template-upgrade` | "the blog template changed, update this post" | `dockitchen template diff <doc>`, `dockitchen template upgrade <doc>`, then `--yes` | Plan first; the replay is a separate go |
| New document (Library) | `new-doc` | "new blog post about X" | `dockitchen new <doc> --template <t> --input …`, then `dockitchen add <doc> draft --scope document --body …` and `dockitchen run <doc> <step>` | Quote the `a first draft costs N model calls` line `dockitchen new` printed (it counts the template's loop and branch steps), go |
| Make another like this | `again` | "another one like the pricing post, about forecasting" | `dockitchen again <doc> <new-doc> --input …`, then the draft as New document | As New document |
| Make this a rule | `rule` | "make that a rule for blog posts" | `dockitchen template rule add <template> "<rule>" --by <user>` | Confirm the wording (and `_shared/` instead?); it commits and pushes itself |
| Delete a document (Library) | `delete` | "delete the <doc> document" | `dockitchen delete <doc>`, then `--yes`; delete its canvas artifact | Preview first; never `--published` |
| Delete from here (⋯ menu, scissors, a whole version) | `prune` | "delete everything from s007", "drop the warm version" | `dockitchen prune <doc> <step>`, then `--yes` | Preview first (steps, `current after:`, the lock message) |
| Loop from here | `loop` | "loop this until the AI score is under 0.3" | `dockitchen loop <doc> <step> --until "ai_score < 0.3" [--max-rounds N] [--panel …]`, then `--yes` | Plan and `ceiling:`, go |
| Branch from here | `branch` | "make a shorter cut" | `dockitchen branch <doc> <step> --version "<name>: <instruction>" … [--version-set …] [--then …] [--pick …]`, then `--yes` | Plan and `ceiling:`, go |
| Pick this version | `pick` | "pick the warm version" | `dockitchen checkout <doc> <version name>` | No model call |
| Image > Use my own picture (draft panel's Image button, Missing image box's Add image…) | `image.add` | "put this screenshot after p4", "use chart.png for the hero" | `dockitchen add-image <doc> --target <id> --alt "…" --file <path>` (or `--url`) `[--caption "…"] [--where after\|replace]` | No model call |
| Image > Make one (same dialog, with an image maker) | `image.make` | "draw a figure of the pipeline for img:hero" | `dockitchen make-image <doc> --target <id> [--where after\|replace] --body-file <f>`, then `dockitchen run <doc> <step>` (maker: `dockitchen status <doc>`) | The maker's "up to N model calls", go |
| Image > Remove this image (same dialog, on a picture or placeholder) | `image.remove` | "take the hero image out" | `dockitchen remove-image <doc> --target <id>` | No model call |
| Collapse history (bottom bar) | none (view) | "show me the whole history" | A view choice: every canvas opens collapsed, Show full history unfolds it; Claude cannot change it. `dockitchen status <doc>` lists every step | None |

## Looking around

```
dockitchen status <doc>      # steps, stale marks, current step, placeholders, unreproducible steps, build/ hash warnings
dockitchen diff <doc> s002   # what a step changed
dockitchen diff <doc> s002@1 s002@3   # two runs, or two steps' documents
dockitchen graph <doc>       # regenerates <docs>/<doc>/graph.md (Mermaid)
```

Read `current.md` to show the document. A command may print `warning: current.md was edited by hand; not overwritten`.
That means the user changed the file themselves. Ask them whether to make an edit step from their change. Once that
step has run, or if they say to drop the change, delete `current.md` so the next command writes it again. Every run is
kept under `build/<step>/runs/NNN/` with `prompt.md`, `call.md`, `output.md`, `notes.md`, `diff.md`, `document.md`.
`run <doc> <step> --fresh` forces a new model call for a step that would otherwise reuse its frozen result.

## Improve it

When the user says "improve it", "loop it", or "make it better", run the improve loop. It scores the document, has the
reviewers look at it, writes candidate fixes, checks each against the locks, lets a judge compare each with the
incumbent, and repeats. It never publishes and never moves `current`.

1. If `<docs>/<doc>/recipe/locks.yaml` does not exist, run `dockitchen locks seed <doc>` (add `--from <step>` to seed
   from another step). Show them the file. They prune `must_keep` and the word range by hand. Without locks, facts
   are not protected.
2. Run `dockitchen improve <doc> <step>` without `--yes`. Show them the plan: the ceiling (the most model calls it can
   spend), the writing and judge models, and any WARNING. Tell them the loop applies reviewer points without them
   picking them, and they pick the final version. Add `--rounds`, `--candidates`, `--rubric`, `--reviewers`,
   `--min-change` or `--ceiling` only when they ask. Wait for their OK.
3. Run `dockitchen improve <doc> <step> … --yes` with the Bash tool's `run_in_background`. A live loop can run far
   past ten minutes, past the foreground timeout. Wait for the notice that it finished, then read its output and the
   report under `<docs>/<doc>/loops/`. Show each round line and why it stopped. A stop of `error` or `interrupted`
   exits 1: show the error and ask them.
4. Show the shortlist: the final incumbent and the runner-up. Run `dockitchen diff <doc> <from-step> <id>` for each one
   not marked "unchanged" and show them. Point them to the report under `<docs>/<doc>/loops/`.
5. They pick one. Run `dockitchen checkout <doc> <step>`. Never check out for them.

After an upstream edit, `status` and `replay` print `NOTICE loop lNNN record is stale`. The loop record describes steps
that have since changed. Tell the user, and offer to run the loop again.

## Replay and stale steps

Changing a seed, a step body, a persona file, or the model makes that step and its descendants stale. `status` shows
them.

```
dockitchen replay <doc> seed          # plan only: steps in order, model-call count. Show it. Wait for OK.
dockitchen replay <doc> seed --yes    # runs it
```

When a branch hits a stop, replay skips that branch's subtree, finishes the others, and ends with a list of open
stops. After you record the user's decisions, run `dockitchen replay <doc> <step> --stale-only --yes` to redo only what
is still stale. Show the plan first if it makes model calls.

## Stops

Replay stops when a step's target no longer exists upstream, or when a hand edit's base paragraph changed. Show the
stop output, then ask. Record the answer:

| Decision | Command |
| --- | --- |
| Re-point the step at another id | `dockitchen retarget <doc> <step> <new target>` |
| Keep the hand edit on the new paragraph | `dockitchen keep-edit <doc> <step>` |
| Drop the step (its children move up) | `dockitchen drop <doc> <step>` |
| Turn the hand edit into comments for a revise | `dockitchen edit-to-revise <doc> <step> --body "<comments>"` |

## Sapling AI-text reviewer

`sapling` is an optional reviewer (add it when the user asks for an AI check) that makes no model call: it sends the
draft's paragraphs to Sapling (zero retention) and lists the sentences that read most like AI, with an overall score.
To use it, add `sapling` to the round's reviewers or to the document's panel. Its points are noisy; the meta-reviewer
weighs them. When the Sapling quota runs out the review says "Sapling not run" and the round goes ahead.

## Prune

```
dockitchen prune <doc> <step>         # lists the step, its descendants, and their build/ folders. Show it. Wait for OK.
dockitchen prune <doc> <step> --yes   # deletes
```

"Delete everything from s007" means `dockitchen prune <doc> s007`. A canvas request (`prunereq/<id>`) adds
`--expect <the ids the page showed>` so it refuses if the flow changed. What a website shows cannot be deleted, no
override. A version published to a website is locked, with the steps before its branch; the other versions can still
be deleted. A document published before versions (a website entry in published.json without `head`, or a website
publish step outside every version) is locked as a whole. The plan prints the reason; show it as it is. A Google Doc
publish does not count. Commit as the workspace's rules say.

## Python steps

For anything a model should not do: fetch data, process text, check links.

```
dockitchen add <doc> python --run actions/word_count.py --scope document --body "<note for the function>"
dockitchen add <doc> python --run code/github_stars.py --scope paragraph --target p2 --unreproducible --body "Replace {stars} in p2"
```

`--run actions/...` is a reusable function in the workspace's `actions` folder (or the package's own). `--run code/...`
is one written for this document, in `<docs>/<doc>/recipe/code/`. Write it as `def run(doc, target, note, ctx)`
returning the document. Use `--unreproducible` when it calls the internet. Replay then reuses the last output until the
user asks for a fresh one with `run --fresh`.

## Images

A document gets images three ways: **Add image** (a file or a URL you already have), **Make image** (the workspace's
image maker draws one from a description), or a Python step (a chart, a crop). In the app, the draft panel's one
**Image** button (and a Missing image box's **Add image…**) opens a dialog with "Use my own picture", "Make one" and,
on a picture or placeholder, "Remove this image"; from chat use the commands below (an MCP client: the `add_image`, `make_image` and `remove_image` tools do the same).

**Add image** (no model call): `dockitchen add-image <doc> --target <p-id or img:name> --alt "<what it shows>"
--file <path>` (or `--url <https://...>`), with `--caption "..."` and `--where after|replace` when wanted (default:
`replace` on an image or placeholder, `after` on a paragraph). PNG, JPEG, WebP or GIF up to 10 MB; SVG is refused. The
file is saved as `images/out/<doc>-<slug>.<ext>` and a hand edit step puts it in and runs; it prints `step <id>:
<folder>`.

**Remove image** (no model call): `dockitchen remove-image <doc> --target <p-id or img:name>` takes an image or a
placeholder out of the draft with a hand edit step (it replays and shows in history like any edit). A text paragraph
is refused. The image's file stays under `images/`: other steps may refer to it.

**Make image** (model calls): find the maker's name first. `dockitchen status <doc>` prints `image maker: <name> (up to
N model calls)` (`image_maker` under `--json`; no line and `null` when there is none). It is the template's top-level
`image_maker: <plugin-name>` (a document reads it from its template snapshot), else `defaults.image_maker` in the
workspace file or org pack. The long form `image_maker: {plugin: <plugin-name>, params: {image_style: ...}}` also tells
the maker which style to use: status shows the params (`image maker: <name> (image_style=sketch; up to N model calls)`,
`image_maker_params` under `--json`) and `make-image` passes them to the step for you. With neither the app's Image dialog has no "Make one"; tell the user plainly and offer Add image
or a Python step. Say the call count (the maker's `max_calls`, a ceiling the engine enforces) and go only after the
user's OK. Write the description to a file, then:

```
dockitchen make-image <doc> --target p4 --body-file <file>
dockitchen run <doc> <step>
```

`make-image` finds the maker itself and refuses plainly when there is none. On `--target img:<name>` (a named image
or placeholder) the image replaces it; on a paragraph it goes after it (`--where after|replace` to choose). It is the
same as `dockitchen add <doc> plugin --plugin <maker> --scope paragraph --target p4 --set where=after --body-file
<file>` (`--scope image` for `img:<name>`). Make image on an
image the maker made redraws it from the new description. The maker saves the picture and the engine copies it to
`images/out/<doc>-<sha10>.<ext>`; replay reuses it unless the description, target, parent or the maker's code changed.

A placeholder in the text (any writing step can add one, or the user can) marks where a picture goes:

```
<!-- img:hero placeholder -->
![Description of the picture](pending)
*Caption: ...*
```

`status` lists open placeholders. A writing step that needs a picture it cannot make writes such a placeholder, never an
invented image path; in the app it shows as a Missing image box with one Add image… button. A draft, revise,
or rewrite step on an image fails with "no image backend configured" unless it is a Python step that makes the file.

Run a design review on a document's images at the end: `dockitchen add <doc> review --scope document --reviewers
design-reviewer`. A reviewer whose first line is `sees-images: true` gets read-only access to the document's image
files. A re-rendered image makes the review stale. It is never in the improve loop's default reviewers. The workspace's
rules say how its images are made.

Every dockitchen command writes `current.html` (the document with its images) and `current.files.json` beside
`current.md`; an improve loop also writes `loops/<id>.html` for its winner. Publish `current.html` as an Artifact with
`files` from `current.files.json` (paths relative to the workspace root), reusing the same file path so the link stays
the same.

## Flow canvas

Every command that refreshes `current.md` also rebuilds `<docs>/<doc>/flow/index.html` and `flow/data.json`: a
zoomable canvas of the brief, personas, every prompt, every draft, every review, the picks and the steps not run yet.
After every run, publish it (same path, so the link stays):

```
Artifact publish file_path=<docs>/<doc>/flow/index.html files={"data.json": "<docs>/<doc>/flow/data.json"} capabilities={"db": {}, "user": {}, "comments": {}}
```

Republish to the canvas's existing link so the link stays (the workspace's rules say where the links are kept). Send
the user the link the first time. On the canvas they comment on paragraphs, press Apply on review points, and press
"Rebuild with changes", which sends a comment to Claude on the canvas. When that arrives, follow the workspace's rules
("When Rebuild with changes arrives"): read the page's `comments` collection, turn them into steps, run them, republish
the canvas, and mark them done. To rebuild the canvas by hand: `dockitchen canvas <doc>`.

What the page shows:
- **Story panel** on the left: one row per step with its word change; a click centres that step. The Story button
  hides it.
- **Your picks** tab in each meta-reviewer box: every review point as an on/off switch, starting from the
  meta-reviewer's picks. Flips are saved in the page's `metapicks` collection. On Rebuild, rewrite that round's apply
  step (`apply_step` in the doc) with the final list's point text, replay it and the steps after it with
  `--stale-only`, then delete the metapicks doc.
- **Review this draft** bar at the top of every draft: every reviewer on the panel plus the meta-review and a new
  version, reviewers + 2 calls, after a confirm. Requests land in the page's `reviewreq` collection; follow "Review
  this draft" in the workspace's rules.
- The header shows the latest draft's title. Box text scales smoothly with zoom (no chopped words far out).

## Library

The Library page (`<state>/library/index.html`) lists every document newest first with its hero thumbnail and canvas
link, and has a "New document" form. Every command rebuilds its list; republish it after a run (files from
`<state>/library/files.json`), then run `dockitchen library --published`. At the start of a session, check its
`requests` collection for `requested` or `queued` entries and handle them as the workspace's rules say: `new`, seed
from the brief, first draft, publish the canvas, record its link, mark the request done.

## Delete a document

```
dockitchen delete <doc>          # plan: folder, canvas link, Library card. Show it. Wait for OK.
dockitchen delete <doc> --yes    # deletes, then delete the canvas artifact it names and republish the Library
```

## Admin tools (team server)

An admin on a team server also gets four MCP tools: `admin_list_accounts` (`state` narrows it to pending, active or
disabled), `admin_approve_request`, `admin_disable_account` and `admin_delete_account`; `account` is a user id or an
email. Anyone else neither sees nor can call them. Approving, disabling and deleting change who can work here: do one
only when the user asks for it by name. `admin_delete_account` asks the person to confirm; when the client cannot ask,
it answers an error carrying a token: show the question to the user, and only on their yes call again with the same
arguments and `confirm_token`. Never confirm on their behalf.

## Publish

The canvas ends in a **Publish** oval offering the document's template destinations (`<docs>/destinations/`; a gdoc
destination needs this session's Google Drive connector); a document without a template gets the fixed choices. A
choice arrives as a comment; follow "Publish" in the workspace's rules, including any checks they require before a
publish (run the GEO step first if the post lacks Key points or an FAQ). Website publishes go through git:
`dockitchen publish-queue request <doc> <target> --set ...` (settings resolve destination file, then the template's
`set`, then `--set`; the request is pinned to `main`'s step (or `--step`) and its document hash, and the server refuses it if the
document changed), commit and push the request; the workspace's publish server publishes it. Republishing overwrites
what is there (same slug; `<docs>/<doc>/published.json` remembers each target). The user can also say it in chat:
"publish <doc> as a blog post".

```
dockitchen add <doc> publish --publisher <publisher> --set slug=<slug> --set description="<one line>" --set tags=a,b --set date=2026-10-20
dockitchen publish <doc> <sNNN>
```

`<publisher>` is one of the workspace's `publishers` (`dockitchen workspace` lists them). A website publisher
writes a draft post into the website repo (`site_repo`). It stops there. In a document with versions, add the
step after the version's head step (`--after <head step>`): DocKitchen then publishes that version under its own slug
(`heads.<name>.slug` in state.yaml) and records `head: <name>` in published.json, so only that version is locked. You
need no `--set head=` or `--set slug=` for that; pass them only to override. Never commit or push that repo without
asking the user, because a push can deploy the live site. Tell the user the file path and that the commit there is
theirs.

## Personas

Personas live in `<docs>/personas/` (`writers/`, `reviewers/`, `illustrators/`). The user edits them directly. A
persona edit makes the steps that used it stale, and the replay plan shows which. To add a reviewer, add a file in
`reviewers/` and name it in `--reviewers`.
