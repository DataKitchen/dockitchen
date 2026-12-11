"""`dockitchen view <doc>`: look at a document's step graph without changing anything (Chris, 2026-12-10).

    dockitchen view <doc>             a text tree of the steps, like `git log --graph`
    dockitchen view <doc> --ascii     the same in plain ASCII
    dockitchen view <doc> --mermaid   the Mermaid text `dockitchen graph` writes to graph.md, on stdout
    dockitchen view <doc> --open      the flow canvas page, built in a temp folder and opened in the browser

Read-only: it reads the same data `graph`, `status` and the canvas read (the step graph, state.yaml's heads, the loop
records, published.json, each step's runs) and writes nothing in the workspace. `--open` writes only into
<temp>/dockitchen-view/<doc>/ (replaced each run), outside it, and publishes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dockitchen.engine.ids import sort_ids

UNICODE = {"fork": "├─ ", "last": "└─ ", "pipe": "│  ", "only": "└ ", "join": " → ", "current": "●",
           "picked": "✓", "stopped": "✗", "never": "○", "times": "×", "arrow": " → "}
ASCII = {"fork": "|- ", "last": "`- ", "pipe": "|  ", "only": "` ", "join": " -> ", "current": "*",
         "picked": "+", "stopped": "x", "never": "o", "times": "x", "arrow": " -> "}
COLOURS = {"current": "1;36", "head": "32", "published": "35", "stopped": "31", "never": "33", "calls": "2",
           "loop": "36"}
_CALL = re.compile(r"^call \d+: ", re.M)


class Note:
    """A mark after a token. A version name in it ({name} in `text`) may be shortened with … to fit the width."""
    def __init__(self, key: str, text: str, name: Optional[str] = None):
        self.key, self.text, self.name = key, text, name

    def render(self, name_len: Optional[int] = None) -> str:
        if self.name is None:
            return self.text
        n = self.name if name_len is None or len(self.name) <= name_len else self.name[:max(name_len - 1, 1)] + "…"
        return self.text.format(name=n)


@dataclass
class Token:
    """One display node: a step, or a whole loop folded into one."""
    text: str
    notes: list[Note] = field(default_factory=list)
    calls: int = 0
    loop: bool = False
    draft: bool = False


class Styler:
    def __init__(self, glyphs: dict, colour: bool):
        self.g, self.colour = glyphs, colour

    def __call__(self, key: str, text: str) -> str:
        return f"\x1b[{COLOURS[key]}m{text}\x1b[0m" if self.colour and key in COLOURS else text


MIN_NAME = 12       # a version name is never cut shorter than this (the full names: `dockitchen status`, state.yaml)
SEP = "  "


def fit_notes(notes: list[Note], room: int) -> Optional[list[str]]:
    """The notes' texts within `room` columns (SEP between them), version names cut with … as needed; None when
    they do not fit even with the names at MIN_NAME."""
    named = [n for n in notes if n.name is not None]
    longest = max((len(n.name) for n in named), default=0)
    for cut in range(longest, min(longest, MIN_NAME) - 1, -1) if named else [None]:
        texts = [n.render(cut) for n in notes]
        if len(SEP.join(texts)) <= room:
            return texts
    return None


# ---- reading (the engine's own readers) ------------------------------------------------------------------------

def _calls_in(run: Optional[Path]) -> Optional[int]:
    """Model calls a run's call.md records (its `call N:` lines), None when the run has no call.md."""
    f = run / "call.md" if run is not None else None
    if f is None or not f.is_file():
        return None
    return len(_CALL.findall(f.read_text()))


def _run_state(doc: str, sid: str) -> tuple[Optional[str], Optional[int]]:
    """(flag, calls): flag is None for a step whose latest run counts, "never" for a step that never ran,
    "stopped: <reason>" for one whose newest attempt stopped. Calls come from the run that counts, else that attempt."""
    from dockitchen.engine import store
    from dockitchen.engine.config import doc_paths
    from dockitchen.flow_canvas import runs_of
    latest = store.latest_run(doc, sid)
    runs = runs_of(doc_paths(doc).build / sid)
    newest = runs[-1] if runs else None
    reason = None
    if newest is not None and newest != latest and (newest / "call.md").is_file():
        m = re.search(r"^STOPPED: (\S+)", (newest / "call.md").read_text(), re.M)
        reason = m.group(1) if m else None
    if latest is None:
        if reason:
            return f"stopped: {reason}", _calls_in(newest)
        return "never", None
    if reason:
        return f"last run stopped: {reason}", _calls_in(latest)
    return None, _calls_in(latest)


def _template(doc: str) -> str:
    from dockitchen.engine import templates_lib as tl
    try:
        snap = tl.read_snapshot(doc)
    except Exception:  # noqa: BLE001  (a broken snapshot must not stop a read-only view)
        return "template unreadable"
    return snap.name if snap is not None and snap.name else "no template"


def _published(doc: str) -> tuple[dict, list]:
    """published.json keys `<target>@<head>`: {head name: [targets]}, and [(target, step)] for entries without a head."""
    from dockitchen.engine.cli import _published_json
    by_head: dict[str, list[str]] = {}
    loose = []
    for k, v in _published_json(doc).items():
        target, _, head = str(k).partition("@")
        head = head or (str(v.get("head") or "") if isinstance(v, dict) else "")
        if head:
            by_head.setdefault(head, []).append(target)
        else:
            loose.append((target, str(v.get("step") or "") if isinstance(v, dict) else ""))
    return {h: sorted(set(t)) for h, t in by_head.items()}, loose


def _loop_records(doc: str) -> dict:
    """{loop id: record} for every record in recipe/loops/: today's loops (kind: loop) and the older improve loops
    (keyed `loop:`, no kind; engine.improve)."""
    import yaml
    from dockitchen.engine.config import doc_paths
    d = doc_paths(doc).recipe / "loops"
    out = {}
    for f in sorted(d.glob("l*.yaml")) if d.is_dir() else []:
        try:
            rec = yaml.safe_load(f.read_text()) or {}
        except yaml.YAMLError:
            continue
        if isinstance(rec, dict):
            out[str(rec.get("id") or rec.get("loop") or f.stem)] = rec
    return out


def _fold(doc: str, g, recs: dict) -> dict:
    """{step id: "loop:<id>"}: the steps each loop made. Today's loops tag their steps (extra.loop); an older improve
    loop is identified by the steps its record names (cli._record_steps, what `status` reads), less its start."""
    from dockitchen.engine.cli import _record_steps
    out = {sid: f"loop:{s.extra['loop']}" for sid, s in g.steps.items() if s.extra.get("loop")}
    for lid, rec in recs.items():
        if rec.get("kind") == "loop":
            continue
        for sid in sort_ids(_record_steps(rec) - {str(rec.get("start"))}):
            if sid in g.steps and sid not in out:
                out[sid] = f"loop:{lid}"
    return out


# ---- the display tree ------------------------------------------------------------------------------------------

def _tree(doc: str, st: Styler, width: int) -> list[str]:
    from dockitchen.engine import heads
    from dockitchen.engine.cli import _graph
    from dockitchen.engine.graph import SEED
    from dockitchen.engine.steps import get_current
    from dockitchen.flow_canvas import loop_groups
    g = _graph(doc)
    order = g.order()
    main = heads.main(doc)              # the shared version; `current` is this person's (a checkout, else main)
    current = get_current(doc)
    hs = heads.heads(doc)
    pub_heads, pub_loose = _published(doc)
    recs = _loop_records(doc)
    loop_of = _fold(doc, g, recs)
    groups = {f"loop:{r['id']}": r for r in loop_groups(doc, set(order), {})}
    members: dict[str, list[str]] = {}
    for sid in order:
        members.setdefault(loop_of.get(sid, sid), []).append(sid)
    disp = lambda sid: loop_of.get(sid, sid)  # noqa: E731

    def kids(node: str) -> list[str]:
        out = []
        for m in ([SEED] if node == SEED else members[node]):
            for c in g.children(m):
                if disp(c) != node and disp(c) not in out:
                    out.append(disp(c))
        return out

    notes: dict[str, list[Note]] = {}
    calls: dict[str, int] = {}
    for sid in order:
        flag, n = _run_state(doc, sid)
        calls[sid] = n or 0
        if flag == "never":
            notes.setdefault(sid, []).append(Note("never", f"{st.g['never']} never ran"))
        elif flag:
            notes.setdefault(sid, []).append(Note("stopped", f"{st.g['stopped']} {flag}"))
    if main in g.steps or main == SEED:
        word = "current" if current == main else "main"
        notes.setdefault(main, []).append(Note("current", f"{st.g['current']} {word}"))
    if current != main and (current in g.steps or current == SEED):     # this person checked out another step
        notes.setdefault(current, []).append(Note("current", f"{st.g['current']} current (yours)"))
    for name, h in hs.items():
        sid = str(h.get("step") or "")
        if sid not in g.steps:
            continue
        mark = {True: f" {st.g['picked']} picked", False: ", not picked"}.get(h.get("picked"), "")
        notes.setdefault(sid, []).append(Note("head", "[{name}" + mark + "]", name))
        if pub_heads.get(name):
            notes[sid].append(Note("published", f"published: {', '.join(pub_heads[name])}"))
    header_pub = []
    for target, sid in pub_loose:
        if sid in g.steps:
            notes.setdefault(sid, []).append(Note("published", f"published: {target}"))
        else:
            header_pub.append(target)

    def token(node: str) -> Token:
        if node in g.steps:
            s = g.steps[node]
            kind = s.action + (f" {s.target}" if s.target else "")
            return Token(f"{node} {kind}", notes.get(node, []), calls.get(node, 0), draft=s.action == "draft")
        ids = members[node]
        lid = node.split(":", 1)[1]
        rec = recs.get(lid) or {}
        inner = [Note(n.key, f"{i}: {n.text}", n.name) for i in ids for n in notes.get(i, [])]
        total = rec.get("calls") if isinstance(rec.get("calls"), int) else sum(calls.get(i, 0) for i in ids)
        fmt = lambda v: "none" if v is None else f"{v:g}"  # noqa: E731
        if rec and rec.get("kind") != "loop":           # an older improve loop
            parts = [f"improve {lid} {st.g['times']}{len(rec.get('rounds') or [])}"]
            if rec.get("stopped"):
                parts.append(f"stopped: {rec['stopped']}")
            if rec.get("incumbent") and str(rec["incumbent"]) != str(rec.get("start")):
                parts.append(f"kept {rec['incumbent']}")
            return Token(", ".join(parts), inner, total, loop=True)
        grp = groups.get(node) or {}
        n = grp.get("rounds") or len({g.steps[i].extra.get("round") for i in ids} - {0, None})
        parts = [f"loop {lid} {st.g['times']}{n}"]
        values = [grp.get("before")] + [r.get("value") for r in grp.get("detail") or []]
        if grp and any(v is not None for v in values):
            parts.append(f"{grp.get('label') or 'value'} " + st.g["arrow"].join(fmt(v) for v in values))
        for k, label in (("stopped", "stopped: "), ("best", "best "), ("cut_at", "cut at ")):
            if grp.get(k):
                parts.append(f"{label}{grp[k]}")
        return Token(", ".join(parts), inner, total, loop=True)

    lines: list[str] = []

    def body(toks: list[Token]) -> tuple[str, int]:
        """The tokens joined, styled, and their visible length."""
        plain = [t.text + (f" ({t.calls})" if t.calls else "") for t in toks]
        styled = [(st("loop", t.text) if t.loop else t.text) + (st("calls", f" ({t.calls})") if t.calls else "")
                  for t in toks]
        return st.g["join"].join(styled), len(st.g["join"].join(plain))

    def emit(prefix: str, cont: str, toks: list[Token]) -> None:
        text, n = body(toks)
        ns = [x for t in toks for x in t.notes]
        style = lambda texts: SEP.join(st(x.key, s) for x, s in zip(ns, texts))  # noqa: E731
        if not ns:
            lines.append(prefix + text)
            return
        texts = fit_notes(ns, width - len(prefix) - n - len(SEP))
        if texts is not None:
            lines.append(prefix + text + SEP + style(texts))
            return
        lines.append(prefix + text)          # no room beside the steps: the marks go on the next line, indented
        texts = fit_notes(ns, width - len(cont) - 2) or [x.render(MIN_NAME) for x in ns]
        lines.append(cont + "  " + style(texts))

    def run(node: str, first: str, cont: str) -> None:
        chain = [node]
        while len(kids(chain[-1])) == 1:
            chain.append(kids(chain[-1])[0])
        forks = kids(chain[-1])
        line: list[Token] = []
        prefix = first
        for i, t in enumerate(token(x) for x in chain):
            fork_point = i == len(chain) - 1 and len(forks) > 1
            if line and (t.loop or fork_point or len(prefix) + body(line + [t])[1] > width):
                emit(prefix, cont, line)
                line, prefix = [], cont
            line.append(t)
            if t.notes or t.loop or t.draft:
                emit(prefix, cont, line)
                line, prefix = [], cont
        if line:
            emit(prefix, cont, line)
        for i, k in enumerate(forks):
            last = i == len(forks) - 1
            run(k, cont + st.g["last" if last else "fork"], cont + ("   " if last else st.g["pipe"]))

    seed_notes = [n.render() for n in notes.get(SEED, [])]
    lines.append("seed" + (SEP + SEP.join(seed_notes) if seed_notes else ""))
    top = kids(SEED)
    for i, k in enumerate(top):
        if len(top) == 1:
            run(k, st.g["only"], "  ")
        else:
            last = i == len(top) - 1
            run(k, st.g["last" if last else "fork"], "   " if last else st.g["pipe"])
    if header_pub:
        lines.insert(0, f"published (whole document): {', '.join(sorted(set(header_pub)))}")
    if any(c for c in calls.values()):
        lines.append(st("calls", "(n) = model calls the step's run records; full version names: dockitchen status"))
    return lines


# ---- the three outputs -----------------------------------------------------------------------------------------

def text_tree(doc: str, ascii_only: bool = False, colour: bool = False, width: int = 100) -> str:
    st = Styler(ASCII if ascii_only else UNICODE, colour)
    return "\n".join([f"{doc}  ({_template(doc)})", *_tree(doc, st, width)]) + "\n"


def mermaid(doc: str) -> str:
    """What `dockitchen graph` writes to graph.md, without writing it."""
    from dockitchen.engine.cli import _graph, _stale, _unreproducible
    from dockitchen.engine.graph import render_mermaid
    from dockitchen.engine.steps import get_current
    g = _graph(doc)
    return render_mermaid(g, get_current(doc), _stale(doc, g), _unreproducible(g))


_SHIM = """
<script>/* dockitchen view --open: data.json inlined, so the page works from a file:// URL */
window.__DK_VIEW_DATA__ = %s;
(function () { const f = window.fetch;
  window.fetch = function (u, o) {
    if (String(u).split('?')[0] === 'data.json') return Promise.resolve(new Response(JSON.stringify(window.__DK_VIEW_DATA__), {headers: {'Content-Type': 'application/json'}}));
    return f ? f.apply(this, arguments) : Promise.reject(new Error('no fetch'));
  }; })();
</script>"""


def build_page(doc: str) -> Path:
    """The flow canvas page (flow_canvas.build, the same page the canvases use) in <temp>/dockitchen-view/<doc>/,
    replaced on each run so old pages do not pile up: index.html, data.json and the images the drafts show, under the
    same relative paths. Nothing is written in the workspace."""
    from dockitchen import flow_canvas as fc
    from dockitchen.engine.config import doc_paths
    from dockitchen.library import page_html
    data = fc.build(doc)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", doc):
        raise ValueError(f"not a document name: {doc!r}")
    out = Path(tempfile.gettempdir()) / "dockitchen-view" / doc
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    blob = json.dumps(data, ensure_ascii=False)
    (out / "data.json").write_text(blob)
    title = fc.TITLE_TAG
    inline = blob.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    (out / "index.html").write_text(page_html(fc.HERE / "flow_canvas.html").replace(
        title, f"<title>{fc.page_title(doc)}</title>" + _SHIM % inline, 1))
    root = doc_paths(doc).root.resolve()
    for m in set(re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", blob)):
        f = (root / m).resolve()
        if root in f.parents and f.is_file() and not re.match(r"[a-z]+:", m):
            dest = (out / m).resolve()
            if out.resolve() in dest.parents:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, dest)
    return out / "index.html"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen view",
                                 description="Show a document's step graph (read-only): a text tree, the Mermaid "
                                             "text, or the flow canvas page opened from a temp folder.")
    ap.add_argument("doc")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--open", action="store_true",
                     help="build the flow canvas page in <temp>/dockitchen-view/<doc>/ and open it in the browser")
    how.add_argument("--mermaid", action="store_true", help="print the Mermaid text graph.md holds (writes nothing)")
    ap.add_argument("--ascii", action="store_true", help="plain ASCII lines and marks")
    a = ap.parse_args(argv)
    from dockitchen.engine.cli import BadInput, _require_doc
    try:
        _require_doc(a.doc)
        if a.mermaid:
            sys.stdout.write(mermaid(a.doc))
        elif a.open:
            page = build_page(a.doc)
            webbrowser.open(page.as_uri())
            print(page)
        else:
            tty = sys.stdout.isatty()
            width = shutil.get_terminal_size((100, 24)).columns if tty else 100
            sys.stdout.write(text_tree(a.doc, a.ascii, tty and not os.environ.get("NO_COLOR"), max(width, 60)))
    except (BadInput, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0
