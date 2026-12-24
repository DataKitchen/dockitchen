"""The trust prompt's API (Step 2.5, Task 8; Design call 10).

    GET  /api/trust/pending     {pending: [{sha256, kind, name, path, source, preview, asked_at, job}]}
    POST /api/trust/approve     {sha256: [<sha256>, ...], job?: <id>} -> {approved: [<sha256>...], job: <id>|null}

`pending` is what this workspace refused (`.dockitchen/trust/pending/`), each shown as it is on disk now (kind, path,
preview read again; a record whose file is gone or changed since is left out: the next run asks again), each with the job that asked for it
when there is one (the job whose worker ran the refused command, in any state, if it had started by the time the code
was asked for and was running then: the record is written before that job ends, and an old job's pid may be reused; else the newest failed job that ended after it was
asked and whose error says `unapproved code`). Approving takes only items that are pending now, each with the sha256
it was recorded with: a file that changed since gets 409 "the file changed; look again" and nothing is approved. The
approval is `dockitchen trust approve --sha ... --yes`, run as a command like every write. With `job` (it must be
the job of one of the items, else 400), the steps that job added and did not run are dropped, and its calls start
again as a new job; a restart that would be refused (that job, or another, still running on the document: 409) drops
nothing.

The `trust` watcher polls the pending folder and sends `trust {pending: <count>}` when it changes.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from dockitchen import jobs, trust
from dockitchen.app import bridge, watch
from dockitchen.app.routes import ApiError, Request, route

SHA = re.compile(r"[0-9a-f]{64}")
MAX_ITEMS = 500


def _live_at(job: dict, asked: float | None) -> bool:
    """The job had started by the time the code was asked for and had not ended before it: running now, or ended at
    or after `asked`. Job folders are kept, so an old job's pid may be today's worker's or shell's (pid reuse)."""
    started = jobs._parse_time(job.get("started_at"))
    if asked is None or started is None or started > asked:
        return False
    if job.get("status") in jobs.LIVE:
        return True
    finished = jobs._parse_time(job.get("finished_at"))
    return finished is not None and finished >= asked


def _job_for(root: Path, rec: dict, all_jobs: list[dict]) -> str | None:
    asked_t = jobs._parse_time(rec.get("asked_at"))
    for j in all_jobs:          # the job whose worker ran the refused command: still running while it ends
        if rec.get("job") and j.get("id") == rec.get("job") and _live_at(j, asked_t):
            return j["id"]
        if rec.get("ppid") and j.get("pid") == rec.get("ppid") and _live_at(j, asked_t):
            return j["id"]
    asked = str(rec.get("asked_at") or "")
    for j in (j for j in all_jobs if j.get("status") == "failed"):        # newest first
        if str(j.get("finished_at") or "") >= asked and "unapproved code" in str(j.get("error") or ""):
            return j["id"]
    return None


def _jobs(root: Path) -> list[dict]:
    d = root / jobs.DIR
    out = []
    for f in d.glob("*/job.json") if d.is_dir() else []:
        try:
            job = json.loads(f.read_text(encoding="utf-8"))
            if not jobs.ID_RE.fullmatch(str(job.get("id"))):
                continue
            res = f.with_name("result.json")
            job["error"] = json.loads(res.read_text(encoding="utf-8")).get("error") if res.is_file() else None
            out.append(job)
        except (OSError, ValueError, AttributeError):
            continue
    return sorted(out, key=lambda j: str(j.get("finished_at") or ""), reverse=True)


@route("GET", "/api/trust/pending")
def pending(req: Request) -> dict:
    with bridge.reads():
        root = bridge.root()
        recs = trust.pending_records(root)
        found = _jobs(root) if recs else []
        out = []
        for rec in recs:
            item = trust.current(rec)       # what is on disk now, never the record's own words
            if item is None or item.sha256 != rec.get("sha256"):
                continue                    # gone or changed since it was asked for: the next run asks again
            out.append({"sha256": item.sha256, "kind": item.kind, "name": item.name, "path": item.path,
                        "source": item.source, "preview": item.preview, "asked_at": rec.get("asked_at"),
                        "job": _job_for(root, rec, found)})
    return {"pending": out}


def _shas(body) -> list[str]:
    shas = (body or {}).get("sha256") if isinstance(body, dict) else None
    if not isinstance(shas, list) or not shas or len(shas) > MAX_ITEMS:
        raise ApiError(400, "sha256 is a list of the pending items' sha256")
    if not all(isinstance(s, str) and SHA.fullmatch(s) for s in shas):
        raise ApiError(400, "sha256 is not valid")
    return list(dict.fromkeys(shas))


END_WAIT = 120.0       # seconds a refused job may take to end: its command has already exited 2, but a draft
                       # job first takes back the steps it added (jobs._take_back), one git commit each


def _ended(job_id: str, root: Path) -> bool:
    """Wait for the job to end. The refusal is recorded before the command exits and the worker marks the job
    failed, so a person can say Run it while the refused job is still ending; its restart waits for that, on the
    job's own status (never a pid)."""
    deadline = time.monotonic() + END_WAIT
    while True:
        try:
            if jobs.status(job_id, root)["status"] not in jobs.LIVE:
                return True
        except jobs.JobError:
            return True             # gone: _restart says so
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _undo(root: Path, job: dict) -> None:
    """Drop each step the refused job added whose run did not finish (newest first), as a cancel does, so its calls
    start again on the document as it was: its `add` would otherwise hang a second step off the first, unrun one
    ("parent ... has not run"). Each drop is `dockitchen drop`, a command like every write (Task 16)."""
    doc = job.get("doc")
    if not doc:
        return
    present = set(jobs.step_ids(root, doc))
    for step in reversed([s for s in job.get("added_steps") or [] if isinstance(s, str)]):
        if step in present and not jobs._run_finished(root, doc, step):
            err = jobs._drop(root, doc, step)
            if err:
                raise ApiError(409, f"could not drop {step}, which the refused job added: {err}")


def _restart(root: Path, job_id: str) -> str:
    """Start the calls of the finished job `job_id` again, with its files, as a new job."""
    d = root / jobs.DIR / job_id
    try:
        job = json.loads((d / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiError(404, f"no job {job_id}") from None
    if not _ended(job_id, root):
        raise ApiError(409, f"job {job_id} is still running", job=job_id)
    doc = job.get("doc")
    live = jobs._live_on(root / jobs.DIR, doc) if doc else None
    if live:                            # the start would be refused: say so before a step is dropped
        raise ApiError(409, f"job {live} is still running on {doc}", job=live)
    _undo(root, jobs._load(d))          # as it ended: the steps it added by then
    files = {}
    for f in sorted((d / "files").iterdir()) if (d / "files").is_dir() else []:
        if f.is_file() and jobs._plain_name(f.name):
            files[f.name] = f.read_text(encoding="utf-8")
    # a person's mark comes only from the stored job: an agent's publish stays an agent's, whoever presses the button
    return bridge.start_job(str(job.get("tool") or "app"), job.get("doc"), job.get("calls"), files,
                            job.get("estimate_calls"), person=job.get("person") is True)["job"]


@route("POST", "/api/trust/approve")
def approve(req: Request) -> dict:
    shas = _shas(req.body)
    job = (req.body or {}).get("job")
    if job is not None:
        bridge.check("job", job)
    with bridge.reads():
        root = bridge.root()
        recs = {r["sha256"]: r for r in trust.pending_records(root)}
        for sha in shas:
            rec = recs.get(sha)
            if rec is None:
                raise ApiError(400, "that code is not waiting for approval; reload the list", sha256=sha)
            now = trust.current(rec)
            if now is None or now.sha256 != sha:
                raise ApiError(409, "the file changed; look again", sha256=sha)
        if job is not None:             # only the job that asked for this code starts again (and loses its steps)
            found = _jobs(root)
            if job not in {_job_for(root, recs[sha], found) for sha in shas}:
                raise ApiError(400, "that job did not ask for this code", job=job)
    argv = ["trust", "approve"]
    for sha in shas:
        argv += ["--sha", sha]
    bridge.run_cli([*argv, "--yes"])
    return {"approved": shas, "job": _restart(root, job) if job else None}


def _scan() -> tuple:
    d = trust.pending_dir(bridge.root())
    if not d.is_dir():
        return ()
    return tuple(sorted((f.name, f.stat().st_mtime_ns) for f in d.glob("*.json")))


def _changed(old, new) -> list[tuple[str, dict]]:
    return [("trust", {"pending": len(new)})]


watch.register("trust", _scan, _changed, every=1.0)
