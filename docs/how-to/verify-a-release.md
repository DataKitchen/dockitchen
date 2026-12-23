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

- `SHA256SUMS`: the SHA-256 of every other file on the release. Download the files and the list into one folder,
  then check them:

  ```sh
  sha256sum --check --ignore-missing SHA256SUMS      # on a Mac: shasum -a 256 --check --ignore-missing SHA256SUMS
  ```

  The wheel and sdist are the same files as on PyPI, so the sums hold for a `pip download` too.

- `dockitchen-<version>.cdx.json`: a [CycloneDX](https://cyclonedx.org/) SBOM (software bill of materials) listing
  every package DocKitchen runs with, at the version `uv.lock` pins, its optional extras included (the installers
  install `anthropic` and `litellm`). It is made on a Linux runner, so a package that installs only on Windows or a
  Mac is not in it. Feed it to a scanner such as `grype sbom:dockitchen-0.6.0.cdx.json` or Dependency-Track.

## The tag

Release tags are signed, from 0.6.0, and GitHub marks each one **Verified** on the
[tags page](https://github.com/DataKitchen/dockitchen/tags). The key is an SSH key: to check a tag yourself with
`git tag -v v<version>` in a clone, add the maintainer's public signing key to the file git's
`gpg.ssh.allowedSignersFile` names.

## Supply-chain checks on the repository

[OpenSSF Scorecard](https://scorecard.dev/viewer/?uri=github.com/DataKitchen/dockitchen) scores the repository's
practices (pinned workflow actions, token permissions, signed releases, branch protection and more) every week and on
each push to `main`. The badge in the README links to the latest result.

To report a vulnerability, see
[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md#report-a-vulnerability).
