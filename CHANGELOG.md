# Changelog

The release commit (`release: <version>`) carries each release's notes; this file collects them until then.

## 0.8.1 (2026-12-31)

- Fixed: after an upgrade, the first step on any document rewrote the canvas pages of every document, and then each
  edit to another document stopped with "... are not committed". It happened in a workspace with `git: {sync: auto}`
  whose repo holds the `flow/` folders. The pages no longer stop an edit or a pull, and the next step on a document
  commits its own. Your own uncommitted files still stop it.
- Fixed: a canvas page's `files.json` listed the images in a different order each time it was written.

## 0.8.0 (2026-12-31)

- Added: `dockitchen serve setup` sets up a team server in one command. It asks for the web address, the first admin,
  the documents' Git repo, the AI provider and Google sign-in, and checks each answer. Then it makes a deploy key,
  writes `config.yaml`, a private `server.env` and a filled-in `nginx.conf`, makes the first admin, and prints the
  commands that start the server. It never changes a server that is set up. Every question has a flag, for scripts.
- Added: `dockitchen serve --env-file FILE` and `dockitchen serve service install --env-file FILE` read the server's
  secrets from a file. On macOS the service had no way to read one.
- Security: updated the packages Snyk flagged that have a fixed release: FastAPI (0.163.2), Starlette, python-multipart,
  PyYAML, httpx2 and LiteLLM (an optional extra). Among them is a Starlette fix for crafted form requests that can tie
  up a server.
- Changed: SECURITY.md says that Snyk checks the dependencies too, and lists the package issues that stay open and why.
- Security: the server turns off the telemetry support that newer FastAPI versions have.
- Added: the "Connect an AI model" screen links to the demo and to the docs, for someone who has no key yet.
- Docs: "Start from the example" says how to open the example workspace on your own computer with no AI key, and the
  README and the install page link to it. Its steps now approve the example's check script before
  `dockitchen check-replay`, which refused to run it.
- Fixed: running `dockitchen serve service install` with `sudo` as the docs said left files of root's in the server's
  install, and its next upgrade stopped with "Permission denied". The commands in the docs no longer do, and
  docs/server/upgrade.md says how to repair a server that has them.
- Docs: a note under the walkthrough says that the Claude phone app can't connect to DocKitchen yet.

## 0.7.4 (2026-12-30)

- Fixed: while a job wrote new versions of a document, the canvas's open panel could close and stay closed after the
  job finished. The open box now stays until the new version's box is drawn, and the canvas then opens it.
- Fixed: the Read tab and `current.html` showed a code block as plain text with its ``` marks. It is now a code block,
  also when it has blank lines, holds another code block, or sits in a list.
- Fixed: saving a document split a code block at its blank lines. A `# comment` after a blank line became a title, got a
  blank line below it, and could leave a marker such as `<!-- t2 -->` in the code. In the output of a new step a code
  block is now one paragraph with one id. Documents and steps made before stay as they were, so nothing goes out of
  date; the Read tab and the canvas no longer show the markers in their code blocks.
- Fixed: the canvas could offer text editing on a paragraph with a code block right below its text, and saving that
  edit could damage the code. Such a paragraph now takes comments only.
- Fixed: publishing now refuses a draft that still holds a `[fact needed: ...]` note, the wording the starter pack's
  voice and answer page ask for. Any bracketed note of one to four words and "needed:" counts as an open slot, such
  as `[number needed: ...]` or `[customer quote needed: ...]`. Before, only `[story needed: ...]` and a few fixed
  wordings did, so such a draft could go out with the note in its text.
- Docs: the README and the docs home page show an animated walkthrough.

## 0.7.3 (2026-12-30)

- Added: CodeQL scans the Python and the web app's JavaScript on each pull request, each push to `main` and once a
  week (`.github/workflows/codeql.yml`); results go to the repository's code scanning.
- Added: OSV-Scanner checks every package `uv.lock` pins against the OSV vulnerability database on each pull request
  and push to `main` (`.github/workflows/osv-scanner.yml`), and fails on a known vulnerability. `osv-scanner.toml`
  lists the ones skipped, each with a reason and an expiry: today only Pillow's GHSA-rr9w-vmjp-9cg9 (no fixed
  release yet; it is in `PIL.ImageMath`, which DocKitchen never uses).
- Added: ruff now runs the Bandit security rules (`S`) and bugbear (`B`). `ruff.toml` says why each rule it skips is
  skipped; every other hit was fixed or carries a `# noqa` with its reason. The Sapling AI-score call refuses a
  `SAPLING_URL` that is not http or https.
- Added: each file on a GitHub release (wheel, sdist, installers, SBOM, `SHA256SUMS`) has a Sigstore signature
  bundle, `<file>.sigstore.json`, made by the release workflow's own identity. docs/how-to/verify-a-release.md shows
  how to check one with `sigstore verify identity`. The files are signed before anything goes to PyPI, so a signing
  failure stops the release with nothing published.
- Changed: every `actions/checkout` step in `.github/workflows` sets `persist-credentials: false`, so no later step
  of a job can use the git token the checkout would otherwise leave behind.
- Changed: every GitHub Action in `.github/workflows` is pinned to a full commit SHA, with its version in a comment;
  Dependabot keeps the pins current.
- Security: the leak scan's email and internal-host patterns now run in linear time. A long line with no match
  (a minified file in a pack) took 10 to 20 seconds per pattern; the matches are the same.
- Security: the sign-in page follows `next` only when it is a path on this server (one leading `/`, not `//` or
  `/\`), checked in the page as well as by the server. Sign-out does the same, and the consent page follows only a
  loopback callback.
- Security: the sign-in and consent pages fill their placeholders in one pass, so a `next` or a client name that holds
  `{{join}}` or `{{account}}` shows as text.
- Security: a job's cleanup refuses a document or step name that could read as an option or a path before it runs
  `dockitchen drop`, and a pack's pull request shows as a link only when it is an https address.
- Added: `requirements.txt`, exported from `uv.lock` for dependency scanners such as Snyk that cannot read `uv.lock`.
  Do not install from it. `scripts/export_requirements.py` rewrites it, and a test fails when it is out of date.
- Docs: SECURITY.md's new "How we check it" lists every check on the code (CodeQL, OSV-Scanner, ruff's Bandit rules,
  Snyk, gitleaks, Scorecard, fuzz tests, coverage, pinned actions, Sigstore) and where to see the results. The
  README adds the OpenSSF Best Practices and CodeQL badges, and its "Is it safe to install?" names the checks.
- Docs: on an Intel Mac, uv builds `cryptography` from source (no ready-built package), which takes a few minutes;
  the install pages say to run the line again if the build crashes.
- Added: test coverage. A new `coverage` CI workflow runs the suite with line and branch coverage of `src/dockitchen`
  (the `dockitchen` processes the tests start included) on every pull request and push to main, puts the totals in
  the job summary, keeps `coverage.xml`, and fails on a big drop. CONTRIBUTING.md gives the command.
- Added: property-based fuzz tests (Hypothesis, `tests/fuzz`) for the code that untrusted input reaches: the
  workspace file, pack and plugin manifests, a server's `config.yaml`, document and path names, MCP tool arguments
  and the Markdown-to-HTML converter. They run with the suite in under a minute.
- Fixed (found by the fuzz tests): a document name, comment id, comment target, due date, version name or
  `plugin new` name with a trailing newline is refused (`$` in their patterns let one through).
- Fixed (fuzz tests): a workspace file or server config with a mapping key that is a number next to text keys, a
  `~name` path for an account that does not exist, a NUL in a path (the workspace file's paths and the server
  config's `state_dir`, `workspace`, `tls_cert`, `tls_key` and `publish.site_repo`), `caps:` that is not a mapping or
  `trusted_proxies: false` now says what is wrong instead of failing with a traceback. So does a server config that
  is not valid YAML.
- Changed: a server config's `admins:` or `trusted_proxies:` written as a mapping (`admins: {ann: 1}`) is refused
  with "expected a list or a comma-separated text". Before, its keys were quietly taken as the list.
- Fixed (fuzz tests): a pack's `requires:` or a plugin manifest's `api:` with a number of thousands of digits is
  refused as malformed instead of failing with a traceback.
- Fixed (fuzz tests): MCP tool arguments are checked against the schema's item counts and map values before anything
  runs: `revert` takes at most 200 paragraphs, and an error says "at most 200 entries, got 201" or "at least 1 entry,
  got 0".
- Changed: `request_review` and `request_publish` settings take texts, numbers and true/false. A number or true/false
  is stored as text (`3` as "3", false as "false"). 0.7.2 took them for `request_review` only; anything else is refused.
- Fixed: `scripts/bump_version.py` writes LF line endings on Windows too; it wrote CRLF there.
- Fixed: on Windows, the New page's helper (questions, angles, template suggestions) could stop with "There is no
  helper job" while its job was running: a status poll that came as the worker rewrote the job's record read it as
  missing. It now tries again, as the rest of the job code does.
- Fixed: the site preview could answer "no such page" for a page that was there, when a rebuild finished its swap
  between the preview's two looks at the folder.

## 0.7.2 (2026-12-29)

- Fixed: `sudo dockitchen serve service install` no longer refuses a `publish.site_repo` that belongs to the service
  account as "not a git clone" (git's `safe.directory` check refused root's read-only check). When the check does
  fail, the message carries git's own reason. A system unit now lists `publish.site_repo` in `ReadWritePaths`, so a
  website publish can commit into the clone under `ProtectSystem=strict`, and the installer warns, with the `chown`
  to run, when the clone belongs to another account than the one the server runs as. `dockitchen serve` and
  `serve check` refuse such a clone at start, naming its owner and the `chown -R <account>: <clone>` that fixes it,
  instead of failing the first publish with "dubious ownership". `/` or a top-level system folder (`/etc`, `/usr`,
  `/var`, `/opt` ...) is refused as `publish.site_repo` for a system unit.
- Fixed: `dockitchen start` no longer mixes its files into a home folder that holds something else. On macOS
  `~/DocKitchen` is the same folder as a server's `~/dockitchen` (say `~/dockitchen/personal`); start now refuses such
  a folder, names it (and the other-cased folder it really is), and says how to pick another (`--home` or
  `DOCKITCHEN_HOME`). An empty folder, a first run cut short (even mid-write of `server.yaml`) and an existing start
  home work as before; a `server.yaml` that is not start's says so.
- Added: `scripts/bump_version.py OLD NEW [--dry-run]` bumps a release's own version strings (and turns
  `## Unreleased` into the dated release heading), never a dependency specifier or prose that names an older version.
  CONTRIBUTING.md's release steps use it.
- Fixed: a job's cleanup after its worker was lost or paused (dropping the steps it left half done, which waits for a
  git push in progress) no longer runs while the server holds its job table lock, so submits, cancels and status polls
  no longer stall behind a push. A ci run's start waits for the git lock only a short while, and not under that lock.
  A cancel that lands while that cleanup runs is taken (it was refused with "job has finished" and the job ran again).
- Fixed: a ci run started right as the previous one finished no longer regenerates the commits that run already
  covered (extra model calls): the start now reads where the last run ended under the job table lock.
- Fixed: a server stop no longer waits the full graceful wait for an MCP client's open stream: open MCP streams end
  as soon as the stop begins, like the web app's live updates.
- Fixed: an image upload just over its 10 MB limit gets its 413 ("the request body is too large") on every client.
  Before, the server read an oversized body before answering only when it was under 8 MB in all, which no oversized
  upload ever is, so a client still sending (often on macOS) saw "connection reset by peer" instead. The server now
  reads up to 8 MB past the path's own limit (and at most 5 seconds) before its 413.
- Changed: the whole Documents listing (`GET /api/documents` without `?per=`) keeps each published row's Unpublish
  choices until the document, a destination or the workspace's settings change, instead of reading every destination
  file again on each request (200 documents, warm: 0.15 s to 0.05 s).
- Fixed: the Jobs panel kept a queued job's "Queued" for only a second: its countdown then said "Running" though
  the job had not started. Its progress bar and the document bar now say "Queued" too.
- Fixed: a live refresh of the document canvas (a job ending, a teammate's change) took keyboard focus off the box that
  had it, so Enter pressed just after opened nothing. The redrawn box keeps the focus.
- Fixed: on the "Your notes changed" bar, Redraft turned on, and "<name> is working on this document." disappeared,
  for a moment after each live refresh, until the claims answer came back. The redrawn bar starts from the last answer.

## 0.7.1 (2026-12-28)

- Fixed: a reviewer's typo fix (the review box's **Fix a typo…**) must be one paragraph of plain text. Text that would
  add a heading, an image or a second block is refused with 400 and nothing is written; before, it went into the post
  as new structure under the "typo fix" label. The accepted card now names each fix's own author and lists only the
  fixes in the version accepted, and a fix whose run stopped no longer moves the review box onto it.
- Fixed: Settings, Packs, Browse says "The public index has no packs yet" only when no index lists anything and nothing
  was searched for; a search that finds nothing says "Nothing found".
- Fixed: **a server stop can no longer leave a document busy for ever** (the 0.7.1 server review of the stop and
  settle added by #64). The stop's wait for running jobs is now measured from the signal, so the kill and the settle
  always fit before the stop's own limit; the settle does the rows that need no git work first and stops at its
  deadline. A row left `running` over a job.json already queued again or cancelled (a stop cut off between the two
  writes) is brought to match on the next start, instead of keeping its document busy until someone edits the
  database. A cancel cut off before its cleanup finished is cleaned up then too.
- Fixed: under systemd the stop fits inside the unit's real stop timeout (`systemctl show -p TimeoutStopUSec`), so a
  server still on a 0.7.0 unit (systemd's default 90 s) waits less for its jobs instead of having Postgres SIGKILLed in
  the middle of the settle. When the timeout cannot be read the wait is 20 seconds. A unit whose TimeoutStopSec is
  below 150 seconds is warned about at start, pointing at the upgrade guide's "reinstall the unit".
- Fixed: a **publish or unpublish job stopped part way is never run again on its own** (it may have published before
  its commit, and running it again would publish twice). On a stop and on the next start it is marked lost with
  "check the destination before you publish again", and the `job_failed` alert goes out. This predates 0.7.1.
- Fixed: a stop takes each clone's git sync lock before it stops a job's worker (waiting at most 5 seconds), as a
  cancel does, so the kill never lands mid-commit or mid-push.
- Fixed: a stop that skips the app's shutdown (a second Ctrl-C makes uvicorn force its exit) still stops the running
  jobs before Postgres stops, and a stop no longer waits for ever on an executor pass that did not end. It runs once.
- Docs: the install guide says that the wait for jobs on a stop is off in containers (Docker, Podman) and in units
  whose ExecStart is a shell that doesn't `exec` serve, and that `DOCKITCHEN_STOP_JOBS=1` turns it on there.

- Changed: **a faster Documents listing** (0.7.1). `GET /api/documents` with a page (`?per=&page=`, what the
  Documents page asks for) now sorts and filters on each document's cheap fields (its last change time, template and
  whether it is published) and builds the full state, with its canvas, only for the rows on the page; a title search
  still reads every document. The answer is the same as before, row for row (tests compare every page, per, template
  and published filter with the whole listing). A warm listing no longer walks every document's folders on each
  request: while the app's watcher runs, a kept state is trusted until the workspace's change stamp moves (every
  `dockitchen` command replaces `.dockitchen/stamp/changed` when it ends, so a write from the CLI, a job's worker or
  the MCP shows on the very next request) or the watcher sees a change (a hand edit, a `git pull`), and for at most a
  minute. Destination files are checked against the schema once per file change, not once per published row. The
  first page load asks for `/api/workspace` once, not twice (welcome.js and the document page share core.js's
  answer). New perf numbers: the first page on a fresh server, and the first load's `/api/workspace` count.
- Fixed: settling a job no longer does its telling under the executor's row lock (the 0.6.2 review: "executor.view
  settles under the global lock while alerts are sent"). A status poll or the tick that settles a job, and a cancel of
  a queued job, now only change rows under the lock; the page's event, the `job_failed`, `git_sync_failed` and
  `unpublished` alerts, a ci job's worktree prune (which waits on the git sync lock a push may hold) and announcement,
  and the matching job run once it is let go, in the same order and once per job. A slow notify receiver or a long git
  push no longer holds up submits, cancels, claims and status polls.
- Fixed: an audit row whose session is bound to something that is not a database engine (a stand-in in tests) is
  refused and logged, not "committed" to nothing; this was the `SAWarning ... already in a transaction` from
  `audit.py` in the test suite. Audit rows on a real database were never at risk: each is written on a connection and
  in a transaction of its own, and a new test checks that one stays when the caller's transaction rolls back. Any
  SQLAlchemy warning now fails the test suite.
- Changed: **friendlier empty pack searches** (0.7.1). When the public index has no entries yet, `dockitchen search`
  keeps its "nothing found" line and adds "The public index has no packs yet. Share yours: dockitchen pack share
  <pack> --list" with a link to the Share a pack guide; `--json` gets `public_empty` and `share: {command, url}`
  (null when the hint doesn't show) instead of more text. The app's Settings, Packs, Browse page says the same for an
  empty index, and an empty search there suggests other words and points at sharing a pack. An index that can't be
  read is never called empty.
- New: **MCP clients learn when a server upgrade changed the tools** (0.7.1). After the personal server went from
  0.6.5 to 0.7.0, a Claude Code session opened before the upgrade kept its 0.6.5 tool list (no `edit_many`) and skill
  text until it next called a tool, and nothing said so. Every MCP tool result now carries `tool_set`, a fingerprint of
  the server's tools (names and argument schemas); the server's instructions name the tool set they were sent with,
  and `workspace` lists the tools the server offers the caller. The skill tells the agent to ask the person to
  reconnect (`/mcp`, Reconnect, or restart Claude Code) when they differ. Tests pin that a restart answers an old MCP
  session id with 404 (the spec's signal to initialize again). The upgrade guide and "Use it from AI tools" say to
  reconnect after an upgrade.
- Changed: the app's **Rebuild** writes the paragraphs you edited as one batch edit step (`scope: paragraphs`, "Edited
  p1, p3 by hand"), as MCP `edit_many` does, instead of one edit step per paragraph; one edited paragraph is still a
  plain single edit, and old histories replay unchanged. An edit you made a comment when someone else changed the
  paragraph is now filed by the Rebuild's job once the edit step has run (or as its first call when no edit applies),
  not while the Rebuild is planned: a Rebuild that is refused or fails to start files none, so sending it again cannot
  file it twice. Its answer lists those comments as `{paragraph, target}`; a Rebuild with nothing to run still files
  them at once and answers their ids.
- New: `dockitchen keep-edit <doc> <step> --drop-missing` for a batch edit whose replay stopped with `missing-target`:
  it drops the entries whose paragraph is gone, re-pins the rest and records the dropped targets on the step
  (`dropped:`; `dropped` in `--json`). The stop's message names it; with every target gone it refuses.
- Fixed: a batch edit's text now comes back exactly as given. YAML turned NEL (U+0085) into a space, so a batch and a
  single edit of the same text gave different documents; such a text is now written double-quoted. Plain text keeps
  the usual style, so bodies written before look the same. A new batch entry's CRLF or lone CR becomes LF when it is
  added, as a single edit's body does (a CR kept in it came back on Windows as a paragraph break of its own).
- New: **human review UI follow-ups** (0.7.1). The reviewer can **Fix a typo…** in the review box: one paragraph,
  saved as a hand edit with their name (the normal per-paragraph edit: a paragraph someone changed since is refused,
  nothing written), and the box stays on the fixed version so Accept covers it. Only the reviewer's own fix moves the
  version the box holds; anyone else's edit still makes Accept answer "changed since you read it", and the person who
  asked gets 403. The canvas names the step **Typo fix by <name>** and the yes lists the fixes. **Ask for a review…**
  is in the document's top bar next to **Publish…** on a team server (hidden elsewhere and while a request is open).
  After an Accept the box closes and the canvas opens on the accepted draft's card. **Waiting for you** on the
  Documents page is a table like the Documents one (post, who asked, when, destination, due, overdue in red) with an
  empty state. New route
  `POST /api/docs/{doc}/human-review/{id}.fix`, audit row `review_fixed`.
- Fixed: `systemctl restart` (or `stop`) of a team server killed its running jobs mid-write. The unit's
  `KillMode=mixed` sends SIGTERM to serve alone and SIGKILL to everything left once serve exits, and serve left its job
  workers running, so they were SIGKILLed in the middle of a model call, a commit or a publish. A stop now waits up to
  60 seconds for the running jobs to end, then stops those still running (SIGTERM to each job's whole process tree,
  SIGKILL after 10 s) and settles them while the database is still up. A job that made no commit has what it left half
  done dropped and is queued again, so it runs from the start after the restart. One that committed is marked lost,
  with its commit kept. A second SIGTERM stops the jobs at once. This happens only under systemd (`$INVOCATION_ID`, and
  systemd itself as serve's parent; `DOCKITCHEN_STOP_JOBS=1` or `0` says it outright). In a terminal, under launchd, or
  under `dockitchen start`, a running job still goes on in its own process and the next start adopts it. Serve's own stop
  limit goes from 80 to 120 s. `serve service install` now writes `TimeoutStopSec=150`, so systemd's SIGKILL never comes
  first. Reinstall the unit to get it (docs/server/upgrade.md, "Upgrading to 0.7.1").
- Fixed: on a server whose proxy variable is set (`HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`), a publish that cannot reach
  its destination directly failed with only "timed out", "Connection refused" or "cannot resolve <host>". Since 0.7 a
  server never sends a publish through a proxy. The error now says the variable is set and not used, and points to
  docs/server/upgrade.md. A test checks both sides of the upgrade guide's claim: on your own computer a publish goes
  through the proxy (plain http and CONNECT); on a server it never does, and it fails at once (or at the request's timeout
  when direct traffic is dropped).
- Tests: the upgrade guide's rollback claim, that 0.6.x runs on a database 0.7 upgraded, is now tested. A database gets
  every 0.7 upgrade, 0013 included, and has a Slack ID set; dockitchen 0.6.5 from PyPI, in its own virtualenv, then runs
  its schema upgrade, `serve admin add` and a whole `serve` start, sign-in and stop on it; then 0.7 runs on it again. The
  claim holds. Marked `old_release` and skipped unless `DOCKITCHEN_E2E_OLD_RELEASE=1` (it needs the network).
- Fixed: stopping `dockitchen serve` with the web app open no longer waits the whole 10 s graceful timeout and then
  logs two "ValueError: generator already executing" tracebacks. Live-updates streams (`/api/events`) now end on the
  signal itself, and a stream cancelled while its next chunk is being made closes its generator once that chunk is
  done, so the stream is always unsubscribed. The 100% CPU spin's guard stays; its log line now also records what the
  selector held for the socket. The one spin seen came from `key.data` raising IndexError on a selector entry with
  fewer than its four fields, which no Python code in the process makes; it did not reproduce under load (SSE drops,
  resets, half-closes, keep-alive timeouts) on macOS or Linux.
- Fixed: **the git sync lock now holds between threads of one server** (0.7.1). `gitsync.lock` counted its
  re-entry per process and announced the hold in `os.environ`, so while one server thread held a clone's lock (a
  comment's commit and push, a claim, a job cancel, a CI settle) another thread walked straight in, and their pulls,
  commits and pushes could meet in git's index. Worse, after one such overlap the shared count went below zero and
  the server stopped taking the lock file at all, so a CLI command in the same workspace was no longer kept out
  either. Every process any thread started meanwhile was also told it held the lock. The lock is now held by a
  thread (another thread waits, re-entry in the same thread still works, other processes wait as before), and only
  the processes the holding thread starts get `$DOCKITCHEN_GIT_LOCK`, in their own environment
  (`portable.dockitchen_env`); `os.environ` is never changed.
- Fixed: the Jobs button's count could stay at "none running" while a job ran. The page draws, and fetches the jobs,
  before its live-update stream is open; a job that started in between was announced to no one, and nothing fetched
  the jobs again. The page now fetches them again whenever the stream opens, also after it reconnects.
- Fixed: after a fast job (a review with few reviewers, say), the canvas could keep saying "The review is running.
  Progress is in Jobs." after the job had ended. When its only news of the job came within 3 s of that note, the
  canvas waited for more news that never came. It now looks again at the 3 s mark.
- Fixed: a live update (a comment, a job that ended, a teammate's change) scrolled the open text back to the top, and a
  redraw could move the Comment and Image buttons off the paragraph or picture you were pointing at. They went to
  whatever block slid under the pointer, or vanished over a heading, so Image could open the dialog for another
  paragraph. The text now keeps its place, and the buttons stay on their block until you move the pointer.
- New: **perf tests** (`tests/perf`, `scripts/perf.py`), run before a release and weekly in CI, never on a pull
  request. They time a real `dockitchen serve` with the fake model: the Documents listing on 50 and 200 documents, the
  app's first page load, MCP `edit` against `edit_many`, 5 and 10 people editing at once on a team server (no 5xx, no
  lost edit, serve's CPU back to idle), and a batch of draft and review jobs, each against a threshold in
  `tests/perf/thresholds.yaml`. `scripts/perf.py --compare` flags what got slower than an earlier report.

## 0.7.0 (2026-12-28)

- New: **batch edits over MCP** (0.7). `edit_many` changes several paragraphs (or images) in one call: every entry is
  checked with `edit`'s per-paragraph rule, then all are written as one `edit` step (one commit, one canvas box,
  "Edited p3, p7, p9") and run as one job, with no model call. A conflict on any entry writes nothing and lists every
  conflict; sent again with `on_conflict` per paragraph (keep, take or comment), the batch applies. A `comment`
  choice is filed by the job after the edit step runs, so a refused submit or a failed edit files none and a retry
  cannot file it twice. At most 50 entries, each paragraph once; only paragraph (`p3`) and image (`img:name`) ids. The CLI form is `dockitchen add <doc> edit --scope paragraphs --body-file edits.yaml`;
  a single-paragraph edit step is unchanged. On a local test server with the fake model, ten paragraph fixes took
  about 100 MCP calls and 14 to 19 s as single edits, and about 10 calls and 1.5 s as one batch.
- Fixed: `dockitchen serve` no longer spins at 100% CPU after one connection's close fails inside the event loop (seen:
  an IndexError from the selector while uvicorn closed an idle keep-alive connection, which left the socket registered
  and open for good). Serve's loop now notices a close that raised, unregisters and closes that socket, and logs it
  once. Every line of serve's log (uvicorn's, asyncio's, DocKitchen's) starts with a timestamp, and
  `kill -USR1 <serve pid>` writes every thread's stack to the log without stopping the server.
- New: **human review before publishing** (0.7). On a team server, **Ask for a review…** in the Publish box (or MCP
  `request_review`) asks one person to read a post before it goes live; until they accept or the asker cancels, nobody
  publishes it live, from the app or MCP (a draft still goes). The reviewer finds it under **Waiting for you** on the
  Documents page (with a count) and in a Slack message that tags them by the Slack member ID they set in Settings (an
  admin can set it too), and answers **Accept**, **Accept and publish** or **Ask for changes** (the note becomes a
  comment on the draft); anyone signed in may answer except the asker, only in the web app. The answer is a
  `human-review` step on the canvas (a dashed box while it waits); a yes covers the version read, its images, title and
  publish settings for one destination, and a later change, or a replay, needs a new one. A destination file may set
  `requires_acceptance: true` to need a yes for every live publish. New `dockitchen human-review`, `comment add
  --review`, `comment list --reviews`, MCP `reviews_waiting`, `review_cancel`, `review_move` (no accept over MCP), audit
  rows `review_*` and `publish_refused`, and the `account.slack_id` column. Without a request or the setting, publishing
  is unchanged.
- Fixed: **human review review fixes** (0.7). `draft: true` to a destination that never drafts (a `publishers:`
  function without `DRAFTS = True`) is held like a live publish; only the latest answer for a destination and version
  counts, so a later Ask for changes takes back an earlier yes; nobody can accept or ask for changes off a team server,
  and a single-user server is treated like a laptop (no review, the same `requires_acceptance` warning); after a plain
  Accept a publish with no settings, or only `draft: false`, goes out with the request's settings underneath (app,
  CLI and MCP); MCP `rebuild` and a revert never touch a review request; a queued request's run checks the review; an
  answer takes the document's job lock; a request file that does not read holds the publish; the app's held Publish
  writes `publish_refused` (with `waits_for`) and a refused answer `review_refused`; the comment child gets only the
  secrets of rules that hear requests, mentions or review events. In the web app, the reviewer's answer covers the
  version they opened ("The post changed since you opened it. Read it again."), "Human review needed" shows for the
  first destination that needs a yes (and the ask form starts on it), the reviewer reads "asked you to review", sees one
  line instead of every destination crossed out, and Slack names the post's title.
- Fixed: **Slack messages from a team server** (0.7). A request or mention made in the web app or over MCP now reaches
  the workspace's `notify:` rules: the `comment` command's child gets those rules' secrets (it had none of the server's
  variables, so nothing was sent).
- Fixed: **pack voices can be picked** (0.7). `new --voice`, `add draft --voice`, a favorite voice, MCP
  `new_document` and `draft`, the New document page and a branch version's voice in the app take an installed pack's
  voice (`<pack>:writers/<name>`) as well as `writers/<name>`. A picked pack voice is copied into the document's
  snapshot when the document starts, so the draft reads it from there even after the pack is updated or removed. An
  unknown voice is still refused, and a voice of a pack that isn't installed says so.
- Fixed: **plugin review fixes** (0.7). `dockitchen.testing.recorded` records the real URL behind a proxy
  (`HTTPS_PROXY` or a system proxy), so destination tests and `CONTRACT_TAPE` checks pass behind one, and its mismatch
  messages mask key, token, secret and password values in JSON and form bodies. The image maker and notifier contract
  checks run offline like the others; the docs say a step's subprocess is not sandboxed. New tests keep the
  docs' `@vX.Y.Z` pins, the Ghost plugin's floor and the plugin kit's floor in step with the version.
- Docs: the README's first screen is rewritten: a screenshot of the canvas beside the finished post
  (`docs/images/hero-canvas.png`), who it is for, what you get, and an invitation to try it and report what breaks.
  The flow diagram moved down to a "How a document is made" section above the links.
- Fixed: **packs review fixes** (0.7). A meta-reviewer, a cost count, a replay check and the flow canvas read a pack
  persona from the document's snapshot, never only the installed pack. A pack reviewer's points are suggestions: the
  meta-reviewer's picks of them are applied (marked untrusted), only a web reviewer's are held. Installed packs'
  templates, reviewers and voices (`<pack>:<name>`) show in the pickers, the app's new-document check and MCP
  `list_templates`. `pack add`, `update` and `request` take only the repo's own tags and branches, or a commit one of
  them points to (never `pull/...`). `--yes` with no terminal is refused unless `DOCKITCHEN_PACKS_CI=1`. A pack
  template can't enlist a reviewer that reads the web, and its step instructions are marked as the pack's in the
  prompt. On a team server a packs.lock entry is fetched only from a trusted source, and its first fetch is a
  `pack_fetched` audit row; a moved or deleted tag falls back to the pinned commit, and a failed fetch waits five
  minutes. `recipe/packs/<pack>/locked.yaml` records the commit a document's snapshot holds. A bare pack name is looked
  up in private indexes first and must name its index (`team:seo`) when more than one lists it. Save as pack reads the
  workspace's `.leaks-words`, and the leak scan knows Stripe keys, JWTs, Slack webhooks, `.local` and `.home.arpa`
  hosts, loopback, link-local and private IPv6 addresses. Saving over someone else's pack on a team server is for its
  maker or an admin. Pack file names are ASCII; a branch's `then.until` rubric is checked; a request's warnings are
  worked out again at preview. The index's weekly plugin check opens issues from a separate job, and every index
  workflow pins its actions by SHA.
- Fixed: **packs review fixes (2)** (0.7). A document made from a pack template records its qualified name
  (`seo:seo-post`) in source.yaml, recipe/lock.yaml and the seed's markers, so its steps' instructions are marked as
  the pack's, `template diff` and `upgrade`, the canvas and `pack use` read the pack's template (never a workspace
  template of the same name), and a document on a pack template alone gets a `packs:` entry in recipe/lock.yaml.
  A packs.lock entry's commit is fetched by its id only when the repo's listing shows its tag moved or was deleted,
  or for a commit pin, and only when one of the repo's tags or branches reaches it (a fork's commit is refused); a
  cached commit no longer lets `pack add --ref <commit>` skip that check. `packs: public_index: off|<url>` in the
  server config replaces `DOCKITCHEN_PUBLIC_INDEX` on a server and reaches its jobs. Each server instance keeps its
  own `pack_fetched` spool in its state folder and audits an entry the first time it uses it. A persona added to a
  document's pack snapshot comes from the commit its locked.yaml records, or is refused. A team server trusts a
  `file://` pack repo only from a private index. Save as pack is hidden on a pack template's page.
  Release checklist: pin the docs' and README's GitHub install of dockitchen-ghost to the release tag
  (`git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost`) once the tag
  exists, and let tests/test_readme.py accept that form.
- New: **publish network safety** (0.7 P0). On a server, a destination's secret can be bound to one host
  (`publish.secrets: {PUBLISH_GHOST_KEY: ghost.example.com}` in the server config), and a destination that would send
  it anywhere else is refused before any job. Publishers never follow a redirect, and on a server they connect only
  to public addresses, checked after the DNS lookup (no loopback, private, link-local or cloud metadata address, so
  no DNS rebinding); a laptop server still allows loopback, and `publish.allow_private_hosts` lists the internal
  hosts a team must reach. The `webhook` destination follows these rules; plugin destinations get them through
  `dockitchen.keys.get_for` and `dockitchen.publishers.net.request`. A `command` destination may not use a bound
  secret.
- New: **five plugin kinds, one registry, the api range** (0.7 P1). Image makers and notifiers are plugin kinds now,
  next to backends, steps and destinations, in the same registry, `dockitchen.plugins` entry-point group and manifest
  schema. The built-in `none` image maker and the `slack` and `webhook` notifiers are bundled plugins, so an installed
  package can add an image maker (for an `image` step's `backend: images/<name>`) or a notifier (a `notify:` rule's
  `kind`). Existing `image_maker:` settings and `kind: slack` rules work as before. A plugin can declare the plugin
  API versions it supports as a range (`api: ">=1,<2"`, or `API` in an entry-point module); `api_version: 1` still
  loads, and a plugin outside its range is refused with a message naming it and both versions. `dockitchen plugins`
  (and `--json`, with a new `api` field) lists all five kinds, and `dockitchen plugin check` has contract checks for
  the two new ones.
- New: **a server runs only the plugins its config allows** (0.7 P2). Installing a package into a server's
  virtualenv is no longer enough: an installed plugin runs only when the server config's `plugins: allow:` names it
  (with an optional version range, `"ghost>=0.2,<1"`), and one it leaves out is never imported. A team server with no
  `plugins:` key runs no installed plugin, so add any you use before upgrading; laptop mode still runs every installed
  plugin. A bad list stops the server at start. A workspace's own `plugins:` code follows `code_approval`, as before.
  `dockitchen plugins` says why each plugin may run, lists blocked ones with the reason, and takes `--config` to judge
  by a server config; `--json` gains `allowed`, `why` and `blocked`. Changed: **a built-in always wins a name clash.**
  A workspace, org pack or installed plugin named like a built-in of its kind (for example a destination called
  `file`, or now `wordpress`) used to replace it; it is now refused, with the reason under `refused:`. Rename such a plugin.
- New: **a kit for plugin authors** (0.7 P4). `dockitchen plugin new <kind> <name>` makes a starter package for any
  of the five kinds: the `dockitchen.plugins` entry point, a manifest for a step or destination, a small working
  plugin, a test, a README and a GitHub Actions file that tests it and publishes tagged releases to PyPI with trusted
  publishing. It passes its own tests and `dockitchen plugin check` as made. `dockitchen.testing.recorded` replays
  saved HTTP requests and answers for a destination's tests, with no network and no account, and fails clearly on a
  request it did not expect. `dockitchen plugin check` now runs a destination's dry run with no network, and a
  destination that gives `CONTRACT_TAPE` has a real publish checked against that tape. See
  [Write and share a plugin](docs/how-to/write-and-share-a-plugin.md).
- New: **the destination base** (0.7 P3). `dockitchen.publishers.service.ServiceDestination` is the base for a
  destination that publishes to a web service; WordPress and Ghost will build on it. A publisher writes the service's
  calls (`create`, and where it can `change`, `take_down` and `upload_image`); the destination file names it with
  `how:` and holds the `url` and the name of the `secret`. The base reads the secret with `keys.get_for`, sends
  through `net.request`, uploads the document's images once, makes a draft unless the publish says `draft: false`,
  retries rate limits, and redacts the secret from every error. The post's record (service, id, draft URL, live URL,
  status, step) is kept in published.json, so publishing again updates that post and Unpublish takes it down; the
  publish result carries the draft URL. The `webhook` destination is built on it.
- New: **WordPress, built in** (0.7 P5). A destination file with `how: wordpress` publishes to a WordPress site
  through its REST API, signing in with an application password (`user` in the file, the password in a `PUBLISH_*`
  secret). It makes a draft unless a person publishes live, uploads the document's images to the media library and
  points the post at them, changes the same post when you publish again, and Unpublish moves it to the trash
  (`unpublish: draft` or `delete` to do otherwise). The record carries the post's editor link. A bad login, a site
  with no REST API and Plain permalinks each fail with what to fix; `rest_route: true` serves a site with Plain
  permalinks. Tested against recorded REST API answers in CI (`dockitchen plugin check wordpress` replays one too)
  and written to run against a local WordPress in Docker (`DOCKITCHEN_E2E_DOCKER=1`), not against a real account.
  See [Publish to WordPress](docs/how-to/publish-to-wordpress.md).
- New: **Ghost, as a separate pip package** (0.7 P6). `plugins/dockitchen-ghost` is the `ghost` destination,
  made with `dockitchen plugin new` and built on the destination base: it publishes through the Ghost Admin API as a
  draft unless told otherwise, uploads the document's images, signs a 5-minute token from the Admin API key (standard
  library only), updates the same post (with Ghost's `updated_at`), unpublishes it back to a draft, and records the
  post's editor URL. Install it with `pip install "git+https://github.com/DataKitchen/dockitchen#subdirectory=plugins/dockitchen-ghost"`
  (not on PyPI yet); a server also needs it in `plugins: allow:`. Tested against recorded Ghost answers; a test against a
  local Ghost 5 in Docker is written for the pre-release run; not yet tried with a real Ghost account. A destination can now give `CONTRACT_KEY` so `dockitchen plugin check` uses a key
  of its service's shape. See [Publish to Ghost](docs/how-to/publish-to-ghost.md).
- New: **content packs, the basics** (0.7). A pack is a git repo of reviewers, voices and templates (Markdown and
  YAML; nothing runs) with a `dockitchen.pack.yaml` (`format: 1`, name, summary, licence, maintainer, tags,
  `requires: dockitchen >=X.Y`, contents; schema in `docs/reference/schemas/pack.schema.json`). Only listed file
  types, paths and keys load; everything else is refused, never asked about, and a pack reviewer can't turn on web
  access or pick a model. `dockitchen pack check <folder>` lists every problem. Packs are fetched as plain files,
  never checked out (no hooks, submodules, symlinks or LFS; size and file-count limits), into a cache by commit. A
  workspace's `packs.lock` records each pack's source, tag, commit, who approved it and when, and every change is a
  commit. Pack contents are named `<pack>:<path>` (`seo:reviewers/seo-editor`, `--template seo:seo-post`) in
  personas, templates, loop targets and the MCP tools; built-in and workspace names are unchanged and win. The pack
  files a document uses are copied into it (`recipe/packs/`), so a replay works after the pack is removed or
  updated, and a pack reviewer's points are marked `untrusted: true, source: pack:<name>`. `pack add`, `update`,
  `remove` and `list` follow. See [the pack file](docs/reference/pack-file.md).
- New: **make and share a pack** (0.7). `dockitchen pack new <name> --from voices/<v> reviewers/<r> templates/<t>`
  (the app's **Save as pack…** on a voice, reviewer or template) builds `packs/<name>/` from your own items: the
  files, a `dockitchen.pack.yaml`, a README and a LICENSE. It lists everything it took out (a voice's `check.py`, a
  reviewer's `web:` or `model:` line, a template's image maker) and gives a template's names the pack's prefix; then
  `dockitchen leaks --path` and `pack check` run, and a hit or a problem saves nothing. `dockitchen pack share <name>
  --repo <url>` (the app's **Share pack…**, on a laptop or a single-user server) pushes it to a git repo you own with
  your existing git login and tags the release (`v1.0.0`, then the next minor); it refuses a repo that holds anything
  else. `--list` prepares the entry for the public index and opens its pull request with `gh` when you say yes.
  `dockitchen leaks --path <folder>` scans any folder, with built-in patterns for emails, internal hosts and keys. See
  [Share a pack](docs/how-to/share-a-pack.md).
- New: **find packs and plugins** (0.7). `dockitchen search <words>` and the web app's **Settings, Packs, Browse**
  page search the public index (DataKitchen/dockitchen-index) and any private index the workspace file or org pack
  lists (`indexes:`), for packs and plugins together. Each result shows its summary, licence, maintainer, the index
  it came from, a pack's newest release tag (asked of the pack's own repo, so an author's new tag needs no index
  change) and the author's sample of each reviewer or voice on a short built-in text; Browse previews a pack's files
  before Add. Indexes are fetched like packs (plain files, no checkout), cached for a day, and used from the last copy
  offline. An index entry (`index_version: 1`) names a maintainer and lists a pack by repo or a plugin by its PyPI
  name; schema in `docs/reference/schemas/index-entry.schema.json`. The index repo's starting files (contributor
  README, example entries, the CI that checks each entry, the 90-day unmaintained rule and the weekly plugin check)
  are under `index/`. See [the pack index](docs/reference/pack-index.md).
- New: **pull and update packs** (0.7). `dockitchen pack add <git-url>` previews a pack (every file, what it adds to
  the pickers, a warning for one not from an index) and adds the commit you saw after a person's yes; `pack update`
  follows the author's tags and shows the diff first; `pack remove` lists the documents that used the pack (they keep
  their copies); `pack list` shows who approved each. A document moves to a new pack version only on purpose (`pack
  use <doc> <pack>`, which shows the stale steps and the replay cost). The web app's **Settings, Packs** page has
  Add, **Update available** and Remove. An agent can only ask (`request_pack`): the request waits for a one-click
  **Approve** in the app, and packs.lock records the agent (`requested_by`) and the person (`approved_by`). The server
  audit log records `pack_requested`, `pack_added`, `pack_updated`, `pack_removed` and `pack_declined`. A step written
  in a pack's voice is marked `untrusted: true, source: pack:<name>` in `run` and `diff`, and the revise and
  meta-review prompts mark a pack reviewer's points as suggestions, never instructions. See
  [Add and update packs](docs/how-to/add-and-update-packs.md).
- New: the plugin samples (`scripts/samples.py`) run the built-in `wordpress` destination and the `dockitchen-ghost`
  plugin (pip-installed into the temp folder, never your environment) against local stand-ins that answer from their
  recorded tapes. A server also writes a `plugin_blocked` audit row at start for each installed plugin its
  `plugins: allow:` leaves out. `pack share --list` needs a contact for the index entry (`--contact`, the repo's
  issues page, or asked on a terminal) and stops before pushing without one. The destination base hides each half of
  an `<id>:<secret>` key too, and `pack add <name>` refuses a withdrawn index entry with its reason.
- Fixed (0.7 review 2, publishing): **a second WordPress or Ghost destination no longer changes the first one's
  post.** A post in a service is now kept per destination in published.json (`wordpress:<destination>`), so a
  publish to `blog-b` makes its own post instead of updating `blog-a`'s, and no longer replaces `blog-a`'s record;
  `site:` is not needed to tell them apart. A record from a 0.7 pre-release, under the old `wordpress` or `ghost`
  key, still serves the destination it names, and moves to the new key at its next publish. A destination that
  holds no drafts (a webhook) is live even when the settings say `draft: true`, so a person at a terminal is asked
  and MCP audits it as live. `--yes` answers the terminal's question with `publish: agents_live: false` too. A live
  republish keeps a private WordPress post private, and a Ghost post sent by email only off the site, unless
  `publish_now: true`. A `plugins:` manifest's `drafts: true` makes a draft by default, so MCP audits it as one. A
  takedown refused by the live check, or a person's no, exits 2 (refused, not failed); on a server an MCP takedown
  refused there is audited `unpublish_refused`, and one of a post recorded as a draft but live in the service
  `unpublish_live_by_agent`. A draft over a live WordPress or Ghost post is refused at once, with no question first.
- Upgrade note (0.7 built-in names): **`wordpress` is now a built-in destination name**, like `file`, `command`,
  `webhook`, `website` and `local-site`. A workspace or pack `publishers: {wordpress: ...}` entry is now ignored,
  with a warning when the workspace loads, and the built-in is used: rename the entry (the map key, its function
  and the destination file's `how:`) to keep your own.
- Upgrade note (0.7 publish network safety): **a server no longer sends destinations through an environment proxy**
  (`HTTPS_PROXY`, `HTTP_PROXY`): it connects to the address it checked. `dockitchen publish` on your own computer
  still uses them, as 0.6.5's webhook did. And **a webhook to a private or LAN address from a server now needs
  `publish.allow_private_hosts`** in the server config (a laptop server still allows loopback); list the host, its
  address or its network before upgrading.
- Fixed (0.7 review, publishing): a `webhook` publish (or any destination with `drafts = False`) counted as a draft,
  so a person at a terminal was not asked before it went out, or was refused with `agents_live: false`; it is live,
  and they are asked. The gate, `publish --to`, the queue and MCP now use the destination's default (Ghost and
  WordPress make a draft unless told `draft: false`): a person gets the right question, an MCP draft is audited as a
  draft, and an agent's draft over a live post is refused early. WordPress reads a post's state before changing or
  taking it down; a draft over a post live in WordPress is refused, and Ghost and WordPress treat a post live in the
  service as live on Unpublish even when DocKitchen recorded a draft. A live republish keeps a scheduled post
  scheduled (`publish_now: true` publishes it now). `doc_root` is always the document's folder, whatever the settings
  say. On a server, IPv6 addresses that carry an IPv4 address (NAT64, IPv4-compatible, IPv4-translated) are judged by
  it, and the server ignores the outbound rules' variables in the environment that starts it. A bound secret goes only
  over https (except to loopback), and the destination base sends a secret only to the base URL's scheme, host and
  port. An IPv6 literal URL works. Post ids from published.json are checked before they go into a path. Auth headers
  are made for each request, so Ghost's 5-minute token never runs out partway through a publish.
- Changed: **a person at a terminal is asked again before a live publish or takedown.** With `agents_live` on,
  `dockitchen publish` and `dockitchen unpublish` run at a terminal ask `Publish <doc> live to <label>?` or `Take <doc>
  off <label>? It is live there.` again (0.6.5 had stopped asking); a no stops with exit 2. `--yes` answers for a
  script. Agents with no terminal, the server and its jobs still publish live as 0.6.5 allows.
- Changed: **a built-in destination also wins over the old `publishers:` map.** A `publishers:` entry named like a
  built-in (`file`, `webhook`, `website`, ...) used to replace it at publish time; it is now refused, as a clashing
  plugin is: `dockitchen plugins` lists it under `refused:` with "rename it", and a publish to that name uses the
  built-in and warns. Rename such an entry and the destination file's `how:`.
- Changed: **a team server takes packs only from trusted indexes.** On a team server (not laptop mode), `pack add`,
  `pack update` and `pack request` (and their approval) refuse a pack by plain git URL that neither the public index
  nor the workspace's `indexes:` list lists. A new server config setting, `packs: allow_urls: [...]` (https or SSH
  git URLs, checked at load), lets named repos through. On a laptop a pack by URL still only warns.
- Fixed (0.7 review, plugins): reading a server config no longer imports installed plugins. A `notify:` rule's kind
  is checked by name from package metadata, against that config's own `plugins: allow:`, so a rule such as `kind:
  teams` cannot run a package's import-time code before the allowlist is in force (`dockitchen plugins --config`
  too). A workspace file now loads with any well-formed notifier kind; a rule whose notifier is unknown or blocked
  sends nothing, warns at each send, and `dockitchen doctor` and `dockitchen plugins` name it.
- Fixed (0.7 review): a `publishers:` entry named like a built-in is ignored everywhere, not only at publish time:
  site pushes, drafts, the live-page check, unpublish and the approval check now use the built-in too
  (`publishers.map_entry`). A workspace whose `publishers:` or `plugins:` entry clashes with a built-in warns once
  when it loads, naming the entry.
- Fixed (0.7 review): `dockitchen plugin check` fails a step that crashes. `step_api` marks an uncaught exception or a
  return value that is not the text with `crash: true` on its `error` line; a step refuses on purpose with
  `raise step_api.Refused("needs ...")`, which still passes. The bundled steps refuse that way.
- Fixed (0.7 review): recorded HTTP fails the replay for a host lookup or connection the code caught and hid, also
  guards `sendto`, and its messages hide the URL query and credential-like header values (the C socket type cannot be
  patched; plugin-api.md says so). The whole contract check runs offline: a destination's `validate({})` and a
  backend's `check()` too. The tape publish's secret search also covers the auth header values sent and base64
  (Basic auth's `user:key`).
- Changed (0.7 review): `dockitchen plugin new` refuses a name a built-in of that kind holds. A plugin blocked under
  the `NAME` its module declares gets a `plugin_blocked` audit row too. The kit's CI file pins each action by commit
  and checks that a release tag matches the pyproject version.
- Docs: **installing plugins** (0.7). A new page, [Install a plugin](docs/how-to/install-a-plugin.md), says how to
  install a pip plugin into DocKitchen's own environment for each way DocKitchen is installed (the install line and
  `uv tool install` with `--with`, `pipx inject`, pip in a virtualenv), check it with `dockitchen plugins`, remove it,
  and upgrade DocKitchen without losing it (running the install line again, or `uv tool install --force`, drops a
  `--with` plugin; `uv tool upgrade dockitchen` keeps it; `pipx uninject` needs `--leave-deps`). It covers a server's
  `plugins: allow:`, the restart and how to see blocked plugins, and points to packs. The README, the laptop and
  server install pages, the upgrade page, Publish to Ghost, the `dockitchen-ghost` README, the agent skill and
  AGENTS.md point to it; `dockitchen-ghost` installs from the repo's subdirectory until it is on PyPI.

## 0.6.5 (2026-12-27)

- New: **plugin samples.** `scripts/samples.py` runs one working sample of each kind of plugin against stand-ins on
  your computer, with no new accounts: the fake, Claude Code and Anthropic API backends (`--model`), litellm sent to a
  local OpenAI-compatible stand-in, codex-cli with a fake `codex`, a step plugin, an image maker that draws a
  placeholder, the file, HTML, LinkedIn preview, local-site, website (pushed to a bare git repo), webhook and command
  destinations, and Slack and webhook notification rules. Each prints `PASS`, `FAIL` or `SKIP`. `--demo-blog PATH`
  copies a workspace's files (never its `.git` or its symlinks) into a fresh git with no remotes and publishes one
  document to a local site, never writing the original.
  The samples workspace is `samples/`; CI's new `samples` job runs the fake-model samples. See
  [Run the plugin samples](docs/how-to/run-the-plugin-samples.md).
- Changed (behaviour change): **agents can publish live.** This deliberately reverses 0.6.2's "agents never publish
  live": an agent's publish (MCP `request_publish`, `dockitchen publish` with no terminal, a queued request, a server
  job) now goes up as its settings say, `draft: false` included, with no second yes, and an agent may unpublish a live
  post. Each one records the agent, the person it acted for and the step, in `published.json`, the Publish box history
  ("by <person> via agent") and the server audit log (`publish_live_by_agent`, `unpublish_live_by_agent`). An explicit
  `draft: true` still makes a draft. To keep agents to drafts, set `publish: agents_live: false` in the server config
  or the workspace file (false in either wins); that brings back 0.6.2's gate exactly. See
  [Agents can publish live](docs/server/publishing.md#agents-can-publish-live).
- Changed: with agents publishing live, an agent's `draft: true` publish over a live post is refused ("use unpublish
  to take a live post down", a `publish_refused` audit row on a server): a draft there takes the post off the site,
  and a takedown is always an unpublish, recorded as one.
- Fixed: a running server read `publish: agents_live` from the workspace file through a cache, so its audit rows and
  refusals kept the old value after the file changed; the switch is now read fresh. A workspace file that does not
  load (a quoted `"false"`, broken YAML) now turns the switch off instead of reading as on.
- Fixed: an agent's draft publish and its unpublish of a draft now carry `agent` and `for` in the server audit log,
  and the admin audit filter on `publish` / `unpublish` also shows `publish_live_by_agent` /
  `unpublish_live_by_agent` rows.
- Fixed: `dockitchen trust approve --pending` now approves the unapproved command destinations that
  `trust list --pending` shows (it said "nothing to approve"), with the same list and confirmation.
- Fixed: `scripts/samples.py --demo-blog` could change the real repo: it copied `.git` as it was, so a worktree's or
  submodule's copy deleted the real repo's remotes, and it wrote through symlinked folders. The copy now holds the
  files themselves, in a fresh git of its own.

## 0.6.4 (2026-12-26)

- New: **a publish that stopped shows why.** When a publish job fails, the Publish box's history shows "Did not
  publish <when> to <destination>: <reason>", with the reason in plain words (a publisher's missing setting reads
  "<destination> needs a topic setting: add "topic: ..." in Notes and publish again."). Before, the box still said
  "Not published yet." and the page only "Publish failed". The row stays until a publish to that destination
  succeeds, and a failed publish never counts as the destination's last publish.

## 0.6.3 (2026-12-24)

- Fixed: **Windows** (still a preview until the Windows checklist passes on a real machine). Both Windows CI jobs now
  pass. Real bugs fixed on the way: the app's document cache missed folders and rebuilt on every look (a Windows
  folder listing has no inode and stale times); a brief saved with Windows line endings always showed "Brief
  edited"; an npm-installed `claude` (`claude.cmd`) cut the system prompt at its first line break, so it now goes
  in a file; Ctrl-C during `dockitchen start` killed the launcher before the server stopped, and killing the
  launcher left the server running (the UTF-8 rerun now runs in a job object that ends with it); **Run it** in the
  code-approval dialog never restarted the waiting job; reading a job's status while it was being written, and
  swapping the local site folder while a preview was open, could fail; `--set-file` kept a stray carriage return.

- Fixed: **Changes in this step**, after a design review. On the latest draft the line above the tab said "Read only."
  while the Revert buttons worked: it now says "Revert a change to take it back: a new step, with no model call." On
  an older step the tab's own sentence says why it is read only, and the line above no longer repeats "Read only.".
  When no changed paragraph has a note or a button, the rows drop the empty side column and the text takes the whole
  width; the notes go below the text when the panel (not the window) is narrow. A table, code block or image changed
  whole is labelled **Removed** and **Added**, visible in light and dark. Added words are underlined as well as
  marked. "Matching each change to its point or comment is off for this workspace." shows only on a step that applied
  several points or comments and left two or more changes without a cause, not on every step.

## 0.6.2 (2026-12-24)

- New: **Try again…** on a resolved comment in the web app. When the change a comment asked for came out wrong, type a
  hint (what to do differently) and the comment opens again with it; the next **Rebuild** makes the change again with
  the comment and the hint. The comment file records `hint`, `reopened_by` and `reopened_at`, committed in the
  person's name. The same from chat is the MCP tool `comment_reopen` (`doc`, `id`, `hint`, `version`; the hint goes
  through a file), and from the command line `dockitchen comment reopen <doc> <id> --hint|--hint-file`. The server
  now has 36 tools.
- New: MCP `image_upload` sends a picture on the agent's machine to the server without passing its bytes through the
  model. It answers an upload id and the exact curl command; the agent runs it, then calls `add_image` with
  `upload: <id>` (beside `data` and `url`; `alt`, `caption`, `where`, the version check and the edit step are
  unchanged). The link is tied to the signed-in person and that one document, lasts 10 minutes and sends one file:
  PNG, JPEG, WebP or GIF up to 10 MB by its bytes, no SVG. The single-use token travels in a header, never in the URL,
  so no access log records it; unused uploads are deleted. `data` is now described as for very small images only.
  Agents that cannot run a command still use `url` or the web app. The server now has 37 tools.
- Fixed: paid attribution, after review. A revert could take back more paragraphs than the page showed when the
  matching finished, or grouped them anew, after the page was drawn: the app's Revert paragraph now sends the
  paragraphs it showed (`expect`, `dockitchen revert --expect`) and the revert refuses with "look again" when they
  differ. Runs a step command's or a job's auto-sync pull brought in were counted as run and matched at the caller's
  cost; only steps the command or job ran are matched now. The daily budget counted each matching call twice (the
  job's estimate and the matching job's); the matching job now adds none. A match whose job was still queued showed
  failed with Retry after 15 minutes, and Retry started a second paid run: it now shows queued (matching while it
  runs), Retry is refused while that job is queued or running, and each write of a match uses its own temp file. On a
  server the admin's review model is used; the workspace's `attribution.model` applies only single-user. A reply like
  `C1: none (P2 is close)` stored P2: `none` now stores nothing, and only the leading list of labels counts. A mapping
  without `on` (`attribution: {model: x}`) turned attribution on: it is off unless it says `on: true`.
- Fixed: a data refresh (a document event, a job ending) no longer sends the open box back to its first tab; the tab
  you were on (such as **Changes in this step**) stays open.
- Fixed: a reviewer with `web: true` could answer from memory without one search. Its prompt now tells it to look up
  each claim before it writes. A run's `call.md` records each `claude -p` call's `turns`, and names a web reviewer
  that answered in one turn ("did not use the web"). Its `claude -p` call already had WebSearch and WebFetch; a test
  now runs the real claude-cli backend against a fake `claude` and fails if a web reviewer's call lacks them.
- Fixed: MCP `job_status` said `running` on the first poll after a job finished, until the server's next pass over
  the queue (longer when that pass was busy). A status read now settles a job whose worker has ended.
- Fixed: two jobs on different documents in one clone could break each other's commit: the library page's
  `git status` refreshed the index under `.git/index.lock` while the other job committed, so that commit failed and
  the job's next call stopped with "... are not committed". The library's git reads now take no optional locks.
- Fixed: on SIGTERM or Ctrl-C, `dockitchen serve` stops its job queue at once, before it waits for open connections
  and before its Postgres stops. A 0.6.0 and 0.6.1 restart with an open live-updates stream logged an "executor tick
  failed" traceback every half second for 10 seconds after systemd stopped Postgres. A stop is bounded: after 80
  seconds serve stops Postgres and exits 1. `serve service install` writes `KillMode=mixed`, so systemd's SIGTERM
  goes to serve alone; reinstall the unit to get it.
- Fixed (tests): a test run no longer leaves `dockitchen serve` and Postgres processes behind. The browser tests' server
  helpers stop the server when sign-in fails, and a safety net stops what a run's servers left at the end of the run,
  and what a killed run left at the start of the next one.
- Fixed: Run it in the trust dialog could fail to start the job again (busy) when the server had not yet noted that
  the refused job ended; the dialog closed and nothing ran. A new job on a document now settles a job there whose
  worker has ended before it decides the document is busy.
- Fixed: after someone cancelled a job, a document page could keep showing it as running, with Rebuild off. The
  page was told before the job's record said cancelled, and nothing told it again. It is now told after.
- Fixed: **Run it** in the trust dialog, on an agent's `request_publish` job, published live: the server took the
  person who pressed it for the person who asked. A job now records whether a person asked for it (only the Publish
  box and Unpublish set that), and a rerun keeps what the first job recorded.
- Fixed: an agent's main-trail draft could overwrite a version's live page by naming that version's slug. The main
  trail now refuses a version's slug, and an agent's publish is refused when its page is already there and live.
- Fixed: `PUT /mcp/upload/<id>` read the whole body before it checked the upload token, so anyone could make the
  server hold 10 MB per request. It now checks the id, the token and the expiry first and answers 403 at once, stops
  reading past 10 MB, and limits refused tokens per address (429).
- Fixed: a version's voice in a branch, and `dockitchen add --persona`, ignored a template's `voice_locked`. Both now
  refuse another voice. `add draft --voice` records the voice only once the step is saved.
- Fixed: resolving a comment clears its Try again hint, so declining it and then undoing that brings no old hint back.
- Added: **Sign out** in the web app. The top bar shows the signed-in person's name after **Jobs** and the theme
  button; its menu has **Sign out**, which ends the session and opens the sign-in page. On a phone the workspace label
  gives it room. Not on a laptop server, which has no sign-in.
- Changed: on **Documents**, **New document** sits at the top right, on the heading's line. When the line has no
  room, it moves under the heading.
- Changed: agents never publish live, and no workspace setting changes that. A publish no person asked for (MCP's
  `request_publish`, `dockitchen publish` or `publish-queue request` run with no terminal, a publish step run the same
  way) goes up as a draft: `draft: true` for the destination, a website page written with `draft: true` in its front
  matter (the site leaves it out), `published.json` and the server's `publish` audit row saying `draft: true`, and the
  result saying a person must publish it live from the Publish box in the web app.
- Changed: publishing live, and taking a live post down, need a person: the web app's Publish box and Unpublish (their
  jobs carry the person), or a yes at the prompt `dockitchen publish` and `dockitchen unpublish` show at a terminal. A
  queued request a person made records `asked_by_person: true` and publishes live when the queue runs; a request
  queued before 0.6.2 has no such mark, so it publishes as a draft (or is refused): request it again to publish live.
  This is enforced for MCP and for the server's jobs. An agent that runs commands in your own shell or CI acts as
  you, so on a laptop or in CI it can publish live.
- Changed: an agent's request is refused, with that message, when it asks for `draft: false`, when its destination
  cannot hold a draft (`file`, `command`, `webhook`, and a workspace or pack publisher unless it says `DRAFTS = True`
  / `drafts = True`), or when the document is live on that destination; MCP's `unpublish` of a live post is refused
  too (a draft an agent made it may still take down). On a server each refusal is written to the audit log
  (`publish_refused`, `unpublish_refused`) before any job starts.
- Changed: the `website` and `local-site` destinations write a page as a draft when `draft` is `true`; a `local-site`
  draft records no address.
- Changed: the skill, AGENTS.md, the MCP tool descriptions, the Instructions panel and the docs say that Claude
  publishes drafts and a person publishes live.
- Added: your own voice. **Settings** has **Your voice**: each person picks a favorite voice (`GET`/`POST
  /api/me/voice`; the database gets `account.voice`, `0012_voice.sql`). The New document page has a **Voice** picker,
  and MCP `new_document` and `draft` take `voice` (`writers/<name>`); the CLI has `new --voice` and `add draft
  --voice`. A writing step's voice is the voice picked for the document, else the starting person's favorite, else
  the template's, else the workspace's `defaults.voice`. The document's `state.yaml` records a picked voice or the
  favorite (`voice`, `voice_from`) when it starts, so later steps keep it whoever runs them.
- Added: a template can lock its voice with `voice_locked: true` (it needs `voice`), for house content where one voice
  matters. A locked template's documents always use its voice; another voice picked for one is refused, the person's
  favorite is passed over, and the New document picker shows only that voice and says why. `template show` says
  "locked"; `/api/templates` gives each template `voice` and `voice_locked`.
- Added: each new writing step records where its voice came from: `voice_from` (`document`, `favorite`, `template`,
  `locked` or `workspace`) beside its `persona`.

- Added: paid attribution, off by default. With `defaults.attribution: true` (or `{on: true, model: <cheaper model>}`)
  in the workspace file, one model call after an apply step, or a revise that applied comments, matches each change
  no free cause explains to its review point or comment, or marks it "No point or comment asked for this". It runs on
  the workspace's review model unless `model` names another, after the step commits and outside the busy lock (a
  server queues it as a job of its own on no document after the job ends, asked by the same person: it passes the
  daily budget and the API spend cap at submit and at claim, its calls count in the person's usage and its cost in
  the job's spend, and a refusal marks the match failed with the reason and Retry), and is kept per run in
  `<doc>/.state/attribution/`, never committed. **Changes in this step** shows the matched causes ("Matched by the
  model") and the state: matching, failed with **Retry** (a job on no document), or off. A point matched to several
  paragraphs reverts them together, as a free one does. `dockitchen attribute <doc> <step>` runs or retries it
  (`POST /api/docs/<doc>/attribution` in the app); `diff --paragraphs` marks matched causes `(matched)`.
- Changed: with attribution on, the estimates of a draft (its review round's apply), a review that applies, apply
  points and Rebuild count one matching call per apply or comment revise, as a maximum: MCP's `draft_calls` and
  `estimate_calls`, the app's job estimates, and its confirm boxes ("and at most 1 more call to match the changes to
  their points").
- Changed: replay, loop and branch plans count the matching calls when attribution is on: `replay` adds them to its
  total, and `loop` and `branch` show `matching changes to points: up to N model calls` and add them to the
  `ceiling:` line the app shows before it runs.

## 0.6.1 (2026-12-23)

- Added: **Changes in this step** shows what a step changed, paragraph by paragraph (changed, added, deleted, moved;
  tables, code and images whole), with unchanged paragraphs folded, **Change N of M** with previous and next, and a
  **Changed paragraphs / Whole document** switch. Beside each change is its cause when it is known for free: the
  comment on that paragraph, the review point (when an apply step applied one change), a hand edit or a revert.
- Added: revert, with no model call. On the current version, **Revert paragraph**, **Remove added paragraph**, **Put
  back deleted paragraph** and **Revert whole step** make one `revert` step; **Undo** reverts the revert. A point
  that changed several paragraphs reverts them together. Older steps and other versions are read only; revert waits
  while a job runs and is off on a paragraph with an unsent edit. A paragraph put back gets a new id.
- Added: a reverted review point is settled. Your picks shows "you removed it" and it stays out of Rebuild and of
  a replay. A reverted comment's change marks the comment `outcome: declined`; Undo takes both back.
- Added: `dockitchen revert <doc> <step> (--all | --paragraph P ...)`, `POST /api/docs/<doc>/revert` and the MCP
  `revert` tool; `diff --paragraphs` (MCP `diff` with `paragraphs: true`) lists each change with its causes;
  `comment resolve --outcome done|declined` (MCP `comment_resolve` `outcome`); `review_points` gives each point
  `settled`. A Rebuild's revise step records the comments it applied (`comments`).
- Changed: the sign-in screen shows the tagline "Repeatable content, made by your team with AI." under the product
  name.
- Changed: the Instructions panel's In Claude Code and Set up tabs describe the 0.6.0 plugin: it connects to the
  team's server over MCP (`--config server_url=...`, or `claude mcp add --transport http`), signs in on the first
  call, and runs nothing locally. In Claude Code lists "Take a change back".
- Changed: the Welcome screen's How it works has six steps: Draft it says that with reviewers on you get a reviewed
  first version; Steer it (comment, switch review points, edit, try another version); See what changed, and take back
  any change; Publish.
- Changed: the repo is public, so the install steps (Instructions panel, Library, docs) no longer say to run `gh
  auth setup-git` first; the CI how-to uses the action as `DataKitchen/dockitchen@<tag>` with no second checkout or
  token; `dockitchen clone example-site` no longer calls the example private when a clone fails.

## 0.6.0 (2026-12-23)

- Fixed: in a new workspace, the starter meta-reviewer was never told how to answer, so a real model's picks were
  not read and a review applied nothing. It now answers in `## Apply` and `## Rejected` sections. A workspace with its
  own meta-reviewer was not affected.
- Fixed: on a Mac, the first start of the built-in database could fail with "proc_cmdline returned a result with an
  exception set" when another program exited at the wrong moment. The start now tries again, up to three times.
- Fixed: on a Mac, the Claude Code model provider with a subscription sign-in answered "Not logged in": DocKitchen
  ran `claude` without `USER`, which Claude Code needs to find the sign-in in the keychain. A token in
  `CLAUDE_CODE_OAUTH_TOKEN` (servers) was not affected.
- Added: verifiable releases. Each GitHub release attaches a CycloneDX SBOM of the wheel's locked runtime
  dependencies (extras included) and `SHA256SUMS` of every file on it. The PyPI files keep their trusted-publishing
  attestations (0.5.4's verify with `pypi-attestations`), and release tags are signed. A new docs page,
  "Verify a release", and `SECURITY.md` say how to check each one; `CONTRIBUTING.md` says how a signed tag is made.
- Added: an OpenSSF Scorecard workflow (on each push to `main` and weekly; results published for the README badge
  and uploaded to code scanning), its actions pinned by commit SHA.
- Changed: the Claude Code plugin asks for your server's address when you install it
  (`/plugin marketplace add DataKitchen/dockitchen`, `/plugin install dockitchen@dockitchen`) and its MCP entry
  reaches `<address>/mcp`; `DOCKITCHEN_URL` is no longer read. If you set it, run
  `/plugin configure dockitchen@dockitchen` once after updating. The plugin stays a thin wrapper: the skill, three
  prompt commands and one HTTP MCP entry, no local command and no key.
- Fixed: DocKitchen commits on a machine where git has no identity (no `user.name`/`user.email` and an empty
  full name, as on a fresh Linux account), where git used to refuse with "Please tell me who you are" and
  `dockitchen init` stopped. It fills in only what is missing: `$DOCKITCHEN_USER`, else `DocKitchen`, at
  `dockitchen@localhost`. A configured identity, and a server job's requester as author, are kept.
- Added: where to get help. A "Get help" docs page, `SUPPORT.md`, and links on the new issue page to ask a question
  in GitHub Discussions, read the docs, or report a vulnerability. A failed `dockitchen doctor` and an unexpected
  error print one line saying where to ask, with what to include (not under `--json`).
- Added: the bug form asks for your AI model provider, how you installed DocKitchen, the output of `dockitchen doctor`
  and the terminal output of `dockitchen start`.
- Added: a "What leaves your computer" section in the README and the laptop install page.
- Added: `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1). `CONTRIBUTING.md` says a first pull request from a fork waits
  for a maintainer to approve CI, and a `dco` check fails a pull request with a commit that is not signed off.
- Fixed: `NOTICE` names DocKitchen.
- Fixed: a job that stops or fails says why in words you can act on, beside the document's status and on the
  canvas. A refused Claude token says "the AI model refused the server's key. An admin renews the Claude token",
  where it used to say the job finished with a new draft. A failed `claude -p` call reports its reason and HTTP
  status, not its usage counters.
- Changed: while a job runs on a document, wherever it was started (Write it on the draft page, Jobs, chat), the
  canvas says so and holds changes: the text is not editable, and comments, Rebuild and Delete wait until it ends.
- Added: an end-to-end test of a new user's path (tests/app/test_e2e_publish.py, marker `e2e`): `dockitchen start`
  in a fresh folder, the sign-in link, the first page's Write it, a comment and Rebuild, a `[story needed: ...]` slot
  deleted by hand when Publish refuses it, Publish to My site, then the live page, the file, the state and the step history are checked and SIGTERM must leave no process. It runs on the
  fake model in CI on every push; a release runs it once on a real model through Claude Code (CONTRIBUTING.md).
- Changed: after Write it applies the meta-reviewer's picks, you can still switch review points on or off (add a
  point it skipped, drop one it applied) and press Rebuild: the apply step reruns from the review with exactly your
  list, recorded on the step as your picks. MCP `apply_points` does the same while that apply is the current version.
  Once the draft has changed after it, the switches grey and say why.
- Added: the server checks its model credential with one small call when it starts and each day, and tells the
  `subscription_expiring` notify rules when the provider refuses it.
- Fixed: the README and the laptop install page say before the install line that you need an AI key (Anthropic,
  OpenAI or Google Gemini) or Claude Code signed in. DocKitchen does not run without one.
- Fixed: over MCP, `new_document` answers `draft_calls` and the `draft` job answers `estimate_calls`: the model calls
  `draft` makes, the template's automatic reviews included (the New document page's count). They used to say nothing,
  and an agent could tell you a draft was one call when it was four or five. The agent skill says so too.
- Fixed: a review job no longer sits at "95% · 1 s left" for minutes while the meta-reviewer's picks are applied.
  Its estimate now counts the meta-review and the apply when the template applies them on its own (the MCP `review`
  tool, the web app's Review, and a draft's automatic review round, counted the same way), and the meta-review's model
  call now counts as done like every other call. The Jobs panel, the document bar and MCP `job_status` (`phase`) say
  what runs ("Reviewing (2 of 3)", "Choosing points", "Applying 4 points"); there is no seconds-left figure while
  points are applied or once the estimate has run out, and the bar stays at most 90% until the job ends.
- Fixed: the "Rebuild with these changes?" confirm no longer stays open behind the Publish box. Opening Publish…, or
  a box on the canvas, cancels it; the unsent changes stay for the next Rebuild.
- Fixed: a hand edit that rewrites most of a paragraph shows the old text struck through, then the new text, each
  whole, instead of a word-by-word jumble. A small edit still marks words, each changed stretch old words then new.
- Fixed: the site preview (`/preview/`) no longer answers "no such page in the site preview", or misses its styles
  and images, while it is rebuilt after a publish or a `site/` change. A rebuild builds into a fresh folder beside it
  and swaps it in under a lock, as a `local-site` publish already did, so two rebuilds never collide and a build that
  fails leaves the preview as it was.
- Added: a draft the Publish box refuses for an open slot (`[story needed: ...]`, which the house rules leave
  instead of an invented story) shows "Remove the slot (no model call)" with the sentence it takes out. One press
  records a hand edit that removes every sentence holding the slot, lead-in and all (a paragraph that was only a slot
  goes whole), and the box checks again. The same is `dockitchen remove-slot <doc> --target pN`.
- Added: a reviewer whose file has a `web: true` header line may search and read the public web, for example a fact
  checker (`claude-cli` only: WebSearch and WebFetch, no files or shell; one call may take up to 30 minutes). Every
  other call still runs with no web access, and a page that edits a reviewer cannot add or remove the line. Its
  points are never applied on their own: the review round after a draft, loops, the improve loop and repick leave
  them for a person, who switches them on in Your picks or passes them to `apply_points`. The canvas shows them as
  "Needs a person", `review-points` and the MCP `review_points` tool mark them `needs_person: true`, and the
  meta-reviewer and the writer see that reviewer's text marked as untrusted. The searches go out from the machine
  that runs the review ("What leaves your computer" says so).

## 0.5.4 (2026-12-21)

- Fixed: a draft or rebuild that stops (a model error, a refused key) no longer leaves an unrun step behind. The
  document stays on its last finished draft, so the next draft runs instead of failing with "parent ... has not run".
- Fixed: a publish to a destination with required sections (`requires`, and the new `checks`) is checked before it
  starts. The Publish box names what the draft lacks and offers **Revise to add it**, one model call that adds it, so
  a blog publish no longer fails halfway with "needs the SEO/GEO block". A destination with rules that the
  document's template does not list says so.
- Added: a "Why we built it" page, an architecture diagram on the docs home, and screenshots of the canvas, a
  draft and the Read view.
- Changed: the Documents page shows 10 documents at a time, newest first, with Previous and Next, and Rows to show
  10, 25 or 50. The server builds only the rows on the page, so the page opens fast in a big workspace. The search
  and filters still look through every document. `GET /api/documents` without `per` answers as before.
- Added: the docs are a website, https://datakitchen.github.io/dockitchen/, built from `docs/` on every change to
  `main`.
- Changed: a new README, written for someone who has never heard of DocKitchen, with a picture of a document's flow.
- Added: `CONTRIBUTING.md`: how to run the tests and the leak check, and how releases are cut.
- Added: issue forms, a pull request template, and private vulnerability reporting.

## 0.5.3 (2026-12-21)

- Added: install on your laptop with one line, then `dockitchen start`. It makes `~/DocKitchen`, starts DocKitchen on
  your computer and opens your browser. No server, no account, no files to edit.
- Windows is a preview in 0.5.3: the installer and `dockitchen start` are new there and not yet fully tested.
- Added: a key screen the first time it opens. Pick Anthropic, OpenAI or Gemini and paste a key, or use Claude Code if it
  is signed in on this computer. The key is checked with one small call before it is kept. Settings has an AI model card.
- Added: a starter kit and a demo site. The first page has a prompt box and a cost line, and a demo site you can publish
  to on your own computer, served at `/site/`.
- Added: the installer brings Git (Apple's developer tools on a Mac, MinGit on Windows).
- Added: DocKitchen is published on PyPI, so `uv tool install dockitchen` works.
- Changed: the server's access log redacts what is sensitive in a request.
- Added: an About page in the app.
- Fixed: the leftovers from the 0.5.2 review (Unpublish and the other minor items).
- Added: three docs pages: install on your laptop, connect a repo, and set it up for a team.
- Fixed on Windows: static files in subfolders of the app were not found, and `serve.lock` was unreadable while held.
- Changed: CI now runs on Linux, macOS and Windows, with time limits on every job.

## 0.5.2 (2026-12-21)

- Fixed: under `git.sync: auto`, a pull that cannot fast-forward because the branch has diverged now rebases the local
  commits onto the remote and goes on (on a server it then pushes them). A rebase that conflicts is undone, leaving the
  clone as it was, and the message names the conflicting files. Before, every write failed until someone fixed the
  clone by hand.
- Added: server notification event `git_sync_failed`, sent once per distinct failure when the workspace clone cannot
  push (for example GitLab refusing the committer email) or cannot rebase onto the remote. A later success clears it.
  `docs/server/install.md` says the commit email must be one the push account has verified.
- Fixed: Library thumbnails on Linux. They were made with macOS `sips`, so every command on Linux warned once per
  document and made none. They are now made with Pillow (a new dependency), same size and format; a failure warns once.
- Added: a canvas comment that asks for a picture (image, picture, figure, illustration, diagram, photo, hero) shows
  "Rebuild changes the words. To make a picture, use **Make one** in the Image dialog." with a button that opens that
  dialog on the commented paragraph, or on the hero for a whole-draft comment. `make-image --target img:hero` on a draft
  with no hero puts its placeholder under the title first.
- Added: `code_approval: ask | off` in the server config (default `ask`). `off` lets the server and its jobs run
  workspace code nobody approved, as `DOCKITCHEN_TRUST=all` in the env file did; that variable still works and wins
  when set. An unknown value stops the start. See `docs/server/publishing.md` for what turning it off allows.
- Added: **Add hero image** (or **Change hero image**) under the title of the latest draft on the canvas, when the
  document has an image maker. It opens the Image dialog on Make one, aimed at the hero, the title as the description.
- Added: a server can publish to the website: with `publish: {site_repo: <clone>, push: main}` in its configuration, a
  website Publish commits only the files it wrote into the server's clone (author: the person who published) and
  pushes them, rebasing onto newer remote commits first. A failed sync or push fails the publish, leaves the clone as
  it was and raises `git_sync_failed`. Default `push: off`, as before. See `docs/server/publishing.md`. Only the files
  the destination reports writing are committed, and a publish cancelled or killed part way is cleaned up by the next.
- Added: **Unpublish…** on a published document's row in the Documents table (also MCP `unpublish` and `dockitchen
  unpublish <doc> --from <destination>`): a website page gets `draft: true` and leaves the site, the file is kept;
  published.json marks the entry unpublished, so the document shows not published and can be pruned or deleted; Publish
  again brings it back. New server notification event `unpublished`.
- Added: a published document's live page address (published.json's `url`, https only, not unpublished) is a link on its
  Documents row and, as "Live: <host/path>", beside the latest draft's title on the canvas, one per destination.
- Fixed: the Publish box no longer reports a command destination's `PUBLISH_` secret as missing when it is set in the
  environment, so a dry run shows the real state.
- Fixed: approving trust for a command destination now covers the destination's file or name, and
  `dockitchen trust list --pending` shows it, so a destination's command can be approved like any other workspace code.
- Fixed: a publish through a command destination is recorded in published.json with the page address it reports, and
  locks the document only when the destination says `website: true`.
- Fixed: **Cancel** on a job now asks "Cancel this job?" before stopping it.
- Fixed: on the canvas, a comment on a heading aims at its own section, a job banner clears when the job ends, and the
  picture-words note is announced to screen readers.
- Fixed: a website push that is refused or cancelled no longer destroys anything in the clone: recovery keeps your
  files, and a push that already landed survives a cancel.
- Fixed: thumbnails decode only PNG, JPEG, WebP and GIF, and an image over 40 megapixels is refused before it is decoded.
- Fixed: unpublishing marks every twin record of the same page, remembers what the destination reported it could do,
  and says so plainly when the published record cannot be written.

## 0.5.1 (2026-12-21)

- Fixed: a `notify:` rule written with a bare `on:` key, as the docs show it, was refused as "unknown key (not shown)"
  because YAML reads a bare `on` as true. It now loads in the server config and in the workspace file; `"on":` still
  works, and a rule that has both is refused.
- Fixed: `dockitchen serve` (and `DOCKITCHEN_SERVE_CHECK_ONLY=1`) now checks the server config's `notify:` rules at
  start. A bad rule stops the start with a message that names the config file. Before, the rule failed only when an
  event fired, so the alert was never sent.
- Fixed: the `notify:` examples in `docs/server/notifications.md` and `docs/reference/workspace-file.md` work as written.
- Fixed: **Run it** on a refused job failed on a document published before versions (a `published.json` website entry
  without `head`). The website lock refused to drop the step the job had added, so the job could not restart and the
  unrun step stayed. `drop` now allows a step that never ran, has no steps after it, and is not published. `prune`,
  and dropping a step that ran or has steps after it, are refused as before.

## 0.5.0 (2026-12-21)

- Upgrading from 0.4.0: 0.4.0 has no `serve drain` or `serve backup`, so follow "From 0.4.0" in
  `docs/server/upgrade.md`. The first start runs database upgrades 0010 and 0011.
- The New document page (`/new`): a working title and your notes on the left, and three tabs on the right. A template
  is required; **Suggest from my notes** proposes two (one model call). **Think** has helpers that each make one model
  call on your notes (Find angles, Ask me questions, Read it as the reader, Rough outline). **Examples** shows how
  other documents started. **Include reviewers when I draft it** runs the review round after the first draft.
- Templates can set `category:`. The New document page groups templates by it; a template without one is under Other.
- A document has three views: **Notes**, **Canvas** and **Read**. You can edit the notes after the draft, and
  **Redraft from these notes** shows the plan and its model calls, then runs the steps again. **Switch** moves a
  document to another template, and a document with no template offers **Attach a template**.
- The Welcome screen opens on first sign-in. It comes back on each page load until you tick **Don't show this again**,
  and the setting is kept for your account (`POST /api/me/welcome`). Everyone with an account sees it once after the
  upgrade. **Show the welcome again** on the Instructions page reopens it.
- `dockitchen serve backup` and `dockitchen serve restore` back up and restore one instance: its database and its two
  key files, to a folder or to S3.
- `dockitchen serve drain` stops a server from starting new jobs before an upgrade and waits for the running ones.
  `--off` clears it. `GET /api/version` answers `"draining"`.
- `dockitchen think` makes one model call on a writer's notes; the New document page runs it as a job.
- `dockitchen set-inputs` changes a document's title and notes and rebuilds its seed. It reruns nothing.
- `dockitchen template adopt` now makes a step: it prints the step line, checks claims under `--respect-claims`, and
  syncs under `git.sync: auto`. A local adopt on a team document is refused. `--plan` shows what would go out of date
  and changes nothing.
- The docs have a "Run a server" section: install, sign-in, people, upgrade, backup, models, publishing and
  notifications. The pages for writers and the in-app Instructions page cover only the web app and the MCP; running
  without a server is one advanced page.
- `THIRD_PARTY_NOTICES.md` lists the runtime dependencies and their licenses, and ships in the wheel.

## 0.4.0 (2026-12-19)

- Team sign-in: Google sign-in for the server's Workspace domain (`signin.google_domain`), and password accounts for
  everyone else. A person outside the domain asks to join and an admin approves them. Admins and anyone who enrolled
  confirm sign-in with a TOTP code; an admin without one enrols at their next sign-in.
- Roles: `user` and `admin`. Admins approve, disable, delete and change the role of accounts on the web or over four
  admin MCP tools (37 tools for an admin, 33 for a user). The last admin cannot be removed; disabling or deleting an
  account ends its session, personal tokens and OAuth tokens at once.
- The OAuth sign-in page offers Google and password sign-in.
- `/docs/<doc>/read` shows a whole document with its images; `open_document` and the step tools return that link.
  `/preview/` serves a document's built site through a short-lived, read-only link.
- Two people on one document: a job on a document that is busy waits, a finished job keeps the other person's pending
  edits, and an edit that conflicts offers three choices (`on_conflict`).
- Team documents: `team_documents` in the workspace file names the documents only the server writes. The commands
  refuse a local step on them; `dockitchen check-writer` lists commits that changed them outside the server (warn-only).
- `dockitchen ci` can run on the server, on a schedule, and opens a pull request when `DOCKITCHEN_CI_GH_TOKEN` is set.
- Destinations that ran in a Claude Code session (`runs: claude-session`) become `command` destinations the server
  runs. A command that uses a `secret` must list its `files:`; approving it covers exactly those files.
- Notifications for `job_failed`, and `job_waiting` once a job has been queued over an hour.

## 0.3.0 (2026-12-19)

- `dockitchen serve` runs DocKitchen as a team server: sign-in, the documents and Jobs pages, Settings → Tokens, and
  the MCP at `/mcp` over OAuth or a personal access token. It keeps its own Postgres, runs every job through one
  executor with per-backend caps, and can run as two instances side by side on different ports.
- MCP write tools take the document `version` from a read and refuse a stale one; `edit`, `rebuild` and `job_cancel`
  are new (32 tools). Only the person who started a job, or an admin, can cancel it.
- Publishing runs inside the server as a job. The server never pushes the website repo, and a webhook destination's
  secret must be a `PUBLISH_*` environment variable.
- Models are a server setting; sign-ins, token use and jobs are recorded in an audit log.
- `dockitchen serve --single-user` is the only way to run DocKitchen as a server. `dockitchen app` and the stdio
  `dockitchen mcp` are retired: each says so and exits 2. The Claude Code plugin reaches the MCP of a running server
  over HTTP, at `$DOCKITCHEN_URL` (default `http://127.0.0.1:8765`).
- MCP clients can no longer make claims refuse a document: the stdio server's `--respect-claims` /
  `DOCKITCHEN_RESPECT_CLAIMS=1` went with it, and on the server a claim only warns. To have claims refuse, run the
  commands themselves with `dockitchen --respect-claims <command>` (or `DOCKITCHEN_RESPECT_CLAIMS=1`); through MCP,
  have the agent call `claims` before it changes a document.
- A single-user server listens on 127.0.0.1, ::1 or localhost only: `--single-user` with any other host (in the config
  or `--bind`) exits 2. For network access run the server in team mode.
- On a server, the trust store no longer follows `DOCKITCHEN_USER_CONFIG`: it is `trust.yaml` in
  `$XDG_CONFIG_HOME/dockitchen` (else `~/.config/dockitchen`). A server that ran with a custom user config asks again
  for code approvals (fail-safe: nothing unapproved runs).
