# Security

This page says what DocKitchen touches, what it never does, which code it runs, and how to report a problem. Each
claim is followed by a marker (`<!-- claim: ... -->`) that names a test in `tests/test_security_claims.py`'s
`CLAIMS`: the test fails when the claim stops being true, and a claim without a test fails the suite.

## What DocKitchen touches

DocKitchen reads and writes these places, and no others:

- the workspace: the folder holding `dockitchen.workspace.yaml`, its git repository, and the folders its workspace
  file names (`docs:`, `state:`, `templates:`, `personas:`, `destinations:`, `actions:`, `site_repo:`), which may sit
  outside that folder. `<workspace>/.dockitchen/` always holds the job files, the app's files and pending approvals;
  the state folder (`.dockitchen/` unless `state:` names another) holds the Library;
- a server's state folder, when you run `dockitchen serve`: its config's `state_dir` (default `~/.dockitchen/<instance>`)
  holds its database, keys and locks, and `~/.dockitchen/ports` (or `$DOCKITCHEN_PORTS_DIR`) records which instance
  holds which port;
- its cache: `$DOCKITCHEN_CACHE`, else `$XDG_CACHE_HOME/dockitchen`, else `~/.cache/dockitchen` (org pack checkouts);
- the user config folder: `$XDG_CONFIG_HOME/dockitchen`, else `~/.config/dockitchen` (`config.yaml`, `trust.yaml`);
- the system temp folder: `dockitchen view --open` writes its page there, and `dockitchen serve --single-user`
  builds the site there, in a private folder only you can read;
- the OS keychain, when you store a key there with `dockitchen connect model`.

## What DocKitchen never does

- It sends no telemetry: no usage data, no crash reports, no update check. A whole session (a new document, a
  draft, a review, applying points, a publish, the app on `dockitchen serve --single-user`) on the fake backend makes no
  network connection that leaves this computer. <!-- claim: no-telemetry -->
- It connects only to the hosts you configured: the model's provider, your git remotes, the org pack's repo, your
  destinations and your `notify:` URLs. `dockitchen audit` lists each one. A reviewer whose file has a `web: true`
  line is the exception you opt into: Claude Code searches the web and reads pages for it, from the machine that runs
  the review. <!-- claim: network-only-configured -->
- It writes nothing outside the places listed above: the workspace folder and the folders its workspace file
  names, the cache, the user config folder, a server's state folder, the temp folder and the keychain.
  <!-- claim: no-writes-outside -->
- It never prints a secret: model keys, notification URLs and webhook secrets stay out of its output, its `--json`,
  its error messages, the app's pages and API, and `dockitchen audit`, which shows a URL's host only.
  <!-- claim: secrets-never-printed -->
- Keys are read from the environment, then the OS keychain. They are not written to a workspace, a template or a
  document, and a keychain key is never written into the environment: the `litellm` backend passes it with the one
  call, so no child process (a step, a `command` destination) inherits it. <!-- claim: keys-not-exported -->

## What the AI can and cannot do

The model writes and reviews text. DocKitchen, not the model, saves what it returns, as a step you can see.

- **It gets no tools by default.** Through Claude Code (`claude -p`) it runs with no tools, no shell and no file
  access, in an empty temporary folder, so no project memory, skills or MCP servers load. A design review gets
  read-only access to the image folders it was handed. A reviewer with a `web: true` line gets web search and page
  reading, and still no files or shell. Through Codex it runs in Codex's read-only sandbox. Through an API key
  (Anthropic, OpenAI, Gemini) it gets text in and returns text out.
- **It cannot run code.** Code that comes with a workspace, template or pack asks a person before it runs (see the
  next section); the model cannot approve it.
- **It does not choose what gets applied.** Reviewers propose points and a person picks which go into the next
  version. A loop or replay that would apply points on its own shows its plan and its model calls first, and runs
  only when a person says go.
- **Every step is recorded.** Each draft, review and edit is a file and a git commit with who made it, so you can see
  what changed, go back to any step, or revert one.
- **Publishing live needs a person, unless you allow agents.** At a terminal you are asked again before a live
  publish or a live takedown. An AI agent working through the MCP (such as Claude Code) can publish live only when
  the server allows it; `publish: agents_live: false` limits agents to drafts, and every live publish by an agent is
  recorded with the person it acted for (see "The server" below). While a human review is open, nobody publishes
  the post live.
- **Your text goes to the model's provider.** Each call sends what that step needs (the document, its brief and
  template, the review prompts, and the pictures for a design review) to the provider you connect, under its terms.

## Code DocKitchen runs

Code that comes with the workspace asks before it runs: a python step file (the workspace's `steps/` and `actions`
folder, a template's `plugins/`, a document's recipe), a step plugin named by the `plugins:` map of the workspace or
its org pack, a destination plugin file, a writer voice's `check.py` (a draft, a guard step, `dockitchen test`), a
workspace venv, and the `argv` of a `command` destination; `dockitchen plugin check` asks before it runs a step
plugin. A backend can only be installed or bundled: the registry refuses a `kind: backend` manifest in the
`plugins:` map. On a terminal DocKitchen shows what will run and asks `Run it? [y/N]`; anywhere else, unless an
override below says otherwise, it refuses (exit 2) and says how to approve it with `dockitchen trust approve` or in
the app. <!-- claim: code-trust-boundary -->

These override the question, for one run or one machine:

- `DOCKITCHEN_TRUST=all`, or the global flag `--trust-all` (for that one command and the commands it starts): run
  unapproved code without asking, with one warning on stderr. <!-- claim: trust-all-override -->
- `DOCKITCHEN_TRUST=refuse`: never ask, even on a terminal; refuse as anywhere else. <!-- claim: trust-refuse -->
- `DOCKITCHEN_TRUST_FILE=<path>`: a file of extra approvals, in the format of `trust.yaml`, read and never written
  (a team's list, for example). <!-- claim: trust-file -->
- `code_approval: off` in the server config: the server and every job it starts run with `DOCKITCHEN_TRUST=all`,
  so anyone who can push to the workspace repo or its org pack can run code as the service account. The default is
  `ask`, and a `DOCKITCHEN_TRUST` already in the server's environment wins either way.
  <!-- claim: server-code-approval-off -->

The GitHub Action (`action.yml`) runs with `DOCKITCHEN_TRUST=all` by default, because nobody is there to answer: it
runs the code in the repository it checks out. Set its input `trust: refuse` to make it refuse unapproved code
instead. <!-- claim: action-trust-default -->

An approval is for a file's content, wherever the file is: a changed file asks again; moving or copying it does not
(a new document's copy of an approved template runs without asking). A `venv`'s approval is for that venv (its path,
`pyvenv.cfg`, interpreter and the site-packages files that run at start), trusted as a whole install; a `command`
destination's is for its name and argv. An approval of a file never approves a command or a venv. A python step file
and a destination plugin file run from the very bytes that were checked: one changed between the check and the load
is refused. A voice's `check.py`, a step plugin's files and the modules a step imports are checked first and then
read again from disk when they run, so a change in that moment is not caught. Under replay a refused step stops the
replay (exit 1).
<!-- claim: trust-change-asks-again -->

Installed packages (entry points) and the code that ships with DocKitchen are trusted by install: they run without
asking, like any package you `pip install`. <!-- claim: installed-trusted -->

`dockitchen audit` lists all of it, with the sha256 of each file, without importing or running any code from the
workspace, a pack or an installed package. <!-- claim: audit-lists-code --> Once the org pack is on this machine,
it writes nothing. <!-- claim: audit-read-only -->

Model output never runs: no text a model writes becomes a command, a step's `run:`, or a destination setting.
<!-- claim: model-output-never-runs -->

### What a plugin can do

A DocKitchen plugin (a backend, a step or a destination) runs with your full privileges, like any package you
`pip install`. It can read and write your files, use your network and read your environment. DocKitchen does not claim
a sandbox, and you should approve or install a plugin only if you trust its author, the way you would a Python
package or a shell script. Read a workspace or pack before you use it, as you would a repository whose code you are
about to run.

What DocKitchen does to limit the damage from a mistake, not from an attacker:

- A step plugin runs as a subprocess in its own process group, in its run folder, and is killed after its `timeout`
  (default 600 seconds). <!-- claim: step-timeout -->
- A step gets a minimal environment (`PATH`, `HOME`, `LANG`, `TMPDIR`) <!-- claim: step-minimal-env --> and only the
  secrets its manifest declares; a step file can narrow that list, never widen it.
  <!-- claim: step-secrets-declared --> Backend keys are not passed to steps: a step manifest that declares a backend
  key in `secrets:` is refused. <!-- claim: step-no-backend-key -->
- The `command` destination runs a program without a shell <!-- claim: command-no-shell -->, with a minimal
  environment and a time limit; on a timeout its whole process group is killed. <!-- claim: command-timeout -->

## The server

`dockitchen serve` runs the web app and the MCP for one workspace (one instance per config file). Every page, API call
and MCP call needs a signed-in account: a browser session for the app, an OAuth access token or a personal access token
for the MCP. `--single-user` is one person on their own computer; without it the server is for a team.

- In single-user mode it listens on 127.0.0.1, never on another interface. <!-- claim: server-local-only -->
- It refuses to start on an address other than loopback unless it serves https itself (`tls_cert` and `tls_key`) or
  sits behind a reverse proxy you name (`trusted_proxies`). <!-- claim: server-tls-off-loopback -->
- Each page and API call needs a session made by signing in to this server, signed with this server's own key. A
  request with no session, a forged one, or one another server made gets 401 (a page goes to the sign-in page).
  <!-- claim: server-session -->
- A request whose `Host` is not the server's own (its `public_url`, or `127.0.0.1:<port>` and `localhost:<port>` in
  single-user mode) is refused (421), so a web page cannot reach the server through a DNS name it controls.
  <!-- claim: server-host-check -->
- A change (anything but GET and HEAD) needs the server's own `Origin`, a JSON body and the session's CSRF token in a
  header, so another site cannot make your browser change anything. <!-- claim: server-csrf -->
- It answers no cross-origin request: OPTIONS is refused and no `Access-Control-*` header is ever sent.
  <!-- claim: server-no-cors -->
- Every response carries a Content Security Policy that runs only the server's own scripts (a new nonce per
  response), plus `nosniff`, `no-referrer` and frame limits. <!-- claim: server-csp -->
- The site a single-user server builds goes in a new private folder in the system temp folder, with a name nobody can
  guess. <!-- claim: server-site-private -->
- On your laptop (`dockitchen start`), the model key you paste is saved only in `secrets.env` in the state folder,
  which only you can read. It is never written to the workspace, a config file, a log, a job, an audit row, an API
  answer or the browser. <!-- claim: laptop-key-file-private -->
- The key can only be saved from DocKitchen's own page on this computer: the request must name this computer
  (`127.0.0.1`, `localhost` or `[::1]` with the server's port) and come from the server's own page.
  <!-- claim: laptop-key-endpoint-local-only -->
- An agent using the MCP (Claude Code, a plugin) may publish live and take a live post down (0.6.5). Each such
  publish or unpublish is recorded with the agent and the signed-in person it acted for, in the document's publish
  record and in the audit log (`publish_live_by_agent`, `unpublish_live_by_agent`).
  <!-- claim: server-agents-live-recorded -->
- `publish: agents_live: false` in the server config or the workspace file limits agents to drafts: a live publish, or taking a live post down, then
  needs a person in the web app, and the refusal is in the audit log. <!-- claim: server-agents-live-switch -->
- A human review (0.7) narrows who can publish a post live on a team server. While a review request is open, nobody
  publishes the post live, from the app or the MCP, until the reviewer accepts or the person who asked cancels; a
  destination with `requires_acceptance: true` always needs a yes. A yes is given only by a signed-in person in the web
  app who did not ask for it, never over MCP, and covers one version's text, images, title and publish settings for one
  destination. Each request, answer, cancel and move, and each publish it holds back, is in the audit log
  (`review_requested`, `review_accepted`, `review_changes_asked`, `review_cancelled`, `review_moved`,
  `publish_refused`, with `waits_for`; `review_refused` for an answer refused). A laptop or single-user server, the CLI
  without a server, the GitHub Action's queue (`publish --pending` off a server) and real drafts are not held, and off
  a team server nobody can answer a review. Someone with push access to the workspace repo can still hand-write a
  `human-review` step or turn `requires_acceptance` off; git history shows who did.
  <!-- claim: server-human-review-hold -->

A limit: a queued publish request (a file in a document's `publish_requests/`) names the person its agent acted for
(`asked_by_agent.for`) itself, and nothing checks it, so it can name anyone. That holds on a laptop and in CI only: a
server refuses queue files.

A server keeps its approvals of workspace code (`trust.yaml`) in `$XDG_CONFIG_HOME/dockitchen`, else
`~/.config/dockitchen`, of the account it runs as, whatever `DOCKITCHEN_USER_CONFIG` says, so the app's Run it and the
jobs it starts read one file.

How to use it: [Start, review and publish from the app](docs/how-to/use-the-app.md).

## Maximum caution

To keep DocKitchen and every plugin away from the rest of your computer, run it in a container that sees only the
workspace. Pass the model key from your environment by name, so it never appears on the command line:

```sh
docker run --rm -it \
  -v "$PWD":/workspace -w /workspace \
  -e ANTHROPIC_API_KEY \
  python:3.12-slim \
  sh -c 'apt-get update -qq && apt-get install -y -qq git >/dev/null && pip install -q "dockitchen[anthropic]" && exec bash'
```

Inside it, `dockitchen audit` shows what the workspace would run and which hosts it would talk to; `dockitchen doctor`
checks the setup. The container still reaches the network, which the model needs; add `--network none` for work that
needs no model (`dockitchen check-replay`, `dockitchen test`). A dev container works the same way: mount only the
workspace folder, and set the key with `"remoteEnv": {"ANTHROPIC_API_KEY": "${localEnv:ANTHROPIC_API_KEY}"}`.

## How we check it

These checks run on the code in this repository. Most run on every pull request and every push to `main`; each line
says where you can see the results.

- CodeQL, GitHub's code scanner, reads the Python and the web app's JavaScript with its `security-extended` queries,
  on each pull request, each push to `main` and once a week (`.github/workflows/codeql.yml`). Its alerts are in the
  repository's Security tab, under Code scanning; GitHub shows that list to maintainers, and anyone can see each
  run on the [CodeQL workflow page](https://github.com/DataKitchen/dockitchen/actions/workflows/codeql.yml).
- OSV-Scanner checks every package `uv.lock` pins against the [OSV](https://osv.dev/) vulnerability database, on
  each pull request, each push to `main` and once a week (`.github/workflows/osv-scanner.yml`). A known
  vulnerability fails the check. `osv-scanner.toml` lists the few it skips, each with its reason and an expiry date.
  Today that is one: Pillow's GHSA-rr9w-vmjp-9cg9, which has no fixed release yet and sits in `PIL.ImageMath`, which
  DocKitchen never uses.
- Ruff runs the Bandit security rules (`S`) and bugbear (`B`) on every pull request, in the `test` job of
  `.github/workflows/ci.yml`. `ruff.toml` says why each rule it skips is skipped.
- Snyk Code checks the source on every pull request. We go through each finding: a false positive is marked with
  the reason, and a real one is fixed. In 0.7.3 that fixed open redirects on the sign-in, sign-out and consent pages,
  placeholder injection on the sign-in and consent pages, and leak-scan patterns that ran slowly on long lines (see
  the [changelog](CHANGELOG.md)). On 0.7.3 (2026-12-30) Snyk Code reports no high or medium findings; 8 findings are
  marked as false positives, each with its reason.
- Snyk Open Source checks the dependencies as well as OSV-Scanner (above). It reads `requirements.txt`, which lists
  every runtime package `uv.lock` pins, extras included, and tests it on each pull request that changes that file.
  Its database lists issues that OSV does not have, so the two can disagree.
  We reviewed every package issue Snyk listed on 2026-12-31 and updated each package that had a fixed release.
  Besides Pillow's (above), these stay open:
  - LiteLLM (an optional extra), six issues with no fixed release: [20840174], [20257373], [17393719], [17393717],
    [17391455] and [17391451]. All six are in the sign-in and permission checks of LiteLLM's proxy server. DocKitchen
    does not run that server; it only calls the library's `completion` function.
  - httpx, two issues whose fix is written but not released: [23352778] and [23352826]. A hostile server could use up
    the memory of a program that calls it. DocKitchen reaches httpx only through LiteLLM, which calls the AI provider
    you set up. We will update when the fix is released.
- gitleaks scans the commits each pull request and push adds for leaked secrets, in `.github/workflows/ci.yml`.
- [OpenSSF Scorecard](https://scorecard.dev/viewer/?uri=github.com/DataKitchen/dockitchen) scores the repository's
  practices every week and on each push to `main`; the README badge links to the latest result.
- Property-based fuzz tests ([Hypothesis](https://hypothesis.readthedocs.io/), `tests/fuzz`) throw generated input
  at the parsers that untrusted input reaches: the workspace file, pack and plugin manifests, a server's config,
  document and path names, MCP tool arguments and the Markdown converter. They run with the test suite.
- The `coverage` workflow (`.github/workflows/coverage.yml`) measures line and branch coverage on every pull request
  and push to `main`, puts the totals in the job summary, and fails on a big drop.
- Every GitHub Action the workflows use is pinned to a full commit SHA, and Dependabot keeps the pins current.
- From 0.7.3, every file on a GitHub release has a Sigstore signature; see "Verify a release" below.
- DocKitchen holds the [OpenSSF Best Practices passing badge](https://www.bestpractices.dev/projects/19030).

What these checks are not: no outside firm has audited DocKitchen yet, and a pull request does not need a second
person's review before it merges. The checks above run on every change either way.

## Verify a release

Each wheel and sdist on PyPI carries a PyPI attestation (a Sigstore signature naming this repository and
`release.yml`), each GitHub release attaches `SHA256SUMS` and a CycloneDX SBOM, and release tags are signed. From
0.7.3, every file on a GitHub release also has a Sigstore signature bundle (`<file>.sigstore.json`) made by the
release workflow. [Verify a release](docs/how-to/verify-a-release.md) shows how to check each one.

## Report a vulnerability

Use GitHub's private vulnerability reporting: on the repository `DataKitchen/dockitchen`, open the Security tab and
choose "Report a vulnerability", or email dockitchen@datakitchen.io. Please do not open a public issue for a
vulnerability. Include the version (`dockitchen --version`), what you did and what happened.

We reply to every security report within 14 days. The first reply says we have it and what happens next; a fix can
take longer, and we tell you when it ships. Fixed vulnerabilities are named in the [changelog](CHANGELOG.md).

DocKitchen has no stability promise before 1.0, and only the latest release is supported.

[20840174]: https://security.snyk.io/vuln/SNYK-PYTHON-LITELLM-20840174
[20257373]: https://security.snyk.io/vuln/SNYK-PYTHON-LITELLM-20257373
[17393719]: https://security.snyk.io/vuln/SNYK-PYTHON-LITELLM-17393719
[17393717]: https://security.snyk.io/vuln/SNYK-PYTHON-LITELLM-17393717
[17391455]: https://security.snyk.io/vuln/SNYK-PYTHON-LITELLM-17391455
[17391451]: https://security.snyk.io/vuln/SNYK-PYTHON-LITELLM-17391451
[23352778]: https://security.snyk.io/vuln/SNYK-PYTHON-HTTPX-23352778
[23352826]: https://security.snyk.io/vuln/SNYK-PYTHON-HTTPX-23352826
