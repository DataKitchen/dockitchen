"""Publish through git (2026-12-01). DocKitchen records where a document should be published as a request file in
the repo; whatever publishes for the workspace (a server, a GitHub Action, a person) runs `dockitchen publish
--pending`, which pulls, publishes each pending request, writes the result back into the same file, commits each
request on its own and pushes once.

    # anyone, on their own machine (then commit and push the new file):
    dockitchen publish-queue request <doc> <target> [--set key=value ...]
    # whatever publishes (--dry-run lists what it would do; --no-pull --no-push when it runs git itself):
    dockitchen publish --pending [--dry-run] [--no-pull] [--no-push] [--json]
    # the queue alone, without git (prints the results as JSON):
    dockitchen publish-queue process [--dry-run]
    # one publish by hand, with the queue's rules and no request file or git:
    dockitchen publish <doc> [<step>] --to <destination> [--set key=value ...]

Targets are the destinations in the workspace's destinations/ folder that run as `server-queue` (Phase 1,
2026-12-03). Settings resolve destination file -> the document's template (its
snapshot) -> the request. A request is pinned: it records the step it publishes and a hash of that step's document,
and the publish refuses it if the document changed since. A request file is
<docs>/<doc>/publish_requests/<YYYYmmdd-HHMMSS>-<target>.yaml with status pending -> done | failed.
A publisher may enforce rules of its own (required sections, image rules); a request it refuses fails with that
reason, and a later request that satisfies them goes through.
A request may name a version (`--head <name>`, 2026-12-09): it is pinned to that version's step, goes to the
version's destination unless a target is named, takes the version's slug, and the publish writes `head` into
published.json, so the delete lock covers only that version and the steps before its branch.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

from dockitchen import portable
from dockitchen.engine.ids import STEP_RE

WRITER = portable.dockitchen_cmd()
RETIRED_RUNS = "claude-" + "session"       # the retired `runs` value, kept out of every other file
RETIRED = "runs: claude-session was retired with the watcher; make it a command destination (how: command)"


def _root() -> Path:
    """The workspace root: the publish commands run there, and request paths print relative to it."""
    from dockitchen.workspace import settings
    return settings().root


def docs_root() -> Path:
    from dockitchen.engine.config import docs_root as dr
    return Path(dr())


def targets() -> dict[str, tuple[str, dict]]:
    """{destination: (publisher, settings)} for every destination the server queue runs (writing/destinations/).
    Queued publishes go live (draft: "false" in the files, 2026-12-01); a request can still ask for draft=true."""
    from dockitchen.engine import templates_lib as tl
    out = {}
    for name in tl.list_destinations():
        try:
            d = tl.load_destination(name)
        except tl.RetiredDestination:       # one retired file must not stop the others; a publish to it is refused
            continue
        if d["runs"] == "server-queue":
            out[name] = (d["how"], dict(d.get("settings") or {}))
    return out


class _Targets(dict):
    """TARGETS kept for older callers: read from writing/destinations/ when first used."""
    def _load(self):
        if not super().__len__():
            self.update(targets())
    def __contains__(self, k): self._load(); return super().__contains__(k)
    def __getitem__(self, k): self._load(); return super().__getitem__(k)
    def __iter__(self): self._load(); return super().__iter__()
    def __len__(self): self._load(); return super().__len__()
    def keys(self): self._load(); return super().keys()
    def items(self): self._load(); return super().items()


TARGETS = _Targets()


# The only settings a publish request may set: what the page says, never where or how it is sent. A request is written
# by Claude from a page's Publish choice, so a prompt injection could write one; `url`, `secret`, `argv`, `path`,
# `site_dir`, `site_repo`, `overwrite` and every other key stay in the destination file, the template, or a hand-run
# `dockitchen publish`. `head` too: a version's publish is asked for with request(head=...), which pins it to that
# version's step.
REQUEST_ALLOWED = frozenset({"slug", "title", "description", "tags", "date", "draft", "author", "topic"})


def _refused(settings: dict | None) -> None:
    bad = sorted(k for k in (settings or {}) if k not in REQUEST_ALLOWED)
    if bad:
        raise SystemExit(f"a publish request may not set {', '.join(bad)} (allowed: "
                         f"{', '.join(sorted(REQUEST_ALLOWED))})")


def _set_arg(k: str, v) -> str:
    """`k=v` for `dockitchen add --set`: a list of `tags` as a comma list (as always), any other list or dict as JSON,
    which `--set` reads back as a list or dict."""
    if isinstance(v, list) and k == "tags":
        return f"{k}={','.join(str(x) for x in v)}"
    if isinstance(v, (list, dict)):
        return f"{k}={json.dumps(v)}"
    return f"{k}={v}"


def _head(doc: str, head: str) -> dict:
    from dockitchen.engine import branches
    h = branches.heads(doc).get(head)
    if not h:
        raise SystemExit(f"{doc} has no version {head!r}")
    return h


def _main_step(doc: str) -> str:
    """A request's default pin: `main`'s shown step (the nearest with a run), never a person's own checkout, so the
    body and the description (from `heads.main_text`) come from the same document on every machine."""
    from dockitchen.engine import heads
    return heads.shown_step(doc, heads.main(doc))


def _infer_head(doc: str, step: str | None) -> tuple[str | None, str | None]:
    """A request without `head` whose pinned step (default: current) belongs to a version publishes that version
    (final fix wave, 2026-12-09): returns (that head or None, the pinned step). The version is decided the way a
    publish step decides it (branches.version_of): the nearest step at or above the pinned one that a branch made or
    that is on a head's trail. So a request from a step after a version's publish step is still that version's."""
    from dockitchen.engine import branches
    pinned = step or _main_step(doc)
    name = branches.version_of(doc, pinned)
    if name and name in branches.heads(doc):
        return name, pinned
    return None, step


def _own_slug(doc: str, head: str, slug) -> None:
    """A version never publishes under another version's slug, or the document's when its own differs."""
    from dockitchen.engine import branches
    owner = branches.slug_owner(doc, head, str(slug or ""))
    if owner:
        h = _head(doc, head)
        raise SystemExit(f"the slug {slug} is {owner}'s; the {h.get('label') or head} version publishes as "
                         f"{h.get('slug') or doc} (leave slug out, or name one of its own)")


def _main_slug(doc: str, slug) -> None:
    """The main trail never publishes under a version's slug: its page is that version's."""
    from dockitchen.engine import branches
    owner = branches.slug_owner(doc, "", str(slug or ""))
    if owner and owner != "the document":
        raise SystemExit(f"the slug {slug} is {owner}'s; the main trail publishes as {doc} "
                         f"(leave slug out, or name one no version uses)")


def _direct(target: str) -> tuple[str, dict] | None:
    """(publisher, settings) of a destination this machine publishes by hand (`runs: local`: `publish --to`, the app's
    Publish box) when its `how` names a publisher that loads here; None for anything else. The destination file is
    read once."""
    from dockitchen.engine import templates_lib as tl
    from dockitchen.publishers import get_publisher
    if target not in tl.list_destinations():
        return None
    d = tl.load_destination(target)
    if d["runs"] != "local":
        return None
    try:
        get_publisher(d["how"])
    except ValueError:
        return None
    return d["how"], dict(d.get("settings") or {})


def resolve(doc: str, target: str, request_settings: dict | None = None, head: str | None = None,
            step: str | None = None, direct: bool = False) -> dict:
    """{publisher, settings}: destination file -> the document's template snapshot (its `set`) -> the request ->
    slug and description defaults. For a version (`head`), the slug defaults to the version's slug, the description
    comes from the request's pinned `step` (else the version's step now), and `head` is set so the publish records
    it in published.json."""
    from dockitchen.engine import templates_lib as tl
    tg = targets()
    if target not in tg and direct:                          # a publish by hand (the app's Publish box), not the queue
        found = _direct(target)
        if found:
            tg = {**tg, target: found}
    if target not in tg:
        raise SystemExit(f"target must be one of {', '.join(tg)} (Google Docs need an interactive session)")
    publisher, base = tg[target]
    _refused(request_settings)
    snap = tl.read_snapshot(doc)
    if snap is not None:
        for d in snap.destinations:
            if d["name"] == target:
                base = dict(d["settings"])
    if head:
        h = _head(doc, head)
        _own_slug(doc, head, (request_settings or {}).get("slug"))
        settings = _defaults(doc, {"slug": h.get("slug") or doc, **(request_settings or {})}, step=step or h["step"])
        return {"publisher": publisher, "settings": {**base, **settings, "head": head}}
    _main_slug(doc, (request_settings or {}).get("slug"))
    return {"publisher": publisher, "settings": {**base, **_defaults(doc, request_settings or {})}}


def _doc_hash(doc: str, step: str) -> str:
    from dockitchen.engine import store
    d = store.latest_document(doc, step)
    return store.sha(d.render()) if d is not None else ""


def request(doc: str, target: str | None, settings: dict, by: str = "", step: str | None = None,
            head: str | None = None) -> Path:
    """Write a pending request, pinned to `step` (default: `main`'s shown step, never a person's checkout) and its document's hash.
    With `head` (a named version), it is pinned to that version's step, the target defaults to the version's
    destination, and the request records `head`. Without `head`, a pinned step on a version's trail names that
    version as the head."""
    tg = targets()
    by = by or os.environ.get("DOCKITCHEN_REQUESTED_BY", "").strip()    # the server's watcher sets it from the Slack sender
    h = None
    inferred = False
    if not head and (docs_root() / doc / "recipe" / "seed.md").exists():
        head, step = _infer_head(doc, step)
        inferred = bool(head)
    if head:
        if not (docs_root() / doc / "recipe" / "seed.md").exists():
            raise SystemExit(f"no Writer document {doc!r}")
        h = _head(doc, head)
        target = target or h.get("destination")
        if not target:
            raise SystemExit(f"version {head!r} has no destination; name a target")
        on = {str(h["step"]), *(str(x) for x in (h.get("trail") or []))}
        _own_slug(doc, head, (settings or {}).get("slug"))
        if step and step not in on and not inferred:     # an inferred head keeps the step it was inferred from
            raise SystemExit(f"step {step} is not on version {head!r} (its steps: {', '.join(sorted(on))}); "
                             f"name one of them or leave --step out")
        step = step or str(h["step"])
    elif (docs_root() / doc / "recipe" / "seed.md").exists():
        _main_slug(doc, (settings or {}).get("slug"))
    if target not in tg:
        raise SystemExit(f"target must be one of {', '.join(tg)} (Google Docs need an interactive session)")
    _refused(settings)
    d = docs_root() / doc
    if not (d / "recipe" / "seed.md").exists():
        raise SystemExit(f"no Writer document {doc!r}")
    if step and step != "seed":
        from dockitchen.engine.steps import list_steps
        if step not in {s.id for s in list_steps(doc)}:
            raise SystemExit(f"no step {step} in {doc}; name one of its steps or leave --step out")
    step = step or _main_step(doc)
    problem = slot_problem(doc, step)
    if problem:
        raise SystemExit(f"not queued: {problem}")
    pin = {"step": step, "doc_sha": _doc_hash(doc, step)} if step and step != "seed" else {}
    # live_gate.py: a person's request says so, and the queue publishes it live; an agent's says which agent and for
    # whom (0.6.5: it publishes as its settings say). With `publish: agents_live: false` an agent's is checked now
    # (refused, or published as a draft when the queue runs)
    r = resolve(doc, target, settings, head=head, step=step if head else None)
    person = _person_or_draft(doc, target, r, settings, f"Publish {doc} live to {_label(target)} when the queue runs?")
    from dockitchen import live_gate
    agent = None if person else live_gate.agent()
    out = d / "publish_requests"
    out.mkdir(exist_ok=True)
    now = dt.datetime.now().astimezone()
    f = out / f"{now:%Y%m%d-%H%M%S}-{target}.yaml"
    from dockitchen import __version__
    f.write_text(yaml.safe_dump({"doc": doc, "target": target, **({"head": head} if head else {}),
                                 "settings": settings, "requested_by": by,
                                 **({"asked_by_person": True} if person else {}),
                                 **({"asked_by_agent": {"name": agent["name"], "for": by or agent["for"]}}
                                    if agent else {}),
                                 "requested_at": now.isoformat(timespec="seconds"), **pin,
                                 "saved_with": f"dockitchen {__version__}", "status": "pending"},
                                sort_keys=False))
    return f


_VERSION = re.compile(r"(?:dockitchen\s+)?(\d+)\.(\d+)\.(\d+)(?:[.+\-]?[A-Za-z0-9.+\-]*)?")


def version_tuple(text) -> tuple[int, int, int] | None:
    """(major, minor, patch) of `dockitchen 0.1.0` or `0.1.0` (a pre-release or local suffix, `0.1.0rc1`, counts as
    its release), compared as numbers (0.0.11 < 0.1.0 < 0.1.10); None for anything else."""
    if not isinstance(text, str):
        return None
    m = _VERSION.fullmatch(text.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def saved_with_problem(req: dict) -> str | None:
    """Why this server may not publish a request, judged by its `saved_with` (Design call 12): None when the key is
    missing (a request made before 0.1.0) or names this version or an older one; the upgrade message when a newer
    dockitchen made it; a re-request message when it is not a version at all. Never raises."""
    from dockitchen import __version__
    saved = req.get("saved_with")
    if saved is None:
        return None
    want = version_tuple(saved)
    if want is None:
        return f"saved_with {saved} is not a version; request the publish again"
    have = version_tuple(__version__)
    if have is None or want <= have:
        return None
    name = "dockitchen " + re.sub(r"^dockitchen\s+", "", saved.strip())
    return f"saved with {name}; upgrade the server to {name}"


def _destination(target: str) -> dict:
    """The destination file of `target`; {} when the workspace has no such file (a target a caller supplies). A
    file that exists but does not load raises, as targets() does: never read a broken file as no rules."""
    from dockitchen.engine import templates_lib as tl
    return tl.load_destination(target) if target in tl.list_destinations() else {}


def slot_problem(doc: str, step: str | None) -> str | None:
    """Why `step`'s draft may not be published: it still has an open slot (a `[story needed: ...]` note or an image
    placeholder, engine/slots.py). None when it has none, or there is no draft yet (that has its own message)."""
    if not step or step == "seed":
        return None
    from dockitchen.engine import store
    from dockitchen.engine.slots import slots_problem
    return slots_problem(store.latest_document(doc, step))


def panel_problem(doc: str, step: str | None, dest: dict) -> str | None:
    """With `requires_panel: true` on the destination, a `review` step of scope `document` that has a run must be
    on `step`'s trail (the step itself or one of its ancestors); else "<target> requires a review round before
    <step>". None when the destination does not ask for one."""
    if dest.get("requires_panel") is not True:
        return None
    from dockitchen.engine import store
    from dockitchen.engine.graph import SEED
    from dockitchen.engine.steps import list_steps
    by_id = {s.id: s for s in list_steps(doc)}
    at, seen = step, set()
    while at and at != SEED and at in by_id and at not in seen:
        seen.add(at)
        s = by_id[at]
        if s.action == "review" and s.scope == "document" and store.latest_run(doc, s.id) is not None:
            return None
        at = s.after
    return f"{dest.get('name') or 'the destination'} requires a review round before {step or SEED}"


def shape_list(doc: str, step: str | None, dest: dict) -> list[str]:
    """What the destination declares a draft must have, checked on `step`'s draft: its `requires` (`section:<slug>`,
    `title-question`) and its `checks` (shape checks). One line per problem; [] when it declares nothing, the draft
    passes, or there is no draft yet (that has its own message)."""
    req = [str(r) for r in dest.get("requires") or []]
    checks = [str(c) for c in dest.get("checks") or []]
    if not (req or checks) or not step or step == "seed":
        return []
    from dockitchen.engine import store
    from dockitchen.engine.templates_lib import shape_problems
    d = store.latest_document(doc, step)
    return [] if d is None else shape_problems(d.render(markers=False), req, checks)


SHAPE_FIX = "Revise the draft to add it, then publish again"


def shape_problem(doc: str, step: str | None, dest: dict) -> str | None:
    """shape_list as the one line a refused publish shows; None when there is nothing to fix. Checked before anything
    runs, so the Publish box's check shows it and a publish never starts on a draft its destination would refuse."""
    probs = shape_list(doc, step, dest)
    if not probs:
        return None
    label = dest.get("label") or dest.get("name") or "the destination"
    return f"{label} needs what this draft lacks: {'; '.join(probs)}. {SHAPE_FIX}"


def pending() -> list[Path]:
    return sorted(p for p in docs_root().glob("*/publish_requests/*.yaml")
                  if (yaml.safe_load(p.read_text()) or {}).get("status") == "pending")


def _defaults(doc: str, settings: dict, step: str | None = None) -> dict:
    """Slug from the doc name and description from the first paragraph (of `main`'s document, the same on every
    machine, or of `step`'s document), unless the request gave them."""
    s = dict(settings)
    s.setdefault("slug", doc)
    if not s.get("description"):
        if step:
            from dockitchen.engine import store
            d = store.latest_document(doc, step)
            raw = d.render() if d is not None else ""
        else:
            from dockitchen.engine import heads
            raw = heads.main_text(docs_root() / doc)       # never a person's current.md (Review Focus 5)
        text = re.sub(r"^<!--.*?-->\s*$\n?", "", raw, flags=re.M)   # drop id markers
        para = next((b for b in re.split(r"\n\s*\n", text)
                     if b.strip() and not b.lstrip().startswith(("#", "<!--", "!", "*", "|", "-"))), "")
        para = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", " ".join(para.split()))
        s["description"] = (para[:152].rsplit(" ", 1)[0] + "…") if len(para) > 155 else para
    return s


def request_env(req: dict) -> dict:
    """The environment a request's publish runs in: who asked (the record's `requested_by`) becomes
    $DOCKITCHEN_REQUESTED_BY, so the publish step's `by:` names them (one process run handles many requests, so the
    caller cannot set it). A record without one keeps the caller's value. $DOCKITCHEN_SYNC is `manual`: only the
    outer command commits."""
    import os
    from dockitchen.gitsync import ENV_REQUESTED_BY
    from dockitchen.gitsync import ENV_SYNC
    env = dict(os.environ)
    env[ENV_SYNC] = "manual"        # the add/publish/drop subprocesses never sync: the caller commits (Design call 9)
    who = str(req.get("requested_by") or "").strip()
    if who:
        env[ENV_REQUESTED_BY] = who
    from dockitchen import live_gate
    for k in (live_gate.ENV, live_gate.AGENT_ENV, live_gate.AGENT_FOR_ENV):
        env.pop(k, None)        # whoever runs the queue: only the request says a person asked (0.6.2), or an agent
    if req.get("asked_by_person") is True:
        env.update(live_gate.person_env())
    else:                       # an agent's request names it and its person; an older one does not say (0.6.5)
        a = req.get("asked_by_agent")
        a = a if isinstance(a, dict) else {}
        env.update(live_gate.agent_env({"name": str(a.get("name") or "queued-request"),
                                        "for": str(a.get("for") or who or "")}))
    return env


def _json_run(argv: list[str], env: dict) -> tuple[int, dict, str]:
    """`dockitchen <argv> --json` in the workspace root: (exit code, its JSON object, the text a failure is reported
    with). On exit 2 stderr ends with the whole error (`error: <text>`, jsonout.run), so that is the text, as stdout
    was before 0.1.0; the object's one-sentence `error` only when stderr is empty."""
    p = subprocess.run(WRITER + [*argv, "--json"], cwd=_root(), capture_output=True, text=True,
                       env=portable.dockitchen_env(env))
    try:
        obj = json.loads(p.stdout)
    except ValueError:
        obj = {}
    obj = obj if isinstance(obj, dict) else {}
    err = (p.stderr or "").strip() or (f"error: {obj['error']}" if obj.get("error") else (p.stdout or "").strip())
    return p.returncode, obj, err


def _add_and_publish(doc: str, publisher: str, settings: dict, pinned: str | None, env: dict, result: dict) -> dict:
    """Add a publish step (after `pinned`, when given) with these settings and run it, as `dockitchen` subprocesses
    in the workspace root. `result` plus status done (step, path, copied, webp_note, overwrote) or failed (error);
    a publish step that failed is dropped again. The new step is `add --json`'s `step`, the publisher's record
    `publish --json`'s `record`."""
    from dockitchen import sitepush
    from dockitchen.notify import ENV_OFF
    env = {**env, ENV_OFF: "off"}       # the publish subprocess never notifies: the caller does, once (Design call 10)
    if result.get("target"):
        env[sitepush.ENV_TARGET] = str(result["target"])     # a server's site push names it in its commit message
    sets = [x for k, v in settings.items() for x in ("--set", _set_arg(k, v))]
    after = ["--after", pinned] if pinned else []
    code, added, err = _json_run(["add", doc, "publish", "--publisher", publisher, *after, *sets], env)
    step = added.get("step") if code == 0 else None
    if not step or not re.fullmatch(STEP_RE, str(step)):    # sNNN or s<stamp>-<user> (engine/ids.py)
        out = {**result, "status": "failed", "error": "could not add the publish step: " + err[-400:]}
    else:
        code, pub, err = _json_run(["publish", doc, step], env)
        if code != 0:
            # A website push failure's own line is the reason (and the server's alert text): keep it whole, ahead
            # of the stderr tail that might cut it off.
            site = next((ln[ln.index(sitepush.MARK):] for ln in err.splitlines() if sitepush.MARK in ln), None)
            tail = err[-600:]
            out = {**result, "status": "failed", "step": step,
                   "error": tail if site is None or site in tail else f"{site[:1000]}\n{tail}",
                   **({"site_sync_failed": True, "site_error": site[:1000]} if site is not None else {})}
            # Drop the step that failed (2026-12-02): left in place it stays `current`, so the next request's step
            # hangs off a step that never ran and fails with "parent sNNN has not run".
            subprocess.run(WRITER + ["drop", doc, step], cwd=_root(), capture_output=True, text=True,
                           env=portable.dockitchen_env(env))
        else:
            rec = pub.get("record") if isinstance(pub.get("record"), dict) else {}
            out = {**result, "status": "done", "step": step, "path": rec.get("path"),
                   "copied": (rec.get("images_copied") or []) + (rec.get("images") or []),
                   "webp_note": rec.get("webp_note"), "overwrote": rec.get("overwrote"),
                   **{k: rec[k] for k in ("pushed", "site_commit", "branch", "url", "note", "recovered", "draft",
                                          "service", "draft_url")
                      if k in rec}}
    return out


def _refuse(path: Path, req: dict, out: dict, dry_run: bool) -> dict:
    """Mark a request failed with `out`'s error (written unless a dry run) and return `out`."""
    if not dry_run:
        req.update({"status": "failed", "error": out["error"],
                    "processed_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")})
        path.write_text(yaml.safe_dump(req, sort_keys=False))
    return out


SERVER_REFUSAL = ("publishing runs inside the server now: a request that arrives by git is not processed. Ask for the "
                  "publish again from the web app or from Claude (request_publish)")


def in_server() -> bool:
    """True in `dockitchen serve` and in what it starts (its workers and children): `prepare` sets DOCKITCHEN_SERVER."""
    return os.environ.get("DOCKITCHEN_SERVER") == "1"


def _refused_in_server(path: Path) -> dict:
    """A request that arrived by git, on a server: listed as refused, never published, the file left as it is."""
    try:
        req = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        req = {}
    return {"file": str(path), "doc": req.get("doc"), "target": req.get("target"), "status": "refused",
            "error": SERVER_REFUSAL}


def process_one(path: Path, dry_run: bool = False) -> dict:
    if in_server():
        return _refused_in_server(path)
    req = yaml.safe_load(path.read_text()) or {}
    doc, target = req.get("doc"), req.get("target")
    problem = saved_with_problem(req)     # before anything else reads it: a newer request may say things we can't
    if problem:
        return _refuse(path, req, {"file": str(path), "doc": doc, "target": target, "status": "failed",
                                   "error": problem}, dry_run)
    if target not in targets():
        return {"file": str(path), "doc": doc, "target": target, "status": "failed", "error": f"unknown target {target!r}"}
    try:
        r = resolve(doc, target, req.get("settings") or {}, head=req.get("head"), step=req.get("step"))
    except SystemExit as e:
        if not req.get("head"):
            raise
        # the version is gone (deleted since the request): fail the request, keep the queue going
        return _refuse(path, req, {"file": str(path), "doc": doc, "target": target, "status": "failed",
                                   "error": str(e)}, dry_run)
    publisher, settings = r["publisher"], r["settings"]
    result = {"file": str(path), "doc": doc, "target": target}
    pinned = req.get("step")
    if pinned and req.get("doc_sha") and _doc_hash(doc, pinned) != req["doc_sha"]:
        return _refuse(path, req, {**result, "status": "failed",
                                   "error": f"the document at {pinned} changed since this request was made; "
                                            f"request the publish again"}, dry_run)
    problem = (slot_problem(doc, pinned or _main_step(doc))
               or panel_problem(doc, pinned or _main_step(doc), _destination(target))   # unpinned: main's step
               or shape_problem(doc, pinned or _main_step(doc), _destination(target)))
    if problem:
        return _refuse(path, req, {**result, "status": "failed", "error": problem}, dry_run)
    from dockitchen import live_gate
    if req.get("asked_by_person") is not True and live_gate.agents_live() \
            and live_gate.is_draft(live_gate.with_default(publisher, settings)) \
            and live_gate._over_live(doc, target, publisher, settings):
        # an agent's draft over a live post would take it off the site: refused here, before a step is added
        return _refuse(path, req, {**result, "status": "failed",
                                   "error": live_gate.draft_over_live(_label(target))}, dry_run)
    if req.get("asked_by_person") is not True and not live_gate.agents_live():  # 0.6.2: a draft, or refused
        problem = live_gate.agent_problem(doc, target, _label(target), publisher, req.get("settings"), settings)
        if problem:
            return _refuse(path, req, {**result, "status": "failed", "error": problem}, dry_run)
        settings = live_gate.as_draft(settings)
    from dockitchen import human_review      # a live publish waits for a person's yes (0.7, team server only)
    held = human_review.problem(doc, pinned or _main_step(doc), target, publisher, settings)
    if held:
        return _refuse(path, req, {**result, "status": "failed", "error": held}, dry_run)
    if dry_run:
        return {**result, "status": "would-publish", "publisher": publisher, "settings": settings,
                **({"step": pinned} if pinned else {})}
    out = _add_and_publish(doc, publisher, settings, pinned, request_env(req), result)
    req.update({k: v for k, v in out.items() if k in ("status", "step", "path", "error", "webp_note", "overwrote")})
    req["processed_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    path.write_text(yaml.safe_dump(req, sort_keys=False))
    return out


def _unapproved(publisher: str, settings: dict) -> list:
    """The code this destination would run that nobody approved (trust.py), without loading or asking: a destination
    plugin file (the workspace's `publishers:` map or a `plugins:` manifest) and a `command` argv. [] under
    DOCKITCHEN_TRUST=all. Bundled and installed destinations are trusted by install."""
    import os
    from pathlib import Path
    from dockitchen import trust
    from dockitchen.publishers import map_entry
    if (os.environ.get(trust.ENV) or "").strip().lower() == "all":
        return []
    items = []
    try:
        path = map_entry(publisher)          # a map entry named like a built-in is never used (decision B)
        if path is not None:
            items = trust.destination_file_items(path)
        elif publisher == "command" and isinstance(settings.get("argv"), list) and settings["argv"] \
                and all(isinstance(a, str) for a in settings["argv"]):
            items = [trust.command_destination_item(settings["argv"], settings)]
        else:
            from dockitchen.plugins import registry
            obj = registry.find("destination", publisher).obj
            if isinstance(obj, dict) and obj.get("module"):
                items = trust.destination_file_items(Path(obj.get("_path", "")).parent / str(obj["module"]))
    except Exception:  # noqa: BLE001 - what cannot be named here is judged when it loads
        return []
    return [i for i in items if not trust.approved(i)]


def _dry_check(doc: str, step: str, publisher: str, settings: dict) -> tuple[list[str], str | None]:
    """What a dry run adds (2026-12-13, additive): the destination's own problems (`validate`, then what `preview`
    refuses) and its preview text. Nothing is written and nothing runs; a destination that cannot load is a problem."""
    from dockitchen.engine import store
    from dockitchen.engine.config import doc_paths
    from dockitchen.publishers import get_publisher
    s = dict(settings)
    s["doc_root"] = str(doc_paths(doc).root)        # always the document's folder, whatever the settings say
    unapproved = _unapproved(publisher, s)
    if unapproved:                       # check mode: no prompt, nothing loaded or run
        return [f"Needs approval: {i.path}" for i in unapproved], None
    try:
        dest = get_publisher(publisher)
        problems = [str(x) for x in dest.validate(s)]
        parent = store.latest_document(doc, step) if step and step != "seed" else None
        if parent is None:
            return problems + ["there is no draft to publish yet"], None
        return (problems, None) if problems else ([], str(dest.preview(parent, s)))
    except Exception as e:  # noqa: BLE001 - a destination that does not load or preview is a problem to show
        return [str(e) or type(e).__name__], None


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def publish_to(doc: str, target: str, settings: dict, step: str | None = None, dry_run: bool = False,
               doc_sha: str | None = None) -> dict:
    """One publish by hand (`dockitchen publish <doc> [<step>] --to <target>`): the queue's resolution and its
    allowed settings (REQUEST_ALLOWED), pinned to `step` (default: `main`'s shown step) the way a request is, with no
    request file and no git. The result has process_one's keys (`file` is None). SystemExit for a bad target, a
    setting a request may not set, or a step the document does not have. With `doc_sha` (what a server pins at the
    request), a document that no longer hashes to it is refused: it changed since the request."""
    if not (docs_root() / doc / "recipe" / "seed.md").exists():
        raise SystemExit(f"no Writer document {doc!r}")
    if step and step != "seed":
        from dockitchen.engine.steps import list_steps
        if step not in {s.id for s in list_steps(doc)}:
            raise SystemExit(f"no step {step} in {doc}; name one of its steps or leave it out")
    head, step = _infer_head(doc, step)
    step = step or _main_step(doc)
    from dockitchen import human_review
    # after a person's yes (0.7, D4): the settings it covered underneath this publish's own (`draft: false` alone
    # keeps the yes's slug and tags); the gate then checks the merged settings still match what the yes covered
    settings = human_review.with_accepted(doc, step, target, settings)
    note = human_review.laptop_note(target)
    if note:                # a laptop or the CLI: requires_acceptance is a team server's, so say it and go on
        from dockitchen import jsonout
        jsonout.warn(note)
    r = resolve(doc, target, settings, head=head, step=step if head else None, direct=True)
    pinned = step if step and step != "seed" else None
    result = {"file": None, "doc": doc, "target": target}
    if doc_sha and pinned and _doc_hash(doc, pinned) != doc_sha:
        return {**result, "status": "failed", "error": f"the document at {pinned} changed since this request was made; "
                                                       f"request the publish again"}
    problem = (slot_problem(doc, pinned or _main_step(doc))
               or panel_problem(doc, pinned or _main_step(doc), _destination(target))
               or shape_problem(doc, pinned or _main_step(doc), _destination(target)))
    if problem:
        return {**result, "status": "failed", "error": problem}
    from dockitchen import human_review      # a live publish waits for a person's yes (0.7, team server only)
    held = human_review.problem(doc, pinned or _main_step(doc), target, r["publisher"], r["settings"])
    if held and dry_run:
        return {**result, "status": "failed", "error": held}
    if dry_run:
        problems, preview = _dry_check(doc, pinned or _main_step(doc), r["publisher"], r["settings"])
        return {**result, "status": "would-publish", "publisher": r["publisher"], "settings": r["settings"],
                **({"step": pinned} if pinned else {}), "problems": problems,
                **({"preview": preview} if preview is not None else {})}
    from dockitchen import trust
    from dockitchen.engine.config import doc_paths
    # code nobody approved is refused (or asked about, on a terminal) here, before a publish step is added: the
    # publish's own child process cannot ask, and its refusal would be a failed publish (exit 1) instead of exit 2
    trust.require(_unapproved(r["publisher"], {**r["settings"], "doc_root": str(doc_paths(doc).root)}))
    person = _person_or_draft(doc, target, r, settings, f"Publish {doc} live to {_label(target)}?")
    from dockitchen import live_gate
    agent = None if person else live_gate.agent()
    if held:        # asked again with the settings the gate left: an agent's publish it made a draft needs no yes
        held = human_review.problem(doc, pinned or _main_step(doc), target, r["publisher"], r["settings"])
        if held:
            return {**result, "status": "failed", "error": held}
    out = _add_and_publish(doc, r["publisher"], r["settings"], pinned,
                           request_env({"asked_by_person": person, **({"asked_by_agent": agent} if agent else {})}),
                           result)
    _notify(out, None)
    return out


def _label(target: str) -> str:
    return str(_destination(target).get("label") or target) if target else "the destination"


def _person_or_draft(doc: str, target: str, r: dict, asked: dict | None, question: str) -> bool:
    """True when a person asked for this publish (the app's button, a terminal; with the switch off, a yes to
    `question` there). With `agents_live` (the default, 0.6.5) an agent's publish goes as its settings say: False.
    With `publish: agents_live: false` (live_gate.check), an agent's makes `r`'s settings a draft's, or SystemExit says
    why an agent may not make this publish at all."""
    from dockitchen import live_gate
    try:
        go = live_gate.check(doc, target, _label(target), r["publisher"], asked,
                             live_gate.with_default(r["publisher"], r["settings"]), question)
    except live_gate.Refused as e:
        raise SystemExit(str(e)) from None
    if not go:
        r["settings"] = live_gate.as_draft(r["settings"])
        return False
    return live_gate.agent() is None


def _notify(res: dict, by: str | None) -> None:
    """The publish or publish_failed notification of one result (never a dry run's)."""
    if res.get("status") not in ("done", "failed"):
        return
    from dockitchen import identity, notify
    error = None if res["status"] == "done" else str(res.get("error") or "failed")
    notify.publish_event(str(res.get("doc")), res.get("step"), by or identity.user(), res.get("target"),
                         path=res.get("path"), error=error)


def _git_top() -> Path | None:
    from dockitchen.gitsync import _run
    p = _run(docs_root(), "rev-parse", "--show-toplevel")
    return Path(p.stdout.strip()).resolve() if p.returncode == 0 and p.stdout.strip() else None


def _commit_paths(top: Path, doc: str, res: dict) -> list[str]:
    """What a request's commit takes, as `/` paths from the repo top: the document's folder, plus the record's
    `path` and `copied` files that are inside the repo (relative to the workspace root, as publishers record them)
    and not ignored. A file in another repo (a separate website checkout, also one nested inside this one) is left
    to whoever runs that repo."""
    from dockitchen.gitsync import _run
    out = [(docs_root() / doc).resolve().relative_to(top).as_posix()]
    for p in [res.get("path"), *(res.get("copied") or [])]:
        if not p:
            continue
        f = Path(p) if Path(p).is_absolute() else _root() / p
        try:
            rel = f.resolve().relative_to(top).as_posix()
        except ValueError:
            continue                                    # outside the repo
        if rel in out or not f.exists() or _run(top, "check-ignore", "-q", "--", rel).returncode == 0:
            continue
        own = _run(f.resolve().parent, "rev-parse", "--show-toplevel").stdout.strip()
        if own and Path(own).resolve() == top:          # not a repo of its own nested inside this one
            out.append(rel)
    return out


def _fail_request(path: Path, out: dict) -> None:
    """Write a failure into a request that is still pending (an unknown target, settings the queue refuses), so it
    is recorded once instead of failing again on every run."""
    req = yaml.safe_load(path.read_text()) or {}
    if req.get("status") == "pending":
        req.update({"status": "failed", "error": out.get("error"), "processed_at": _now()})
        path.write_text(yaml.safe_dump(req, sort_keys=False))


def process_pending(*, pull: bool = True, push: bool = True, dry_run: bool = False) -> list[dict]:
    """`dockitchen publish --pending` (Design call 6): `git pull --ff-only`, then process_one for each pending
    request, one commit per request (its document's folder and the record's files inside the repo; message `Publish
    <doc> step <id>, requested by <by>` or `Publish <doc> to <target> failed`, with a `Requested-by:` trailer), then
    one push (one `pull --rebase` and retry when rejected; never `--force`). Each result is process_one's, plus
    `commit` (the sha) when one was made. A dry run lists what it would publish and touches neither files nor git.
    gitsync.SyncError when the pull, a commit or the push fails; its `results` holds what was done before it (after
    a failed pull: nothing was published). With `push` and requests pending, a checkout with no upstream is refused
    before anything is published."""
    from dockitchen import gitsync
    if in_server():             # no pull, no commit, no push: a server's publishes are jobs, never this queue's files
        return [_refused_in_server(p) for p in pending()]
    top = None
    if not dry_run:
        top = _git_top()
        if top is None:
            raise gitsync.SyncError(f"{docs_root()} is not in a git repo; publish --pending commits each request "
                                    f"(publish-queue process publishes without git)")
        if push and pending() and gitsync._upstream(top) is None:
            raise gitsync.SyncError("the checkout has no upstream branch (a detached HEAD or a branch that tracks "
                                    "nothing), so the publish commits could not be pushed and nothing was published; "
                                    "check out a branch that tracks origin, or pass --no-push")
        if pull:
            with gitsync.lock(top):
                gitsync.pull_ff(top)
    results: list[dict] = []
    for path in pending():
        try:
            res = process_one(path, dry_run)
        except SystemExit as e:             # a request the queue refuses fails on its own; the rest still run
            req = yaml.safe_load(path.read_text()) or {}
            res = {"file": str(path), "doc": req.get("doc"), "target": req.get("target"), "status": "failed",
                   "error": str(e)}
        results.append(res)
        if dry_run:
            continue
        if res["status"] == "failed":
            _fail_request(path, res)
        req = yaml.safe_load(path.read_text()) or {}
        _notify(res, str(req.get("requested_by") or "").strip() or None)
        doc = res.get("doc") or req.get("doc")
        if not doc:
            continue
        try:
            paths = _commit_paths(top, doc, res)
        except ValueError:          # a `doc` that leaves the documents folder: nothing of ours to commit
            continue
        if not gitsync._run(top, "status", "--porcelain", "--", *paths).stdout.strip():
            continue
        by = str(req.get("requested_by") or "").strip()
        if res["status"] == "done":
            msg = f"Publish {doc} step {res.get('step')}" + (f", requested by {by}" if by else "")
        else:
            msg = f"Publish {doc} to {res.get('target')} failed"
        try:
            with gitsync.lock(top):
                res["commit"] = gitsync.commit(top, paths, msg, requested_by=by)
        except gitsync.SyncError as e:
            e.results = results
            raise
    if not dry_run and push:
        before = _log(top, "@{u}..HEAD")
        try:
            with gitsync.lock(top):
                gitsync.push_head(top)
        except gitsync.SyncError as e:
            e.results = results
            raise
        finally:
            _remap_commits(top, before, results)
    return results


def _log(top: Path, *rev: str) -> list[tuple[str, str]]:
    """(sha, subject) of the commits in `rev`, oldest first ([] when git cannot list them)."""
    from dockitchen.gitsync import _run
    p = _run(top, "log", "--reverse", "--format=%H%x00%s", *rev)
    return [tuple(ln.split("\0", 1)) for ln in p.stdout.splitlines() if "\0" in ln] if p.returncode == 0 else []


def _remap_commits(top: Path, before: list[tuple[str, str]], results: list[dict]) -> None:
    """After a push retry rebased the local commits, point each result's `commit` at its rebased commit: the last
    len(before) commits of HEAD are the same commits, in the same order, with the same subjects."""
    if not before or _log(top, "-n", "1", "HEAD")[-1:] == before[-1:]:
        return
    after = _log(top, "-n", str(len(before)), "HEAD")
    if [s for _, s in after] != [s for _, s in before]:
        return
    new = {old: sha for (old, _), (sha, _) in zip(before, after)}
    for r in results:
        if r.get("commit") in new:
            r["commit"] = new[r["commit"]]


def request_path(f: Path) -> Path:
    """A request file as the request command shows it: relative to the workspace root as written (a documents
    folder that is a symlink inside the root stays inside it), else with both sides resolved (macOS /var ->
    /private/var), else absolute (outside the root)."""
    for a, b in ((f, _root()), (f.resolve(), _root().resolve())):
        try:
            return a.relative_to(b)
        except ValueError:
            continue
    return f.resolve()


def _request_sync(doc: str) -> Path | None:
    """Under `git.sync: auto` (the document folder's mode, gitsync.sync_mode): pull, then return the git top the
    request's file is committed in. None under manual or outside git: the request is written and nothing else."""
    from dockitchen import gitsync
    folder = docs_root() / doc
    if gitsync.sync_mode(folder) != "auto":
        return None
    top = _git_top()
    if top is None:
        return None
    try:
        with gitsync.lock(top):
            gitsync.before_change(top, mode="auto")
    except gitsync.SyncError as e:
        raise SystemExit(str(e)) from None
    return top


def _commit_request(top: Path, f: Path, req: dict) -> None:
    """Commit the request file alone and push it (auto). A commit that fails is a warning: the request is written."""
    from dockitchen import gitsync, jsonout
    rel = (f.parent.resolve() / f.name).relative_to(top).as_posix()
    with gitsync.lock(top):
        try:
            sha = gitsync.commit(top, [rel], f"DocKitchen: publish-queue request {req.get('doc')} to "
                                             f"{req.get('target')}")
        except gitsync.SyncError as e:
            jsonout.warn(f"not committed: {e}")
            return
        print(f"committed {sha[:7]}")
        jsonout.put(commit=sha)
        gitsync.after_commit(top, sha, mode="auto")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("request"); r.add_argument("doc"); r.add_argument("target", nargs="?")
    r.add_argument("--set", action="append", default=[], help="key=value (slug, description, tags=a,b, date, ...)")
    r.add_argument("--by", default="")
    r.add_argument("--step", help="the step to publish (default: main's step); the request is pinned to it")
    r.add_argument("--head", help="publish this named version: pinned to its step, its destination when no target")
    p = sub.add_parser("process"); p.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "request":
        settings = {}
        for kv in a.set:
            k, _, v = kv.partition("=")
            settings[k] = v.split(",") if k == "tags" else v
        if not a.target and not a.head:
            ap.error("name a target (or --head with a destination)")
        sync = _request_sync(a.doc)
        f = request(a.doc, a.target, settings, a.by, a.step, head=a.head)
        rel = request_path(f)
        print(rel.as_posix())               # as --json's `file`, the same on Windows
        from dockitchen import jsonout
        req = yaml.safe_load(f.read_text()) or {}
        jsonout.put(file=rel.as_posix(), doc=req.get("doc"), target=req.get("target"), step=req.get("step"),
                    doc_sha=req.get("doc_sha"), saved_with=req.get("saved_with"))
        if sync is not None:
            _commit_request(sync, f, req)
        return 0
    results = []
    for p in pending():
        req = yaml.safe_load(p.read_text()) or {}
        results.append(process_one(p, a.dry_run))
        if not a.dry_run and results[-1]["status"] != "refused":
            _notify(results[-1], str(req.get("requested_by") or "").strip() or None)
    print(json.dumps(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
