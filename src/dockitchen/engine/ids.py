"""Step and run ids (Step 2.1): who made a step and when, so two people never pick the same id.

A new step id is `s<yymmddHHMMSS>-<user>` (UTC), e.g. `s261211142233-gil`. A step made before 0.0.6 keeps its
`sNNN` id; nothing is ever renamed. Every sort, max and comparison of step ids goes through `order_key`:

    seed  <  s001 < s014 < s999 < s1000  <  s261211142233-gil < s261211142234-chris

so the old steps come first, in number order, and the new ones after them in time order. A new id always sorts after
every step the document has, so the display labels (`labels`: 1, 2, 3 in that order) never change when a step is
added, whichever branch it is added under.

A new run is `<n>-<user>-<yymmddHHMMSS>`, e.g. `3-chris-261211142233`, beside the old `001`, `002`; `run_order_key`
orders both by the leading number. `step@3`, `step@003` and `step@3-chris-261211142233` all name a run.

This is the only module that parses ids: the canvas page's twin (`STEP_RE` in flow_canvas.html) is tested to match.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Optional

SEED = "seed"
STEP_RE = r"s(?:\d{12}-[a-z0-9]{1,16}|\d{3,})"
RUN_RE = r"(?:\d+-[a-z0-9]{1,16}-\d{12}|\d+)"
STAMP = "%y%m%d%H%M%S"

_STEP = re.compile(rf"{STEP_RE}")
_NEW = re.compile(r"s(\d{12})-([a-z0-9]{1,16})")
_OLD = re.compile(r"s(\d{3,})")
_RUN = re.compile(RUN_RE)
_RUN_NUM = re.compile(r"(\d+)")
STEP_PREFIX = re.compile(rf"^({STEP_RE})-")     # a canvas node id `<step>-<what>` -> the step


def is_step_id(value: str) -> bool:
    return bool(_STEP.fullmatch(str(value or "")))


def is_new_id(value: str) -> bool:
    return bool(_NEW.fullmatch(str(value or "")))


def step_of(node_id: str) -> Optional[str]:
    """`s014-out` -> `s014`, `s261211142233-gil-out` -> `s261211142233-gil`; None for anything else."""
    m = STEP_PREFIX.match(str(node_id or ""))
    return m.group(1) if m else None


def order_key(step_id: str) -> tuple:
    """(-1,) seed; (0, n) sNNN; (1, stamp, user) a new id; (2, id) anything else (after every step)."""
    s = str(step_id or "")
    if s == SEED:
        return (-1,)
    m = _OLD.fullmatch(s)
    if m:
        return (0, int(m.group(1)))
    m = _NEW.fullmatch(s)
    if m:
        return (1, m.group(1), m.group(2))
    return (2, s)


def sort_ids(ids) -> list[str]:
    return sorted(ids, key=order_key)


def latest(ids, default: str = SEED) -> str:
    ids = list(ids)
    return max(ids, key=order_key) if ids else default


def _user(user: Optional[str]) -> str:
    if user is None:
        from dockitchen.identity import user as who
        user = who()
    from dockitchen.identity import normalize
    return normalize(user) or "user"


def _now(now: Optional[dt.datetime]) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    if now.tzinfo is not None:
        now = now.astimezone(dt.timezone.utc)
    return now.replace(microsecond=0)


def _taken(doc: str) -> set[str]:
    """Every step id the document has or had: its step files and its build folders (a deleted step's runs stay)."""
    from dockitchen.engine.config import doc_paths
    p = doc_paths(doc)
    out = set()
    if p.steps_dir.is_dir():
        for f in p.steps_dir.glob("s*.md"):
            sid = step_of(f.stem + "-")
            if sid:
                out.add(sid)
    if p.build.is_dir():
        out |= {d.name for d in p.build.iterdir() if d.is_dir() and is_step_id(d.name)}
    return out


def new_step_id(doc: str, user: Optional[str] = None, now: Optional[dt.datetime] = None) -> str:
    """`s<yymmddHHMMSS>-<user>` in UTC. A second is added until the id is free and sorts after every id the document
    has (two steps in one second, or a clock behind the newest step, never collide or sort earlier)."""
    who, t = _user(user), _now(now)
    taken = _taken(doc)
    top = max((order_key(i) for i in taken), default=order_key(SEED))
    while True:
        sid = f"s{t.strftime(STAMP)}-{who}"
        if sid not in taken and order_key(sid) > top:
            return sid
        t += dt.timedelta(seconds=1)


def run_number(run: str) -> int:
    m = _RUN_NUM.match(str(run or ""))
    return int(m.group(1)) if m else 0


def run_order_key(run) -> tuple:
    """A run folder (or its name) in run order: by its leading number, old `003` and new `3-chris-…` alike."""
    name = run.name if isinstance(run, Path) else str(run)
    return (run_number(name), name)


def is_run_id(value: str) -> bool:
    return bool(_RUN.fullmatch(str(value or "")))


def new_run_id(doc: str, step_id: str, user: Optional[str] = None, now: Optional[dt.datetime] = None) -> str:
    """`<n>-<user>-<yymmddHHMMSS>`: n is one more than the step's highest run number."""
    from dockitchen.engine.config import doc_paths
    runs = doc_paths(doc).build / step_id / "runs"
    nums = [run_number(p.name) for p in runs.iterdir() if p.is_dir()] if runs.is_dir() else []
    return f"{max(nums, default=0) + 1}-{_user(user)}-{_now(now).strftime(STAMP)}"


def run_ref(run: str) -> str:
    """A run as a `step@run` ref names it: a bare number is padded to the old form (`3` -> `003`; find_run also finds
    the new run with that number); a full run name stays."""
    return f"{int(run):03d}" if _RUN_NUM.fullmatch(run) else run


def find_run(runs_dir: Path, run: str) -> Optional[Path]:
    """The run folder `run` names: its exact name, else the run with that number (`3` finds `003` or `3-chris-…`)."""
    if not run or not runs_dir.is_dir():
        return None
    exact = runs_dir / run
    if exact.is_dir():
        return exact
    if _RUN_NUM.fullmatch(run):
        n = int(run)
        hits = sorted((p for p in runs_dir.iterdir() if p.is_dir() and run_number(p.name) == n), key=run_order_key)
        return hits[0] if hits else None
    return None


def labels(doc_or_ids) -> dict[str, str]:
    """{step id: "1".."N"} in `order_key` order (creation order), for display. Takes a document name or the ids."""
    if isinstance(doc_or_ids, str):
        from dockitchen.engine.steps import list_steps
        ids = [s.id for s in list_steps(doc_or_ids)]
    else:
        ids = list(doc_or_ids)
    return {sid: str(i) for i, sid in enumerate(sort_ids(set(ids) - {SEED}), 1)}
