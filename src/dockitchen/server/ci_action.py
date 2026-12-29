"""`dockitchen ci` as a server action (Step 2.6 M2, Task 36): the documents made from repo files that changed get
regenerated on a branch, and (with a token) a pull request.

- It is a job (`tool="ci"`, no document) running `dockitchen ci --since <last covered HEAD> --yes --pr --worktree
  <state dir>/ci-worktree/<stamp>`. The worktree is why it may run beside the server's other jobs: `ci --pr` checks a
  new branch out, and in the shared clone that would move every running job's files (M2 Review Focus 4). The clone's
  branch, HEAD and files never change; the worktree is removed when the job ends, whatever the way.
- `SINCE_FILE` in the state dir holds the last HEAD a finished run covered. With no file the first run only records
  HEAD. A run that ends `done` moves it to the HEAD the run was asked at; a failed or cancelled one leaves it, so the
  next run covers the same commits again.
- The scheduled run (`ci.schedule: daily`, housekeeping) has no requester: its commits are the server's (the git
  identity of the server's account). An admin's run (`POST /api/admin/ci.run`) is authored by the admin and its commit
  messages end with `Requested-by:`.
- The token for the pull request is the server's DOCKITCHEN_CI_GH_TOKEN, handed to a ci job's worker as GH_TOKEN and
  to no other job (`executor._launch`). It is optional: without it the branch is pushed and the announcement says "no
  pull request opened: set DOCKITCHEN_CI_GH_TOKEN". Only that branch is pushed; `main` and the site repo never are.
- Finished runs are announced to the config's `notify:` rules as event `ci` (a pull request opened, a branch pushed
  without one, a failure). A run with nothing to regenerate says nothing.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import shutil
import threading
from pathlib import Path

from sqlalchemy import select

from dockitchen import gitsync, jobs
from dockitchen.engine import ci
from dockitchen.identity import Requester
from dockitchen.server.busy import Busy, busy_result
from dockitchen.server.config import ServerConfig, resolved_backend
from dockitchen.server.models import Job

LOG = logging.getLogger("dockitchen.server.ci_action")

SINCE_FILE = "ci-since"
WORKTREES = "ci-worktree"
COVERS = "covers"       # the job's file naming the HEAD the run was asked at
ESTIMATE_TRIES = 3      # starts that find `ci-since` moved while they estimated, before one takes the stale estimate
GIT_WAIT_S = 10.0       # seconds a ci start waits for the clone's git sync lock to prune worktrees (a push may hold it)


class CiRefused(ValueError):
    """The run cannot start; the message says why."""


class _SinceMoved(Exception):
    """`ci-since` moved while the start estimated outside the row lock: estimate again from `since`."""

    def __init__(self, since: str):
        super().__init__(since)
        self.since = since


def _head(root: Path) -> str:
    p = gitsync._run(root, "rev-parse", "--verify", "-q", "HEAD")
    if p.returncode != 0 or not p.stdout.strip():
        raise CiRefused("the workspace has no commits yet")
    return p.stdout.strip()


def last_covered(cfg: ServerConfig) -> str | None:
    try:
        return (cfg.state_dir / SINCE_FILE).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def record(cfg: ServerConfig, head: str) -> None:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    tmp = cfg.state_dir / (SINCE_FILE + ".tmp")
    tmp.write_text(head + "\n", encoding="utf-8")
    os.replace(tmp, cfg.state_dir / SINCE_FILE)


def _live(executor) -> Job | None:
    with executor._session() as s:
        row = s.scalars(select(Job).where(Job.tool == "ci", Job.status.in_(("queued", "running")))
                        .order_by(Job.created)).first()
        if row is not None:
            s.expunge(row)
        return row


def _sweep(executor, cfg: ServerConfig, keep: Path | None = None) -> None:
    """Remove the worktrees a ci job left behind (a crash, a lost worker); only called with no ci job alive, under the
    executor's row lock. The `git worktree prune` that goes with it is `_prune`'s, once that lock is let go."""
    base = cfg.state_dir / WORKTREES
    if base.is_dir():
        for d in base.iterdir():
            if d != keep:
                shutil.rmtree(d, ignore_errors=True)


def _prune(root: Path, wait: float | None = None) -> None:
    """`git worktree prune` under the clone's git sync lock, waiting for it at most `wait` seconds (GIT_WAIT_S): a ci
    start never holds the row lock while it waits (0.7.2, the 0.7.1 server review's F1), and a push holding the git
    lock does not hold the start up for long. Skipped when the lock is not had in time (the next sweep prunes): git
    prunes only entries whose worktree folder is gone, so it is safe beside a ci job's live worktree."""
    f = gitsync.lock_file(root)
    if f is None:
        return
    with gitsync.hold(f, GIT_WAIT_S if wait is None else wait) as got:
        if got:
            gitsync._run(root, "worktree", "prune")
        else:
            LOG.warning("ci: the git sync lock was busy; the worktrees are pruned next time")


def _estimate(since: str) -> tuple[int, int]:
    """(documents to regenerate, model calls they may make) for the commits since `since`, read from the workspace this
    process serves. `(1, 1)` when it cannot be read: the job itself says what is wrong."""
    try:
        from dockitchen.engine import replay as rp
        from dockitchen.engine.graph import SEED
        todo = [it for it in ci.plan(since) if not it.skipped]
        return len(todo), sum(rp.plan_replay(it.doc, SEED).model_calls for it in todo)
    except Exception:       # noqa: BLE001 - an estimate only
        return 1, 1


def start(executor, cfg: ServerConfig, requester: Requester | None) -> dict:
    """Start a ci run: `{status: "queued", job, ...}`; `{status: "recorded"}` the first time (it only notes HEAD);
    `{status: "nothing"}` when no commit since the last run touched a watched file. `Busy` when a ci run is live,
    `CiRefused` for a workspace that cannot take one."""
    root = executor.root
    head = _head(root)
    since = last_covered(cfg)
    if since is None:
        record(cfg, head)
        return {"status": "recorded", "head": head,
                "line": "ci will cover the commits made from now on; nothing to regenerate yet"}
    for tries in range(ESTIMATE_TRIES, 0, -1):
        docs, calls = _estimate(since) if since != head else (0, 0)       # read-only: outside the lock
        try:
            out = _start_locked(executor, cfg, requester, head, since, docs, calls, last=tries == 1)
            break
        except _SinceMoved as moved:
            since = moved.since
    _prune(root)            # after the sweep, with the row lock let go: it waits on the git lock (F1)
    return out


def _start_locked(executor, cfg: ServerConfig, requester: Requester | None, head: str, since: str, docs: int,
                  calls: int, last: bool = True) -> dict:
    """The live check, the sweep and the submit, under the row lock. `_SinceMoved` when a run settled since `since`
    was read: the caller estimates again with the lock let go (0.7.2 server/CLI review: ci.plan and plan_replay read
    git and files, and held every submit, cancel and status poll up). On the `last` try the start goes on from where
    that run ended with the estimate it has: one made from an older `since` covers more commits, never fewer."""
    with executor._lock:        # the live check, the sweep and the submit are one step: two starts make one job, and the
        live = _live(executor)  # sweep never meets a worktree a job of ours is about to use
        if live is not None:
            raise Busy(busy_result(live, executor._name(live)))
        now = last_covered(cfg)     # F6: a run that settled since `since` was read has moved it (the settle records
        if now is not None and now != since:    # its covers under this lock): start from where it ended
            if not last:
                raise _SinceMoved(now)
            since = now
        _sweep(executor, cfg)
        if since == head:
            return {"status": "nothing", "since": since, "head": head, "line": "no commits since the last ci run"}
        if docs == 0:
            record(cfg, head)
            return {"status": "nothing", "since": since, "head": head,
                    "line": "no document is made from a file that changed since the last ci run"}
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M%S")
        worktree = cfg.state_dir / WORKTREES / stamp
        req = jobs.JobRequest(tool="ci", doc=None, requester=requester, backend=resolved_backend(cfg),
                              estimate_calls=calls, files={COVERS: head},
                              calls=[["ci", "--since", since, "--yes", "--pr", "--worktree", str(worktree)]])
        out = executor.submit(req)
    return {**out, "since": since, "head": head, "documents": docs}


# -- when the job ends ------------------------------------------------------------------------------------------------

def _worktree_of(job: dict) -> Path | None:
    for call in job.get("calls") or []:
        if "--worktree" in call and call.index("--worktree") + 1 < len(call):
            return Path(call[call.index("--worktree") + 1])
    return None


def _result(executor, job_id: str) -> dict:
    try:
        obj = json.loads((executor._folder(job_id) / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def announcement(status: str, result: dict) -> str | None:
    """What the config's `notify:` rules are told about a finished run; None when there is nothing to say."""
    if status == "failed":
        why = " ".join(str(result.get("error") or "see the job's log").split())[:300]
        return f"DocKitchen ci failed: {why}"
    if status != "done":
        return None
    n, branch = result.get("commits"), result.get("branch")
    count = f"{n} document{'' if n == 1 else 's'}" if isinstance(n, int) else "documents"
    if result.get("pr"):
        return f"DocKitchen ci regenerated {count}: {result['pr']}"
    if branch:
        return f"DocKitchen ci pushed branch {branch} with {count}; {result.get('pr_note') or ci.NO_TOKEN}"
    return None


def _announce(cfg: ServerConfig, text: str) -> None:
    from dockitchen import notify

    def go() -> None:
        try:
            rules = notify.rules_from(list(cfg.notify))
            for failure in notify.send_to(rules, "ci", {"event": "ci", "text": text}):
                LOG.warning("%s", failure)
        except Exception as e:      # noqa: BLE001 - a bad rule must not break the queue
            LOG.warning("ci announcement not sent: %s", type(e).__name__)
    threading.Thread(target=go, name="dk-ci-announce", daemon=True).start()


def record_covers(executor, job_id: str) -> None:
    """A done run moves `ci-since` to the HEAD it was asked at (its COVERS file). The executor calls it under its row
    lock as the run's row ends `done` (0.7.2, the 0.7.1 server review's F6), so a start, which reads `ci-since` under
    that lock too, never sees the run ended and `ci-since` not yet moved. A file write only: no git, no wait."""
    try:
        covers = (executor._folder(job_id) / "files" / COVERS).read_text(encoding="utf-8").strip()
    except OSError:
        covers = ""
    if covers:
        record(executor.cfg, covers)


def settled(executor, job_id: str, status: str) -> None:
    """The executor's hook for a ci job that ended (`done`, `failed`, `cancelled` or `lost`): its worktree is removed
    (the job removes its own; this is for one that was killed) and the outcome is announced."""
    job = executor._job_json(job_id) or {}
    wt = _worktree_of(job)
    if wt is not None:
        shutil.rmtree(wt, ignore_errors=True)
        with gitsync.lock(executor.root):
            gitsync._run(executor.root, "worktree", "prune")
    # `ci-since` is not written here: the settle recorded a done run's covers under the row lock. This hook may run
    # late (after the prune above waited on the git lock), and writing them again could put an older HEAD back over
    # a newer run's, so the next run regenerated what that run covered (a second pull request).
    text = announcement(status, _result(executor, job_id))
    if text:
        _announce(executor.cfg, text)
