"""Step 2.1: author/time ids for new steps and runs (engine/ids.py). Old `sNNN` ids keep working beside new
`s<yymmddHHMMSS>-<user>` ids, in one order everywhere (Review Focus 3)."""
import contextlib
import datetime as dt
import io
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen.engine import ids
from dockitchen.engine.config import doc_paths
from dockitchen.engine.graph import Graph
from dockitchen.engine.steps import Step, list_steps, load_step, new_step_path, next_step_id, save_step

PKG = Path(__file__).resolve().parent.parent / "src" / "dockitchen"
GIL, CHRIS = "s261211142233-gil", "s261211142234-chris"
MIXED = ["s014", "s015", GIL, CHRIS]
AT = dt.datetime(2026, 12, 11, 14, 22, 33, tzinfo=dt.timezone.utc)


@pytest.fixture
def doc(tmp_doc, tmp_workspace, monkeypatch):
    tmp_workspace(defaults={"voice": "writers/house"})
    monkeypatch.setenv("DOCKITCHEN_USER", "gil")
    monkeypatch.delenv("DOCKITCHEN_REQUESTED_BY", raising=False)
    doc_paths(tmp_doc).state_file.write_text("")         # a document the commands accept
    return tmp_doc


def write_step(doc, sid, after="seed", action="revise", slug="x"):
    """A step file as a person or an older version wrote it (old ids: no `by`)."""
    p = new_step_path(doc, sid, slug)
    p.write_text(f"---\nid: {sid}\nafter: {after}\naction: {action}\n---\nDo {sid}.\n")
    return p


def mixed(doc, chain=False):
    """seed, s014, s015, s261211142233-gil, s261211142234-chris, written in a shuffled file order."""
    prev = "seed"
    for sid in (CHRIS, "s015", GIL, "s014") if not chain else MIXED:
        write_step(doc, sid, after=prev if chain else "seed")
        if chain:
            prev = sid


# ---- the id forms -------------------------------------------------------------------------------------------

def test_new_id_format(doc):
    sid = ids.new_step_id(doc, now=AT)
    assert sid == GIL and re.fullmatch(ids.STEP_RE, sid)
    assert ids.new_step_id(doc, user="Chris Bergh!", now=AT) == "s261211142233-chrisbergh"     # normalized
    # local time is turned into UTC
    local = AT.astimezone(dt.timezone(dt.timedelta(hours=-5)))
    assert ids.new_step_id(doc, now=local) == GIL


def test_same_second_no_collision(doc):
    made = []
    for _ in range(3):
        sid = ids.new_step_id(doc, now=AT)
        save_step(Step(id=sid, after="seed", action="revise", path=new_step_path(doc, sid, "x")))
        made.append(sid)
    assert made == [GIL, "s261211142234-gil", "s261211142235-gil"]
    # another person in that same second sorts after every step already there, never before
    other = ids.new_step_id(doc, user="chris", now=AT)
    assert other not in made and ids.order_key(other) > ids.order_key(made[-1])
    # a clock behind the newest step still gives an id after it
    assert ids.order_key(ids.new_step_id(doc, now=AT - dt.timedelta(hours=1))) > ids.order_key(made[-1])


def test_order_key_forms():
    assert ids.sort_ids(["s1000", CHRIS, "seed", "s999", GIL, "s014", "weird"]) == \
        ["seed", "s014", "s999", "s1000", GIL, CHRIS, "weird"]


# ---- one order everywhere -----------------------------------------------------------------------------------

def test_mixed_order(doc):
    mixed(doc)
    assert [s.id for s in list_steps(doc)] == MIXED
    assert Graph.from_steps(list_steps(doc)).order() == MIXED          # siblings: in creation order
    from dockitchen.engine.steps import get_current
    assert get_current(doc) == CHRIS                                   # no current: the latest step
    from dockitchen.engine.template_cli import _last_step
    assert _last_step(doc) == CHRIS
    from dockitchen.engine.cli import main
    assert main(["checkout", doc, GIL]) == 0 and get_current(doc) == GIL
    assert main(["checkout", doc, "s015"]) == 0 and get_current(doc) == "s015"
    from dockitchen import view
    tree = view.text_tree(doc, ascii_only=True, width=200)
    assert [m.group(0) for m in re.finditer(ids.STEP_RE, tree)] == MIXED
    assert ids.labels(doc) == {"s014": "1", "s015": "2", GIL: "3", CHRIS: "4"}


def test_mixed_chain_order_and_canvas(doc):
    """A chain seed -> s014 -> s015 -> gil -> chris: graph, the canvas's loop groups and stepOf agree."""
    mixed(doc, chain=True)
    assert Graph.from_steps(list_steps(doc)).order() == MIXED
    for sid in MIXED:
        assert ids.step_of(f"{sid}-writing-editor-out") == sid and ids.step_of(f"{sid}-pick") == sid
    assert ids.step_of("publish") is None and ids.step_of("pending-s014") is None


def test_meta_pick_refs_take_hyphenated_reviewers():
    """Ruling T2-b: a reviewer without a short label is named by its file name, hyphens and all."""
    from dockitchen.flow_canvas import POINT_REF
    assert POINT_REF.findall("skeptical-data-engineer 3, editor 2") == [("skeptical-data-engineer", "3"), ("editor", "2")]


def test_applies_to_seed_adoption():
    from dockitchen.engine.templates_lib import Snapshot
    seed = Snapshot(template={}, source={"adopted_after": "seed"}, destinations=[], files={})
    assert all(seed.applies_to(s) for s in MIXED) and not seed.applies_to("seed")
    late = Snapshot(template={}, source={"adopted_after": "s010"}, destinations=[], files={})
    assert not late.applies_to("s009") and not late.applies_to("s010")
    assert late.applies_to("s014") and late.applies_to(GIL)
    newer = Snapshot(template={}, source={"adopted_after": GIL}, destinations=[], files={})
    assert not newer.applies_to("s999") and not newer.applies_to(GIL) and newer.applies_to(CHRIS)
    legacy = Snapshot(template={}, source={"adopted_after": "seed", "legacy": True}, destinations=[], files={})
    assert not legacy.applies_to(CHRIS)


def test_stopped_message_keeps_suffix(doc, capsys):
    """cli._print_branch_recovery names the step that stopped, its whole new id (not s261 cut at three digits)."""
    from types import SimpleNamespace

    from dockitchen.engine import cli
    write_step(doc, "s014")
    for sid in (GIL, CHRIS):
        p = new_step_path(doc, sid, "branch")
        p.write_text(f"---\nid: {sid}\nafter: s014\naction: revise\nbranch: s014\n---\nx\n")
    plan = SimpleNamespace(versions=[SimpleNamespace(name="a"), SimpleNamespace(name="b")], ceiling=9)
    res = {"versions": {}, "error": f"step {GIL} stopped (output-error): bad"}
    cli._print_branch_recovery(doc, "s014", plan, res, "branch demo s014 --resume --yes", template=True)
    out = capsys.readouterr().out
    assert f"fix what stopped {GIL}, then `run {doc} {GIL}" in out


def test_run_ids_mixed(doc):
    from dockitchen.engine import store
    from dockitchen.engine.cli import BadInput, _parse_ref, _run_dir
    runs = doc_paths(doc).build / "s014" / "runs"
    for name in ("001", "002"):
        (runs / name).mkdir(parents=True)
    new = ids.new_run_id(doc, "s014", user="chris", now=AT)
    assert new == "3-chris-261211142233"
    (runs / new).mkdir()
    made = store.new_run(doc, "s014")
    assert made.name.startswith("4-gil-")
    from dockitchen.flow_canvas import attempt, runs_of
    assert [p.name for p in runs_of(doc_paths(doc).build / "s014")] == ["001", "002", new, made.name]
    assert [attempt(p.name) for p in runs_of(doc_paths(doc).build / "s014")] == [f"attempt {n}" for n in (1, 2, 3, 4)]
    assert _parse_ref(f"s014@{new}") == ("s014", new)
    assert _parse_ref(f"{GIL}@3-chris-261211142233") == (GIL, new)
    assert _parse_ref("s014@2") == ("s014", "002")
    assert _run_dir(doc, f"s014@{new}") == runs / new
    assert _run_dir(doc, "s014@3") == runs / new                # a number finds the new run with it
    assert _run_dir(doc, "s014@002") == runs / "002"
    with pytest.raises(BadInput):
        _parse_ref("s014@three")


def test_sapling_reuses_the_oldest_prior_review(tmp_path):
    """T7-m3: earlier Sapling reviews are tried oldest first, in step-id then run order (not by name), so
    `reused_from` names the first run that made the answer: `s999` before `s1000`, old ids before new, run 9 before 10."""
    import json

    from dockitchen.engine import runner, sapling
    from dockitchen.engine.document import Document
    build = tmp_path / "build"
    made = ["s999/9-chris-261211142233", "s1000/001", f"{GIL}/9-gil-261211142234", f"{GIL}/10-gil-261211142235"]
    text = "Your partner's CSV arrived broken and nobody saw it until the report was wrong."
    doc = Document.parse(f"# T\n\n{text}\n")
    params = sapling.params_from("min_chars: 10")
    h = sapling.request_hash(sapling.plain_text(doc)[0], params)
    for rel in reversed(made):          # written newest first: the order must not come from the file system
        f = build / rel.split("/")[0] / "runs" / rel.split("/")[1] / "reviews" / "sapling.json"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps({"request_hash": h, "response": {"score": 0.5, "sentence_scores": []}}))
    prior = runner.prior_reviews(build, "sapling")
    assert [f"{p.parents[3].name}/{p.parents[1].name}" for p in prior] == made
    _, rec, _ = sapling.review(doc, "min_chars: 10", prior, key="")
    assert rec["reused_from"] == "s999/9-chris-261211142233"


def test_publish_process_new_ids(doc, tmp_path, monkeypatch):
    """`publish-queue process` adds the publish step (here with a new id) and finds it in `add --json`'s `step`."""
    from dockitchen import publish_queue as pq
    from dockitchen.cli import main
    write_step(doc, "s014", action="draft")
    write_step(doc, "s015", after="s014")
    req = doc_paths(doc).root / "publish_requests" / "20261211-142233-blog.yaml"
    req.parent.mkdir()
    req.write_text(yaml.safe_dump({"doc": doc, "target": "blog", "settings": {}, "asked_by_person": True,
                                   "status": "pending"}))
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {})})
    monkeypatch.setattr(pq, "resolve", lambda *a, **k: {"publisher": "fake-publisher", "settings": {"slug": doc}})
    monkeypatch.setattr(pq, "_root", lambda: tmp_path)
    published, real_run = [], subprocess.run

    def fake_run(argv, **kw):
        if argv[:3] != pq.WRITER:
            return real_run(argv, **kw)
        cmd = argv[3:]
        if cmd[0] == "add":            # the real `add --json`, in this process: its object names the new step
            assert cmd[-1] == "--json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = main(cmd)
            return subprocess.CompletedProcess(argv, code, buf.getvalue(), "")
        if cmd[0] == "publish":        # the fake publisher
            published.append(cmd[2])
            return subprocess.CompletedProcess(argv, 0, json.dumps({"code": 0, "record": {"path": "x.md"}}), "")
        raise AssertionError(cmd)

    monkeypatch.setattr(pq.subprocess, "run", fake_run)
    out = pq.process_one(req)
    pub = [s.id for s in list_steps(doc) if s.action == "publish"]
    assert len(pub) == 1 and ids.is_new_id(pub[0]) and pub[0].endswith("-gil")
    assert out["status"] == "done" and out["step"] == pub[0] and published == pub
    assert yaml.safe_load(req.read_text())["step"] == pub[0]


def test_js_step_re_matches_python():
    page = (PKG / "flow_canvas.html").read_text()
    m = re.search(r"const STEP_RE = /\^\((.+?)\)-/;", page)
    assert m and m.group(1) == ids.STEP_RE
    like = re.search(r"STEP_LIKE = /\^\((.+?)\|seed\)\$/", page)
    assert like and like.group(1) == ids.STEP_RE
    from dockitchen.engine.branches import STEP_LIKE
    assert STEP_LIKE.pattern == f"^({ids.STEP_RE}|seed)$"
    js = re.compile(m.group(1).replace("\\d", r"\d"))
    for sid in MIXED:
        assert js.fullmatch(sid) and re.fullmatch(ids.STEP_RE, sid)


def test_labels_stable_after_branch(doc):
    """I14: labels are creation order, not graph order: a step added under an earlier branch renumbers nothing."""
    write_step(doc, "s001", action="draft")
    write_step(doc, "s002", after="s001")
    write_step(doc, "s003", after="s001")          # s001 has two children: s002 and s003
    write_step(doc, "s004", after="s003")
    before = ids.labels(doc)
    sid = next_step_id(doc)
    save_step(Step(id=sid, after="s002", action="revise", path=new_step_path(doc, sid, "x")))
    after = ids.labels(doc)
    assert {k: after[k] for k in before} == before and after[sid] == "5"
    order = Graph.from_steps(list_steps(doc)).order()
    assert order.index(sid) < order.index("s003")   # graph order did move it ahead of s003; its label did not


def test_by_field_only_on_new_steps(doc, monkeypatch):
    sid = next_step_id(doc)
    save_step(Step(id=sid, after="seed", action="draft", path=new_step_path(doc, sid, "draft")))
    assert load_step(new_step_path(doc, sid, "draft")).extra["by"] == "gil"
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Chris")
    sid2 = next_step_id(doc)
    save_step(Step(id=sid2, after=sid, action="revise", path=new_step_path(doc, sid2, "x")))
    assert "by: gil (for Chris)" in new_step_path(doc, sid2, "x").read_text()
    old = Step(id="s016", after="seed", action="revise", path=new_step_path(doc, "s016", "x"))
    save_step(old)
    assert "by" not in load_step(old.path).extra and "by:" not in old.path.read_text()


def test_old_step_text_untouched(doc):
    files = {sid: write_step(doc, sid, after=prev) for sid, prev in (("s014", "seed"), ("s015", "s014"))}
    texts = {sid: p.read_bytes() for sid, p in files.items()}
    state = doc_paths(doc).state_file
    state.write_text("current: s015\nlast_step_id: s015\n")
    sid = next_step_id(doc)
    save_step(Step(id=sid, after="s015", action="revise", path=new_step_path(doc, sid, "x")))
    Graph.from_steps(list_steps(doc)).order()
    assert {k: p.read_bytes() for k, p in files.items()} == texts
    assert sorted(p.name for p in doc_paths(doc).steps_dir.iterdir()) == \
        ["s014-x.md", "s015-x.md", f"{sid}-x.md"]               # nothing renamed
    assert state.read_text() == "current: s015\nlast_step_id: s015\n"     # last_step_id no longer written


# ---- nothing else parses ids ---------------------------------------------------------------------------------

OLD_ID = re.compile(r"s\\d\{3\}|s0\*\(\\d|s\(\\d\+\)|padStart\(3")


def test_no_old_id_regex():
    """Every step id parse is engine/ids.py (and its tested twin in flow_canvas.html): no `s\\d{3}`-style regex and
    no `isdigit()` on run names anywhere else in the package."""
    bad = []
    for f in sorted(PKG.rglob("*")):
        if f.suffix not in (".py", ".html", ".js") or f.name == "ids.py" or "__pycache__" in f.parts:
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if OLD_ID.search(line) or (".isdigit()" in line and "run" in line.lower()):
                bad.append(f"{f.relative_to(PKG)}:{n}: {line.strip()[:100]}")
    assert not bad, "\n".join(bad)


def test_publish_process_passes_each_requests_requested_by(doc, tmp_path, monkeypatch):
    """Step 2.1 Task 13: one `process` run handles several requests, so the server minion cannot set who asked; each
    request's `add` and `publish` run with $DOCKITCHEN_REQUESTED_BY = that record's `requested_by`."""
    from dockitchen import publish_queue as pq
    write_step(doc, "s001", action="draft")
    reqs = doc_paths(doc).root / "publish_requests"
    reqs.mkdir()
    for n, who in (("1", "Gil Benghiat"), ("2", "Chris Bergh"), ("3", "")):
        (reqs / f"2026121{n}-000000-blog.yaml").write_text(yaml.safe_dump(
            {"doc": doc, "target": "blog", "settings": {}, "status": "pending", "requested_by": who,
             "asked_by_person": True}))
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {})})
    monkeypatch.setattr(pq, "resolve", lambda *a, **k: {"publisher": "fake-publisher", "settings": {"slug": doc}})
    monkeypatch.setattr(pq, "_root", lambda: tmp_path)
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "the caller")
    seen = []

    def fake_run(argv, **kw):
        seen.append((argv[3], kw["env"].get("DOCKITCHEN_REQUESTED_BY")))
        out = json.dumps({"code": 0, "step": "s261211000000-gil"} if argv[3] == "add" else
                         {"code": 0, "record": {"path": "x.md"}})
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(pq.subprocess, "run", fake_run)
    for f in sorted(reqs.glob("*.yaml")):
        assert pq.process_one(f)["status"] == "done"
    assert seen == [("add", "Gil Benghiat"), ("publish", "Gil Benghiat"), ("add", "Chris Bergh"),
                    ("publish", "Chris Bergh"), ("add", "the caller"), ("publish", "the caller")]
