# Contributing to DocKitchen

Thanks for helping. Bug reports, ideas and pull requests are all welcome. For a security problem, use private
reporting instead of an issue (see [SECURITY.md](SECURITY.md)).

Questions go to [GitHub Discussions](https://github.com/DataKitchen/dockitchen/discussions) (see
[SUPPORT.md](SUPPORT.md)). Everyone in the project's spaces follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Before you start

For anything bigger than a small fix, open an issue first and say what you want to change and why. A short
conversation saves a pull request that goes the wrong way.

## Set up

You need [uv](https://docs.astral.sh/uv/) and Git.

```sh
git clone https://github.com/DataKitchen/dockitchen.git
cd dockitchen
uv sync
uv run dockitchen --version
```

`uv sync` makes `.venv` with DocKitchen installed from your checkout, so `uv run dockitchen ...` runs your changes.

## Run the tests

```sh
uv run ruff check
uv run pytest -n auto
```

The tests use a fake model backend: they make no model calls and need no key.

`ruff check` includes the Bandit security rules (`S`) and bugbear (`B`). Fix what it finds; for a false positive,
put `# noqa: S105 (an env var name)` (the rule and a short reason) on the line. Pull requests also run CodeQL and
OSV-Scanner (over `uv.lock`). When OSV-Scanner fails, update the package (`uv lock --upgrade-package <name>`); if no
fixed release exists and DocKitchen is not exposed, add it to `osv-scanner.toml` with a reason and an expiry.

- **Browser tests** (`tests/app`) drive the web app in Chromium. Install it once:
  `uv run playwright install chromium`. Without it, those tests skip and say so.
- **The example workspace.** A few tests and the `example-site` CI job replay
  [DataKitchen/example-site](https://github.com/DataKitchen/example-site). Clone it next to this repo, or point
  `DOCKITCHEN_EXAMPLE_SITE` at a clone. Without it, those tests skip.
- **Docs.** `tests/test_docs.py` checks every relative link and anchor in `docs/`, and that every page is in the docs
  site's menu (`mkdocs.yml`). To see the site:
  `uvx --with mkdocs-material==9.6.23 --from mkdocs==1.6.1 mkdocs serve`.
- **Perf tests** (`tests/perf`) start real `dockitchen serve` processes with the fake model and time them: the
  Documents listing on 50 and 200 documents, the app's first page load (in Chromium), ten MCP `edit` calls against
  one `edit_many`, 5 and 10 people editing at once on a team server, and a batch of draft and review jobs. They are
  left out of `uv run pytest` and run before a release: `uv run python scripts/perf.py` (about 15 minutes) prints a
  table and fails on a number over its threshold in `tests/perf/thresholds.yaml`. `--compare old.json` flags what got
  more than 25% slower than an earlier report. The thresholds were set on a developer's Mac with 2 to 3 times the
  headroom; a slower machine sets `DOCKITCHEN_PERF_FACTOR` (CI's weekly `perf` workflow uses 3).
- **Coverage.** `uv run pytest -n auto --cov=dockitchen --cov-branch --cov-report=term` measures line and branch
  coverage of `src/dockitchen`, the `dockitchen` commands and servers the tests start in their own processes included
  (`[tool.coverage]` in `pyproject.toml`). It takes about twice as long as a plain run. CI's `coverage` workflow runs
  it on every pull request, puts the totals in the job summary, keeps `coverage.xml` as an artifact, and fails when
  the total drops a couple of points under the measured number.
- **Fuzz tests** (`tests/fuzz`) are property-based tests ([Hypothesis](https://hypothesis.readthedocs.io/)) of the
  code that untrusted input reaches: the workspace file, pack and plugin manifests, a server's `config.yaml`, document
  and path names, MCP tool arguments and the Markdown-to-HTML converter. They run with the suite in under a minute;
  `HYPOTHESIS_PROFILE=deep uv run pytest tests/fuzz -n auto` tries ten times as many inputs. A failure prints the
  input that broke it: add it as an `@example`, fix the code, and add a plain regression test
  (`tests/test_fuzz_found.py`).
- **MCP tools.** If you change a tool, rebuild its reference page: `uv run python scripts/build_mcp_docs.py`. CI fails
  when `docs/reference/mcp-tools.md` does not match the server's own tool list.

CI runs the suite on Linux and macOS (both must pass) and on Windows (a preview: failures there are tracked, not
blocking).

## The leak check

This repo is public, so CI checks that nothing private gets in:

- `tests/test_leaks.py` scans every tracked file for internal host names, home-folder paths, chat ids and
  live-looking keys, and what ships (`src/`, `docs/`, `skills/`, ...) for organization names. Use example values in
  tests and docs: `example.com`, `/Users/me/...`, the made-up company "Acme".
- The `secret-scan` job runs [gitleaks](https://github.com/gitleaks/gitleaks) over the commits a push or pull request
  adds. A test value that looks like a real key gets a `gitleaks:allow` comment on its line.
- A private list of customer names is checked too. It needs a secret that pull requests from forks cannot see, so
  for a fork it runs after the merge, on `main`. If it finds a name there, a maintainer fixes it.

## Pull requests

- Keep each pull request to one change, with tests for it.
- Add a line to `CHANGELOG.md` under the next version when users will notice the change.
- Write docs in plain, short sentences: say what to do and what happens.
- Sign off your commits (`git commit -s`). The sign-off says you wrote the change, or have the right to contribute
  it, under the project's license ([Developer Certificate of Origin](https://developercertificate.org/)). There is no
  separate contributor agreement.
- The `dco` check fails a pull request when a commit has no `Signed-off-by:` line with its author's email. To sign off
  commits you already made: `git rebase --signoff origin/main`, then `git push --force-with-lease`.
- Your first pull request from a fork waits for a maintainer to approve its CI run. That is GitHub's rule for new
  contributors. After that, CI runs on its own.

## How releases are cut

Maintainers release from `main`:

1. Bump the version with `uv run python scripts/bump_version.py <old> <new>` (`--dry-run` first to see the files).
   It changes the release's own version strings only: `pyproject.toml`, `uv.lock`, `__version__`, the plugin and
   marketplace manifests, both installers, both `SKILL.md` copies, every `@vX.Y.Z` install pin in `README.md`,
   `docs/` and the plugin READMEs, and the version tests; it never touches a dependency specifier or prose that names
   an older version. It also turns `## Unreleased` in `CHANGELOG.md` into `## <new> (<today>)`. Don't bump with a
   blanket search and replace: the 0.7.1 one changed a dependency pin and a sentence. For a new minor version, raise
   the `dockitchen>=` floor in `plugins/dockitchen-ghost/pyproject.toml` by hand. `tests/test_version_pins.py` fails
   until they all match.
2. Check the `CHANGELOG.md` notes under the new version.
3. Run the end-to-end test on a real model, on a Mac or Linux machine where Claude Code is installed and signed in:

   ```sh
   DOCKITCHEN_E2E_REAL=1 uv run pytest -m real_model -s -p no:cacheprovider tests/app/test_e2e_publish.py
   ```

   It runs `dockitchen start` in a fresh folder, picks **Use Claude Code** on the setup screen, writes a short post
   from the first page, rebuilds it after a comment, publishes it to My site and checks the live page. It uses your
   Claude plan (about six model calls) and no API key; it never runs in CI. When the draft leaves a
   `[story needed: ...]` slot, it deletes the slot by hand and says so in its output. Without
   `DOCKITCHEN_E2E_REAL=1` it skips. The same test on the fake model runs in CI on every push.
4. Run the perf tests, on a Mac or Linux machine with nothing else busy, and compare with the last release's report:

   ```sh
   uv run python scripts/perf.py --report perf-report-<version>.json --compare perf-report-<last version>.json
   ```

   Every number must be within its threshold, and a number the table marks `SLOWER` needs a reason before the
   release goes out. Keep the report for the next release. The `perf` workflow runs the same tests on a GitHub runner
   (Actions, **perf**, **Run workflow**); its report is the run's `perf-report` artifact.
5. Run the plugin samples on all three models (the fake one, Claude Code and the Anthropic API):

   ```sh
   uv run --extra litellm --extra anthropic python scripts/samples.py --model all
   ```

   One working sample of each kind of plugin (model backends, destinations, a step plugin, an image maker,
   notification rules), each sent to a stand-in on this machine: no new accounts. Every line must say `PASS`; the
   anthropic lines say `SKIP` without a key. The fake-model run is CI's `samples` job. See
   [Run the plugin samples](https://datakitchen.github.io/dockitchen/how-to/run-the-plugin-samples/).
6. Commit as `release: <version>`, then make a signed tag and push it:

   ```sh
   git tag -s v<version> -m "DocKitchen <version>"
   git tag -v v<version>                # checks the signature before anything is published
   git push origin v<version>
   ```

   Release tags are always signed. With `tag.gpgSign=true` in the clone's git config (the maintainer's release key
   is an SSH key: `gpg.format=ssh`, `user.signingKey`, and `gpg.ssh.allowedSignersFile` listing that key, which
   `git tag -v` needs), a plain `git tag -a` signs too. The key must be on the
   maintainer's GitHub account as a signing key, so the tag shows **Verified** on the repository's tags page: check
   it there after the push.

The tag starts `.github/workflows/release.yml`: it checks that the tag, `pyproject.toml` and both installers agree,
builds the wheel and sdist, makes a CycloneDX SBOM of the locked runtime dependencies and `SHA256SUMS`, and signs
every release file with Sigstore (`<file>.sigstore.json`). Only then does it publish the wheel and sdist to PyPI
through trusted publishing (no token anywhere; the publish action attaches a PyPI attestation to each file), and make
a GitHub release with the wheel, the sdist, the two installers, the SBOM, `SHA256SUMS` and every bundle attached. If
signing fails, nothing is published. How a user checks each of these:
[Verify a release](https://datakitchen.github.io/dockitchen/how-to/verify-a-release/). Running servers are upgraded with
[Upgrade a server](https://datakitchen.github.io/dockitchen/server/upgrade/).

The Ghost plugin (`plugins/dockitchen-ghost`) is released on its own: raise `version` in its `pyproject.toml`, then
push a signed tag `ghost-v<version>`. That starts `.github/workflows/release-ghost.yml`, which checks the tag against
the version and publishes `dockitchen-ghost` to PyPI through its own trusted publisher and the `pypi-ghost`
environment (which takes only `ghost-v*` tags).

## License

DocKitchen is licensed under the [Apache License 2.0](LICENSE). By contributing, you agree that your contribution is
licensed under it too.
