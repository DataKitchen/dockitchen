"""Fixtures for the perf tests (0.7.1): the JSON report, the thresholds, the workspaces and the servers.

Every test here is marked `perf` and only collected when asked for (tests/conftest.py). Each records its numbers with
`perf.record(name, value, unit)` and checks the ones that have a threshold with `perf.check(...)`: every number is
written to the report (`--perf-report PATH`, or $DOCKITCHEN_PERF_REPORT) first, then the test fails on any over its
threshold (tests/perf/thresholds.yaml, times $DOCKITCHEN_PERF_FACTOR)."""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import time
from pathlib import Path

import pytest
import yaml

from app.browser import _chromium, page  # noqa: F401 - fixtures (the workspace-load test's browser)

from .workspace import build_perf_ws

HERE = Path(__file__).resolve().parent
THRESHOLDS = HERE / "thresholds.yaml"


def thresholds() -> dict:
    return yaml.safe_load(THRESHOLDS.read_text(encoding="utf-8"))["metrics"]


def factor() -> float:
    return float(os.environ.get("DOCKITCHEN_PERF_FACTOR") or 1)


class Perf:
    """One test's numbers: `record` keeps one, `check` keeps one and compares it with its threshold, `done` (the
    fixture's teardown) writes them to the report and fails the test on any over its limit."""

    def __init__(self, test: str, report: Path | None):
        self.test, self.report = test, report
        self.numbers: dict[str, dict] = {}
        self.over: list[str] = []
        self.limits = thresholds()

    def record(self, name: str, value, unit: str = "", **extra) -> None:
        self.numbers[name] = {"value": round(value, 4) if isinstance(value, float) else value, "unit": unit, **extra}
        print(f"perf {name} = {value:.4g} {unit}" if isinstance(value, float) else f"perf {name} = {value} {unit}")

    def check(self, name: str, value, unit: str = "", **extra) -> None:
        """Record `value` and compare it with its threshold: `max` (a time, a count: higher is worse, and scaled up by
        the factor) or `min` (a rate: lower is worse, scaled down by it). `scales: false` keeps the limit as written
        (a share of a core, a count that does not depend on the machine)."""
        limit = self.limits.get(name)
        assert limit is not None, f"{name} has no threshold in {THRESHOLDS.name}"
        f = factor() if limit.get("scales", True) else 1
        if "max" in limit:
            top = limit["max"] * f
            self.record(name, value, unit, max=top, **extra)
            if value > top:
                self.over.append(f"{name} = {value:.4g} {unit}, over its threshold {top:.4g}")
        else:
            bottom = limit["min"] / f
            self.record(name, value, unit, min=bottom, **extra)
            if value < bottom:
                self.over.append(f"{name} = {value:.4g} {unit}, under its threshold {bottom:.4g}")

    def done(self) -> None:
        if self.report is not None:
            write_report(self.report, self.test, self.numbers)
        assert not self.over, "slower than the thresholds:\n  " + "\n  ".join(self.over)


def machine() -> dict:
    return {"system": platform.system(), "release": platform.release(), "machine": platform.machine(),
            "processor": platform.processor(), "cpus": os.cpu_count(), "python": sys.version.split()[0]}


def write_report(path: Path, test: str, numbers: dict) -> None:
    """Add one test's numbers to the report at `path` (made with the machine's description when new)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("machine", machine())
    data.setdefault("started", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    data["factor"] = factor()
    if hasattr(os, "getloadavg"):       # a busy machine's numbers say so: the load when the report began, and now
        data.setdefault("load_start", [round(x, 1) for x in os.getloadavg()])
        data["load_end"] = [round(x, 1) for x in os.getloadavg()]
    data.setdefault("tests", {})[test] = numbers
    data["metrics"] = {k: v for t in data["tests"].values() for k, v in t.items()}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


@pytest.fixture
def perf(request):
    opt = request.config.getoption("--perf-report")
    p = Perf(request.node.name, Path(opt).resolve() if opt else None)
    yield p
    p.done()


# ---- workspaces: built once per run, copied for a test that writes ----

@pytest.fixture(scope="session")
def perf_ws(tmp_path_factory):
    """`perf_ws(n, sources=None)`: the perf workspace with `n` copied documents, built once per (n, sources)."""
    built: dict = {}

    def get(n: int, sources: tuple[str, ...] | None = None):
        key = (n, sources)
        if key not in built:
            built[key] = build_perf_ws(tmp_path_factory.mktemp(f"perfws{n}"), n, sources)
        return built[key]
    return get


@pytest.fixture
def ws_copy(perf_ws, tmp_path):
    """`ws_copy(n, sources=None)`: a fresh copy of that workspace for this test (its root)."""
    def get(n: int, sources: tuple[str, ...] | None = None) -> Path:
        src = perf_ws(n, sources).root
        to = tmp_path / f"ws{n}"
        shutil.copytree(src, to, symlinks=True)
        return to
    return get


@pytest.fixture
def responses(tmp_path):
    """The fake backend's answers file for the servers this test starts (empty until the test fills it)."""
    f = tmp_path / "responses.json"
    f.write_text("[]")
    return f
