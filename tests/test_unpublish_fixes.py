"""0.5.2 review fixes for Unpublish: two live records for one post file are taken down together, the capability read is
remembered per publisher file and its modification time, and a published.json that cannot be written after the page
came down is reported plainly and repaired by running unpublish again."""
from __future__ import annotations

import json
import os
import stat

import pytest

from dockitchen import portable, unpublish
from test_unpublish import git, jc, published, remote_log, run, setup

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")


def test_two_live_records_for_one_post_are_both_marked(tmp_path):
    f, remote, clone, env = setup(tmp_path)
    assert run(f, env, "publish", jc.DOC, "--to", "blog")[0] == 0
    p = f.docs / jc.DOC / "published.json"
    data = json.loads(p.read_text())
    data["site_draft@v2"] = {**data["site_draft"], "head": "v2", "at": "2026-12-21T09:00:00+00:00"}
    p.write_text(json.dumps(data))
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "blog")          # the same file: nothing to choose
    assert code == 0, text
    now = published(f)
    assert now["site_draft"]["unpublished"] and now["site_draft@v2"]["unpublished"]
    assert obj["record"]["also_marked"] and not unpublish.live(now)


def test_the_capability_read_is_remembered_per_file_and_mtime(tmp_path, monkeypatch):
    src = tmp_path / "pub.py"
    src.write_text("def unpublish(doc, settings, record):\n    pass\n")
    reads = []
    real = unpublish._read_defines
    monkeypatch.setattr(unpublish, "_read_defines", lambda path, anywhere: reads.append(path) or real(path, anywhere))
    unpublish._DEFINES.clear()
    assert all(unpublish._defines(src, False) for _ in range(40))                   # forty documents, one destination
    assert len(reads) == 1
    src.write_text("def other():\n    pass\n")
    os.utime(src, ns=(1, src.stat().st_mtime_ns + 5_000_000))                       # edited: read again
    assert unpublish._defines(src, False) is False and len(reads) == 2


def test_a_record_that_cannot_be_written_is_reported_and_a_second_unpublish_repairs_it(tmp_path):
    f, remote, clone, env = setup(tmp_path)
    assert run(f, env, "publish", jc.DOC, "--to", "blog")[0] == 0
    root = f.docs / jc.DOC
    mode = root.stat().st_mode
    root.chmod(stat.S_IRUSR | stat.S_IXUSR)                  # published.json cannot be replaced now
    try:
        if os.access(root, os.W_OK):
            pytest.skip("the directory stays writable for this user")
        code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "blog")
    finally:
        root.chmod(mode)
    assert code == 1, text
    rec = obj["record"]
    assert rec["status"] == "failed" and rec["page_down"] and rec["record_not_updated"] and rec["pushed"] is True
    assert "Run `dockitchen unpublish" in rec["error"] and "published.json was not updated" in rec["error"]
    assert "draft: true" in git(remote, "show", "main:posts/alpha.md")               # the page is down
    assert "unpublished" not in published(f)["site_draft"]                           # but the record says live
    count = len(remote_log(remote))
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "blog")             # idempotent: it records it
    assert code == 0 and obj["record"]["status"] == "done", text
    assert published(f)["site_draft"]["unpublished"]
    assert len(remote_log(remote)) == count                                         # nothing more to commit


def test_non_dict_entry_is_ignored(tmp_path):
    f, remote, clone, env = setup(tmp_path)
    assert run(f, env, "publish", jc.DOC, "--to", "blog")[0] == 0
    recs = published(f)
    recs["site_draft@odd"] = "not a record"
    recs["site_draft@none"] = None
    got = unpublish.entries(jc.DOC, "blog", "site_draft", {}, recs)
    assert [k for k, _ in got] == ["site_draft"]


def test_no_push_line_says_commit_and_push():
    assert unpublish.line({"status": "done", "doc": "d", "target": "blog", "path": "posts/a.md"}) == \
        "Marked as draft in posts/a.md. Commit and push it to take the page down."
    pushed = unpublish.line({"status": "done", "doc": "d", "target": "blog", "path": "posts/a.md", "pushed": True,
                             "branch": "main", "site_commit": "abcdef1234567890"})
    assert pushed.startswith("unpublished d from blog")


def test_capable_sees_reexported_unpublish(tmp_path):
    for body in ("from helpers import unpublish\n", "from helpers import take_down as unpublish\n",
                 "def _down(doc, settings, record):\n    pass\n\nunpublish = _down\n"):
        src = tmp_path / "pub.py"
        src.write_text(body)
        unpublish._DEFINES.clear()
        assert unpublish._defines(src, False) is True, body
    src.write_text("from helpers import other\n")
    unpublish._DEFINES.clear()
    assert unpublish._defines(src, False) is False
