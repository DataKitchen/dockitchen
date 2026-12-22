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

- **Browser tests** (`tests/app`) drive the web app in Chromium. Install it once:
  `uv run playwright install chromium`. Without it, those tests skip and say so.
- **The example workspace.** A few tests and the `example-site` CI job replay
  [DataKitchen/example-site](https://github.com/DataKitchen/example-site). Clone it next to this repo, or point
  `DOCKITCHEN_EXAMPLE_SITE` at a clone. Without it, those tests skip.
- **Docs.** `tests/test_docs.py` checks every relative link and anchor in `docs/`, and that every page is in the docs
  site's menu (`mkdocs.yml`). To see the site:
  `uvx --with mkdocs-material==9.6.23 --from mkdocs==1.6.1 mkdocs serve`.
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
- The `dco` check fails a pull request when a commit has no `Signed-off-by:` line matching its author. To sign off
  commits you already made: `git rebase --signoff origin/main`, then `git push --force-with-lease`.
- Your first pull request from a fork waits for a maintainer to approve its CI run. That is GitHub's rule for new
  contributors. After that, CI runs on its own.

## How releases are cut

Maintainers release from `main`:

1. Set the version in `pyproject.toml` and pin the same version in `install/install.sh` and `install/install.ps1`.
2. Move the `CHANGELOG.md` notes under the new version with the date.
3. Commit as `release: <version>`, then tag it `v<version>` and push the tag.

The tag starts `.github/workflows/release.yml`: it checks that the tag, `pyproject.toml` and both installers agree,
builds the wheel and sdist, publishes them to PyPI through trusted publishing (no token anywhere), and makes a GitHub
release with the two installers attached. Running servers are upgraded with
[Upgrade a server](https://datakitchen.github.io/dockitchen/server/upgrade/).

## License

DocKitchen is licensed under the [Apache License 2.0](LICENSE). By contributing, you agree that your contribution is
licensed under it too.
