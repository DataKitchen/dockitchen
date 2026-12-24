"""0.2.2: the read caches behind the app's pages (engine/memo.py, the DocState cache in app/docstate.py).

A perf guard that counts work, not wall time: on a synthetic workspace with many documents and steps, one canvas build
loads each step file a bounded number of times and a second build of unchanged files parses no YAML again. And
staleness: a changed step, heads.yaml, published.json or comment shows on the next call, also when the file is
rewritten in the same clock tick with the same size, and the parsed-YAML cache never hands out shared objects.
"""
from __future__ import annotations

import json
import os
import sys
import threading

import pytest

from dockitchen.app import docstate
from dockitchen.engine import memo, steps

DOCS, STEPS = 4, 12


def _make_doc(name: str, n_steps: int) -> None:
    from engine_helpers import SAMPLE, add
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import set_current
    from dockitchen.engine.store import commit_run, new_run
    p = doc_paths(name)
    p.steps_dir.mkdir(parents=True)
    p.code_dir.mkdir(parents=True)
    p.seed.write_text("# Seed\n")
    p.state_file.write_text("default_model: claude-sonnet-5-5\n")
    prev = "seed"
    for i in range(1, n_steps + 1):
        sid = f"s{i:03d}"
        add(name, sid, body=f"Step {i}.\n", after=prev, action="draft" if i == 1 else "revise")
        run = new_run(name, sid)
        (run / "document.md").write_text(SAMPLE.replace("ten minutes", f"{i} minutes"))
        commit_run(name, sid, run, {})
        prev = sid
    set_current(name, prev)


@pytest.fixture
def ws(engine_env, monkeypatch, tmp_path):
    import shutil
    from engine_helpers import PERSONAS
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    shutil.copytree(PERSONAS, tmp_path / "personas")
    names = [f"doc{i}" for i in range(DOCS)]
    for name in names:
        _make_doc(name, STEPS)
    docstate.clear_cache()
    # Files written just now may be kept (the racy window has its own test). Not 0: Python 3.12's clock on Windows
    # moves in ticks of about 15 ms and may read a little behind a file's mtime, so a file written just now can look
    # newer than "now".
    monkeypatch.setattr(docstate, "RACY_NS", -10**9)
    return names


@pytest.fixture
def counted(monkeypatch):
    calls = {"load_step": 0}
    real = steps.load_step

    def load_step(path):
        calls["load_step"] += 1
        return real(path)
    monkeypatch.setattr(steps, "load_step", load_step)
    return calls


def test_one_build_loads_each_step_a_bounded_number_of_times(ws, counted):
    from dockitchen import flow_canvas
    before = counted["load_step"]
    flow_canvas.build(ws[0])
    # 0.2.1 loaded every step file hundreds of times per build (list_steps from every helper); now the folder is read
    # once per build, plus a few single-step reads
    assert counted["load_step"] - before <= 3 * STEPS


def test_unchanged_files_parse_no_yaml_again(ws):
    from dockitchen import flow_canvas
    flow_canvas.build(ws[1])
    parsed = memo.stats()["parse"]
    flow_canvas.build(ws[1])
    assert memo.stats()["parse"] == parsed


def test_listing_is_bounded_and_then_served_from_the_cache(ws, counted):
    from dockitchen.app.api import documents
    first = counted["load_step"]
    rows = documents.listing()["documents"]
    assert {r["doc"] for r in rows} >= set(ws)
    assert counted["load_step"] - first <= 3 * STEPS * DOCS
    again = counted["load_step"]
    assert documents.listing()["documents"] == rows
    assert counted["load_step"] == again          # every state came from the cache: no step read


def test_light_build_matches_build(ws):
    from dockitchen import flow_canvas
    for name in ws:
        full, light = flow_canvas.build(name), flow_canvas.light(name)
        for k in ("doc", "title", "labels", "timeline", "current"):
            assert light[k] == full[k], k
        full_ids = [n["id"] for n in full["nodes"]]
        assert [n["id"] for n in light["nodes"]] == full_ids[:len(light["nodes"])]


# ---------- staleness ----------

def _state(doc: str) -> dict:
    return docstate.as_json(docstate.state(doc, live_jobs=[]))


def _same_tick(path, text: str) -> None:
    """Rewrite `path` with `text` (same size) and put its mtime back: a write the mtime cannot tell apart."""
    if sys.platform == "win32":
        # Windows has no change time (st_ctime is when the file was made) and a folder listing no inode: nothing a
        # listing reads tells this write apart, so DocKitchen relies on the racy window (RACY_NS) there
        pytest.skip("a same-size rewrite with its mtime put back is invisible to a listing on Windows")
    st = os.stat(path)
    path.write_text(text)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert os.stat(path).st_mtime_ns == st.st_mtime_ns and os.stat(path).st_size == st.st_size


def test_step_file_change_shows(ws):
    from dockitchen.engine.config import doc_paths
    doc = ws[0]
    s = _state(doc)
    assert s["last_step"]["label"].endswith("Revise")
    f = next(doc_paths(doc).steps_dir.glob(f"s{STEPS:03d}-*.md"))
    text = f.read_text()
    _same_tick(f, text.replace("action: revise", "action: rewrit"))
    assert _state(doc)["last_step"]["label"].endswith("rewrit")


def test_heads_change_shows(ws):
    from dockitchen.engine import heads
    doc = ws[1]
    assert _state(doc)["last_step"]["id"] == f"s{STEPS:03d}"
    heads.set_main(doc, "s002")
    s = _state(doc)
    assert s["last_step"]["id"] == "s002"
    p = heads.path(doc)
    _same_tick(p, p.read_text().replace("s002", "s003"))
    assert _state(doc)["last_step"]["id"] == "s003"


def test_published_change_shows(ws):
    import json
    from dockitchen.engine.config import doc_paths
    doc = ws[2]
    assert _state(doc)["published"] is None
    f = doc_paths(doc).root / "published.json"
    rec = {"page": {"step": f"s{STEPS:03d}", "at": "2026-12-14T10:00:00", "url": "https://a.example/x"}}
    f.write_text(json.dumps(rec))
    s = _state(doc)
    assert s["published"]["url"] == "https://a.example/x"
    _same_tick(f, f.read_text().replace("a.example", "b.example"))
    assert _state(doc)["published"]["url"] == "https://b.example/x"


def test_comment_change_shows_on_the_template_page(ws):
    from dockitchen.app.api import templates
    from dockitchen import comments
    doc = ws[3]
    assert templates._documents([{"doc": doc, "version": 1}])[1] == []
    c = comments._build(doc, "Too long.")
    p = comments.path(doc, c.id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(comments.dumps(c))
    _, notes = templates._documents([{"doc": doc, "version": 1}])
    assert [n["body"] for n in notes] == ["Too long."]
    _same_tick(p, p.read_text().replace("Too long.", "Too short"))
    _, notes = templates._documents([{"doc": doc, "version": 1}])
    assert [n["body"] for n in notes] == ["Too short"]


def test_a_running_job_is_part_of_the_key(ws):
    doc = ws[0]
    assert _state(doc)["key"] != "running"
    job = {"doc": doc, "status": "running", "tool": "review", "id": "j1"}
    assert docstate.as_json(docstate.state(doc, live_jobs=[job]))["word"] == "Review running"
    assert _state(doc)["key"] != "running"


def test_racy_window_keeps_nothing_fresh(ws, monkeypatch):
    monkeypatch.setattr(docstate, "RACY_NS", 3600 * 10**9)      # every file is "just written"
    docstate.clear_cache()
    _state(ws[0])
    assert not docstate._cache


def test_cached_state_is_a_copy(ws):
    doc = ws[0]
    s = docstate.state(doc, live_jobs=[])
    s.versions.append({"name": "x"})
    s.title = "changed by a caller"
    again = docstate.state(doc, live_jobs=[])
    assert again.title != "changed by a caller" and {"name": "x"} not in again.versions


def test_yaml_cache_hands_out_copies():
    text = "a: [1, 2]\nb: {c: d}\n"
    one = memo.safe_load(text)
    one["a"].append(3)
    one["b"]["c"] = "changed"
    assert memo.safe_load(text) == {"a": [1, 2], "b": {"c": "d"}}


def test_yaml_cache_does_not_keep_errors():
    import yaml
    for _ in range(2):
        with pytest.raises(yaml.YAMLError):
            memo.safe_load("a: [unclosed")


def test_list_steps_in_a_scope_reads_once_and_hands_out_copies(ws, counted):
    with memo.scope():
        one = steps.list_steps(ws[0])
        n = counted["load_step"]
        one[0].extra["mutated"] = True
        one[0].body = "changed"
        two = steps.list_steps(ws[0])
        assert counted["load_step"] == n
        assert "mutated" not in two[0].extra and two[0].body != "changed"
        steps.save_step(two[0])         # a write inside the scope drops the memo
        steps.list_steps(ws[0])
        assert counted["load_step"] > n
    before = counted["load_step"]
    steps.list_steps(ws[0])
    steps.list_steps(ws[0])
    assert counted["load_step"] - before == 2 * STEPS        # outside a scope: read every time, as before


def test_scopes_belong_to_their_thread(ws):
    seen = {}

    def other():
        seen["memo"] = memo._memo.get()
    with memo.scope():
        memo.remember(("x",), lambda: 1)
        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert seen["memo"] is None and memo._memo.get() is None


def test_states_from_many_threads_agree(ws):
    want = {d: _state(d) for d in ws}
    docstate.clear_cache()
    got: dict = {}
    errors: list = []

    def worker(i):
        try:
            for d in ws:
                got.setdefault(d, []).append(_state(d))
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    for d in ws:
        assert all(s == want[d] for s in got[d])


def test_canvas_json_is_build_and_follows_changes(ws, counted):
    import json
    from dockitchen import flow_canvas
    from dockitchen.engine.config import doc_paths
    doc = ws[0]
    first = docstate.canvas_json(doc)
    assert json.loads(first) == json.loads(json.dumps(flow_canvas.build(doc), ensure_ascii=False))
    n = counted["load_step"]
    assert docstate.canvas_json(doc) == first and counted["load_step"] == n      # unchanged: not built again
    f = next(doc_paths(doc).steps_dir.glob("s002-*.md"))
    _same_tick(f, f.read_text().replace("Step 2.", "Step X."))
    assert "Step X." in docstate.canvas_json(doc).decode()


def test_canvas_step_memo_is_dropped_by_a_step_write(ws):
    from dockitchen import flow_canvas
    from dockitchen.engine.config import doc_paths
    doc = ws[1]
    root = doc_paths(doc).root
    with memo.scope():
        before = flow_canvas._all_steps(root)
        st = steps.list_steps(doc)[0]
        st.body = "Changed in the scope.\n"
        steps.save_step(st)
        assert flow_canvas._all_steps(root)[st.id]["body"] == "Changed in the scope."
        assert before[st.id]["body"] != "Changed in the scope."


def test_skipped_folders_are_not_signed(tmp_path):
    (tmp_path / "recipe").mkdir()
    (tmp_path / "recipe" / "seed.md").write_text("x")
    for name in docstate.SKIP:
        (tmp_path / name).mkdir()
        (tmp_path / name / "big").write_text("y")
    names = [e[0] for e in docstate._entries(tmp_path)[0]]
    assert "recipe/seed.md" in names
    assert not any(n.split("/")[0] in docstate.SKIP for n in names)


def test_every_folder_is_signed_when_a_listing_has_no_inodes(tmp_path, monkeypatch):
    """Windows: os.scandir's stat gives st_ino 0 (and st_dev 0) for every entry. Each folder is still walked, not only
    the first one met: a change under any of them shows."""
    import contextlib
    from types import SimpleNamespace
    for d in ("a", "b", "c/d"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "f.md").write_text("x")
    real = os.scandir

    class Entry:
        def __init__(self, e):
            self._e, self.name, self.path = e, e.name, e.path

        def is_dir(self, **kw):
            return self._e.is_dir(**kw)

        def stat(self, **kw):
            st = self._e.stat(**kw)
            return SimpleNamespace(st_size=st.st_size, st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns,
                                   st_ino=0, st_dev=0)

    @contextlib.contextmanager
    def scandir(d):
        with real(d) as it:
            yield [Entry(e) for e in it]
    monkeypatch.setattr(docstate.os, "scandir", scandir)
    names = {e[0] for e in docstate._entries(tmp_path)[0]}
    assert {"a/f.md", "b/f.md", "c/d/f.md"} <= names


def test_org_pack_file_change_shows(tmp_workspace, monkeypatch):
    """The pack's dockitchen.org.yaml (publish_labels, reviewer_labels, ...) is part of the signature: a same-size
    rewrite with its mtime put back still drops the kept state and canvas."""
    import yaml
    from dockitchen import flow_canvas, workspace
    root = tmp_workspace(docs="docs", org={"name": "acme", "path": "org/acme"})
    pack = root / "org" / "acme" / "dockitchen.org.yaml"
    pack.parent.mkdir(parents=True)
    pack.write_text(yaml.safe_dump({"name": "acme", "publish_labels": {"page": "Acme page"}}))
    d = root / "docs" / "brief"
    (d / "recipe" / "steps").mkdir(parents=True)
    (d / "recipe" / "seed.md").write_text("# Brief\n")
    (d / "state.yaml").write_text("default_model: claude-sonnet-5-5\n")
    workspace._load.cache_clear()
    monkeypatch.setattr(docstate, "RACY_NS", -10**9)         # as in `ws`
    docstate.clear_cache()
    calls = {"state": 0, "build": 0}
    real_state, real_build = docstate._state, flow_canvas.build

    def counting_state(*a, **k):
        calls["state"] += 1
        return real_state(*a, **k)

    def counting_build(*a, **k):
        calls["build"] += 1
        return real_build(*a, **k)
    monkeypatch.setattr(docstate, "_state", counting_state)
    monkeypatch.setattr(flow_canvas, "build", counting_build)
    for _ in range(2):
        docstate.state("brief", live_jobs=[])
        docstate.canvas_json("brief")
    assert calls == {"state": 1, "build": 1}        # kept
    _same_tick(pack, pack.read_text().replace("Acme page", "Acme Page"))
    workspace._load.cache_clear()
    docstate.state("brief", live_jobs=[])
    docstate.canvas_json("brief")
    assert calls == {"state": 2, "build": 2}        # the pack changed: both again



def test_zz_probe_two_builds_same(ws, monkeypatch):
    """TEMPORARY (W3 diagnosis, removed before merge): what changes between two canvas builds on Windows."""
    monkeypatch.setattr(docstate, "RACY_NS", 3600 * 10**9)
    sig0 = docstate._signature(ws[0], None, None)
    a = docstate.canvas_json(ws[0])
    sig1 = docstate._signature(ws[0], None, None)
    b = docstate.canvas_json(ws[0])
    sig2 = docstate._signature(ws[0], None, None)

    def flat(sig):
        ws_part, files = sig[1]
        out = {("doc", e[0]): e[1:] for e in files}
        for folder, entries in ws_part[1]:
            out.update({(folder, e[0]): e[1:] for e in entries})
        out[("env", "")] = ws_part[2]
        return out
    f0, f1, f2 = flat(sig0), flat(sig1), flat(sig2)
    first = {k: (f0.get(k), f1.get(k)) for k in set(f0) | set(f1) if f0.get(k) != f1.get(k)}
    assert not first and sig0[2] == sig1[2], ("the first build changed", first, sig0[2], sig1[2])
    changed = {k: (f1.get(k), f2.get(k)) for k in set(f1) | set(f2) if f1.get(k) != f2.get(k)}
    assert not changed and sig1[2] == sig2[2], (changed, sig1[2], sig2[2])
    ja, jb = json.loads(a), json.loads(b)
    assert ja == jb, [k for k in set(ja) | set(jb) if ja.get(k) != jb.get(k)]
    import time
    now = time.time_ns()
    top = sorted(((max(v[1], v[2]), k) for k, v in f1.items() if k[0] != "env" and isinstance(v, tuple) and len(v) >= 3),
                 reverse=True)[:5]
    assert sig1[2] < now + 10**9, ("newest", sig1[2], "now", now, top)
    if a != b:
        da, db = a.decode(), b.decode()
        i = next(i for i in range(min(len(da), len(db))) if da[i] != db[i])
        raise AssertionError(("bytes differ at", i, da[max(0, i - 300):i + 300], db[max(0, i - 300):i + 300]))
