"""What a second request for a busy document, or one past a budget, gets back: an exception that carries the result
the MCP tool or the HTTP route returns as is."""
from __future__ import annotations

import re

from dockitchen import jobs
from dockitchen.server.models import Job

VIA = {"mcp": "via Claude Code", "app": "in the web app"}
DRAINING_QUEUED = "the server is being upgraded; your job is queued"    # a queued job while `serve drain` runs


class Busy(Exception):
    """The document already has a queued or running job; `result` is `busy_result`."""

    def __init__(self, result: dict):
        super().__init__(result.get("line", "busy"))
        self.result = result


class BudgetExceeded(Exception):
    """A budget (daily calls, API spend) does not allow the job; `result` says which and when it resets."""

    def __init__(self, result: dict):
        super().__init__(result.get("line", "over budget"))
        self.result = result


def busy_result(row: Job, requester_name: str) -> dict:
    """The answer for a document `row` (its queued or running job) is busy with, as the MCP tools and the app show it."""
    via = VIA.get(row.via, VIA["app"])
    action = jobs.label(row.tool)
    when = row.started or row.claimed or row.created
    return {"busy": True, "by": requester_name, "via": via, "action": action,
            "started_at": when.isoformat() if when else None, "job": row.id,
            "line": f"Busy: {requester_name} ({via}) is running {action}"
                    + (f" (started {when:%H:%M})" if when else ""),
            "next": f"call job_status {row.id} or try again when it finishes"}


def activity(answer: dict) -> str:
    """The page's busy line for a busy answer: "Bea (via Claude Code) is running a review"."""
    action = str(answer.get("action") or "Job")
    words = action.lower()
    what = words if words.startswith(("apply ", "the ")) else ("an " if words[:1] in "aeiou" else "a ") + words
    return f"{answer.get('by') or 'Someone'} ({answer.get('via') or VIA['app']}) is running {what}"


KEY_REFUSED = "the AI model refused the server's key. An admin renews the Claude token (or API key) on the server"
_AUTH = re.compile(r"\b40[13]\b|authentication|unauthori[sz]ed|invalid (?:x-)?api[ -]key|oauth token|please run /login"
                   r"|not logged in|credit balance|permission_error", re.I)
_LIMIT = re.compile(r"usage limit|rate limit|\b429\b|overloaded|\b529\b", re.I)


def plain_reason(error) -> str | None:
    """A failed job's own error (its first, not a later "parent ... has not run") in words a writer can act on (D1a):
    a refused key says who fixes it, a usage limit says wait; anything else is its first line, scrubbed and cut."""
    from dockitchen import notify
    text = " ".join(str(error or "").split())
    if not text:
        return None
    if _AUTH.search(text):
        return KEY_REFUSED
    if _LIMIT.search(text):
        return "the AI model is over its usage limit or busy. Try again later"
    return notify.scrub_error(notify._one_line(re.sub(r"^(?:call \d+: )+", "", text), 200))


def finished_line(name: str, action: str, status: str, reason: str | None = None, unchanged: bool = True) -> str:
    """What the pages say when a job on their document ends: "Bea's Review finished: the document has a new draft".
    A failure says why when it knows (`plain_reason`)."""
    if status == "done":
        return f"{name}'s {action} finished: the document has a new draft"
    if status == "stopped":         # a step stopped (D1a): a draft or rebuild took its unrun step back (jobs._take_back)
        why = f" because {reason}." if reason else "."
        return f"{name}'s {action} stopped{why}" + (" The document is as it was before it" if unchanged else
                                                     " Open the document to see where")
    if status == "failed" and reason:
        return f"{name}'s {action} failed because {reason}. The document is as it was before it"
    if status == "failed":
        return f"{name}'s {action} failed: the document is as it was before it"
    return f"{name}'s {action} was {status}"


class NotAllowed(jobs.JobError):
    """The caller may not do this to the job: it is another account's and the caller is not an admin."""
