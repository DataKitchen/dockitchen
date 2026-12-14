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
- its cache: `$DOCKITCHEN_CACHE`, else `$XDG_CACHE_HOME/dockitchen`, else `~/.cache/dockitchen` (org pack checkouts);
- the user config folder: `$XDG_CONFIG_HOME/dockitchen`, else `~/.config/dockitchen` (`config.yaml`, `trust.yaml`);
- the system temp folder: `dockitchen view --open` writes its page there, and `dockitchen app` builds the site
  there, in a private folder only you can read;
- the OS keychain, when you store a key there with `dockitchen connect model`.

## What DocKitchen never does

- It sends no telemetry: no usage data, no crash reports, no update check. A whole session (a new document, a
  draft, a review, applying points, a publish, the app) on the fake backend makes no network connection that leaves
  this computer. <!-- claim: no-telemetry -->
- It connects only to the hosts you configured: the model's provider, your git remotes, the org pack's repo, your
  destinations and your `notify:` URLs. `dockitchen audit` lists each one. <!-- claim: network-only-configured -->
- It writes nothing outside the places listed above: the workspace folder and the folders its workspace file
  names, the cache, the user config folder, the temp folder and the keychain. <!-- claim: no-writes-outside -->
- It never prints a secret: model keys, notification URLs and webhook secrets stay out of its output, its `--json`,
  its error messages, the app's pages and API, and `dockitchen audit`, which shows a URL's host only.
  <!-- claim: secrets-never-printed -->
- Keys are read from the environment, then the OS keychain. They are not written to a workspace, a template or a
  document, and a keychain key is never written into the environment: the `litellm` backend passes it with the one
  call, so no child process (a step, a `command` destination) inherits it. <!-- claim: keys-not-exported -->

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

## The app

`dockitchen app` serves the workspace on your own computer only:

- It listens on 127.0.0.1, never on another interface. <!-- claim: app-local-only -->
- Each launch makes a new random token. Only a browser that opened the printed link gets the cookie; any other
  request gets 401. <!-- claim: app-token -->
- A request whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` is refused (421), so a web page cannot reach
  the app through a DNS name it controls. <!-- claim: app-host-check -->
- A change (anything but GET and HEAD) needs the app's own `Origin`, a JSON body and the token in a header, so another
  site cannot make your browser change anything. <!-- claim: app-csrf -->
- It answers no cross-origin request: OPTIONS is refused and no `Access-Control-*` header is ever sent.
  <!-- claim: app-no-cors -->
- Every response carries a Content Security Policy that runs only the app's own scripts (a new nonce per response),
  plus `nosniff`, `no-referrer` and frame limits. <!-- claim: app-csp -->
- The site it builds goes in a new private folder in the system temp folder, with a name nobody can guess.
  <!-- claim: app-site-private -->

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

## Report a vulnerability

Use GitHub's private vulnerability reporting: on the repository `DataKitchen/dockitchen`, open the Security tab and
choose "Report a vulnerability". Please do not open a public issue for a vulnerability. Include the version
(`dockitchen --version`), what you did and what happened.

DocKitchen has no stability promise before 1.0, and only the latest release is supported.
