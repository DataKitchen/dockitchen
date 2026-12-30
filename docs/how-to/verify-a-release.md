# Verify a release

Each DocKitchen release is built and published by one workflow, `.github/workflows/release.yml`, from a signed tag
in [DataKitchen/dockitchen](https://github.com/DataKitchen/dockitchen). No person uploads a file and no token is
stored anywhere: PyPI accepts the upload because GitHub vouches for that workflow (trusted publishing). Here is how
to check what you install.

## The PyPI attestation

Every wheel and sdist on PyPI carries an attestation: a Sigstore signature, made at publish time, that names the
repository, the workflow and the environment that built the file. On
[pypi.org/project/dockitchen](https://pypi.org/project/dockitchen/#files), each file's **view details** shows it under
**Provenance**: `DataKitchen/dockitchen`, `release.yml`, environment `pypi`.

To check it on your own machine, download the file and verify it with
[pypi-attestations](https://pypi.org/project/pypi-attestations/):

```sh
pip download --no-deps dockitchen==0.5.4 -d dockitchen-dist
uvx pypi-attestations verify pypi --repository https://github.com/DataKitchen/dockitchen \
  dockitchen-dist/dockitchen-0.5.4-py3-none-any.whl
```

It prints `OK: dockitchen-0.5.4-py3-none-any.whl`. A file signed by any other repository fails with
`Verification failed`. `pypi:dockitchen-0.5.4.tar.gz` in place of the path checks a file on PyPI without downloading
it yourself.

## SHA256SUMS and the SBOM

From 0.6.0, the [GitHub release](https://github.com/DataKitchen/dockitchen/releases) for each version attaches, next to
the wheel, the sdist and the two installers:

- `SHA256SUMS`: the SHA-256 of every other file on the release, except the signature bundles. Download the files and
  the list into one folder, then check them:

  ```sh
  sha256sum --check --ignore-missing SHA256SUMS      # on a Mac: shasum -a 256 --check --ignore-missing SHA256SUMS
  ```

  The wheel and sdist are the same files as on PyPI, so the sums hold for a `pip download` too.

- `dockitchen-<version>.cdx.json`: a [CycloneDX](https://cyclonedx.org/) SBOM (software bill of materials) listing
  every package DocKitchen runs with, at the version `uv.lock` pins, its optional extras included (the installers
  install `anthropic` and `litellm`). It is made on a Linux runner, so a package that installs only on Windows or a
  Mac is not in it. Feed it to a scanner such as `grype sbom:dockitchen-0.6.0.cdx.json` or Dependency-Track.

## The Sigstore bundles

From 0.7.3, every file on the GitHub release (the wheel, the sdist, the two installers, the SBOM and `SHA256SUMS`)
has a [Sigstore](https://www.sigstore.dev/) signature bundle next to it: `<file>.sigstore.json`. The release workflow
signs each file with its own GitHub identity, with no key to steal, and the signature is recorded in Sigstore's public
transparency log. 0.7.3 is the first release with these signature files; for an older release, use the PyPI
attestation, `SHA256SUMS` and the tag.

Download a file and its bundle into one folder, then check that this repository's release workflow, run for that tag,
signed it:

```sh
uvx sigstore verify identity \
  --cert-identity https://github.com/DataKitchen/dockitchen/.github/workflows/release.yml@refs/tags/v0.7.3 \
  --cert-oidc-issuer https://token.actions.githubusercontent.com \
  install.sh
```

Put the version you downloaded in the tag at the end of `--cert-identity`. The command finds
`install.sh.sigstore.json` itself and prints `OK: install.sh`. To use pip instead, `pip install sigstore` and
run `python -m sigstore verify identity` with the same options. A file changed after signing fails, and so does one
signed by any other workflow, repository or tag. You can check several files in one command. To cover them all at
once, check `SHA256SUMS` this way, then check the files against it.

## The tag

Release tags are signed, from 0.6.0, and GitHub marks each one **Verified** on the
[tags page](https://github.com/DataKitchen/dockitchen/tags). The key is an SSH key: to check a tag yourself with
`git tag -v v<version>` in a clone, add the maintainer's public signing key to the file git's
`gpg.ssh.allowedSignersFile` names.

## Supply-chain checks on the repository

[OpenSSF Scorecard](https://scorecard.dev/viewer/?uri=github.com/DataKitchen/dockitchen) scores the repository's
practices (pinned workflow actions, token permissions, signed releases, branch protection and more) every week and on
each push to `main`. The badge in the README links to the latest result.

Every pull request and push to `main` also runs, from 0.7.3:

- [CodeQL](https://codeql.github.com/), GitHub's static analysis, over the Python and the web app's JavaScript
  (`.github/workflows/codeql.yml`), and once a week.
- [OSV-Scanner](https://google.github.io/osv-scanner/) over `uv.lock`, every package DocKitchen pins, against the
  [OSV](https://osv.dev/) vulnerability database (`.github/workflows/osv-scanner.yml`). A known vulnerability fails
  the check. The few it is told to skip are in `osv-scanner.toml`, each with its reason and an expiry date.
- Ruff with the Bandit security rules (`S`) and bugbear (`B`), in the `test` job of `.github/workflows/ci.yml`.
  The rules it skips, and why, are in `ruff.toml`.
- Every action the workflows use is pinned to a full commit SHA; Dependabot keeps the pins current.

[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md#how-we-check-it) lists every check,
Snyk, the secret scan, the fuzz tests and coverage included, and where to see the results.

To report a vulnerability, see
[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md#report-a-vulnerability).
