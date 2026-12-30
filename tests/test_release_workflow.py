"""0.5.3 Task 5: the release workflow publishes to PyPI by trusted publishing, and the package's metadata."""
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest
import yaml

import dockitchen

ROOT = Path(__file__).resolve().parent.parent
RELEASE_PATH = ROOT / ".github" / "workflows" / "release.yml"
RELEASE = RELEASE_PATH.read_text(encoding="utf-8")
REPO = "https://github.com/DataKitchen/dockitchen"


def test_release_workflow_uses_trusted_publishing():
    wf = yaml.safe_load(RELEASE)
    assert wf[True]["push"]["tags"] == ["v*"]          # PyYAML reads `on` as True
    assert set(wf[True]) == {"push"}
    pypi = wf["jobs"]["pypi"]
    assert pypi["environment"] in ("pypi", {"name": "pypi"})
    assert pypi["permissions"]["id-token"] == "write"
    assert pypi["needs"] == ["build", "sign"]        # nothing goes to PyPI until every release file is signed
    assert any(s.get("uses", "").startswith("pypa/gh-action-pypi-publish@") for s in pypi["steps"])
    for s in pypi["steps"]:
        if s.get("uses", "").startswith("pypa/"):
            assert not set(s.get("with", {})) & {"password", "user", "repository-url"}
    assert "password" not in RELEASE and "secrets.PYPI" not in RELEASE
    assert "install/install.sh" in RELEASE and "install/install.ps1" in RELEASE


def test_release_workflow_jobs_in_order_and_least_privilege():
    wf = yaml.safe_load(RELEASE)
    assert wf["permissions"] == {"contents": "read"}
    jobs = wf["jobs"]
    assert set(jobs) == {"build", "sign", "pypi", "github-release"}
    assert "permissions" not in jobs["build"] or "id-token" not in jobs["build"]["permissions"]
    assert jobs["sign"]["needs"] == "build"
    assert jobs["sign"]["permissions"] == {"id-token": "write", "contents": "read"}
    assert jobs["github-release"]["needs"] == ["sign", "pypi"]
    assert jobs["github-release"]["permissions"] == {"contents": "write"}
    build = "\n".join(str(s) for s in jobs["build"]["steps"])
    assert "astral-sh/setup-uv" in build and "uv build" in build and "upload-artifact" in build
    assert "GITHUB_REF_NAME" in build          # the tag must equal v + project.version
    release = "\n".join(str(s) for s in jobs["github-release"]["steps"])
    assert 'gh release create "$GITHUB_REF_NAME"' in release and "--verify-tag" in release
    assert "--notes-file" in release and "CHANGELOG.md" in release and "signed/*" in release



def test_release_is_verifiable():
    """B4: PyPI attestations stay on; the release attaches a CycloneDX SBOM and SHA256SUMS; the SBOM is kept out of
    dist/, which goes to PyPI whole."""
    wf = yaml.safe_load(RELEASE)
    jobs = wf["jobs"]
    publish = next(s for s in jobs["pypi"]["steps"] if s.get("uses", "").startswith("pypa/gh-action-pypi-publish"))
    assert str(publish.get("with", {}).get("attestations", True)).lower() == "true"
    build = jobs["build"]["steps"]
    sbom = next(s for s in build if "cyclonedx-py" in s.get("run", ""))
    assert re.search(r"--from cyclonedx-bom==\d+\.\d+\.\d+ ", sbom["run"])      # a pinned tool
    assert "--frozen" in sbom["run"] and "--no-dev" in sbom["run"] and "sbom/" in sbom["run"]
    assert "dist/" not in sbom["run"].replace("dist/*.whl", "")
    uploads = {s["with"]["name"]: s["with"]["path"] for s in build if "upload-artifact" in s.get("uses", "")}
    assert uploads == {"dist": "dist/", "sbom": "sbom/"}
    assert [s["with"]["name"] for s in jobs["pypi"]["steps"] if "download-artifact" in s.get("uses", "")] == ["dist"]
    sign = "\n".join(s.get("run", "") for s in jobs["sign"]["steps"])
    assert "sha256sum" in sign and "sbom/*" in sign and "dist/*" in sign and "install/install.ps1" in sign
    release = "\n".join(s.get("run", "") for s in jobs["github-release"]["steps"])
    assert "sha256sum --check --strict SHA256SUMS" in release      # attached exactly as summed and signed
    create = release[release.index("gh release create"):]
    assert "signed/*" in create
    assert jobs["github-release"]["permissions"] == {"contents": "write"}


def test_release_files_carry_sigstore_bundles():
    """0.7.3 S2: every file the release attaches gets a Sigstore bundle, checked against this workflow's identity, and
    the bundles go on the release (OpenSSF Scorecard's Signed-Releases check); docs/how-to/verify-a-release.md shows
    the same identity. The signing is its own job, before the PyPI publish: if it fails nothing is published."""
    wf = yaml.safe_load(RELEASE)
    steps = wf["jobs"]["sign"]["steps"]
    names = [s.get("uses", "") + s.get("run", "") for s in steps]
    sign_at = next(i for i, n in enumerate(names) if n.startswith("sigstore/gh-action-sigstore-python@"))
    sums_at = next(i for i, n in enumerate(names) if "sha256sum" in n)
    upload_at = next(i for i, n in enumerate(names) if n.startswith("actions/upload-artifact@"))
    assert sums_at < sign_at < upload_at              # SHA256SUMS is signed too; the bundles go on as an artifact
    assert steps[upload_at]["with"] == {"name": "signed", "path": "sums/", "if-no-files-found": "error"}
    assert "sign" in wf["jobs"]["pypi"]["needs"] and "sign" in wf["jobs"]["github-release"]["needs"]
    assert not any(s.get("uses", "").startswith("sigstore/") for j in ("pypi", "github-release")
                   for s in wf["jobs"][j]["steps"])      # nothing is signed after the publish
    release = wf["jobs"]["github-release"]["steps"]
    assert [s["with"]["name"] for s in release if "download-artifact" in s.get("uses", "")] == ["signed"]
    create = next(s["run"] for s in release if "gh release create" in s.get("run", ""))
    assert 'gh release create "$GITHUB_REF_NAME" signed/*' in create      # the files, SHA256SUMS and the bundles
    sign = steps[sign_at]["with"]
    assert sign["inputs"] == "sums/*" and sign["verify"] is True
    identity = "https://github.com/${{ github.repository }}/.github/workflows/release.yml@${{ github.ref }}"
    assert sign["verify-cert-identity"] == identity
    assert sign["verify-oidc-issuer"] == "https://token.actions.githubusercontent.com"
    assert sign["release-signing-artifacts"] is False and sign["upload-signing-artifacts"] is False
    for job, spec in wf["jobs"].items():              # id-token only where something is signed or published
        assert ("id-token" in spec.get("permissions", {})) == (job in ("sign", "pypi")), job
    for job, spec in wf["jobs"].items():              # no job keeps a git token around after its checkout
        for s in spec["steps"]:
            if s.get("uses", "").startswith("actions/checkout@"):
                assert s["with"]["persist-credentials"] is False, job
    doc = (ROOT / "docs" / "how-to" / "verify-a-release.md").read_text(encoding="utf-8")
    assert "sigstore verify identity" in doc
    assert "--cert-identity https://github.com/DataKitchen/dockitchen/.github/workflows/release.yml@refs/tags/v" in doc
    assert "--cert-oidc-issuer https://token.actions.githubusercontent.com" in doc


WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def _uses(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "uses" and isinstance(v, str):
                yield v
            else:
                yield from _uses(v)
    elif isinstance(node, list):
        for v in node:
            yield from _uses(v)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit_sha(path):
    """0.7.3 S2: every action and reusable workflow is pinned by full commit SHA with its version in a comment, which
    Dependabot (.github/dependabot.yml) keeps current. A local action (./...) needs no pin."""
    text = path.read_text(encoding="utf-8")
    for use in _uses(yaml.safe_load(text)):
        if use.startswith("./"):
            continue
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", use), f"{path.name}: {use} is not pinned to a commit SHA"
        assert re.search(rf"uses: {re.escape(use)} # v\d+\.\d+\.\d+$", text, re.M), f"{path.name}: {use} has no version"


def test_scanner_workflows():
    """0.7.3 S2: CodeQL (Python and JavaScript) and OSV-Scanner (uv.lock) on pull requests and pushes to main, with
    write access to code scanning on the job only; OSV-Scanner's ignores each carry a reason and an expiry."""
    for name in ("codeql.yml", "osv-scanner.yml"):
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        assert wf[True]["push"] == {"branches": ["main"]} and wf[True]["pull_request"] == {"branches": ["main"]}
        assert wf["permissions"] == {}
        (job,) = wf["jobs"].values()
        assert job["permissions"] == {"security-events": "write", "contents": "read", "actions": "read"}
    codeql = yaml.safe_load((ROOT / ".github" / "workflows" / "codeql.yml").read_text(encoding="utf-8"))
    assert codeql["jobs"]["analyze"]["strategy"]["matrix"]["language"] == ["python", "javascript-typescript"]
    osv = yaml.safe_load((ROOT / ".github" / "workflows" / "osv-scanner.yml").read_text(encoding="utf-8"))
    scan = osv["jobs"]["scan"]
    assert scan["uses"].startswith("google/osv-scanner-action/.github/workflows/osv-scanner-reusable.yml@")
    args = scan["with"]["scan-args"].split()
    assert "--lockfile=./uv.lock" in args and "--config=./osv-scanner.toml" in args
    assert scan["with"]["fail-on-vuln"] is True
    ignored = tomllib.loads((ROOT / "osv-scanner.toml").read_text(encoding="utf-8")).get("IgnoredVulns", [])
    for entry in ignored:
        assert entry["id"] and len(entry["reason"]) > 20 and entry["ignoreUntil"], entry


def test_scorecard_workflow_is_pinned_and_least_privilege():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "scorecard.yml").read_text(encoding="utf-8"))
    assert wf[True]["push"] == {"branches": ["main"]} and wf[True]["schedule"]
    assert wf["permissions"] == {} and "env" not in wf and "defaults" not in wf
    (job,) = wf["jobs"].values()
    assert job["permissions"] == {"security-events": "write", "id-token": "write", "contents": "read",
                                  "actions": "read"}
    uses = [s["uses"] for s in job["steps"]]
    assert all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses), uses
    scorecard = next(s for s in job["steps"] if s["uses"].startswith("ossf/scorecard-action@"))
    assert scorecard["with"]["publish_results"] is True
    assert any(u.startswith("github/codeql-action/upload-sarif@") for u in uses)
    assert not any("run" in s for s in job["steps"])     # Scorecard refuses to publish from a job with run steps

def _run_build_step_script(tmp_path: Path, ref_name: str) -> subprocess.CompletedProcess:
    """Run the build job's version-check step as written, in a folder holding copies of the files it reads."""
    wf = yaml.safe_load(RELEASE)
    step = next(s for s in wf["jobs"]["build"]["steps"] if "GITHUB_REF_NAME" in s.get("run", ""))
    tmp_path.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    shutil.copytree(ROOT / "install", tmp_path / "install")
    return subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=tmp_path, capture_output=True,
                          text=True, env={"GITHUB_REF_NAME": ref_name, "PATH": PATH})


PATH = os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin"])
posix = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="runs the steps in bash")


@posix
def test_release_tag_must_equal_the_version(tmp_path):
    good = _run_build_step_script(tmp_path / "good", f"v{dockitchen.__version__}")
    assert good.returncode == 0, good.stdout + good.stderr
    assert _run_build_step_script(tmp_path / "bad", "v9.9.9").returncode != 0
    stale = tmp_path / "stale"
    _run_build_step_script(stale, f"v{dockitchen.__version__}")
    sh = stale / "install" / "install.sh"
    sh.write_text(re.sub(r'^DOCKITCHEN_VERSION=".*"$', 'DOCKITCHEN_VERSION="0.0.1"', sh.read_text(), flags=re.M))
    r = subprocess.run(["bash", "-eo", "pipefail", "-c", next(
        s for s in yaml.safe_load(RELEASE)["jobs"]["build"]["steps"] if "GITHUB_REF_NAME" in s.get("run", ""))["run"]],
        cwd=stale, capture_output=True, text=True, env={"GITHUB_REF_NAME": f"v{dockitchen.__version__}", "PATH": PATH})
    assert r.returncode != 0 and "install.sh" in r.stdout


@posix
def test_release_notes_come_from_the_changelog_section(tmp_path):
    """The release step cuts CHANGELOG.md's `## <version> (...)` section: run its notes half on the real changelog."""
    wf = yaml.safe_load(RELEASE)
    step = next(s for s in wf["jobs"]["github-release"]["steps"] if "CHANGELOG.md" in s.get("run", ""))
    script = step["run"].split("gh release create")[0]
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    version = re.search(r"^## (\d+\.\d+\.\d+) ", text, re.M)[1]
    r = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=ROOT, capture_output=True, text=True,
                       env={"GITHUB_REF_NAME": f"v{version}", "RUNNER_TEMP": str(tmp_path), "PATH": PATH})
    assert r.returncode == 0, r.stdout + r.stderr
    notes = (tmp_path / "notes.md").read_text()
    assert notes.strip() and "\n## " not in "\n" + notes
    assert notes.strip().splitlines()[0] == text.split(f"## {version} ")[1].split("\n", 2)[2].strip().splitlines()[0]
    r = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=ROOT, capture_output=True, text=True,
                       env={"GITHUB_REF_NAME": "v9.9.9", "RUNNER_TEMP": str(tmp_path), "PATH": PATH})
    assert r.returncode != 0


def test_pyproject_metadata():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert meta["readme"] == "README.md"
    assert meta["urls"] == {"Homepage": REPO, "Source": REPO, "Changelog": f"{REPO}/blob/main/CHANGELOG.md",
                            "Issues": f"{REPO}/issues", "Documentation": "https://datakitchen.github.io/dockitchen/"}
    assert "Programming Language :: Python :: 3.11" in meta["classifiers"]
    assert meta["authors"] == [{"name": "DocKitchen contributors"}]


def test_readme_starts_with_the_laptop_install():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    first = re.search(r"^## (.+)$", text, re.M)[1]
    assert first == "Try it in five minutes"
    assert ("curl -LsSf https://github.com/DataKitchen/dockitchen/releases/latest/download/install.sh | sh") in text
    assert ('powershell -ExecutionPolicy ByPass -c "irm '
            'https://github.com/DataKitchen/dockitchen/releases/latest/download/install.ps1 | iex"') in text
    assert "dockitchen start" in text and "\u2014" not in text


def wheel_build(tmp_path: Path) -> Path:
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT)], check=True,
                   capture_output=True)
    return next(tmp_path.glob("dockitchen-*.whl"))


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
def test_wheel_metadata_and_data(tmp_path):
    whl = wheel_build(tmp_path)
    with zipfile.ZipFile(whl) as z:
        names = z.namelist()
        meta = z.read(next(n for n in names if n.endswith(".dist-info/METADATA"))).decode()
    assert f"Project-URL: Source, {REPO}" in meta
    assert "Try it in five minutes" in meta              # the README is the long description
    assert any(n.startswith("dockitchen/data/starter/") for n in names)
