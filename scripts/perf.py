"""Run the perf tests (tests/perf) and print their numbers as a table (0.7.1). Run it before a release.

    uv run python scripts/perf.py                                  # every perf test; the report in perf-report.json
    uv run python scripts/perf.py --report out.json --compare old.json      # and flag what got slower than old.json
    uv run python scripts/perf.py --show out.json --compare old.json        # only print a report (no run)
    uv run python scripts/perf.py -k documents                     # extra arguments go to pytest

The tests start real `dockitchen serve` processes on this machine with the fake model (no key, no network) and check
each number against tests/perf/thresholds.yaml, times $DOCKITCHEN_PERF_FACTOR (default 1; CI's runners use more). They
run one at a time: a perf test never shares the machine with another. `--compare` flags every number more than
`--regress` percent (default 25) worse than the same number in the older report: higher is worse for a time or a
count, lower for a rate (the thresholds file's `min` entries). Exit 1 when a test failed or, with `--compare`, a
number regressed; else 0.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
THRESHOLDS = ROOT / "tests" / "perf" / "thresholds.yaml"


def higher_is_better(name: str, limits: dict) -> bool:
    return "min" in limits.get(name, {})


def fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.3f}" if abs(v) < 100 else f"{v:.1f}"
    return str(v)


def table(report: dict, old: dict | None, regress: float) -> tuple[str, list[str]]:
    """The report as lines of text, and the names of the numbers that regressed against `old`."""
    limits = yaml.safe_load(THRESHOLDS.read_text(encoding="utf-8"))["metrics"]
    rows, worse = [], []
    for name, m in sorted(report.get("metrics", {}).items()):
        value = m.get("value")
        limit = m.get("max", m.get("min"))
        mark = ""
        if limit is not None:
            ok = value >= limit if "min" in m else value <= limit
            mark = "ok" if ok else "OVER"
        then = change = ""
        if old is not None and name in old.get("metrics", {}):
            prev = old["metrics"][name].get("value")
            then = fmt(prev)
            if isinstance(prev, (int, float)) and isinstance(value, (int, float)) and prev:
                pct = (value - prev) / abs(prev) * 100
                change = f"{pct:+.0f}%"
                bad = -pct if higher_is_better(name, limits) else pct
                if bad > regress and abs(value - prev) > 0.01:      # a hundredth of a second (or one call) is noise
                    worse.append(name)
                    change += " SLOWER"
        rows.append((name, fmt(value), m.get("unit", ""), fmt(limit) if limit is not None else "", mark, then, change))
    head = ("number", "value", "unit", "limit", "", "before", "change")
    widths = [max(len(str(r[i])) for r in [head, *rows]) for i in range(len(head))]
    lines = ["  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in [head, *rows]]
    machine = report.get("machine", {})
    lines.append("")
    lines.append(f"machine: {machine.get('system')} {machine.get('machine')} {machine.get('processor') or ''}, "
                 f"{machine.get('cpus')} cpus, Python {machine.get('python')}; factor {report.get('factor', 1)}"
                 + (f"; load average {report['load_start'][0]} at the start, {report['load_end'][0]} at the end"
                    if report.get("load_start") and report.get("load_end") else ""))
    return "\n".join(lines), worse


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--report", default="perf-report.json", help="where the run writes its numbers (JSON)")
    ap.add_argument("--compare", metavar="OLD", help="an earlier report to compare with")
    ap.add_argument("--regress", type=float, default=25.0, help="percent worse that counts as a regression (25)")
    ap.add_argument("--show", metavar="REPORT", help="only print this report (no run)")
    args, rest = ap.parse_known_args(argv)
    code = 0
    if args.show:
        report_path = Path(args.show)
    else:
        report_path = Path(args.report).resolve()
        report_path.unlink(missing_ok=True)
        cmd = [sys.executable, "-m", "pytest", "-m", "perf", "-p", "no:cacheprovider", "-p", "no:xdist", "-q", "-rfE",
               "--timeout=1200", f"--perf-report={report_path}", "tests/perf", *rest]
        print("$ " + " ".join(cmd), flush=True)
        code = subprocess.run(cmd, cwd=ROOT, env={**os.environ}).returncode
        if not report_path.is_file():
            print("the run wrote no report", file=sys.stderr)
            return code or 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    old = json.loads(Path(args.compare).read_text(encoding="utf-8")) if args.compare else None
    text, worse = table(report, old, args.regress)
    print()
    print(text)
    if worse:
        print(f"\n{len(worse)} number(s) more than {args.regress:.0f}% worse than {args.compare}: " + ", ".join(worse))
        code = code or 1
    return code


if __name__ == "__main__":
    sys.exit(main())
