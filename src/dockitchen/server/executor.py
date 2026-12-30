"""The server's job executor: a `job` table and one thread that, every half second, settles finished workers, lifts
backend pauses and claims queued rows up to the caps, starting each as an ordinary job worker (`jobs.launch`).

A row's states: `queued` -> `running` -> `done` | `failed` | `cancelled` | `lost`. A job that ends on a usage limit
(exit 75) pauses its backend until the limit lifts and goes back to `queued` with its place (`created`) kept, so it is
the first the backend's queue claims again. One live (queued or running) row per document; a second request gets
`Busy`. The workers are detached processes: a restart of the server leaves them running, and `reconcile` adopts them,
or settles the ones that died meanwhile. Under systemd, which kills what serve leaves behind, a stop instead waits a
while for the running ones to end, then stops those still running and settles them (`stop_jobs`, 0.7.1)."""
from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from dockitchen import jobs, live_gate
from dockitchen.backends import _canon, env as backend_env, parse_model
from dockitchen.identity import Requester
from dockitchen.server import audit, budgets, drain, housekeeping, settings_models
from dockitchen.server.busy import VIA, DRAINING_QUEUED, BudgetExceeded, Busy, NotAllowed, busy_result, finished_line, plain_reason
from dockitchen.server.busy import KEY_REFUSED
from dockitchen.server.config import ServerConfig, resolved_backend, trust_env
from dockitchen.server.models import Account, BackendPause, Job, JobStatus

LOG = logging.getLogger("dockitchen.server.executor")

TICK_S = 0.5
WAITING_AFTER_H = 1                # a queued job older than this is told once (`job_waiting`)
SYNC_TOLD = "git-sync-notified.json"     # in the state dir: the git sync failures already told (git_sync_failed)
WORKSPACE_KEYS = ("push", "pull")          # its keys for the workspace clone (gitsync.failures)
SITE_KEY = "site"                          # and for the website clone (a server's site push, sitepush.py)
STOP_SYNC_WAIT_S = 5.0     # how long a stop waits for a clone's git sync lock before it stops a job anyway (F2)
TICK_LOCK_WAIT_S = 10.0    # how long a stop waits for an executor pass still running before it leaves the settle (F4)
SITE_TOOLS = ("publish", "unpublish")      # jobs that change a destination: no model, a publish worker's env (0.5.2)
_TOLD_LOCK = threading.Lock()              # settling (a publish job) and the tick's _sync_alerts both write it
WAITING_MARK = "waiting-notified"  # in the job folder: the job_waiting was sent (it survives a restart)
# the only server variables a destination's `secret` can name  (S105: an env var name prefix)
PUBLISH_SECRET_PREFIX = "PUBLISH_"  # noqa: S105
# the server's own variable; a ci job's worker gets it as GH_TOKEN, no other does  (S105: an env var name)
CI_TOKEN_ENV = "DOCKITCHEN_CI_GH_TOKEN"  # noqa: S105
Kind = Literal["subscription", "api", "none"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _publish(type: str, **data) -> None:
    """An event to the web app's open pages (`app.events`); never raised: a page's notice must not stop the queue."""
    try:
        from dockitchen.app import events
        events.publish(type, **data)
    except Exception:       # noqa: BLE001
        LOG.exception("could not publish the %s event", type)


def _time(value) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


NO_MODEL = "Choose an AI model first: open DocKitchen and follow the first screen."


class Executor:
    def __init__(self, engine: Engine, root: Path, cfg: ServerConfig, backend_kind: Callable[[str], Kind] | None = None,
                 clock: Callable[[], datetime] = utcnow):
        self.engine = engine
        self.root = Path(root).resolve()
        self.cfg = cfg
        self.backend_kind = backend_kind or budgets.kind_of      # litellm and anthropic are API spend
        self.clock = clock
        self._waiting_failed: set[str] = set()      # jobs whose job_waiting failed (logged once)
        self._cleaning: dict[str, int] = {}         # job id -> deferred settle cleanups queued or running (under _lock)
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        self._lock = threading.RLock()      # row transitions (submit, cancel, claim and settle)
        self._tick_lock = threading.Lock()
        self._stop = threading.Event()
        self._hurry = threading.Event()     # a second signal: stop_jobs waits no longer
        self.signalled: float | None = None     # time.monotonic() of the stop's first signal (halt): its deadline's start
        self._jobs_stopped = False              # stop_jobs runs once (the lifespan's, else Prepared.close's)
        self._jobs_stopped_guard = threading.Lock()
        self._thread: threading.Thread | None = None
        self.housekeeping: dict = {"executor": self}    # housekeeping.run_due's state (and the executor its ci job submits to),
        #                                       shared with run()'s start-up call

    # --- sessions and files ---

    def _session(self):
        sess: Session = self._sessions()

        class _Scope:
            def __enter__(_):
                return sess

            def __exit__(_, et, ev, tb):
                try:
                    if et is None:
                        sess.commit()
                    else:
                        sess.rollback()
                finally:
                    sess.close()
                return False
        return _Scope()

    def _folder(self, job_id: str) -> Path:
        return self.root / jobs.DIR / job_id

    def _job_json(self, job_id: str) -> dict | None:
        try:
            return jobs._load(self._folder(job_id))
        except jobs.JobError:
            return None

    def _name(self, row: Job) -> str:
        rec = (self._job_json(row.id) or {}).get("requester") or {}
        return rec.get("name") or row.requester_id or ("the server" if row.tool == "ci" else "someone")

    # --- submit ---

    def submit(self, req: jobs.JobRequest) -> dict:
        """Queue a job: `{job, status: "queued", doc, position}`. `Busy` when the document has a queued or running one,
        or (laptop mode) when no model has been chosen yet (`NO_MODEL`, 409)."""
        if self.cfg.laptop:
            from dockitchen.server import laptop
            if not laptop.credential_set(self.cfg):
                raise Busy({"line": NO_MODEL, "setup": True})
        if req.doc is not None:         # a job on the document that has just ended is settled first, as view() does
            for job_id in self._running_on(req.doc):
                self._settle_if_ended(job_id)
        with self._lock, self._session() as s:
            if req.doc is not None:
                s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"dockitchen-doc:{req.doc}"})
                live = s.scalars(select(Job).where(Job.doc == req.doc, Job.status.in_(("queued", "running")))
                                 .order_by(Job.created)).first()
                if live is not None:
                    raise Busy(busy_result(live, self._name(live)))
            who = req.requester.key if req.requester is not None else None       # a scheduled ci run has no requester
            budgets.check(s, who or "", self.backend_kind(req.backend or ""), req.estimate_calls,
                          self.clock(), self.cfg.budgets, at="submit", kind_of=self.backend_kind,
                          inflight=self._inflight)
            job_id = jobs.enqueue(self.root, req)
            try:
                row = Job(id=job_id, tool=req.tool, doc=req.doc, requester_id=who,
                          via=req.requester.via if req.requester is not None else "app", backend=req.backend, status=JobStatus.QUEUED.value,
                          estimate_calls=req.estimate_calls)
                s.add(row)
                s.flush()
                s.refresh(row)
                position = s.scalar(select(text("count(*)")).select_from(Job)
                                    .where(Job.status == "queued", Job.created <= row.created))
            except BaseException:
                self._discard(job_id)
                raise
        by = (req.requester.name or req.requester.user_id) if req.requester is not None else "the server"
        _publish("job", doc=req.doc, job=job_id, status="queued", by=by,
                 via=VIA.get(req.requester.via if req.requester is not None else "app", VIA["app"]),
                 action=jobs.label(req.tool))
        return {"job": job_id, "status": "queued", "doc": req.doc, "position": position}

    def busy_answer(self, doc: str) -> dict | None:
        """The busy result for `doc`'s queued or running row, None when no row holds it (a job the CLI started has none)."""
        with self._session() as s:
            live = s.scalars(select(Job).where(Job.doc == doc, Job.status.in_(("queued", "running")))
                             .order_by(Job.created)).first()
            return busy_result(live, self._name(live)) if live is not None else None

    def draining(self) -> bool:
        """Is the drain mark set (`dockitchen serve drain`)? While it is, nothing is claimed."""
        with self._session() as s:
            return drain.is_draining(s)

    def view(self, job_id: str) -> dict | None:
        """What the jobs table says of a job: `{status, error, position, resets_at, cost_usd, note}` (position: its
        place in the queue while queued; note: `DRAINING_QUEUED` for a queued job while the server drains, else None),
        None when there is no such row. A running row whose job.json says the worker ended is settled first, as the
        next tick would: else the first poll after a job ends still says running (0.6.2)."""
        self._settle_if_ended(job_id)
        with self._session() as s:
            row = s.get(Job, job_id)
            if row is None:
                return None
            position = note = None
            if row.status == "queued":
                position = s.scalar(select(text("count(*)")).select_from(Job)
                                    .where(Job.status == "queued", Job.created <= row.created))
                if drain.is_draining(s):
                    note = DRAINING_QUEUED
            return {"status": row.status, "error": row.error, "position": position,
                    "resets_at": row.resets_at.isoformat() if row.resets_at else None,
                    "cost_usd": float(row.cost_usd) if row.cost_usd is not None else None, "note": note}

    def _running_on(self, doc: str) -> list[str]:
        with self._session() as s:
            return list(s.scalars(select(Job.id).where(Job.doc == doc, Job.status == "running")))

    def _settle_if_ended(self, job_id: str) -> None:
        with self._session() as s:
            row = s.get(Job, job_id)
            if row is None or row.status != "running":
                return
        job = self._job_json(job_id)
        if job is not None and job.get("status") in ("done", "failed"):
            after: list[Callable[[], None]] = []
            with self._lock:
                self._settle_one(job_id, False, after)
            self._tell(after)

    def report_lost(self, requester_key: str) -> list[dict]:
        """The requester's `lost` jobs not yet told to them (and now marked told): `[{job, status, doc, tool, error}]`."""
        with self._lock, self._session() as s:
            rows = list(s.scalars(select(Job).where(Job.requester_id == requester_key, Job.status == "lost",
                                                    Job.reported.is_(False)).order_by(Job.created)))
            for r in rows:
                r.reported = True
            return [{"job": r.id, "status": "lost", "doc": r.doc, "tool": r.tool, "error": r.error or "its worker was lost"}
                    for r in rows]

    def _inflight(self, row: Job) -> float:
        """What a running row's calls have cost so far (from their call.md files), 0 when unknown."""
        job = self._job_json(row.id)
        return (jobs.spend_so_far(job, self.root) or 0.0) if job else 0.0

    def _discard(self, job_id: str) -> None:
        import shutil
        shutil.rmtree(self._folder(job_id), ignore_errors=True)

    # --- tick ---

    def tick(self) -> None:
        """One pass: settle finished workers, lift pauses that are over, claim queued rows and start their workers;
        then the daily housekeeping, when a new UTC day has begun (C18). A housekeeping failure is logged, never
        raised: it must not stop the queue."""
        with self._tick_lock:
            jobs.reap()
            self._settle()
            self._lift()
            self._claim()
            try:
                housekeeping.run_due(self.engine, self.cfg, self.clock(), self.housekeeping)
            except Exception:       # noqa: BLE001
                LOG.exception("housekeeping failed")
            self._waiting_alerts()
            self._sync_alerts()

    def _running_ids(self) -> list[str]:
        with self._session() as s:
            return list(s.scalars(select(Job.id).where(Job.status == "running").order_by(Job.created)))

    def _settle(self, strict: bool = False, deadline: float | None = None) -> list[str]:
        """Settle every running row from its job.json; the ids of the rows whose worker was gone. `strict`: a worker
        whose process is gone counts as gone at once, however young (a restart has no grace to give). The rows that
        need no git work (job.json done, failed, cancelled with its cleanup done, or queued) go first, then those whose
        cleanup drops steps (0.7.1 server review). Past `deadline` (time.monotonic()) the rest are left for the next
        start's reconcile, which settles any of them, wherever a stop was cut off."""
        lost: list[str] = []
        for job_id in sorted(self._running_ids(), key=self._needs_git):     # stable: oldest first within each
            if deadline is not None and time.monotonic() >= deadline:
                LOG.warning("stopping: out of time; the next start settles job %s and any after it", job_id)
                break
            after: list[Callable[[], None]] = []
            with self._lock:
                if self._settle_one(job_id, strict, after):
                    lost.append(job_id)
            self._tell(after)
        return lost

    def _needs_git(self, job_id: str) -> bool:
        """Would settling this running row drop steps (a lost or paused worker, a cut-off cleanup)?"""
        job = self._job_json(job_id) or {}
        state = job.get("status")
        return not (state in ("done", "failed", "queued") or (state == "cancelled" and "dropped" in job))

    @staticmethod
    def _tell(after: list[Callable[[], None]]) -> None:
        """Run what a settle or a cancel queued in `after`, in order, once the row lock is let go (0.7.1): the page's
        event, alerts, a ci job's worktree prune and announcement, the matching job. Under the lock a slow notify
        receiver, or a git sync lock a push holds, held up every submit, cancel, claim and status poll. Each runs at
        most once: only the caller whose transition ended the row gets them. One that raises skips only itself."""
        for fn in after:
            try:
                fn()
            except Exception:       # noqa: BLE001 - the queue goes on
                LOG.exception("could not tell what a settled job did")

    def _settle_one(self, job_id: str, strict: bool, after: list[Callable[[], None]]) -> bool:
        """Settle one running row from its job.json, under the row lock; True when its worker was gone. What the
        settle tells is appended to `after`, for the caller to run (`_tell`) once it has let the lock go."""
        d = self._folder(job_id)
        job = self._job_json(job_id)
        gone = False
        if job is None:
            job = {"status": "lost"}
            gone = True
        elif job.get("status") == "running":
            if jobs._alive(job, d) and not (strict and self._dead(job, d)):
                return False
            self._mark_lost(d)
            job = self._job_json(job_id) or {"status": "lost"}
            gone = True
        state = job.get("status")
        with self._session() as s:
            row = s.get(Job, job_id)
            if row is None or row.status != "running":      # a cancel got there first
                return False
            ended = self._ended(s, row, job, job_id, state, strict, after)
        # A done ci run's covers are recorded here: after the row's session has committed, still under the row lock
        # (so a ci start never sees the run ended and `ci-since` not yet moved). A crash between the commit and this
        # write leaves `ci-since` where it was: the next run covers the same commits again and redoes that run's work
        # (an extra pull request at worst); nothing is skipped.
        if ended[0] == "done" and ended[3] == "ci":
            self._ci_covered(job_id)
        self._queue_tells(job_id, ended, after)
        return gone

    def _ci_covered(self, job_id: str) -> None:
        """A ci job just ended done: `ci-since` moves now, under the row lock (F6). Never raised."""
        try:
            from dockitchen.server import ci_action
            ci_action.record_covers(self, job_id)
        except Exception:       # noqa: BLE001 - the queue goes on
            LOG.exception("could not record what ci job %s covered", job_id)

    def _queue_tells(self, job_id: str, ended: tuple, after: list[Callable[[], None]]) -> None:
        """Append to `after` what a row that has just ended tells: the page's event, alerts, the ci hook, the matching."""
        if ended[0] in ("done", "failed", "cancelled", "lost"):      # a lost job queued again has not ended
            after.append(lambda: self._finished_event(*ended))
            if ended[3] == "ci":
                after.append(lambda: self._ci_settled(job_id, ended[0]))
            elif ended[0] == "failed" or (ended[0] == "lost" and ended[3] in SITE_TOOLS):    # F3: check the site
                after.append(lambda: self._failed_alert(job_id, *ended[1:]))
                if ended[0] == "failed" and ended[3] in SITE_TOOLS:
                    after.append(lambda: self._site_sync_alert(job_id, ended[1], ended[4]))
            elif ended[0] == "done" and ended[3] in SITE_TOOLS:
                after.append(lambda: self._site_sync_alert(job_id, ended[1], ended[4]))     # a site push that worked
                if ended[3] == "unpublish":                                                 # clears the alert
                    after.append(lambda: self._unpublished_alert(job_id, ended[1], ended[4]))
            if ended[0] in ("done", "failed") and ended[3] != "attribute":
                after.append(lambda: self._queue_attribution(job_id))

    # --- paid attribution (0.6.2): the matching after a job is a job of its own, under the budgets ---

    def _queue_attribution(self, job_id: str) -> None:
        """A job that ran apply or revise steps settled: when the workspace has attribution on, queue `attribute` on
        no document (outside the document's busy lock), asked by the same person on the same backend, one call per
        step at most. Its calls were counted once already, in the estimate of the job it follows, so it adds none
        to the daily budget; `submit` and claim still check the budgets and the API cap like any job, and one that
        refuses stores the match `failed` with its reason (Retry). Never raised: the job it follows has ended."""
        from dockitchen import attribution
        try:
            job = self._job_json(job_id) or {}
            doc, ran = job.get("doc"), [x for x in job.get("ran_steps") or [] if isinstance(x, str)]
            if not doc or not ran or not attribution.on_in(self.root):
                return
            docs = jobs._docs_dir(self.root)
            steps = attribution.server_steps(docs, doc, ran)
            if not steps:
                return
            rec = job.get("requester")
            requester = Requester(**rec) if isinstance(rec, dict) else None
            with self._session() as s:
                row = s.get(Job, job_id)
                backend = row.backend if row is not None else None
            # estimate 0: the job it follows already counted these calls in the daily budget (`matching_calls`)
            req = jobs.JobRequest(tool="attribute", doc=None, calls=[["attribute", doc, *steps, "--after-job"]],
                                  files={}, requester=requester, backend=backend, estimate_calls=0, stop_on=2)
            try:
                self.submit(req)
            except (BudgetExceeded, Busy) as e:
                attribution.fail_direct(docs, doc, steps, str(e.result.get("line") or e))
        except Exception:       # noqa: BLE001 - the queue goes on
            LOG.exception("could not queue the matching after %s", job_id)

    def _attribution_refused(self, row: Job, reason: str) -> None:
        """An `attribute` job a budget or the cap refused at claim: it ends failed now (it would otherwise wait in the
        queue past the point anyone looks), and its matches say why, with Retry."""
        from dockitchen import attribution
        try:
            doc, steps = attribution.job_targets(self._job_json(row.id) or {})
            if doc:
                attribution.fail_direct(jobs._docs_dir(self.root), doc, steps, reason)
            with jobs._lock(self.root):
                d = self._folder(row.id)
                jobs._write(d / "job.json", {**jobs._load(d), "status": "failed", "finished_at": jobs._now()})
        except Exception:       # noqa: BLE001
            LOG.exception("could not mark the matching job %s refused", row.id)

    def _ended(self, s: Session, row: Job, job: dict, job_id: str, state, strict: bool = False,
               after: list[Callable[[], None]] | None = None, made: bool | None = None) -> tuple:
        """Settle `row` from its job.json `state`; (status, doc, job, tool, requester's name) for the event. A job.json
        already `queued` or `cancelled` under a running row is a settle cut off part way (0.7.1 server review: the
        process died between `_rewind`'s file writes and the row's commit): the row is brought to match, so it is
        never left running, and its document busy, for ever. `strict` (a restart or a stop, when no cancel can be
        under way): a cancel whose cleanup never finished (no `dropped`) has it finished now.

        A settle whose cleanup drops steps (a paused or lost worker, a cut-off cancel) does not run it here (0.7.2, the
        0.7.1 server review's F1): that cleanup waits up to `jobs.SYNC_WAIT` for the clone's git sync lock and runs
        `drop` subprocesses, and under the row lock it held up every submit, cancel and status poll behind a push. With
        `after` given, the row is left `running`, untouched, and `_clean_then_settle` is queued there: it cleans up
        once the row lock is let go, then settles the row (this method again, with `after` None and `made` the
        made_commit read before the cleanup's own drop commits moved the clone on)."""
        if after is not None:
            requeue = self._cleanup_of(row, job, state, strict)
            if requeue is not None:
                made_now = bool(job.get("made_commit")) or self._moved_on(job)
                self._cleaning[job_id] = self._cleaning.get(job_id, 0) + 1      # under the row lock: a cancel sees it
                after.append(lambda: self._clean_then_settle(job_id, job, state, strict, requeue, made_now))
                return row.status, row.doc, row.id, row.tool, self._name(row)
        d = self._folder(job_id)
        now = self.clock()
        if state == "done" and row.tool in SITE_TOOLS and job.get("code") == 1:
            state = "failed"        # a publish the destination or the pin refused (exit 1) did not publish
        if state in ("done", "failed"):
            row.status, row.finished = state, now
            self._copy(row, job)
            if state == "failed":
                row.error = self._error(d, job)
            self._audit_agent_unpublish(s, row, job, d, state)
        elif state == "paused":
            limit = job.get("usage_limit") if isinstance(job.get("usage_limit"), dict) else {}
            backend = _canon(limit.get("backend") or row.backend or "")
            resets = _time(limit.get("resets_at")) if limit.get("resets_at") else None
            self._copy(row, job)
            row.resets_at = resets
            self._pause(s, backend, resets or now + timedelta(seconds=self.cfg.pause_retry_s))
            self._reset(row)            # _clean_then_settle has dropped what it left and queued job.json again
        elif state == "cancelled":
            row.status, row.finished = "cancelled", now
        elif state == "queued":         # _rewind had queued it again
            self._reset(row)
        elif state == "lost":
            self._lost(s, row, job, made)
        if state in ("done", "failed", "paused", "lost"):
            self._record_spend(s, row, job)
            self._record_pack_fetches(s)
        return row.status, row.doc, row.id, row.tool, self._name(row)

    def _ci_settled(self, job_id: str, status: str) -> None:
        """A ci job ended: its worktree goes, a done one moves `ci-since`, and the outcome is announced. Never raised."""
        try:
            from dockitchen.server import ci_action
            ci_action.settled(self, job_id, status)
        except Exception:       # noqa: BLE001 - the queue goes on
            LOG.exception("could not settle the ci job %s", job_id)

    def _alert(self, event: str, text: str) -> None:
        """Tell the server's `notify:` rules (off the executor's thread: a slow receiver must not hold the queue). The text
        names a document, a kind of job, a person and an error's first line; never a secret, a token or a prompt."""
        from dockitchen import notify
        cfg = self.cfg

        def go() -> None:
            try:
                rules = notify.rules_from(list(cfg.notify))
                for failure in notify.send_to(rules, event, {"event": event, "text": text}):
                    LOG.warning("%s", failure)
            except Exception as e:      # noqa: BLE001 - a bad rule must not break the queue
                LOG.warning("%s notification not sent: %s", event, type(e).__name__)
        if cfg.notify:
            threading.Thread(target=go, name="dk-job-alert", daemon=True).start()

    def _failed_alert(self, job_id: str, doc: str | None, _id: str, tool: str | None, name: str) -> None:
        """`job_failed` for a job that just settled as failed. Never raised: settling must not depend on it."""
        try:
            from dockitchen import notify
            with self._session() as s:
                row = s.get(Job, job_id)
                error = row.error if row is not None else None
            first = notify.scrub_error(notify._one_line((error or "").splitlines()[0] if error else "", 200))
            what = f"{jobs.label(tool).lower()} of {doc}" if doc else jobs.label(tool).lower()
            self._alert("job_failed", f"DocKitchen: the {what} (asked by {name}) failed: {first or 'no error given'}")
        except Exception as e:      # noqa: BLE001 - the queue goes on
            LOG.warning("job_failed notification for %s not sent: %s", job_id, type(e).__name__)

    def _site_sync_alert(self, job_id: str, doc: str | None, name: str) -> None:
        """A publish job settled. One that failed because the website clone could not be synced or pushed (its result
        carries `site_sync_failed`, sitepush.MARK) raises `git_sync_failed`; one that pushed to the website (`pushed`)
        takes back a told site failure, so the next one is told again. Never raised."""
        try:
            res = jobs._read(self._folder(job_id) / "result.json")
            rec = res.get("record") if isinstance(res, dict) else None
            if not isinstance(rec, dict):
                return
            if rec.get("site_sync_failed"):
                self._alert_git_sync_failed(doc, name, str(rec.get("site_error") or rec.get("error") or ""))
            elif rec.get("pushed") is True:
                self._untell(SITE_KEY)
        except Exception as e:      # noqa: BLE001 - the queue goes on
            LOG.warning("git_sync_failed notification for %s not sent: %s", job_id, type(e).__name__)

    def _unpublished_alert(self, job_id: str, doc: str | None, name: str) -> None:
        """`unpublished` (0.5.2) for an unpublish job that worked: who took which document off which destination, and
        its page's address when published.json had one. Sent only when a `notify:` rule lists it. Never raised."""
        try:
            from dockitchen import notify
            res = jobs._read(self._folder(job_id) / "result.json")
            rec = res.get("record") if isinstance(res, dict) else None
            rec = rec if isinstance(rec, dict) else {}
            where = str(rec.get("label") or rec.get("target") or (res or {}).get("target") or "its destination")
            url = f" ({notify._one_line(str(rec['url']), 300)})" if rec.get("url") else ""
            self._alert("unpublished", f"DocKitchen ({self.cfg.instance}): {name} unpublished {doc or 'a document'} "
                                       f"from {where}{url}; the file is kept")
        except Exception as e:      # noqa: BLE001 - the queue goes on
            LOG.warning("unpublished notification for %s not sent: %s", job_id, type(e).__name__)

    def _alert_git_sync_failed(self, doc: str | None, name: str, error: str) -> None:
        """`git_sync_failed` for the website clone: a website publish could not sync it or push to it. The message
        names the instance, the clone, the document, who asked and the first line of git's error (URLs and
        credentials scrubbed). Like the workspace's own sync alert (_sync_alerts) each distinct failure is told once:
        the error line is kept under `site` in `git-sync-notified.json`, so the same refusal on the next publish (of
        any document, by anyone) or after a restart is not told again, and a later successful site push clears it."""
        from dockitchen import notify, sitepush
        first = next((ln for ln in error.splitlines() if sitepush.MARK in ln), error.splitlines()[0] if error else "")
        first = notify.scrub_error(notify._one_line(first.split(sitepush.MARK, 1)[-1], 300))
        where = os.environ.get(sitepush.ENV_REPO) or "the website clone"
        if not self._tell_once(SITE_KEY, first):
            return
        self._alert("git_sync_failed", f"DocKitchen ({self.cfg.instance}): publishing {doc or 'a document'} (asked by "
                                       f"{name}) could not sync or push {where}: {first or 'no error given'}")

    # --- the git_sync_failed memory (git-sync-notified.json): {"push"|"pull": workspace reason, "site": site reason}

    def _told(self) -> dict[str, str]:
        import json
        mark = Path(self.cfg.state_dir) / SYNC_TOLD
        try:
            told = json.loads(mark.read_text()) if mark.is_file() else {}
        except (OSError, ValueError):
            told = {}
        return {k: str(v) for k, v in told.items()} if isinstance(told, dict) else {}

    def _save_told(self, told: dict[str, str]) -> None:
        import json
        mark = Path(self.cfg.state_dir) / SYNC_TOLD
        tmp = mark.with_name(f"{mark.name}.{os.getpid()}.tmp")      # written whole, then renamed: a crash keeps the old
        tmp.write_text(json.dumps(told, sort_keys=True))
        os.replace(tmp, mark)

    def _tell_once(self, key: str, reason: str) -> bool:
        """Whether `reason` under `key` is new (and now remembered as told). False without notify rules."""
        if not self.cfg.notify:
            return False
        with _TOLD_LOCK:
            told = self._told()
            if told.get(key) == reason:
                return False
            told[key] = reason
            self._save_told(told)
            return True

    def _untell(self, key: str) -> None:
        if not self.cfg.notify:
            return
        with _TOLD_LOCK:
            told = self._told()
            if key in told:
                del told[key]
                self._save_told(told)

    def _waiting_alerts(self) -> None:
        """`job_waiting`: one message per job queued for over an hour. A `waiting-notified` file in the job's folder is
        the memory, so a restart does not tell again. The hour runs from the job's creation: a job put back in the queue
        by a usage-limit pause keeps its `created` and the row holds no requeue time. Never raised; one job's failure
        skips only that job, and is logged once."""
        if not self.cfg.notify:
            return
        try:
            cutoff = self.clock() - timedelta(hours=WAITING_AFTER_H)
            with self._session() as s:
                late = [(r.id, r.doc, r.tool) for r in s.scalars(
                    select(Job).where(Job.status == "queued", Job.created < cutoff).order_by(Job.created))]
        except Exception as e:      # noqa: BLE001 - the queue goes on
            LOG.warning("could not check for waiting jobs: %s", type(e).__name__)
            return
        for job_id, doc, tool in late:
            try:
                d = self._folder(job_id)
                mark = d / WAITING_MARK
                if not d.is_dir() or mark.exists():
                    continue
                mark.write_text(self.clock().isoformat())
                name = self._name_of(job_id, tool)
                what = f"{jobs.label(tool).lower()} of {doc}" if doc else jobs.label(tool).lower()
                self._alert("job_waiting", f"DocKitchen: the {what} (asked by {name}) has waited over "
                                           f"{WAITING_AFTER_H} hour in the queue")
            except Exception as e:      # noqa: BLE001 - skip this job only
                if job_id not in self._waiting_failed:
                    self._waiting_failed.add(job_id)
                    LOG.warning("job_waiting for %s not sent: %s", job_id, type(e).__name__)

    def _sync_alerts(self) -> None:
        """`git_sync_failed`: the workspace clone's recorded push and pull failures (gitsync.failures, written by the
        server's own commands and its workers). Each distinct failure is told once: `git-sync-notified.json` in the
        state dir holds what was told, so a restart does not tell again; a failure that clears (a later success) drops
        out, so the next one is told. The website clone's entry (`site`, _alert_git_sync_failed) is left alone here.
        Never raised."""
        if not self.cfg.notify:
            return
        from dockitchen import gitsync, notify
        try:
            now = gitsync.failures(self.cfg.workspace)
            with _TOLD_LOCK:
                told = self._told()
                mine = {k: v for k, v in told.items() if k in WORKSPACE_KEYS}
                if now == mine:
                    return
                for kind, reason in sorted(now.items()):
                    if mine.get(kind) == reason:
                        continue
                    first = notify.scrub_error(notify._one_line(reason, 300))
                    self._alert("git_sync_failed", f"DocKitchen ({self.cfg.instance}): git {kind} failed for the "
                                                   f"workspace {self.cfg.workspace}: {first}")
                self._save_told({**{k: v for k, v in told.items() if k not in WORKSPACE_KEYS}, **now})
        except Exception as e:      # noqa: BLE001 - the queue goes on
            LOG.warning("git_sync_failed notification not sent: %s", type(e).__name__)

    def _name_of(self, job_id: str, tool: str | None) -> str:
        with self._session() as s:
            row = s.get(Job, job_id)
            return self._name(row) if row is not None else "someone"

    def _finished_event(self, status: str, doc: str | None, job_id: str, tool: str | None, name: str) -> None:
        action = jobs.label(tool)
        reason, shown = None, status
        try:        # D1a: say why a job failed or stopped, from its own first error (never a later "parent ... has not run")
            job = self._job_json(job_id) or {}
            if status == "failed":
                reason = plain_reason(job.get("error"))
            elif status == "done" and job.get("code") == 1:        # it ran, and a step stopped (a refused key ...)
                res = jobs._read(self._folder(job_id) / "result.json") or {}
                stop = res.get("stop") if isinstance(res.get("stop"), dict) else {}
                shown, reason = "stopped", plain_reason(stop.get("detail") or stop.get("reason") or res.get("error"))
        except Exception:  # noqa: BLE001 - the line without a reason
            pass
        if shown == "stopped" and reason == KEY_REFUSED:    # a refused key is the admin's at once, not at tomorrow's check
            what = f"{action.lower()} of {doc}" if doc else action.lower()
            self._alert("job_failed", f"DocKitchen ({self.cfg.instance}): the {what} (asked by {name}) stopped: {reason}")
        _publish("job_finished", doc=doc, job=job_id, status=status, by=name, action=action, stopped=shown == "stopped",
                 line=finished_line(name, action, shown, reason, unchanged=tool in jobs.TAKE_BACK_TOOLS), reason=reason)

    def _record_spend(self, s: Session, row: Job, job: dict) -> None:
        """`job_spend` (C23): the calls this run of the job made and what they cost (None for a subscription backend,
        which bills no dollars), by the person who asked. Nothing for a run that made no call."""
        calls = len(jobs.call_seconds(self._folder(row.id) / "log.txt"))
        cost = job.get("cost_usd")
        if not calls and cost is None:
            return
        who = s.scalar(select(Account).where(Account.user_id == row.requester_id)) if row.requester_id else None
        audit.record(s, "job_spend", who, job=row.id, tool=row.tool, doc=row.doc, backend=row.backend, via=row.via,
                     status=row.status, calls=calls, cost_usd=float(cost) if cost is not None else None,
                     requester=row.requester_id)

    @staticmethod
    def _record_pack_fetches(s: Session) -> None:
        """`pack_fetched` (0.7): the packs.lock entries this job's worker fetched for the first time (packs.root leaves
        them in the instance's state folder for the server to write). Never raises."""
        try:
            from dockitchen import packs
            packs.audit_fetches(s)
        except Exception:  # noqa: BLE001 - an audit row that cannot be written never stops the queue
            LOG.exception("could not audit pack fetches")

    @staticmethod
    def _dead(job: dict, d: Path) -> bool:
        from dockitchen import portable
        pid = job.get("pid")
        return isinstance(pid, int) and not portable.pid_alive(pid) and not portable.lock_held(d / jobs.ALIVE)

    def _mark_lost(self, d: Path) -> None:
        with jobs._lock(self.root):
            job = jobs._load(d)
            if job.get("status") == "running":
                spent = jobs.spend_so_far(job, self.root)       # the calls it made before it was lost were paid for
                jobs._write(d / "job.json", {**job, "status": "lost",
                                             **({"cost_usd": spent} if spent is not None else {})})

    @staticmethod
    def _audit_agent_unpublish(s: Session | None, row: Job, job: dict, d: Path, state: str) -> None:
        """What only the takedown itself learns, for an MCP unpublish (0.7 review): a post recorded as a draft that was
        live in the service (the result's `live_in_service`) is audited `unpublish_live_by_agent`; one the takedown
        refused (live_gate.UNPUBLISH_REFUSED, exit 2) `unpublish_refused`. The row written when it was asked stays.
        Never raises."""
        if row.tool != "unpublish" or row.via != "mcp":
            return
        try:
            res = jobs._read(d / "result.json") or {}
            rec = res.get("record") if isinstance(res.get("record"), dict) else {}
            call = next((c for c in job.get("calls") or [] if c and c[0] == "unpublish"), [])
            target = next((a[7:] for a in call if isinstance(a, str) and a.startswith("--from=")), "")
            who = (s.scalar(select(Account).where(Account.user_id == row.requester_id))
                   if s is not None and row.requester_id else None)
            fields = {"job": row.id, "via": row.via, "requester": row.requester_id, "doc": row.doc, "target": target}
            error = str(res.get("error") or rec.get("error") or "")
            if state == "failed" and live_gate.UNPUBLISH_REFUSED in error:
                audit.record(s, "unpublish_refused", who, reason=error[:2000], **fields)
            elif state == "done" and rec.get("live_in_service"):
                name = who.name if who is not None else row.requester_id
                audit.record(s, "unpublish_live_by_agent", who, agent="mcp", **{"for": name}, **fields)
        except Exception:  # noqa: BLE001 - an audit row that cannot be written never stops the queue
            LOG.exception("could not audit the unpublish job %s", row.id)

    def _copy(self, row: Job, job: dict) -> None:
        """made_commit, cost and the usage limit's reset time, from job.json into the row."""
        row.made_commit = bool(job.get("made_commit")) or self._moved_on(job)
        if job.get("cost_usd") is not None:     # a job that paused or was lost and ran again keeps what it spent
            row.cost_usd = (row.cost_usd or 0) + Decimal(str(job["cost_usd"]))
        limit = job.get("usage_limit")
        if isinstance(limit, dict) and limit.get("resets_at"):
            row.resets_at = _time(limit["resets_at"])
        row.pid = job.get("pid") if isinstance(job.get("pid"), int) else row.pid

    def _moved_on(self, job: dict) -> bool:
        """Did the document's clone move on from where the job started (it committed)? False when that is unknown."""
        start = job.get("start_head")
        if not start:
            return False
        head = jobs._head(self.root, job.get("doc"))
        return head is not None and head != start

    def _error(self, d: Path, job: dict) -> str:
        try:
            res = jobs._read(d / "result.json")
            rec = res.get("record")
            err = res.get("error") or (rec.get("error") if isinstance(rec, dict) else None)
        except (OSError, ValueError):
            err = None
        return str(err or job.get("error") or f"the job failed (exit {job.get('code')})")[:2000]

    def _reset(self, row: Job) -> None:
        row.status = JobStatus.QUEUED.value
        row.pid = row.claimed = row.started = row.finished = None
        row.made_commit = False

    def _rewind(self, job_id: str, requeue: bool = True) -> None:
        """Drop the steps the job added whose run did not finish (as a cancel does), then queue it again to run whole:
        otherwise its `add` would make a second step and orphan the first."""
        d = self._folder(job_id)
        with jobs._lock(self.root):
            job = jobs._load(d)
            if job.get("status") != "lost":     # a paused job: cancel's cleanup takes only running or lost ones
                jobs._write(d / "job.json", {**job, "status": "lost"})
        try:
            jobs.cancel(job_id, self.root)
        except jobs.JobError as e:
            LOG.warning("job %s: cleanup before it runs again: %s", job_id, e)
        if requeue:
            jobs.requeue(job_id, self.root)

    def _cleanup_of(self, row: Job, job: dict, state, strict: bool) -> bool | None:
        """The cleanup settling `row` from `state` needs: None for none, else whether the job is queued again after it
        (`_rewind`'s `requeue`). A lost job that committed, or a publish or unpublish, is not queued again (`_lost`)."""
        if state == "paused":
            return True
        if state == "cancelled":
            return False if strict and "dropped" not in job else None
        if state == "lost":
            committed = bool(job.get("made_commit")) or self._moved_on(job)
            return not (row.tool in SITE_TOOLS or committed)
        return None

    def _clean_then_settle(self, job_id: str, job: dict, state, strict: bool, requeue: bool, made: bool) -> None:
        """Run a settle's cleanup with no lock held (it may wait on the clone's git sync lock), then settle the row
        under the row lock, and tell what it did once that lock is let go. The lock order stays the rule: the row lock
        is never held while the git lock is waited for. A cancel that got to the row while the cleanup ran wins: the
        row stays cancelled and job.json is made to say so too (the cleanup may have queued it again), and the cancel
        is told here, once job.json says cancelled. The job id is in `_cleaning` from the moment the settle queued this
        until the row is settled: a cancel then only turns the row cancelled and leaves the stopping and dropping to
        this cleanup (0.7.2 server/CLI review: its own `jobs.cancel` found job.json already moved on, was refused
        "has finished", put the row back running, and the job was queued to run again)."""
        after: list[Callable[[], None]] = []
        try:
            self._rewind(job_id, requeue=requeue)
            with self._lock:
                with self._session() as s:
                    row = s.get(Job, job_id)
                    if row is None or row.status != "running":
                        if row is not None and row.status == "cancelled":
                            d = self._folder(job_id)
                            left = self._job_json(job_id)
                            if left is not None and left.get("status") != "cancelled":
                                jobs._update(d, status="cancelled", finished_at=jobs._now())
                            ended = ("cancelled", row.doc, row.id, row.tool, self._name(row))
                            after.append(lambda: self._cancelled(job_id, ended))
                    else:
                        ended = self._ended(s, row, job, job_id, state, strict, None, made)
                        self._queue_tells(job_id, ended, after)
                self._done_cleaning(job_id)
        except BaseException:
            with self._lock:
                self._done_cleaning(job_id)
            raise
        self._tell(after)

    def _done_cleaning(self, job_id: str) -> None:
        """One deferred cleanup of `job_id` is over (under the row lock)."""
        n = self._cleaning.get(job_id, 0) - 1
        if n > 0:
            self._cleaning[job_id] = n
        else:
            self._cleaning.pop(job_id, None)

    def _lost(self, s: Session, row: Job, job: dict, made: bool | None = None) -> None:
        """A worker that is gone, its cleanup done (`_clean_then_settle`): its row `lost` when it committed (the commit
        stays, the job is not run again on top of it; what it left unfinished was dropped), else the job was queued
        again, keeping its place. `made`: made_commit as read before the cleanup (whose drops commit too)."""
        self._copy(row, job)
        if made is not None:
            row.made_commit = made
        if row.tool in SITE_TOOLS:      # F3: it may have published before its commit: running it again could publish twice
            row.status, row.finished = "lost", self.clock()
            row.error = (f"the {row.tool} job was stopped before it finished; it may have changed the destination "
                         f"already: check the destination before you {row.tool} again")
            return
        if row.made_commit:
            row.status, row.finished = "lost", self.clock()
            row.error = "the job's worker was lost after it committed; its commit stays"
            return
        self._reset(row)

    # --- pauses ---

    def pause(self, backend: str, until: datetime) -> None:
        """Hold the queue of `backend` (claim no new job for it) until `until`."""
        with self._session() as s:
            self._pause(s, backend, until)

    @staticmethod
    def _pause(s: Session, backend: str, until: datetime) -> None:
        backend = _canon(backend)
        stmt = pg_insert(BackendPause).values(backend=backend, until=until, reason="usage limit")
        s.execute(stmt.on_conflict_do_update(index_elements=["backend"], set_={"until": until}))

    def _lift(self) -> None:
        with self._session() as s:
            s.execute(delete(BackendPause).where(BackendPause.until <= self.clock()))

    # --- claim ---

    def _claim(self) -> None:
        """Start queued rows up to the caps, oldest first; none while the drain mark is set (they stay queued)."""
        with self._lock:
            claimed: list[tuple[str, str]] = []
            with self._session() as s:
                drain.claim_lock(s)         # so a drain that has set its mark sees every row this claim makes running
                if drain.is_draining(s):
                    return
                running = list(s.scalars(select(Job).where(Job.status == "running")))
                total = len(running)
                by_kind = Counter(self.backend_kind(r.backend or "") for r in running)
                paused = set(s.scalars(select(BackendPause.backend)))
                queued = list(s.scalars(select(Job).where(Job.status == "queued")
                                        .order_by(Job.created, Job.id).with_for_update(skip_locked=True)))
                now = self.clock()
                for row in queued:
                    if total >= self.cfg.caps.server:
                        break
                    backend = row.backend or ""
                    kind = self.backend_kind(backend)
                    if kind != "none":
                        cap = self.cfg.caps.subscription if kind == "subscription" else self.cfg.caps.api
                        if _canon(backend) in paused or by_kind[kind] >= cap:
                            continue
                    try:
                        budgets.check(s, row.requester_id or "", kind, row.estimate_calls or 0, now, self.cfg.budgets,
                                      at="claim", exclude_job=row.id, kind_of=self.backend_kind,
                                      inflight=self._inflight)
                    except BudgetExceeded as e:     # stays queued; asked again each tick (a new UTC day lifts the daily one)
                        if row.tool == "attribute":     # paid attribution: refused now, the match says why (Retry)
                            reason = str(e.result.get("line") or e)
                            row.status, row.finished, row.error = "failed", now, reason
                            self._attribution_refused(row, reason)
                        continue
                    row.status, row.claimed = JobStatus.RUNNING.value, now
                    total += 1
                    by_kind[kind] += 1
                    claimed.append((row.id, backend, row.doc, row.tool, row.via, self._name(row)))
            for job_id, backend, doc, tool, via, name in claimed:
                self._launch(job_id, backend)
                _publish("job", doc=doc, job=job_id, status="running", by=name, via=VIA.get(via, VIA["app"]),
                         action=jobs.label(tool))

    def _launch(self, job_id: str, backend: str) -> None:
        try:
            job = jobs._load(self._folder(job_id))
            rec = job.get("requester")
            requester = Requester(**rec) if isinstance(rec, dict) else None
            if job.get("tool") in SITE_TOOLS:
                env = self._publish_env(job, requester)
            else:
                env = self._worker_env(backend, requester)
                if job.get("tool") == "ci" and os.environ.get(CI_TOKEN_ENV):
                    env["GH_TOKEN"] = os.environ[CI_TOKEN_ENV]      # only a ci job opens pull requests (Task 36)
            pid = jobs.launch(self.root, job_id, env)
        except (jobs.JobError, TypeError, ValueError) as e:
            self._finish(job_id, "failed", f"the job could not start: {e}")
            return
        with self._session() as s:
            s.execute(update(Job).where(Job.id == job_id, Job.status == "running")
                      .values(pid=pid, started=self.clock()))

    def _finish(self, job_id: str, status: str, error: str | None = None) -> None:
        with self._session() as s:
            s.execute(update(Job).where(Job.id == job_id, Job.status == "running")
                      .values(status=status, finished=self.clock(), error=error))

    def _publish_env(self, job: dict, requester) -> dict[str, str]:
        """A publish job's worker: `worker_env`'s base with no model credential (a publish makes no model call), plus the
        secret its destination names. Only a publish job gets one (Task 24)."""
        out = backend_env.worker_env("", requester, self.root, user_config=settings_models.worker_config(self.cfg),
                                     extra=backend_env.tuning())
        out.update(trust_env(self.cfg))      # code_approval: off
        out["DOCKITCHEN_SERVER_JOB"] = "1"
        out["DOCKITCHEN_SERVER"] = "1"
        out["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"      # no OS keychain lookup from a publish worker
        out.update(self._destination_secrets(job))
        for k in (live_gate.ENV, live_gate.AGENT_ENV, live_gate.AGENT_FOR_ENV):
            out.pop(k, None)
        if job.get("tool") in live_gate.PERSON_TOOLS and job.get("person") is True:
            out.update(live_gate.person_env())      # the app's Publish box or Unpublish asked (job.json's `person`)
        elif requester is not None and requester.via == "mcp":     # an agent: its publish records it (0.6.5)
            out.update(live_gate.agent_env({"name": "mcp", "for": requester.name}))
        return out

    def _destination_secrets(self, job: dict) -> dict[str, str]:
        """The server's values of the `PUBLISH_` variables a job's destination names as its `secret` setting
        (command.server_secrets, the same rule the Publish box's check uses): a publish's `--to=`, an unpublish's
        `--from=`."""
        from dockitchen.publishers.command import server_secrets
        target = next((str(a).split("=", 1)[1] for call in job.get("calls") or [] for a in call
                       if str(a).startswith(("--to=", "--from="))), None)
        return server_secrets(target)

    def _worker_env(self, backend: str, requester) -> dict[str, str]:
        """The worker's whole environment: `env.worker_env`'s allowlist for the job's backend, plus the credentials of
        every other backend the configuration names (a job's roles and steps may use any of them). Never the server's
        own variables."""
        models = settings_models.effective(self.cfg)      # the file's models with the admin's roles (C8)
        out = backend_env.worker_env(backend, requester, self.root, user_config=settings_models.worker_config(self.cfg),
                                     secret=models.secret, extra=backend_env.tuning())
        named = [models.backend, models.default, *models.roles.values(), *models.steps.values()]
        others: list[str] = []
        for i, v in enumerate(named):
            if not v:
                continue
            name = _canon(v if i == 0 else (parse_model(v)[0] or models.backend or backend))
            if name != backend and name not in others:
                others.append(name)
        for name in others:
            creds = backend_env.backend_env(name, os.environ, models.secret if isinstance(models.secret, dict) else None)
            out.update({k: v for k, v in creds.items() if k not in backend_env.BASE})
        out.update(trust_env(self.cfg))      # code_approval: off
        out["DOCKITCHEN_SERVER_JOB"] = "1"      # the dollar-billed backends then refuse a model prices.py cannot price
        out["WRITER_BACKEND"] = resolved_backend(self.cfg)      # the server's choice, whatever env.tuning() carried
        return out

    # --- cancel and reconcile ---

    def cancel(self, job_id: str, by, is_admin: bool = False) -> dict:
        """Stop a queued or running job: its processes and everything they started are gone (SIGTERM, then SIGKILL
        after `jobs.CANCEL_GRACE_S`), what it left half done is dropped, the row is `cancelled`. Only the job's own
        requester (`by.key`) or an admin may cancel: `NotAllowed` otherwise. JobError when it has finished or there is
        no such job."""
        queued = False
        with self._lock:
            with self._session() as s:
                row = s.get(Job, job_id)
                if row is None:
                    raise jobs.JobError(f"no job {job_id}")
                if not is_admin and (by is None or row.requester_id != getattr(by, "key", None)):      # fails closed
                    raise NotAllowed(f"job {job_id} is another account's: only its requester or an admin may cancel it")
                if row.status not in ("queued", "running"):
                    raise jobs.JobError(f"job {job_id} has finished")
                was = row.status
                row.status, row.finished = JobStatus.CANCELLED.value, self.clock()
                row.error = f"cancelled by {getattr(by, 'name', None) or getattr(by, 'user_id', None) or 'someone'}"
                ended = ("cancelled", row.doc, row.id, row.tool, self._name(row))
                if was == "running" and job_id in self._cleaning:
                    # a settle's deferred cleanup is stopping and dropping it already (`_clean_then_settle`): it finds
                    # the row cancelled, makes job.json say so, and tells the cancel; a `jobs.cancel` here would find
                    # job.json moved on and be refused
                    return {"job": job_id, "status": "cancelled", "dropped": []}
            if was == "queued":
                d = self._folder(job_id)
                if self._job_json(job_id) is not None:
                    jobs._update(d, status="cancelled", finished_at=jobs._now())
                queued = True
        if queued:              # told once the row lock is let go (0.7.1): a ci job's prune can wait on the git lock
            self._cancelled(job_id, ended)
            return {"job": job_id, "status": "cancelled", "dropped": []}
        try:
            out = jobs.cancel(job_id, self.root)        # outside the row lock: it can take the whole grace
            cost = (self._job_json(job_id) or {}).get("cost_usd")
            if cost is not None:
                with self._session() as s:
                    s.execute(update(Job).where(Job.id == job_id)
                              .values(cost_usd=func.coalesce(Job.cost_usd, 0) + Decimal(str(cost))))
            with self._session() as s:
                row = s.get(Job, job_id)
                if row is not None:
                    self._record_spend(s, row, self._job_json(job_id) or {})
        except jobs.JobError:
            if (self._job_json(job_id) or {}).get("status") in ("queued", "cancelled"):
                # a settle's cleanup got there first (`_rewind` cancels, then queues again): the row stays cancelled,
                # and job.json is brought to match; putting the row back running would have it queued to run again
                jobs._update(self._folder(job_id), status="cancelled", finished_at=jobs._now())
                self._cancelled(job_id, ended)
                return {"job": job_id, "status": "cancelled", "dropped": []}
            with self._session() as s:                  # it finished while we were stopping it: settle tells how
                s.execute(update(Job).where(Job.id == job_id, Job.status == "cancelled")
                          .values(status="running", finished=None, error=None))
            raise
        self._cancelled(job_id, ended)
        return out

    def _cancelled(self, job_id: str, ended: tuple) -> None:
        """Tell the pages (job_finished) once job.json says cancelled too: a page refreshes its document's state on
        the event, and a job.json still live then showed the job as running with nothing to refresh it again (0.6.2)."""
        self._finished_event(*ended)
        if ended[3] == "ci":
            self._ci_settled(job_id, "cancelled")

    def reconcile(self) -> list[str]:
        """After a restart: running rows whose worker is gone become `lost`, after their `made_commit` is copied from
        job.json; a lost job that made no commit is queued again. The ids of the rows found lost."""
        with self._tick_lock:
            return self._settle(strict=True)

    # --- the thread ---

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="dockitchen-executor", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the thread must outlive one bad pass
                LOG.exception("executor tick failed")

    def halt(self) -> None:
        """Ask the thread to stop after the pass it is in, without waiting: a shutdown's first step (0.6.2), so no new
        pass starts while the server waits for its connections or after its database has gone. `stop` waits. The first
        call notes when, the start of the stop's deadline (`signalled`)."""
        if self.signalled is None:
            self.signalled = time.monotonic()
        self._stop.set()

    def hurry(self) -> None:
        """A second SIGTERM or Ctrl-C during a stop: `stop_jobs` stops the running jobs now instead of waiting."""
        self._hurry.set()

    def stop_jobs(self, wait_s: float, grace_s: float = jobs.CANCEL_GRACE_S, deadline: float | None = None) -> list[str]:
        """A server stop's last executor step, after the thread has stopped and while the database is still up (0.7.1).
        Wait up to `wait_s` seconds (less after `hurry`) for the running jobs' workers to end; then stop those still
        running, each with its calls and everything they started (SIGTERM, SIGKILL after `grace_s`), all at once,
        holding each clone's git sync lock as a cancel does (waiting a few seconds at most, so a kill never lands
        mid-commit or mid-push); then settle every running row as a restart's `reconcile` does: a stopped job that made
        no commit has what it left half done dropped and is queued again (it runs whole on the next start), one that
        committed is `lost` with its commit kept, and a publish or unpublish is `lost` (it may have published). Under
        systemd's KillMode=mixed, whatever is left when serve exits is SIGKILLed mid-write: this is what stops that.
        `deadline` (time.monotonic()) bounds the lock waits and the settle: what is not settled by then the next start
        settles. Runs once: a second call (Prepared.close after the lifespan) returns [] at once. The ids of the jobs it
        had to stop. Never raises."""
        with self._jobs_stopped_guard:
            if self._jobs_stopped:
                return []
            self._jobs_stopped = True

        def left_s(cap: float) -> float:
            return cap if deadline is None else max(0.0, min(cap, deadline - time.monotonic()))
        stopped: list[str] = []
        try:
            running = self._running_ids()
            if not running:
                return []
            LOG.warning("stopping: waiting up to %g s for %d running job(s) to end: %s", round(wait_s, 1), len(running),
                        " ".join(running))
            end = time.monotonic() + max(0.0, wait_s)
            left = running
            while True:
                left = [j for j in left if self._worker_alive(j)]
                if not left or time.monotonic() >= end or self._hurry.is_set():
                    break
                self._hurry.wait(0.25)
            if left:
                LOG.warning("stopping: %d job(s) still running; stopping them (each runs again from the start on the "
                            "next start unless it had committed): %s", len(left), " ".join(left))
                with contextlib.ExitStack() as locks:
                    for folder in dict.fromkeys(self._clone_of(j) for j in left):
                        if not locks.enter_context(jobs._sync_lock(folder, wait=left_s(STOP_SYNC_WAIT_S))):
                            LOG.warning("stopping: a git commit, pull or push in %s was still running; stopping its "
                                        "job anyway: check git status", folder)
                    killers = [threading.Thread(target=self._stop_worker, args=(j, grace_s), daemon=True) for j in left]
                    for t in killers:
                        t.start()
                    for t in killers:
                        t.join(grace_s + 15)
                stopped = left
            if not self._tick_lock.acquire(timeout=left_s(TICK_LOCK_WAIT_S)):
                LOG.warning("stopping: an executor pass is still running; the next start settles the stopped jobs")
                return stopped
            try:
                self._settle(strict=True, deadline=deadline)
            finally:
                self._tick_lock.release()
        except Exception:  # noqa: BLE001 - a stop must go on to its database and exit
            LOG.exception("stopping the running jobs failed; the next start settles them")
        return stopped

    def _clone_of(self, job_id: str) -> Path:
        """The folder whose git sync lock covers a job's commits: its document's clone, else the workspace."""
        doc = (self._job_json(job_id) or {}).get("doc")
        folder = jobs._docs_dir(self.root) / doc if doc else self.root
        return folder if folder.is_dir() else self.root

    def _worker_alive(self, job_id: str) -> bool:
        job = self._job_json(job_id)
        if job is None or job.get("status") != "running":
            return False
        d = self._folder(job_id)
        return jobs._alive(job, d) and not self._dead(job, d)

    def _stop_worker(self, job_id: str, grace_s: float) -> None:
        try:
            job = self._job_json(job_id)
            if job is not None:
                jobs.stop_worker(job, self._folder(job_id), grace_s)
        except Exception:  # noqa: BLE001
            LOG.exception("could not stop the worker of job %s", job_id)

    def stop(self, drain: bool = True) -> None:
        """Stop the thread. `drain`: let the pass it is in finish (up to 60 s) and claim nothing more; otherwise wait
        only a moment. The workers are detached and are left running (`stop_jobs` stops them, under systemd)."""
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=60 if drain else 2)
        self._thread = None
