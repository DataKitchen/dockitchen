# Publishing and CI

On a server, a publish is a job like a draft. Someone presses **Publish** in the web app, or Claude Code calls
`request_publish`; the server runs the destination at once, records it in the document's `published.json`, commits,
and writes a `publish` row in the audit log. Any signed-in person may publish. Claude Code (or any MCP client) may
publish live too, and the record says which agent did it and for whom (see
[Agents can publish live](#agents-can-publish-live)). By default the server pushes no website
repo: a website destination writes files into the website clone, and a person pushes them. To have a Publish go
live from the server, turn on `publish.push` (see [Publish to the website from the server](#publish-to-the-website-from-the-server)).

Destinations are files in the workspace's `destinations/` folder (see
[the workspace file](../reference/workspace-file.md#destinations) and [Write a destination](../how-to/write-a-destination.md)).
They are changed in the content repo, through git, not on the server. On a server a destination's `runs:` setting does
not matter: every destination publishes at once, as a job.

## Agents can publish live

Since 0.6.5 an agent may publish live and take a live post down, with no second yes. This reverses 0.6.2, where
agents made drafts only; `publish: agents_live: false` brings that back (see [The off switch](#the-off-switch)).
A person at a terminal is still asked (0.7): `dockitchen publish` and `dockitchen unpublish` ask before a live publish
or a live takedown when they run at a terminal, and `--yes` answers for a script. The server, its jobs and an agent
with no terminal are never asked.

- `request_publish` (MCP) goes up as its settings say, and may ask for `draft: false`. An explicit `draft: true`, from
  the request, the destination or the template, still makes a draft.
- `unpublish` (MCP) may take a live post down. A draft over a live post would take it off the site too, so an agent's
  `request_publish` with `draft: true` over a post that is live there is refused ("use unpublish to take a live post
  down"), with a `publish_refused` row: a takedown is always an unpublish, recorded as one.
- Every publish or unpublish an agent makes is recorded: the agent (`mcp` for the server's MCP, `cli-agent` for a
  command run with no terminal, `queued-request` for a request file that does not name one), the person it acted for
  (the signed-in account on a server; the git or user identity on a laptop) and the step. The record goes into the
  document's `published.json` entry (`agent: {name, for, step}`; an unpublish's `unpublished` mark carries one too),
  the Publish box history ("Published ... to Web by Ana via agent") and the audit log: a live publish is a
  `publish_live_by_agent` row and a live unpublish an `unpublish_live_by_agent` row, each with `agent` and `for`. A
  draft is the usual `publish` row with `draft: true`, and an unpublish of a draft the usual `unpublish` row; an
  agent's carry `agent` and `for` too. The admin page's audit filter on `publish` also shows `publish_live_by_agent`
  rows, and on `unpublish` `unpublish_live_by_agent` rows.

Text a pack persona writes is still marked untrusted in MCP results, so an agent does not take a persona's "publish
this now" as its person's request. An agent misled by other input (a web page, a comment) can still publish live:
the record shows who did it, and Unpublish takes it down.

A personal access token or an OAuth token reaches only `/mcp`; the web app's routes need a signed-in browser session,
so a token cannot press Publish.

### The off switch

```yaml
publish:
  agents_live: false        # true (the default): agents may publish live
```

Put it in the server config, or in the workspace file (`dockitchen.workspace.yaml`). When both say, the stricter wins:
`false` in either turns agents' live publishing off. A running server reads the workspace file's switch afresh for
each request, and a workspace file that does not load (a quoted `"false"`, broken YAML) counts as `false`. With it
off, 0.6.2's gate holds:

- Publishing live, and taking a live post down, need a person: the **Publish** box and **Unpublish…** in the web
  app, or `dockitchen publish` / `dockitchen unpublish` in a terminal, where the person answers a prompt.
- `request_publish` (MCP) makes a draft: the destination gets `draft: true`, a website page is written with `draft:
  true` in its front matter (the site leaves it out), `published.json` records `draft: true`, and the `publish` audit
  row says `draft: true`. A person publishes it live from the Publish box.
- `request_publish` is refused, before any job, when its settings ask for `draft: false`, when the destination cannot
  hold a draft (`file`, `command`, `webhook`, and a pack's publisher unless its file says `DRAFTS = True` and it reads
  the `draft` setting), and when the document is live on that destination (a draft would change or hide the live post).
- `unpublish` (MCP) of a live post is refused. A draft an agent published it may take down.
- Every refusal answers with a message that a person must do it from the Publish box in the web app, and is written to
  the audit log as `publish_refused` or `unpublish_refused`, with the account, the document, the destination and the
  reason.

A pack's own publisher that can make drafts says so with `DRAFTS = True` at the top of its file and writes the post as
a draft when `draft` is `true`; with the switch off, agents cannot publish to it at all until it does.

Where the switch holds: the server enforces it for MCP and for the jobs it runs. On a laptop or in CI it does not.
There, an agent that can run commands in your shell acts as you: it can set the marks a person's publish carries, or
answer the terminal's prompt, so nothing stops it publishing live. Give an agent the MCP tools, not your shell, when
it must not.

## Command destinations

A destination with `how: command` runs a program with the document on its standard input:

```yaml
# destinations/calendar.yaml
label: Social calendar
how: command
settings:
  argv: ["sh", "-c", "exec \"$DOCKITCHEN_PYTHON\" \"$(git rev-parse --show-toplevel)/tools/calendar/add.py\" linkedin"]
  secret: [PUBLISH_CALENDAR_TOKEN]
  files: [tools/calendar/add.py, tools/calendar/client.py]
```

- `argv` is the program and its arguments, run without a shell (here it starts one on purpose), in the document's
  folder. It gets a small environment
  (`PATH`, `HOME`, `LANG`, `TMPDIR`), plus `DOCKITCHEN_DOC`, `DOCKITCHEN_SLUG` and `DOCKITCHEN_PYTHON` (the server's
  own Python, which has dockitchen installed), and 300 seconds. On a timeout everything it started is stopped. Exit 0
  is success; anything else fails the publish with the end of its error output.
- `secret` names the environment variables the program needs. Each name must start with `PUBLISH_`.
- `files` lists the workspace files the command runs. It is required with `secret`.
- `page_url` (optional), such as `https://www.example.com/posts/{slug}/`: the page address when the command reports
  none.

A command publish is recorded in the document's `published.json` under the destination's name, with the step, the
slug and the page address when known, so the app shows the document as published. The command can report where it
published, on its standard output, in one of two ways:

- its last line is exactly an `https://` URL, or
- a line `DOCKITCHEN_RESULT {"url": "https://...", "path": "..."}`: JSON with only `url` and `path` (either may be
  left out), `url` an `https://` address. The last such line counts.

Anything else (an `http://` address, a URL inside a sentence, other JSON keys) is ignored, and `page_url` with
`{slug}` is used instead; with neither, the publish says "published" with no address.

A command publish does not lock the document against deleting steps, as a website publish does, unless the
destination file sets `website: true`:

```yaml
# destinations/site-sync.yaml
label: Site sync
how: command
website: true          # default false: this command publishes a website page
settings:
  argv: ["sh", "tools/site-sync.sh"]
```

### Approval covers the listed files

Code from the workspace runs only after someone approves it. For a command destination, the approval is a hash of its
`argv`, its `secret` names and the content of every file under `files` together. Change any of them and the next
publish asks again: the web app shows "This document runs code from ..." with the code's first lines, and **Run it**
approves it. Only the listed files are covered. A module the command imports that is not listed is not checked, so
list everything the command runs. A listed file that is missing, or whose real path is outside the workspace and its
organization pack, is refused.

Approvals are kept for the service account (`~/.config/dockitchen/trust.yaml` in its home). `dockitchen audit`, run in
a clone of the workspace, lists every piece of code and every host it uses without running any of it.

### Turning code approval off

`code_approval` in the server config decides whether workspace code waits for an approval:

```yaml
code_approval: off      # default: ask
```

- `ask` (the default): code nobody approved is refused until someone presses **Run it** or runs
  `dockitchen trust approve`.
- `off`: the server and every job it starts run workspace code without asking, as `DOCKITCHEN_TRUST=all` does. The
  server log says so once at start.

With `off`, anyone who can push to the workspace repo or to its organization pack can run code on the server as the
service account. That code can read the env file (`/etc/dockitchen/team.env`, readable by the account) with its secrets,
such as model keys and `PUBLISH_*` tokens, and anything else the account can read. Turn it off only when everyone with
push access to those repos is someone you would give a shell on the server.

`DOCKITCHEN_TRUST` in the env file still works, and when it is set it wins over `code_approval`
(`DOCKITCHEN_TRUST=refuse` with `code_approval: off` refuses). The server refuses to start, and
`DOCKITCHEN_SERVE_CHECK_ONLY=1` fails, when `code_approval` is anything other than `ask` or `off`. Restart the
service after changing it.

### Secrets in the env file

The values of the `PUBLISH_*` variables go in the instance's env file:

```sh
# /etc/dockitchen/team.env
PUBLISH_CALENDAR_TOKEN=<the token>
```

Restart the service after a change. Only a publish job's worker gets them, and only the ones its destination names;
a destination cannot ask for any variable that does not start with `PUBLISH_` (so never for the model's key or the
signing keys). When a named variable is not set, the publish fails before the program runs, and the message names
the variable, never a value.

## Where a destination may send

A destination's `url` is workspace content: anyone who can push to the workspace or its org pack can change it. So
on a server every destination that sends over the network (the bundled `webhook`, and a plugin destination that uses
`dockitchen.publishers.net`) is held to three rules:

- **No redirects.** A `3xx` answer fails the publish ("answered 302, a redirect to ..."). Point the destination at the
  final address. This holds on your own computer too.
- **Public addresses only.** The URL's host is looked up once, every address it resolves to is checked, and the
  connection goes to the address that was checked, so a name that resolves to something else a second later (DNS
  rebinding) gets nowhere. Refused: loopback (`127.0.0.0/8`, `::1`), private (`10/8`, `172.16/12`, `192.168/16`,
  `fc00::/7`), link-local (`169.254/16`, `fe80::/10`), shared (`100.64/10`), unspecified, multicast and reserved
  addresses, and the cloud metadata addresses (`169.254.169.254`, `fd00:ec2::254`, `169.254.170.2`, `168.63.129.16`,
  `100.100.100.200`). A laptop server (`dockitchen start`) allows loopback, so a receiver on your own computer works;
  `dockitchen publish` outside a server has no address rule.
- **Secrets bound to hosts.** A `PUBLISH_*` secret bound to a host is sent to that host and no other. A destination
  that names it with a URL on any other host fails its check before any job, with the binding in the message.

Both lists live in the server config:

```yaml
publish:
  secrets:
    PUBLISH_GHOST_KEY: ghost.example.com      # sent only to ghost.example.com
    PUBLISH_HOOK_TOKEN: hooks.example.com
  allow_private_hosts:                        # internal hosts a destination may reach
    - wiki.internal                           # a host name: matches the URL's host exactly
    - 10.20.0.0/16                            # an address or a network: matches what the host resolves to
```

- `secrets`: `PUBLISH_*` name to one host (a name or an address; no `https://`, port or path). A host matches
  exactly: `ghost.example.com` does not cover `www.ghost.example.com`. A secret with no binding is sent wherever its
  destination points, as before 0.7.
- `allow_private_hosts`: host names, addresses and CIDR networks. A metadata address is never allowed, and the server
  refuses to start when the list names one (or a network that holds one).
- A `command` destination may not use a bound secret: it runs its own program, and DocKitchen cannot hold that
  program to a host. Remove the binding, or send through a destination that uses `dockitchen.publishers.net`.
- Restart the service after a change. The server hands both lists to its publish workers. It ignores
  `DOCKITCHEN_PUBLISH_ALLOW_PRIVATE` and `DOCKITCHEN_PUBLISH_SECRET_HOSTS` in the environment that starts it: only the
  config counts.
- A bound secret goes only over https, except to a loopback address.
- An IPv6 address that carries an IPv4 address (IPv4-mapped, IPv4-translated, IPv4-compatible or NAT64
  `64:ff9b::/96`) is judged by that IPv4 address; the local-use NAT64 prefix `64:ff9b:1::/48` is refused.
- A server never sends a destination's request through a proxy from its environment (`HTTPS_PROXY`, `HTTP_PROXY`):
  it connects to the address it checked. `dockitchen publish` on your own computer, with no server, uses them.

These rules hold workspace content to what the admin allowed. They are not a sandbox for plugin code: an installed
plugin runs with the service account's rights, and one that opens its own connections is not held by them.

## Publish to the website from the server

With `publish.push` set, a Publish to a website destination commits the post into the server's own clone of the
website repo and pushes it. If the website deploys on every push to that branch, **a Publish deploys the live site,
with no review by anyone**. Anyone who can publish can then change the live site. Leave `push` off to keep a person
in between.

```yaml
publish:
  site_repo: /opt/dockitchen/team/website     # the server's own clone of the website repo
  push: main                                   # off (the default), or the branch to push to
  agents_live: true                            # the default; false: agents publish drafts only (see above)
```

`site_repo` replaces the workspace file's `site_repo` for the server and its jobs (the workspace file names a path on
someone's laptop). It counts with `push: off` too: the files are then written into this clone and nothing more.

A website destination is one whose publisher the workspace or its organization pack defines under `publishers:`.
The bundled destinations (`file`, `command`, `webhook`, `website`, `local-site`) never push.

What one publish does, holding a lock on the clone so two publishes never mix:

1. Checks the clone: it must be on the `push` branch, with no uncommitted changes to tracked files and no commits the
   remote lacks. A website repo with a `package.json` also needs `node` and its packages (`npm ci` run in the clone, and again whenever `package-lock.json` changes: a publish is refused while the packages are older than the lock).
2. Fetches, and rebases the clone onto the remote branch, so files other people pushed are kept.
3. Runs the destination, which writes the post and its images and says which files it wrote.
4. Stages only the files the destination says it wrote: the post, its images, and the WebP and `-400`/`-800` copies
   the site's image script makes beside each image. Nothing else in the clone is ever committed. A new file anything
   else puts in the clone meanwhile (another program's temp file) is not committed; on a publish that succeeds, or
   fails after its destination said what it wrote, it is left alone. If a tracked file outside that set changed, the
   publish fails and names it; that edit is kept in a stash (`dockitchen recovery <time>`, see `git stash list`), the
   publish's own files are removed, and nothing is pushed.
5. Commits them as `Publish <doc> to <target> (requested by <name>)`, with a `DocKitchen-Publish:` trailer. The
   author is the person who pressed Publish; the committer is the clone's own git identity.
6. Pushes to the branch. If someone pushed in the meantime, it rebases once and pushes again. It never force-pushes.

When any step fails, the publish fails with a message that says why (for example the conflicting files, or what the
remote said when it refused the push), the clone is put back as it was before, and nothing is recorded as published.
A failed sync or push also raises the `git_sync_failed` alert to the `notify:` rules (see
[Notifications](notifications.md)), once per distinct failure: the same refusal on the next publish is not told
again, and a later publish that pushes clears it. Fix the cause, then publish again.

### A cancelled publish

Cancelling a publish job sends it SIGTERM: the publish puts the clone back before it ends, as for a failure. If the
cancel lands while `git push` runs, the publish first asks the remote whether the commit got there: if it did, the
publish is reported and recorded as published; if the remote cannot be asked in time, the message says the push may
have reached the branch and to check the site; otherwise nothing was published.

A publish that is killed outright (SIGKILL, a crash, a reboot) cannot clean up; it leaves `dockitchen-publish.marker`
in the clone's git dir, with the time it started. The next website publish sees the marker and cleans up first, and
destroys nothing:

- it aborts a rebase left in progress and removes a stale `.git/index.lock`;
- uncommitted edits to tracked files are stashed (`git stash push -m "dockitchen recovery <UTC time>"`; see
  `git stash list`), never discarded, before the clone is reset;
- the killed publish's own unpushed commit (one whose trailer block is exactly `DocKitchen-Publish: <target>`, and that the marker names) is dropped;
- untracked files it may have written are moved, keeping their paths, to
  `.git/dockitchen-recovered/<UTC time>/`, never deleted. These are the files it reported when it got that far;
  otherwise the new untracked files modified since it started (dotfiles excluded). An untracked file older than that
  publish is left where it is.

The publish's result says what was moved or stashed (`recovered`). It never discards a commit DocKitchen did not make:
if the clone holds one that is not on the remote, the publish fails, says so, and raises `git_sync_failed`.

A publish that fails in-process before its destination said what it wrote moves the new untracked files since its
start to the same folder in the same way.

To clean up by hand, as the service account in the clone:

```sh
git rebase --abort                       # only if a rebase is in progress
git status                               # what is changed or new
git log origin/main..HEAD                # commits the remote lacks: keep or push any that are not DocKitchen's
git reset --hard origin/main             # back to the remote branch (after fetching)
git clean -n                             # list untracked files; delete the ones a publish left
rm .git/dockitchen-publish.marker
```

The result says it was pushed: the web app's Publish box shows the commit, and `request_publish`'s `job_result` has
`pushed`, `site_commit`, `branch`, `url` and the note "the site deploys in a few minutes". The page address comes
from the destination's record, or from a `page_url` setting in the destination file, where `{slug}` is the post's
slug:

```yaml
# destinations/blog.yaml
settings:
  page_url: https://www.example.com/blog/{slug}/
```

### What the host needs

- The clone, made by the service account: `git clone <url> /opt/dockitchen/team/website`, on the `push` branch.
  `serve` refuses to start with `push` set when `site_repo` is not a git clone.
- A git identity in the clone for the committer: `git -C <clone> config user.name ...` and `user.email ...`. When
  the host enforces push rules (GitLab's "committer email must be verified"), the email must be one the push
  credential's account has verified, or every push is refused.
- A push credential the service account can use with no one at the keyboard, such as an SSH key in its `~/.ssh` with
  write access to the repo. Jobs get the service account's `HOME`, not an SSH agent.
- What the destination's scripts need. A destination that runs a script from the website repo (an image converter, a
  hero image script) needs that script's tools: for Node scripts, `node` on the service account's `PATH` and
  `npm ci` run in the clone (run it again when the repo's `package-lock.json` changes).

## Unpublish

**Unpublish…** on a published document's row in the **Documents** table takes the page off the site again. It is
there only for a document published to a destination that can unpublish. It asks first ("Unpublish <title>?", with
the page's address); **Keep it live** is the default. In a clone it is `dockitchen unpublish <doc> --from
<destination>`. Anyone who can publish can unpublish. From Claude Code the `unpublish` tool may take a live post
down too, recorded as the agent's, with an `unpublish_live_by_agent` row in the audit log; with `publish: agents_live:
false` it takes down only a draft an agent published (see [Agents can publish live](#agents-can-publish-live)). It
runs as a job, like a publish, with an `unpublish` row in the audit log.

What it does depends on the destination:

- A website destination (the bundled `website`, or a pack's publisher that defines `unpublish`) hides the page and
  keeps the file: it sets `draft: true` in the post's front matter and changes nothing else. With `publish.push` set,
  that file alone is committed as `Unpublish <doc> from <target> (requested by <name>)`, with the same trailer, and
  pushed the same way as a publish (the lock, the sync, the clean-up on failure, `git_sync_failed`).
- A command destination unpublishes only when its settings have an `unpublish` argv. It runs like `argv`, with the
  document's `published.json` entry as JSON on its standard input:

  ```yaml
  settings:
    argv: ["sh", "tools/post.sh"]
    unpublish: ["sh", "tools/unpost.sh"]
  ```

- Any other destination (a file, a webhook, a Google Doc) has no Unpublish. The button is not shown and the command
  refuses: take the page down where it was published.

Afterwards `published.json` keeps the entry, marked `unpublished` (when and by whom), so the document shows as not
published, the website lock no longer applies (its steps can be pruned and the document deleted), and the Publish
box's history shows both the publish and the unpublish. Publish again to bring the page back: it clears `draft` and
the mark. The `unpublished` notification event tells a `notify:` rule that lists it.

## The publish queue

Outside a server, a publish can be a request file in the repo
(`<doc>/publish_requests/<stamp>-<target>.yaml`) that whatever publishes for the workspace picks up with
`dockitchen publish --pending`: a GitHub Action on a schedule, or a person (see
[Run DocKitchen in CI](../how-to/run-dockitchen-in-ci.md)). On a server you do not need it: the server publishes at
once. If requests are still waiting in the repo when you move a workspace onto a server, process them first
(`dockitchen publish --pending --dry-run` lists them) so nothing is published twice.

A request is pinned to a step and to the document's text at that moment; the publish is refused if the document
changed since. The same holds for a server publish.

## CI on the server

`dockitchen ci` regenerates the documents whose source files (template inputs of `type: file`) changed in the repo,
on a new branch, and opens a pull request. On a server it is a job of its own, run in a separate worktree under the
state folder, so it never moves the files the other jobs work on. Only its branch is pushed, never `main` and never a
website repo.

Two ways to start it:

- `ci.schedule: daily` in the configuration starts a run once a UTC day. The first run only records where `main` is;
  later runs cover the commits since the last run that finished.
- An admin starts one with `POST /api/admin/ci.run` from a signed-in admin session. The web app has no button for it
  yet.

```yaml
ci:
  schedule: daily
```

To open the pull request, the server needs a GitHub token in the env file:

```sh
# /etc/dockitchen/team.env
DOCKITCHEN_CI_GH_TOKEN=<a token that can push branches and open pull requests>
```

Only a CI job's worker gets it. Without it the branch is pushed and the announcement says no pull request was opened.
Finished runs are announced to the `notify:` rules as the event `ci` (see [Notifications](notifications.md)). A run
with nothing to regenerate says nothing.
