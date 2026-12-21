"""Step 2.6 M2, Task 38 (reduced): a server tells its `notify:` rules when a job fails and when one has waited over an hour
in the queue (once per job, and not again after a restart). The text names the document, the kind of job, who asked and, for
a failure, the first line of the error; it carries no secret, token or prompt."""
from __future__ import annotations

import dataclasses
import datetime as dt
import time

import pytest
from dockitchen import notify
from dockitchen.server import executor as executor_mod

from .test_executor import ME, quick, req


def _rule(event: str) -> dict:
    return {"on": [event], "kind": "slack", "secret": "OPS_HOOK"}


@pytest.fixture
def sent(monkeypatch):
    got = []
    monkeypatch.setattr(notify, "send_to", lambda rules, event, payload: got.append((event, payload, rules)) or [])
    return got


def _wait(cond, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def _executor(info, *events):
    ex = info["app"].state.executor
    ex.cfg = dataclasses.replace(ex.cfg, notify=tuple(_rule(e) for e in events))
    return ex


def test_job_failed_notifies(served, sent, monkeypatch):
    monkeypatch.setenv("OPS_HOOK", "https://hooks.example.com/services/T0SECRET")
    info = served()
    ex = _executor(info, "job_failed")
    job = ex.submit(quick("nosuchdoc"))["job"]
    assert _wait(lambda: sent)
    (event, payload, rules), = sent
    assert event == "job_failed" and [r.on for r in rules] == [("job_failed",)]
    text = payload["text"]
    assert "nosuchdoc" in text and "Aarthy" in text and "status of nosuchdoc" in text and "failed" in text
    assert "\n" not in text and "://" not in text
    assert "hooks.example.com" not in text and "T0SECRET" not in text      # the rule's URL is never in a message
    assert ex.view(job)["status"] == "failed"
    time.sleep(1.5)
    assert len(sent) == 1                                   # settled once, told once


def test_job_waiting_notifies_once(served, sent):
    info = served()
    ex = _executor(info, "job_waiting")
    real = dt.datetime.now(dt.timezone.utc)
    ex.clock = lambda: real
    ex.pause("claude-cli", real + dt.timedelta(days=30))    # nothing is claimed: the job stays queued
    job = ex.submit(req("alpha", requester=ME))["job"]
    ex.tick()
    assert sent == []                                       # just queued
    ex.clock = lambda: real + dt.timedelta(minutes=59)
    ex.tick()
    assert sent == []
    ex.clock = lambda: real + dt.timedelta(minutes=61)
    ex.tick()
    assert _wait(lambda: len(sent) == 1)
    event, payload, _ = sent[0]
    assert event == "job_waiting" and "alpha" in payload["text"] and "Aarthy" in payload["text"]
    ex.clock = lambda: real + dt.timedelta(hours=5)
    for _ in range(3):
        ex.tick()
    # a restart: a new executor over the same state does not tell again
    fresh = executor_mod.Executor(ex.engine, ex.root, ex.cfg, ex.backend_kind, clock=ex.clock)
    fresh.tick()
    time.sleep(1.0)
    assert len(sent) == 1
    ex.cancel(job, ME)


def test_alert_errors_never_break_settling(served, sent, monkeypatch):
    info = served()
    ex = _executor(info, "job_failed")
    monkeypatch.setattr(notify, "scrub_error", lambda text: (_ for _ in ()).throw(RuntimeError("scrub")))
    job = ex.submit(quick("nosuchdoc"))["job"]
    assert _wait(lambda: ex.view(job)["status"] == "failed")
    ex._failed_alert(job, "nosuchdoc", job, "status", "Aarthy")        # raises nothing
    assert sent == []


def test_one_job_failing_to_mark_skips_only_that_job(served, sent, monkeypatch, caplog):
    from pathlib import Path
    info = served()
    ex = _executor(info, "job_waiting")
    real = dt.datetime.now(dt.timezone.utc)
    ex.clock = lambda: real
    ex.pause("claude-cli", real + dt.timedelta(days=30))
    a = ex.submit(req("alpha", requester=ME))["job"]
    b = ex.submit(req("beta", requester=ME))["job"]
    orig = Path.write_text

    def write_text(self, *args, **kw):
        if self.name == executor_mod.WAITING_MARK and self.parent.name == a:
            raise OSError("disk")
        return orig(self, *args, **kw)
    monkeypatch.setattr(Path, "write_text", write_text)
    ex.clock = lambda: real + dt.timedelta(hours=2)
    for _ in range(3):
        ex.tick()
    assert _wait(lambda: len(sent) == 1) and "beta" in sent[0][1]["text"]
    assert [r.message for r in caplog.records if "not sent" in r.message and a in r.message].__len__() == 1
    assert not any(r.exc_info for r in caplog.records if "job_waiting" in r.message)
    ex.cancel(a, ME)
    ex.cancel(b, ME)


def test_job_failed_through_a_bare_on_rule(served, sent, monkeypatch):
    """0.5.1: a rule written with `on:` unquoted (YAML 1.1 reads the key as true) still alerts."""
    import yaml
    monkeypatch.setenv("SLACK_HOOK", "https://hooks.example.com/services/T0SECRET")
    info = served()
    ex = info["app"].state.executor
    rules = yaml.safe_load("- on: [job_failed]\n  kind: slack\n  secret: SLACK_HOOK\n")
    assert True in rules[0]
    ex.cfg = dataclasses.replace(ex.cfg, notify=tuple(rules))
    ex.submit(quick("nosuchdoc"))
    assert _wait(lambda: sent)
    (event, _payload, got), = sent
    assert event == "job_failed" and got == (notify.Rule(on=("job_failed",), kind="slack", secret="SLACK_HOOK"),)


def test_git_sync_failed_is_told_once_per_distinct_failure(served, sent, monkeypatch):
    """0.5.2: the clone's recorded push/pull failures (gitsync.failures) reach `git_sync_failed` once each, the
    credential in a URL scrubbed; a failure that clears and comes back is told again; a restart does not re-tell."""
    from dockitchen import gitsync
    info = served()
    ex = _executor(info, "git_sync_failed")
    state = {"now": {}}
    monkeypatch.setattr(gitsync, "failures", lambda root: dict(state["now"]))
    ex.tick()
    assert sent == []
    refused = ("remote: GitLab: You cannot push commits for 'bot@example.org'. You can only push commits if the "
               "committer email is one of your own verified emails. To https://oauth2:glpat-SECRET@git.example.com/a/b")
    state["now"] = {"push": refused}
    for _ in range(3):
        ex.tick()
    assert _wait(lambda: len(sent) == 1)
    event, payload, _ = sent[0]
    text = payload["text"]
    assert event == "git_sync_failed" and text.startswith(f"DocKitchen ({ex.cfg.instance}): git push failed for the "
                                                         f"workspace {ex.cfg.workspace}: remote: GitLab: You cannot")
    assert "glpat-SECRET" not in text and "oauth2" not in text
    fresh = executor_mod.Executor(ex.engine, ex.root, ex.cfg, ex.backend_kind, clock=ex.clock)
    fresh.tick()                                            # a restart: told already
    state["now"] = {}                                       # a push worked
    ex.tick()
    state["now"] = {"push": refused}                        # and failed again: told again
    ex.tick()
    assert _wait(lambda: len(sent) == 2)
    state["now"] = {"push": refused, "pull": "pull stopped in /w: ... conflicts in a.md. The rebase was undone"}
    ex.tick()
    assert _wait(lambda: len(sent) == 3)
    assert "git pull failed" in sent[2][1]["text"] and "a.md" in sent[2][1]["text"]
    time.sleep(0.5)
    assert len(sent) == 3


def test_a_refused_push_on_a_server_is_recorded_and_a_success_clears_it(tmp_path, monkeypatch):
    import subprocess
    from dockitchen import gitsync

    def git(cwd, *a):
        return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    origin, work = tmp_path / "o.git", tmp_path / "w"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    for k, v in (("user.name", "T"), ("user.email", "t@example.com")):
        git(work, "config", k, v)
    (work / "a.md").write_text("a\n")
    git(work, "add", "a.md")
    git(work, "commit", "-qm", "a")
    git(work, "push", "-q", "-u", "origin", "main")
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'You cannot push commits for x@example.org.' >&2\nexit 1\n")
    hook.chmod(0o755)
    (work / "a.md").write_text("b\n")
    sha = gitsync.commit(work, ["a.md"], "b")
    out = gitsync.push_own(work, sha)
    assert out["pushed"] is False
    assert "You cannot push commits for x@example.org" in gitsync.failures(work)["push"]
    hook.unlink()
    gitsync.push_head(work)
    assert gitsync.failures(work) == {}


def _bare_executor(tmp_path, got):
    import types
    ex = executor_mod.Executor.__new__(executor_mod.Executor)
    ex.cfg = types.SimpleNamespace(instance="team", notify=(_rule("git_sync_failed"),), state_dir=tmp_path)
    ex._folder = lambda job_id: tmp_path
    ex._alert = lambda event, text: got.append((event, text))
    return ex


def test_site_push_failure_raises_git_sync_failed(tmp_path, monkeypatch):
    """0.5.2: a website publish whose push was refused raises `git_sync_failed`, naming the instance and the remote's
    words, with the URL's credentials scrubbed."""
    import json
    monkeypatch.setenv("DOCKITCHEN_SITE_REPO", "/srv/site")
    error = ("warning: something else\nerror: publish s002: website push failed: the push to origin was refused: You "
             "cannot push commits for 'bot@example.com'. https://user:tok3n@git.example.com/site.git")
    (tmp_path / "result.json").write_text(json.dumps({"target": "blog", "record": {
        "status": "failed", "site_sync_failed": True, "error": error}}))
    got = []
    _bare_executor(tmp_path, got)._site_sync_alert("j1", "alpha", "Ana")
    (event, text), = got
    assert event == "git_sync_failed"
    assert "team" in text and "alpha" in text and "Ana" in text and "/srv/site" in text
    assert "You cannot push commits" in text and "something else" not in text
    assert "tok3n" not in text and "user:" not in text


def test_the_site_alert_quotes_the_whole_reason_when_the_error_tail_lost_it(tmp_path, monkeypatch):
    """The record's `error` is a stderr tail that can cut the MARK line off; `site_error` keeps the reason whole."""
    import json
    monkeypatch.setenv("DOCKITCHEN_SITE_REPO", "/srv/site")
    (tmp_path / "result.json").write_text(json.dumps({"target": "blog", "record": {
        "status": "failed", "site_sync_failed": True, "error": "...ses/x/y/z and so on, an arbitrary fragment",
        "site_error": "website push failed: the push to origin was refused: protected branch. Nothing was published"}}))
    got = []
    _bare_executor(tmp_path, got)._site_sync_alert("j1", "alpha", "Ana")
    (event, text), = got
    assert "protected branch" in text and "arbitrary fragment" not in text


def test_other_publish_failures_raise_no_git_sync_alert(tmp_path):
    import json
    (tmp_path / "result.json").write_text(json.dumps({"target": "blog", "record": {
        "status": "failed", "error": "error: publish s002: blog_draft needs setting: slug"}}))
    got = []
    _bare_executor(tmp_path, got)._site_sync_alert("j1", "alpha", "Ana")
    assert got == []


REFUSED = ("error: publish s002: website push failed: the push to origin was refused: remote: GitLab: You cannot push "
           "commits for 'bot@example.com'. Nothing was published; publish again once that is fixed")


def _site_result(ex, job_id, record):
    import json
    d = ex._folder(job_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "result.json").write_text(json.dumps({"target": "blog", "record": record}))


def test_refused_site_push_is_told_once_and_a_pushed_publish_clears_it(served, sent, monkeypatch):
    """0.5.2 (items 2 + 7): a refused website push goes through the same once-per-distinct-failure rule as the
    workspace's: one `git_sync_failed` through the notify rule, none for the same refusal again (another document,
    another person, or after a restart), told again after a publish that pushed."""
    monkeypatch.setenv("DOCKITCHEN_SITE_REPO", "/srv/site")
    info = served()
    ex = _executor(info, "git_sync_failed")
    failed = {"status": "failed", "site_sync_failed": True, "error": REFUSED}
    _site_result(ex, "j-site-1", failed)
    _site_result(ex, "j-site-2", failed)
    _site_result(ex, "j-site-ok", {"status": "done", "pushed": True, "site_commit": "abc", "branch": "main"})
    ex._site_sync_alert("j-site-1", "alpha", "Ana")
    assert _wait(lambda: len(sent) == 1)
    (event, payload, rules), = sent
    assert event == "git_sync_failed" and [r.on for r in rules] == [("git_sync_failed",)]
    assert "alpha" in payload["text"] and "Ana" in payload["text"] and "You cannot push commits" in payload["text"]
    ex._site_sync_alert("j-site-2", "beta", "Bo")           # the same refusal: not told again
    ex.tick()                                               # the workspace's own sync alert leaves `site` alone
    fresh = executor_mod.Executor(ex.engine, ex.root, ex.cfg, ex.backend_kind, clock=ex.clock)
    fresh._site_sync_alert("j-site-1", "alpha", "Ana")      # a restart: told already
    time.sleep(0.5)
    assert len(sent) == 1
    ex._site_sync_alert("j-site-ok", "alpha", "Ana")        # a site push worked: cleared
    ex._site_sync_alert("j-site-2", "beta", "Bo")           # and failed again: told again
    assert _wait(lambda: len(sent) == 2)
    assert "beta" in sent[1][1]["text"]


def test_workspace_and_site_sync_failures_are_remembered_apart(served, sent, monkeypatch):
    """The workspace clone's push failure and the website clone's are distinct: each told once, and clearing one
    does not re-tell or forget the other."""
    from dockitchen import gitsync
    info = served()
    ex = _executor(info, "git_sync_failed")
    state = {"now": {"push": "remote: GitLab: You cannot push commits for 'bot@example.org'."}}
    monkeypatch.setattr(gitsync, "failures", lambda root: dict(state["now"]))
    _site_result(ex, "j-site-1", {"status": "failed", "site_sync_failed": True, "error": REFUSED})
    ex.tick()
    ex._site_sync_alert("j-site-1", "alpha", "Ana")
    assert _wait(lambda: len(sent) == 2)
    state["now"] = {}                                       # the workspace push works again
    ex.tick()
    ex._site_sync_alert("j-site-1", "alpha", "Ana")         # the site refusal is still remembered
    ex.tick()
    time.sleep(0.5)
    assert len(sent) == 2


def test_sync_alerts_resolve_git_dir_once(tmp_path, monkeypatch):
    """The sync-failure file's place (the git dir) is asked of git once per clone per process, not on every tick."""
    import subprocess
    from dockitchen import gitsync
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    gitsync._GIT_DIRS.clear()
    real, asked = gitsync._run, []

    def counting(root, *a, **k):
        if "--absolute-git-dir" in a:
            asked.append(a)
        return real(root, *a, **k)
    monkeypatch.setattr(gitsync, "_run", counting)
    for _ in range(10):
        assert gitsync.failures(tmp_path) == {}
    assert len(asked) == 1
