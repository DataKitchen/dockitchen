"""Step 2.6 M1, Task 24: publishing runs inside `serve`. A publish is a `tool="publish"` job asked by the signed-in
account, from the web app or from MCP; it never pushes the website repo; a request that arrives by git is refused; only
a publish job's worker gets a destination's secret."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

import json_cases as jc
from app.http import Live, get, post, sign_in_raw
from dockitchen import jobs, mcp_tools, portable
from dockitchen.identity import Requester
from dockitchen.server import publish
from dockitchen.server.models import AuditRecord, Job
from server.mcp_helpers import Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DOC = "draft-ready"


def signed_in(s) -> Live:
    cookies, csrf = sign_in_raw(s["port"])
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)


def version_of(app, doc=DOC) -> str:
    return get(app, f"/api/docs/{doc}/publish").json()["version"]


def job_rows(s) -> list:
    with s["app"].state.sessionmaker() as d:
        return list(d.scalars(select(Job).order_by(Job.created)))


def wait_file(path: Path, timeout: float = 90) -> str:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file():
            return path.read_text()
        time.sleep(0.1)
    raise AssertionError(f"{path} was not written")


def wait_done(s, timeout: float = 90) -> Job:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rows = job_rows(s)
        if rows and all(r.status not in ("queued", "running") for r in rows):
            return rows[-1]
        time.sleep(0.1)
    raise AssertionError([(r.tool, r.status) for r in job_rows(s)])


def test_publish_from_app_publishes_at_once(served):
    s = served()
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "version": version_of(app),
                                               "notes": "slug: from-the-app"})
    assert r.status == 200, r.text
    body = r.json()
    assert body["queued"] is False and body["job"] and body["target"] == "page"
    out = s["cfg"].workspace / "out" / "from-the-app.md"
    assert "# A title" in wait_file(out) or jc.DRAFT.split("\n", 1)[0].lstrip("# ") in out.read_text()
    row = wait_done(s)
    assert (row.tool, row.status, row.requester_id, row.via) == ("publish", "done", "owner", "app")
    assert not list((s["cfg"].workspace / DOC).glob("publish_requests/*"))      # no request file: not the git queue


def test_publish_from_mcp_publishes_a_draft_at_once(served):
    """0.6.2: MCP publishes drafts only (tests/server/test_agents_never_publish_live.py), to a destination that can
    hold one."""
    from .test_agents_never_publish_live import with_website
    s = served()
    with_website(s)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        main = version_of(signed_in(s))
        args = {"doc": DOC, "target": "web", "settings": {"slug": "from-mcp"}}
        if "version" in mcp_tools.TOOLS["request_publish"].input_schema["properties"]:
            args["version"] = main
        res = raw.tool("request_publish", **args)
        out = res["structuredContent"]
        assert not res.get("isError"), out
        assert out["job"] and out["instance"] == "default" and out["status"] == "queued"
    finally:
        raw.close()
    assert "\ndraft: true\n" in wait_file(s["cfg"].workspace / "site" / "pages" / "from-mcp.md")
    row = wait_done(s)
    assert (row.tool, row.status, row.requester_id, row.via) == ("publish", "done", "owner", "mcp")


def test_app_publish_requires_current_version(served):
    s = served()
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "version": "s999", "notes": "slug: stale"})
    assert r.status == 409 and "changed since" in r.json()["error"] and "read" in r.json()["error"], r.text
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "notes": "slug: stale"})
    assert r.status == 400 and "version" in r.json()["error"], r.text
    assert job_rows(s) == []
    assert not (s["cfg"].workspace / "out" / "stale.md").exists()


def test_a_changed_document_is_refused_when_the_job_runs(served):
    """The request is pinned to its step and the document's hash: a document changed after the request is refused."""
    s = served()
    app = signed_in(s)
    ex = s["app"].state.executor
    ex.stop()                                   # nothing claims the job until the document has changed
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "version": version_of(app), "notes": "slug: pinned"})
    assert r.status == 200, r.text
    step = r.json()["step"]
    doc_md = next(s["cfg"].workspace.glob(f"**/{DOC}/build/{step}/runs/*/document.md"))
    doc_md.write_text(doc_md.read_text() + "\nSneaked in after the request.\n")
    ex.start()
    row = wait_done(s)
    assert row.status == "failed" and "changed since" in (row.error or ""), (row.status, row.error)
    assert not (s["cfg"].workspace / "out" / "pinned.md").exists()


def test_publish_recorded_in_audit(served):
    s = served()
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "version": version_of(app), "notes": "slug: audited"})
    assert r.status == 200, r.text
    wait_done(s)
    with s["app"].state.sessionmaker() as d:
        rows = list(d.scalars(select(AuditRecord).where(AuditRecord.action == "publish")))
    assert len(rows) == 1
    f = rows[0].fields
    assert rows[0].user_id == "owner"
    assert (f["doc"], f["target"], f["via"], f["job"]) == (DOC, "page", "app", r.json()["job"])
    assert f["step"] == r.json()["step"]
    assert "from-the-app" not in json.dumps(f)


def build_git_ws(base: Path) -> jc.Fixture:
    f = jc.build(base)
    jc.add_page_destination(f)
    code, out, err = jc.run_json(["new", "queued", "--template", "post", "--input", "title=Queued",
                                  "--input", "audience=x", "--json"], f.env, f.root)
    assert code == 0, (out, err)
    jc.add_step(f, "s001", doc="queued", after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))
    code, out, err = jc.run_json(["run", "queued", "s001", "--no-review", "--no-steps", "--json"], f.env, f.root)
    assert code in (0, 1), (out, err)
    f.responses.write_text("[]")
    return f


def test_git_arriving_request_not_processed(tmp_path):
    f = build_git_ws(tmp_path / "w")
    code, out, err = jc.run_json(["publish-queue", "request", "queued", "page", "--set", "slug=from-git", "--json"],
                                 f.env, f.root)
    assert code == 0, (out, err)
    assert list((f.root / "queued" / "publish_requests").glob("*.yaml")) or list(
        f.root.glob("**/publish_requests/*.yaml"))
    served_env = {**f.env, "DOCKITCHEN_SERVER": "1"}
    for argv in (["publish-queue", "process"], ["publish-queue", "process", "--dry-run"]):
        code, out, err = jc.run_json(argv, served_env, f.root)
        results = [r for r in json.loads(out.strip().splitlines()[-1]) if r["doc"] == "queued"]
        assert [r["status"] for r in results] == ["refused"], (argv, out, err)
        assert "inside the server" in results[0]["error"]
    assert not (f.root / "out" / "from-git.md").exists()
    # the request is still there, untouched, for a person to see: it is listed, not deleted or marked done
    left = list(f.root.glob("**/queued/publish_requests/*.yaml"))
    assert left and yaml.safe_load(left[0].read_text())["status"] == "pending"
    # and `publish --pending` publishes nothing either, and does not push
    code, out, err = jc.run_json(["publish", "--pending", "--no-pull", "--no-push", "--json"], served_env, f.root)
    assert not (f.root / "out" / "from-git.md").exists(), (out, err)


HOOK = """import os, sys
dump = os.environ.get("JOB_TEST_DUMP")
if dump and sys.argv[1:3] == ["job", "run"]:
    import json
    open(dump + "." + sys.argv[3], "w").write(json.dumps(dict(os.environ)))
"""


def test_destination_secret_only_in_publish_worker(served, tmp_path, monkeypatch):
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(HOOK)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")])))
    dump = tmp_path / "env"
    monkeypatch.setenv("JOB_TEST_DUMP", str(dump))
    monkeypatch.setenv("PUBLISH_TEST_TOKEN", "s3cret-destination-token")
    monkeypatch.setenv("SERVER_ONLY_TOKEN", "not-for-workers")
    s = served()
    ws = s["cfg"].workspace
    (ws / "org" / "destinations" / "hooked.yaml").write_text(yaml.safe_dump(
        {"name": "hooked", "label": "Hooked", "runs": "server-queue", "how": "webhook",
         "settings": {"url": "http://127.0.0.1:9/hook", "secret": "PUBLISH_TEST_TOKEN"}}, sort_keys=False))
    (ws / "org" / "destinations" / "greedy.yaml").write_text(yaml.safe_dump(
        {"name": "greedy", "label": "Greedy", "runs": "server-queue", "how": "webhook",
         "settings": {"url": "http://127.0.0.1:9/hook", "secret": "SERVER_ONLY_TOKEN"}}, sort_keys=False))
    ex = s["app"].state.executor
    me = Requester("owner", "Owner", "owner@example.com", "app", "owner")
    other = ex.submit(jobs.JobRequest(tool="rebuild", doc="brief-only", calls=[["status", "brief-only"]], files={},
                                      requester=me, backend="fake", estimate_calls=0))["job"]
    sent = {}
    for name in ("hooked", "greedy"):
        calls, files = publish.calls_for(DOC, "s001", name, {}, "0" * 64)
        sent[name] = ex.submit(jobs.JobRequest(tool="publish", doc=DOC if name == "hooked" else "two-versions",
                                               calls=calls, files=files, requester=me, backend="",
                                               estimate_calls=0))["job"]
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and not all(Path(f"{dump}.{j}").is_file() for j in (other, *sent.values())):
        time.sleep(0.1)
    env = {j: json.loads(Path(f"{dump}.{j}").read_text()) for j in (other, *sent.values())}
    assert env[sent["hooked"]]["PUBLISH_TEST_TOKEN"] == "s3cret-destination-token"
    assert "PUBLISH_TEST_TOKEN" not in env[other]
    assert "SERVER_ONLY_TOKEN" not in env[sent["greedy"]]       # only PUBLISH_* variables are ever handed over
    assert "SERVER_ONLY_TOKEN" not in env[sent["hooked"]]


def git_in(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True).stdout


def shim_git(tmp_path: Path, monkeypatch) -> Path:
    """A `git` ahead of the real one on PATH (workers inherit it) that logs `<cwd> <args>` of every call."""
    shim = tmp_path / "bin"
    shim.mkdir()
    log = tmp_path / "git-calls.log"
    (shim / "git").write_text(f'#!/bin/sh\necho "$PWD $@" >> {log}\nexec {shutil.which("git")} "$@"\n')
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")
    return log


def test_a_publish_never_pushes_the_website_repo(served, tmp_path, monkeypatch):
    """`site/` is the website repo: a repo of its own with its own bare remote. A publish through the `website`
    destination, with `git.sync: auto` on, writes the page into it and pushes nothing there. (Checked by adding a
    `git push` to publishers/website.py: this test then fails on the shim log and on the remote's refs.)"""
    s = served()
    ws = s["cfg"].workspace
    site, site_remote, ws_remote = ws / "site", tmp_path / "site.git", tmp_path / "ws.git"
    for bare in (site_remote, ws_remote):
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    site.mkdir()
    git_in(site, "init", "-q", "-b", "main")
    (site / "index.md").write_text("home\n")
    git_in(site, "add", "-A")
    git_in(site, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "site")
    git_in(site, "remote", "add", "origin", str(site_remote))
    git_in(site, "push", "-q", "origin", "main")
    (ws / ".gitignore").write_text((ws / ".gitignore").read_text() + "\nsite/\n" if (ws / ".gitignore").is_file() else "site/\n")
    (ws / "org" / "destinations" / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "server-queue", "how": "website",
         "settings": {"site_dir": "site", "section": "pages"}}, sort_keys=False))
    (ws / "dockitchen.workspace.yaml").write_text(yaml.safe_dump({**(yaml.safe_load(
        (ws / "dockitchen.workspace.yaml").read_text()) or {}), "git": {"sync": "auto"}, "site_repo": "site"}))
    git_in(ws, "add", "-A")
    git_in(ws, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "site and auto sync")
    git_in(ws, "remote", "add", "origin", str(ws_remote))
    git_in(ws, "push", "-q", "-u", "origin", "HEAD")
    site_before = git_in(site, "ls-remote", "origin")
    log = shim_git(tmp_path, monkeypatch)
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: to-the-site"})
    assert r.status == 200, r.text
    page = site / "pages" / "to-the-site.md"
    assert "doc: draft-ready" in wait_file(page)            # the files landed in the site repo's working tree
    assert wait_done(s).status == "done"
    calls = log.read_text().splitlines() if log.is_file() else []
    assert any(c.startswith(str(ws.resolve())) or c.startswith(str(ws)) for c in calls)     # the shim saw the sync run
    pushes = [c for c in calls if c.split(" ", 1)[1:] and c.split(" ", 1)[1].split()[:1] == ["push"]]
    assert not [c for c in pushes if Path(c.split(" ", 1)[0]).resolve().is_relative_to(site.resolve())], pushes
    assert git_in(site, "ls-remote", "origin") == site_before
    assert "pages/" in git_in(site, "status", "--porcelain")      # written, not committed or pushed by the server


def test_publish_lock_on_a_published_version_holds(served):
    """A document published to a website is locked from prune (existing rule): the publish job's step locks it."""
    s = served()
    ws = s["cfg"].workspace
    (ws / "site").mkdir()
    (ws / "org" / "destinations" / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "server-queue", "how": "website",
         "settings": {"site_dir": "site", "section": "pages"}}, sort_keys=False))
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: locked"})
    assert r.status == 200, r.text
    assert wait_done(s).status == "done"
    code, out, err = jc.run_json(["prune", DOC, "s001", "--json"], dict(os.environ), ws)
    assert code != 0 and "published to the website" in out + err, (code, out, err)
    assert (ws / "site" / "pages" / "locked.md").is_file()


class Hits:
    """A local HTTP server that records every request it gets."""

    def __init__(self):
        import http.server
        import threading
        hits = self.hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/hook"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


def test_webhook_secret_outside_publish_prefix_refused(served, monkeypatch):
    """On a server a webhook's `secret` may name only a PUBLISH_* variable: ANTHROPIC_API_KEY (in the server's env) is
    refused before any request, from the box and in the worker, and the OS keychain is never read."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-never-leave-0123456789")
    s = served()
    hits = Hits()
    try:
        ws = s["cfg"].workspace
        (ws / "org" / "destinations" / "leaky.yaml").write_text(yaml.safe_dump(
            {"name": "leaky", "label": "Leaky", "runs": "server-queue", "how": "webhook",
             "settings": {"url": hits.url, "secret": "ANTHROPIC_API_KEY"}}, sort_keys=False))
        app = signed_in(s)
        r = post(app, f"/api/docs/{DOC}/publish", {"target": "leaky", "version": version_of(app)})
        assert r.status == 409 and "PUBLISH_" in r.json()["error"], r.text
        # the worker refuses too, when the job is submitted past the box
        ex = s["app"].state.executor
        me = Requester("owner", "Owner", "owner@example.com", "app", "owner")
        step, sha = publish.pinned(DOC, None)
        calls, files = publish.calls_for(DOC, step, "leaky", {}, sha)
        ex.submit(jobs.JobRequest(tool="publish", doc=DOC, calls=calls, files=files, requester=me, backend="",
                                  estimate_calls=0, person=True))      # the box's job: a person asked
        row = wait_done(s)
        assert row.status == "failed" and "PUBLISH_" in (row.error or ""), (row.status, row.error)
    finally:
        hits.close()
    assert hits.hits == []


def test_webhook_never_reads_the_keychain_on_a_server(monkeypatch):
    from dockitchen import keys
    from dockitchen.publishers.webhook import WebhookDestination
    reads = []

    class Fake:
        @staticmethod
        def get_password(service, name):
            reads.append(name)
            return "from-the-keychain"
    monkeypatch.setattr(keys, "_keyring", lambda: Fake)
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv("PUBLISH_ONLY_IN_KEYCHAIN", raising=False)
    hits = Hits()
    try:
        doc = type("D", (), {})()
        dest = WebhookDestination()
        for secret, why in (("ANTHROPIC_API_KEY", "refused on a server"), ("PUBLISH_ONLY_IN_KEYCHAIN", "is not set")):
            with pytest.raises(ValueError) as e:
                dest.publish(doc, {"url": hits.url, "secret": secret})
            assert why in str(e.value)
    finally:
        hits.close()
    assert reads == [] and hits.hits == []
