"""Pinned publish requests (Step 2.4, Task 4; Design call 12): a request records `saved_with`, a server older than
the version that made it refuses it, and a destination with `requires_panel: true` publishes only after a document
review round with a run on the pinned step's trail."""
from __future__ import annotations

import json
import shutil

import pytest
import yaml

import dockitchen
from dockitchen import publish_queue as pq
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import list_steps
from engine_helpers import PERSONAS
from test_current import D, two, ws       # noqa: F401  (two and ws are fixtures)

REVIEW = "<text>1. Say what it costs.</text>"


def _destination(ws, requires_panel=None):   # noqa: F811
    data = {"name": "blog", "label": "Blog", "runs": "server-queue", "how": "file",
            "settings": {"path": "out/{slug}.md"}}
    if requires_panel is not None:
        data["requires_panel"] = requires_panel
    d = ws / "docs" / "destinations"
    d.mkdir(exist_ok=True)
    (d / "blog.yaml").write_text(yaml.safe_dump(data, sort_keys=False))


def _dk(capsys, *args):
    """The top-level `dockitchen` command (publish-queue is not an engine command): (exit code, stdout, stderr)."""
    from dockitchen.cli import main
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


def _req(path):
    return yaml.safe_load(path.read_text())


def _review(run, after):
    """A document review step after `after`, run on the fake backend; returns its id."""
    (doc_paths(D).root.parent / "personas" / "reviewers").mkdir(exist_ok=True)
    shutil.copy(PERSONAS / "reviewers" / "writing-editor.md",
                doc_paths(D).root.parent / "personas" / "reviewers" / "writing-editor.md")
    code, out = run("add", D, "review", "--after", after, "--reviewers", "writing-editor")
    assert code == 0, out
    sid = list_steps(D)[-1].id
    code, out = run("run", D, sid, responses=[REVIEW])
    assert code == 0, out
    return sid


# -- version_tuple --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, want", [("dockitchen 0.1.0", (0, 1, 0)), ("0.1.0", (0, 1, 0)),
                                        ("0.0.11", (0, 0, 11)), ("dockitchen 1.2.3rc1", (1, 2, 3)),
                                        ("nope", None), ("", None), (None, None), (1.5, None),
                                        ("dockitchen", None), ("0.1", None)])
def test_version_tuple(text, want):
    assert pq.version_tuple(text) == want


def test_versions_compare_as_numbers():
    assert pq.version_tuple("0.0.11") < pq.version_tuple("0.1.0") < pq.version_tuple("0.1.10")
    assert pq.version_tuple("0.1.9") < pq.version_tuple("0.1.10")


# -- saved_with ---------------------------------------------------------------------------------------------------

def test_request_records_saved_with(two):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent)
    f = pq.request(D, "blog", {}, by="ana")
    req = _req(f)
    assert req["saved_with"] == f"dockitchen {dockitchen.__version__}"
    keys = list(req)
    assert keys == ["doc", "target", "settings", "requested_by", "asked_by_person", "requested_at", "step", "doc_sha",
                    "saved_with", "status"]           # asked_by_person: the suite stands for a person (0.6.2)
    assert f.read_text().index("saved_with:") < f.read_text().index("status:")


def test_request_json_carries_saved_with(two, capsys):  # noqa: F811
    _destination(doc_paths(D).root.parent.parent)
    code, out, err = _dk(capsys, "publish-queue", "request", D, "blog", "--json")
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["saved_with"] == f"dockitchen {dockitchen.__version__}"


def test_newer_request_refused_with_upgrade_message(two, monkeypatch):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent)
    f = pq.request(D, "blog", {}, by="ana")
    saved = _req(f)["saved_with"]
    monkeypatch.setattr(dockitchen, "__version__", "0.0.1")
    res = pq.process_one(f)
    want = f"saved with {saved}; upgrade the server to {saved}"
    assert res["status"] == "failed" and res["error"] == want
    req = _req(f)
    assert req["status"] == "failed" and req["error"] == want and req["processed_at"]
    assert not any(s.action == "publish" for s in list_steps(D))
    assert not (doc_paths(D).root.parent.parent / "out").exists()
    for k in ("file", "doc", "target", "status", "error"):
        assert k in res


@pytest.mark.parametrize("saved", ["older", "same"])
def test_same_or_older_saved_with_publishes(two, monkeypatch, saved):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent)
    f = pq.request(D, "blog", {}, by="ana")
    if saved == "older":
        r = _req(f)
        r["saved_with"] = "dockitchen 0.0.1"
        f.write_text(yaml.safe_dump(r, sort_keys=False))
    monkeypatch.setattr(dockitchen, "__version__", "0.1.10")
    if saved == "same":
        r = _req(f)
        r["saved_with"] = "dockitchen 0.1.10"
        f.write_text(yaml.safe_dump(r, sort_keys=False))
    res = pq.process_one(f)
    assert res["status"] == "done", res
    assert _req(f)["status"] == "done"


def test_numeric_not_string_comparison(two, monkeypatch):  # noqa: F811
    """0.1.10 is newer than 0.1.9 (a string compare says the opposite)."""
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent)
    f = pq.request(D, "blog", {}, by="ana")
    r = _req(f)
    r["saved_with"] = "dockitchen 0.1.10"
    f.write_text(yaml.safe_dump(r, sort_keys=False))
    monkeypatch.setattr(dockitchen, "__version__", "0.1.9")
    res = pq.process_one(f)
    assert res["status"] == "failed"
    assert res["error"] == "saved with dockitchen 0.1.10; upgrade the server to dockitchen 0.1.10"


def test_request_without_saved_with_publishes(two):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent)
    f = pq.request(D, "blog", {}, by="ana")
    r = _req(f)
    del r["saved_with"]
    f.write_text(yaml.safe_dump(r, sort_keys=False))
    res = pq.process_one(f)
    assert res["status"] == "done", res
    assert "saved_with" not in _req(f)


@pytest.mark.parametrize("value", ["dockitchen next", 12, ["0.1.0"], {"v": 1}, ""])
def test_unreadable_saved_with_refused(two, value):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent)
    f = pq.request(D, "blog", {}, by="ana")
    r = _req(f)
    r["saved_with"] = value
    f.write_text(yaml.safe_dump(r, sort_keys=False))
    res = pq.process_one(f)                 # never a crash
    assert res["status"] == "failed"
    assert res["error"] == f"saved_with {value} is not a version; request the publish again"
    assert _req(f)["status"] == "failed"


def test_saved_with_problem():
    from dockitchen import __version__
    assert pq.saved_with_problem({}) is None
    assert pq.saved_with_problem({"saved_with": None}) is None
    assert pq.saved_with_problem({"saved_with": f"dockitchen {__version__}"}) is None
    assert pq.saved_with_problem({"saved_with": "dockitchen 999.0.0"}) == \
        "saved with dockitchen 999.0.0; upgrade the server to dockitchen 999.0.0"
    assert pq.saved_with_problem({"saved_with": "999.0.0"}) == \
        "saved with dockitchen 999.0.0; upgrade the server to dockitchen 999.0.0"


# -- requires_panel -------------------------------------------------------------------------------------------------

def test_requires_panel_refuses_without_review(two):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent, requires_panel=True)
    f = pq.request(D, "blog", {}, by="ana")
    pinned = _req(f)["step"]
    res = pq.process_one(f)
    assert res["status"] == "failed"
    assert res["error"] == f"blog requires a review round before {pinned}"
    assert _req(f)["status"] == "failed" and _req(f)["error"] == res["error"]
    assert not any(s.action == "publish" for s in list_steps(D))


def test_requires_panel_refuses_a_review_off_the_trail_or_not_run(two):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent, requires_panel=True)
    _review(run, s1)                                 # a branch off s1: not on s2's trail
    assert pq.panel_problem(D, s2, {"name": "blog", "requires_panel": True}) == \
        f"blog requires a review round before {s2}"
    code, out = run("add", D, "review", "--after", s2, "--reviewers", "writing-editor")
    assert code == 0, out
    added = list_steps(D)[-1].id                     # on the trail, but never run
    code, out = run("add", D, "revise", "--after", added, "--persona", "writers/house", "--body", "x")
    assert code == 0, out
    assert pq.panel_problem(D, list_steps(D)[-1].id, {"name": "blog", "requires_panel": True})


def test_requires_panel_ok_after_review(two):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent, requires_panel=True)
    rev = _review(run, s2)
    assert pq.panel_problem(D, rev, {"name": "blog", "requires_panel": True}) is None
    assert pq.panel_problem(D, s2, {"name": "blog", "requires_panel": True})       # the review is after s2
    f = pq.request(D, "blog", {}, by="ana", step=rev)
    res = pq.process_one(f)
    assert res["status"] == "done", res


def test_requires_panel_unpinned_request_checks_mains_step(two):  # noqa: F811
    """Review P9: a request with no `step` (made before requests were pinned) is checked at main's step, so a review
    round on main's trail lets it publish, and none names that step."""
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent, requires_panel=True)

    def unpinned():
        f = pq.request(D, "blog", {}, by="ana")
        req = _req(f)
        for k in ("step", "doc_sha"):
            req.pop(k, None)
        f.write_text(yaml.safe_dump(req, sort_keys=False))
        return f
    main = pq._main_step(D)
    res = pq.process_one(unpinned())
    assert res["status"] == "failed" and res["error"] == f"blog requires a review round before {main}"
    _review(run, main)
    code, out = run("checkout", D, list_steps(D)[-1].id)
    assert code == 0, out
    assert pq.panel_problem(D, pq._main_step(D), {"name": "blog", "requires_panel": True}) is None
    res = pq.process_one(unpinned())
    assert res["status"] == "done", res


def test_requires_panel_false_or_missing_publishes(two):  # noqa: F811
    run, s1, s2 = two
    for flag in (None, False):
        _destination(doc_paths(D).root.parent.parent, requires_panel=flag)
        assert pq.panel_problem(D, s2, {"name": "blog", **({} if flag is None else {"requires_panel": flag})}) \
            is None
    f = pq.request(D, "blog", {}, by="ana")
    assert pq.process_one(f)["status"] == "done"


def test_publish_to_checks_requires_panel(two):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent, requires_panel=True)
    res = pq.publish_to(D, "blog", {}, step=s2)
    assert res["status"] == "failed" and res["error"] == f"blog requires a review round before {s2}"
    assert res["file"] is None
    assert not any(s.action == "publish" for s in list_steps(D))
    code, out = run("publish", D, s2, "--to", "blog")
    assert code == 1 and "requires a review round" in out


def test_template_schema_takes_requires_panel(two):  # noqa: F811
    from dockitchen.engine import templates_lib as tl
    _destination(doc_paths(D).root.parent.parent, requires_panel=True)
    assert tl.load_destination("blog")["requires_panel"] is True
    _destination(doc_paths(D).root.parent.parent, requires_panel="yes")
    with pytest.raises(tl.TemplateError):
        tl.load_destination("blog")


def test_dry_run_reports_refusal_writes_nothing(two, monkeypatch):  # noqa: F811
    run, s1, s2 = two
    _destination(doc_paths(D).root.parent.parent, requires_panel=True)
    f = pq.request(D, "blog", {}, by="ana")
    before = f.read_bytes()
    res = pq.process_one(f, dry_run=True)
    assert res["status"] == "failed" and "requires a review round" in res["error"]
    assert f.read_bytes() == before
    _destination(doc_paths(D).root.parent.parent)
    monkeypatch.setattr(dockitchen, "__version__", "0.0.1")
    res = pq.process_one(f, dry_run=True)
    assert res["status"] == "failed" and "upgrade the server" in res["error"]
    assert f.read_bytes() == before
    assert not any(s.action == "publish" for s in list_steps(D))


# -- a symlinked workspace path ---------------------------------------------------------------------------------------

def test_request_through_a_symlinked_path(two, monkeypatch, tmp_path, capsys):  # noqa: F811
    """`publish-queue request` prints the file relative to the workspace root when one of the two paths goes
    through a symlink (macOS /var -> /private/var): it used to crash with ValueError."""
    run, s1, s2 = two
    root = doc_paths(D).root.parent.parent
    _destination(root)
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    monkeypatch.setenv("WRITER_DOCS", str(link / "docs"))        # docs through the link, the root not
    code, out, err = _dk(capsys, "publish-queue", "request", D, "blog")
    assert code == 0, out + err
    assert out.startswith("docs/demo/publish_requests/")
    monkeypatch.setenv("WRITER_DOCS", str(root / "docs"))
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(link))          # the root through the link, docs not
    code, out, err = _dk(capsys, "publish-queue", "request", D, "blog")
    assert code == 0, out + err
    assert out.startswith("docs/demo/publish_requests/")


# -- requires and checks (0.5.4) -------------------------------------------------------------------------------------

def test_destination_requires_refuse_a_queued_request_before_it_runs(two):  # noqa: F811
    run, s1, s2 = two
    d = doc_paths(D).root.parent.parent / "docs" / "destinations"
    d.mkdir(exist_ok=True)
    (d / "blog.yaml").write_text(yaml.safe_dump({"name": "blog", "label": "Blog", "runs": "server-queue", "how": "file",
                                                 "settings": {"path": "out/{slug}.md"},
                                                 "requires": ["section:key-points"]}, sort_keys=False))
    f = pq.request(D, "blog", {}, by="ana")
    res = pq.process_one(f)
    assert res["status"] == "failed" and res["error"].startswith("Blog needs what this draft lacks: missing section")
    assert "Key points" in res["error"] and pq.SHAPE_FIX in res["error"]
    assert not any(s.action == "publish" for s in list_steps(D))
    assert pq.shape_list(D, s2, {"requires": []}) == []
