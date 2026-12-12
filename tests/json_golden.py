"""Record the golden `--json` outputs of the commands that had one before Step 2.4 (json_cases.NATIVE_CASES).

    uv run python tests/json_golden.py record

builds the case workspace in a temporary folder, runs each command and writes tests/fixtures/json_golden/<name>.json
(the name with spaces as dashes) with this machine's folders and the version replaced (json_cases.neutral). Record
only on the code whose output is to be pinned; test_json_compat.py checks every later build against these files."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import json_cases  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "json_golden"


def golden_file(name: str) -> Path:
    return GOLDEN / f"{name.replace(' ', '-')}.json"


def record() -> None:
    GOLDEN.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dockitchen-golden-") as tmp:
        f = json_cases.build(Path(tmp))
        for name in json_cases.NATIVE_CASES:
            argv = json_cases.CASES[name](f)
            if name in json_cases.FLAG_DROPPED:
                argv = [a for a in argv if a != "--json"]
            code, out, err = json_cases.run_json(argv, f.env, f.root)
            if code not in (0, 1):
                raise SystemExit(f"{name}: exit {code}\n{out}{err}")
            golden_file(name).write_text(json_cases.neutral(out, f), encoding="utf-8", newline="")
            print(f"{name}: exit {code}, {len(out)} characters")


if __name__ == "__main__":
    if sys.argv[1:] != ["record"]:
        raise SystemExit("usage: python tests/json_golden.py record")
    record()
