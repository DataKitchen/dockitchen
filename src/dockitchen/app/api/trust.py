"""The trust prompt's API (Step 2.5, Task 8; Design call 10).

    GET  /api/trust/pending     {pending: [{sha256, kind, name, path, source, preview, asked_at, job}]}
    POST /api/trust/approve     {sha256: [<sha256>, ...], job?: <id>} -> {approved: [<sha256>...], job: <id>|null}

`pending` is what this workspace refused (`.dockitchen/trust/pending/`), each shown as it is on disk now (kind, path,
preview read again; a record whose file is gone or changed since is left out: the next run asks again), each with the failed job that asked for it
when there is one (the job whose worker ran the refused command, else the newest failed job that ended after it was
asked and whose error says `unapproved code`). Approving takes only items that are pending now, each with the sha256
it was recorded with: a file that changed since gets 409 "the file changed; look again" and nothing is approved. The
approval is `dockitchen trust approve --sha ... --yes`, run as a command like every write. With `job`, the same job's
calls start again as a new job.

The `trust` watcher polls the pending folder and sends `trust {pending: <count>}` when it changes.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from dockitchen import jobs, trust
from dockitchen.app import bridge, watch
from dockitchen.app.routes import ApiError, Request, route

SHA = re.compile(r"[0-9a-f]{64}")
MAX_ITEMS = 500


def _job_for(root: Path, rec: dict, failed: list[dict]) -> str | None:
    for j in failed:
        if rec.get("ppid") and j.get("pid") == rec.get("ppid"):
            return j["id"]
    asked = str(rec.get("asked_at") or "")
    for j in failed:                    # newest first
        if str(j.get("finished_at") or "") >= asked and "unapproved code" in str(j.get("error") or ""):
            return j["id"]
    return None


def _failed_jobs(root: Path) -> list[dict]:
    d = root / jobs.DIR
    out = []
    for f in d.glob("*/job.json") if d.is_dir() else []:
        try:
            job = json.loads(f.read_text(encoding="utf-8"))
            if job.get("status") != "failed" or not jobs.ID_RE.fullmatch(str(job.get("id"))):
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
        failed = _failed_jobs(root) if recs else []
        out = []
        for rec in recs:
            item = trust.current(rec)       # what is on disk now, never the record's own words
            if item is None or item.sha256 != rec.get("sha256"):
                continue                    # gone or changed since it was asked for: the next run asks again
            out.append({"sha256": item.sha256, "kind": item.kind, "name": item.name, "path": item.path,
                        "source": item.source, "preview": item.preview, "asked_at": rec.get("asked_at"),
                        "job": _job_for(root, rec, failed)})
    return {"pending": out}


def _shas(body) -> list[str]:
    shas = (body or {}).get("sha256") if isinstance(body, dict) else None
    if not isinstance(shas, list) or not shas or len(shas) > MAX_ITEMS:
        raise ApiError(400, "sha256 is a list of the pending items' sha256")
    if not all(isinstance(s, str) and SHA.fullmatch(s) for s in shas):
        raise ApiError(400, "sha256 is not valid")
    return list(dict.fromkeys(shas))


def _restart(root: Path, job_id: str) -> str:
    """Start the calls of the finished job `job_id` again, with its files, as a new job."""
    d = root / jobs.DIR / job_id
    try:
        job = json.loads((d / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiError(404, f"no job {job_id}") from None
    if job.get("status") == "running":
        raise ApiError(409, f"job {job_id} is still running", job=job_id)
    files = {}
    for f in sorted((d / "files").iterdir()) if (d / "files").is_dir() else []:
        if f.is_file() and jobs._plain_name(f.name):
            files[f.name] = f.read_text(encoding="utf-8")
    return bridge.start_job(str(job.get("tool") or "app"), job.get("doc"), job.get("calls"), files,
                            job.get("estimate_calls"))["job"]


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
