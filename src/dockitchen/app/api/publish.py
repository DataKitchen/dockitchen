"""The Publish box's API (Step 2.5, Task 12).

    GET  /api/docs/{doc}/publish[?head=<version>]
         {step, head, label, picked, summary, destinations: [{name, label, help, template_choice, queue, checks:
          [{ok, text}], would?, preview?, published_at?, fix?, slots?: [{id, kind, text, removes}]}], history: [{target, label, at, url, path, pending,
          unpublished?, by?, who?, failed?, error?}]}  An unpublished entry (0.5.2) is two rows: its publish, and the unpublish
          (`unpublished: true`, `by`, `at` the time it was taken off). A publish or unpublish an agent made (0.6.5)
          has `who`: "by <person> via agent". A publish job that stopped is a row with
          `failed: true` and `error` (the reason in plain words), until a publish to that destination succeeds.
         What a publish would send: `main`'s shown step, or the named version's step. Each destination's checks are the
         problems of `dockitchen publish <doc> <step> --to <destination> --dry-run --json` (nothing is written), or one
         "Ready" check. `preview` (a destination with `preview: linkedin`) is publishers/preview.linkedin of the text.
    POST /api/docs/{doc}/publish   {target, head?, notes?}
         On `dockitchen serve` (Task 24), every destination but a Claude-session one is a `publish` job at once for the
         signed-in account (`server/publish.py`), pinned to the step shown and the document's hash, with no request file
         and no push; the body must carry `version` (the `version` of the GET: the document's `main` step), and a document
         that moved on since is a 409. With no server set (a handler called outside a request), a destination
         the server queue runs (`runs: server-queue`) → `publish-queue request` (a request file the publish server processes): {queued: true, file, target, step}. `runs: local` → a job `publish` running
         `publish <doc> <step> --to=<target> --set-file=<key>={file:note-<key>}...` (the notes are the job's files, never
         its arguments): {queued: false, job, ...}. `notes` is "key: value" lines, only the
         keys a request may set (publish_queue.REQUEST_ALLOWED); any other is refused naming it. Both go through the
         publish CLI, so what it checks (the destination's rules, the trust gate) applies here too.

Reading writes nothing: each check is a dry run (it neither pulls nor commits). Free text never travels in argv: the
notes' values go as one `--set=key=value` each into a job's call or a request's stdin JSON, and a value may not hold
`{step}` or `{file:...}`.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from dockitchen import live_gate
from dockitchen.app import bridge, docstate, events
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.publish_queue import SHAPE_FIX
from dockitchen.publishers import preview as previews

MAX_VALUE = 4000
_NOTE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*?)\s*$")


def parse_notes(text) -> dict:
    """`key: value` lines → settings. Only publish_queue.REQUEST_ALLOWED keys; any other is refused naming it (400)."""
    from dockitchen.publish_queue import REQUEST_ALLOWED
    if text is None or text == "":
        return {}
    if not isinstance(text, str):
        raise ApiError(400, "notes must be text")
    out: dict[str, str] = {}
    bad: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        m = _NOTE.match(line)
        if not m:
            raise ApiError(400, f'notes: write one "key: value" per line (for example slug: my-page); got "{line.strip()[:60]}"')
        key, value = m.group(1).lower(), m.group(2)
        if key not in REQUEST_ALLOWED:
            bad.append(key)
            continue
        if len(value) > MAX_VALUE:
            raise ApiError(400, f"notes: {key} is longer than {MAX_VALUE} characters")
        if "\x00" in value or "{step}" in value or "{file:" in value:
            raise ApiError(400, f"notes: {key} may not hold a NUL character, {{step}} or {{file:...}}")
        if value[:1] in ("[", "{"):
            try:
                if isinstance(json.loads(value), (list, dict)):
                    raise ApiError(400, f"notes: {key} is a plain value, not a list or object")
            except ValueError:
                pass
        out[key] = re.sub(r"\s*,\s*", ",", value) if key == "tags" else value
    if bad:
        raise ApiError(400, f"a publish request may not set {', '.join(sorted(set(bad)))} (allowed: "
                            f"{', '.join(sorted(REQUEST_ALLOWED))})")
    return out


def _sets(settings: dict) -> list[str]:
    return [f"--set={k}={v}" for k, v in settings.items()]


def _note_files(settings: dict) -> tuple[list[str], dict[str, str]]:
    """A job's note settings: `--set-file=<key>={file:note-<key>}` arguments and the files holding the values."""
    return ([f"--set-file={k}={{file:note-{k}}}" for k in settings],
            {f"note-{k}": v for k, v in settings.items()})


def _existing(doc: str) -> None:
    from dockitchen.engine.config import doc_paths
    if not (doc_paths(doc).root / "recipe" / "seed.md").is_file():
        raise ApiError(404, f"no document {doc}")


def _version(req_value) -> str | None:
    return bridge.check("version", req_value) if req_value else None


def _target_step(doc: str, st, head: str | None) -> tuple[str | None, str | None, str | None, bool]:
    """(step, summary, label, picked): the step a publish sends, from the version named by `head` or `main`."""
    if head:
        v = next((v for v in st.versions if v["name"] == head), None)
        if v is None or not v.get("step"):
            raise ApiError(404, f"{doc} has no version {head}")
        return v["step"], v["label"], v["label"], bool(v["picked"])
    last = st.last_step
    return (last["id"], last["label"], None, False) if last else (None, None, None, False)


def _destination_rows(doc: str, head: str | None) -> list[dict]:
    """Every destination the workspace has: the version's own first, then the template's (its first is the template's
    choice), then the rest."""
    from dockitchen.engine import branches, templates_lib as tl
    names = tl.list_destinations()
    snap = tl.read_snapshot(doc)
    mine = [d["name"] for d in (snap.destinations if snap is not None else []) if d["name"] in names]
    first = []
    if head:
        dest = (branches.heads(doc).get(head) or {}).get("destination")
        if dest in names:
            first = [dest]
    order = list(dict.fromkeys(first + mine + names))
    rows = []
    for name in order:
        try:
            d = tl.load_destination(name)
        except Exception as e:  # noqa: BLE001 - a destination file that does not read is a row with its problem
            rows.append({"name": name, "label": name, "help": "", "how": "", "queue": False, "runs": "", "preview": None,
                         "template_choice": False, "broken": f"This destination's file does not read: {e}"})
            continue
        label = str(d.get("label") or name)
        help_ = str(d.get("description") or "").strip() or f"Publishes to {label}."
        if mine and name not in mine and (d.get("requires") or d.get("checks")):
            # 0.5.4: a destination with rules that the template does not list (an answer page sent to a blog): say so
            help_ += f" This document's template does not list {label}: check that the draft fits it."
        rows.append({"name": name, "label": label, "help": help_, "off_template": bool(mine) and name not in mine,
                     "how": str(d.get("how") or ""), "queue": d.get("runs") == "server-queue", "runs": d.get("runs"),
                     "preview": d.get("preview"), "template_choice": bool(mine) and name == mine[0], "broken": None})
    return rows


def _check(doc: str, step: str, dest: str, settings: dict | None = None) -> dict:
    """`publish <doc> <step> --to <dest> --dry-run --json`: {problems: [str], would: str|None}. `settings`: the
    publish's notes (the POST checks with them: a human review's yes covers the settings, 0.7)."""
    from dockitchen.publishers.command import server_secrets       # what the real publish job gets (executor)
    args, files = _note_files(settings or {})
    obj = bridge.run_cli(["publish", doc, step, f"--to={dest}", "--dry-run", *args], files, raise_on_error=False,
                         extra_env=server_secrets(dest))
    if obj.get("error"):
        return {"problems": [str(obj["error"]).strip()], "would": None}
    rec = obj.get("record") if isinstance(obj.get("record"), dict) else {}
    problems = [str(p) for p in rec.get("problems") or []]
    if rec.get("status") == "failed" and rec.get("error"):
        problems.append(str(rec["error"]))
    return {"problems": problems, "would": rec.get("preview") if isinstance(rec.get("preview"), str) else None}


_NEEDS = re.compile(r"^\w+ needs (\w+): (.*)$")
_SETTING = re.compile(r"\bneeds setting: (\w+)")
_NOISE = re.compile(r"^(warning: DOCKITCHEN_TRUST=all.*|step s\S+: .*)$")    # lines that are not the reason


def plain(problem: str, label: str) -> str:
    """A destination's problem as a plain sentence: the common CLI refusals reworded, the rest as the destination said it."""
    problem = " ".join(str(problem).split())
    if problem.startswith("target must be one of"):
        return f"{label} cannot be published from here. Ask whoever set up this workspace."
    m = _SETTING.search(problem)
    if m:           # a publisher's own refusal at publish time ("page_draft needs setting: topic")
        return f'{label} needs a {m.group(1)} setting: add "{m.group(1)}: ..." in Notes and publish again.'
    m = _NEEDS.match(problem)
    if m:
        return f"{label} is missing a setting: {m.group(1)} ({m.group(2)}). Add it to the destination's file."
    if problem.startswith("unknown publisher"):
        return f"{label} uses a publisher that is not installed here."
    return problem


def _who(rec: dict) -> dict:
    """{"who": "by <person> via agent"} for a publish or unpublish an agent made (its `agent` record, 0.6.5), else {}."""
    a = rec.get("agent")
    if not isinstance(a, dict):
        return {}
    person = str(a.get("for") or "").strip()
    return {"who": f"by {person} via agent" if person else "via agent"}


def _history(doc: str) -> list[dict]:
    from dockitchen.engine.config import doc_paths
    from dockitchen.library import publish_label
    from dockitchen.unpublish import is_page_url, page_address
    import yaml
    root = doc_paths(doc).root
    rows = []
    try:
        recs = json.loads((root / "published.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        recs = {}
    for key, rec in (recs.items() if isinstance(recs, dict) else []):
        if not isinstance(rec, dict):
            continue
        base = str(key).split("@", 1)[0]
        dest = {"destination": rec["target"]} if rec.get("kind") == "service" and rec.get("target") else {}
        rows.append({"target": base, "label": publish_label(rec.get("target") if dest else base), **dest,
                     "at": rec.get("at"), "url": page_address(rec),
                     "path": rec.get("path"), "head": rec.get("head"), "pending": False,
                     "commit": rec.get("site_commit"),          # a server's push of the website clone (sitepush.py)
                     "draft": rec.get("draft") is True,         # an agent's publish (0.6.2): not on the live site
                     # the address to link (is_page_url: https, or a loopback one on a laptop server), else None
                     "link": page_address(rec) if is_page_url(page_address(rec)) else None, **_who(rec)})
        off = rec.get("unpublished")
        if isinstance(off, dict):       # unpublished (0.5.2): the page left the site, the file is kept
            rows.append({"target": base, "label": publish_label(rec.get("target") if dest else base), **dest,
                         "at": off.get("at"), "url": page_address(rec),
                         "path": rec.get("path"), "head": rec.get("head"), "pending": False, "unpublished": True,
                         "by": off.get("by"), "commit": off.get("site_commit"), **_who(off)})
    rows.sort(key=lambda r: (str(r["at"] or ""), bool(r.get("unpublished"))), reverse=True)    # an unpublish after its publish
    for p in sorted((root / "publish_requests").glob("*.yaml"), reverse=True) if (root / "publish_requests").is_dir() else []:
        try:
            req = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(req, dict) and req.get("status") == "pending":
            rows.insert(0, {"target": str(req.get("target")), "label": publish_label(str(req.get("target"))),
                            "at": req.get("requested_at"), "url": None, "path": None, "head": req.get("head"),
                            "pending": True})
    return _merge_failed(rows, _failed(doc))


def _reason(result: dict) -> str:
    """A failed publish job's reason: the record's error (else the result's), without the trust warning and the
    step line, its last `error:` line first, at most 300 characters."""
    rec = result.get("record") if isinstance(result.get("record"), dict) else {}
    text = str(rec.get("error") or result.get("error") or "\n".join(str(x) for x in result.get("lines") or []))
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not _NOISE.match(ln.strip())]
    errs = [ln for ln in lines if ln.startswith("error:")]
    out = (errs[-1][len("error:"):].strip() if errs else (lines[0] if lines else "it stopped without saying why"))
    out = re.sub(r"^(failed \S+ -> \S+: )", "", out)
    return out if len(out) <= 300 else out[:299] + "…"


def _failed(doc: str) -> list[dict]:
    """Publish jobs on `doc` that ended without publishing, newest first, each only if no publish job to the same
    destination succeeded after it: {target, label, at, failed: True, error}. published.json cannot say: it is kept
    by publisher, and two destinations share one."""
    from dockitchen import jobs
    from dockitchen.library import publish_label
    folder = bridge.root() / jobs.DIR
    if not folder.is_dir():
        return []
    ended = []
    for d in (p for p in folder.iterdir() if p.is_dir() and jobs.ID_RE.fullmatch(p.name)):
        try:
            job = json.loads((d / "job.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(job, dict) and job.get("doc") == doc and job.get("tool") == "publish" \
                and job.get("status") not in jobs.LIVE:
            ended.append((d, job))
    low = datetime.min.replace(tzinfo=timezone.utc)
    # newest first by when it ended (two jobs in one second: the id's random tail would not say which)
    ended.sort(key=lambda dj: (_moment(dj[1].get("finished_at") or dj[1].get("started_at")) or low, dj[0].name),
               reverse=True)
    out, seen = [], set()
    for d, job in ended:
        try:
            result = json.loads((d / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = {}
        target = _job_target(job, result)
        if job.get("status") == "done" and job.get("code") == 0:
            seen.add(target)        # it published since: an older failure to it no longer shows
            continue
        at = job.get("finished_at") or job.get("started_at")
        if not target or target in seen:
            continue
        seen.add(target)
        label = publish_label(target)
        out.append({"target": target, "label": label, "at": at, "url": None, "path": None, "head": None,
                    "pending": False, "failed": True, "error": plain(_reason(result), label)})
    return out


def _job_target(job: dict, result: dict) -> str:
    """The destination a publish job went to: its result's `target`, else the record's, else its call's --to."""
    rec = result.get("record") if isinstance(result.get("record"), dict) else {}
    target = result.get("target") or rec.get("target")
    if not target:
        for call in job.get("calls") or []:
            args = [str(a) for a in call] if isinstance(call, list) else []
            for n, a in enumerate(args):
                if a.startswith("--to="):
                    target = a[len("--to="):]
                elif a == "--to" and n + 1 < len(args):
                    target = args[n + 1]
    return str(target or "")


def _moment(at) -> datetime | None:
    """A history time as an aware datetime (published.json writes local time with its offset, jobs write UTC), so
    rows compare by the moment, not the text; None when it does not read."""
    try:
        t = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _merge_failed(rows: list[dict], failed: list[dict]) -> list[dict]:
    """The failed rows among the others by time, newest first; pending requests stay on top. The others keep their
    order (an unpublish after its publish): the two newest-first lists are merged, by the minute (published.json
    keeps no seconds), a publish first within the same minute."""
    if not failed:
        return rows
    low = datetime.min.replace(tzinfo=timezone.utc)

    def minute(r):
        t = _moment(r["at"])
        return t.replace(second=0, microsecond=0) if t else low
    pending = [r for r in rows if r.get("pending")]
    rest = [r for r in rows if not r.get("pending")]
    failed = sorted(failed, key=lambda r: _moment(r["at"]) or low, reverse=True)
    out = []
    while rest and failed:
        out.append(failed.pop(0) if minute(failed[0]) > minute(rest[0]) else rest.pop(0))
    return pending + out + rest + failed


def _published_at(history: list[dict], how: str, head: str | None, name: str | None = None) -> str | None:
    for r in history:       # newest first: an entry unpublished since has its unpublish row first
        if r.get("failed"):  # a publish that stopped is not the destination's last publish
            continue
        if name and r.get("destination") and r["destination"] != name:     # another destination's post (0.7)
            continue
        if not r["pending"] and r["target"].split(":", 1)[0] == how and (r.get("head") or None) == head:
            return None if r.get("unpublished") or r.get("draft") else r["at"]     # a draft is not live (0.6.2)
    return None


def _text(doc: str, step: str) -> str:
    from dockitchen.engine import store
    d = store.latest_document(doc, step)
    return d.render() if d is not None else ""


def _slots(doc: str, step: str) -> list[dict]:
    """The open slots the box can take out in one click (0.6): [{id, kind, text, removes}], one per paragraph or image
    placeholder, `removes` the sentences that would go (engine/slots.without_slots). A slot in a heading or a title is
    left to a hand edit."""
    from dockitchen.engine import store
    from dockitchen.engine.slots import open_slots, without_slots
    d = store.latest_document(doc, step)
    if d is None:
        return []
    out: dict[str, dict] = {}
    for s in open_slots(d):
        if not s["id"] or s["id"] in out:
            continue
        el = d.get(s["id"])
        if s["kind"] == "image":
            out[s["id"]] = {"id": s["id"], "kind": "image", "text": s["text"], "removes": [s["text"]]}
        elif el.kind == "paragraph" and "." not in s["id"]:
            out[s["id"]] = {"id": s["id"], "kind": "note", "text": s["text"], "removes": without_slots(el.text)[1]}
    return list(out.values())


def _markdown(text: str) -> str:
    """The draft's Markdown without its paragraph id markers (what Copy as Markdown puts on the clipboard)."""
    return re.sub(r"^<!--.*?-->\s*$\n?", "", text, flags=re.M).strip() + "\n"


@route("GET", "/api/docs/{doc}/publish")
def info(req: Request) -> dict:
    doc = req.params["doc"]
    head = _version(req.query.get("head"))
    with bridge.reads():
        _existing(doc)
        st = docstate.state(doc)
        if st.key == "broken":
            raise ApiError(409, st.guide)
        step, summary, label, picked = _target_step(doc, st, head)
        rows = _destination_rows(doc, head)
        history = _history(doc)
        text = _text(doc, step) if step else ""
        # 0.6: Remove the slot, offered on the latest draft only (the removal is an edit step on it)
        slots = _slots(doc, step) if step and not head else []
    checks: dict[str, dict] = {}
    if step:
        live = [r for r in rows if not r["broken"]]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for r, c in zip(live, pool.map(lambda r: _check(doc, step, r["name"]), live)):
                checks[r["name"]] = c
    out = []
    for r in rows:
        c = checks.get(r["name"], {"problems": [], "would": None})
        problems = ([r["broken"]] if r["broken"] else [plain(p, r["label"]) for p in c["problems"]] if step
                    else ["There is no draft to publish yet."])
        row = {"name": r["name"], "label": r["label"], "help": r["help"], "template_choice": r["template_choice"],
               "off_template": bool(r.get("off_template")),
               "queue": r["queue"], "how": r["how"],
               "checks": [{"ok": False, "text": p} for p in problems] or [{"ok": True, "text": "Ready"}]}
        if c["would"] and not problems:
            row["would"] = c["would"]
        if step and any(SHAPE_FIX in p for p in c["problems"]):
            row["fix"] = True       # 0.5.4: the box offers one revise that adds what the destination needs
        if slots and any("open slot" in p for p in c["problems"]):
            row["slots"] = slots    # 0.6: the box offers Remove the slot (no model call) for each
        if r["preview"] == "linkedin" and step and not r["broken"]:
            row["preview"] = previews.linkedin(text)
        at = _published_at(history, r["how"], head, r["name"])
        if at:
            row["published_at"] = at
        out.append(row)
    words = len(re.sub(r"<!--.*?-->", "", text).split()) if step else None
    sections = len(re.findall(r"^## ", text, flags=re.M)) if step else None
    from dockitchen.engine import heads
    return {"step": step, "version": heads.main(doc), "head": head, "label": label, "picked": picked, "summary": summary, "words": words,
            "sections": sections, "markdown": _markdown(text) if step else "", "destinations": out,
            "history": history, "read_only": st.read_only, "running": st.word if st.key == "running" else None}


def _publish_in_serve(req: Request, executor, doc: str, target: str, step: str, head: str | None, version,
                      settings: dict) -> dict:
    """On a server: `server.publish.publish_now` (the job, its audit row). `version` (the document's `main` step the
    box showed) is required: a document that has moved on since is refused, changing nothing."""
    from dockitchen.server import publish as serve_publish
    if not isinstance(version, str) or not version:
        raise ApiError(400, "version is needed: the document version the box showed")
    requester = bridge.current_requester.get()
    if requester is None:               # fail closed: a job always belongs to an account
        raise ApiError(403, "a publish needs the account that asks for it")
    with req.server.sessionmaker() as session:
        out = serve_publish.publish_now(session, executor, doc, bridge.check("step", version), target, requester,
                                        step=step, head=head, settings=settings, person=True)
    events.publish("jobs")
    return out


def _audit_held(req: Request, doc: str, step: str, target: str, settings: dict) -> None:
    """A Publish a human review holds (0.7): its `publish_refused` audit row, with who it waits for. Never raises."""
    maker = getattr(req.server, "sessionmaker", None)
    if maker is None:
        return
    try:
        from dockitchen import human_review
        from dockitchen.server import audit
        with bridge.reads():
            why, waits_for = human_review.held(doc, step, target, settings)
        if not why:
            return
        requester = bridge.current_requester.get()
        with maker() as session:
            audit.record(session, "publish_refused", req.account, via="app", doc=doc, target=target, step=step,
                         reason=why, **({"requester": requester.key} if requester is not None else {}),
                         **({"waits_for": waits_for} if waits_for else {}))
    except Exception:  # noqa: BLE001 - the refusal itself still goes out
        import logging
        logging.getLogger("dockitchen.app.publish").exception("could not audit a held publish")


@route("POST", "/api/docs/{doc}/publish")
def publish(req: Request) -> dict:
    doc = req.params["doc"]
    body = req.body or {}
    target = bridge.check("target", body.get("target"))
    head = _version(body.get("head"))
    settings = parse_notes(body.get("notes"))
    from dockitchen.engine import templates_lib as tl
    with bridge.reads():
        _existing(doc)
        st = docstate.state(doc)
        if st.read_only:
            raise ApiError(409, st.guide)
        step = _target_step(doc, st, head)[0]
        try:
            dest = tl.load_destination(target) if target in tl.list_destinations() else None
        except Exception as e:  # noqa: BLE001
            raise ApiError(409, f"destination {target} does not read: {e}") from None
    if dest is None:
        raise ApiError(404, f"no destination {target}")
    if not step:
        raise ApiError(409, "There is no draft to publish yet.")
    problems = [plain(p, str(dest.get("label") or target)) for p in _check(doc, step, target, settings)["problems"]]
    if problems:
        _audit_held(req, doc, step, target, settings)
        raise ApiError(409, f"{dest.get('label') or target} is not ready: {' '.join(problems)}", problems=problems)
    executor = getattr(req.server, "executor", None)
    if executor is not None:            # `dockitchen serve`: a publish is a job, run at once for the signed-in account
        return _publish_in_serve(req, executor, doc, target, step, head, body.get("version"), settings)
    if dest.get("runs") == "server-queue":
        head_args = [f"--head={head}"] if head else []
        out = bridge.run_cli(["publish-queue", "request", doc, target, f"--step={step}", *head_args, *_sets(settings)],
                             extra_env=live_gate.person_env())     # the Publish box: a person's request (0.6.2)
        events.publish("doc", doc=doc)
        return {"queued": True, "file": out.get("file"), "target": target, "step": step, "head": head}
    args, files = _note_files(settings)
    job = bridge.start_job("publish", doc, [["publish", doc, step, f"--to={target}", *args]], files, person=True)
    events.publish("jobs")
    return {"queued": False, "target": target, "step": step, "head": head, **job}
