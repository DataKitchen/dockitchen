# Commands

`dockitchen [--workspace <name|path>] <command> ...`. `--workspace` works with every command and may stand anywhere
on the line; see [the user config](user-config.md) for how a workspace is chosen.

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
folders `templates/`, `personas/`, `destinations/` and `docs/` (each with a `.gitkeep`) and a `.gitignore` for the
built files. It runs `git init -b main`, commits `Start a DocKitchen workspace` with your git identity and names the
workspace (`--name`, default: the folder's name). `--remote URL` adds it as `origin` and pushes. `--create github`
runs `gh repo create <name> --private --source <folder> --push`; `--create gitlab` runs `glab repo create`. With
neither, it contacts no host. A folder that is not empty is refused.

### `dockitchen clone`

`dockitchen clone <url> [<folder>] [--name N]` clones a workspace repo into an absent or empty folder (default: the
repo's name) and names it. When git fails (no access, a wrong URL), it prints git's message and exits 2; your config
is unchanged. A repo with no `dockitchen.workspace.yaml` stays cloned but is not named (exit 2).
`dockitchen clone example-site` is reserved for the example workspace, which is not published yet.

### `dockitchen connect git`

`dockitchen connect git [--here | --path P | --url U [--to F] | --new F] [--name N]` gets you to a named workspace in
one step: `--here` and `--path` name an existing workspace (as `workspace add`), `--url` clones (as `clone`), `--new`
makes one (as `init`). Then it checks the remote and prints `fetch ok|failed` and `push ok|failed` (a
`git push --dry-run`), or `no remote`. With no flag it asks on a terminal; elsewhere it lists the flags and exits 2.

### `dockitchen commit`

`dockitchen commit -m <msg> [--requested-by <v>] [--push] <paths>...` commits exactly these paths in the workspace's
repo with your git identity. When `--requested-by` or `$DOCKITCHEN_REQUESTED_BY` is set, the message ends with a
`Requested-by: <v>` line (the flag wins). `--push` pushes the commit, but only when it is the one commit ahead of the
upstream; otherwise it prints `not pushed: <n> other commits are waiting; push them yourself`.

## Documents

### `dockitchen migrate`

`dockitchen migrate [--dry-run] [--no-commit] [--message M] [<doc>...]` brings documents to the 0.0.6 format (see
[document files](document-files.md)). With no `<doc>`, it takes every document in the workspace. For each one it:

1. renames `writer.yaml` to `state.yaml` (the same bytes); a document with neither gets an empty `state.yaml`;
2. writes `recipe/lock.yaml` when it is missing;
3. moves `current` (as `main`) and `heads` from the state file to `heads.yaml`, moves `current_md_sha` to your own
   `.state/<user>.yaml` (never committed), and drops `last_step_id` (see
   [main and your current version](document-files.md#headsyaml-and-stateuseryaml-main-and-your-current-version));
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

## Git sync

The workspace file's `git: {sync: manual|auto}` (default `manual`) decides what DocKitchen does with git when a page
or chat changes a template, reviewer, voice or image style:

- `manual`: it commits the change and stops. You pull and push.
- `auto`: it runs `git pull --ff-only` before the change (a failure stops it: `pull failed: <git's message>; resolve
  it in <folder> (git status), then retry`), commits, then pushes, only when that commit is the one commit ahead of
  the upstream. A rejected push gets one `pull --rebase` and one more push; it never forces. With no upstream it
  prints `no upstream; not pushed`.

The commit uses your own git identity (`git config user.name` and `user.email`).
