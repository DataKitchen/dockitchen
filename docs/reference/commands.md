# Commands

`dockitchen [--workspace <name|path>] [--json] [--respect-claims] <command> ...`. `--workspace` works with every
command and may stand anywhere on the line; see [the user config](user-config.md) for how a workspace is chosen.

- `--json` works with every command (not `hook`, `job run` or `serve`) and may stand anywhere before `--`. Stdout is
  then one JSON object: the command's own, or `{"error": "...", "code": 2}` when it fails. See
  [`--json` output](json-output.md) for each command's keys and schema file.
- `--respect-claims` (or `DOCKITCHEN_RESPECT_CLAIMS=1`, which child processes inherit) makes a command that makes
  steps refuse, with exit 2 and before it writes anything, when someone else has claimed the document. Without it
  the command only warns. See [`dockitchen claim`](#dockitchen-claim).
- **The step line.** A command that makes steps (`new`, `set-inputs`, `add`, `run`, `replay`, `improve`, `loop`,
  `branch`, `checkout`, `drop`, `keep-edit`, `retarget`, `edit-to-revise`, `prune`, `delete`, `again`, `batch`, `revert`,
  `publish` of a step or `--to`, `template adopt` without `--plan`) ends, on exit 0 or 1, with one line, `step <id>: <folder>`. `<id>` is the document's current step after
  the command and `<folder>` its folder, relative to the workspace root (`<docs>/<doc>/build/<id>`;
  `<docs>/<doc>/recipe` for `seed`), or absolute when the documents folder is outside the root. With `--json` the
  same are the keys `doc`, `step` and `path`.

## On your own computer

### `dockitchen start`

`dockitchen start [--home DIR] [--no-browser]` runs DocKitchen on this computer. It is the one command you need
after the [install line](../how-to/install-on-your-laptop.md).

The first time, it makes a home folder: `--home`, else `$DOCKITCHEN_HOME`, else `~/DocKitchen`. In it:

- `workspace/`: the starter kit (templates, a voice, reviewers, a demo site), as a git repo on `main` with one
  commit. The repo has its own `user.name` and `user.email` (your computer's login) and `core.autocrlf=false`, so
  your global Git settings change nothing. It is named in your user config (`DocKitchen`).
- `.state/`: the server's database, keys and `secrets.env` (your model key). On Windows this folder is
  `%LOCALAPPDATA%\DocKitchen\state-<id>` instead, inside your user profile, whose permissions keep the key private.
- `server.yaml` (mode 0600): a `laptop: true` server for one person on `127.0.0.1`, `code_approval: ask`, and a
  $10 monthly API budget.

It never mixes its files into a folder that already holds something else: a home folder with other files and no
`server.yaml` of its own, or with a server's configuration, is refused (exit 2) with the folder's name, and nothing is
written. On macOS and Windows `~/DocKitchen` and `~/dockitchen` are the same folder, so a computer that also runs a
server from `~/dockitchen` (say `~/dockitchen/personal`) needs another home: `dockitchen start --home
~/DocKitchen-laptop`, or set `DOCKITCHEN_HOME`.

Every time, it starts `dockitchen serve --config server.yaml`, waits until it answers, and prints:

```
DocKitchen is running at http://127.0.0.1:<port>/
Open this link to sign in (it works once): http://127.0.0.1:<port>/signin/launch?t=<token>
Press Ctrl-C to stop it.
```

It also opens the link in your browser, unless you pass `--no-browser`. The link works once, for 10 minutes.
DocKitchen writes it to no file and no log; only your terminal and your browser (and its history) see it, and the
server keeps only its hash. Press Ctrl-C to stop the server; it waits up to 15 seconds for a clean stop. Closing the
terminal window stops it too: the server never outlives `dockitchen start`.

- `server.yaml` alone decides the server's settings: `DOCKITCHEN_SERVER_*` variables in your shell (left from a team
  server) are not passed to it.

- The port is 8765. When another program holds it, start uses the next free port up to 8799 and saves it in
  `server.yaml`.
- When the server is already running, a second `dockitchen start` prints and opens a fresh link to it, and exits.
  There is never more than one server for one home folder.
- A home folder left half made (a run stopped part way) is finished: missing starter files are added and the first
  commit is made. Your own files are never changed or removed.
- A `workspace/` folder that is not a DocKitchen workspace is refused (exit 2):
  `<path> is not a DocKitchen workspace. Move it aside, then run dockitchen start again.`
- DocKitchen needs Git 2.30 or newer. Without it, start changes nothing and exits 2 with what to do on your system,
  for example `DocKitchen needs Git. Install it (for example: sudo apt install git), then run dockitchen start
  again.` On a Mac it checks for Apple's developer tools with `xcode-select -p` first, so no window pops up.
  `dockitchen serve` with `laptop: true` refuses with the same message.

## Workspaces

### `dockitchen workspace`

Show the workspace this command sees and every path it resolves. `--json` prints it as JSON, with the package
`version` and a `requires` check.

### `dockitchen workspace list`

List the named workspaces; `*` marks the current one. `--json` prints `{config, current, workspaces: [{name,
current, path, remote, branch, exists}]}`.

### `dockitchen workspace add`

`dockitchen workspace add <name> [<path>]` names a workspace and records its git origin and branch. Without
`<path>`, it names the workspace around the current folder. The folder must hold `dockitchen.workspace.yaml`. The
first workspace added becomes current.

### `dockitchen workspace use`

`dockitchen workspace use <name>` makes a workspace current: the one used outside every workspace.

### `dockitchen workspace remove`

`dockitchen workspace remove <name>` forgets a name. It never deletes files.

### `dockitchen init`

`dockitchen init <folder> [--name N] [--remote URL] [--create github|gitlab]` makes a new workspace in an empty or
new folder. It writes `dockitchen.workspace.yaml` (`requires: dockitchen>=<this version>`, `git: {sync: manual}`), the
folders `templates/`, `personas/`, `destinations/` and `docs/` (each with a `.gitkeep`), a `.gitignore` for the
built files, and the files an AI agent reads: `AGENTS.md` (a short guide to the workspace) and
`.agents/skills/dockitchen/SKILL.md` (the full Agent Skills skill, the same text as the Claude Code plugin's). It runs
`git init -b main`, commits `Start a DocKitchen workspace` with your git identity and names the workspace (`--name`,
default: the folder's name). `--remote URL` adds it as `origin` and pushes. `--create github` runs `gh repo create
<name> --private --source <folder> --push`; `--create gitlab` runs `glab repo create`. With neither, it contacts no
host. A folder that is not empty is refused.

`dockitchen init --agent-files` writes those two agent files into the current workspace, for one made before they
existed. A file that is already there is left as it is (it prints `<path> exists; left as it is`); nothing is
committed, and it prints the `git add` line to commit what it wrote. `AGENTS.md` is for agents only: DocKitchen never
reads it into a prompt.

### `dockitchen clone`

`dockitchen clone <url> [<folder>] [--name N]` clones a workspace repo into an absent or empty folder (default: the
repo's name) and names it. When git fails (no access, a wrong URL), it prints git's message and exits 2; your config
is unchanged. A repo with no `dockitchen.workspace.yaml` stays cloned but is not named (exit 2).
`dockitchen clone example-site` clones the example workspace (DataKitchen/example-site; `$DOCKITCHEN_EXAMPLE_URL`
overrides the URL) into `~/example-site` and names it `example-site`. When the clone fails, it exits 2 and says to
start with `dockitchen init <folder>` instead.

Run `dockitchen` with no arguments and no workspace: it prints the help and the hint `No workspace yet: run dockitchen
start`. It never prompts.

### `dockitchen connect git`

`dockitchen connect git [--here | --path P | --url U [--to F] | --new F] [--name N]` gets you to a named workspace in
one step: `--here` and `--path` name an existing workspace (as `workspace add`), `--url` clones (as `clone`), `--new`
makes one (as `init`). Then it checks the remote and prints `fetch ok|failed` and `push ok|failed` (a
`git push --dry-run`), or `no remote`. With no flag it asks on a terminal; elsewhere it lists the flags and exits 2.

### `dockitchen connect model`

`dockitchen connect model [BACKEND] [--key [--key-name VAR]] [--test [--model ID]]` lists every model backend with
whether it is ready, in the same lines as the `backends` block of `doctor`, and makes no network call. With a backend
name it prints that one line. `--key` asks for the backend's API key (the input is hidden) and stores it in the OS
keychain under the service `dockitchen` and the variable's name (`anthropic`: `ANTHROPIC_API_KEY`; `litellm`: `OPENAI_API_KEY`, or
`--key-name` one of `GEMINI_API_KEY`, `OPENROUTER_API_KEY`). The keychain needs the extra `dockitchen[keyring]`; without it the command says
`install dockitchen[keyring] or set <NAME> in your environment` and exits 2. A key in the environment always wins
over the keychain. `--test` makes one real call, which costs a few tokens: `max_tokens` 1 for `anthropic` and `litellm`, a
one-word prompt for the CLIs. It prints the reply and the token counts, or `<backend> test failed: <reason>` and exit 1. `--model` picks the model
(default: the writer model when it runs on this backend, else a small one; `litellm` and `codex-cli` need `--model`).

`dockitchen connect model --set-role ROLE=MODEL` sets one model role for the whole workspace: it edits that one key
under `defaults.models` in `dockitchen.workspace.yaml` as text and leaves every other byte, comments included, as it
was. `ROLE` is one of `writer`, `reviewer`, `meta-review`, `design`, `template`, or `judge` (the same as `meta-review`,
the judge model's role). It prints `defaults.models.<role>: <model>`. When `defaults.models` is not a plain block
mapping (a `{...}` flow mapping, or an empty key) it exits 2 with `edit defaults.models in dockitchen.workspace.yaml
by hand`. Under `git.sync: auto` it pulls first, commits only that file (`DocKitchen: set <role> model`) and pushes, as the other
commands do; it refuses when the file already has uncommitted changes. With `git.sync: manual` it only writes the file.
`--json` adds `commit` (the sha, or null). A `models:` role in your user config still wins over it.

### `dockitchen commit`

`dockitchen commit -m <msg> [--requested-by <v>] [--push] <paths>...` commits exactly these paths in the workspace's
repo with your git identity. When `--requested-by` or `$DOCKITCHEN_REQUESTED_BY` is set, the message ends with a
`Requested-by: <v>` line (the flag wins). `--push` pushes the commit, but only when it is the one commit ahead of the
upstream; otherwise it prints `not pushed: <n> other commits are waiting; push them yourself`. When nothing under the
paths has changed (a command under `git.sync: auto` committed them already) it prints `nothing to commit` and exits 0.

### `dockitchen sync`

`dockitchen sync [--pull | --push]` brings the workspace's repo level with its remote; with neither flag it does both,
pull first. Pull fast-forwards; when the branch has diverged it rebases the local commits onto the remote (a rebase
that conflicts is undone, and the message names the conflicting files). It never makes a merge commit. Push happens only when the branch
is ahead of its upstream, and never forces: a rejected push gets one `pull --rebase` and one more push. It prints
`pulled <n> commits` or `up to date`, then `pushed <n> commits` or `nothing to push`. With `--json` it adds `branch`,
`pulled`, `pushed`, `ahead` and `behind` (the last two as they stand after the run). A workspace with no git remote
exits 2 with `no remote`; so does a branch with no upstream.

## Org pack and checks

### `dockitchen org status`

The `org` commands work on the workspace's [`org:`](workspace-file.md#org) pack. Without an `org:` key they stop
and say so. For a pack inside the workspace (`path:`), `fetch` and `update` print `nothing to fetch` and change
nothing. See [share settings across your organization](../how-to/share-settings-across-your-organization.md).

`dockitchen org status [--json]` prints `org <name> @ <rev> (<repo>)` for a pack in a repo, or `org <name>: pack in
workspace at <path>` for a pack in the workspace. It shows the workspace's `org:` pin, the folder the pack is read from, the user
config's local override and, when that clone is at another commit, the warning `using local pack at <path> (<sha>),
workspace pins <rev>`. It lists the pack's template, persona and destination files the workspace shadows with its
own. Exit 1 when the pack can't be checked out.

### `dockitchen org fetch`

For a pack in a git repo, checks the pinned commit out into the cache (`~/.cache/dockitchen/orgs/<name>/<rev>/`), so later commands run
offline.

### `dockitchen org update`

`dockitchen org update [--rev <sha>]` pins another commit: `--rev`, else the pack repo's `main`. It checks the commit
out first (a rev the repo lacks changes nothing), rewrites `rev:` in `dockitchen.workspace.yaml` and commits that
file under the workspace's [git sync](#git-sync) rules. It prints `org <name>: <old> -> <new>`, or `already pins`
when there is nothing to change.

### `dockitchen doctor`

One line per check: the installed version, the workspace, its `requires`, and `org <name> @ <short rev> ok` (`org <name> in workspace ok` for a pack in the workspace) or why the
pack does not load. A `backends` block follows, one line per model backend and no network call: `claude-cli ok (2.1.346)`,
`litellm skipped: install dockitchen[litellm]` or `claude-cli failed: <reason>`. `claude-cli` is skipped when `claude` is
not on PATH and fails when it is broken or older than 2.1.0. Exit 1 when a check fails; a backend counts only when it is `claude-cli` and the writer role
runs on it, so a skipped or failed `anthropic`, `litellm` or `codex-cli` never changes the exit code. When a check
fails, the last line says where to ask for help ([Get help](../how-to/get-help.md)); `--json` leaves it out.

### `dockitchen leaks`

`dockitchen leaks [ROOT] [--history] [--words-file F] [--allow-file F]` is a gate any repo can run in CI. It looks
for one regex in the files git tracks (their text, their names, and a symlink's own target text, never the file it
points to) and, with `--history`, in every commit's author, committer and message and every annotated tag's tagger and
message. Files with a NUL byte are skipped and counted (`leaks: skipped N binary files`); other non-UTF-8 text is
scanned.

The regex comes from `--words-file` or `$DOCKITCHEN_LEAK_WORDS`: one regex per line, blank lines and `#` lines
ignored, the lines joined as alternatives. Each line is stripped of its leading and trailing spaces first, so a regex
cannot start or end with a space (write `\s` or `[ ]`). It is never printed, and a hit prints only the matched text:
`path:line: match` (`path: (file name) match`, `path: (link target) match`, `commit <sha7> <field>: match`,
`tag <name> <field>: match`), then `leaks: <n> hits in <m> files (scanned <f> files)`, where `<f>` counts the tracked
text files read; with `--history` it is `leaks: <n> hits in <m> files (+ <c> commits) (scanned <f> files, <k>
commits)`, `<k>` being every commit on every ref. A summary that says `scanned 0 files` scanned nothing.

A line of `<root>/.leaks-allow` (or `--allow-file`, same format, stripped the same way; the file itself is not scanned)
is a regex cut out of a line before the match.

Exit 0 for no hits and 1 for hits. Exit 2, with a one-line message, for: no words, words that match the empty string,
an allow pattern that matches everything (such as `.*`), a words or allow file that is unreadable or not UTF-8, an
invalid regex, a root that is not a git repository, or a failing git command.

`dockitchen leaks --path <folder> [--words-file F] [--allow-file F]` scans every file under a folder instead (no git
needed; `.git` is skipped, a symlink is never followed). On top of the words it looks for built-in patterns: an email
address (not at `example.com`, `example.org`, `example.net` or `localhost`, and not `git@`), an internal host name
(`*.internal`, `*.corp`, `*.intranet`, `*.lan`, `*.local`, `*.home.arpa`) or private address (10.x, 172.16-31.x,
192.168.x, 127.x, 169.254.x, and IPv6 `fc00::/7` and `fe80::/10`), and the shapes of common keys and private keys
(Stripe `sk_live_` and `rk_live_` keys, JWTs and Slack webhook URLs among them). A key's hit shows only its first
characters (`key: sk-ab…`). With `--path` the words are optional: with none set, only
the built-in patterns run and a warning says so. The allow file defaults to `<folder>/.leaks-allow`.
[`pack new`](#dockitchen-pack-new) and [`pack share`](#dockitchen-pack-share) run it on a pack before saving or
pushing it.

### `dockitchen check-replay`

`dockitchen check-replay [<doc>...] [--json]` replays every recorded step of a document with no model, so a repo's
document history can be checked in CI with no model key and no `claude` on PATH. With no `<doc>`, it checks every
document in the workspace. For each one it copies the workspace's tracked files (`git ls-files`; outside git, a plain
copy without `.git`, `.env` and the state folder) to a temp folder, removes each step's latest run and the runs after
it (in run-number order, never by file time, so a fresh clone checks the same), and runs `dockitchen replay <doc> seed
--yes` there on the `fake` backend. The fake backend answers each model call with the output that step recorded:
`output.md`, each reviewer's review and notes for a review, both replies for a judge. Whatever `WRITER_BACKEND` says,
the replay never calls a model: `claude` is taken off its PATH, there is no Sapling key, and every image backend but
`none` is refused (a stop, so a difference). A python step still runs its own code. A step marked `reproducible: false` (`add --unreproducible`; a plugin or python step that
calls the internet) is not run again: the replay keeps its latest recorded run and the steps after it use that output, so the check
neither fails on it nor calls out. A plugin step that is reproducible is run again, with its recorded input. The replay is killed, with
everything it started, after 5 minutes. It then compares every step's `document.md` and `prompt.md` with the recorded
ones (both workspace folders written as `<WS>`) and its `inputs.yaml` as data. Nothing outside the temp copy is
written: the copy's `state:` is a folder inside it, the Library is not rebuilt, and git sync is off. Because the copy holds only git-tracked files, a `venvs:` folder the workspace keeps untracked is not
copied, and a python step that needs it fails in the replay.

It prints `<doc>: ok (<steps> steps, <answers> recorded answers)`, `<doc>: brief only, nothing to replay`, or
`<doc>: <n> differences` followed by one line per difference (`<doc> <step> prompt.md differs:` with a diff under it,
`<doc> <step> inputs.yaml differs on: <keys>`, `<doc> <step> did not run in the replay`, `<doc> replay exited 1:` with
the replay's last lines), then `<n> documents, <k> differ`. A replay that wants more model answers than were recorded
stops (`fake backend ran out of responses`): a difference. Recorded answers the replay never asked for are one too
(`<doc> <k> recorded answers were not used`). `--json` prints `{documents: [{doc, status, steps, answers,
problems}], differ}`.

Exit 0 when every document matches, 1 when any differs, 2 for a document that does not exist or is not tracked in git,
or a `docs:` folder outside the workspace. A product change that changes the prompts makes the check fail on purpose:
record the documents again (the command says so when a prompt, document or input hash differs).

## Documents

### `dockitchen migrate`

`dockitchen migrate [--dry-run] [--no-commit] [--message M] [<doc>...]` brings documents to the 0.0.6 format (see
[document files](document-files.md)). With no `<doc>`, it takes every document in the workspace. For each one it:

1. renames `writer.yaml` to `state.yaml` (the same bytes); a document with neither gets an empty `state.yaml`;
2. writes `recipe/lock.yaml` when it is missing;
3. moves `current` (as `main`) and `heads` from the state file to `heads.yaml`, moves `current_md_sha` to your own
   `.state/<user>.yaml` (never committed), and drops `last_step_id` (see
   [main and your current version](document-files.md#main-and-your-current-version-headsyaml-and-state));
4. takes `current.md`, `current.html`, `current.files.json` and `graph.md` out of git (`git rm --cached`: they stay on
   disk). Add `<docs>/*/current.*`, `<docs>/*/graph.md` and `<docs>/*/.state/` to the workspace's `.gitignore` first
   (`dockitchen init` writes them for a new workspace), or the next `git add -A` tracks them again.

It prints `<doc>: <steps>` for each document it changes, then `<n> documents changed`, and makes one commit with your
git identity: `Migrate to DocKitchen 0.0.6 document format` (`--message` replaces it, for example to add a trailer;
`--no-commit` leaves the commit to you, with step 4's removals staged). When step 4 removes files, the commit takes the
whole index, so changes already staged refuse the run before it changes anything (exit 2; commit or unstage them,
then run `migrate` again). It never pushes, whatever `git.sync` says; with `git.sync: auto` it pulls
first, as every change does.

- `--dry-run` prints what would change (`<n> documents would change`) and writes nothing.
- A document that holds both `writer.yaml` and `state.yaml` is refused by name (`refused <doc>: ...`) and left as it
  is. The others are still migrated; the command then exits 2.
- A second run changes nothing (`0 documents changed`, no commit).
- Nothing else under `recipe/` or `build/` changes. `recipe/locks.yaml` is never touched.

Documents not migrated yet still work: every command reads `writer.yaml` when there is no `state.yaml`, and the first
change it writes moves the state to `state.yaml`.

### `dockitchen add <doc> plugin`

`dockitchen add <doc> plugin --plugin NAME [--set KEY=VALUE]... [--after STEP] [--unreproducible]` adds a step that runs a
step plugin (see [the plugin API](plugin-api.md)) to the document, as `add <doc> python` adds one that runs a script.
`NAME` is a step plugin that `dockitchen plugins` lists; an unknown name is refused (exit 2) with the names that exist.
Each `--set KEY=VALUE` is a parameter for the plugin: a number, `true`, `false`, a JSON array or a JSON object keeps its
type, anything else is a string. Without `--set` the step records no parameters. `--plugin` belongs to this action only.
Then `dockitchen run <doc> <step>` runs it; the plugin sees the document, the target and the note, and returns a new
document. Use `--unreproducible` when the plugin reads something outside the workspace: replay and `check-replay` then
reuse its last output.

### `dockitchen add <doc> edit --scope paragraphs` (a batch edit)

`dockitchen add <doc> edit --scope paragraphs --body-file edits.yaml [--after STEP]` adds one `edit` step that changes
several paragraphs or images at once, with no model call (0.7). The file is `edits:`, a list of `{target, text}`: each
`target` a paragraph (`p3`) or an image (`img:hero`, `img:hero.caption`), each `text` its new text, as a single
`--scope paragraph` (or `image`) edit would take it. Each target is checked against the parent's document and pinned with
its own base; the step's `target:` is the targets joined by commas (`p3,p7,img:hero`). A target that is not in the
document, a target named twice (an image and its caption count as one), a heading or the title, no entries, or more than
50 are refused (exit 2) and nothing is written. Then `dockitchen run <doc> <step>` applies them all in one run. When a
replay finds that any target changed underneath the step, it stops as an edit conflict naming every changed target;
`keep-edit` re-pins every entry, `edit-to-revise` turns the batch into a revise of the whole document, and `retarget` is
refused. When a target is gone from the document, the replay stops with `missing-target` naming it, and `keep-edit`
alone refuses: `dockitchen keep-edit <doc> <step> --drop-missing` (0.7.1) drops the entries whose target is gone,
re-pins the rest and records the dropped targets on the step (`dropped:`, and `dropped` in its `--json`); when every
target is gone it refuses, so turn the step into a revise or drop it. Each entry's text comes back exactly as given
(a text YAML would change, such as one with NEL, U+0085, is written double-quoted), with CRLF and a lone CR made LF
as in a single edit's body. The MCP tool `edit_many` makes this
step, and so does the app's Rebuild when you edited two or more paragraphs (one paragraph stays a single edit).

### `dockitchen add-image`

`dockitchen add-image <doc> --target ID (--file PATH | --url URL) (--alt TEXT | --alt-file PATH) [--caption TEXT |
--caption-file PATH] [--where after|replace] [--after STEP]` puts an image into the current draft. The image must be a PNG, JPEG, WebP
or GIF of at most 10 MB (sniffed from its first bytes; SVG is refused). It is stored as `images/out/<doc>-<slug>.<ext>`
(the slug comes from `--alt`; `-2`, `-3` if taken), then an `edit` step (no model call) puts it in and runs. `--target`
is a paragraph or image id of the draft, or a named placeholder (`img:hero`). `--where after` adds the image after the
target; `replace` swaps the target for it; the default is `replace` when the target is an image, else `after`. A `--url`
must be http or https and resolve only to public addresses (so are its redirects, at most 3). Any refusal exits 2,
stores no file and adds no step; if the step cannot be added or run, the stored file is removed again. Under `--json`
the object has the usual step fields (`path` is the step folder) and `image`, the stored file. `--alt-file` and
`--caption-file` read the text from a UTF-8 file (the app passes free text that way). `--after STEP` names the draft
the caller showed; when it is not the current one the command refuses ("the draft changed") and changes nothing (the
app sends it, and answers 409).

### `dockitchen remove-image`

`dockitchen remove-image <doc> --target ID [--after STEP]` takes an image, or a placeholder (`img:hero`, a Missing
image box), out of the current draft. It adds and runs an `edit` step (no model call) whose new text is empty: an
empty edit of an image removes it, so the removal replays and shows in the history like any hand edit. `--target` is
the image's id (a paragraph id such as `p3` that holds an image, or `img:name`). A text paragraph is refused ("is not
an image"), as is a target not in the current draft and an `--after STEP` that is not the current one ("the draft
changed"); a refusal exits 2 and adds no step. The image's file stays under `images/`: other steps may refer to it.
Under `--json` the object has the usual step fields and `removed`, the id taken out. The app's Image dialog (Remove this
image) and the `remove_image` MCP tool run it.

### `dockitchen remove-slot`

`dockitchen remove-slot <doc> --target ID [--after STEP]` (0.6) takes the open slots (`[story needed: ...]`, `[TODO]`
and the other bracketed notes a draft leaves for a person) out of one paragraph of the current draft, so a draft the
publish check refuses for them can go out without one. The rule: every sentence that holds a slot goes, lead-in and
all ("Here is what that looks like in practice: [story needed: ...]." goes whole); a sentence ends at `.`, `!` or `?`
followed by a space or the line's end, and a slot followed by a capital letter, another bracket or the line's end is
its own sentence. Lines left empty or holding only a list marker go too; a paragraph that was only slots is removed.
It adds and runs an `edit` step (no model call), so the removal replays and shows in the history like any hand edit.
A target that is not a text paragraph or has no slot is refused, as is one not in the current draft and an `--after
STEP` that is not the current one ("the draft changed"); a refusal exits 2 and adds no step. Under `--json` the object
has the usual step fields, `removed` (the paragraph's id), `taken` (the sentences taken out) and `text` (its new text,
empty when it is gone). The Publish box's Remove the slot button runs it.

### `dockitchen diff`

`dockitchen diff <doc> <a> [<b>] [--paragraphs]` shows what changed. With one step, it prints the change that step
made (its run's `diff.md`); with two, a unified diff of their documents. `seed` has no diff. `--paragraphs` (0.6.1)
lists the changes paragraph by paragraph instead, one line each: `<paragraph> <kind>`, where the kind is `changed`,
`added`, `deleted` or `moved`, then its causes in brackets when they are known without a model call: `comment <id>`,
`<point> of <review>` (when an apply step applied one change), `hand edit by <who>`, or `revert of <step>`. With
paid attribution on, a cause the matching call found ends in `(matched)`, and a change nothing asked for says `no
point or comment asked for this` (see [`dockitchen attribute`](#dockitchen-attribute)). It prints
`no changes` when there are none. With `--paragraphs`, a review step (it changes no text) is refused. Under `--json` the object has `a`,
`b`, `diff` and, with `--paragraphs`, `paragraphs`: each with `para`, `kind`, `old`, `new` and `causes` (`block` for a
table, a code block or an image, which is one whole block). Between two steps the causes are always empty. The `diff`
MCP tool runs it (`paragraphs: true` adds `--paragraphs`).

### `dockitchen revert`

`dockitchen revert <doc> <step> (--all | --paragraph ID ... [--expect ID ...]) [--after STEP]` (0.6.1) takes back changes `<step>`
made, as one new `revert` step with no model call. A changed paragraph gets its old text back, an added one comes
out, a deleted one goes back in its place with a new id, and a moved one moves back. `--all` takes back every change
(the app's Revert whole step); `--paragraph`, repeatable, names the changes to take back (their ids come from
`diff --paragraphs`). Give one or the other. A change made for a review point takes back every paragraph that point
changed. Only the document's current version can be reverted: `<step>` must be its `main` step and your current step
too, and it cannot be a review or the first draft. `--after STEP` names the version the caller read; when it is not
the current one the command refuses ("the draft changed"). `--expect`, repeatable (0.6.2), names the paragraphs the
caller showed would go back with `--paragraph`; when the changes it would take back now differ (the paid matching
finished, or grouped them anew, after the page was drawn) it refuses with "look again". The app's Revert paragraph
sends them. A refusal exits 2 and adds no step.

The points it takes back are settled: `review-points` shows them `settled`, and a Rebuild or a replay leaves them out.
The comments whose changes it takes back get `outcome: declined`. To undo a revert, revert the revert step with
`--all`: the text, the points and the comments go back as they were. It prints `reverted <paragraphs> of <step> as
<new step> (no model call)`, then a line for each point settled or put back and each comment declined or no longer
declined. Under `--json` the object has the usual step fields, `reverts`, `reverted` (the paragraphs), `settled`,
`unsettled`, `declined` and `reopened`. The app's Changes in this step tab and the `revert` MCP tool run it.

### `dockitchen attribute`

`dockitchen attribute <doc> <step> ... [--after-job]` (0.6.2) matches each change of a writing step to the review
point or comment that asked for it, in one model call per step: paid attribution. It is off until the workspace sets
`defaults.attribution` ([the workspace file](workspace-file.md#defaults)); while it is off the command refuses. A
step gets matching when it is an `apply-review` step, or a `revise` or `rewrite` that applied comments. Only changes
no free cause explains are sent (see `diff --paragraphs`), so a step whose every change has a free cause makes no
call. The model is `defaults.attribution.model`, else the workspace's review model; on a server, the review model
its admin configured (the workspace's `model` is ignored there). A reply of `none` stores no point, and only the
leading list of labels counts (`C1: none (P2 is close)` matches nothing).

DocKitchen runs it on its own after such a step commits, never while the document is busy. On a server, when a job
that ran such steps ends, the server queues `attribute ... --after-job` as a job of its own on no document, asked by
the same person: the daily budget and the API spend cap check it at submit and at claim like any job, its calls count
in that person's usage and its cost in the spend, and when one refuses it the match is marked failed with the reason
(Retry). Its calls were already counted in the daily budget by the estimate of the job it follows, so it adds none
again. Only the steps the job itself ran are matched, never ones its auto-sync pull brought in; the same goes for a
step command at a terminal. Without a server a job's worker runs it after the job, and a step command at a terminal after its commit.
With it on, the estimates of a draft, a review that applies, apply points and a Rebuild count one more call per apply
or comment revise, as a maximum. Replay, loop and branch plans count its calls (`replay` adds them to its total; `loop` and `branch` say
`matching changes to points: up to N model calls` and add them to the `ceiling:` line). Run it yourself to retry one
that failed. The result is kept per run in `<doc>/.state/attribution/<step>/<run>.json`, which is never committed;
`diff --paragraphs`, the MCP `diff` and the app's Changes in this step tab show what it found. The tab says
it is waiting while its job is queued, "Matching..." while it runs, "Matching changes to points failed" with a Retry
button when it failed (or did not finish within 15 minutes and has no job queued or running), and that it is off when
it is. Retry is refused while a matching job for the step is queued or running. It prints `matched <step>: N changes to a point or comment, M that
nothing asked for (K model calls)`, or `matching <step> failed: <why>` and exits 2. `--after-job` skips steps that get
no matching, does nothing when it is off, and exits 0. Under `--json` the object has `doc` and `attribution`, one
result per step.

### `dockitchen make-image`

`dockitchen make-image <doc> --target ID (--body TEXT | --body-file PATH) [--where after|replace] [--after STEP]`
adds a step of the document's image maker, as the app's Make image does, without naming the maker: it is the
template's `image_maker`, else `defaults.image_maker` in the workspace file or org pack (`dockitchen status` prints
it). The body is the description of the image. A `--target` named `img:...` (an image or a placeholder) makes an
image step that replaces it; any other id a paragraph step that adds the image after it; `--where` overrides that.
`--target img:hero` on a draft that has no hero first adds and runs a `hero-placeholder` step (a bundled step, no model
call) that puts an `img:hero` placeholder under the title, where the templates put the hero; the maker's step then
replaces it, so the image is the hero the publishers look for.
The step is `dockitchen add <doc> plugin --plugin <maker> --scope paragraph|image --target ID --set where=...`; when
the setting is `image_maker: {plugin: <maker>, params: {...}}`, each param comes first as its own `--set key=value`
(`where` is always Make image's own), so the maker reads them in `ctx.params` and the recorded step replays with them.
Template and settings validation already refuse a text param that would be recorded as another value (`"3"` read
back as the number 3), so a valid setting always records as written. The step has not run: `dockitchen run <doc>
<step>` runs it, with up to the maker's `max_calls` model calls. It refuses (exit 2, no step) a document with no
image maker ("this document has no image maker", with the reason in brackets when the setting is malformed), a
document with no draft, a
target not in the current draft, and an `--after STEP` that is not the current one ("the draft changed"). The app's
Make image route and the `make_image` MCP tool run it, then `run`.

### The voice: `new --voice` and `add draft --voice`

`dockitchen new <doc> --template NAME ... --voice writers/<name>` starts a document in that voice, and `dockitchen
add <doc> draft --voice writers/<name>` picks it when drafting; either records it in the document's `state.yaml`
(`voice`, `voice_from: document`), and every writing step after uses it. Without `--voice`, `new` records the
requester's favorite voice (a server job's account, **Your voice** in Settings) as `voice_from: favorite`. A writing
step's voice is, in order: its template's voice when the template says `voice_locked: true`; the document's recorded
voice; the template's `voice`; the workspace's `defaults.voice`. The step records it (`persona`) and where it came from
(`voice_from`: `locked`, `document`, `favorite`, `template` or `workspace`). A voice that does not exist, and any voice
but its own on a template that locks its voice, is refused (exit 2).

### `dockitchen set-inputs`

`dockitchen set-inputs <doc> --inputs-file FILE` changes a document's template inputs (its working title and notes)
and rebuilds `recipe/seed.md` from them with the template snapshot the document was made with (`recipe/template/`),
never the template today. `FILE` is a YAML map of the input keys to change; the others keep their values, and the
template's checks apply as in `new`. It reruns nothing: the steps that read the seed go out of date, and `dockitchen
replay <doc> seed` redrafts. Putting back the inputs the first draft was made from gives that draft's seed again, so
nothing is out of date. A document not made from a template's inputs (no `recipe/inputs.yaml`, or a seed with no
template part markers) is refused (exit 2). Under `--json` the object has the usual `doc`, `step` and `path`, `seed_changed` and `stale` (the
steps out of date now). The app's Notes view saves through it, with `--respect-claims`.

### `dockitchen docs`

`dockitchen docs [--json]` lists the workspace's documents, one line each: `<doc>  <template>  main <step>  current
<step>`, then `  published <targets>` and `  claimed by <who>` when they apply. `--json` puts `documents`, each with
`name`, `template`, `main`, `current`, `published` and `claimed_by`. The `list_documents` MCP tool runs it.

### `dockitchen review-points`

`dockitchen review-points <doc> <step> [--json]` lists the numbered points of a review step's latest run, one line each:
`<reviewer> <number> [<severity>]`, then `picked` when the meta-reviewer picked it, `settled (reverted: it stays out)`
for a point a revert on the current version took back (0.6.1; a Rebuild and a replay leave it out), `[web: needs a
person]` for a point by a reviewer that read the web (never applied on its own), then the text. `--json` puts `doc`,
`step`, `points` (each with `reviewer`, `number`, `severity`, `text`, `picked`, `web`, `needs_person`, `held`,
`settled`), `picked` (the meta-reviewer's
picked lines) and `held` (its picks that wait for a person). Read-only. The `review_points` MCP tool runs it.

### `dockitchen think`

`dockitchen think <kind> --notes-file=<f> [--template=<t>] [--json]` makes exactly one model call on a writer's notes,
before there is a document: the New document page's Think helpers and its template suggestions run it as a background
job. The notes (a working title and the notes, as text) are read from the file, never from the command line. `kind`
is `suggest-template` (the two templates that fit the notes best, each with a one-line reason; only templates that
exist), `angles` (four angles, each a working title and why it works), `questions` (four questions that would make the
piece better), `reader` (one paragraph: how the template's reader reads the notes) or `outline` (five to seven section
headings). `--template` tells the helper what the document will be. The call goes through the workspace's backend for
the writer role, with the kind's short prompt from the package. Nothing is written to the workspace. `--json` puts
`kind` and `items`.

### `dockitchen add <doc> review`

`dockitchen add <doc> review [--scope document] [--reviewers a,b]` adds a review step. Without `--reviewers` it uses the
document's panel (the template's), the same panel the review after a draft uses.

### `dockitchen branch`

`dockitchen branch <doc> <step> [--version "name: instruction"]... [--versions-file FILE] [--version-set
name.key=value] [--then review|none|loop:<until>[:<rounds>]] [--pick human|judge] [--resume] [--yes]` tries several
versions from one step. `--versions-file FILE` reads the versions from a YAML file, a mapping of version name to its
instruction, so an instruction with quotes, a `$` or several lines needs no escaping; use it in place of `--version`
(the MCP `branch` tool does). A version's value may also be a mapping, `name: {instruction: ..., label: ...}`, to give
its label (shown on the canvas) without a `--version-set`; a plain string still means the instruction. Without `--yes` it shows the plan and the model-call count and changes nothing.

### `dockitchen comment add`

`dockitchen comment add <doc> (--body TEXT | --body-file FILE) [--step ID] [--target ID] [--quote TEXT] [--request
--assign NAME ... [--due YYYY-MM-DD] [--review --to DEST [--set key=value]... [--reviewer-name TEXT]]]` leaves a comment on a document and commits its file,
`<docs>/<doc>/comments/<id>.yaml`. `--step` defaults to the step `main` shows; `--target` is an element id such as
`p3`; `--quote` (at most 500 characters) is the words it is about. With `--request` the comment asks someone to act
(`--assign`, repeatable, is then required). With `--review` too (0.7) it asks one person, not the author, to review the
document before it is published live to `--to` (with the publish settings `--set`, which the yes covers): on a team
server nothing is published live until they accept it or the author cancels; one review request may be open per
document. See [Ask for a human review](../how-to/ask-for-a-human-review.md). `@name` in the body mentions a person. It prints
`comment <id> on <doc> (<step>)`; `--json` puts `comment` (the file's keys) and `commit`. See
[comment and claim](../how-to/comment-and-claim.md).

### `dockitchen comment list`

`dockitchen comment list [<doc>] [--all | --resolved] [--assigned-to NAME|me] [--requests] [--reviews] [--json]` (`--reviews`: review requests only; `me`: the person running it) prints one line per
comment: `<id>  <doc>  <step>  <kind>  <status>  <author>: <first 60 characters of the text>`. Open comments only, unless `--all` or
`--resolved`. `no open comments` when there are none. `--json` puts `comments`.

### `dockitchen human-review`

`dockitchen human-review <doc> <id> accept|changes|cancel|move [--version STEP] [--note TEXT | --note-file FILE]
[--reviewer NAME [--reviewer-name TEXT]]` (0.7) answers a review request (`comment add --review`). `accept` and
`changes` need `--version`, the document's `main` step the reviewer read (a document that moved on since is refused):
they add a `human-review` step after `main`, holding the answer and what the yes covers (the text, its image files,
the title and publish settings, the destination), move `main` to it and resolve the request. `changes` needs a note,
which also becomes an open comment on the draft. The author of the request can't accept or ask for changes; on a team
server only a person in the web app can (MCP never). `cancel` and `move` (ask `--reviewer` instead) are for the author
only. A `human-review` step is never added with `add`, run with `run`, replayed or counted stale. `--json` puts
`comment`, `answer` and, for accept and changes, `step` (and `change_comment`).

### `dockitchen comment reply`

`dockitchen comment reply <doc> <id> (--body TEXT | --body-file FILE)` adds a comment to a thread (its `thread_parent`
is `<id>`) and commits it.

### `dockitchen comment resolve`

`dockitchen comment resolve <doc> <id> [--note TEXT] [--outcome done|declined]` marks a comment resolved
(`resolved_by`, `resolved_at` and the note are added to its file) and commits it. `--outcome declined` (0.6.1) says the
person kept the old text instead; a comment already resolved takes it too and keeps its resolution. `--outcome done`
says it was made as asked. A revert of a comment's change declines the comment on its own.

### `dockitchen comment reopen`

`dockitchen comment reopen <doc> <id> (--hint TEXT | --hint-file FILE)` (0.6.2) is the web app's **Try again…**: it
opens a resolved comment again with a hint, what to do differently this time, and commits it. Its file gets `hint`,
`reopened_by` and `reopened_at`, and loses its resolution (still in git's history). The next rebuild applies the
comment with the hint: its revise step reads the body, then `This was tried before and was not right. This time:
<hint>`. An open comment or a reply is refused. `--json` puts `comment` and `commit`.

Comment commands always commit their one file, in both `git.sync` modes. Under `auto` they pull first and push after.
A comment is never read into a prompt, a template snapshot or a step's inputs, except by the rebuild that applies it.

### `dockitchen claim`

`dockitchen claim <doc> [--note TEXT] [--hours N] [--force]` says you are working on a document. It writes
`.claims/<doc>.yaml` at the workspace root (`who`, `since`, `note`, `expires`; 24 hours unless `--hours`) and commits
it. A document someone else has claimed (and not let expire) is refused (exit 2) unless `--force` takes it over.
A claim never blocks a command by itself: a command that makes steps on a document claimed by someone else prints
`warning: <doc> is claimed by <who> until <time>: <note>` and runs. With `--respect-claims` it stops with exit 2 instead.
`--json` puts `claim`, `commit` and `pushed`.

### `dockitchen unclaim`

`dockitchen unclaim <doc> [--force]` removes your claim and commits that. Another person's claim needs `--force`; a
document with no claim exits 2.

### `dockitchen claims`

`dockitchen claims [--json]` lists every claim that has not expired, one line each: `<doc>  <who>  since <time>
until <time>  <note>`; `no claims` when there are none. `--json` puts `claims`.

## Many documents and templates

See [make many documents](../how-to/make-many-documents.md) for a worked example.

### `dockitchen batch`

`dockitchen batch <template> <inputs.csv|dir/> [--draft] [--yes]` makes one document per CSV row, or one per file in
a folder.

- In a CSV, the columns are the template's input keys, plus an optional `doc` column with the document's name.
  Without `doc`, the name is a slug of the row's first required input (`Why tests fail` becomes `why-tests-fail`).
- In a folder, each file (hidden files skipped) becomes the `sources` input of one document, named after the file. The
  template must have a `sources` input.

It prints the names, then `<n> documents; <m> model calls`: with `--draft`, `m` is `n` times the template's
first-draft cost (`dockitchen template show`); without it, `0`. Without `--yes` it stops there and prints
`nothing created; add --yes`.

With `--yes` it runs `new` for each row and, with `--draft`, that document's first draft (`add <doc> draft` and
`run`), one row at a time, and prints `<doc>: done` or `<doc>: failed (exit <code>)`. Names that repeat, already
exist or are not valid refuse the whole batch before anything is created (exit 2). A row that fails later (a missing
required input, a stopped draft) is reported and the other rows go on; the last line is `<n> done, <m> failed`, and
the command exits 1 when any row failed.

### `dockitchen again` and `dockitchen template rule add`

`dockitchen again <doc> <new-doc> [--input KEY=VALUE]... [--inputs-file F]` makes a new document on the same template
as `<doc>`, with `<doc>`'s inputs copied and the given ones replacing them (`title` and `question` are not copied: a
new document needs its own). `--inputs-file F` is a YAML map `KEY: TEXT` with the meaning of repeated `--input`; the
result is byte for byte what the same flags give, and a flag wins over the file.

`dockitchen template rule add <template> (<rule> | --rule-file F) [--by NAME]` adds a must/never line to a template
and commits it. `--rule-file F` reads the line from `F` (trailing newlines dropped) so free text need not travel on
the command line; give the rule or the file, not both.

### `dockitchen template adopt`

`dockitchen template adopt <doc> <template> [--switch] [--plan]` puts a document on a template. A document with no
template gets the template's snapshot (`recipe/template/`) marked legacy, and nothing goes out of date. `--switch`
replaces the template of a document that has one; the seed and the steps stay, and the steps that depend on the
template go out of date (it prints them and the replay's model calls; `replay <doc> seed` reruns them). It reruns
nothing either way. It makes steps in the sense above: the step line, the claims check under `--respect-claims`,
and under `git.sync: auto` a pull, a commit and a push; on a team document it is refused locally, like every such
command. `--plan` (with `--switch` for a document that has a template) changes nothing: it prints the steps the
adoption would put out of date and what a replay would cost, working them out from a copy of the new snapshot in a
temporary folder, never in the document's own; `--json` adds `plan: true`. The app's Notes view shows that plan
before its **Switch** (or, for a document with no template, **Attach a template**) runs the command.

### `dockitchen save-template`

`dockitchen save-template <doc> <template> [--input KEY=TEXT]... [--inputs-file F] [--extends T] [--yes]` makes a new template from one
document:

- `brief.md` is the document's seed, without the template markers. Each `--input KEY=TEXT` replaces `TEXT` in it with
  `{KEY}` and adds `KEY` as a required input. Text the seed does not contain is an error (exit 2).
  `--inputs-file F` reads the same pairs from a YAML map `KEY: TEXT` (every value text), so the text never has to
  travel on the command line; the result is byte for byte what the same `--input` flags give. Pairs from the file
  come first, then the flags.
- `shape.md` lists the `##` headings of the document's `main` version, in order. The template's own
  `shape.required` is empty; the sections its destinations require are added, or the template would not load.
- The steps come from the document's template snapshot (their instruction files are copied into the new folder), the
  review panel and the voice are the ones the document uses, and the destinations are the document's.
- `examples: [<doc>]`, `version: 1`. `--extends T` makes it a child of `T`.

Without `--yes` it prints the `template.yaml` it would write and writes nothing. With `--yes` it writes
`<templates>/<template>/` and commits it (`Template: <template> v1 (new, saved from <doc>)`) as every template change
is committed (see Git sync below). A template name that exists is refused.

`dockitchen save-template --from <d1> <d2> [<d3>...] <template> [--extends T] [--yes]` makes one from several
documents. One model call reads their `main` versions and writes the shape and the rules. The model is the
workspace's `defaults.models.template`, else the engine's judge model. The brief takes a `title` and a `brief` input;
the steps, panel, voice and destinations come from the first document; the examples are all of them. Without `--yes`
it prints the call it would make and makes none.

### `dockitchen example add`

`dockitchen example add <template> <doc>` adds a document to the template's `examples` (the published documents its
writer is shown). The document must be made from that template. It is a template edit: the version goes up by one
and the change is committed as `Template: <template> v<n> (examples), ...`, the way `template apply-edit` commits.
Documents made before the change keep their snapshot; new ones see the example.

### `dockitchen example remove`

`dockitchen example remove <template> <doc>` takes a document out of the template's `examples`, as a template edit
(version up by one, one commit).

### `dockitchen example suggest`

`dockitchen example suggest <template> [--json]` lists the documents made from the template since its newest example
whose latest `score` step scored at least the examples' best, best first (any scored document when no example has a
score). It writes nothing and makes no model calls.

## Test and CI

See [test a template](../how-to/test-a-template.md) and [run DocKitchen in CI](../how-to/run-dockitchen-in-ci.md) for
worked examples.

### `dockitchen test`

`dockitchen test [<template>...] [--all] [--case NAME] [--json] [--report FILE]` checks each template's test cases. A
case is a folder `templates/<template>/tests/<case>/` (the template's own folder, committed with it) that holds:

- `case.yaml`: `from` (the document), `step`, `template_version` (the template's version when the case was added),
  `added`, `draft_note` and `checks: {voice}` (the voice check's result then: `ok`, `fail`, or `none`);
- `inputs.yaml`: the document's inputs, copied byte for byte;
- `approved.md`: the text of the document's `main` version, with LF line ends on every system;
- `sources/`: the document's source files, when it had any.

The folder is never copied into a document's template snapshot, shown in the app's template viewer (which is
read-only) or the Library, or listed
as a template, so adding a case changes no document. For each case, with no model call, the check:

1. reads the case files (a folder with no `case.yaml`, or an unreadable file, is one failed case with the reason, and the
   other cases still run);
2. loads the template as it is now, and checks the inputs against its input list (`inputs no longer fit <t>: ...`);
3. assembles the seed (`the seed no longer assembles: ...`);
4. checks `approved.md` against the template's required shape and `shape.checks` (`approved output: <problem>`);
5. runs the voice's `check.py` on `approved.md`. It has 120 seconds; a check that runs past that, with everything it
   started, is the problem `the voice check timed out (<voice>, 120 s)`. A voice check that had already failed when the
   case was added is noted (`voice check failed when approved (not counted)`) and does not fail the case.

It checks by code, never by comparing words with a model's new text: that is what `--live` is for. When the template's
version is not the one the case was added with, the result adds a note (`approved with v1, template now v2`).

It prints `<template>/<case>: ok` or `FAIL` with each problem indented under it, then `<n> cases, <m> failed`. A
template with no cases prints `<template>: no test cases (dockitchen test <template> --add <doc>)`. Exit 0 when every case
is ok, 1 when any failed, 2 for an unknown template or `--case` or no template named (use `--all`). `--json` prints
`{cases: [...], failed}`. `--report FILE` appends `## DocKitchen template tests` and a table (`template | case | result |
problems`) to FILE, which is how the GitHub Action fills the job summary; FILE's folder must exist.

`dockitchen test <template> --add <doc>...` adds a case from each finished document. It prints the case's folder for
each one it makes. It refuses (`error: ...`, exit 2, and the other documents are still added) a document that was made
from another template, has no run on `main` (only a seed), has no `recipe/inputs.yaml`, whose approved text fails the
shape or whose voice check times out, or whose `sources/` holds a symlink (a case copies real files only), and a case
that exists, unless `--replace` makes it again (the old case stays when the new one fails). `--from-examples` adds a
case from each of the template's examples. Both take exactly one template.

`dockitchen test <template> --live [--yes]` runs the template as it is now on each case's frozen inputs, with real
model calls. It works in a temporary copy of the workspace, so no document of yours changes, and it includes template
files you have not committed, new ones too. For each case it makes the draft (the case's `draft_note` is the instruction)
and runs the template's review round, then prints the word count of the approved text and the new draft, the shape
problems and the voice check of the new draft, how many points each reviewer raised by severity, and a diff of the
draft against `approved.md`. Without `--yes` it makes no call and prints the cost: `live test of <n> cases costs <m>
model calls; add --yes`. With `--yes` it ends with `<n> cases, <e> errors, <s> with shape problems`; exit 1 when a new
draft has shape problems or every case errored. `--report FILE` appends the same as Markdown, `--json` as data.

### `dockitchen ci`

`dockitchen ci [--since REF] [--yes] [--pr] [--base BRANCH]` regenerates the documents made from repo files that
changed. A template input with `type: file` is a path relative to the workspace root. At `dockitchen new`, the path must
name a UTF-8 file of at most 1 MB inside the workspace (a link out of it is refused); `inputs.yaml` records the path and the
seed holds the file's text, frozen, so a replay never reads the file again. Inputs of the other types behave as before.

`ci` compares `REF` (default `HEAD~1`) with `HEAD`, finds each document whose file inputs are among the changed files,
makes its seed again from the document's own template snapshot (never today's template) and the files as they are now,
and runs `dockitchen replay <doc> seed --stale-only --yes`, so only the steps the new text makes stale run again. A
document whose file was deleted, moved or lies outside the workspace is listed and skipped, with the reason.

- Without `--yes`, it lists each document, the files that changed and the replay plan, and changes nothing.
- With `--yes`, it regenerates in place and exits with the worst replay code.
- With `--yes --pr`, it refuses a working tree with uncommitted or untracked changes (exit 2; ignored files do not count)
  and then makes a branch `dockitchen-ci/<YYYYmmdd-HHMMSS>`, commits one commit per document
  (`Regenerate <doc> after a change to <files>`), pushes the branch and opens one pull request with `gh pr create`
  (`pull request: <url>`). Whatever happens, it checks the branch it started on out again and never pushes that
  branch. If the push fails or the run is stopped after a commit, the `dockitchen-ci/...` branch is kept with the
  commits and named (`your regenerated documents are on branch <name>`); it is deleted only when it has no commit. On a
  detached `HEAD` give `--base`, the pull request's base branch (default: the current branch). `--pr` without `--yes`
  exits 2. With nothing to regenerate it prints `nothing to regenerate` and exits 0; when every document comes out
  unchanged it makes no pull request. If `gh` fails, the branch is pushed and the message says so, exit 2.
  A replay that stops is still committed, and the pull request shows `replay exit <code>`.

### `dockitchen github-action`

`dockitchen github-action {test|publish|ci} [args]` is what the [GitHub Action](../how-to/run-dockitchen-in-ci.md) (the
repository's `action.yml`) runs. It sets the commit identity of the repo from `DOCKITCHEN_GIT_NAME` and
`DOCKITCHEN_GIT_EMAIL` (repo-local), and then:

- `test`: `dockitchen test --all --report $GITHUB_STEP_SUMMARY` and your `args`.
- `publish`: `dockitchen publish --pending --json` and your `args`. It prints one line per request and writes a table
  (`file`, relative to the workspace, `document`, `target`, `status`, `step`, `path`, `error`) to the job summary.
- `ci`: `dockitchen ci --since <the push's earlier commit, else HEAD~1> --yes --pr` and your `args`. It runs only on
  a `push`, `schedule` or `workflow_dispatch` event (or with no `$GITHUB_EVENT_NAME`, a local run); any other event,
  `pull_request` included, exits 2. A push's earlier commit that the checkout lacks stops it with `the push's previous
  commit is not in this checkout (force-push or shallow clone)` (exit 2); a missing `HEAD~1` says `check out with
  fetch-depth: 0`. `$DOCKITCHEN_CI_BACKEND` sets `WRITER_BACKEND` for the run.

The exit code is the command's; an unknown mode exits 2. Model keys and `GITHUB_TOKEN` reach the commands only through
the environment, and nothing prints an environment value.

## Plugins and sites

### `dockitchen plugins`

`dockitchen plugins [--config FILE] [--json]` lists the plugins of every kind (backend, step, destination,
image_maker, notifier) that won, one `<kind> <name> <source>  (allowed: <why>)` line each (`bundled`,
`entry-point:<package>`, `pack:<path>` or `workspace:<path>`; why it may run: built in, named in the server's
`plugins.allow`, installed with no allowlist, or workspace code under `code_approval`). A `shadowed:` block lists
plugins that lost to a higher one of the same kind and name, a `blocked:` block lists installed plugins the server's
allowlist stops (never imported), and a `refused:` block lists plugins that failed to load or clashed with a built-in,
with the reason. A built-in always wins a name clash; among the rest, workspace, then pack, then entry point. A
destination named in the older `publishers:` map wins over a plugin at publish time and is listed with the source
`publishers:<path>`; the registry plugin it beats is listed under `shadowed:`. A map entry named like a built-in
destination is refused (listed under `refused:`, "rename it"; 0.7): the built-in is used, and a publish to it warns. `--config` judges installed plugins by
that server config's `plugins: allow:` (exit 2 when the config is bad). `--json` prints
`{plugins, shadowed, blocked, refused}`; a plugin row has `kind`, `name`, `source`, `api_version`, `api` (the plugin
API range it declared), `allowed` and `why`. See [the plugin API](plugin-api.md).

### `dockitchen plugin check`

`dockitchen plugin check <name> [--kind backend|step|destination|image_maker|notifier]` runs a plugin against its
contract, with no model call. It prints each problem and exits 1, or prints `plugin <name>: ok` and exits 0. A
`note:` line says what could not be exercised (a destination with no contract settings cannot have its dry run
checked; an installed image maker's `generate` is not run); a note is not a failure. Without `--kind` it checks every
kind that has a plugin of that name. The backend, destination, image maker and notifier checks run in this process
inside an empty recorded-HTTP replay, building the plugin included: one that sends a request, connects a socket or
looks up a host name fails. A step is different: checking it runs its command as a subprocess, which is not
sandboxed and can reach the network or the disk like any program you run, so it asks for approval first like a run.
A destination that gives `CONTRACT_TAPE` also has one real publish run against that recorded-HTTP
tape (see [the plugin API](plugin-api.md#recorded-http)).

### `dockitchen plugin new`

`dockitchen plugin new <kind> <name> [--dir FOLDER]` makes a starter package for a plugin of any kind (`backend`,
`step`, `destination`, `image_maker`, `notifier`): the package `dockitchen-<name>` (import name `dockitchen_<name>`,
hyphens as underscores) in `./dockitchen-<name>`, or in `FOLDER`, which must not exist or must be empty. `<name>` is
lowercase letters, digits and single hyphens, starting with a letter. The package has a `pyproject.toml` with the
`dockitchen.plugins` entry point, `src/dockitchen_<name>/plugin.py` with a small working plugin, a `plugin.yaml`
manifest for a step or a destination, `tests/test_plugin.py` (the contract check and a test of what it does; a
destination's runs against a recorded-HTTP tape), a README, a `.gitignore` and `.github/workflows/ci.yml`, which tests
every push and publishes a `v*` tag to PyPI with trusted publishing. After `pip install -e ".[test]"` it passes its
own tests and `dockitchen plugin check <name>`. It prints the next steps and exits 0, or exits 2 for a bad name or a
folder in use, writing nothing. See [Write and share a plugin](../how-to/write-and-share-a-plugin.md).

### `dockitchen pack check`

`dockitchen pack check <path>` runs the pack rules on a pack folder before it is shared: the allowlist of file types
and paths, `dockitchen.pack.yaml` (its `format`, schema and `requires`), the contents list against the files, each
template's keys and parts, each reviewer's header (no `web:`, no `model:`, a built-in `engine:`), and the size and
file-count limits. It prints every problem, one per line naming its file, and exits 1; or prints `pack <name>: ok`
and exits 0. Nothing is fetched, run or changed. `--json` prints `{path, name, ok, problems}`. See
[the pack file](pack-file.md).

### `dockitchen pack new`

`dockitchen pack new <name> --from <item>... [--summary TEXT | --summary-file F] [--licence ID] [--maintainer HANDLE]
[--tags a,b] [--force] [--dry-run] [--words-file F]` makes a pack folder, `<workspace>/packs/<name>/`, from the
workspace's own items. An item is `voices/<name>`, `reviewers/<name>`, `judges/<name>`, `rubrics/<name>`,
`illustrators/<name>` or `templates/<name>`. It copies each item's files as a pack lays them out (a voice's `SKILL.md`
and the Markdown beside it; a template's `template.yaml`, the Markdown in its folder and the `_shared/` parts it names),
takes out what a pack can't hold and lists each thing as `took out: ...` (a voice's `check.py`, a reviewer's `web:` and
`model:` lines, a template's `image_maker`, a destination's settings, any key the allowlist refuses), and writes
`dockitchen.pack.yaml` (`format: 1`; licence CC-BY-4.0 unless `--licence` names another; maintainer from git's
`github.user`, else your user name), a `README.md` and a `LICENSE`. A template's names for items the pack holds get the
pack's prefix (`reviewers/editor` becomes `<name>:reviewers/editor`); a name of something it doesn't hold stays, and a
`note:` says the workspace that adds the pack must have it.

Before anything is saved, [`dockitchen leaks --path`](#dockitchen-leaks) runs on the folder (the leak words, if any:
`--words-file`, else `$DOCKITCHEN_LEAK_WORDS` and the workspace's `.leaks-words` file, one regex per line in the same
format; the workspace's `.leaks-allow`; and the built-in patterns for emails, internal hosts and keys), then
[`pack check`](#dockitchen-pack-check). A hit or a problem prints `leak: ...` or `problem: ...` and `not saved`, and
exits 1; fix it in the workspace's item and run it again. Otherwise the folder is saved and committed, and it exits 0.
`--dry-run` shows the same and saves nothing. An existing pack folder needs `--force`, which keeps its `README.md` and
`LICENSE`. Exit 2 for a bad name or an item that isn't there. `--json` prints `{name, folder, files, took_out, notes,
leaks, problems, ok, saved, commit}`. In the app, **Save as pack…** on a voice, reviewer or template does the same: tick
what goes in, **Check**, then **Save pack**.

### `dockitchen pack share`

`dockitchen pack share <name> [--repo URL] [--tag vX.Y.Z] [--branch B] [--list [--pr]] [--contact C]
[--index OWNER/REPO]` pushes a pack this workspace made to a git repo you own, and tags it. It uses the git login you
already have (an SSH key, or git's credential helper; `gh auth setup-git` sets one up for GitHub); git never prompts,
so a missing login is an error that says so. `--repo` is an https or SSH URL (never `http://` or `git://`, and never
one with a token in it) and is needed the first time; later shares remember it.

It runs `pack check` and `leaks --path` on the folder again; a problem prints `problem: ...` and `not shared: nothing
was pushed`, and exits 1. The repo must be empty or hold this same pack: a repo with other files is refused, so a
share never overwrites something else. The pack's files replace the repo's (its dot files, such as `.github/`, stay),
in one commit with an annotated tag: `--tag`, else the next minor version after the repo's newest `vX.Y.Z` tag
(`v1.0.0` the first time). A tag the repo has is refused, and so is a share with nothing changed unless `--tag` names
a new tag. The branch and the tag are pushed together. `packs/<name>/.share.yaml` records the repo, branch, tag,
commit, who and when, and is committed; dot files are never part of the shared pack.

`--list` prepares the pack's entry for the public index, `entries/<name>.yaml` in `DataKitchen/dockitchen-index`
(kind, name, repo as an https address, licence, summary, maintainer, tags, contact), prints it and keeps it in
`packs/<name>/.index-entry.yaml`. The index needs a contact, an email address or an https URL: `--contact` gives it,
and defaults to the repo's issues page. When the repo has no https address, a terminal asks for one; otherwise the
share stops (exit 2) before anything is pushed. On a terminal it then asks whether to open the pull request; `--pr` opens it without asking. The pull request is opened with `gh`: it forks the index, pushes a
branch that adds the entry to your fork, and runs `gh pr create`. People who add the pack get your later tags as
updates, with no change to the index. `--json` prints `{name, repo, branch, tag, commit, changed, record_commit,
entry, entry_path, pr, notes, problems}`. In the app, **Share pack…** does the same on a laptop or a single-user
server; a team server's git login isn't yours, so there it shows the command to run on your own computer.

### `dockitchen pack add`

`dockitchen pack add <source> [--ref <tag>] [--name <name>] [--commit <sha>] [--yes]` fetches a pack and prints its
preview: the source, ref and commit, its summary, licence and maintainer, every file with its size, the names it adds
to the pickers (`seo:reviewers/seo-editor`) and any warning (`not from an index` for a pack added by URL). `<source>`
is an `https://` or ssh git URL, a local folder's full path, or a pack's index name (when an index is there):
`<index>:<name>` names one index's, and a bare name that more than one index lists is refused until you name the index
(the workspace's and org pack's indexes are searched before the public one). Without `--ref` it takes the author's
newest version tag (`v1.2.0`, `1.3`), or the default branch when there is none. `--ref` must be one of the repo's own
tags or branches (`v1.2.0`, `main`, `refs/tags/...`, `refs/heads/...`) or a commit one of them points to: a pull
request's ref (`pull/...`, `refs/pull/...`) or a commit no tag or branch names is refused; `pack update` and
`pack request` follow the same rule. The name is the one the pack's `dockitchen.pack.yaml` gives (`--name` insists on
one). Then it asks `Add pack <name>? [y/N]`. `--yes` says yes after the preview has been read, but only on a terminal:
with no terminal (an agent's shell, a script) it is refused with what to do (`pack request`, which a person approves),
unless `DOCKITCHEN_PACKS_CI=1` is set, for a CI job someone set up to add or update packs. The commit added is the one previewed (`--commit`
insists on it: a tag that moved since is refused with "look again"). The change is one commit of `packs.lock` with
`Approved-by:` the person (`git config user.name` and email; in the app, the signed-in account). A command an MCP agent
caused is refused (exit 2): an agent uses `pack request`. On a team server (not laptop mode) a source no trusted
index lists (the public index, the `indexes:` list) is refused unless the server config's `packs: allow_urls:` names
it; `pack update` and `pack request` follow the same rule. Exit 1 when the person answers no. `--json` adds `preview`,
`added` and `entry`. See [Add and update packs](../how-to/add-and-update-packs.md).

### `dockitchen pack update`

`dockitchen pack update [<name>...] [--ref <tag>] [--commit <sha>] [--check] [--yes]` follows each pack's author's tags
(every pack without names): a pack added at a version tag is offered the newest version tag, one added at a branch that
branch's newest commit, one pinned to a commit nothing. For each pack with something newer it prints `update <name>:
<old> -> <new>`, the files added, removed and changed, and the unified diff, then asks (`--yes`: as for `pack add`).
`--check` only prints. `--ref` moves one pack to that tag, branch or commit. Documents that used the pack keep their
copies (the line after the update says so); `pack use` moves one. `--json` prints `packs` (each with `preview` and,
when updated, `entry`) and `updated`.

### `dockitchen pack remove`

`dockitchen pack remove <name> [--yes]` lists the documents that used the pack (they keep their copies, so they still
read and replay), asks, then takes it out of `packs.lock` in one commit with `Removed-by:`. `--json` prints `name`,
`used_by`, `removed` and `entry`.

### `dockitchen pack list`

`dockitchen pack list [--updates]` prints one line per pack: its tag and commit, source, who approved it and when, and
the agent that asked, if one did; then each pending request (`pending <id>: <agent> asks to add seo at v1`).
`--updates` asks each pack's repo for a newer version (`update available: v2`). `--json` prints `packs` (each with
`used_by`, and with `--updates` `newest` and `update`) and `requests`.

### `dockitchen pack use`

`dockitchen pack use <doc> <name> [--yes]` moves one document from its copy of a pack to the version installed now: it
prints the document's recorded commit, the installed one and the diff of its copy, asks, then takes the files again
(and the template, when the document's template is the pack's: as `template upgrade`), rewrites its recipe lock,
commits the document's folder and prints the steps now stale and what replaying them costs. Nothing is replayed.
`--json` prints `doc`, `name`, `from_commit`, `to_commit`, `changed`, `moved`, `stale` and `model_calls`.

### `dockitchen pack request`

`dockitchen pack request add|update|remove <pack> [--ref <tag>] [--name <name>]` records an agent's ask (what MCP's
`request_pack` runs): add and update fetch and check the pack now, remove lists the documents that used it. The request
waits in `.dockitchen/packs/requests/` (never committed) with the agent (`DOCKITCHEN_AGENT`, the MCP client's name) and
the account it acted for; a newer request for the same pack and action replaces it. Nothing is installed. `--json`
prints `request`.

### `dockitchen pack approve`

`dockitchen pack approve <id> [--commit <sha>] [--yes]` is a person's yes to a pending request (the app's **Approve**
runs it): it prints the request's preview, asks, then makes the change at the commit the request named and drops the
request. packs.lock records `requested_by` (the agent and its account) and `approved_by` (the person); the commit
message says `Agent:` and `Approved-by:`. An agent's own command is refused. `--json` prints `request`, `approved`,
`approved_by` and `entry`.

### `dockitchen pack decline`

`dockitchen pack decline <id>` drops a pending request; nothing changes. `--json` prints `request`.

### `dockitchen search`

`dockitchen search [<words>...] [--kind pack|plugin] [--all] [--refresh] [--no-tags]` finds packs and plugins in the
public index and the private indexes the workspace file and org pack list (`indexes:`). Every word must appear in an
entry's name, tags, summary, maintainer or package; name matches come first. Each line shows the kind, name, a pack's
newest release tag (asked of the pack's repo, so an author's new tag shows with no index change), the index, the
summary and the command that adds it. Withdrawn entries show only with `--all`. Indexes and tags are cached for a day;
`--refresh` fetches them again, and offline the last copy is used with a warning. It exits 0 (also when nothing
matches), or 1 when no index could be read. When the public index lists nothing yet, a second line points at
`dockitchen pack share <pack> --list` and [Share a pack](../how-to/share-a-pack.md). `--json` prints
`{words, kind, results, indexes, public_empty, share}`: `share` is `{command, url}` when that hint shows, otherwise
null. Nothing is installed.
See [the pack index](pack-index.md).

### `dockitchen publish`

`dockitchen publish <doc> <step> [--yes]` runs a publish step of a document (an id from `dockitchen status`; any other
step is refused). At a terminal it asks before publishing live; `--yes` answers for a script. `--dry-run` previews it (below). `--pending` publishes the queue and `--to` publishes by hand, both below.

### Who may publish live

Agents can publish live (0.6.5). A publish with no person behind it (a command run with no terminal, a job, a request
file an agent queued) goes up as its settings say, with no prompt, and may set `draft=false`; `dockitchen unpublish`
with no terminal may take a live post down. An explicit `draft=true` still makes a draft. The `published.json` entry
records the agent and the person it acted for, `agent: {name, for, step}` (`name` is `cli-agent` for a command with no
terminal; `for` is your git or user identity), and so does the JSON result and an unpublish's `unpublished` mark.

A person at a terminal is asked again (0.7). When standard input and standard error are a terminal and no agent is
named, `dockitchen publish` asks `Publish <doc> live to <label>? [y/N]` before a live publish (and `<doc> is live on
<label>: put this draft in its place?` before a draft over a live post), and `dockitchen unpublish` asks `Take <doc>
off <label>? It is live there.` before taking a live post down. A no stops with exit 2 and nothing changes. `--yes`
answers yes, for a script that runs at a terminal. Agents with no terminal are not asked and publish live as above.

A human review holds a live publish (0.7). On a team server, while a review request (`comment add --review`) is open on
the document, or when the destination's file says `requires_acceptance: true` and the version has no yes, a live
publish is refused, from the web app, MCP and the server's jobs alike; a real draft still goes. See
[Ask for a human review](../how-to/ask-for-a-human-review.md).

`publish: agents_live: false` in the workspace file (or a server's config; the stricter wins) brings back 0.6.2's
gate. Then a publish with no person behind it is a draft: it goes to the destination with `draft: true`, and a
website page is written with `draft: true` in its front matter, so `site build` (and Hugo, and most site builders)
leave it out. `published.json` records `draft: true`, and the command says `Published as a draft: only a person can
publish it live, from the Publish box in the web app.`

The switch is enforced for MCP and for the jobs a server runs. On a laptop or in CI it is not: an agent that runs
commands in your own shell or CI job acts as you, so it can set the marks below (or answer the prompt) and publish
live.

With the switch off, a person is:

- the web app's Publish box and Unpublish (their jobs run as the person who clicked);
- a yes at a terminal's prompt: `dockitchen publish` and `dockitchen unpublish` ask `Publish <doc> live to <label>?
  [y/N]` (or `Take <doc> off <label>? It is live there.`) when both standard input and standard error are a terminal.
  Anything else (no terminal, a pipe, a server, a job) is not asked and counts as an agent;
- a queued request a person made (`publish-queue request` at a terminal, answered yes, or the app's Publish box): it
  records `asked_by_person: true`, and the queue publishes it live whoever runs the queue (a GitHub Action).

With the switch off, for an agent the command refuses, with exit 2 and nothing published, a request for `draft=false` ("An agent cannot
publish live: a person must publish it from the Publish box in the web app..."), a destination that cannot hold a draft
(`file`, `command`, `webhook`, and a workspace's own publisher unless its file says `DRAFTS = True`), and a publish to a
destination where the document is live: a draft would change or hide the live post. A publish step run with
`dockitchen publish <doc> <step>` follows the same rule whatever its settings say. `dockitchen unpublish` of a live post
by an agent is refused with exit 2; a draft an agent made, it may take down. Replays, loops and branches never run a
publish step. On a server, MCP's refusals are written to the audit log (see
[Publishing](../server/publishing.md#agents-can-publish-live)).

### `dockitchen publish --dry-run`

`dockitchen publish <doc> <step> [--dry-run]` runs a publish step. With `--dry-run` it validates the step's settings,
prints `dry run: <step> with <destination>` and the destination's preview, and writes nothing: no run, no entry in
`published.json`. A failure (bad settings, a destination that cannot publish) prints `error: publish <step>: <reason>` and exits 2,
with nothing recorded.

### `dockitchen publish --pending`

`dockitchen publish --pending [--dry-run] [--no-pull] [--no-push] [--json]` publishes the queue: `git pull --ff-only`
(rebasing a diverged branch, as under [Git sync](#git-sync)), then each pending request (`<docs>/<doc>/publish_requests/*.yaml`), one commit per request (the document's folder and
the files the publish wrote that are inside the repo; message `Publish <doc> step <id>, requested by <by>` or
`Publish <doc> to <target> failed`, with a `Requested-by:` trailer), then one push. A rejected push gets one
`pull --rebase` and one more push; it never forces. `--no-pull --no-push` is for a server that runs git itself (it
still commits each request). `--dry-run` lists what it would publish and changes nothing. It prints one line per
request (`done <doc> -> <target>: <path>`, `failed <doc> -> <target>: <error>`, `would publish <doc> -> <target>`), or
with `--json` one JSON list: each item has `file`, `doc`, `target`, `status` and, as they apply, `step`, `path`,
`copied`, `webp_note`, `overwrote`, `error`, plus `commit` (the sha) when one was made. Exit 0 when every request was
published or nothing was pending, 1 when a request failed (the others still ran), 2 when the pull, a commit or the push
failed (a failed pull publishes nothing; after a failed push the commits are local) or the arguments are wrong.

The push sends the whole branch: it pushes `HEAD` to the upstream, so commits that were already on the branch and not
yet pushed go out together with the publish commits (for example, the ones a push that was rejected earlier left behind).
A branch that has diverged from the upstream stops at the pull, before anything is published. A checkout with no
upstream (a detached `HEAD`, a branch that tracks nothing) stops with exit 2 before anything is published when requests
are pending, unless `--no-push` is given: the commits could not be pushed, and the next run would publish them again. The retry uses
`git pull --rebase --autostash`, so unrelated changes in the tree do not block it, and is refused when the incoming
commits touch a file with uncommitted changes. The `--json` `commit` is the sha that was pushed, after a rebase too.
A request the queue refuses (a setting it does not allow, an unknown target) is committed as `failed` and does not stop the
others, so a daily job does not fail on it for ever.

`dockitchen publish <doc> [<step>] --to <destination> [--set key=value ...] [--dry-run]` does one publish by hand
with the queue's rules: the destination runs as `server-queue`, or as `local` when its `how` is a publisher this machine has (the app's
Publish box uses that for a destination the server queue does not run). `--set` takes only the keys a request may set (`--set-file KEY=FILE` is the same with the value
read from a file), and the publish is pinned to `<step>` (default: `main`'s). No request file, no git. Exit 0
done, 1 failed, 2 bad arguments. With `--dry-run` nothing is written, nothing is pulled or committed, and the result
(`record` in `--json`) also has `problems` (what the destination refuses; empty when it is ready) and `preview` (what
the publish would do; left out when there are problems).

A request records `saved_with: dockitchen <version>`, the version that made it. The queue refuses a request made by a
newer version than its own with `saved with dockitchen X; upgrade the server to dockitchen X` and marks it `failed`, like
a request whose document changed: upgrade the server, then request the publish again. A request without `saved_with`
(made before 0.1.0) publishes as before. A destination file may set `requires_panel: true`: a publish to it (from the
queue or with `--to`) is refused with `<destination> requires a review round before <step>` unless a document review
step that has run is the pinned step or one of the steps before it.

A destination's `requires` (`section:<slug>`, `title-question`) and `checks` (the shape checks a template's
`shape.checks` names, such as `faq-first-key-points`) are checked on the draft before anything runs (0.5.4). A draft
that lacks one is refused with `<destination> needs what this draft lacks: <each problem>`, from the queue, with
`--to` and in the app's Publish box, which offers **Revise to add it**: one document revise that asks for exactly
what is missing, with the template's `when: shape-fails` step's instructions when it has one.

### `dockitchen unpublish`

`dockitchen unpublish <doc> --from <destination> [--head <version>] [--yes]` takes a published document off a destination
that can unpublish: a website page gets `draft: true` in its front matter (the file is kept), a command destination
runs its `unpublish` argv. The `published.json` entry stays, marked unpublished. `--head` picks the version when more
than one was published there. Exit 0 done, 1 the destination or the site push failed (nothing is marked), 2 refused:
the destination cannot unpublish, the document is not published there, it is live and no person asked, or the person
at the terminal answered no to `Take <doc> off <label>?` (`--yes` answers for a script; see
[Who may publish live](#who-may-publish-live)). See [Publishing](../server/publishing.md#unpublish).

### `dockitchen site build`

`dockitchen site build [--site DIR] [--out DIR] [--library DIR]` renders every `<site>/**/*.md` (default folder `site`
in the workspace) to `<out>/**/index.html` (default `_site`) and writes `<out>/index.html`: the page `index.md`, if there
is one, and a list of the other pages, newest first. The front matter keys are `title`, `date` and `description`. The
page frame is `<site>/_layout.html` with `{{title}}` and `{{content}}`, or a plain built-in one. Other files in the site
folder are copied as they are. `--library DIR` copies the Library into `<out>/library`. The output depends only on the
files, so two builds are byte-identical. It prints `built <n> pages into <out>`. The `website` destination copies a
document's local images to `<site>/<section>/<slug>/` and links them by name, so they land next to the page's
`index.html`; an image outside the document folder, or one that is missing, stops the publish. Pages are written with LF line ends and the front matter `title`, `date`, `description` and `doc`. Images written as `![alt](path)` in a paragraph are copied and linked the same way (code spans, indented code and fenced code are left alone; a path with spaces is written `<path>`). A page that belongs to another document is not overwritten unless the settings say `update: true`.

### `dockitchen site check`

`dockitchen site check [--site DIR]` says whether the pages in the site folder (default `site`) still match what their
documents published. It reads only: it writes neither the site nor `published.json`. A page made by the `website`
destination names its document in its front matter (`doc`); `check` makes the page again from that document's publish
step (found in `published.json`) and compares the text and the images beside it. It prints `ok <page>`,
`not checked <page> (no doc in front matter)` for a page without a `doc` (written by hand, or by an older version), and
`FAIL <page>: ...` with the first lines of the difference, or the image that is missing, a symlink or changed, or an
unreadable front matter. Exit 0 when nothing differs, 1 when a page does, 2 with no site folder. Page names are written with `/`.

### `dockitchen site workflow`

`dockitchen site workflow [--force]` writes `.github/workflows/pages.yml`, a GitHub Pages deploy that installs this
DocKitchen version and runs `site build`. An existing file is left as it is unless `--force`. Turn on Pages in the
repository's settings with the source GitHub Actions.

## Background jobs

A background job runs a list of `dockitchen` commands one after another in a detached process, so a caller (the MCP
server) can start a long command and come back for its result. Each command runs with `--json`. A later command may
name the step the one before made as `{step}`, and free text is passed through a file of the job's own
(`{file:<name>}`), never through a shell. The job stops after a command that exits 2. Each command is its own
command for git: under `git.sync: auto` each step-making command pulls, commits its own paths and pushes, as when you
run the commands one by one. Only one job at a time runs on a document; starting another one on it is refused, naming
the first.

Jobs live in `.dockitchen/jobs/<id>/` under the workspace root (`job.json`, `log.txt`, `result.json`, `files/`). The
folder holds a `.gitignore` of `*`, so git never shows or commits it, whatever the workspace's own `.gitignore` says.
Keep the workspace on a local disk: a network or synced folder can break the lock that keeps a job's files safe.

### `dockitchen job list`

`dockitchen job list [--json]` prints one line per job, oldest first: `<id>  <status>  <tool>  <doc>  <seconds>s`.
`status` is `running`, `done` (the last command exited 0 or 1), `failed` (a command exited 2) or `lost` (the job's
process stopped before it finished: killed, or the machine restarted). `--json` puts `jobs`, each job's status object.

### `dockitchen job status`

`dockitchen job status <id> [--json]` prints the job's status, the step it made last and the last 5 lines of its log.
`--json` puts `job, tool, doc, status, started_at, finished_at, elapsed_s, step, path, progress` and `job_code`, the
job's exit code (null until it has finished).

### `dockitchen job result`

`dockitchen job result <id> [--json]` prints a finished job's result: the output of its last command, and it exits
with that command's exit code. With `--json` it prints that command's JSON object (a failed job's error object, exit
2). A job still running prints its status (exit 0); a lost job exits 2.

### `dockitchen job cancel`

`dockitchen job cancel <id> [--json]` stops a running job. It marks the job `cancelled`, then waits (at most 60
seconds) for a git commit, pull or push in progress to finish, so it never cuts one off. It stops the job's process
and every process it started (a model backend's or a plugin's too), removes the half-written run folders of the
command it cut off, and drops each step the job added whose run did not finish, newest first, so the document is as
it was before the job, apart from the steps whose run finished. Each drop is its own command: under `git.sync: auto`
it is its own commit, and commits the job made but had not pushed are pushed. A step that cannot be dropped is named
in a warning. A job that has finished cannot be cancelled (exit 2); a `lost` job can: nothing is stopped (its process
is gone), and what it left half done is dropped. `--json` puts `job`, `status` (`cancelled`) and `dropped`.

While a job runs, each model call writes `dockitchen-progress: call done <seconds>` to its log, and before it
`dockitchen-progress: phase <kind> <text>`. `job status` counts the call lines: `done_calls`, `estimate_calls` (what
its starter expected), `percent` (at most 90 until it is done, 100 then), `left_s` (seconds left: the calls left times
this job's seconds per call, else the mean of the last 20 finished jobs, else 30, less the time since the last call;
at least 1; null once it has made as many calls as its estimate, and while it applies review points, whose time
follows the document's length), `phase` (the last phase line's text, such as "Reviewing (2 of 3)", "Choosing points"
or "Applying 4 points"; null when it is not running), `label`, `added_steps` and `ran_steps` (the steps whose run
finished during the job).

## The server: the app and the MCP

### `dockitchen serve`

`dockitchen serve --config FILE [--single-user] [--state-dir DIR] [--bind HOST] [--database-url URL] [--tls-cert FILE
--tls-key FILE] [--trusted-proxy IP] [--env-file FILE]` runs the DocKitchen server for one instance: the web app (the app) and the MCP
for AI tools, on one port, for the workspace its config names. It replaces `dockitchen app` and the stdio
`dockitchen mcp`, which are retired: each prints that `dockitchen serve --single-user` replaced it and exits 2.

The config is a YAML file. For one person on their own computer:

```yaml
instance: default          # names its state folder (~/.dockitchen/default) and its cookies
workspace: ~/my-workspace
single_user: true
port: 8765
```

`--single-user` is one person, on 127.0.0.1 only, over plain http. Without it the server is for a team and needs a
`public_url` (https unless it is loopback), and TLS (`--tls-cert`, `--tls-key`) or a reverse proxy (`--trusted-proxy`)
to listen on any other address. Settings can also come from `DOCKITCHEN_SERVER_<NAME>` variables
(`DOCKITCHEN_SERVER_PORT=8766`). `--env-file FILE` (0.8) reads secrets and other variables from a file, one `KEY=value`
per line, before the config is checked; they win over the ones in your shell. It works with every `serve` command.

On its first start it asks on the terminal for the owner account (email, name, password, typed twice); with no
terminal, make it first with `dockitchen serve --config FILE admin add <email> --password-stdin`, or the server exits 2.
It prints `ready <instance> <port>` once it listens; open `http://127.0.0.1:<port>` and sign in. Ctrl-C (or SIGTERM)
stops it (exit 0): it stops taking jobs from the queue at once, waits up to 10 seconds for open connections, then
stops its Postgres. A stop that takes more than 120 seconds is cut off: Postgres is stopped and serve exits 1. A job
that is running goes on in its own process and its result shows in Jobs at the next start. Under systemd (the unit
`serve service install` writes), whose stop kills whatever serve leaves behind, serve instead waits up to 60 seconds for
the running jobs to end and stops those still running; a job it stopped runs again from the start at the next start
(one that had committed a step is marked lost, its commit kept). A
second server on the same state folder, or on a port another instance holds, exits 2 naming it. It takes no `--json`.
Every line it logs to stderr starts with a timestamp (0.7). `kill -USR1 <serve pid>` writes every thread's stack to
that log and leaves the server running (not on Windows); see
[Logs and a stuck server](../server/README.md#logs-and-a-stuck-server).

A server (single-user or team) builds the workspace's `site/` folder into a private folder in the system temp folder
and serves the preview at `/preview/` on its own port, to signed-in accounts only: a signed-in request is redirected
to a read-only capability URL, `/preview/c/<cap>/<path>`, signed with the instance's token key, bound to the account,
and good for an hour. Every preview response carries a sandbox Content Security Policy (no `allow-same-origin`: the
site's scripts cannot read the session or call the API) and `Referrer-Policy: no-referrer`; a `site/` folder added
while it runs is served from the next start. While a
single-user server runs on a workspace, each step-making command prints `open: <link>` before its result and adds
`url` to its `--json`; with no server running on that workspace they print and add nothing.

The MCP is at `<public_url>/mcp` (`http://127.0.0.1:8765/mcp` single-user), over streamable HTTP. A client signs in
with OAuth in the browser, or sends a personal access token (made on the app's Tokens page) as
`Authorization: Bearer <token>`. See [Use it from Claude Code](../how-to/use-it-from-ai-tools.md) and the
[MCP tools reference](mcp-tools.md), [Start, review and publish in the web app](../how-to/use-the-app.md) for the app,
and [Two instances on one host](../server/install.md#two-instances-on-one-host).

### `dockitchen serve setup`

`dockitchen serve setup [--dir DIR] [--instance NAME] [--port PORT] [--url URL] [--admin-email EMAIL] [--admin-name NAME]
[--password-stdin] [--repo ADDRESS] [--git-email EMAIL] [--provider NAME] [--no-key-check] [--google-domain DOMAIN]
[--non-interactive]` sets up a team server on a Linux or macOS host (0.8). Run it as the account the server will run as;
it refuses root. It asks for what the flags leave out, checks each answer, writes `config.yaml`, `server.env` (the
secrets, mode 0600), `nginx.conf`, the workspace and the state folder in DIR (`~/dockitchen-server/<instance>`), makes
the first admin, and prints the commands that start the server. It starts nothing itself.

- `--repo` is an empty repo (it gets the starter kit) or a DocKitchen workspace (cloned as it is). For an SSH address
  setup makes a deploy key in DIR and shows its public half. Without `--repo` the documents are on this host alone.
- `--provider` is `anthropic`, `openai`, `gemini` or `claude-code`. Its key is tried once before it is kept;
  `--no-key-check` skips that.
- With no terminal, or with `--non-interactive` or `--password-stdin`, it asks nothing and a missing answer exits 2.
  Secrets are never flags: the password comes from stdin, and the rest from the environment (`ANTHROPIC_API_KEY`,
  `OPENAI_API_KEY`, `GEMINI_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`; `DOCKITCHEN_GOOGLE_CLIENT_ID` and
  `DOCKITCHEN_GOOGLE_CLIENT_SECRET`).
- `config.yaml` is written last. A setup that stopped half way can be run again; with a `config.yaml` in DIR it exits 2
  and changes nothing.

See [Set it up with one command](../server/install.md#set-it-up-with-one-command).

### `dockitchen serve service install`

`dockitchen serve service install --config FILE [--env-file FILE] [--venv DIR] [--system --user ACCOUNT]` keeps an instance running: a
launchd agent in `~/Library/LaunchAgents` on macOS, or a systemd user unit
(`~/.config/systemd/user/dockitchen-<instance>.service`) on Linux, whose command is
`<venv>/bin/dockitchen serve --config FILE`. `--system --user ACCOUNT` writes a system unit that runs as that account
instead (as root). One unit per instance: it refuses a port another installed instance uses (naming it) and an
instance name already installed with another config. It prints the commands that start the unit. `--env-file FILE` (0.8)
is the instance's secrets file, which the unit names and never copies; without it a system unit reads
`/etc/dockitchen/<instance>.env`.

### `dockitchen serve backup`

`dockitchen serve backup [--config FILE | --instance NAME] [--to DIR] [--s3 s3://bucket/prefix/] [--json]` backs up
one instance: its database (a `pg_dump` in custom format) and its `session.key` and `token.key`, in one
`<instance>-<YYYY-MM-DDTHHMMSSZ>.tar.gz` (mode 0600) with a `manifest.json` (the instance, the dockitchen version, the
schema revision, when, and each file's sha256). It works while the server runs; when it does not, it starts the
embedded Postgres for the dump and stops it after. The archive goes into DIR (default: `<state dir>/backups/`).
`--s3` copies it with `aws s3 cp --sse AES256` (the AWS CLI must be installed and signed in) and keeps the local copy
only when `--to` is given too. It prints `backup <instance> <stamp> <bytes> bytes <path or s3 URL>`; `--json` gives
the same fields (`instance`, `stamp`, `bytes`, `location`). The keys are never printed. `pg_dump` is the one that
ships with the embedded Postgres, else the one on PATH. Keep backups for as long as you need them: expire old ones in
the bucket (a lifecycle rule) or the folder yourself. A nightly backup is one line in a timer or cron job, for example
`dockitchen serve backup --config /opt/dockitchen/docs/config.yaml --s3 s3://example-bucket/docs/`.

### `dockitchen serve restore`

`dockitchen serve restore ARCHIVE [--config FILE | --instance NAME] [--yes]` puts a backup back. ARCHIVE is a local
path or an `s3://` URL (fetched with `aws s3 cp`). It refuses, exit 2, while the instance's server runs (naming its
`serve.lock`), an archive of another instance (naming both), one from a newer schema than this dockitchen knows, and
one whose files do not match their sha256; it checks all of that before changing anything. Without `--yes` it says
what it would replace and changes nothing. With `--yes` it moves the current `pgdata`, `session.key` and `token.key`
aside to `<state dir>/pre-restore-<stamp>/` (it never deletes that folder), makes a fresh embedded Postgres, restores
the dump into it, puts both keys back (mode 0600) and runs the usual upgrades, so an older backup comes up to the
current schema. Sessions and tokens made before the backup work again; anything made after it is gone. A restore that
fails puts the previous state back and says where the failed attempt went. An instance on an external database (`database_url`) is backed up and restored with that
database's own tools.

### `dockitchen serve drain`

`dockitchen serve drain [--config FILE | --instance NAME] [--wait SECONDS] [--off] [--json]` empties a running instance of
jobs before an upgrade. It sets a drain mark in the instance's own database (so two instances on one machine drain
separately): while it is set the server starts no new job. New jobs are still accepted and wait in the queue; the
app's Jobs panel and the MCP `job_status` say "the server is being upgraded; your job is queued" for them, and
`GET /api/version` answers `"draining": true` (`null` when the database does not answer; the version still comes
back). Jobs already running are never stopped: the command waits for them,
printing each one still running (its id, kind, document, who asked, minutes so far) every 30 seconds, and exits 0
with `drained <instance>: 0 running, <n> queued` once none runs. After `--wait` seconds (default 1800) it exits 1,
listing what still runs, and leaves the mark set (as it does when you stop it with Ctrl-C). If the mark
disappears while it waits (the server restarted, or someone ran `--off`), it exits 1 saying so, since jobs are
starting again. `--json` prints one object instead (`instance`, `drained`,
`running`, `queued`; `stopped` for a stopped server, `mark_cleared` when the mark disappeared). `dockitchen serve drain --off` clears the mark and the server starts queued jobs again; a server
start clears a mark left from before, and logs that it did. A stopped server is already drained: the command says so
and exits 0. To upgrade, drain the instance, back it up (`dockitchen serve backup`), install the new dockitchen, restart
the server (which clears the mark and upgrades the database), and check that `GET /api/version` names the new version
with `"draining": false`; to roll back, see [Upgrade a server](../server/upgrade.md#roll-back). 0.4.0 has no
`serve drain` or `serve backup`: to upgrade from it, see [From 0.4.0](../server/upgrade.md#from-040).

## Security


### `dockitchen trust list`

Code from a workspace, a template or an org pack runs only after you approve it on your computer: a python step file
and the code it can import (every .py in the document's recipe, its template snapshot included, or in the `actions`
folder), a writer voice's `check.py` (a draft in that voice, a guard step, `dockitchen test`), a step plugin named by
the workspace's or the org pack's `plugins:` map (its manifest and every .py in its folder and below; `dockitchen
plugin check` asks too, since checking a step runs it), a destination plugin file (and the publisher files in its
folder and below), a template plugin's `venv` (and the `plugin_pythonpath` folders' .py files), and a `command`
destination's `argv` as the publish resolves it. Installed packages and DocKitchen's own code never ask. An approval
is for a file's content, kept in `~/.config/dockitchen/trust.yaml` (`$XDG_CONFIG_HOME/dockitchen/trust.yaml` when
that is set): a changed file asks again; moving or copying it does not (a new document's template copy runs without
asking when the template's code was approved). A `command` destination's approval is for its name and argv together, plus its `secret` names and the content of each file it lists under `files:` (a destination that names a `secret` must list `files:`; a listed file that is missing, or whose real path is outside the workspace and org pack, is refused). Only the listed files are covered: code they import that is not listed is not, so whoever approves should list everything the command runs;
a `venv`'s is for that venv (its path, `pyvenv.cfg`, interpreter, and the site-packages files that run at start:
`.pth`, `sitecustomize.py`, `usercustomize.py`), so approving one venv never approves another. A venv is trusted as a
whole install: a module changed inside it does not ask again. An approval is of one kind (a file, a command, a venv):
a file's never approves a command or a venv with the same sha256. The code that runs is the bytes that were checked, read once. Approvals never go into a
document, a prompt or a replay. Replay (`dockitchen replay`, `check-replay`) stops at a refused step like at any
failed step: it exits 1, not 2.

On a terminal the command that wants to run the code shows it and asks `Run it? [y/N]`. Anywhere else (the app's
jobs, an MCP client, CI, `--json`) it refuses, exits 2 with `unapproved code: <kind> <path> (<source>); approve it with
dockitchen trust approve <path>, or in the app`, and records the item in `.dockitchen/trust/pending/`. The app then
shows "This document runs code from <source>" with the code's first lines; "Run it" approves it and starts the job
again.

`dockitchen trust list [--pending] [--json]` prints one line per approved file and per pending item:
`<sha12>  <kind>  <source>  <path>  approved|pending`. `--pending` lists only what this workspace refused and nobody
approved since, plus every `command` destination nobody approved (what the Publish box shows as "Needs approval").
`--json` puts `items`, each `{sha256, kind, name, source, path, status}`.

### `dockitchen trust approve`

`dockitchen trust approve <path>... | --destination <name>... | --pending | --from-audit <file> [--yes] [--json]` shows
each item (kind, source, path, sha and its first 40 lines) and approves it as it is now. A path to a destination file
with `how: command` (`destinations/<name>.yaml`), or `--destination <name>`, approves that destination's command
exactly as its publish asks for it (kind `command-destination`). `--pending` takes everything this workspace refused
whose file is unchanged since; `--from-audit` takes the `runs_code` list of `dockitchen audit --json`, refusing an
entry whose file changed since the audit. Without `--yes` it asks on a terminal and exits 2 anywhere else. `--json`
puts `approved` (the items) and `refused` (`{path, reason}`).

### `dockitchen trust forget`

`dockitchen trust forget <sha> [--json]` forgets an approval (the sha256, or its first 12 characters as `trust list`
shows them): the next run asks again. `--json` puts `forgot`.

The global `--trust-all` (or `DOCKITCHEN_TRUST=all`) runs every piece of code without asking for this run and its
child commands, with one warning on stderr: for CI and other non-interactive runs of a workspace you trust.
`DOCKITCHEN_TRUST=refuse` never asks, also on a terminal. `DOCKITCHEN_TRUST_FILE=<path>` adds approvals from another
file in the same format (read only).


### `dockitchen audit`

`dockitchen audit [--json]` lists everything in the workspace that can run code, and every network host DocKitchen
will talk to. It writes nothing and syncs nothing, and it never imports or runs the code it lists. Like every
command, it first checks the workspace's `requires`, which loads the org pack: a pinned pack that is not on this
machine yet is fetched into the cache then. Outside a workspace it exits 2.

`runs code:` has one line per item, `<kind>  <source>  <path>  <sha12>`. The kinds are `python-step` (the workspace's
`steps/*.py`, its `actions` and `plugin_pythonpath` folders, every `.py` in the template folders, a writer voice's
`check.py`, each document's recipe python steps and every `.py` in its recipe), `step-plugin`, `backend-plugin` and
`destination-plugin` (the `plugins:` and `publishers:` maps of the workspace and its org pack with every `.py` beside
each manifest or publisher file, installed entry points and the bundled code), `command-destination` (a destination, a
template's `set:`, a document's template snapshot or a publish step that runs an `argv`, with the argv the publish
resolves), `venv` (the workspace's `venvs`), and `image-maker-plugin` and `notifier-plugin` (installed entry points
and the bundled code only: these kinds never come from a workspace). The source is `workspace`, `pack:<name>`,
`template:<name>`, `document:<doc>`, `entry-point:<package>` or `bundled`. Installed and bundled code is trusted by
install; everything else asks before it runs.

`talks to:` has one line per host, `<host>  <why>  (<from>)`, where `why` is `model` (the provider host of each
model named: the roles' configured models, a step's, a template step's or a reviewer's `model:`, a document's
recorded models; `anthropic` is `api.anthropic.com` or `$ANTHROPIC_BASE_URL`'s host, `litellm` the host of the
model's provider or its base URL variable), `git` (each git remote's url and pushurl, after `insteadOf` rewrites), `org-pack` (the pack's repo), `destination` (a destination's URL) or `notify` (a `notify:` secret's URL). A
line shows the host only, never a path or a query, where a webhook keeps its secret. `claude-cli` and `codex-cli`
talk to their CLI's own hosts, which a `note:` line says; the `fake` backend talks to no one.

With `--json`: `{workspace, runs_code: [{kind, name, path, source, sha256, runs, trusted_by_install}], hosts: [{host,
port, why, from}], notes}`. `dockitchen trust approve --from-audit <file>` reads that `runs_code` list.

## Hooks

### `dockitchen hook library`

The Claude Code hook that keeps the DocKitchen Writing Library page current. Run it from the project's `.claude/settings.json` as a
PostToolUse hook on Bash. It reads the hook event on stdin and rebuilds the Library when a document was created,
edited or deleted. When the built page differs from the last one published, it prints a hook answer that tells the
session to republish it and then run `dockitchen library --published`, once per session per change. It always exits
0. It prints nothing when there is no usable workspace: none here, an unknown or missing `--workspace` or
`$DOCKITCHEN_WORKSPACE`, or a workspace whose `requires` this version does not meet. Only an unknown hook name is an
error (exit 2).

## Windows

DocKitchen supports Windows with Python 3.11 or later. The GitHub Action, `dockitchen test`, `dockitchen ci`,
`type: file` template inputs and a server's background jobs are not yet verified on a Windows runner: there a job's calls do not inherit the job's lock (the lock is lent to them only on
macOS and Linux), and a write of `job.json` can meet a sharing violation while another process reads it (it is
retried for half a second). Install it as on any system
(`uv tool install git+https://github.com/DataKitchen/dockitchen@v0.8.1`); `git` must be on `PATH`, as must `gh` or `glab` for the
commands that use them.

- The `dockitchen` command works with no setting of yours: on Windows, when Python is not in UTF-8 mode, it runs itself
  again once with `PYTHONUTF8=1` and returns that run's exit code. `PYTHONUTF8=0` in the environment keeps the legacy
  code page. Steps that run your own programs get `PYTHONUTF8=1` too.
- Recorded documents and prompts are compared byte for byte, so a git checkout that changes line ends would show as a
  difference. Put a `.gitattributes` file with the line `* -text` at the top of a workspace repo that people use on
  Windows, so git leaves every file as it is.
- Programs are found as Windows finds them (a `claude.cmd` or `gh.exe` on `PATH` works), and a program that
  DocKitchen stops (a timeout, a voice check that hangs) is stopped together with everything it started.

## Git sync

The workspace file's `git: {sync: manual|auto}` (default `manual`) decides what DocKitchen does with git when the
Settings page changes a voice, reviewer or image style, or a command changes a template (`template rule add`,
`save-template`, `example add|remove`):

- `manual`: it commits the change and stops. You pull and push.
- `auto`: it runs `git pull --ff-only` before the change. When the branch has diverged (the remote has commits this
  clone lacks, and this clone has commits the remote lacks), it rebases the local commits onto the remote
  (`--autostash`) and goes on. A rebase that conflicts is undone, leaving the clone exactly as it was, and stops the
  change with `pull stopped in <folder>: ... conflicts in <files>`. Any other failure stops it: `pull failed: <git's
  message>; resolve it in <folder> (git status), then retry`. On a server the commits the remote lacks are pushed
  right after the pull. Then it commits, then pushes, only when that commit is the one commit ahead of
  the upstream. A rejected push gets one `pull --rebase` and one more push; it never forces. With no upstream it
  prints `no upstream; not pushed`.

The commit uses your own git identity (`git config user.name` and `user.email`). When git has none (a fresh Linux
account with no full name, say), DocKitchen fills in only what is missing: `$DOCKITCHEN_USER`, else `DocKitchen`, at
`dockitchen@localhost`. An identity you configured is never replaced.

With `auto`, every command that makes steps (`new`, `add`, `run`, `replay`, `improve`, `loop`, `branch`, `checkout`,
`drop`, `keep-edit`, `retarget`, `edit-to-revise`, `prune`, `delete`, `again`, `batch`, `set-inputs`,
`template adopt` without `--plan`, `publish <doc> <step>`,
`publish <doc> --to <destination>`), `publish-queue request`, `comment add|reply|resolve|reopen` and `claim|unclaim` commit and push
themselves (a comment or a claim commits in both modes; under `manual` it does not push):

- Before the command runs: when its document's folder already has uncommitted files it stops with `<files> are not
  committed; commit them (dockitchen commit -m "<msg>" <folder>) or remove them if they are junk` (exit 2, nothing
  run); otherwise it pulls (`git pull --ff-only`, rebasing a diverged branch as above).
- The Library files the engine rebuilds after every step command (`<state>/library/data.json`, `files.json`,
  `index.html` and the thumbnails in `thumbs/`) are never committed by these commands. A local copy of them that would stop a pull is put back to the
  committed version first; the command writes them again.
- When the push is rejected (someone pushed during the command), it fetches, rebases once with
  `git pull --rebase --autostash` and pushes again; your other uncommitted changes stay as they were. It does not
  rebase, and leaves the commit local with a warning, when the new commits change a file you have uncommitted changes
  to, or when something is staged.
- On exit 0 or 1 it commits only its own paths (the document's folder; for a publish also the published files inside
  the repo; for `publish-queue request` the request file) as `DocKitchen: <command> <doc> (step <id>)` and pushes
  that commit as above. Other changes in the tree, staged or not, are left alone. On exit 2 it commits nothing and
  says `not committed (the command failed)`.
- `--json` adds `commit` (the sha) and `pushed`; a push that did not happen is also in `warnings`.
- The mode is the workspace file's at or above the document's folder, so documents outside the workspace
  (`WRITER_DOCS` in a temporary folder) stay manual. `DOCKITCHEN_SYNC=manual` in the environment forces manual; DocKitchen
  sets it for the `dockitchen` processes it starts itself (`publish --pending`'s add and publish, `ci`'s replay,
  `test --live`, `check-replay`), and a command run inside another (`batch` runs `new`, `add` and `run`) leaves the
  commit to the outer one. `publish --pending` keeps its own one commit per request.
