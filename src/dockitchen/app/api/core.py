"""The app's core API (Step 2.5, Task 1): the workspace, the event stream and one document's state.

    GET /api/workspace              {name, root, version, user, welcome, setup, git: {branch, state}, laptop,
                                    published_any, documents}; `welcome`: open the Welcome screen for the signed-in
                                    person (api/me.py); `setup`: a laptop server with no model chosen yet (the first
                                    screen, api/setup.py); `laptop`: a laptop-mode server (0.5.3); on one,
                                    `published_any` (any document has a live publish: the Next card) and `documents`
                                    (how many; with none, `/` opens the first page). Off laptop they are false and
                                    null, and nothing is read.
    GET /api/events                 server-sent events (events.py)
    GET /api/docs/{doc}/state       docstate.state(doc) as JSON (`?step=<id>`: the step a step link names), and
                                    `busy`: the busy answer while a server job holds the document (else null)

`git.state` is "clean", "<n> to push", "uncommitted changes" or "not a git repo" (branch null). Git is read with
optional locks off, so reading never touches the index.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from dockitchen.app import bridge, docstate, events
from dockitchen.app.routes import Request, Stream, route


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=root, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=30)


def git_state(root: Path) -> dict:
    try:
        if _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            return {"branch": None, "state": "not a git repo"}
        branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip() or "detached"
        ahead = 0
        if _git(root, "rev-parse", "-q", "--verify", "@{u}").returncode == 0:
            ahead = int(_git(root, "rev-list", "--count", "@{u}..HEAD").stdout.strip() or 0)
        if ahead:
            return {"branch": branch, "state": f"{ahead} to push"}
        dirty = _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip()
        return {"branch": branch, "state": "uncommitted changes" if dirty else "clean"}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"branch": None, "state": "not a git repo"}


def _name(root: Path) -> str:
    from dockitchen import userconfig
    try:
        for name, entry in userconfig.load()["workspaces"].items():
            p = entry.get("path")
            if p and Path(str(p)).expanduser().resolve() == root:
                return name
    except Exception:  # noqa: BLE001 - a broken user config still names the workspace by its folder
        pass
    return root.name


def _laptop(req: Request) -> bool:
    """Is this app served by a laptop-mode server (`laptop: true`)?"""
    return bool(getattr(getattr(req.server, "cfg", None), "laptop", False))


def _setup_needed(req: Request) -> bool:
    """A laptop-mode server that has no model yet: the app opens the first screen."""
    if not _laptop(req):
        return False
    from dockitchen.server import laptop
    return not laptop.credential_set(req.server.cfg)


def _laptop_counts() -> tuple[int, bool]:
    """(documents in the workspace, whether any of them has a live publish), read in memory."""
    from dockitchen import unpublish
    from dockitchen.engine.template_cli import doc_names
    docs = doc_names()
    return len(docs), any(unpublish.is_published(d) for d in docs)


@route("GET", "/api/workspace")
def workspace(req: Request) -> dict:
    from dockitchen import __version__, identity
    from dockitchen.app.api.me import show_welcome
    root = bridge.root()
    who = bridge.current_requester.get()        # on a server: the signed-in account, else the machine's user
    laptop = _laptop(req)
    count, published_any = None, False
    if laptop:
        with bridge.reads():
            count, published_any = _laptop_counts()
    return {"name": _name(root), "root": str(root), "version": __version__, "user": who.user_id if who else identity.user(),
            "welcome": show_welcome(req.account, req.server.cfg), "setup": _setup_needed(req), "git": git_state(root),
            "laptop": laptop, "published_any": published_any, "documents": count}


@route("GET", "/api/events")
def stream(req: Request) -> Stream:
    return Stream(events.stream(req.server.stopping))


@route("GET", "/api/docs/{doc}/state")
def doc_state(req: Request) -> dict:
    step = req.query.get("step")
    if step is not None:
        bridge.check("step", step)
    bridge.check("doc", req.params["doc"])
    with bridge.reads():
        out = docstate.as_json(docstate.state(req.params["doc"], step=step))
    return {**out, "busy": bridge.busy(req.params["doc"])}
