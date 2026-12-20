"""What a second request for a busy document, or one past a budget, gets back: an exception that carries the result
the MCP tool or the HTTP route returns as is."""
from __future__ import annotations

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


def finished_line(name: str, action: str, status: str) -> str:
    """What the pages say when a job on their document ends: "Bea's Review finished: the document has a new draft"."""
    if status == "done":
        return f"{name}'s {action} finished: the document has a new draft"
    if status == "failed":
        return f"{name}'s {action} failed: the document is as it was before it"
    return f"{name}'s {action} was {status}"


class NotAllowed(jobs.JobError):
    """The caller may not do this to the job: it is another account's and the caller is not an admin."""
