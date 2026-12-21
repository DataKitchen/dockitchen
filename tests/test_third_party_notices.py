"""THIRD_PARTY_NOTICES.md names every runtime dependency in uv.lock at its locked version, and what is copied in."""
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"


def _script():
    spec = importlib.util.spec_from_file_location("build_third_party_notices",
                                                  ROOT / "scripts" / "build_third_party_notices.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rows() -> dict[str, tuple[str, str, str]]:
    rows = {}
    for m in re.finditer(r"^\| ([a-z0-9][a-z0-9-]*) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", NOTICES.read_text(), re.M):
        rows[m.group(1)] = (m.group(2).strip(), m.group(3).strip(), m.group(4).strip())
    return rows


def test_every_runtime_dependency_is_listed_at_its_locked_version():
    versions, groups = _script().runtime_sets()
    assert {"fastapi", "mcp", "pixeltable-pgserver", "sqlalchemy"} <= groups[""]
    assert "anthropic" in groups["anthropic"] and "litellm" in groups["litellm"]
    rows = _rows()
    missing = sorted(set(versions) - set(rows))
    assert not missing, f"runtime dependencies missing from {NOTICES.name}: {missing}"
    wrong = sorted(n for n, v in versions.items() if rows[n][0] != v)
    assert not wrong, f"listed at a version uv.lock does not hold: {wrong}; rerun the script"
    unknown = sorted(set(rows) - set(versions))
    assert not unknown, f"rows for packages that are not runtime dependencies: {unknown}"
    assert all(lic and url.startswith("https://") for _, lic, url in rows.values())


def test_copied_code_and_data_are_named():
    text = NOTICES.read_text()
    for word in ("DataOps TestGen", "TestGen Enterprise", "server/pat.py", "PostgreSQL License",
                 "common-passwords.txt", "SecLists"):
        assert word in text, f"{NOTICES.name} does not name {word}"
    ported = sorted(p.relative_to(ROOT / "src" / "dockitchen").as_posix() for p in (ROOT / "src").rglob("*.py")
                    if p.read_text().startswith("# Ported from dataops-testgen"))
    assert ported, "no ported files found"
    missing = [p for p in ported if f"`{p}`" not in text]
    assert not missing, f"ported files not named in {NOTICES.name}: {missing}"


def test_notices_ship_in_the_wheel_beside_notice():
    import tomllib
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert {"LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"} <= set(project["license-files"])
    assert (ROOT / "NOTICE").is_file()
