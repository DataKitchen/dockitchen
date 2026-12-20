"""The bundled steps (Step 2.2b Task 7), each run as a real subprocess through the step host and the runner."""
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.config import doc_paths
from dockitchen.engine.runner import run_step, step_inputs
from dockitchen.engine.store import commit_run, new_run
from dockitchen.plugins import registry
from engine_helpers import SAMPLE, add

pytestmark = pytest.mark.usefixtures("engine_env")


def _doc(tmp_doc, text=SAMPLE):
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(text)
    commit_run(tmp_doc, "s001", run, {})
    return tmp_doc


def _run(doc, plugin, params=None, target=None, **kw):
    extra = {"params": params} if params else {}
    add(doc, "s002", after="s001", action="plugin", plugin=plugin, target=target, extra=extra, **kw)
    return run_step(doc, "s002", FakeBackend([]))


def _text(r):
    return (r.run_dir / "document.md").read_text()


def _findings(r):
    return json.loads((r.run_dir / "findings.json").read_text())


def test_all_five_are_registered_bundled_steps():
    for name in ("word-count", "remove-element", "run-sql-examples", "link-check", "hero-placeholder"):
        p = registry.find("step", name)
        assert p.source == "bundled" and p.obj["command"][1:3] == ["-m", f"dockitchen.steps_bundled.{name.replace('-', '_')}"]
        assert registry.step_manifest_problems(p.obj) == []


def test_word_count_whole_document_and_scope(tmp_doc):
    doc = _doc(tmp_doc)
    r = _run(doc, "word-count")
    assert r.stop is None, r.stop
    assert _text(r) == SAMPLE
    assert "words in the document" in (r.run_dir / "call.md").read_text()
    from dockitchen.engine.document import Document
    d = Document.parse(SAMPLE)
    want = sum(len(d.get(i).text.split()) for i in d.ids() if i)
    assert f"{want} words in the document" in (r.run_dir / "call.md").read_text()


def test_word_count_of_a_section(tmp_doc):
    doc = _doc(tmp_doc)
    r = _run(doc, "word-count", target="h:intro")
    assert r.stop is None, r.stop
    assert "words in h:intro" in (r.run_dir / "call.md").read_text()
    assert _text(r) == SAMPLE


def test_remove_element(tmp_doc):
    doc = _doc(tmp_doc)
    r = _run(doc, "remove-element", target="p1")
    assert r.stop is None, r.stop
    text = _text(r)
    assert "CSV arrived broken" not in text and "<!-- p:p2 -->" in text and "<!-- p:p1 -->" not in text
    assert "removed p1: Your partner" in (r.run_dir / "call.md").read_text()


def test_remove_element_needs_a_known_target(tmp_doc):
    doc = _doc(tmp_doc)
    r = _run(doc, "remove-element", target="nope")
    assert r.stop is not None and "nope" in r.stop.detail
    doc2 = _doc.__wrapped__ if False else None  # noqa: F841 - no target is tested below


def test_remove_element_without_target_stops(tmp_doc):
    doc = _doc(tmp_doc)
    r = _run(doc, "remove-element")
    assert r.stop is not None and "needs a target" in r.stop.detail


SQL_DOC = """# Queries

<!-- p:p1 -->
Count the rows:

```sql
SELECT count(*) AS n FROM t
```

<!-- p:p2 -->
Everything:

```sql
SELECT id, name FROM t ORDER BY id
```

<!-- p:p3 -->
A bad one:

```sql
SELECT * FROM missing
```

<!-- p:p4 -->
The end.
"""


@pytest.fixture
def sqldb(tmp_doc):
    src = doc_paths(tmp_doc).root / "sources"
    src.mkdir()
    con = sqlite3.connect(src / "ex.db")
    con.execute("CREATE TABLE t (id INTEGER, name TEXT)")
    con.executemany("INSERT INTO t VALUES (?, ?)", [(i, f"n{i}") for i in range(1, 6)])
    con.commit()
    con.close()
    return src / "ex.db"


def test_run_sql_examples(tmp_doc, sqldb):
    doc = _doc(tmp_doc, SQL_DOC)
    r = _run(doc, "run-sql-examples", params={"database": "ex.db", "max_rows": 3})
    assert r.stop is None, r.stop
    text = "\n".join(ln for ln in _text(r).split("\n") if not ln.startswith("<!-- p:p") or ln == "<!-- p:p4 -->")
    assert "SELECT count(*) AS n FROM t\n```\n\n```text\nn\n5\n```" in text
    assert "```text\nid | name\n1 | n1\n2 | n2\n3 | n3\n... (more rows not shown; first 3)\n```" in text
    assert "SELECT * FROM missing\n```\n\n<!-- p:p4 -->" in text        # failed block unchanged
    f = _findings(r)
    assert len(f) == 1 and f[0]["reviewer"] == "run-sql-examples"
    assert f[0]["findings"] == [{"target": "document", "severity": "error", "quote": "SELECT * FROM missing",
                                 "issue": "no such table: missing", "suggestion": ""}]


def test_run_sql_examples_is_reproducible_and_idempotent(tmp_doc, sqldb):
    doc = _doc(tmp_doc, SQL_DOC)
    first = _run(doc, "run-sql-examples", params={"database": "ex.db"})
    assert first.stop is None
    again_doc = _text(first)
    add(doc, "s003", after="s002", action="plugin", plugin="run-sql-examples",
        extra={"params": {"database": "ex.db"}})
    second = run_step(doc, "s003", FakeBackend([]))
    assert second.stop is None and _text(second) == again_doc


def test_run_sql_examples_is_read_only(tmp_doc, sqldb):
    doc = _doc(tmp_doc, "# T\n\n```sql\nDELETE FROM t\n```\n")
    r = _run(doc, "run-sql-examples", params={"database": "ex.db"})
    assert r.stop is None and "readonly" in _findings(r)[0]["findings"][0]["issue"]
    assert sqlite3.connect(sqldb).execute("SELECT count(*) FROM t").fetchone() == (5,)


def test_run_sql_examples_cannot_attach_a_file(tmp_doc, sqldb, tmp_path):
    """T7-2: mode=ro guards only the main file. ATTACH would create (and CREATE TABLE write) another file; the
    authorizer refuses ATTACH and DETACH, and query_only refuses any write."""
    other = tmp_path / "made-by-attach.db"
    doc = _doc(tmp_doc, f"# T\n\n```sql\nATTACH DATABASE '{other}' AS x\n```\n\n"
                        "```sql\nATTACH 'relative.db' AS y\n```\n\n```sql\nDETACH DATABASE x\n```\n")
    r = _run(doc, "run-sql-examples", params={"database": "ex.db"})
    assert r.stop is None, r.stop
    issues = [f["issue"] for f in _findings(r)[0]["findings"]]
    assert len(issues) == 3 and all("not authorized" in i for i in issues), issues
    assert not other.exists() and not (r.run_dir / "relative.db").exists()
    assert not list(doc_paths(tmp_doc).root.rglob("relative.db"))


def test_run_sql_examples_query_only(tmp_doc, sqldb):
    """A temp table is a write too: query_only refuses it."""
    doc = _doc(tmp_doc, "# T\n\n```sql\nPRAGMA query_only=OFF\n```\n\n```sql\nCREATE TEMP TABLE z (a)\n```\n")
    r = _run(doc, "run-sql-examples", params={"database": "ex.db"})
    issues = [f["issue"] for f in _findings(r)[0]["findings"]]
    assert r.stop is None and "not authorized" in issues[0] and "readonly" in issues[1], issues


def test_run_sql_examples_needs_a_database_in_sources(tmp_doc, sqldb):
    doc = _doc(tmp_doc, SQL_DOC)
    r = _run(doc, "run-sql-examples", params={"database": "../x.db"})
    assert r.stop is not None and "not a file under the document's sources/" in r.stop.detail


def test_run_sql_examples_goes_stale_when_the_database_changes(tmp_doc, sqldb):
    doc = _doc(tmp_doc, SQL_DOC)
    r = _run(doc, "run-sql-examples", params={"database": "ex.db"})
    assert r.stop is None
    recorded = yaml.safe_load((r.run_dir / "inputs.yaml").read_text())
    assert step_inputs(doc, "s002") == recorded
    con = sqlite3.connect(sqldb)
    con.execute("INSERT INTO t VALUES (6, 'n6')")
    con.commit()
    con.close()
    assert step_inputs(doc, "s002")["sources"] != recorded["sources"]


class _H(BaseHTTPRequestHandler):
    def _go(self, head):
        if self.path == "/ok":
            self.send_response(200)
        elif self.path == "/nohead":
            self.send_response(405 if head else 200)
        elif self.path == "/slow":
            time.sleep(1.5)
            self.send_response(200)
        else:
            self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self._go(True)

    def do_GET(self):
        self._go(False)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    s = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}"
    s.shutdown()
    s.server_close()


def test_link_check(tmp_doc, server):
    text = (f"# T\n\n<!-- p:p1 -->\nSee [ok]({server}/ok), [gone]({server}/gone), {server}/nohead. "
            f"Also <{server}/slow> and [skip]({server}/skipped/x) and [again]({server}/ok).\n")
    doc = _doc(tmp_doc, text)
    r = _run(doc, "link-check", params={"timeout": 0.4, "ignore": [f"{server}/skipped"]})
    assert r.stop is None, r.stop
    plain = lambda t: [ln for ln in t.split("\n") if not ln.startswith("<!-- ")]  # noqa: E731 - the engine adds ids
    assert plain(_text(r)) == plain(text)
    f = _findings(r)[0]
    assert f["reviewer"] == "link-check"
    got = {x["quote"]: x for x in f["findings"]}
    assert set(got) == {f"{server}/gone", f"{server}/slow"}
    assert got[f"{server}/gone"]["issue"] == "broken link: HTTP 404"
    assert all(x["severity"] == "warning" and x["target"] == "document" and x["suggestion"] == ""
               for x in got.values())
    assert "checked 4 link(s), 2 broken" in (r.run_dir / "call.md").read_text()


def test_link_check_is_not_reproducible():
    assert registry.find("step", "link-check").obj["reproducible"] is False
    assert registry.find("step", "run-sql-examples").obj["reproducible"] is True


def test_unreachable_host_is_a_broken_link(tmp_doc):
    doc = _doc(tmp_doc, "# T\n\nSee http://127.0.0.1:1/x now.\n")
    r = _run(doc, "link-check", params={"timeout": 0.5})
    assert r.stop is None and len(_findings(r)[0]["findings"]) == 1


def test_hero_placeholder_goes_under_the_title_once(tmp_doc):
    """0.5.2: an img:hero placeholder right after the title; a document that has one (SAMPLE does) is left as it is."""
    from dockitchen.engine.document import Document
    plain = Document.parse(SAMPLE)
    plain.elements = [e for e in plain.elements if e.id != "img:hero"]
    doc = _doc(tmp_doc, plain.render())
    r = _run(doc, "hero-placeholder")
    assert r.stop is None, r.stop
    d = Document.parse(_text(r))
    assert d.elements[0].kind == "title" and d.elements[1].id == "img:hero"
    assert d.elements[1].image.placeholder and d.elements[1].image.path == "pending"
    assert [e.id for e in d.elements[2:]] == [e.id for e in plain.elements[1:]]


def test_hero_placeholder_leaves_a_document_with_a_hero_alone(tmp_doc):
    from dockitchen.engine.document import Document
    r = _run(_doc(tmp_doc), "hero-placeholder")
    assert r.stop is None, r.stop
    assert Document.parse(_text(r)).ids() == Document.parse(SAMPLE).ids()
