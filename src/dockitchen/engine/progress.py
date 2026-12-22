"""Job progress (Step 2.5, Design call 13): one stderr line per model call, for a background job to count.

A job's worker runs its calls with `DOCKITCHEN_PROGRESS=1`; after each model call returns, the runner calls
`model_call_done(seconds)`, which writes `dockitchen-progress: call done <seconds>` to stderr (the job's log.txt).
Anywhere else (a person at a terminal, a test, check-replay) it writes nothing. The line goes straight to the
process's stderr (file descriptor 2), not through `sys.stderr`, so `--json` never takes it for a command's error
line or a warning; nothing it writes is recorded in a step, a run or a prompt.

Before a model call, `phase(kind, text)` writes `dockitchen-progress: phase <kind> <text>`: what the job is doing in
plain words ("Reviewing (2 of 3)", "Choosing points", "Applying 4 points"), which job status shows (0.6.0). `kind` is
one word (review, meta, apply, draft, revise, score, judge): status leaves the time left out while an `apply` runs.
"""
from __future__ import annotations

import os

ENV = "DOCKITCHEN_PROGRESS"
PREFIX = "dockitchen-progress: call done "
PHASE = "dockitchen-progress: phase "


def model_call_done(seconds: float) -> None:
    """Say that one model call finished after `seconds`, when DOCKITCHEN_PROGRESS=1. Never raises."""
    if os.environ.get(ENV) != "1":
        return
    try:
        os.write(2, f"{PREFIX}{max(0.0, float(seconds)):.1f}\n".encode("ascii"))
    except (OSError, TypeError, ValueError):
        pass


def phase(kind: str, text: str) -> None:
    """Say what the next model call is for, when DOCKITCHEN_PROGRESS=1. Never raises."""
    if os.environ.get(ENV) != "1":
        return
    try:
        line = " ".join(f"{kind} {text}".split())
        os.write(2, f"{PHASE}{line}\n".encode("utf-8", errors="replace"))
    except (OSError, TypeError, ValueError):
        pass
