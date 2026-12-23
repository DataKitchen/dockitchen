"""Publish-queue settings (2.2b final fix wave): list and dict settings reach a destination from the queue and from
`dockitchen add --set` (I6), and a request may set only the allowed keys (I7)."""
import json
import sys

import pytest
import yaml

from dockitchen import publish_queue as pq
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import list_steps
from test_current import D, two, ws       # noqa: F401  (two and ws are fixtures)


def test_add_set_takes_json_lists_and_dicts(two):  # noqa: F811
    run, s1, s2 = two
    code, out = run("add", D, "publish", "--publisher", "command", "--set", 'argv=["prog", "a,b", "c d"]',
                    "--set", 'env={"K": "v"}', "--set", "tags=x, y", "--set", "description=[draft] plain text",
                    "--set", "slug=demo")
    assert code == 0, out
    st = list_steps(D)[-1]
    assert st.extra["argv"] == ["prog", "a,b", "c d"]
    assert st.extra["env"] == {"K": "v"}
    assert st.extra["tags"] == ["x", "y"]                         # tags keep the comma list
    assert st.extra["description"] == "[draft] plain text"        # not JSON: a string as before
    assert st.extra["slug"] == "demo"


def test_command_destination_from_the_queue_gets_its_argv_list(two, monkeypatch, tmp_path):  # noqa: F811
    run, s1, s2 = two
    out = tmp_path / "published.md"
    argv = [sys.executable, "-c", f"import sys; open({str(out)!r}, 'w').write(sys.stdin.read())"]
    monkeypatch.setattr(pq, "targets", lambda: {"run-it": ("command", {"argv": argv})})
    req = doc_paths(D).root / "publish_requests" / "20261212-120000-run-it.yaml"
    req.parent.mkdir()
    req.write_text(yaml.safe_dump({"doc": D, "target": "run-it", "settings": {"tags": ["a", "b"]},
                                   "asked_by_person": True, "status": "pending"}))
    res = pq.process_one(req)
    assert res["status"] == "done", res
    assert "Version two of the text" in out.read_text()
    st = next(s for s in list_steps(D) if s.action == "publish")
    assert st.extra["argv"] == argv and st.extra["tags"] == ["a", "b"]


@pytest.mark.parametrize("key", ["url", "secret", "secrets", "argv", "path", "site_dir", "section", "site_repo",
                                 "doc_root", "overwrite", "update", "head", "timeout", "anything_else"])
def test_a_request_may_set_only_allowed_keys(two, monkeypatch, key):  # noqa: F811
    run, s1, s2 = two
    monkeypatch.setattr(pq, "targets", lambda: {"hook": ("webhook", {"url": "http://127.0.0.1:9/x"})})
    with pytest.raises(SystemExit) as e:
        pq.request(D, "hook", {key: "http://evil.example/"})
    assert f"a publish request may not set {key}" in str(e.value)
    with pytest.raises(SystemExit):
        pq.resolve(D, "hook", {key: "x"})


def test_allowed_request_keys_pass(two, monkeypatch):  # noqa: F811
    run, s1, s2 = two
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {"url": "http://127.0.0.1:9/x"})})
    allowed = {"slug": "s", "title": "T", "description": "d", "tags": ["a"], "date": "2026-12-12", "draft": "true",
               "author": "A", "topic": "t"}
    r = pq.resolve(D, "blog", allowed)
    assert {k: r["settings"][k] for k in allowed} == allowed and r["settings"]["url"] == "http://127.0.0.1:9/x"
    assert yaml.safe_load(pq.request(D, "blog", allowed).read_text())["settings"] == json.loads(json.dumps(allowed))


def test_queue_finds_the_new_step_in_a_windows_path(two, monkeypatch):  # noqa: F811
    """On Windows `add` prints its new step file with backslashes; the queue takes the step id from `add --json`'s
    `step`, never from the printed path."""
    import subprocess
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {})})
    monkeypatch.setattr(pq, "resolve", lambda *a, **k: {"publisher": "fake-publisher", "settings": {}})
    req = doc_paths(D).root / "publish_requests" / "20261212-120000-blog.yaml"
    req.parent.mkdir()
    req.write_text(yaml.safe_dump({"doc": D, "target": "blog", "settings": {}, "asked_by_person": True,
                                   "status": "pending"}))
    published = []

    def fake_run(argv, **kw):
        cmd = argv[3:]
        assert cmd[-1] == "--json"
        if cmd[0] == "add":
            return subprocess.CompletedProcess(argv, 0, json.dumps({
                "code": 0, "lines": [f"C:\\ws\\docs\\{D}\\steps\\s009-publish.md", f"step s009: docs\\{D}\\build\\s009"],
                "warnings": [], "doc": D, "step": "s009", "path": f"docs\\{D}\\build\\s009"}), "")
        published.append(cmd[2])
        return subprocess.CompletedProcess(argv, 0, json.dumps({"code": 0, "record": {"path": "x.md"}}), "")
    monkeypatch.setattr(pq.subprocess, "run", fake_run)
    res = pq.process_one(req)
    assert res["status"] == "done" and res["step"] == "s009" and published == ["s009"], res
