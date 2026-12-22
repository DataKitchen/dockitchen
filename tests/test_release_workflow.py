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
    assert pypi["needs"] == "build"
    assert any(s.get("uses") == "pypa/gh-action-pypi-publish@release/v1" for s in pypi["steps"])
    for s in pypi["steps"]:
        if s.get("uses", "").startswith("pypa/"):
            assert not set(s.get("with", {})) & {"password", "user", "repository-url"}
    assert "password" not in RELEASE and "secrets.PYPI" not in RELEASE
    assert "install/install.sh" in RELEASE and "install/install.ps1" in RELEASE


def test_release_workflow_jobs_in_order_and_least_privilege():
    wf = yaml.safe_load(RELEASE)
    assert wf["permissions"] == {"contents": "read"}
    jobs = wf["jobs"]
    assert set(jobs) == {"build", "pypi", "github-release"}
    assert "permissions" not in jobs["build"] or "id-token" not in jobs["build"]["permissions"]
    assert jobs["github-release"]["needs"] == "pypi"
    assert jobs["github-release"]["permissions"] == {"contents": "write"}
    build = "\n".join(str(s) for s in jobs["build"]["steps"])
    assert "astral-sh/setup-uv" in build and "uv build" in build and "upload-artifact" in build
    assert "GITHUB_REF_NAME" in build          # the tag must equal v + project.version
    release = "\n".join(str(s) for s in jobs["github-release"]["steps"])
    assert 'gh release create "$GITHUB_REF_NAME"' in release and "--verify-tag" in release
    assert "--notes-file" in release and "CHANGELOG.md" in release and "dist/*" in release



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
    release = "\n".join(s.get("run", "") for s in jobs["github-release"]["steps"])
    assert "sha256sum" in release
    create = release[release.index("gh release create"):]
    assert "sbom/*" in create and "SHA256SUMS" in create
    assert jobs["github-release"]["permissions"] == {"contents": "write"}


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
