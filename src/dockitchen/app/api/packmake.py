"""Save as pack… and Share pack (0.7 P11): the app's side of `dockitchen pack new` and `dockitchen pack share`.

    GET  /api/packs/made    {items, packs, can_share, share_note}: the workspace's voices, reviewers and templates as
                            `pack new --from` items ({item, label}), the packs it made ({name, summary, contents,
                            shared: {repo, tag, shared_at} | null}), and whether this server can share
    POST /api/packs/new     {name, from: [item...], summary?, licence?, save?: bool, force?: bool}: `pack new`, a dry
                            run unless `save` (the page shows the files, what was taken out and any problem first)
    POST /api/packs/share   {name, repo?, tag?, list?: bool, contact?, pr?: bool}: `pack share`; with `list`, the index entry;
                            with `pr` too, the index pull request (gh)

Both writes are the CLI in a child process (bridge.run_cli), like every other write. Sharing pushes with the git login
of the computer DocKitchen runs on, so it runs only on a laptop (`dockitchen start`) or a single-user server: on a
team server that login is the server's, not the person's, and the answer is 409 with the command to run on their own
computer. "Share", never "publish": publish is what a document does to a site.
"""
from __future__ import annotations

import re

from dockitchen.app import bridge, events
from dockitchen.app.routes import ApiError, Request, route

_NAME = re.compile(r"\A[a-z][a-z0-9-]{0,38}[a-z0-9]\Z")
_ITEM = re.compile(r"\A(voices|reviewers|judges|rubrics|illustrators|templates)/[a-z0-9][a-z0-9-]{0,63}\Z")
_TAG = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._+-]{0,99}\Z")
_LICENCE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9.+-]{0,63}\Z")
SUMMARY_MAX = 200


def _body(req: Request) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _name(body: dict) -> str:
    name = body.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise ApiError(400, "A pack name is 2-40 lowercase letters, digits and dashes, starting with a letter.")
    return name


def can_share(req: Request) -> bool:
    """True on a laptop or a single-user server (its git login is the person's), and outside a server."""
    cfg = getattr(req.server, "cfg", None)
    if cfg is None:
        return True
    return bool(getattr(cfg, "laptop", False) or getattr(cfg, "single_user", False))


def _items() -> list[dict]:
    from dockitchen.engine.content import content_dirs
    out, seen = [], set()

    def add(item: str, label: str) -> None:
        if item not in seen and _ITEM.match(item):
            seen.add(item)
            out.append({"item": item, "label": label})

    for d in content_dirs("personas"):
        for skill in sorted((d / "writers").glob("*/SKILL.md")):
            add(f"voices/{skill.parent.name}", f"Voice: {skill.parent.name}")
        for group, word in (("reviewers", "Reviewer"), ("judges", "Judge"), ("rubrics", "Rubric"),
                            ("illustrators", "Illustrator")):
            for f in sorted((d / group).glob("*.md")):
                add(f"{group}/{f.stem}", f"{word}: {f.stem}")
    for d in content_dirs("templates"):
        for t in sorted(d.glob("*/template.yaml")):
            if not t.parent.name.startswith("_"):
                add(f"templates/{t.parent.name}", f"Template: {t.parent.name}")
    return out


def _made() -> list[dict]:
    from dockitchen.packs import make, manifest, share
    root = bridge.root()
    out = []
    for name in make.made(root):
        folder = make.folder_of(name, root)
        data = manifest.parse((folder / manifest.FILE).read_text(encoding="utf-8"))[0] or {}
        rec = share.record(folder)
        out.append({"name": name, "summary": str(data.get("summary") or ""), "contents": data.get("contents") or {},
                    "shared": {k: str(rec.get(k) or "") for k in ("repo", "tag", "shared_at")} if rec else None})
    return out


@route("GET", "/api/packs/made")
def packs_made(req: Request) -> dict:
    with bridge.reads():
        items, packs = _items(), _made()
    ok = can_share(req)
    return {"items": items, "packs": packs, "can_share": ok,
            "share_note": "" if ok else "Sharing pushes with your own git login, so run it on your computer: "
                                        "dockitchen pack share <name> --repo <the git URL of a repo you own>"}


@route("POST", "/api/packs/new")
def pack_new(req: Request) -> dict:
    body = _body(req)
    name = _name(body)
    items = body.get("from")
    if not isinstance(items, list) or not items or len(items) > 100 or \
            not all(isinstance(i, str) and _ITEM.match(i) for i in items):
        raise ApiError(400, "Tick at least one voice, reviewer or template to put in the pack.")
    argv = ["pack", "new", name, "--from", *items]
    files = {}
    summary = body.get("summary")
    if isinstance(summary, str) and summary.strip():
        if len(summary) > SUMMARY_MAX:
            raise ApiError(400, f"The summary is one line of at most {SUMMARY_MAX} characters.")
        files["summary.txt"] = summary
        argv += ["--summary-file", "{file:summary.txt}"]
    licence = body.get("licence")
    if isinstance(licence, str) and licence.strip():
        if not _LICENCE.match(licence.strip()):
            raise ApiError(400, "The licence is an SPDX id, such as CC-BY-4.0.")
        argv += ["--licence", licence.strip()]
    if body.get("force"):
        if body.get("save"):
            _may_overwrite(req, name)
        argv.append("--force")
    if not body.get("save"):
        argv.append("--dry-run")
    out = bridge.run_cli(argv, files)
    if out.get("saved"):
        events.publish("settings")
    return _clean(out)


def maker(name: str) -> str:
    """The email of the account that first saved the pack `name` (the `Requested-by:` of the commit that added its
    dockitchen.pack.yaml), lowercased; "" when it can't be told."""
    from dockitchen import gitsync
    from dockitchen.packs import make, manifest
    root = bridge.root()
    folder = make.folder_of(name, root)
    p = gitsync._run(root, "log", "--diff-filter=A", "--format=%B%x00", "--", (folder / manifest.FILE).as_posix())
    bodies = [b for b in (p.stdout or "").split("\0") if b.strip()] if p.returncode == 0 else []
    if not bodies:
        return ""
    m = re.search(r"^Requested-by:.*<([^<>\s]+@[^<>\s]+)>", bodies[-1], re.M)
    return m.group(1).lower() if m else ""


def _may_overwrite(req: Request, name: str) -> None:
    """On a team server, saving over a pack that exists (`force`) is for an admin or the account that made it."""
    if can_share(req) or req.account is None:
        return                      # a laptop or a single-user server: the one person's own packs
    from dockitchen.packs import make
    with bridge.reads():
        exists = make.folder_of(name, bridge.root()).exists()
        made_by = maker(name) if exists else ""
    if not exists or getattr(req.account, "role", "") == "admin":
        return
    if made_by and made_by == str(getattr(req.account, "email", "") or "").lower():
        return
    raise ApiError(403, f"The pack {name} was made by someone else: only they or an admin can save over it. "
                        "Save yours under another name.")


@route("POST", "/api/packs/share")
def pack_share(req: Request) -> dict:
    body = _body(req)
    name = _name(body)
    if not can_share(req):
        raise ApiError(409, "Sharing pushes with your own git login, and this server's login is not yours. Run it on "
                            f"your computer: dockitchen pack share {name} --repo <the git URL of a repo you own>",
                       command=f"dockitchen pack share {name}")
    argv = ["pack", "share", name]
    repo = body.get("repo")
    if isinstance(repo, str) and repo.strip():
        from dockitchen.packs.share import repo_problem
        if why := repo_problem(repo.strip()):
            raise ApiError(400, why)
        argv.append(f"--repo={repo.strip()}")
    tag = body.get("tag")
    if isinstance(tag, str) and tag.strip():
        if not _TAG.match(tag.strip()):
            raise ApiError(400, "A tag is letters, digits, dots and dashes, such as v1.2.0.")
        argv.append(f"--tag={tag.strip()}")
    if body.get("list"):
        argv.append("--list")
        contact = body.get("contact")
        if isinstance(contact, str) and contact.strip():     # the index needs one; the repo's issues page by default
            from dockitchen.packs.share import contact_problem
            if why := contact_problem(contact.strip()):
                raise ApiError(400, why)
            argv.append(f"--contact={contact.strip()}")
        if body.get("pr"):
            argv.append("--pr")
    out = bridge.run_cli(argv, extra_env=_git_login_env())
    events.publish("settings")
    return _clean(out)


# The person's git login, which the CLI child's scrubbed environment leaves out: their SSH agent, and the tokens git and
# gh read. Passed only to `pack share`, and only where sharing runs (a laptop or a single-user server: their own).
LOGIN_ENV = ("SSH_AUTH_SOCK", "GIT_SSH_COMMAND", "GIT_SSH", "GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_CONFIG_DIR",
             "GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME")


def _git_login_env() -> dict[str, str]:
    import os
    return {k: os.environ[k] for k in LOGIN_ENV if os.environ.get(k)}


def _clean(out: dict) -> dict:
    """The command's object without the envelope's printed lines (the page shows the fields)."""
    return {k: v for k, v in out.items() if k != "lines"}
