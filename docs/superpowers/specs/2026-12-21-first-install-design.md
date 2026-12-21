# First install for a writer on their own laptop

Status: design, 2026-12-21. Decided with the product owner in conversation; calls marked *(builder's call)* or
*(my call)* were not discussed and may be revisited.

## Intent

A writer who has never seen DocKitchen should go from nothing to a published page in a few minutes:

1. install,
2. paste an AI key,
3. type what they want on the first page,
4. press Publish,
5. see the page.

Easy, fast and simple are the whole point. Today's first run asks for a cloned repo, an edited `config.yaml`, a model
credential in an env file and a Git host, which is exactly what this removes.

The person is **a writer trying it alone on their own laptop**. A team install (a server, logins, a shared Git repo)
is the same software and is covered by a docs page built on this, not by this design.

## Goals

- One line in a terminal installs everything a writer needs on macOS and Windows (Linux works too, untested by
  writers).
- One command (`dockitchen start`) opens the browser on the first-run screen. No config file to edit, no login.
- The first-run screen asks for one thing: an AI key. **Anthropic, OpenAI and Gemini keys in this version** (product
  owner, 2026-12-21). The key is checked with one cheap call before it is accepted.
- After the key, the writer lands on a prompt box on a demo template, with a demo voice and demo settings already in
  place. A first draft runs from that prompt.
- **Publish goes to a demo website served by DocKitchen on the laptop** (product owner: "a page on their own laptop")
  and opens the published page in a new tab, e.g. `http://127.0.0.1:<port>/site/<slug>/`.
- Everything after that is the normal app: review, comments, images, history.

## Non-goals

- A public link. The demo site is visible only on the writer's laptop.
- A team server, logins or sign-in for this path (single user, loopback only, as `single_user: true` is today).
- A double-click desktop app (signed .dmg / Windows installer). That was approach B; it may follow if writers stall at
  the terminal step, and it reuses everything built here.
- Docker.
- Connecting GitHub or GitLab during first run. That is a later, optional step ("Connect a repo" in Settings), and
  history is kept locally until then.

## Anti-goals (a failure even if it technically works)

- Any step that asks the writer to edit a file, choose a folder structure, or understand Git, a template schema or a
  workspace.
- The key written into a file inside the workspace, a log, the browser's storage or anything that could be committed
  or shared.
- A first draft that silently costs more than a few cents, or runs before the writer pressed a button.
- More than one prompt or dialog from the operating system (a password prompt, a "install developer tools" prompt).
- Demo content that names DataKitchen or any real company (the repo is public; the example product is the made-up
  "Larder" from example-site, or a neutral demo theme).

## Constraints

- Python 3.11 floor; installs with `uv`, which brings its own Python, so the writer needs no Python.
- The server's single-user mode binds loopback only (`server/config.py`, SECURITY.md `server-local-only`); keep that.
- Embedded PostgreSQL (`server/pg.py`, pixeltable-pgserver) stays; it already runs on macOS, Windows and Linux.
- Git is still the history store (the standard format). In 0.5.3 a real `git` program is required, and the
  installer provides it rather than asking the writer to find it (see Git).
- Model backends already exist on the server (Anthropic API, Claude token, codex/OpenAI, litellm/Gemini); this design
  reuses them and adds no new backend kind.
- Public repo rules: no company names in code, tests, demo content or docs.

## Approaches considered

- **A. One-line install plus one command (chosen).** `curl -LsSf <url>/install.sh | sh` (a PowerShell line on
  Windows) installs `uv`, then `uv tool install dockitchen`; `dockitchen start` does the rest. About 3 to 4 days.
  Trade-off: the writer pastes one line into a terminal.
- **B. Signed desktop app.** Easiest for a writer (double-click, no terminal), about two weeks (signing,
  notarization, embedded database, auto-update). Deferred; it would wrap A's pieces unchanged.
- **C. Docker.** Ruled out: Docker Desktop is a large install plus an account, which fails "easy, fast, simple".

## Design

### 1. Install

- `install.sh` (macOS, Linux) and `install.ps1` (Windows), served from the repo's releases (or a docs page) and
  pinned to a release tag. Each: install `uv` if missing (its official installer), `uv tool install
  dockitchen==<version>`, then print one line: `Now run: dockitchen
  start`. Before that, each makes sure a real Git is there (see Git): Apple's developer tools on a Mac, a pinned
  portable MinGit on Windows, the system's git on Linux. *(my call: print rather than auto-start, so the install line stays safe to re-run.)*
- Re-running the installer upgrades in place.

### 2. `dockitchen start`

A new command, the laptop front door:

- First run: creates a personal home folder (e.g. `~/DocKitchen/`, *builder's call* on the exact name and the
  Windows equivalent) holding a workspace made from the bundled starter kit (section 4), a git repository initialised
  locally with one first commit, the server's state folder, and a generated server config with `single_user: true`,
  loopback host, a free port, `code_approval: ask`, and the demo site publish target. No questions asked.
- Every run: starts `dockitchen serve` on that config in the background of the terminal (Ctrl-C stops it), waits until
  it answers, and opens the default browser on it. If it is already running, it only opens the browser.
- Prints the address, so it works where no browser can be opened.

### 3. First-run screen: the AI key

- Shown by the web app until a model credential exists, before anything else.
- A provider choice (Anthropic, OpenAI, Gemini), a key box and a Save button.
- **Beside each provider, links to that provider's own website** (product owner, 2026-12-21): the page where a key is
  created, and the provider's own help page on creating one, plus one plain sentence ("Sign in, create a key, copy
  it, paste it here"). Today these are Anthropic's Console API keys page, OpenAI's platform API keys page and Google
  AI Studio's API key page; the builder confirms each URL at build time, and a test checks they are https on the
  provider's own domain. Links open in a new tab.
- Save makes one cheap check call to that provider; a bad key shows the provider's reason in plain words and saves
  nothing.
- **Claude Code as a fourth choice** (product owner, 2026-12-21). When a `claude` program is on the PATH and at
  least the version the existing `claude-cli` backend requires, the screen also offers "Use Claude Code (your Claude
  subscription)", with no key to paste. Choosing it runs one cheap `claude -p` call as the check; if Claude Code is
  not signed in, the screen says to run `claude` once and sign in, then try again. It uses the existing `claude-cli`
  backend unchanged (no tools, empty working folder) and spends the writer's Claude plan, not API credit; the screen
  says so in one line. The dollar cost line shows calls only for this backend. When `claude` is not installed the
  choice is not shown.
- The key is stored in the instance's secrets file (outside the workspace, mode 0600; on Windows the user profile's
  ACL), read into the server's environment on start, and never written to the workspace, a log, a job record or the
  browser. *(builder's call: OS keychain instead, if it can be done on all three platforms without a prompt.)*
- The provider sets the model backend and a sensible default model per provider (the same table the server's model
  docs use); the writer can change both later in Settings.

### 4. Starter kit (demo templates, settings, site)

Bundled in the package, copied into the new workspace by `start`:

- **One demo template on the first page**: "A short post" (inputs: what it is about, one or two sentences of notes).
  Plus the two example-site templates (answer page, release notes) available from New.
- **A demo writing voice** and one or two demo reviewers, so a review round works.
- **Demo settings**: default model per provider, a low monthly spend cap, auto-review on with the small panel so the
  first draft's cost stays low and is shown before it runs.
- **A demo site**: a tiny static site (adapted from example-site's `site/` layout) with a home page that lists
  published posts. Neutral design, light and dark.
- No company names; the example product, if any, is the made-up one.

### 5. The first page

- After the key, the writer lands on the New page with the demo template chosen and one big prompt box ("What do you
  want to write about?"), the cost line ("about N model calls, roughly $X") and a Write it button.
- The draft runs as a normal job; the writer watches it on the canvas as today.

### 6. Publish to the local demo site

- A new bundled destination kind, `local-site`: writes the post into the workspace's demo site folder, rebuilds the
  site's static HTML (pure Python, no Node), records the publish with its URL like any other publish (0.5.2's
  published.json url), and the app opens that URL in a new tab.
- The server serves the built site read-only at `/site/` on the same port, loopback only.
- Unpublish (0.5.2) hides the post from the demo site the same way.
- The URL shows on the document's row and beside the title (0.5.2).

### 7. Later steps (shown once the first page is published, not before)

A short "Next" card: invite a reviewer, connect a GitHub or GitLab repo, publish to your real site. Each links to a
docs page. Not part of first run.

## What success looks like

A writer with a laptop and an AI key, following only the install page, has a published page open in their browser
in under 5 minutes, having typed one terminal line, one command, a key and a prompt, and pressed Publish.

Caveat for 0.5.3: on a Mac with no Apple developer tools, the installer first installs them (the one OS prompt),
which adds about 5 to 15 minutes. Every other case keeps the five-minute goal.

## Left to the builder

The exact home folder names, the port choice, the demo template's wording, the demo site's look, the per-provider
default models and check calls, how the installer detects an existing install, and test layout. Tests must cover
the first-run path end to end with a stubbed model (key screen -> prompt -> draft -> publish -> page served).

## Settled during the builder check

- **Providers.** Anthropic keys use the existing `anthropic` backend (`anthropic` extra); OpenAI and Gemini keys use
  the existing `litellm` backend (`litellm` extra) with `OPENAI_API_KEY` / `GEMINI_API_KEY`, not the codex CLI. The
  installer installs both extras. No new backend kind.
- **Cost line and cap.** Both exist: `backends/prices.py` prices calls and the server's `budgets.api_monthly_usd`
  caps spend. The laptop config sets a low cap *(my call: $10 a month)*; the cost line reuses the New page's existing
  estimate, with a dollar figure from prices.py.
- **No remote.** The laptop workspace has a local git repository with no remote; its `git.sync` is set so nothing
  tries to pull or push until the writer connects a repo. The website push from 0.5.2 is off (its default).
- **0.5.2 first.** This builds on 0.5.2 (publish URL in published.json, Unpublish, the URL on the row and beside the
  title), which ships before this work starts.
- **No approval prompt on the demo path.** The starter kit contains no python steps, plugins or command destinations
  that need approval; `local-site` is bundled code. `code_approval` stays `ask` so anything the writer adds later is
  still guarded *(my call)*.
- **Installer location.** The scripts live in the repo and are attached to each GitHub release (the repo is public);
  the docs' install page links the latest *(my call)*. Windows gets an end-to-end check on a real Windows machine
  before release, run by the product owner from a short checklist the plan provides.
- **First-run key endpoint.** It accepts only loopback Host headers and same-origin requests (no cross-site posts,
  no DNS rebinding), and only while no key is set; after that, changing the key is in Settings *(my call)*.

## Decided with the product owner (2026-12-21)

- **PyPI** ("the simplest"). DocKitchen is published to PyPI as `dockitchen` (the name is free), and the installer
  runs `uv tool install "dockitchen[anthropic,litellm]==<version>"`. Each release publishes there from CI (trusted
  publishing, no token in the repo). The pending trusted publisher is registered (product owner, 2026-12-21): project `dockitchen`, owner `DataKitchen`, repository `dockitchen`, workflow `release.yml`, environment `pypi`. The build adds that workflow and environment; no token is stored anywhere.
- **Demo site** (explained and not objected to): the bundled `website` publisher writes the post as Markdown into
  the workspace's site folder, the existing Markdown-to-HTML code renders it with a restyled `_layout.html` and
  rebuilds the home page's post list, and the server serves the result read-only at `/site/`. No Node, no site
  generator.

## Git (decided with the product owner, 2026-12-21; revised the same day after the spike)

**0.5.3 requires a real Git.** The Git layer with Dulwich (below, under "Later (0.5.4)") is bigger than planned (the
spike's estimate is 4 to 6 engineer days), so the product owner chose to ship 0.5.3 on real Git and move the layer to
0.5.4. The installer makes sure Git is there, so the writer still never goes looking for it:

- **macOS.** The installer checks for Apple's developer tools (`xcode-select -p`) before anything else. When they are
  missing it says, in plain words, that it is installing Apple's developer tools (which include Git) and that this
  takes about 5 to 15 minutes, starts `xcode-select --install`, and waits until they are in place. This is the one
  operating-system prompt a Mac writer sees.
- **Windows.** The installer downloads a pinned portable MinGit (from Git for Windows' own releases, checked against
  a pinned sha256) into DocKitchen's own folder (`%LOCALAPPDATA%\DocKitchen\MinGit`), with no prompt, and DocKitchen
  puts that folder on its own PATH when no other Git is installed. Nothing is added to the system PATH.
- **Linux.** The system's git. When it is missing the installer stops before installing anything and prints how to
  install it (`sudo apt install git`, `sudo dnf install git`, ...); running the line again then finishes.
- **A missing Git at `dockitchen start`** (removed after install, say) gets a plain message with the same per-system
  advice, never a Python traceback. (The spike found that today's code crashes with `FileNotFoundError: 'git'`.)
- The laptop repository is created with `core.autocrlf=false` and repo-local `user.name` / `user.email`, so commits
  carry DocKitchen's identity for the writer and a later Git for Windows install's global `autocrlf=true` changes
  nothing.

## Later (0.5.4): Git layer with Dulwich, for laptops with no Git

Spike findings: `/Users/chris.bergh/PycharmProjects/dockitchen/.superpowers/sdd/2026-12-18-step-2.6-server/spike-dulwich-findings.md`
(branch `spike-dulwich`, commit f358c01). Verdict: go with caveats. In short:

- About 80 git call sites across about 15 modules are on the laptop path; moving them onto one layer is most of the
  work. The Dulwich code itself is the smaller part. Estimate 4 to 6 engineer days.
- Dulwich has no path-limited commit and `porcelain.add` does not stage deletions: both are hand-written (about 30
  and 10 lines in the spike), and real git agrees with the results.
- Always pass the author and committer explicitly and write `user.*` at init: Dulwich otherwise makes up
  `$USER@hostname`, which leaks the machine's hostname into history.
- History must use the walker's `WalkEntry.changes()` (223 ms for 500 commits, faster than git), not tree flattening
  (33 s).
- Windows notes: compiled wheels exist; set `core.autocrlf=false` at repo level; `no_verify=True` (no shell for
  hooks); watch long paths and symlinked thumbnails.

The design, kept for 0.5.4:

- **One Git layer.** Every Git operation on the laptop path goes through one module with two implementations behind
  the same functions (commit, status, log, diff, ...): real `git` as a subprocess, and Dulwich (pure Python, a new
  dependency). Servers and teams always use real Git; their code paths are not moved onto the layer.
- **Chosen at start.** When the server starts, a `git` program on the PATH at or above a version floor selects real
  Git for that whole run; otherwise Dulwich. Never switched mid-run.
- **Taking over later.** The repository is the standard format, so installing Git and restarting is the whole
  migration. The "Connect a repo" page re-checks when clicked and says "Git found, restart to connect", or links
  to an "Install Git first" page. Connecting a remote, pushing and pulling require real Git.
- **Agreement settings.** The laptop repository is created with `core.autocrlf=false` and file-mode and symlink
  settings both programs honour, so neither sees the other's files as changed.
- **What the laptop uses.** The operations Dulwich supports well (init, add, commit, rm, reset, checkout, branch,
  log, diff, ls-files, rev-list, merge-base, config, clean, check-ignore). Code that parses Git's text output on that
  path (status, the Library's history list, auto-sync's change detection) is rewritten onto the layer. Rebase, stash,
  worktree and signature checks are not used without a remote.
- **Spike first.** Done 2026-12-20 (findings above).
- **Tests.** The laptop-flow tests run against both implementations, plus one that writes history with Dulwich and
  then reads, diffs and commits it with real Git.
