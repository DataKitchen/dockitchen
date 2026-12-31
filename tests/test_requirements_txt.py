"""requirements.txt (0.7.3): uv.lock exported for dependency scanners such as Snyk, which cannot read uv.lock. It must
say what uv.lock says, or the scanners check the wrong versions."""
import importlib.util
import shutil
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
REQS = ROOT / "requirements.txt"


def _script():
    spec = importlib.util.spec_from_file_location("export_requirements", ROOT / "scripts" / "export_requirements.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_it_says_it_is_generated_and_how_to_regenerate():
    head = REQS.read_text(encoding="utf-8").splitlines()[:4]
    assert all(ln.startswith("#") for ln in head)
    assert "GENERATED from uv.lock" in head[0] and "scanners only" in head[0]
    assert "uv run python scripts/export_requirements.py" in head[3]


def test_every_line_is_a_pinned_requirement():
    lines = [ln for ln in REQS.read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
    assert lines and all("==" in ln.split(";")[0] for ln in lines), [ln for ln in lines if "==" not in ln]
    names = {ln.split("==")[0] for ln in lines}
    assert {"fastapi", "mcp", "cryptography", "anthropic", "litellm"} <= names     # runtime and the extras
    assert "dockitchen" not in names and "pytest" not in names                       # not itself, not the dev group
    assert not any("--hash" in ln or ln.startswith(("-e", ".")) for ln in lines)


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
def test_it_matches_uv_lock():
    mod = _script()
    assert REQS.read_text(encoding="utf-8") == mod.render(), (
        f"requirements.txt is out of date with uv.lock: run `{mod.COMMAND}` and commit the result")


def test_snyk_uses_the_lowest_python_we_support():
    """Snyk resolves requirements.txt with this version; an older one cannot install the pinned packages."""
    snyk = yaml.safe_load((ROOT / ".snyk").read_text(encoding="utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["requires-python"] == ">=" + snyk["language-settings"]["python"]
