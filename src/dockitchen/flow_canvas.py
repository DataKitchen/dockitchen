#!/usr/bin/env python3
"""Build a zoomable flow canvas of one Writer document (2026-12-01).

Shows, from the saved runs, what went into every model call and what came out: the brief and the persona, the
prompt, the draft, each reviewer's prompt and review, your picks, and the next step. Earlier runs stay as tabs.
Steps made from an earlier brief (the seed changed since their run) and steps added but not run yet appear as dashed boxes.

    dockitchen canvas <doc>
    -> writing/<doc>/flow/index.html and writing/<doc>/flow/data.json (publish index.html with data.json in `files`)

The engine calls build_canvas() after every command that writes current.md, so the files stay current.
Reads only: writing/<doc>/recipe/, writing/<doc>/build/, writing/personas/. Writes only writing/<doc>/flow/.
"""
import copy
import difflib
import json
import re
import sys
from pathlib import Path

from dockitchen.engine import memo

HERE = Path(__file__).resolve().parent     # the package: flow_canvas.html
from dockitchen.engine import edits, ids, store  # noqa: E402
from dockitchen.engine.config import doc_paths, docs_root, state_file_for  # noqa: E402
from dockitchen.engine.content import find  # noqa: E402
from dockitchen.engine.personas import writer_skill  # noqa: E402
from dockitchen.engine.pyexec import actions_root  # noqa: E402
from dockitchen.workspace import settings as workspace_settings  # noqa: E402


def __getattr__(name):
    if name == "REPO":      # the workspace root, read when asked (importing this module needs no workspace)
        return workspace_settings().root
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

COL, GAP = 380, 150           # card width and gap between columns (world px)
LANE_GAP = 220                # space between two version lanes (world px): room for the lane title and Pick
MARK = re.compile(r"^\s*<!--.*-->\s*$")


def sha(p: Path) -> str:
    """The seed's hash as the runner records it (`inputs.yaml`): of its text, so a brief saved with Windows line
    endings matches the run that read it."""
    return store.sha(p.read_text(encoding="utf-8"))


def front(text: str):
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    return (memo.safe_load(m.group(1)) or {}, m.group(2).strip()) if m else ({}, text.strip())


def runs_of(step_dir: Path):
    """A step's run folders, oldest first (`001` and `3-ana-261211142233` alike: engine/ids.py run_order_key)."""
    return sorted((p for p in step_dir.glob("runs/*") if p.is_dir()), key=ids.run_order_key)


def read(p: Path) -> str:
    return p.read_text() if p and p.exists() else ""


def split_prompt(text: str):
    s = re.search(r"^# System prompt\n(.*?)(?=^# User prompt\n)", text, re.S | re.M)
    u = re.search(r"^# User prompt\n(.*)", text, re.S | re.M)
    return (s.group(1).strip() if s else ""), (u.group(1).strip() if u else text.strip())


def split_reviewers(text: str):
    parts = re.split(r"^# Reviewer: ([\w-]+)\n", text, flags=re.M)
    return {parts[i]: split_prompt(parts[i + 1]) for i in range(1, len(parts) - 1, 2)}


def call_table(text: str) -> str:
    """call.md as a readable key/value list, without the command line (it repeats the prompt) or temp paths."""
    _, body = front(text)
    rows = []
    for l in body.splitlines():
        l = l.strip()
        if not l or l.startswith("command:") or l.startswith("#"): continue
        l = re.sub(r"/(var|private)/folders/\S+|/tmp/\S+", "(temp file)", l)
        rows.append(f"- {l}")
    return "\n".join(rows)


def model_name(m: str) -> str:
    return {"claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-opus-5-5": "Claude Opus 5.5",
            "claude-haiku-5-5": "Claude Haiku 5.5", "claude-fable-5-2": "Claude Fable 5.2"}.get(m, m)


def strip_markers(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not MARK.match(l))


def change_diff(old: str, new: str, old_label: str, new_label: str) -> str:
    """A readable diff of two versions of the post: changed lines only, markers dropped, no file header."""
    a, b = strip_markers(old).splitlines(), strip_markers(new).splitlines()
    out = [f"Changes from {old_label} to {new_label}. Green lines were added, struck lines removed.", ""]
    for l in difflib.unified_diff(a, b, lineterm="", n=1):
        if l.startswith(("---", "+++")): continue
        if l.startswith("@@"): out.append("…"); continue
        if l.startswith(("+", "-")) and l[1:].strip(): out.append(l)
        elif l.startswith(" ") and l.strip(): out.append(" " + l[1:])
    return "\n".join(out) if len(out) > 2 else f"No changes from {old_label} to {new_label}."


ACT = {"draft": "Draft", "review": "Review", "revise": "Revise", "rewrite": "Rewrite", "apply-review": "Apply review points",
       "edit": "Hand edit", "revert": "Revert", "python": "Python step", "publish": "Publish",
       "human-review": "Human review"}
NO_MODEL = ("python", "edit", "revert")


def review_fixer(st: dict) -> str | None:
    """The person who made this hand edit while reviewing (0.7.1: an edit step marked `review_fix`, the review
    panel's Fix a typo), by name from its `by:`; None for any other step. The asker sees it on the canvas."""
    if st.get("action") != "edit" or not st.get("review_fix"):
        return None
    by = str(st.get("by") or "")
    asked = re.search(r"\(for ([^<()]+?) <", by)
    return (asked.group(1) if asked else by.split(" (for ")[0]).strip() or "the reviewer"


def act_label(st: dict) -> str:
    """The step's kind in words: ACT's, or "Typo fix by <name> (review)" for a reviewer's fix (0.7.1)."""
    fixer = review_fixer(st)
    act = st.get("action")
    return f"Typo fix by {fixer} (review)" if fixer else ACT.get(act, act)


def revert_text(st: dict, step_no) -> str:
    """A revert step's box: what it took back, in words (0.6.1)."""
    from dockitchen.engine.revert import ops_of
    ops = ops_of(st.get("body") or "")
    word = {"replace": "put back as it was", "remove": "taken out", "insert": "put back", "move": "moved back"}
    lines = [f"Takes back changes of {step_no(str(st.get('reverts') or '?')).lower()}. No model call.", ""]
    lines += [f"- {o.get('target') or o.get('key')}: {word.get(o.get('op'), o.get('op'))}" for o in ops]
    if st.get("settles"):
        lines += ["", "Settled (they stay out): " + ", ".join(str(x.get("point")) for x in st["settles"] if isinstance(x, dict))]
    if st.get("unsettles"):
        lines += ["", "Back in: " + ", ".join(str(x.get("point")) for x in st["unsettles"] if isinstance(x, dict))]
    if st.get("declines"):
        lines += ["", f"Declined {len(st['declines'])} comment{'s' if len(st['declines']) != 1 else ''}."]
    return "\n".join(lines)


def step_tab(docname: str, st: dict, before: str, step_no, main: str | None) -> dict | None:
    """The "Changes in this step" tab's data (0.6.1): the step's paragraph diff with causes (changes.step_changes),
    the draft it changed, and whether it can be reverted (it is main's head). `attribution` (0.6.2): the paid
    matching's state, {state: off | matching | failed | done, error?}, or None for a step that gets none."""
    from dockitchen import changes
    try:
        ch = changes.step_changes(docname, st["id"])
    except Exception:  # noqa: BLE001 - a canvas still builds; the tab is left out
        return None
    if ch is None or ch["first"]:
        return None
    labels = {}
    for e in ch["entries"]:
        for c in e.get("causes") or []:
            if c.get("kind") == "revert" and c.get("step"):
                labels[c["step"]] = step_no(c["step"])
    return {"step": st["id"], "label": step_no(st["id"]), "before": before, "after": ch["after"],
            "action": ch["action"], "head": bool(main) and st["id"] == main, "entries": ch["entries"],
            "points": ch["points"], "comments": ch["comments"], "words": ch["words"], "labels": labels,
            "attribution": ch.get("attribution")}


def _step_no(sid: str, labels: dict | None = None) -> str:
    """A step's display name: 'Step <label>' with the document's labels (engine/ids.py labels: 1, 2, 3 in creation
    order); without them s003 -> 'Step 3'. The ids stay in the data."""
    if labels and sid in labels:
        return f"Step {labels[sid]}"
    k = ids.order_key(sid)
    return f"Step {k[1]}" if k[0] == 0 else sid


step_no = _step_no

# a meta-review's point reference: `<reviewer label> <point number>`; a label may hold hyphens (a reviewer with no
# short label shows its file name, e.g. `skeptical-data-engineer 3`)
POINT_REF = re.compile(r"([a-z-]+) (\d+)")


def attempt(run_name: str) -> str:
    """run 002 or 2-ana-261211142233 -> 'attempt 2'."""
    return f"attempt {ids.run_number(run_name)}" if ids.is_run_id(run_name) else f"run {run_name}"


def words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", strip_markers(text)))


def _engine_of(name: str) -> str:
    from dockitchen.engine.personas import engine_of
    return engine_of(_reviewer_ref(name))


def _reviewer_ref(name: str) -> str:
    """A reviewer's name as a review's files give it (`seo.seo-editor` for a pack's) as a reviewer list names it
    (`seo:seo-editor`); any other name as it is."""
    from dockitchen.packs.names import NAME_RE, RESERVED
    pack, dot, rest = name.partition(".")
    if not (dot and rest and NAME_RE.match(pack) and pack not in RESERVED):
        return name
    if find("personas", f"reviewers/{name}.md").is_file():
        return name                     # a workspace reviewer whose name holds a dot
    return f"{pack}:{rest}"


def review_summary(text: str) -> str:
    pts = re.findall(r"^\s*\d+\.\s", text, re.M)
    hi = len(re.findall(r"^\s*\d+\.\s*\[high\]", text, re.M | re.I))
    return f"{len(pts)} points" + (f" · {hi} high" if hi else "")


def first_note(text: str) -> str:
    """The first real line of a writer's notes, as plain text (for the story timeline)."""
    for line in text.splitlines():
        t = re.sub(r"^[#>*\-\d.\s]+", "", line).strip()
        t = re.sub(r"\*\*|`", "", t)
        if len(t) > 25 and not re.match(r"(notes|change report|what changed|applied|links added)\b", t, re.I):
            return t[:170] + ("…" if len(t) > 170 else "")
    return ""


def story(steps, nodes, frames, labels: dict | None = None):
    """One plain-English row per step for the story timeline: what happened, the result, the word-count change."""
    by_id = {n["id"]: n for n in nodes}
    frame_of = {}
    for i, f in enumerate(frames):
        m = re.match(r"(Step \S+?)(?:\s|$)", f["title"])
        if m: frame_of[m.group(1)] = i
    rows, last_words = [], None
    for st in steps:
        sid, act = st["id"], st.get("action")
        no = _step_no(sid, labels)
        label = f"{no} · {act_label(st)}"
        if act == "human-review":       # a person's answer to a review request (0.7): no text of its own
            box = by_id.get(f"{sid}-review")
            if box is not None:
                rows.append({"step": sid, "label": label, "text": box["summary"], "delta": None,
                             "frame": frame_of.get(no), "kind": "human"})
            continue
        out = by_id.get(f"{sid}-out")
        if f"{sid}-pick" in by_id or any(k.startswith(f"{sid}-") and k.endswith("-out") and by_id[k]["kind"] == "review" for k in by_id):
            revs = [n for n in nodes if n["id"].startswith(f"{sid}-") and n["kind"] == "review"]
            if not revs:
                continue
            total = sum(int(re.match(r"(\d+)", n.get("summary") or "0").group(1) or 0) for n in revs)
            high = sum(int((re.search(r"(\d+) high", n.get("summary") or "") or [0, 0])[1]) for n in revs)
            meta = by_id.get(f"{sid}-pick")
            line = f"{len(revs)} reviewers, {total} points ({high} high)."
            if meta and meta.get("points"):
                changes = len({p["apply"] for p in meta["points"] if p["picked"]})
                line += f" The meta-reviewer made {changes} changes covering {sum(p['picked'] for p in meta['points'])} points and skipped {sum(not p['picked'] for p in meta['points'])}."
            rows.append({"step": sid, "label": label, "text": line, "delta": None, "frame": frame_of.get(no), "kind": "review"})
            continue
        if out is None:
            continue
        w = int(re.sub(r"\D", "", (out.get("summary") or "0").split("words")[0]) or 0)
        delta = None if last_words is None else w - last_words
        last_words = w
        notes = next((t["text"] for t in out["tabs"] if t["label"] == "Writer's notes"), "")
        call = by_id.get(f"{sid}-call")
        if act == "python":
            text = (call or {}).get("title", "Code step").replace(" runs", "") + " ran: " + (st.get("body") or "")[:140]
        else:
            text = first_note(notes) or (st.get("body") or "")[:150]
            if (st.get("meta_review") or (st.get("extra") or {}).get("meta_review")):
                text = "Applied the meta-reviewer's picks. " + text
            elif act == "apply-review" and isinstance(st.get("picks"), list):     # a person's own list (D1c)
                who = str(st.get("by") or "").split(" (for ", 1)[0]
                whose = f"{who}'s" if who else "your"
                text = f"Applied {whose} picks: {', '.join(map(str, st['picks']))}. " + text
        if act == "draft":
            text = f"Wrote {w:,} words from the brief. " + (first_note(notes) if notes else "")
        rows.append({"step": sid, "label": label, "text": text.strip(), "delta": delta, "words": w,
                     "frame": frame_of.get(no), "kind": "doc", "latest": bool(out.get("latest"))})
    return rows


def _all_steps(doc: Path) -> dict:
    def read_all() -> list:
        out = []
        for f in sorted((doc / "recipe" / "steps").glob("*.md")):
            meta, body = front(f.read_text())
            meta["body"] = body
            meta["file"] = f
            out.append(meta)
        return out
    # read once per build (engine/memo.py; save_step and delete_step drop it); each call gets its own copies
    steps = {}
    for meta in memo.remember(("steps", "canvas", str(doc)), read_all):
        meta = copy.deepcopy(meta)
        steps[meta["id"]] = meta
    return steps


def _chain(steps: dict, last) -> list:
    """The step ids from the first step down to `last`, following `after`."""
    path, s = [], last
    while s and s in steps and s not in path:
        path.append(s)
        s = steps[s].get("after")
    return list(reversed(path))


def steps_in_order(doc: Path):
    """Today's path: the steps from the first one down to `main`, the shared version (engine/heads.py): a canvas is
    the same on every machine, whoever built it and whatever they checked out. A document with heads also draws its
    lanes (lane_plan); one without heads uses only this path. `cfg` is the state file with `current` set to `main` and
    `heads` from heads.yaml."""
    from dockitchen.engine import heads
    steps = _all_steps(doc)
    cfg = {**(memo.safe_load(read(state_file_for(doc))) or {}),      # read only: nothing here is written back
           "current": heads.main(doc), "heads": heads.heads(doc) or None}
    path, s = [], cfg.get("current")
    while s and s in steps:
        path.append(s)
        s = steps[s].get("after")
    return [steps[s] for s in reversed(path)], cfg


def lane_plan(all_steps: dict, cfg: dict) -> list:
    """One lane per head (named version), in the state file's order: {name, head, chain, trunk}. `chain` is the head's steps
    from the first step down; `trunk` the steps every chain shares (before the branch). [] without heads."""
    hs = cfg.get("heads") or {}
    lanes = [{"name": str(k), "head": dict(h or {}), "chain": _chain(all_steps, str((h or {}).get("step") or ""))}
             for k, h in hs.items()]
    lanes = [ln for ln in lanes if ln["chain"]]
    for ln in lanes:    # a review run on the version's last draft (no apply yet: it waits for picks) belongs to the lane
        rv = [k for k, st in all_steps.items() if st.get("after") == ln["chain"][-1] and st.get("action") == "review"]
        if rv:
            ln["chain"].append(ids.latest(rv))
    if len(lanes) < 2:      # one version left (the other deleted): today's path, its Publish names the head
        return []
    trunk = []
    for same in zip(*[ln["chain"] for ln in lanes]):
        if len(set(same)) != 1:
            break
        trunk.append(same[0])
    for ln in lanes:
        ln["trunk"] = trunk
    return lanes


def _lane_published(doc: Path, name: str):
    """The newest website or Google Doc publish of version `name` (published.json entries with its head)."""
    try:
        recs = json.loads((doc / "published.json").read_text())
    except (OSError, ValueError):
        return None
    from dockitchen.unpublish import live
    mine = [(str(k).split("@", 1)[0], v) for k, v in live(recs).items() if isinstance(v, dict) and v.get("head") == name]
    if not mine:
        return None
    k, v = max(mine, key=lambda kv: str(kv[1].get("at", "")))
    return {"target": k, "at": v.get("at", "")}


def loop_groups(docname: str, drawn: set, lane_of: dict) -> list:
    """The loops (recipe/loops/<id>.yaml, kind loop) whose steps are on the canvas: their numbers and steps."""
    from dockitchen.engine.loops import _LABEL, parse_until
    from dockitchen.engine.steps import list_steps
    d = doc_paths(docname).recipe / "loops"
    if not d.is_dir():
        return []
    files = sorted(d.glob("*.yaml"))
    recs = [r for r in (memo.safe_load(f.read_text()) or {} for f in files) if r.get("kind") == "loop"]
    if not recs:
        return []
    by_loop = {}
    for st in list_steps(docname):
        if st.extra.get("loop"):
            by_loop.setdefault(str(st.extra["loop"]), []).append(st.id)
    out = []
    for r in recs:
        mine = ids.sort_ids(by_loop.get(str(r.get("id")), []))
        on = [i for i in mine if i in drawn]
        if not on:
            continue
        try:
            kind = parse_until(str(r.get("until") or "")).kind
        except ValueError:
            kind = None
        out.append({"id": r["id"], "start": r.get("start"), "until": r.get("until"), "kind": kind,
                    "label": _LABEL.get(kind, ""), "before": r.get("before"), "after": r.get("after"),
                    "rounds": len(r.get("rounds") or []), "stopped": r.get("stopped"), "best": r.get("best"),
                    "steps": mine, "lane": next((lane_of[i] for i in on if lane_of.get(i)), None),
                    "cut_at": r.get("cut_at"),
                    # the opened loop's rounds view: each round's steps, its measure and how much it changed
                    "detail": [{"round": x.get("round"), "review": x.get("review"), "apply": x.get("apply"),
                                "value": x.get("value"), "words": x.get("words_changed"),
                                "measure": x.get("measure")}
                               for x in (r.get("rounds") or [])],
                    "check": r.get("check")})
    return out


def picks_box(nodes: list, pick: str | None, lane_picks: list, lanes: list, current: str | None) -> str | None:
    """The box the canvas opens on while a review waits for the user's picks (writer-app plan 2.5, 2026-12-12: the
    status and the text panel agree): the meta-reviewer's box with the "Your picks" switches, or, before a meta-review,
    the round's first review box (its points carry the Apply buttons). With versions, the current version's pick."""
    if lane_picks:
        mine = {ln["name"] for ln in lanes if current in ln.get("steps", [])}
        pick = next((pk for name, _c, pk in lane_picks if name in mine), lane_picks[0][2])
    by_id = {n["id"]: n for n in nodes}
    box = by_id.get(pick or "")
    if box is None:
        return None
    if any(t.get("switches") for t in box.get("tabs") or []):
        return box["id"]
    sid = box["id"][: -len("-pick")]
    review = next((n for n in nodes if n["kind"] == "review" and n["id"].startswith(sid + "-") and n["id"].endswith("-out")
                   and n.get("run") == box.get("run")), None)
    return review["id"] if review else box["id"]


def build(docname: str):
    """The canvas's data (data.json). Reads only: one read-only scope, so each step file is read once (engine/memo.py).
    A pack persona is read from the document's snapshot first (packs.reading)."""
    from dockitchen import packs
    with memo.scope(), packs.reading(docname):
        return _build(docname)


def light(docname: str) -> dict:
    """What a document's state reads of its canvas (app/docstate.py), without the parts it never reads (the template
    viewer, the prune plans, the out-of-date check, the Publish ovals): {doc, title, labels, timeline, nodes,
    current}, each the same as build's."""
    from dockitchen import packs
    with memo.scope(), packs.reading(docname):
        return _build(docname, light=True)


def _build(docname: str, light: bool = False):
    doc = doc_paths(docname).root
    steps, cfg = steps_in_order(doc)
    labels = ids.labels(list(_all_steps(doc)))        # 1, 2, 3 in creation order (engine/ids.py): never renumber
    step_no = lambda sid: _step_no(sid, labels)     # noqa: E731
    nodes, edges, frames = [], [], []
    seed_now = doc / "recipe" / "seed.md"
    def rel(p):
        if not p: return None
        p = Path(p).resolve()
        for base in (docs_root, lambda: workspace_settings().root):    # the workspace is read only when needed
            if base() in p.parents: return p.relative_to(base()).as_posix()     # the same on Windows
        return str(p)

    def node(**k):
        k.setdefault("w", COL)
        nodes.append(k)
        return k["id"]

    def edge(a, b, label="", dashed=False):
        edges.append({"from": a, "to": b, "label": label, "dashed": dashed})

    x = lambda c: c * (COL + GAP)
    col, prev_out, prev_doc_text, writer_persona, stale_from, pick, unrun_from = 0, None, None, None, None, None, None

    after_step = {}      # step id -> (col, prev_out, prev_doc_text, pick) after it: where a lane starts
    # a light build leaves out the tab texts a state never reads: the call logs and the diffs
    log = (lambda p: "") if light else (lambda p: call_table(read(p)))      # noqa: E731
    diff = (lambda *a: "") if light else change_diff

    def one(st) -> bool:
        """Draw one step's boxes; False when the step has not run (the walk stops there)."""
        nonlocal col, prev_out, prev_doc_text, writer_persona, stale_from, pick, unrun_from
        sdir = doc / "build" / st["id"]
        run = store.latest_run(docname, st["id"])        # the committed run, never a stopped attempt
        if run is None:
            unrun_from = st
            return False
        earlier_runs = [r for r in runs_of(sdir) if r != run and ((r / "document.md").exists() or (r / "reviews").is_dir())]
        runs = earlier_runs + [run]
        inputs = memo.safe_load(read(run / "inputs.yaml")) or {}
        if stale_from is None and st.get("after") == "seed" and inputs.get("seed") and inputs["seed"] != sha(seed_now):
            stale_from = st
        stale = stale_from is not None
        act, model = st.get("action"), model_name(st.get("model") or cfg.get("default_model", ""))
        runtag = {"run": run.name, "runs": len(runs), "stale": stale}
        label = f"{step_no(st['id'])} · {act_label(st)}" + (" · made with the earlier brief" if stale else "")
        step_file = st["file"]

        if act == "human-review":       # a person's answer to a review request (0.7): a box in line, no new draft
            review_box(st, x(col), 300 + 30, runtag, label)
            col += 1
            return True

        if act == "review":
            revs = split_reviewers(read(run / "prompt.md"))
            names = list(revs) or [p.stem for p in sorted((run / "reviews").glob("*.md"))]
            h = len(names) * 300 - 60
            from dockitchen.engine import sapling as _sap
            from dockitchen.engine.personas import engine_of
            ai = _sap.score_of(run) if "sapling" in names else None
            n_model = sum(1 for nm in names if not engine_of(_reviewer_ref(nm)))
            sid = node(id=f"{st['id']}-step", kind="file", x=x(col), y=h / 2 - 110, h=220, title=f"{step_no(st['id'])}: Review",
                       sub=f"recipe/steps/{step_file.name}", summary=f"{len(names)} reviewers" + (f" · AI score {ai:.2f}" if ai is not None else ""), **runtag,
                       tabs=[{"label": "Instruction", "text": (st["body"] or "Review the whole post.") + "\n\nReviewers:\n" +
                              "\n".join(f"- {r}" for r in names), "edit": rel(step_file)}])
            if prev_out: edge(prev_out, sid, "post with id markers")
            for i, name in enumerate(names):
                sysp, userp = revs.get(name, ("", ""))
                y = i * 300
                persona_file = find("personas", f"reviewers/{name}.md")
                eng = engine_of(_reviewer_ref(name))
                cid = node(id=f"{st['id']}-{name}-call", kind="model", x=x(col + 1), y=y, h=230, **runtag,
                           title=name.replace("-", " ").capitalize(),
                           sub=(f"No model call · {eng} AI detector" if eng else f"Review call · {model}"),
                           summary=("The post's paragraphs, sent to Sapling" if eng else "Reviewer persona + the whole post"),
                           tabs=[{"label": "Reviewer persona", "text": sysp, "edit": rel(persona_file) if persona_file.exists() else None},
                                 {"label": "Prompt sent", "text": userp, "edit": None}])
                review_txt = read(run / "reviews" / f"{name}.md")
                tabs = [{"label": "Review points", "text": review_txt, "edit": "pick"}]
                for r in reversed(runs[:-1]):
                    t = read(r / "reviews" / f"{name}.md")
                    if t.strip(): tabs.append({"label": f"Earlier {attempt(r.name)}", "text": t, "edit": None})
                oid = node(id=f"{st['id']}-{name}-out", kind="review", x=x(col + 2), y=y, h=230, **runtag,
                           title=f"Review: {name.replace('-', ' ')}", sub=f"reviews/{name}.md",
                           summary=(review_summary(review_txt)          # starts with the point count (the story reads it)
                                    + (f" · AI score {ai:.2f}" if name == "sapling" and ai is not None else "")), tabs=tabs)
                edge(sid, cid)
                edge(cid, oid)
            frames.append({"title": f"{label}  ·  {n_model} model calls" + (f"  ·  AI score {ai:.2f}" if ai is not None else ""), "x": x(col) - 40, "y": -70,
                           "w": 3 * COL + 2 * GAP + 80, "h": h + 110, "dashed": stale})
            pick = node(id=f"{st['id']}-pick", kind="human", x=x(col + 3), y=h / 2 - 110, h=220, **runtag,
                        title="You pick the points", sub="Nothing changes until you choose", summary="Use Apply on any review point",
                        tabs=[{"label": "How it works", "edit": None, "text":
                               "Open a review box and press Apply next to each point you want. Add a comment if you want it done a certain way.\n\n"
                               "Then press Rebuild with changes. Claude puts the text of every picked point into one apply-review step, runs it, and the next draft appears to the right."}])
            meta_md = doc / "meta" / f"{st['id']}.md"
            if meta_md.exists():   # the meta-reviewer picked the points (runs after every review round)
                decision = read(meta_md)
                picked = [l for l in read(doc / "meta" / f"{st['id']}.apply.txt").splitlines() if l.strip()]
                waiting = [l for l in read(doc / "meta" / f"{st['id']}.held.txt").splitlines() if l.strip()]
                from dockitchen.engine.reviews import web_reviewers
                web = web_reviewers(run)      # their points are never applied on their own: a person switches them on
                from dockitchen.library import reviewer_label
                short = {name: reviewer_label(name) for name in names}
                refs = POINT_REF.findall(" ".join(re.findall(r"^\s*\d+\.\s*\[([^\]]+)\]", "\n".join(picked), re.M)))
                for name in names:   # tell each review box which of its points the meta-reviewer picked
                    box = next(nn for nn in nodes if nn["id"] == f"{st['id']}-{name}-out")
                    box["tabs"][0]["picked"] = sorted({int(nb) for lab, nb in refs if lab == short.get(name, name)})
                    box["reviewer_key"] = short.get(name, name)     # review points share the meta box's switches
                    if name in web:
                        box["tabs"][0]["needs_person"] = True
                # Every point of the round as a switch list (2026-12-01): picked ones start on, the rest off with
                # the meta-reviewer's reason. The user's flips are saved on the page and applied by Rebuild.
                reasons = {}
                if "## Rejected" in decision:
                    for line in decision.split("## Rejected", 1)[1].splitlines():
                        m = re.match(r"\s*[-*]\s*(.+?):\s*(.+)", line)
                        if m:
                            for lab, nb in POINT_REF.findall(m.group(1)):
                                reasons[(lab, int(nb))] = m.group(2).strip()
                apply_text, held_refs = {}, set()
                for line in waiting:
                    m = re.match(r"\s*\d+\.\s*\[([^\]]+)\]", line)
                    held_refs |= {(lab, int(nb)) for lab, nb in POINT_REF.findall(m.group(1))} if m else set()
                for line in picked:
                    m = re.match(r"\s*\d+\.\s*\[([^\]]+)\]\s*(.*)", line)
                    if m:
                        for lab, nb in POINT_REF.findall(m.group(1)):
                            apply_text[(lab, int(nb))] = m.group(2).strip()
                points = []
                for name in names:
                    lab = short.get(name, name)
                    txt = read(run / "reviews" / f"{name}.md")
                    for m in re.finditer(r"^\s*(\d+)\.\s*(.*?)(?=^\s*\d+\.\s|\Z)", txt, re.M | re.S):
                        num, body = int(m.group(1)), " ".join(m.group(2).split())
                        sev = re.match(r"\[(high|medium|low)\]\s*", body, re.I)
                        points.append({"key": f"{lab}:{num}", "reviewer": lab, "num": num,
                                       "sev": sev.group(1).lower() if sev else "", "text": body[sev.end():] if sev else body,
                                       "picked": (lab, num) in apply_text, "apply": apply_text.get((lab, num), ""),
                                       "reason": reasons.get((lab, num), ""),
                                       **({"needs_person": True, "held": (lab, num) in held_refs} if name in web else {})})
                n = nodes[-1]
                n["points"] = points
                # this review's apply step on the drawn path: the meta-reviewer's, or a person's own list (D1c,
                # 2026-12-22: Rebuild reruns it from the review with exactly their list, kept on the step as `picks`)
                applies = [x for x in walked if x.get("action") == "apply-review" and x.get("after") == st["id"]
                           and (x.get("from_review") == st["id"] or x.get("meta_review") == st["id"]
                                or (x.get("extra") or {}).get("meta_review") == st["id"])]
                n["apply_step"] = applies[-1]["id"] if applies else None
                from dockitchen.engine.revert import settled as _settled
                gone = {pt for rv, pt in _settled(walked) if rv == st["id"]}     # 0.6.1: a revert took them back
                for p in points:
                    if f"{p['reviewer']} {p['num']}".lower() in gone:
                        p["settled"] = True
                mine = applies[-1].get("picks") if applies else None
                if isinstance(mine, list):      # the person's list: each point says whether it is in the current version
                    chosen = {str(c).lower() for c in mine}
                    for p in points:
                        p["applied"] = f"{p['reviewer']} {p['num']}".lower() in chosen
                n.update(kind="model", title="Meta-reviewer picks the points", sub="Claude Opus 5.5 · 1 model call",
                         summary=f"{sum(p['picked'] for p in points)} of {len(points)} points picked, in {len(picked)} changes",
                         tabs=[{"label": "Your picks", "text": "", "edit": None, "switches": True},
                               {"label": "Decision", "text": decision, "edit": None},
                               {"label": "Picked points", "text": ("\n".join(picked) or "None picked.") + (
                                   "\n\nWaiting for a person (from a reviewer that read the web; never applied on "
                                   "its own):\n" + "\n".join(waiting) if waiting else ""), "edit": None},
                               {"label": "How it works", "edit": None, "text":
                                "After every review round the meta-reviewer (writing/personas/judges/meta-reviewer.md) reads the brief, the post and every reviewer's points, and picks the ones to apply: facts and missing steps first, nothing that needs a fact the post does not have. Its picks become the next apply-review step, which makes a new version of the post.\n\nSwitch any point on or off in Your picks (or on the review box itself), then press Rebuild."}])
            for name in names:
                edge(f"{st['id']}-{name}-out", pick)
            col += 4
            return True

        # writing steps: draft, revise, rewrite, apply-review, edit
        sysp, userp = split_prompt(read(run / "prompt.md"))
        persona_rel = step_persona(st)
        persona_dir = (writer_skill(persona_rel).parent if persona_rel.startswith("writers/") else find("personas", persona_rel)) if persona_rel else None
        persona_file = None if not persona_rel else persona_dir if persona_dir.is_file() else next(iter(sorted(persona_dir.glob("*.md"))), None) if persona_dir.is_dir() else None
        base_y = 300
        if prev_out is None:
            seed_tabs = [{"label": "Seed", "text": read(seed_now) if not stale else userp, "edit": rel(seed_now)}]
            if not stale: seed_tabs.append({"label": "Prompt sent", "text": userp, "edit": None})
            bid = node(id=f"{st['id']}-brief", kind="file", x=x(col), y=0, h=230, title="Brief (seed)", **runtag,
                       sub="recipe/seed.md" + (" · earlier version" if stale else ""), summary=f"{words(seed_tabs[0]['text']):,} words", tabs=seed_tabs)
            writer_persona = node(id=f"{st['id']}-persona", kind="file", x=x(col), y=300, h=230, **runtag,
                                  title=persona_title(persona_rel), sub="Writer persona = system prompt",
                                  summary=f"{words(sysp):,} words of house rules",
                                  tabs=[{"label": "System prompt", "text": sysp, "edit": rel(persona_file) if persona_file else None}])
            sid = node(id=f"{st['id']}-step", kind="file", x=x(col), y=600, h=200, title=f"{step_no(st['id'])}: {ACT.get(act, act)}", **runtag,
                       sub=f"recipe/steps/{step_file.name}", summary="Instruction for this step",
                       tabs=[{"label": "Instruction", "text": st["body"], "edit": rel(step_file)}])
            frames.append({"title": "Inputs" + (" (earlier brief)" if stale else ""), "x": x(col) - 40, "y": -70, "w": COL + 80, "h": 940, "dashed": stale})
            col += 1
            ins = [(bid, "user prompt"), (writer_persona, "system prompt"), (sid, "")]
        elif act in ("edit", "revert"):
            # a hand edit has no separate instruction box (2026-12-01): its text is shown on the "Hand edit applied" box;
            # nor has a revert (0.6.1): "Revert applied" says what it took back
            ins = [(prev_out, "current post")]
        else:
            sid = node(id=f"{st['id']}-step", kind="file", x=x(col), y=0, h=220, title=f"{step_no(st['id'])}: {ACT.get(act, act)}", **runtag,
                       sub=f"recipe/steps/{step_file.name}", summary="Instruction for this step",
                       tabs=[{"label": "Instruction", "text": st["body"], "edit": rel(step_file)},
                             {"label": "Prompt sent", "text": userp, "edit": None}])
            ins = [(prev_out, "current post"), (sid, "instruction")]
            if pick and act == "apply-review": ins.insert(0, (pick, "picked points"))
            if writer_persona and st.get("action") not in NO_MODEL: ins.append((writer_persona, "system prompt"))
            col += 1
        no_model = act in NO_MODEL
        if act == "revert":
            cid = node(id=f"{st['id']}-call", kind="file", x=x(col), y=base_y, h=220, **runtag, title="Revert applied",
                       sub=f"{label} · no model call", summary=f"Takes back changes of {step_no(str(st.get('reverts') or '?')).lower()}",
                       tabs=[{"label": "What it reverted", "text": revert_text(st, step_no), "edit": None},
                             {"label": "Log", "text": log(run / 'call.md'), "edit": None}])
        elif no_model:
            code_rel = str(st.get("run") or "")
            code_file = (doc / "recipe" / code_rel) if code_rel.startswith("code/") else (actions_root() / code_rel) if code_rel else None
            batch = act == "edit" and st.get("scope") == edits.SCOPE      # a batch edit (0.7): say what it edited
            fixer = review_fixer(st)      # 0.7.1: the reviewer's own fix, made in the review panel
            cid = node(id=f"{st['id']}-call", kind="file", x=x(col), y=base_y, h=220, **runtag,
                       title=(Path(code_rel).name + " runs") if no_model and code_rel else
                       f"Typo fix by {fixer}" if fixer else "Hand edit applied",
                       sub=f"{label} · no model call",
                       summary="Code, not a model" if act == "python" else
                       f"{fixer} fixed {st.get('target')} while reviewing" if fixer else
                       ("Edited " + edits.label(edits.targets_of(st.get("target")))) if batch else "Your edit, as typed",
                       tabs=[{"label": "Code" if act == "python" else "Your edit", "text": "```\n" + read(code_file) + "\n```" if code_file else edits.readable(st["body"]) if batch else st["body"], "edit": rel(code_file) if code_file and code_file.exists() else None},
                             {"label": "Log", "text": log(run / 'call.md'), "edit": None}])
        else:
            cid = node(id=f"{st['id']}-call", kind="model", x=x(col), y=base_y, h=220, title=f"{model} writes", **runtag,
                       sub=f"{label} · one model call", summary="System = persona, user = brief + instruction",
                       tabs=[{"label": "Call", "text": log(run / 'call.md'), "edit": None},
                             {"label": "Prompt sent", "text": userp, "edit": None}, {"label": "System prompt", "text": sysp, "edit": None}])
        for a, l in ins:
            if a: edge(a, cid, l)
        post = read(run / "document.md")
        tabs = [{"label": "Post", "text": post, "edit": "revise"}, {"label": "Writer's notes", "text": read(run / "notes.md"), "edit": None}]
        if prev_doc_text is not None and not light:     # 0.6.1: paragraph by paragraph, with causes and revert
            before = next((nn["title"] for nn in nodes if nn["id"] == prev_out), "the draft before")
            ch = step_tab(docname, st, before, step_no, cfg.get("current"))
            if ch is not None:
                tabs.append({"label": "Changes in this step", "text": "", "edit": None, "changes": ch})
        if len(runs) > 1:
            tabs.append({"label": f"Changes since {attempt(runs[-2].name)}", "text": diff(read(runs[-2] / "document.md"), post, attempt(runs[-2].name), attempt(run.name)), "edit": None, "diff": True})
        for r in reversed(runs[:-1]):
            t = read(r / "document.md")
            if t.strip(): tabs.append({"label": f"Earlier {attempt(r.name)}", "text": t, "edit": None})
        oid = node(id=f"{st['id']}-out", kind="doc", x=x(col + 1), y=base_y - 30, h=280, title=f"Draft after {step_no(st['id']).lower()}", **runtag,
                   sub=f"{attempt(run.name)} · document.md", summary=f"{words(post):,} words · {len(re.findall(r'^## ', post, re.M))} sections", tabs=tabs)
        edge(cid, oid, "output, split")
        frames.append({"title": f"{label}  ·  " + ("no model call" if act in NO_MODEL else "1 model call"), "x": x(col) - 40, "y": base_y - 90, "w": 2 * COL + GAP + 80, "h": 420, "dashed": stale})
        prev_out, prev_doc_text, pick = oid, post, None
        col += 2
        return True

    def review_box(st, bx, by_, runtag, label):
        """A human-review step's box (0.7), in the amber You decide style: Accepted by <name> or Changes asked for by
        <name>, with the date and the note."""
        ex = st if isinstance(st, dict) else {}
        who = str(ex.get("reviewer_name") or ex.get("reviewer") or "the reviewer")
        when = str(ex.get("at") or "")[:10]
        accepted = ex.get("answer") == "accepted"
        title = f"Accepted by {who}" if accepted else f"Changes asked for by {who}"
        note = str(ex.get("note") or "")
        summary = (f"{title} on {when}" if when else title) + ("" if accepted else f": {' '.join(note.split())[:120]}")
        fixers: dict[str, list[str]] = {}       # each fix by its own author (0.7.1): not always the one who accepted
        every = _all_steps(doc) if ex.get("fixes") else {}
        for f in (str(f) for f in (ex.get("fixes") or [])):
            fixers.setdefault(review_fixer(every.get(f) or {}) or "Someone", []).append(step_no(f))
        fixes = "".join(f" {name} fixed the text while reviewing ({', '.join(nos)})." for name, nos in fixers.items())
        fixes += " The yes covers the fixed version." if fixers else ""
        text = (f"{title}{' on ' + when if when else ''}, for {ex.get('to')}.\n\nThis is the version {who} read: "
                f"a publish of exactly this text, its images, title and settings needs no other yes. A change after "
                f"it needs a new review.{fixes}" if accepted else f"{title}{' on ' + when if when else ''}:\n\n{note}\n\n"
                f"The note is a comment on the draft: Rebuild makes the change. Then ask for a review again.")
        rid = node(id=f"{st['id']}-review", kind="human", x=bx, y=by_, h=220, title=title,
                   sub=f"{label} · a person's answer", summary=summary, answer=ex.get("answer"), solid=True,
                   tabs=[{"label": "Human review", "text": text, "edit": None}], **runtag)
        if prev_out:
            edge(prev_out, rid, "read by a person")
        frames.append({"title": f"{label}  ·  no model call", "x": bx - 40, "y": by_ - 60, "w": COL + 80, "h": 330,
                       "dashed": False})
        return rid

    def walk(seq) -> bool:
        for st in seq:
            if not one(st):
                return False
            after_step[st["id"]] = (col, prev_out, prev_doc_text, pick)
        return True

    all_steps = _all_steps(doc)
    lanes = lane_plan(all_steps, cfg)
    walked = steps
    if not lanes:
        walk(steps)
    else:      # named versions (heads): the steps before the branch, then one lane per version, stacked
        trunk = [all_steps[i] for i in lanes[0]["trunk"]]
        seen = set(lanes[0]["trunk"])
        walked = list(trunk)
        for ln in lanes:
            walked += [all_steps[i] for i in ln["chain"] if i not in seen]
            seen |= set(ln["chain"])
        walk(trunk)
        start_state = (col, prev_out, prev_doc_text, pick)
        cursor, lane_picks = None, []
        for ln in lanes:
            seq = [all_steps[i] for i in ln["chain"] if i not in after_step]
            shared = [i for i in ln["chain"] if i in after_step]
            col, prev_out, prev_doc_text, pick = after_step[shared[-1]] if shared else start_state
            n0, f0 = len(nodes), len(frames)
            walk(seq)
            ln["steps"] = [st["id"] for st in seq if st["id"] in after_step]
            if pick:            # this version's review waits for the user's picks
                lane_picks.append((ln["name"], col, pick))
            new_n, new_f = nodes[n0:], frames[f0:]
            if not (new_n or new_f):
                continue
            top = min([nn["y"] for nn in new_n] + [ff["y"] for ff in new_f])
            dy = 0 if cursor is None else cursor - top
            for nn in new_n:
                nn["y"] += dy
                nn["lane"] = ln["name"]
            for ff in new_f:
                ff["y"] += dy
                ff["lane"] = ln["name"]
            cursor = max([nn["y"] + nn["h"] for nn in new_n] + [ff["y"] + ff["h"] for ff in new_f]) + LANE_GAP
        pick, unrun_from = None, None      # a lane's not-run steps are not drawn; its waiting picks are (below)
        by_id = {nn["id"]: nn for nn in nodes}
        for name, c, pk in lane_picks:
            nid = node(id=f"next-apply-{name}", kind="model", x=x(c), y=by_id[pk]["y"], h=200, pending=True,
                       title="Next draft (not run)", sub="apply-review · 1 model call", summary="Built from the points you Apply",
                       tabs=[{"label": "What happens", "edit": None, "text": "When you press Rebuild with changes, the review points you applied (and any comments) become one apply-review step for this version. Claude Sonnet 5.5 rewrites it with them, and a new post box appears here."}])
            nodes[-1]["lane"] = name
            edge(pk, nid, "your picks", dashed=True)
            if writer_persona: edge(writer_persona, nid, "system prompt", dashed=True)

    first = not nodes and stale_from is None       # nothing has run (a brief only): the plan, drawn below
    if first:
        unrun_from = None
    # The open end: picks waiting, or the edited seed and the stale steps
    status, pending_calls = "Up to date", 0
    if lanes and lane_picks:
        status = "Waiting for your picks"
    if pick:
        nid = node(id="next-apply", kind="model", x=x(col), y=nodes[-1]["y"] if False else 300, h=200, pending=True,
                   title="Next draft (not run)", sub="apply-review · 1 model call", summary="Built from the points you Apply",
                   tabs=[{"label": "What happens", "edit": None, "text": "When you press Rebuild with changes, the review points you applied (and any comments) become one apply-review step. Claude Sonnet 5.5 rewrites the post with them, and a new post box appears here."}])
        edge(pick, nid, "your picks", dashed=True)
        if writer_persona: edge(writer_persona, nid, "system prompt", dashed=True)
        status = "Waiting for your picks"
    if stale_from is not None or unrun_from is not None:
        idx = steps.index(stale_from or unrun_from)
        y0 = 1350 if stale_from is not None else 280
        if stale_from is not None:
            sid = node(id="pending-seed", kind="file", x=x(0), y=y0, h=260, title="Brief (seed), edited", pending=True,
                       sub="recipe/seed.md · not run yet", summary=f"{words(read(seed_now)):,} words",
                       tabs=[{"label": "Seed", "text": read(seed_now), "edit": rel(seed_now)}])
            prev, c = sid, 1
        else:
            prev, c = prev_out, col
        for st in steps[idx:]:
            n_calls = (sum(1 for r in st.get("reviewers") or [] if not _engine_of(r)) if st.get("action") == "review"
                       else 1)      # Sapling (an engine reviewer) is no model call
            pending_calls += n_calls
            pid = node(id=f"pending-{st['id']}", kind="model", x=x(c), y=y0 + 20, h=220, pending=True,
                       title=f"{step_no(st['id'])}: {ACT.get(st.get('action'), st.get('action'))} (not run)", sub=f"{n_calls} model call{'s' if n_calls != 1 else ''} on replay",
                       summary="Runs again from the edited brief",
                       tabs=[{"label": "Step", "text": (st["body"] or "(no instruction)") + ("\n\nReviewers:\n" + "\n".join(f"- {r}" for r in st.get("reviewers") or []) if st.get("reviewers") else ""), "edit": rel(st["file"])}])
            if prev: edge(prev, pid, "", dashed=True)
            if writer_persona and st.get("action") != "review": edge(writer_persona, pid, "system prompt", dashed=True)
            prev, c = pid, c + 1
        status = (f"Brief edited: replay = {pending_calls} model calls" if stale_from is not None
                  else f"Not run yet: {pending_calls} model call{'s' if pending_calls != 1 else ''}")
        fx = -40 if stale_from is not None else x(c - len(steps[idx:])) - 40
        frames.append({"title": f"Not run yet  ·  {status}", "x": fx, "y": y0 - 70, "w": len(steps[idx:]) * (COL + GAP) - GAP + 80 + (COL + GAP if stale_from is not None else 0), "h": 370, "dashed": True})

    if first:
        status, pending_calls = _planned(docname, steps, node, edge, frames, x, rel, seed_now,
                                         model_name(cfg.get("default_model", "")))

    if status == "Up to date" and not light:     # steps the engine counts stale (a template or plugin change), not only a brief edit
        try:
            from dockitchen.engine.replay import plan_stale
            plan = plan_stale(docname, "seed")
            if plan.steps:
                status = (f"{len(plan.steps)} step{'s' if len(plan.steps) != 1 else ''} out of date: "
                          f"replay = {plan.model_calls} model call{'s' if plan.model_calls != 1 else ''}")
                pending_calls = pending_calls or plan.model_calls
        except Exception:  # noqa: BLE001  (a canvas still builds when the graph cannot be read)
            pass

    timeline = story(walked, nodes, frames, labels)
    docs_nodes = [n for n in nodes if n["kind"] == "doc" and not n.get("pending")]
    if lanes and docs_nodes:     # the latest draft is current's (its nearest step with a draft), not the last drawn
        outs = {n["id"]: n for n in docs_nodes}
        mine = next((outs[f"{s}-out"] for s in reversed(_chain(all_steps, cfg.get("current"))) if f"{s}-out" in outs),
                    docs_nodes[-1])
        mine["latest"] = True
    elif docs_nodes: docs_nodes[-1]["latest"] = True
    if light:
        return {"doc": docname, "title": _title(seed_now, docname, docs_nodes), "labels": labels, "timeline": timeline,
                "nodes": nodes, "current": cfg.get("current")}
    lane_rows = []
    if lanes and docs_nodes:     # one Publish oval per version, in line at the right of the lanes
        from dockitchen import doc_kind
        kinfo = doc_kind.for_doc(docname)
        cur = cfg.get("current")
        lane_nodes = [n for n in nodes if n.get("lane")]
        px = max(n["x"] + n.get("w", COL) for n in lane_nodes) + GAP if lane_nodes else 0
        for ln in lanes:
            h, name = ln["head"], ln["name"]
            published = _lane_published(doc, name)
            last = next((n for n in reversed(nodes) if n.get("lane") == name and n["kind"] == "doc" and not n.get("pending")), None)
            pub_id = None
            if last is not None:
                pub_id = f"publish-{name}"
                dest = h.get("destination")
                waits = _review_waiting(docname, str(h.get("step") or ""), dest, cur in ln.get("steps", []))
                lx, doc_last = px, last
                if waits is not None:       # this version's human review (0.7), between its latest draft and Publish
                    rid = f"review-{name}"
                    nodes.append(_review_node(rid, waits, lx, last["y"] + last.get("h", 230) / 2 - 110, lane=name))
                    edges.append({"from": last["id"], "to": rid, "label": "", "dashed": True})
                    last, lx = nodes[-1], px + COL + GAP
                dests = sorted(kinfo["destinations"], key=lambda d: d.get("name") != dest) if dest else kinfo["destinations"]
                nodes.append({"id": pub_id, "kind": "publish", "x": lx, "y": last["y"] + last.get("h", 230) / 2 - 55, "w": 240, "h": 110,
                              "title": "Published" if published else "Publish", "summary": "", "suggest": dest or kinfo["publish_target"],
                              "destinations": dests, "head": name, "lane": name, "open_slots": _open_slots(docname, doc_last), "heading_warnings": _heading_warnings(docname, doc_last),
                              "tabs": [{"label": "Publish", "text": "", "edit": None, "publish": True}]})
                edges.append({"from": last["id"], "to": pub_id, "label": "", "dashed": True})
                frames.append({"title": "Publish", "x": lx - 40, "y": last["y"] + last.get("h", 230) / 2 - 105, "w": 320, "h": 210,
                               "dashed": False, "lane": name})
            lane_rows.append({"name": name, "label": h.get("label") or name, "destination": h.get("destination"),
                              "slug": h.get("slug"), "step": str(h.get("step")), "steps": ln.get("steps", []),
                              "publish": pub_id, "current": cur in ln.get("steps", []), "published": published,
                              "picked": h.get("picked"),          # True, False ("not picked") or None (no pick made)
                              "from": ln["trunk"][-1] if ln.get("trunk") else None})
    # Publish (2026-12-01): the last box is always an oval with the publish targets; a choice is sent to Claude.
    if not lanes and docs_nodes and nodes:
        last = doc_last = docs_nodes[-1]
        px = max(n["x"] + n.get("w", COL) for n in nodes) + GAP
        answered = [n for n in nodes if n["kind"] == "human" and n.get("solid") and n["x"] > last["x"]]
        if answered:        # a human-review step after the latest draft (0.7): Publish follows the answer
            last = max(answered, key=lambda n: n["x"])
        from dockitchen import doc_kind
        kinfo = doc_kind.for_doc(docname)     # the template's destinations (snapshot), else the seed's guess
        suggest = kinfo["publish_target"]
        waits = _review_waiting(docname, None, None, True)
        if waits is not None:       # the human review (0.7): a dashed box between the latest draft and Publish
            nodes.append(_review_node("review-pending", waits, px, last["y"] + last.get("h", 230) / 2 - 110))
            edges.append({"from": last["id"], "to": "review-pending", "label": "", "dashed": True})
            last, px = nodes[-1], px + COL + GAP
        pub = {"id": "publish", "kind": "publish", "x": px, "y": last["y"] + last.get("h", 230) / 2 - 55, "w": 240, "h": 110,
               "title": "Publish", "summary": "", "suggest": suggest, "destinations": kinfo["destinations"],
               "open_slots": _open_slots(docname, doc_last), "heading_warnings": _heading_warnings(docname, doc_last),
               "tabs": [{"label": "Publish", "text": "", "edit": None, "publish": True}]}
        one_head = [(k, h or {}) for k, h in (cfg.get("heads") or {}).items() if _chain(all_steps, str((h or {}).get("step") or ""))]
        if len(one_head) == 1:      # one version left: this Publish publishes it (the request names its head)
            name, h = one_head[0]
            dest, published = h.get("destination"), _lane_published(doc, str(name))
            pub.update(title="Published" if published else "Publish", suggest=dest or suggest,
                       destinations=sorted(kinfo["destinations"], key=lambda d: d.get("name") != dest) if dest else kinfo["destinations"],
                       head=str(name), head_label=h.get("label") or str(name), head_step=str(h.get("step")),
                       head_destination=dest, head_published=published)
        nodes.append(pub)
        edges.append({"from": last["id"], "to": "publish", "label": "", "dashed": True})
        frames.append({"title": "Publish", "x": px - 40, "y": last["y"] + last.get("h", 230) / 2 - 105, "w": 320, "h": 210, "dashed": False})
    for n in nodes:     # plain step label for the reader header ("Step 7 · Review")
        sid = ids.step_of(n["id"])
        if sid: n["step_label"] = step_no(sid)
    title = _title(seed_now, docname, docs_nodes)
    try:     # who reviews this document (the "Review this draft" button shows them and the call count): the template's panel
        from dockitchen.engine.cli import review_panel
        reviewers = review_panel(docname)
    except Exception:
        reviewers = []
    try:     # does a review round end with the meta-reviewer applying its picks (the bar says what a review does)
        from dockitchen.engine.cli import auto_meta
        meta_auto = auto_meta(docname)
    except Exception:
        meta_auto = True
    try:     # "Delete from here" (2026-12-04): what deleting from each step removes, and what becomes current
        from dockitchen.engine.cli import prune_plan
        from dockitchen.engine.steps import list_steps as _ls
        prune = {st.id: prune_plan(docname, st.id) for st in _ls(docname)}
    except Exception:
        prune = {}
    from dockitchen.library import page_labels
    out = {"doc": docname, "title": title, "labels": labels, "reviewers": reviewers, "auto_meta": meta_auto, "template": template_data(docname), "prune": prune,
           "current": cfg.get("current"), "status": status, "pending": status if pending_calls else "",
           "nodes": nodes, "edges": edges, "frames": frames, "timeline": timeline, "procedures": _procedures(),
           **page_labels(), "published_to": _published_to(docname)}
    try:     # the Notes card (Task 48c): the inputs the draft is written from, and whether they changed since
        from dockitchen import doc_notes
        out["notes"] = doc_notes.card(docname)
    except Exception:  # noqa: BLE001  (a canvas still builds without its card)
        pass
    if status == "Waiting for your picks":      # the canvas opens its text panel where the picks wait
        out["picks"] = picks_box(nodes, pick, lane_picks if lanes else [], lanes or [], cfg.get("current"))
    if lane_rows:       # only with heads: a document without them builds exactly as before
        out["lanes"] = lane_rows
        out["after"] = {i: st.get("after") for i, st in all_steps.items()}      # each step's parent: lane-aware previews
    if cfg.get("heads"):    # every version name, also when one is left and no lanes are drawn (the Branch dialog)
        out["heads"] = [str(k) for k in cfg["heads"]]
    lane_of = {s: ln["name"] for ln in lane_rows for s in ln["steps"]}
    drawn = {sid for n in nodes if (sid := ids.step_of(n["id"]))}
    groups = loop_groups(docname, drawn, lane_of)
    if groups:
        out["loops"] = groups
    return out


def _review_waiting(doc: str, step: str | None, target: str | None, current: bool) -> dict | None:
    """The human review state to draw before a Publish oval (0.7, human_review.state): waiting (only on the version
    that is current: a request reviews `main`) or needed; an answer is a step, drawn in line. With lanes (`step` given,
    where a human-review step is never on the trail) an answer on the version's text is drawn here too."""
    from dockitchen import human_review
    st = human_review.state(doc, step, target)
    if st is None or (st["kind"] == "waiting" and not current):
        return None
    if step is None and st["kind"] in ("accepted", "changes"):
        return None
    return st


def _review_node(nid: str, st: dict, x: int, y: float, lane: str | None = None) -> dict:
    """The box of a human review state: dashed while it waits or is needed, solid for an answer."""
    kind = st["kind"]
    if kind == "waiting":
        sub = " · ".join(p for p in (f"due {st['due']}" if st.get("due") else "", f"asked by {st.get('asked_by')}") if p)
        text = (f"{st.get('asked_by')} asked {st['by']} to review this post for {st.get('to')}"
                + (f", due {st['due']}" if st.get("due") else "") + ".\n\n" + (st.get("note") or "") +
                "\n\nThe post is not published live until they accept it or the request is cancelled. "
                "They read the current version: an edit now is what they will read.")
    elif kind == "needed":
        sub, text = f"for {st.get('to')}", (f"{st.get('to')} needs a person's yes before this version goes live. Ask "
                                           "for a review next to Publish.")
    else:
        sub, text = f"{st.get('at') or ''}", st["word"] + (f":\n\n{st.get('note')}" if st.get("note") else ".")
    out = {"id": nid, "kind": "human", "kind_label": "Human review", "x": x, "y": y, "w": COL, "h": 220,
           "title": st["word"], "sub": sub, "summary": "", "waiting": {"waiting": "waiting", "needed": "needed"}.get(kind),
           "review": {k: v for k, v in st.items() if k in ("kind", "by", "at", "due", "request", "to", "reviewer")},
           "tabs": [{"label": "Human review", "text": text, "edit": None}]}
    if lane:
        out["lane"] = lane
    return out


def _title(seed_now: Path, docname: str, docs_nodes: list) -> str:
    """The header title: the latest draft's title; the brief's first line only before any draft exists (a seed starts
    with a marker comment, `<!-- template:post@1 part:brief -->`, which is not a title)."""
    lines = [ln.strip() for ln in read(seed_now).splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
    title = (lines or [docname])[0].lstrip("# ").strip()
    if docs_nodes:
        h1 = re.search(r"^# (.+)$", (docs_nodes[-1]["tabs"][0].get("text") or ""), re.M)
        if h1: title = h1.group(1).strip()
    return title


def _planned(docname, steps, node, edge, frames, x, rel, seed_now, model: str) -> tuple[str, int]:
    """A document with a brief and nothing run yet (Step 2.5, 2026-12-13): what the first draft will do, as not-run
    boxes. The inputs (the brief, the writer persona, the draft step's instruction), the first draft, the template's
    steps after it, its review round, and the Publish oval when the template has a destination. Page data only: no
    run, replay or hash reads it. Returns (status, model calls)."""
    from dockitchen import doc_kind
    from dockitchen.engine import templates_lib as tl
    from dockitchen.engine.personas import engine_of as _eng
    snap = tl.read_snapshot(docname)
    tmpl = snap.template if snap is not None else {}
    draft = next((st for st in steps if st.get("action") == "draft"), None)
    persona_rel = step_persona(draft or {"persona": tmpl.get("voice") or ""})
    persona_dir = ((writer_skill(persona_rel).parent if persona_rel.startswith("writers/") else find("personas", persona_rel))
                   if persona_rel else None)
    persona_file = (None if persona_dir is None else persona_dir if persona_dir.is_file()
                    else next(iter(sorted(persona_dir.glob("*.md"))), None) if persona_dir.is_dir() else None)
    sysp = read(persona_file) if persona_file else ""
    seed = read(seed_now)
    later = {"pending": True}
    bid = node(id="seed-brief", kind="file", x=x(0), y=0, h=230, title="Brief (seed)", sub="recipe/seed.md",
               summary=f"{words(seed):,} words", tabs=[{"label": "Seed", "text": seed, "edit": rel(seed_now)}])
    pid = node(id="seed-persona", kind="file", x=x(0), y=300, h=230, title=persona_title(persona_rel) if persona_rel else "Writer persona",
               sub="Writer persona = system prompt", summary=f"{words(sysp):,} words of house rules",
               tabs=[{"label": "System prompt", "text": sysp, "edit": rel(persona_file) if persona_file else None}])
    instr = (draft or {}).get("body") or "Write the first draft from the brief, in the template's shape."
    sid = node(id=f"{draft['id']}-step" if draft else "first-step", kind="file", x=x(0), y=600, h=200, title="Step 1: Draft",
               sub=f"recipe/steps/{draft['file'].name}" if draft else "not added yet", summary="Instruction for this step",
               tabs=[{"label": "Instruction", "text": instr, "edit": rel(draft["file"]) if draft else None}])
    frames.append({"title": "Inputs", "x": x(0) - 40, "y": -70, "w": COL + 80, "h": 940, "dashed": False})
    what = "The first draft appears here. When it exists, this document opens on its text."
    cid = node(id="first-call", kind="model", x=x(1), y=300, h=220, title=f"{model or 'The writer model'} writes", sub="Step 1 · Draft · not run yet", summary="Not run yet", **later,
               tabs=[{"label": "What happens", "edit": None, "text": "One model call writes the first draft from the brief, "
                      "the writer persona and the step instruction."}])
    for a, lab in ((bid, "user prompt"), (pid, "system prompt"), (sid, "")):
        edge(a, cid, lab)
    out = node(id="first-out", kind="doc", x=x(2), y=270, h=280, title="First draft (not run)", sub="document.md · not run yet",
               summary="Not run yet", tabs=[{"label": "What happens", "text": what, "edit": None}], **later)
    edge(cid, out, "output", dashed=True)
    frames.append({"title": "Step 1 · Draft  ·  1 model call", "x": x(1) - 40, "y": 210, "w": 2 * COL + GAP + 80, "h": 420, "dashed": True})
    prev, col, calls = out, 3, 1
    planned = [(f"{(s.get('label') or ACT.get(s.get('action'), s.get('action') or 'Step'))}",
                snap.part(s.get("body")) if snap is not None else "", 1 if s.get("action") not in NO_MODEL else 0)
               for s in tmpl.get("steps") or [] if s.get("action") not in ("loop", "branch")]
    panel = list((tmpl.get("review") or {}).get("panel") or [])
    if panel:
        n = sum(1 for r in panel if not _eng(r))
        planned.append(("Review", "Reviewers:\n" + "\n".join(f"- {r}" for r in panel), n))
    if panel and ((tmpl.get("review") or {}).get("meta") or {}).get("auto", True):
        planned.append(("Meta-reviewer picks the points", "", 1))
    for i, (label, body, n) in enumerate(planned, start=2):
        nid = node(id=f"planned-{i}", kind="model", x=x(col), y=300, h=220, title=f"Step {i}: {label} (not run)",
                   sub=f"{n} model call{'s' if n != 1 else ''}", summary="Runs after the first draft", **later,
                   tabs=[{"label": "Step", "text": body or label, "edit": None}])
        edge(prev, nid, "", dashed=True)
        prev, col, calls = nid, col + 1, calls + n
    if len(planned):
        frames.append({"title": "Then  ·  not run yet", "x": x(3) - 40, "y": 230, "w": len(planned) * (COL + GAP) - GAP + 80,
                       "h": 370, "dashed": True})
    kinfo = doc_kind.for_doc(docname)
    if kinfo["destinations"]:
        px = x(col)
        node(id="publish", kind="publish", x=px, y=355, w=240, h=110, title="Publish", summary="", suggest=kinfo["publish_target"],
             destinations=kinfo["destinations"], tabs=[{"label": "Publish", "text": "", "edit": None, "publish": True}])
        edge(prev, "publish", "", dashed=True)
        frames.append({"title": "Publish", "x": px - 40, "y": 305, "w": 320, "h": 210, "dashed": False})
    try:
        calls = tl.call_count(tmpl)["total"] if tmpl else calls
    except Exception:  # noqa: BLE001  (an odd template still draws)
        pass
    return f"Not run yet: {calls} model call{'s' if calls != 1 else ''}", calls


def _open_slots(doc: str, node: dict | None) -> list[dict]:
    """The open slots (engine/slots.py) in a draft box's document: what greys out the Publish oval after it. [] when
    the box has no run or the draft cannot be read; a canvas must never fail over this."""
    if not node or not str(node.get("id", "")).endswith("-out"):
        return []
    try:
        from dockitchen.engine import store
        from dockitchen.engine.slots import open_slots
        d = store.latest_document(doc, str(node["id"])[:-4])
        return open_slots(d) if d is not None else []
    except Exception:  # noqa: BLE001
        return []


def _heading_warnings(doc: str, node: dict | None) -> list[str]:
    """heading_warnings (engine/slots.py) for a draft box's document; [] when it cannot be read."""
    if not node or not str(node.get("id", "")).endswith("-out"):
        return []
    try:
        from dockitchen.engine import store
        from dockitchen.engine.slots import heading_warnings
        d = store.latest_document(doc, str(node["id"])[:-4])
        return heading_warnings(d) if d is not None else []
    except Exception:  # noqa: BLE001
        return []


def _published_to(doc: str) -> list[dict]:
    """What published.json records (2026-12-18), for the Publish box to say where the document went and when:
    [{target, slug, at, step, head, url}] (url: a live https page address, else None), newest first; [] when nothing was published or the file cannot be read."""
    try:
        from dockitchen.engine.config import doc_paths
        f = doc_paths(doc).root / "published.json"
        data = json.loads(f.read_text()) if f.is_file() else {}
    except Exception:  # noqa: BLE001
        return []
    from dockitchen.unpublish import live, live_links, page_address
    urls = {r["url"] for r in live_links(data)}       # URL display (0.5.2): only a live page address (is_page_url)
    out = []
    for key, rec in live(data).items():
        if isinstance(rec, dict):
            out.append({"target": key.split("@")[0], "slug": rec.get("slug"), "at": rec.get("at"),
                        "step": rec.get("step"), "head": rec.get("head"),
                        "url": page_address(rec) if page_address(rec) in urls else None})
    return sorted(out, key=lambda r: str(r.get("at") or ""), reverse=True)


def _destination_choices() -> list[dict]:
    """Every destination that loads; a file naming the retired `runs` is left out, not fatal."""
    from dockitchen.engine import templates_lib as tl
    out = []
    for n in tl.list_destinations():
        try:
            out.append(tl.load_destination(n))
        except tl.RetiredDestination:
            continue
    return out


def template_data(docname: str) -> dict:
    """The template badge and viewer (Phase 1): what this document uses (its snapshot) and the template today, with
    the parts that differ, so the viewer needs no request. Plus the choices a page may edit from."""
    from dockitchen.engine import templates_lib as tl
    out = {"has": False, "doc": None, "today": None, "changed": [], "latest_version": None,
           "templates": [], "choices": {}}
    try:
        out["templates"] = [{"name": n, "label": tl.load(n)["label"], "version": tl.load(n)["version"]}
                            for n in tl.list_templates()]
        out["choices"] = {"reviewers": tl.reviewer_choices(), "reviewer_info": tl.reviewer_info(),
                          "reviewer_texts": tl.reviewer_texts(),
                          "voices": tl.voice_choices(),
                          "image_styles": tl.image_style_choices(),
                          "meta_personas": tl.meta_persona_choices(),
                          "destinations": [{**{k: d.get(k) for k in ("name", "label", "runs", "how", "settings", "requires")},
                                            "audience_reviewers": _audience_reviewers(d["name"])}
                                           for d in _destination_choices()]}
        snap = tl.read_snapshot(docname)
        if snap is None:
            from dockitchen.engine.template_cli import propose
            out["suggest"] = (propose(docname) or [""])[0]
            return out
        out["has"] = True
        out["doc"] = tl.snapshot_viewer_data(snap)
        try:
            out["today"] = tl.viewer_data(snap.name)
            vs = tl.snapshot_vs_today(snap)
            out["changed"], out["latest_version"] = vs.get("changed", []), vs.get("latest_version")
        except tl.TemplateError as e:
            out["today_error"] = str(e)
    except Exception as e:  # noqa: BLE001  (a template problem must never break the canvas)
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def _audience_reviewers(destination: str) -> list[str]:
    """The reviewers a version published to `destination` adds to its panel: its workspace audiences' reviewers
    (dockitchen.audiences, what branches.plan_branch adds). The page's cost estimates read them from here."""
    from dockitchen import audiences
    return audiences.add_reviewers([], audiences.for_destination(destination))


TITLE_TAG = "<title>Canvas · DocKitchen</title>"     # in flow_canvas.html; build_canvas and view replace it


def _procedures() -> dict[str, str]:
    """The workspace's procedure files (`procedures:`), which the page's request texts name; none outside one."""
    from dockitchen.workspace import current
    s = current()
    return s.procedure_paths() if s is not None else {}


def _title_words() -> dict[str, str]:
    from dockitchen.workspace import current
    s = current()
    return s.title_words if s is not None else {}


def page_title(docname: str) -> str:
    """A short name for the canvas page, from the post's folder name (they are written as short names); the
    workspace's title_words spell words like `sqlserver` (SQL Server)."""
    words = _title_words()
    return " ".join(words.get(w, w.capitalize()) for w in docname.split("-")) + " · DocKitchen"


def step_persona(st: dict) -> str:
    """The writer persona of a writing step: its own, else the workspace's defaults.voice, else none (the canvas
    must still build)."""
    if st.get("persona"):
        return st["persona"]
    from dockitchen.engine.runner import default_writer
    from dockitchen.workspace import WorkspaceError
    try:
        return default_writer()
    except WorkspaceError:
        return ""


def persona_title(ref: str) -> str:
    """A persona's box title, in sentence case: `writers/acme-house-voice` -> `ACME house voice` with title_words
    {acme: ACME}, else `Acme house voice`."""
    words = _title_words()
    parts = [w for w in ref.split("/")[-1].split("-") if w]
    return " ".join(words.get(w, w.capitalize() if i == 0 else w) for i, w in enumerate(parts))


def build_canvas(docname: str) -> Path:
    """Write writing/<doc>/flow/index.html and data.json. Called by the engine after every run."""
    data = build(docname)
    out = doc_paths(docname).root / "flow"
    out.mkdir(exist_ok=True)
    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False))
    from dockitchen.library import page_html
    (out / "index.html").write_text(page_html(HERE / "flow_canvas.html").replace(
        TITLE_TAG, f"<title>{page_title(docname)}</title>", 1))
    # images the drafts show: publish them beside the page under the same relative paths
    root = doc_paths(docname).root
    ws_root = workspace_settings().root
    rel = lambda f: f.relative_to(ws_root).as_posix()   # workspace-relative: same files.json on every machine
    files = {"data.json": rel(out / "data.json")}
    text = json.dumps(data)
    media = set(re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", text))
    media |= set(re.findall(r'<(?:video|img)\b[^>]*?\bsrc=\\"([^"\\]+)\\"', text))   # HTML videos and images (quotes escaped in JSON)
    for m in sorted(media):         # the same file from the same document, so a rebuild leaves nothing to commit
        f = (root / m).resolve()
        if root in f.parents and f.exists() and not re.match(r"[a-z]+:", m): files[m] = rel(f)
    (out / "files.json").write_text(json.dumps(files, indent=1))
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Build a document's flow canvas: writing/<doc>/flow/index.html and data.json.")
    ap.add_argument("doc")
    out = build_canvas(ap.parse_args(argv).doc)
    d = json.loads((out / "data.json").read_text())
    print(f"{len(d['nodes'])} boxes, {len(d['edges'])} lines, {d['status']} -> {out}/index.html (+ data.json)")
    from dockitchen import jsonout
    jsonout.put(path=str(out / "index.html"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
