"""`dockitchen template ...`, `check-shape`, `canvases rebuild` and `again` (Phase 1, templates plan).

    template list [--json]
    template show <name> [--json]
    template adopt <doc> <name> [--switch]       baseline (backfill: legacy, nothing stale) or switch (new snapshot)
    template adopt <doc> <name> [--switch] --plan  what it would make stale and the replay cost; writes nothing
    template backfill --plan | --apply           writing/templates/backfill.csv, then adopt each row (baseline)
    template apply-edit --record FILE            a `templateedits` record from a page: checks, writes, commits, pushes
    template repick <doc> <review step> [--yes]  rerun a meta-review pick and rewrite its apply step's body
    template diff <doc>                          the document's snapshot vs the template today
    template upgrade <doc> [--yes]               move a document to the template today (shows the replay cost)
    template rule add <name> "<rule>"            add a must/never line to a template (a commit)
    check-shape <doc> [step]                     the required sections the document lacks (exit 1 if any)
    canvases rebuild [--template T]              rebuild the flow canvases (and the Library) of every doc on T
    again <doc> <new-doc> --input k=v ...        a new document on the same template, inputs from <doc>
"""
from __future__ import annotations

import contextlib
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from dockitchen import gitsync, jsonout, portable
from dockitchen.engine import content, heads, lockfile
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths, docs_root, is_doc
from dockitchen.engine.content import content_dir
from dockitchen.engine.graph import SEED
from dockitchen.engine.personas import _header, writer_skill
from dockitchen.engine.steps import list_steps

OK, STOPPED, BAD = 0, 1, 2


def _bad(msg: str):
    from dockitchen.engine.cli import BadInput
    raise BadInput(msg)


def _docs() -> list[str]:
    root = docs_root()
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir() if d.is_dir() and d.name not in tl.RESERVED
                  and (d / "recipe" / "seed.md").is_file() and is_doc(d))


def doc_names() -> list[str]:
    """Every document folder's name in the workspace, sorted (the same list `list` and the app's Documents read)."""
    return _docs()


def _last_step(doc: str) -> str:
    from dockitchen.engine import ids
    return ids.latest((s.id for s in list_steps(doc)), SEED)


# -- list / show ----------------------------------------------------------------------------------------------------

def cmd_list(args) -> int:
    rows = []
    for name in tl.list_templates():
        try:
            t = tl.load(name)
            rows.append({"name": name, "label": t["label"], "version": t["version"], "extends": t.get("extends", ""),
                         "description": t.get("description", ""), "calls": tl.call_count(t)["total"],
                         "destinations": [d["name"] for d in t["destinations"]],
                         "documents": len(docs_on(name))})
        except tl.TemplateError as e:
            rows.append({"name": name, "error": str(e)})
    if args.json:
        print(json.dumps(rows, indent=1))
        return OK
    for r in rows:
        if "error" in r:
            print(f"{r['name']}: ERROR {r['error']}")
            continue
        ext = f", extends {r['extends']}" if r["extends"] else ""
        print(f"{r['name']}  v{r['version']}  {r['label']}{ext}  ({r['calls']} model calls for a first draft; "
              f"publish: {', '.join(r['destinations'])}; {r['documents']} documents)")
        if r["description"]:
            print(f"    {r['description']}")
    return OK


def docs_on(name: str) -> list[str]:
    out = []
    for doc in _docs():
        snap = tl.read_snapshot(doc)
        if snap is not None and snap.name == name:
            out.append(doc)
    return out


def cmd_show(args) -> int:
    try:
        v = tl.viewer_data(args.name)
    except tl.TemplateError as e:
        _bad(str(e))
    if args.json:
        print(json.dumps(v, indent=1, ensure_ascii=False))
        return OK
    t, src = v["template"], v["sources"]
    print(f"# {v['label']} ({v['name']} v{v['version']})" + (f", extends {v['extends']}" if v["extends"] else ""))
    print(v["description"])
    print(f"\nModel calls for a first draft: {v['calls']['total']} (draft 1, steps {v['calls']['steps']}, "
          f"reviewers {v['calls']['reviewers']}, meta-review {v['calls']['meta']}, apply {v['calls']['apply']})")

    def head(label, key):
        print(f"\n## {label}" + (f"  [{src[key]}]" if key in src else ""))
    head("Inputs", "inputs")
    for i in t.get("inputs") or []:
        flags = ", ".join(x for x in (i.get("type", "line"), "required" if i.get("required") else "",
                                      f"default {i['default']!r}" if i.get("default") else "") if x)
        print(f"- {i['key']}: {i['label']} ({flags})")
    head(f"Brief ({t.get('brief', '')})", "brief")
    print(v["files"].get(t.get("brief", ""), "").rstrip())
    for rel in t.get("include") or []:
        print(f"\n## Shared rules: {rel} (used by {', '.join(v['include_users'].get(rel, []))})")
        print(v["files"].get(rel, "").rstrip())
    head("Rules", "rules")
    for r in t.get("rules") or []:
        print(f"- {r}")
    head("Shape", "shape")
    print("required: " + ", ".join(v["required"]))
    g = (t.get("shape") or {}).get("guidance")
    if g:
        print(v["files"].get(g, "").rstrip())
    head("Steps after the draft", "steps")
    panel = (t.get("review") or {}).get("panel") or []
    for s in t.get("steps") or []:
        if s.get("action") == "loop":
            print(f"- {s['label']}: loop until {s.get('until')}, up to {s.get('max_rounds', 3)} rounds "
                  f"(at most {tl.loop_cost(s.get('until'), s.get('max_rounds') or 3, s.get('panel') or panel)} "
                  f"model calls; replaces the review round)")
        elif s.get("action") == "branch":
            names = ", ".join(f"{x['name']} ({x.get('body', '')})" for x in s.get("versions") or [])
            print(f"- {s['label']}: branch into {names} (at most {tl.branch_cost(s, panel)} model calls; "
                  f"the steps after it run once per version)")
        else:
            print(f"- {s['label']} ({s.get('calls', 0)} model calls)")
    head("Review panel", "review.panel")
    print(", ".join((t.get("review") or {}).get("panel") or []))
    head("Meta-review", "review.meta")
    m = (t.get("review") or {}).get("meta") or {}
    print(meta_line(m))
    if m.get("priorities"):
        print(f"priorities ({m['priorities']}):")
        print(v["files"].get(m["priorities"], "").rstrip())
    head("Publish", "destinations")
    for d in v["destinations"]:
        print(f"- {d['name']} ({d['label']}): runs {d['runs']} via {d['how']}; settings {json.dumps(d['settings'])}"
              + (f"; requires {', '.join(d['requires'])}" if d["requires"] else ""))
    head("Voice", "voice")
    print(t.get("voice", "") + (" (locked: every document uses this voice)" if t.get("voice_locked") and t.get("voice")
                                else ""))
    return OK


# -- adopt / switch -------------------------------------------------------------------------------------------------

def adopt(doc: str, name: str, switch: bool = False) -> dict:
    """baseline: write the snapshot marked legacy, leave the seed and every step alone, nothing goes stale.
    switch: replace the snapshot (the document keeps its legacy flag and adoption point)."""
    try:
        t = tl.load(name)
    except tl.TemplateError as e:
        _bad(str(e))
    old = tl.read_snapshot(doc)
    if old is not None and not switch:
        _bad(f"{doc} is already on {old.name} v{old.version}; use --switch to move it to {name}")
    if old is None:
        tl.write_snapshot(doc, t, legacy=True, adopted_after=_last_step(doc), mode="baseline")
        return {"doc": doc, "template": name, "version": t["version"], "mode": "baseline"}
    tl.write_snapshot(doc, t, legacy=old.legacy, adopted_after=str(old.source.get("adopted_after") or SEED),
                      mode="switch")
    return {"doc": doc, "template": name, "version": t["version"], "mode": "switch", "from": f"{old.name}@{old.version}"}


def _replay_cost(doc: str) -> tuple[list[str], int]:
    from dockitchen.engine import replay as rp
    plan = rp.plan_stale(doc, SEED)
    return plan.steps, plan.model_calls


def _adopt_plan(doc: str, name: str) -> tuple[dict, list[str], int]:
    """What `adopt(doc, name, switch=True)` (or, for a document with no template, a plain adopt) would do, worked out
    without touching the document's folder: the candidate snapshot is written to a temporary folder outside it, and
    the stale steps and the replay's model calls are counted with the engine reading that folder as the snapshot
    (`templates_lib.snapshot_at`). The temporary folder goes away also when counting fails."""
    import tempfile
    try:
        t = tl.load(name)
    except tl.TemplateError as e:
        _bad(str(e))
    old = tl.read_snapshot(doc)
    before = set(_replay_cost(doc)[0])
    if old is None:
        res = {"doc": doc, "template": name, "version": t["version"], "mode": "baseline"}
        legacy, after, mode = True, _last_step(doc), "baseline"
    else:
        res = {"doc": doc, "template": name, "version": t["version"], "mode": "switch",
               "from": f"{old.name}@{old.version}"}
        legacy, after, mode = old.legacy, str(old.source.get("adopted_after") or SEED), "switch"
    with tempfile.TemporaryDirectory(prefix="dockitchen-adopt-plan-") as tmp:
        with tl.snapshot_at(doc, Path(tmp) / "template"):
            tl.write_snapshot(doc, t, legacy=legacy, adopted_after=after, mode=mode)
            steps, calls = _replay_cost(doc)
    return res, [s for s in steps if s not in before], calls


def cmd_adopt(args) -> int:
    from dockitchen.engine.cli import _refresh
    if args.plan:       # Step 2.6 Task 48c: the Notes view's Switch / Attach shows this before it runs
        old = tl.read_snapshot(args.doc)
        if old is not None and not args.switch:
            _bad(f"{args.doc} is already on {old.name} v{old.version}; use --switch to move it to {args.name}")
        if old is not None and old.name == args.name:
            _bad(f"{args.doc} is already on {args.name}")
        res, newly, calls = _adopt_plan(args.doc, args.name)
        if old is None:
            print(f"plan: put {args.doc} on {res['template']} v{res['version']}; nothing changed")
        else:
            print(f"plan: switch {args.doc} from {res['from']} to {res['template']} v{res['version']}; nothing changed")
        print(f"would make stale: {', '.join(newly) or 'nothing'}"
              + (f"; replay costs {calls} model calls" if newly else ""))
        jsonout.put(**res, stale=newly, replay_calls=calls, plan=True)
        return OK
    before = set(_replay_cost(args.doc)[0])
    res = adopt(args.doc, args.name, args.switch)
    steps, calls = _replay_cost(args.doc)
    _refresh(args.doc)
    print(f"{args.doc}: {res['mode']} adoption of {res['template']} v{res['version']}"
          + (f" (was {res['from']})" if res.get("from") else ""))
    newly = [s for s in steps if s not in before]
    jsonout.put(**res, stale=newly, replay_calls=calls)
    if newly:
        print(f"now stale: {', '.join(newly)}; replay costs {calls} model calls "
              f"(`replay {args.doc} seed --stale-only` to see it; nothing ran)")
    else:
        print("nothing newly stale; no step reruns")
    return OK


# -- backfill -------------------------------------------------------------------------------------------------------

SKIP_DOCS = {"test-on-creating-answer": "test document"}


def _published_rows() -> list[dict]:
    """The workspace's `legacy_kinds.published` rows: {when: {site?, kind: blog|answer}, target}."""
    from dockitchen import audiences
    from dockitchen.workspace import FILE, WorkspaceError
    rows = audiences.legacy_kinds().get("published") or []
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("when"), dict) for r in rows):
        raise WorkspaceError(f"{FILE}: legacy_kinds.published must be a list of {{when: {{kind: ...}}, target: ...}} "
                             f"rows, so fix that key.")
    return rows


def _publisher_kinds() -> dict[str, str]:
    """The workspace's `publisher_kinds`: a publisher name -> the kind (blog, answer) its publish records show."""
    from dockitchen.workspace import current
    s = current()
    return s.publisher_kinds if s is not None else {}


def _row_target(rows: list[dict], kind: str, sites: set[str]) -> str:
    for r in rows:
        w = r["when"]
        if w.get("kind") == kind and (not w.get("site") or w["site"] in sites):
            return str(r.get("target") or "")
    return ""


def _published_kind(doc: str, audience_sites: frozenset = frozenset()) -> tuple[str, str] | None:
    """(template, why) from published.json, the strongest evidence of what a document is, by the workspace's
    `legacy_kinds.published` rows; None when no row names it. A record's kind is its publisher's (`publisher_kinds`),
    its site its key's `:<site>` or the `/sites/<site>/` of its path; `audience_sites` (the seed's audiences) count
    as sites too."""
    rows = _published_rows()
    kinds = _publisher_kinds()
    if not rows or not kinds:
        return None
    f = doc_paths(doc).root / "published.json"
    try:
        recs = json.loads(f.read_text()) if f.exists() else {}
    except ValueError:
        recs = {}
    for key, rec in sorted(recs.items(), key=lambda kv: kv[1].get("at", "") if isinstance(kv[1], dict) else "",
                           reverse=True):
        pub, _, site = key.split("@", 1)[0].partition(":")     # a version's publish: <target>@<head>
        kind = kinds.get(pub)
        if not kind:
            continue
        path = str((rec or {}).get("path", "")) if isinstance(rec, dict) else ""
        sites = {site} | set(audience_sites) | set(re.findall(r"/sites/([^/]+)/", path))
        target = _row_target(rows, kind, sites)
        if target:
            return target, f"published as {key}"
    return None


def propose(doc: str) -> tuple[str, str] | None:
    """(template, why) a document made before templates should adopt, or None when the workspace's `legacy_kinds`
    rows give no guess."""
    from dockitchen import audiences, doc_kind
    p = doc_paths(doc)
    seed = p.seed.read_text() if p.seed.exists() else ""
    cur = heads.main_text(doc)       # the shared version: every machine proposes the same template
    auds = audiences.for_seed(seed)
    got = _published_kind(doc, frozenset(auds))
    if got:    # the type from the publish record; the seed's audience can move it (a canonical audience wins)
        plain = _published_kind(doc)
        return got if got == plain or not plain else (got[0], got[1] + ", seed says " + ", ".join(auds))
    title = (re.search(r"^# (.+)$", cur, re.M) or re.search(r"^# (.+)$", seed, re.M))
    if re.search(r"^## Answer\s*$", cur, re.M):
        extra, why = {"answer"}, "## Answer in current.md"
    elif title and title.group(1).strip().endswith("?"):
        extra, why = {"answer"}, "title ends in ?"
    elif doc_kind.is_answer(seed):
        extra, why = {"answer"}, "seed mentions an answer page"
    else:
        extra, why = set(), "no answer shape"
    target = audiences.legacy_row(seed, extra)["target"]
    if not target:
        return None
    return target, why + (", seed says " + ", ".join(auds) if auds else "")


def meta_line(meta: dict) -> str:
    """One line for `template show`: the template's review.meta over workspace.meta_defaults()."""
    from dockitchen.workspace import meta_defaults
    m = meta_defaults()
    m.update({k: v for k, v in meta.items() if v is not None})
    picks = "none" if m.get("max_picks") is None else m["max_picks"]
    return (f"persona {m['persona']}, model {m['model']}, max picks {picks}, "
            f"{'on' if m.get('auto', True) else 'off'}")


def _changes(doc: str, name: str) -> str:
    """What changes for this document from now on (new steps only)."""
    from dockitchen.engine import cli
    t = tl.load(name)
    now_panel = cli.review_panel(doc)
    new_panel = list((t.get("review") or {}).get("panel") or [])
    old = cli.kind_info(doc)["publish_target"]
    bits = []
    if now_panel != new_panel:
        bits.append(f"panel {'+'.join(now_panel)} -> {'+'.join(new_panel)}")
    m = (t.get("review") or {}).get("meta") or {}
    bits.append(f"meta-review adds {m.get('priorities', 'no')} priorities" + (
        f", max {m['max_picks']} picks" if m.get("max_picks") else ""))
    dests = [d["name"] for d in t["destinations"]]
    if old != dests[0]:
        bits.append(f"publish target {old} -> {dests[0]}")
    bits.append("Publish offers " + ", ".join(dests))
    return "; ".join(bits)


def backfill_csv() -> Path:
    return tl.templates_root() / "backfill.csv"


def backfill_docs(args) -> list[str]:
    """The documents `template backfill --apply` may change: each CSV row marked `adopt` with a template (the same
    list before and after the run, so the commit after it finds them). [] when there is no CSV (the command itself
    says so)."""
    out = Path(args.csv) if args.csv else backfill_csv()
    try:
        with out.open() as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return []
    return [r["doc"] for r in rows if r.get("action") == "adopt" and r.get("template") and r.get("doc")]


def cmd_backfill(args) -> int:
    out = Path(args.csv) if args.csv else backfill_csv()
    if args.plan:
        rows = []
        for doc in _docs():
            snap = tl.read_snapshot(doc)
            published = "yes" if (doc_paths(doc).root / "published.json").exists() else "no"
            if snap is not None:
                rows.append({"doc": doc, "template": snap.name, "why": "already on a template", "published": published,
                             "changes": "", "action": "done"})
                continue
            if doc in SKIP_DOCS:
                rows.append({"doc": doc, "template": "", "why": SKIP_DOCS[doc], "published": published,
                             "changes": "", "action": "skip"})
                continue
            got = propose(doc)
            if got is None:
                rows.append({"doc": doc, "template": "", "why": "no legacy_kinds row names it: add one to the "
                             "workspace file and plan again", "published": published, "changes": "", "action": "skip"})
                continue
            name, why = got
            rows.append({"doc": doc, "template": name, "why": why, "published": published,
                         "changes": _changes(doc, name), "action": "adopt"})
        with out.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["doc", "template", "why", "published", "changes", "action"])
            w.writeheader()
            w.writerows(rows)
        from collections import Counter
        c = Counter(r["template"] for r in rows if r["action"] == "adopt")
        jsonout.put(csv=str(out), rows=rows)
        print(f"wrote {out}: {sum(c.values())} to adopt ({', '.join(f'{k} {v}' for k, v in sorted(c.items()))}), "
              f"{sum(r['action'] == 'skip' for r in rows)} skip, {sum(r['action'] == 'done' for r in rows)} done")
        return OK
    if not out.exists():
        _bad(f"no {out}: run `template backfill --plan` first")
    from dockitchen.engine.cli import _refresh
    done, adopted = 0, []
    with out.open() as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if r.get("action") != "adopt" or not r.get("template"):
            continue
        if tl.read_snapshot(r["doc"]) is not None:
            continue
        before = set(_replay_cost(r["doc"])[0])
        adopt(r["doc"], r["template"])
        after = set(_replay_cost(r["doc"])[0])
        if after - before:
            _bad(f"{r['doc']}: adoption made {', '.join(sorted(after - before))} stale; stopped (this is a bug)")
        if not args.no_refresh:
            _refresh(r["doc"])
        done += 1
        adopted.append({"doc": r["doc"], "template": r["template"]})
        print(f"{r['doc']}: {r['template']} (baseline)")
    print(f"adopted {done} documents; nothing newly stale")
    jsonout.put(csv=str(out), adopted=adopted)
    return OK


# -- apply-edit (a page's `templateedits` record) -------------------------------------------------------------------

PAGE_PARTS = {"label", "description", "inputs", "brief", "includes", "rules", "meta", "panel", "destinations",
              "required", "voice", "image_maker", "step_params", "step_settings", "examples"}
# What a page may change of a loop or a branch template step (`step_settings`); code, ids and actions stay in git.
STEP_SETTINGS = {"loop": {"until", "max_rounds", "panel"}, "branch": {"versions", "then", "pick"}}
# Destination settings a page may set (an allow-list: site, slug, geo, audience and paths stay in the destination file,
# chat or git, so a page cannot move every post to one slug, switch off the SEO/GEO check or point a publisher at a path).
PAGE_SETTINGS = {"author", "draft", "default_tags", "folder", "title"}


@contextlib.contextmanager
def templates_lock():
    with portable.file_lock(tl.templates_root() / ".lock"):
        yield


def _git_top() -> Path:
    """The top of the git repo that holds the templates (this repo today; the content repo in Phase 2)."""
    p = subprocess.run(["git", "-C", str(tl.templates_root()), "rev-parse", "--show-toplevel"], capture_output=True,
                       text=True)
    return Path(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else tl.templates_root()


def _git(*a, check=True) -> subprocess.CompletedProcess:
    """git at the top of that repo, so the repo-relative paths every caller passes mean what they say."""
    return subprocess.run(["git", "-C", str(_git_top()), *a], capture_output=True, text=True, check=check)


def _check_doc(rec: dict) -> list[str]:
    """The record's `doc` must be a real document, and on a canvas the canvas's own document."""
    doc = rec.get("doc") or ""
    if not doc:
        return []
    if not isinstance(doc, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", doc) or doc in tl.RESERVED or \
            not doc_paths(doc).state_file.is_file():
        return [f"doc {doc!r} is not a DocKitchen document"]
    store = rec.get("store") or ""
    if store.startswith("https://"):
        try:
            from dockitchen.workspace import WorkspaceError, settings
            canvases = json.loads((settings().state / "flow_canvases.json").read_text())
        except (OSError, ValueError, WorkspaceError):
            canvases = {}
        owner = next((d for d, u in canvases.items() if (u.get("url") if isinstance(u, dict) else u) == store), None)
        if owner is not None and owner != doc:
            return [f"a record from {owner}'s canvas cannot change {doc}"]
        if owner is None and doc:
            return [f"only a document's own canvas can switch it to a template (store {store} is not {doc}'s canvas)"]
    return []


def _check_record(rec: dict) -> list[str]:
    if not isinstance(rec, dict):
        return ["the record must be a mapping"]
    errs = _check_doc(rec)
    if rec.get("action") not in ("save", "save_as"):
        errs.append("action must be save or save_as")
    if ":" in str(rec.get("template") or ""):
        errs.append(f"{rec.get('template')} is a pack's template: a pack is read-only here (update the pack instead)")
    parts = rec.get("parts") or {}
    if not isinstance(parts, dict):
        return errs + ["parts must be a mapping"]
    extra = sorted(set(parts) - PAGE_PARTS)
    if extra:
        errs.append(f"a page may not change: {', '.join(extra)} (only {', '.join(sorted(PAGE_PARTS))})")
    for k in ("label", "description", "brief"):
        if k in parts and not isinstance(parts[k], str):
            errs.append(f"{k} must be text")
    if "rules" in parts and not (isinstance(parts["rules"], list) and all(isinstance(x, str) for x in parts["rules"])):
        errs.append("rules must be a list of lines")
    if "panel" in parts:
        allowed = set(tl.reviewer_choices())
        bad = [r for r in parts["panel"] or [] if r not in allowed]
        if bad or not isinstance(parts["panel"], list):
            errs.append(f"panel must name existing reviewers ({', '.join(sorted(allowed))}); not: {', '.join(map(str, bad))}")
    if "meta" in parts:
        m = parts["meta"] or {}
        bad = sorted(set(m) - {"priorities", "max_picks", "auto", "persona"})
        if bad:
            errs.append(f"meta: a page may not change {', '.join(bad)}")
        if "persona" in m and m["persona"] not in tl.meta_persona_choices():
            errs.append(f"meta persona must be one of {', '.join(tl.meta_persona_choices())}")
        if "max_picks" in m and m["max_picks"] is not None and not (isinstance(m["max_picks"], int) and 1 <= m["max_picks"] <= 20):
            errs.append("meta max_picks must be 1-20")
        if "auto" in m and not isinstance(m["auto"], bool):
            errs.append("meta auto must be true or false")
        if "priorities" in m and not isinstance(m["priorities"], str):
            errs.append("meta priorities must be text")
    if "destinations" in parts:
        names = set(tl.list_destinations())
        for d in parts["destinations"] or []:
            if not isinstance(d, dict) or d.get("name") not in names:
                errs.append(f"destination must be one of {', '.join(sorted(names))}")
                continue
            bad = sorted(set(d) - {"name", "set"})
            if bad:
                errs.append(f"destination {d['name']}: a page may change only its settings, not {', '.join(bad)}")
            if not isinstance(d.get("set") or {}, dict):
                errs.append(f"destination {d['name']}: set must map settings to values")
                continue
            for k, v in (d.get("set") or {}).items():
                if k not in PAGE_SETTINGS:
                    errs.append(f"destination {d['name']}: setting {k} cannot be set from a page "
                                f"(a page may set {', '.join(sorted(PAGE_SETTINGS))})")
                elif not (isinstance(v, (str, bool, int)) or (isinstance(v, list) and all(isinstance(x, str) for x in v))):
                    errs.append(f"destination {d['name']}: setting {k} must be text, a number, true/false or a list")
    if "step_params" in parts:
        sp = parts["step_params"]
        if not isinstance(sp, dict) or not all(isinstance(v, dict) for v in sp.values()):
            errs.append("step_params must map a step id to its settings")
        else:
            for sid, prm in sp.items():
                for k, v in prm.items():
                    if not (isinstance(k, str) and re.fullmatch(r"[a-z_][a-z0-9_]*", k)) or not isinstance(v, (str, bool, int)):
                        errs.append(f"step {sid}: setting {k!r} must be text, a number or true/false")
                    elif k == "image_style" and v not in tl.list_image_styles():
                        errs.append(f"step {sid}: image style must be one of {', '.join(tl.list_image_styles())}")
                    elif k in ("style_spec", "summaries"):
                        errs.append(f"step {sid}: {k} is filled in by Writer, not set from a page")
    if "step_settings" in parts:
        errs += _check_step_settings(parts["step_settings"])
    if "examples" in parts:
        ex = parts["examples"]
        if not (isinstance(ex, list) and all(isinstance(x, str) for x in ex)):
            errs.append("examples must be a list of document names")
        else:
            try:        # only the names it adds must be documents: a deleted example can still be removed
                had = set(tl.resolve(rec.get("template")).get("examples") or [])
            except tl.TemplateError:
                had = set()
            errs += [f"example {x!r} is not a document" for x in ex if x not in had and (
                     not re.fullmatch(r"[a-z0-9][a-z0-9-]*", x) or x in tl.RESERVED
                     or not doc_paths(x).state_file.is_file())]
    if "voice" in parts and parts["voice"] not in tl.voice_choices():
        errs.append(f"voice must be one of {', '.join(tl.voice_choices())}")
    if "image_maker" in parts and parts["image_maker"]:      # "" or null clears it
        from dockitchen.engine import image_maker as im
        from dockitchen.plugins import registry
        shape = im.errors(parts["image_maker"])     # a name, or {plugin, params} (0.2.11)
        try:
            if shape:
                raise registry.PluginError("image_maker", shape[0])
            registry.find("step", im.name_of(parts["image_maker"]))
        except registry.PluginError as e:
            errs.append(f"image_maker must be a step plugin's name, {{plugin, params}} or empty ({e})")
    if "includes" in parts and not (isinstance(parts["includes"], dict) and
                                    all(isinstance(k, str) and isinstance(v, str) for k, v in parts["includes"].items())):
        errs.append("includes must map a shared file to its text")
    if "destinations" in parts and not isinstance(parts["destinations"], list):
        errs.append("destinations must be a list")
    if "inputs" in parts:
        errs += tl.check_schema(parts["inputs"], tl.schema_part("properties", "inputs"), "inputs")
    if "required" in parts:
        errs += tl.check_schema(parts["required"], tl.schema_part("properties", "shape", "properties", "required"),
                                "required")
    if rec.get("action") == "save_as":
        name = str(rec.get("name") or "")
        if not tl._NAME.match(name) or name in tl.RESERVED:
            errs.append(f"new template name {name!r}: lowercase letters, digits and dashes")
        elif (tl.templates_root() / name).exists():
            errs.append(f"a template named {name} already exists")
        if not str(rec.get("label") or "").strip():
            errs.append("a new template needs a label")
    return errs


def _check_step_settings(ss) -> list[str]:
    """A page's loop and branch settings: the shapes and values (the template's own check, `tl.load`, runs on the
    result before anything is saved, so a version's instruction file must exist)."""
    from dockitchen.engine import branches, loops
    if not isinstance(ss, dict) or not all(isinstance(v, dict) for v in ss.values()):
        return ["step_settings must map a step id to its settings"]
    errs = []
    allowed = set().union(*STEP_SETTINGS.values())
    reviewers = set(tl.reviewer_choices())
    for sid, st in ss.items():
        bad = sorted(set(st) - allowed)
        if bad:
            errs.append(f"step {sid}: a page may not change {', '.join(bad)} (only {', '.join(sorted(allowed))})")
        if "until" in st:
            try:
                loops.parse_until(str(st["until"]))
            except ValueError as e:
                errs.append(f"step {sid}: target: {e}")
        if "max_rounds" in st and not (isinstance(st["max_rounds"], int) and not isinstance(st["max_rounds"], bool)
                                       and 1 <= st["max_rounds"] <= loops.MAX_ROUNDS):
            errs.append(f"step {sid}: max_rounds must be 1 to {loops.MAX_ROUNDS}")
        if "panel" in st and not (isinstance(st["panel"], list) and all(r in reviewers for r in st["panel"])):
            errs.append(f"step {sid}: panel must name existing reviewers ({', '.join(sorted(reviewers))})")
        if "pick" in st and branches.LEGACY_PICKS.get(st["pick"], st["pick"]) not in branches.PICKS:
            errs.append(f"step {sid}: pick must be human or judge")
        if "then" in st:
            try:
                th = branches._then(st["then"])
                if th and th["action"] == "loop":
                    loops.parse_until(th["until"])
            except (ValueError, TypeError) as e:
                errs.append(f"step {sid}: then: {e}")
        if "versions" in st:
            vs = st["versions"]
            if not isinstance(vs, list) or not all(isinstance(v, dict) for v in vs):
                errs.append(f"step {sid}: versions must be a list of versions")
                continue
            if not branches.MIN_VERSIONS <= len(vs) <= branches.MAX_VERSIONS:
                errs.append(f"step {sid}: a branch makes {branches.MIN_VERSIONS} to {branches.MAX_VERSIONS} versions")
            errs += [f"step {sid}: {e}" for e in tl.check_schema(vs, {"type": "array", "items": {
                "$ref": "#/$defs/branch_version"}}, "versions", tl.schema())]
    return errs


def _own_list_part(new: list, parent: list) -> tuple[list, list]:
    """(what the child stores, parent entries the new list drops)."""
    return [x for x in new if x not in parent], [x for x in parent if x not in new]


def plan_edit(rec: dict) -> dict:
    """Work out the files a record writes, without writing anything. Returns {name, raw, files: {rel: text},
    summary: [..], new: bool}."""
    src_name = rec.get("template")
    base = tl.raw_template(src_name)
    if int(rec.get("base_version") or 0) != int(base["version"]):
        _bad(f"{src_name} is at v{base['version']}, the page edited v{rec.get('base_version')}: "
             f"reload the page and merge with the newer text")
    parts = rec.get("parts") or {}
    resolved = tl.resolve(src_name)
    parent_name = base.get("extends")
    parent = tl.resolve(parent_name, parent=True) if parent_name else {}
    files: dict[str, str] = {}
    summary: list[str] = []
    save_as = rec["action"] == "save_as"
    name = rec["name"] if save_as else src_name
    if save_as and (tl.templates_root() / name).exists():     # checked again under the lock
        _bad(f"a template named {name} already exists")

    # Inheritance is one level: a copy of a child is flattened; so is any copy that drops an inherited part.
    copy_all = save_as and (bool(rec.get("copy")) or bool(parent_name))
    if save_as and not copy_all:
        drops = []
        for key in ("rules",):
            if key in parts:
                drops += _own_list_part(parts[key], resolved.get(key) or [])[1]
        if drops or "includes" in parts:
            copy_all = True     # a child cannot remove what its parent has, or replace a shared file: full copy
    if save_as and copy_all:
        raw = {k: v for k, v in resolved.items() if k != "extends"}
        raw["name"], raw["version"], raw["label"] = name, 1, rec["label"]
        # make the template's own (non-shared) files local to the new folder
        for key in tl.FILE_KEYS:
            rel = tl._get(raw, key)
            if rel and not rel.startswith("_shared/"):
                files[f"{name}/{Path(rel).name}"] = tl.read_part(rel)
                tl._set(raw, key, Path(rel).name)
        raw["include"] = [r if r.startswith("_shared/") else Path(r).name for r in raw.get("include") or []]
        for r in resolved.get("include") or []:
            if not r.startswith("_shared/"):
                files[f"{name}/{Path(r).name}"] = tl.read_part(r)
        raw["destinations"] = [d if d.get("set") else d["name"] for d in raw.get("destinations") or []]
        summary.append(f"new template {name} (full copy of {src_name})")
        parent = {}
        owner_resolved = resolved
    elif save_as:
        raw = {"name": name, "label": rec["label"], "description": resolved.get("description", ""), "version": 1,
               "extends": src_name}
        summary.append(f"new template {name} (extends {src_name}, holds only what changed)")
        parent = resolved
        owner_resolved = resolved
    else:
        raw = dict(base)
        raw["version"] = int(base["version"]) + 1
        owner_resolved = resolved

    def own_path(filename: str) -> str:
        return f"{name}/{filename}"

    if "label" in parts and parts["label"].strip() and parts["label"] != owner_resolved.get("label"):
        raw["label"] = parts["label"].strip()
        summary.append("label")
    if "description" in parts and parts["description"] != owner_resolved.get("description", ""):
        raw["description"] = parts["description"]
        summary.append("description")
    if "inputs" in parts and parts["inputs"] != owner_resolved.get("inputs"):
        pin = parent.get("inputs") or []
        if parent:
            own = [i for i in parts["inputs"] if i not in pin]
            dropped = [i["key"] for i in pin if i["key"] not in [x["key"] for x in parts["inputs"]]]
            if dropped:
                _bad(f"inputs {', '.join(dropped)} come from {parent['name']}; remove them there, or Save as new "
                     f"with a full copy")
            raw["inputs"] = own
        else:
            raw["inputs"] = parts["inputs"]
        summary.append("inputs")
    if "rules" in parts and parts["rules"] != owner_resolved.get("rules"):
        if parent:
            own, dropped = _own_list_part(parts["rules"], parent.get("rules") or [])
            if dropped:
                _bad(f"rules from {parent['name']} cannot be removed in {name}: change them there, or Save as new "
                     f"with a full copy")
            raw["rules"] = own
        else:
            raw["rules"] = parts["rules"]
        summary.append("rules")
    if "brief" in parts and parts["brief"] != tl.read_part(owner_resolved["brief"]):
        rel = owner_resolved.get("brief")
        if not save_as and rel and rel.startswith(f"{name}/"):
            files[rel] = parts["brief"]
        else:
            files[own_path("brief.md")] = parts["brief"]
            raw["brief"] = "brief.md"
        summary.append("brief")
    for rel, text in (parts.get("includes") or {}).items():
        if rel not in (owner_resolved.get("include") or []):
            _bad(f"{rel} is not one of {name}'s shared rule files")
        if text == tl.read_part(rel):
            continue
        if save_as:
            local = Path(rel).name
            files[own_path(local)] = text
            raw["include"] = [local if (r == rel or r == Path(rel).name) else r for r in raw.get("include") or []]
            summary.append(f"{Path(rel).name} (copied into {name})")
        else:
            files[rel] = text
            users = tl.include_users(rel)
            summary.append(f"{rel} (shared: used by {', '.join(users)})")
    if "meta" in parts:
        m = parts["meta"] or {}
        rmeta = dict(((raw.get("review") or {}).get("meta")) or {})
        cur = dict((owner_resolved.get("review") or {}).get("meta") or {})
        changed = []
        if "priorities" in m and m["priorities"] != (tl.read_part(cur["priorities"]) if cur.get("priorities") else ""):
            rel = cur.get("priorities")
            if not save_as and rel and (rel.startswith(f"{name}/") or rel.startswith("_shared/")):
                files[rel] = m["priorities"]
                if rel.startswith("_shared/"):
                    changed.append(f"priorities {rel} (shared: used by {', '.join(tl.include_users(rel)) or 'meta-reviews'})")
                else:
                    changed.append("priorities")
            else:
                files[own_path("meta.md")] = m["priorities"]
                rmeta["priorities"] = "meta.md"
                changed.append("priorities")
        for k in ("max_picks", "auto", "persona"):
            if k in m and m[k] != cur.get(k):
                rmeta[k] = m[k]
                changed.append(k)
        if changed:
            raw.setdefault("review", {})
            raw["review"] = {**(raw.get("review") or {}), "meta": rmeta}
            summary.append("meta-review " + ", ".join(changed))
    if "step_params" in parts:
        cur = {st["id"]: st for st in owner_resolved.get("steps") or []}
        unknown = [sid for sid in parts["step_params"] if sid not in cur]
        if unknown:
            _bad(f"no step {', '.join(unknown)} in {name}")
        changed = {sid: prm for sid, prm in parts["step_params"].items() if prm != (cur[sid].get("params") or {})}
        if changed:
            if parent or raw.get("extends"):     # a child stores only {id, params} overrides; the merge fills the rest
                own = {st["id"]: dict(st) for st in raw.get("steps") or []}
                for sid, prm in changed.items():
                    own.setdefault(sid, {"id": sid})["params"] = prm
                raw["steps"] = list(own.values())
            else:
                raw["steps"] = [dict(st, params=changed.get(st["id"], st.get("params")))
                                if st.get("params") is not None or st["id"] in changed else st
                                for st in (raw.get("steps") or [])]
            summary.append("step settings (" + ", ".join(changed) + ")")
    if "step_settings" in parts:
        cur = {st["id"]: st for st in owner_resolved.get("steps") or []}
        unknown = [sid for sid in parts["step_settings"] if sid not in cur]
        if unknown:
            _bad(f"no step {', '.join(unknown)} in {name}")
        changed = {}
        for sid, st in parts["step_settings"].items():
            kind = cur[sid].get("action")
            if kind not in STEP_SETTINGS:
                _bad(f"step {sid} is a {kind} step: a page changes settings of loop and branch steps only")
            bad = sorted(set(st) - STEP_SETTINGS[kind])
            if bad:
                _bad(f"step {sid} is a {kind}: a page may not change its {', '.join(bad)}")
            diff = {k: v for k, v in st.items() if v != cur[sid].get(k)}
            if diff:
                changed[sid] = diff
        if changed:
            own = {st["id"]: dict(st) for st in raw.get("steps") or []}
            for sid, diff in changed.items():     # a child stores only the changed keys; the merge fills the rest
                own.setdefault(sid, {"id": sid}).update(diff)
            raw["steps"] = list(own.values()) if (parent or raw.get("extends")) else [
                own.get(st["id"], st) for st in raw.get("steps") or []]
            summary.append("step settings (" + ", ".join(changed) + ")")
    if "voice" in parts and parts["voice"] != owner_resolved.get("voice"):
        raw["voice"] = parts["voice"]
        summary.append("voice")
    if "image_maker" in parts and (parts["image_maker"] or "") != (owner_resolved.get("image_maker") or ""):
        if parts["image_maker"]:
            raw["image_maker"] = parts["image_maker"]
        elif owner_resolved.get("image_maker") and (parent or raw.get("extends")) and "image_maker" not in raw:
            raw["image_maker"] = ""     # a child clears what its parent sets
        else:
            raw.pop("image_maker", None)
        summary.append("image maker")
    if "panel" in parts and parts["panel"] != (owner_resolved.get("review") or {}).get("panel"):
        raw["review"] = {**(raw.get("review") or {}), "panel": list(parts["panel"])}
        summary.append("reviewer panel")
    if "destinations" in parts:
        new = [{"name": d["name"], **({"set": d["set"]} if d.get("set") else {})} for d in parts["destinations"]]
        if parent and not copy_all:
            names = [d["name"] for d in new]
            pnames = [d["name"] for d in parent.get("destinations") or []]
            if all(n in pnames for n in names) and any(n not in names for n in pnames):
                _bad(f"{name} only changes settings of {parent['name']}'s destinations, so it cannot drop one: "
                     f"Save as new with a full copy, or change {parent['name']}")
        if new != owner_resolved.get("destinations"):
            raw["destinations"] = [d if d.get("set") else d["name"] for d in new]
            summary.append("destinations")
    if "examples" in parts and parts["examples"] != (owner_resolved.get("examples") or []):
        raw["examples"] = list(parts["examples"])     # a child's list replaces its parent's (tl.merge)
        summary.append("examples")
    if "required" in parts and parts["required"] != (owner_resolved.get("shape") or {}).get("required"):
        shape = dict(owner_resolved.get("shape") or {}) if not raw.get("shape") else dict(raw["shape"])
        shape["required"] = list(parts["required"])
        if not save_as or copy_all:
            shape = {k: (Path(v).name if k == "guidance" and v.startswith(f"{name}/") else v) for k, v in shape.items()}
        if shape.get("guidance") and "/" in shape["guidance"] and not shape["guidance"].startswith("_shared/"):
            # inherited guidance file: keep reading the parent's copy through a local copy
            files[own_path(Path(shape["guidance"]).name)] = tl.read_part(shape["guidance"])
            shape["guidance"] = Path(shape["guidance"]).name
        raw["shape"] = shape
        summary.append("required sections")
    if not save_as and len(summary) == 0:
        _bad("nothing changed")
    return {"name": name, "raw": raw, "files": files, "summary": summary, "new": save_as}


def _save_target(kind: str, rel: str) -> Path:
    """Where saving over `rel` writes: the layer that holds it, else the first one (engine.content). A file from the
    org pack's cache is refused with the PackFileError text (design call 5); one in a local override clone is
    written there (the caller tells the user to commit and push it in the clone)."""
    from dockitchen.orgpack import PackFileError
    try:
        return content.writable(content.find(kind, rel))
    except PackFileError as e:
        _bad(str(e))


def _save_folder(path: Path) -> Path:
    """Like _save_target for a folder that already exists (a voice's): refused with the pack text when it is in the pack."""
    from dockitchen.orgpack import PackFileError
    try:
        return content.writable(path)
    except PackFileError as e:
        _bad(str(e))


def _pack_note(paths) -> str:
    """The commit-and-push note for the paths written into a local pack clone ("" when none were)."""
    return " ".join(content.override_note(p) for p in paths if content.owner(p) == "pack")


def _write_edit(plan: dict) -> list[Path]:
    """Write the template.yaml and part files; return every path written (for the commit)."""
    root = tl.templates_root()
    written = []
    tdir = root / plan["name"]
    tdir.mkdir(parents=True, exist_ok=True)
    order = ["name", "label", "description", "version", "extends", "kind", "inputs", "brief", "include", "rules",
             "voice", "image_maker", "shape", "steps", "review", "images", "examples", "destinations"]
    raw = {k: plan["raw"][k] for k in order if k in plan["raw"]}
    (tdir / "template.yaml").write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, width=120))
    written.append(tdir / "template.yaml")
    for rel, text in plan["files"].items():
        f = _save_target("templates", rel)     # a `_shared/` part saves where it is found (a pack part: refused)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if text.endswith("\n") else text + "\n")
        written.append(f)
    return written


def apply_edit(rec: dict, git: bool = True, rebuild: bool = True) -> dict:
    errs = _check_record(rec)
    if errs:
        _bad("refused: " + "; ".join(errs))
    root = tl.templates_root()
    if root.resolve() != content_dir("templates").resolve():     # a sandbox reading the workspace's templates
        _bad(f"refused: the templates in use ({root}) are not under this documents root ({docs_root()}); "
             f"a sandbox without its own writing/templates/ reads the repo's but may not change them")
    with templates_lock():
        if git:
            _before_change()
        plan = plan_edit(rec)
        backup = {}
        for rel in list(plan["files"]) + [f"{plan['name']}/template.yaml"]:
            f = _save_target("templates", rel)       # refuses a pack part before anything is written
            backup[f] = f.read_text() if f.exists() else None
        doc = rec.get("doc") if rec.get("action") == "save_as" and rec.get("use_for_doc") else None
        snap_dir = tl.snapshot_dir(doc) if doc else None
        snap_backup = None
        if snap_dir is not None and snap_dir.exists():
            snap_backup = snap_dir.with_name("template.bak")
            shutil.rmtree(snap_backup, ignore_errors=True)
            shutil.copytree(snap_dir, snap_backup)
        committed = False
        try:
            written = _write_edit(plan)
            t = tl.load(plan["name"])
            for other in tl.list_templates():     # every template that extends this one must still load
                if tl.raw_template(other).get("extends") == plan["name"]:
                    tl.load(other)
            out = {"template": plan["name"], "version": t["version"], "changed": plan["summary"],
                   "files": [str(p) for p in written], "commit": "", "pushed": False}
            if doc:
                out["switch"] = adopt(doc, plan["name"], switch=tl.read_snapshot(doc) is not None)
                written += [p for p in snap_dir.rglob("*") if p.is_file()]
            who = rec.get("by") or "unknown"
            where = rec.get("store") or "chat"
            msg = (f"Template: {plan['name']} v{t['version']} ({', '.join(plan['summary'])})"
                   + (f", {doc} switched to it" if doc else "") + f", requested by {who} from {where}")
            if _pack_note(written):
                out["note"] = _pack_note(written)
            if git:
                top = Path(_git("rev-parse", "--show-toplevel").stdout.strip()).resolve()
                rels = [str(p.resolve().relative_to(top)) for p in written if content.owner(p) == "workspace"]
                sha = gitsync.commit(top, [*rels, *([str(snap_dir.resolve().relative_to(top))] if doc else [])],
                                     msg + "\n\nrecord: " + json.dumps({k: rec.get(k) for k in ("id", "store", "by", "at")}))
                committed = True
                out["commit"] = _git("rev-parse", "--short", "HEAD").stdout.strip()
                out["files"] = rels
        except Exception as e:      # refused or failed before the commit: put every file back as it was
            if not committed:
                for f, text in backup.items():
                    if text is None:
                        f.unlink(missing_ok=True)
                    else:
                        f.write_text(text)
                if plan["new"]:
                    shutil.rmtree(root / plan["name"], ignore_errors=True)
                if snap_dir is not None:
                    shutil.rmtree(snap_dir, ignore_errors=True)
                    if snap_backup is not None:
                        shutil.copytree(snap_backup, snap_dir)
                if git:
                    _git("reset", "-q", "--", *[str(p) for p in backup], check=False)
            if snap_backup is not None:
                shutil.rmtree(snap_backup, ignore_errors=True)
            from dockitchen.engine.cli import BadInput
            if isinstance(e, (BadInput, tl.TemplateError)):
                _bad(f"refused, nothing saved: {e}")
            _bad(f"failed, nothing saved: {type(e).__name__}: {e}")
        if snap_backup is not None:
            shutil.rmtree(snap_backup, ignore_errors=True)
        if git:
            out.update(_push_own(sha))
        if doc:
            steps, calls = _replay_cost(doc)
            out["switch"]["stale"], out["switch"]["replay_calls"] = steps, calls
        if rebuild:
            out["rebuilt"] = rebuild_canvases(rec["template"]) + (
                rebuild_canvases(plan["name"]) if plan["name"] != rec["template"] else [])
            if doc and doc not in out["rebuilt"]:
                rebuild_canvases(docs=[doc])
                out["rebuilt"].append(doc)
    return out


REVIEWER_MAX = 20000      # characters: a reviewer persona is a page of instructions, not a document


def apply_reviewer_edit(rec: dict, git: bool = True, rebuild: bool = True) -> dict:
    """A reviewer persona edited on a page: `reviewer_save` overwrites writing/personas/reviewers/<reviewer>.md (every
    template and document that uses it reviews with the new text from now on; their old review steps go stale), and
    `reviewer_save_as` writes a new reviewer, optionally adding it to the record's template panel (a template edit,
    its own commit). The page cannot change the `sees-images` and `web` lines or write anywhere else."""
    if not isinstance(rec, dict):
        _bad("refused: the record must be a mapping")
    errs = _check_doc(rec)
    action, base_name, text = rec.get("action"), rec.get("reviewer"), rec.get("text")
    d = content_dir("personas") / "reviewers"          # where a new reviewer goes
    if ":" in str(base_name):
        errs.append(f"{base_name} is a pack's reviewer: a pack is read-only here (update the pack instead)")
    elif base_name not in tl.reviewer_choices():
        errs.append(f"reviewer must be one of {', '.join(tl.reviewer_choices())}")
    if not isinstance(text, str) or not text.strip() or len(text) > REVIEWER_MAX:
        errs.append(f"text must be the reviewer's instructions (1-{REVIEWER_MAX} characters)")
    name = base_name if action == "reviewer_save" else str(rec.get("name") or "")
    if action == "reviewer_save_as":
        if not tl._NAME.match(name):
            errs.append(f"new reviewer name {name!r}: lowercase letters, digits and dashes")
        elif content.find("personas", f"reviewers/{name}.md").exists():
            errs.append(f"a reviewer named {name} already exists")
    elif action != "reviewer_save":
        errs.append("action must be reviewer_save or reviewer_save_as")
    if errs:
        _bad("refused: " + "; ".join(errs))
    base_text = content.find("personas", f"reviewers/{base_name}.md").read_text()
    if action == "reviewer_save" and not rec.get("base_sha"):
        _bad("refused: saving over a reviewer needs base_sha (the text the page started from)")
    flags = {"sees-images": "sees-images: true", "web": "web: true"}
    is_flag = re.compile(r"\s*(sees-images|web)\s*:\s*true\s*", re.I)
    body = "\n".join(ln for ln in text.splitlines() if not is_flag.fullmatch(ln)).strip() + "\n"
    head = _header(base_text)      # keep the base's image and web access; a page cannot add or remove either
    body = "".join(f"{ln}\n" for k, ln in flags.items() if head.get(k, "").lower() == "true") + body
    target = _save_target("personas", f"reviewers/{name}.md") if action == "reviewer_save" else d / f"{name}.md"
    in_pack = content.owner(target) == "pack"
    if action == "reviewer_save" and body == base_text:
        _bad("nothing changed")
    out = {"reviewer": name, "action": action, "commit": "", "pushed": False}
    with templates_lock():
        if git:
            _before_change()
        # checked again under the lock: another session may have saved in the meantime
        if action == "reviewer_save_as" and (target.exists() or content.find("personas", f"reviewers/{name}.md").exists()):
            _bad(f"refused: a reviewer named {name} already exists")
        if action == "reviewer_save" and rec["base_sha"] != tl.sha(target.read_text()):
            _bad(f"{base_name} changed since the page loaded it: reload the page and merge with the newer text")
        old = target.read_text() if target.exists() else None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
        if in_pack:
            out["note"] = content.override_note(target)
        if git and not in_pack:
            top = Path(_git("rev-parse", "--show-toplevel").stdout.strip()).resolve()
            rel = str(target.resolve().relative_to(top))
            users = [t for t in tl.list_templates() if name in ((tl.resolve(t).get("review") or {}).get("panel") or [])]
            msg = (f"Reviewer: {name} ({'new, from ' + base_name if action == 'reviewer_save_as' else 'edited; used by ' + (', '.join(users) or 'no template')})"
                   f", requested by {rec.get('by') or 'unknown'} from {rec.get('store') or 'chat'}")
            try:
                sha = gitsync.commit(top, [rel], msg)
            except gitsync.SyncError as e:
                if old is None:
                    target.unlink(missing_ok=True)
                else:
                    target.write_text(old)
                _git("reset", "-q", "--", rel, check=False)
                _bad(f"failed, nothing saved: {e}")
            out["commit"] = _git("rev-parse", "--short", "HEAD").stdout.strip()
            out.update(_push_own(sha))
    if action == "reviewer_save_as" and rec.get("add_to_template") and rec.get("template"):
        t = tl.resolve(rec["template"])
        panel = list((t.get("review") or {}).get("panel") or [])
        if rec.get("replace") in panel:          # "use the new one instead of the one I started from"
            panel[panel.index(rec["replace"])] = name
        elif name not in panel:
            panel.append(name)
        out["template_edit"] = apply_edit({"action": "save", "template": rec["template"],
                                           "base_version": tl.raw_template(rec["template"])["version"],
                                           "parts": {"panel": panel}, "by": rec.get("by"), "store": rec.get("store"),
                                           "id": rec.get("id")}, git=git, rebuild=rebuild)
    elif rebuild:
        out["rebuilt"] = rebuild_canvases()
    return out


VOICE_MAX = 300000       # characters of SKILL.md


def _before_change() -> None:
    """With git.sync auto, pull --ff-only before writing (gitsync.before_change); refuse when it fails."""
    try:
        gitsync.before_change(_git_top())
    except gitsync.SyncError as e:
        _bad(f"nothing written: {e}")


def _push_own(sha: str) -> dict:
    """With git.sync auto, push this edit's commit, only when it is the one commit waiting (gitsync.push_own); never
    someone else's local work. {pushed[, push_error]}."""
    top = _git_top()
    if gitsync.sync_mode(top) != "auto":
        return {"pushed": False}
    return gitsync.push_own(top, sha)


def _commit(paths: list[Path], msg: str) -> dict:
    """Commit exactly these paths (gitsync.commit), then push as _push_own does. {commit, pushed[, push_error]}."""
    top = _git_top().resolve()
    rels = [str(p.resolve().relative_to(top)) for p in paths]
    sha = gitsync.commit(top, rels, msg)
    return {"commit": _git("rev-parse", "--short", "HEAD").stdout.strip(), **_push_own(sha)}


def apply_voice_edit(rec: dict, git: bool = True, rebuild: bool = True) -> dict:
    """A voice (writer persona) edited on a page. `voice_save` rewrites the voice's SKILL.md where writer_skill finds it:
    personas/writers/<name>/ or a skills/<name>/ folder beside personas/ (every template on that voice writes with it
    from now on; old writing steps that used it go stale). A cached pack's voice is refused; a pack override clone's
    is written there with a commit-and-push note. `voice_save_as`
    copies the voice folder (SKILL.md, references/, check.py) to a new name with the edited SKILL.md, and can make it
    the record's template's voice (a template edit, its own commit). check.py is code: never edited from a page."""
    if not isinstance(rec, dict):
        _bad("refused: the record must be a mapping")
    errs = _check_doc(rec)
    voices = tl.voice_choices()
    action, base, text = rec.get("action"), rec.get("voice"), rec.get("text")
    if ":" in str(base):
        errs.append(f"{base} is a pack's voice: a pack is read-only here (update the pack instead)")
    elif base not in voices:
        errs.append(f"voice must be one of {', '.join(voices)}")
    if not isinstance(text, str) or not text.strip() or len(text) > VOICE_MAX:
        errs.append("text must be the voice's SKILL.md")
    root = content_dir("personas") / "writers"          # where a new voice goes
    name = str(rec.get("name") or "")
    if action == "voice_save_as":
        if not tl._NAME.match(name):
            errs.append(f"new voice name {name!r}: lowercase letters, digits and dashes")
        elif writer_skill(f"writers/{name}").is_file() or content.find("personas", f"writers/{name}").exists():
            errs.append(f"a voice named {name} already exists")
    elif action == "voice_save":
        name = base.split("/", 1)[1] if isinstance(base, str) and "/" in base else ""
    else:
        errs.append("action must be voice_save or voice_save_as")
    if errs:
        _bad("refused: " + "; ".join(errs))
    src = writer_skill(base).parent                    # a personas/writers/ folder or a skills/ folder
    dest = _save_folder(src) if action == "voice_save" else root / name
    in_pack = content.owner(dest) == "pack"
    if action == "voice_save" and not rec.get("base_sha"):
        _bad("refused: saving over a voice needs base_sha (the text the page started from)")
    if action == "voice_save_as":       # a new skill needs its own name in the front matter
        text = re.sub(r"^(---\n(?:.*\n)*?)name:\s*\S+", lambda m: m.group(1) + f"name: {name}", text, count=1)
    if action == "voice_save" and text == voices[base]["text"]:
        _bad("nothing changed")
    out = {"voice": f"writers/{name}", "action": action, "commit": "", "pushed": False}
    with templates_lock():
        if git:
            _before_change()
        if action == "voice_save_as" and dest.exists():      # checked again under the lock
            _bad(f"refused: a voice named {name} already exists")
        if action == "voice_save" and rec["base_sha"] != tl.sha((dest / "SKILL.md").read_text()):
            _bad(f"{base} changed since the page loaded it: reload the page and merge with the newer text")
        old = (dest / "SKILL.md").read_text() if action == "voice_save" else None
        created = False
        try:
            if action == "voice_save_as":
                shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__"))
                created = True
            (dest / "SKILL.md").write_text(text if text.endswith("\n") else text + "\n")
            if in_pack:
                out["note"] = content.override_note(dest / "SKILL.md")
            if git and not in_pack:
                users = voices[base]["users"]
                msg = (f"Voice: writers/{name} ("
                       + (f"new, from {base}" if action == "voice_save_as" else f"edited; used by {', '.join(users) or 'no template'}")
                       + f"), requested by {rec.get('by') or 'unknown'} from {rec.get('store') or 'chat'}")
                out.update(_commit([dest], msg))
        except Exception as e:
            if created:                      # only what this call made; never another session's folder
                shutil.rmtree(dest, ignore_errors=True)
            elif old is not None:
                (dest / "SKILL.md").write_text(old)
            if git:
                _git("reset", "-q", "--", str(dest), check=False)
            _bad(f"failed, nothing saved: {e}")
    if action == "voice_save_as" and rec.get("use_in_template") and rec.get("template"):
        out["template_edit"] = apply_edit({"action": "save", "template": rec["template"],
                                           "base_version": tl.raw_template(rec["template"])["version"],
                                           "parts": {"voice": f"writers/{name}"}, "by": rec.get("by"),
                                           "store": rec.get("store"), "id": rec.get("id")}, git=git, rebuild=rebuild)
    elif rebuild:
        out["rebuilt"] = rebuild_canvases()
    return out


def apply_image_style_edit(rec: dict, git: bool = True, rebuild: bool = True) -> dict:
    """An image style edited on a page: `image_style_save` rewrites _shared/image-styles/<style>.yaml (every template
    that uses it draws new images with it; documents keep the copy in their snapshot), `image_style_save_as` writes a
    new style and can make it the record's template's style (a template edit). The style is checked against the
    schema (layouts, sizes, #rrggbb colors), so a page can only choose among the generators Writer has."""
    if not isinstance(rec, dict):
        _bad("refused: the record must be a mapping")
    errs = _check_doc(rec)
    action, base, data = rec.get("action"), rec.get("style"), rec.get("data")
    styles = tl.list_image_styles()
    if base not in styles:
        errs.append(f"style must be one of {', '.join(styles)}")
    name = base if action == "image_style_save" else str(rec.get("name") or "")
    if action == "image_style_save_as":
        if not tl._NAME.match(name):
            errs.append(f"new style name {name!r}: lowercase letters, digits and dashes")
        elif name in styles:
            errs.append(f"an image style named {name} already exists")
    elif action != "image_style_save":
        errs.append("action must be image_style_save or image_style_save_as")
    if not isinstance(data, dict):
        errs.append("data must be the style's settings")
    if errs:
        _bad("refused: " + "; ".join(errs))
    data = {**data, "name": name}
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    try:
        tl.load_image_style(name, text)
    except tl.TemplateError as e:
        _bad(f"refused: {e}")
    f = _save_target("templates", tl.image_style_path(name)) if action == "image_style_save" else \
        content.find("templates", tl.image_style_path(name))
    in_pack = content.owner(f) == "pack"
    if action == "image_style_save" and not rec.get("base_sha"):
        _bad("refused: saving over an image style needs base_sha (the settings the page started from)")
    out = {"style": name, "action": action, "commit": "", "pushed": False}
    with templates_lock():
        if git:
            _before_change()
        if action == "image_style_save_as" and (f.exists() or name in tl.list_image_styles()):   # again, locked
            _bad(f"refused: an image style named {name} already exists")
        if action == "image_style_save" and rec["base_sha"] != tl.sha(f.read_text()):
            _bad(f"{name} changed since the page loaded it: reload the page and merge with the newer text")
        old = f.read_text() if f.exists() else None
        f.parent.mkdir(parents=True, exist_ok=True)      # a new style in a folder with no image-styles/ yet
        f.write_text(text)
        if in_pack:
            out["note"] = content.override_note(f)
        try:
            if git and not in_pack:
                users = tl.image_style_choices().get(name, {}).get("users", [])
                out.update(_commit([f], f"Image style: {name} ("
                                   + (f"new, from {base}" if action == "image_style_save_as" else f"edited; used by {', '.join(users) or 'no template'}")
                                   + f"), requested by {rec.get('by') or 'unknown'} from {rec.get('store') or 'chat'}"))
        except Exception as e:
            if old is None:
                f.unlink(missing_ok=True)
            else:
                f.write_text(old)
            if git:
                _git("reset", "-q", "--", str(f), check=False)
            _bad(f"failed, nothing saved: {e}")
    if action == "image_style_save_as" and rec.get("use_in_template") and rec.get("template"):
        t = tl.resolve(rec["template"])
        img = next((st for st in t.get("steps") or [] if (st.get("params") or {}).get("image_style") is not None), None)
        if img is not None:
            out["template_edit"] = apply_edit({"action": "save", "template": rec["template"],
                                               "base_version": tl.raw_template(rec["template"])["version"],
                                               "parts": {"step_params": {img["id"]: {**img["params"], "image_style": name}}},
                                               "by": rec.get("by"), "store": rec.get("store"), "id": rec.get("id")},
                                              git=git, rebuild=rebuild)
    elif rebuild:
        out["rebuilt"] = rebuild_canvases()
    return out


def cmd_apply_edit(args) -> int:
    rec = json.loads(Path(args.record).read_text()) if args.record.endswith(".json") else \
        yaml.safe_load(Path(args.record).read_text())
    if isinstance(rec, dict):
        rec["store"] = args.store or "chat"     # the page a record came from is what the session says, never the record
    if args.id:
        rec["id"] = args.id
    if isinstance(rec, dict) and str(rec.get("action", "")).startswith("reviewer_"):
        out = apply_reviewer_edit(rec, git=not args.no_git, rebuild=not args.no_rebuild)
    elif isinstance(rec, dict) and str(rec.get("action", "")).startswith("image_style_"):
        out = apply_image_style_edit(rec, git=not args.no_git, rebuild=not args.no_rebuild)
    elif isinstance(rec, dict) and str(rec.get("action", "")).startswith("voice_"):
        out = apply_voice_edit(rec, git=not args.no_git, rebuild=not args.no_rebuild)
    else:
        out = apply_edit(rec, git=not args.no_git, rebuild=not args.no_rebuild)
    print(json.dumps(out, indent=1))
    jsonout.put(**out)
    if out.get("commit") and out.get("push_error"):      # sync auto, and the push did not happen
        print("warning: the commit was not pushed; say so on the page", file=sys.stderr)
        return STOPPED
    if out.get("commit") and not out.get("pushed"):     # sync manual: committed here, pushed by the user
        print("committed; git.sync is manual, so it was not pushed", file=sys.stderr)
    return OK


# -- canvases rebuild -----------------------------------------------------------------------------------------------

def rebuild_canvases(template: str | None = None, docs: list[str] | None = None) -> list[str]:
    """Rebuild writing/<doc>/flow/ for each document on the template (or the given docs), one at a time, then the
    Library. Republishing them is Claude's job (Artifact publish, the workspace's canvas procedure)."""
    from dockitchen import flow_canvas
    names = docs if docs is not None else (docs_on(template) if template else _docs())
    for doc in names:
        try:
            flow_canvas.build_canvas(doc)
        except Exception as e:  # noqa: BLE001
            print(f"warning: canvas for {doc} not rebuilt: {e}", file=sys.stderr)
    try:
        from dockitchen import library
        if Path(docs_root()).resolve() == library.DOCS.resolve():
            library.build()
    except Exception as e:  # noqa: BLE001
        print(f"warning: Library not updated: {e}", file=sys.stderr)
    return names


def cmd_canvases(args) -> int:
    names = rebuild_canvases(args.template, args.docs or None)
    jsonout.put(docs=names)
    print(f"rebuilt {len(names)} canvases: {', '.join(names)}")
    print("next: republish each canvas (writing/<doc>/flow/index.html with its files.json) and the Library")
    return OK


# -- repick ---------------------------------------------------------------------------------------------------------

def cmd_repick(args) -> int:
    from dockitchen.engine.cli import _LazyBackend, _refresh, _step
    from dockitchen.engine.steps import save_step
    doc, review = args.doc, args.step
    st = _step(doc, review)
    if st.action != "review":
        _bad(f"{review} is a {st.action} step, not a review")
    apply_steps = [s for s in list_steps(doc) if s.action == "apply-review" and s.from_review == review
                   and s.extra.get("meta_review") == review]
    if not args.yes:
        from dockitchen import meta_review
        s = meta_review.settings(doc)
        print(f"repick {review}: 1 model call ({s['model']}, {s['persona']}"
              + (f", priorities {s['priorities']}" if s.get("priorities") else "") + ")")
        if apply_steps:
            print(f"then rewrites the body of {apply_steps[0].id}, which makes it and the steps after it stale")
        print("nothing run; rerun with --yes to run it")
        return OK
    from dockitchen import meta_review
    picks, decision = meta_review.pick(doc, review, backend=_LazyBackend().ensure())
    print(f"meta-reviewer picked {len(picks)} points: {decision}")
    meta_review.print_held(doc, review)
    if apply_steps:
        a = apply_steps[0]
        a.body = ("Points the meta-reviewer picked from " + review + " (writing/" + doc + "/meta/" + review +
                  ".md):\n\n" + "\n".join(picks))
        save_step(a)
        steps, calls = _replay_cost(doc)
        _refresh(doc)
        print(f"rewrote {a.id}; replay of the stale steps costs {calls} model calls "
              f"(`replay {doc} {a.id} --stale-only --yes`)")
    return OK


# -- check-shape ----------------------------------------------------------------------------------------------------

def shape_for_doc(doc: str) -> tuple[list[str], list[str]]:
    snap = tl.read_snapshot(doc)
    if snap is None:
        from dockitchen import doc_kind
        k = doc_kind.for_doc(doc)      # no template yet: the starter template its seed looks like (a legacy_kinds row)
        if not k["publish_target"]:
            _bad(f"{doc} has no template and the workspace's legacy_kinds has no row for it; "
                 f"add one to the workspace file, or adopt a template with `template backfill`.")
        t = tl.load(k["publish_target"])
        return tl.required_shape(t), list((t.get("shape") or {}).get("checks") or [])
    return tl.required_shape(snap.template, snap.destinations), list((snap.template.get("shape") or {}).get("checks") or [])


def cmd_check_shape(args) -> int:
    from dockitchen.engine import store
    from dockitchen.engine.steps import get_current
    doc = args.doc
    step = args.step or get_current(doc)
    d = store.latest_document(doc, step)
    if d is None:
        _bad(f"{step} has no document yet")
    required, checks = shape_for_doc(doc)
    probs = tl.shape_problems(d.render(markers=False), required, checks)
    from dockitchen.engine.slots import heading_warnings, open_slots
    warns = heading_warnings(d) + [f"open slot {s['id']}: {s['text']} (publishing refuses it)" for s in open_slots(d)]
    jsonout.put(doc=doc, step=step, problems=list(probs), heading_warnings=heading_warnings(d),
                open_slots=open_slots(d))
    for w in warns:
        print(f"WARN {w}")
    if not probs:
        print(f"{doc} {step}: shape ok ({', '.join(required)})")
        return OK
    for p in probs:
        print(f"SHAPE {p}")
    from dockitchen.workspace import procedure
    geo = procedure("geo")
    print(f"next: the GEO step ({geo}): dockitchen add {doc} revise --scope document --body-file {geo}" if geo else
          f"next: the GEO step: dockitchen add {doc} revise --scope document --body-file <the GEO step's instruction>")
    return STOPPED


# -- Stage 2: diff, upgrade, rule add, again ------------------------------------------------------------------------

def cmd_diff(args) -> int:
    import difflib
    snap = tl.read_snapshot(args.doc)
    if snap is None:
        _bad(f"{args.doc} has no template (Attach template first: template adopt)")
    vs = tl.snapshot_vs_today(snap)
    if vs.get("error"):
        _bad(vs["error"])
    print(f"{args.doc}: {snap.name} v{snap.version} (snapshot) vs v{vs['latest_version']} (today)")
    jsonout.put(doc=args.doc, template=snap.name, version=snap.version, latest_version=vs["latest_version"],
                changed=list(vs["changed"]))
    if not vs["changed"]:
        print("no differences")
        return OK
    today = tl.load(snap.name)
    for part in vs["changed"]:
        if "/" in part:
            a = snap.files.get(part, "")
            try:
                b = tl.read_part(part)
            except tl.TemplateError:
                b = ""
            sys.stdout.write("".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True),
                                                          f"snapshot/{part}", f"today/{part}")))
        elif part == "destinations":
            print(f"--- destinations\n{yaml.safe_dump(snap.destinations)}+++\n"
                  f"{yaml.safe_dump(tl.resolve_destinations(today))}")
        else:
            print(f"--- {part}: {json.dumps(snap.template.get(part))}\n+++ {part}: {json.dumps(today.get(part))}")
    return OK


def _unversioned(seed: str) -> str:
    """The seed with each template part marker's `@<version>` removed, to tell a real brief change from a new label."""
    return re.sub(r"(<!-- template:[a-z0-9:-]+)@\d+( part:)", r"\1\2", seed)


def cmd_upgrade(args) -> int:
    """Move a document to the template today. A legacy (backfilled) document stops being legacy: the next document
    draft gets the template's shape and the seed's template parts are refreshed; the replay cost is shown first.
    Stops before publishing (decision 3)."""
    from dockitchen.engine.cli import _refresh
    doc = args.doc
    snap = tl.read_snapshot(doc)
    if snap is None:
        _bad(f"{doc} has no template (template adopt first)")
    t = tl.load(snap.name)
    p = doc_paths(doc)
    seed = p.seed.read_text() if p.seed.exists() else ""
    marked = bool(re.search(r"<!-- template:[a-z0-9:-]+@\d+ part:", seed))
    inputs_f = p.recipe / "inputs.yaml"
    new_seed = None
    if marked and inputs_f.exists():
        new_seed = tl.assemble_seed(t, yaml.safe_load(inputs_f.read_text()) or {})
        if _unversioned(new_seed) == _unversioned(seed):
            new_seed = seed      # only the markers' version would change: the brief is the same, so nothing goes stale
    if not args.yes:
        print(f"upgrade {doc}: {snap.name} v{snap.version} -> v{t['version']}" + (" (and out of legacy)" if snap.legacy else ""))
        if new_seed is not None and new_seed != seed:
            print("the seed's template parts are rebuilt from the template today, so every draft goes stale")
        elif snap.legacy:
            print("the seed is left alone (it has no template part markers); new document drafts get the template's shape")
        print("nothing changed; rerun with --yes, then `replay <doc> seed --stale-only` shows the replay cost")
        jsonout.put(doc=doc, template=t["name"], version=t["version"], upgraded=False)
        return OK
    before = set(_replay_cost(doc)[0])
    tl.write_snapshot(doc, t, legacy=False,
                      adopted_after=(SEED if new_seed is not None else _last_step(doc)) if snap.legacy else
                      str(snap.source.get("adopted_after") or SEED), mode="upgrade")
    if new_seed is not None and new_seed != seed:
        p.seed.write_text(new_seed)
    lockfile.write(doc)
    steps, calls = _replay_cost(doc)
    _refresh(doc)
    print(f"{doc}: now on {t['name']} v{t['version']}")
    jsonout.put(doc=doc, template=t["name"], version=t["version"], upgraded=True)
    newly = [s for s in steps if s not in before]
    print(f"stale now: {', '.join(newly) or 'nothing new'}; replay costs {calls} model calls "
          f"(`replay {doc} seed --stale-only --yes`); publishing stays a separate request")
    return OK


def _read_rule(args) -> str:
    """The rule: the positional text, or (--rule-file) the file's text with its trailing newlines dropped."""
    if (args.rule is None) == (args.rule_file is None):
        _bad("give the rule as text or as --rule-file FILE, not both and not neither")
    if args.rule is not None:
        return args.rule
    try:
        text = Path(args.rule_file).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, UnicodeDecodeError) as e:
        _bad(f"--rule-file {args.rule_file}: cannot read it: {e}")
    if not text.strip():
        _bad(f"--rule-file {args.rule_file} is empty")
    return text


def cmd_rule_add(args) -> int:
    rule = _read_rule(args)
    rec = {"action": "save", "template": args.name, "base_version": tl.raw_template(args.name)["version"],
           "by": args.by or "chat", "store": "chat",
           "parts": {"rules": list(tl.resolve(args.name).get("rules") or []) + [rule]}}
    out = apply_edit(rec, git=not args.no_git, rebuild=not args.no_rebuild)
    print(json.dumps(out, indent=1))
    jsonout.put(**out)
    return OK


def cmd_again(args) -> int:
    """A new document on the same template as <doc>, its inputs copied from <doc> and overridden by --input."""
    from dockitchen.engine import cli
    src = tl.read_snapshot(args.doc)
    if src is None:
        _bad(f"{args.doc} has no template; `again` needs one (template adopt first)")
    f = doc_paths(args.doc).recipe / "inputs.yaml"
    given = (yaml.safe_load(f.read_text()) or {}) if f.exists() else {}
    from dockitchen.engine.save_template import read_inputs_file
    new = read_inputs_file(args.inputs_file) if args.inputs_file else {}      # same meaning as repeated --input
    for pair in args.input or []:
        k, _, v = pair.partition("=")
        new[k.strip()] = v
    given.update(new)
    for k in ("title", "question"):     # a new document needs its own title
        if k in given and k not in new:
            given.pop(k)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.new_doc) or args.new_doc in tl.RESERVED:
        _bad(f"document name {args.new_doc!r}: use lowercase letters, digits and dashes")
    if doc_paths(args.new_doc).root.exists():
        _bad(f"{doc_paths(args.new_doc).root} already exists")
    tmp = doc_paths(args.new_doc).root.parent / f".again-{args.new_doc}.yaml"
    tmp.write_text(yaml.safe_dump(given, sort_keys=False, allow_unicode=True))
    try:
        ns = type("A", (), {"doc": args.new_doc, "template": src.name, "input": [], "inputs_file": str(tmp)})()
        return cli.cmd_new(ns)
    finally:
        tmp.unlink(missing_ok=True)


# -- parser ---------------------------------------------------------------------------------------------------------

def add_parsers(sub) -> None:
    p = sub.add_parser("template", help="templates: list, show, adopt, backfill, apply-edit, repick, diff, upgrade, rule")
    ts = p.add_subparsers(dest="tcmd", required=True)
    q = ts.add_parser("list"); q.add_argument("--json", action="store_true"); q.set_defaults(fn=cmd_list)
    q = ts.add_parser("show"); q.add_argument("name"); q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_show)
    q = ts.add_parser("adopt"); q.add_argument("doc"); q.add_argument("name")
    q.add_argument("--switch", action="store_true", help="replace the document's template")
    q.add_argument("--plan", action="store_true",
                   help="show the steps it would make stale and the replay cost; change nothing")
    q.set_defaults(fn=cmd_adopt)
    q = ts.add_parser("backfill"); g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan", action="store_true"); g.add_argument("--apply", action="store_true")
    q.add_argument("--csv"); q.add_argument("--no-refresh", action="store_true")
    q.set_defaults(fn=cmd_backfill)
    q = ts.add_parser("apply-edit"); q.add_argument("--record", required=True, help="the templateedits record (JSON/YAML)")
    q.add_argument("--store"); q.add_argument("--id"); q.add_argument("--no-git", action="store_true")
    q.add_argument("--no-rebuild", action="store_true"); q.set_defaults(fn=cmd_apply_edit)
    q = ts.add_parser("repick"); q.add_argument("doc"); q.add_argument("step"); q.add_argument("--yes", action="store_true")
    q.set_defaults(fn=cmd_repick)
    q = ts.add_parser("diff"); q.add_argument("doc"); q.set_defaults(fn=cmd_diff)
    q = ts.add_parser("upgrade"); q.add_argument("doc"); q.add_argument("--yes", action="store_true")
    q.set_defaults(fn=cmd_upgrade)
    q = ts.add_parser("rule"); q.add_argument("op", choices=["add"]); q.add_argument("name"); q.add_argument("rule", nargs="?")
    q.add_argument("--rule-file", metavar="FILE", help="read the rule's text from FILE instead of the command line")
    q.add_argument("--by"); q.add_argument("--no-git", action="store_true"); q.add_argument("--no-rebuild", action="store_true")
    q.set_defaults(fn=cmd_rule_add)

    p = sub.add_parser("check-shape", help="the required sections a document lacks")
    p.add_argument("doc"); p.add_argument("step", nargs="?"); p.set_defaults(fn=cmd_check_shape)
    p = sub.add_parser("canvases", help="rebuild flow canvases")
    p.add_argument("op", choices=["rebuild"]); p.add_argument("--template"); p.add_argument("--doc", action="append", dest="docs")
    p.set_defaults(fn=cmd_canvases)
    p = sub.add_parser("again", help="a new document on the same template as <doc>")
    p.add_argument("doc"); p.add_argument("new_doc"); p.add_argument("--input", action="append", metavar="KEY=VALUE")
    p.add_argument("--inputs-file", metavar="F", help="a YAML map KEY -> TEXT, the same as repeated --input")
    p.set_defaults(fn=cmd_again)
