"""Step 2.6, Task 4: the Python floor is 3.11 and the server dependencies sit at TestGen's pins."""
from __future__ import annotations

import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

SERVER_PINS = [
    "fastapi==0.135.1",
    "uvicorn==0.41.0",
    "authlib~=1.9.5",
    "bcrypt==5.0.0",
    "PyJWT==2.15.1",
    "sqlalchemy==2.0.48",
    "psycopg2-binary==2.9.11",
    "mcp==1.30.0",
    "pixeltable-pgserver>=0.6.0,<0.7.0",
]


def test_requires_python_311_and_server_pins():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["requires-python"] == ">=3.11"
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    entries = ci["jobs"]["test"]["strategy"]["matrix"]["include"]
    assert [e["python"] for e in entries if e["os"] == "ubuntu-latest"] == ["3.11"]
    deps = project["project"]["dependencies"]
    for pin in SERVER_PINS:
        assert pin in deps, pin
    assert "mcp>=2.3.0" not in project["dependency-groups"]["dev"]
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "DataKitchen DataOps TestGen, Copyright 2024 DataKitchen, Inc." in notice
