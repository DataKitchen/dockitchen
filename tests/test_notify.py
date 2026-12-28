"""Step 2.4, Task 8: notifications (Design call 10; Review Focus 5). Rules in the workspace file's `notify:` send
requests, mentions and publishes to a Slack incoming webhook or a generic webhook, the URL only from a named secret.
Every receiver is a local http.server on 127.0.0.1; the URL is a canary whose token sits in the path and the query, and
it must never show up in output, `--json`, a request file or git."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

import json_cases
from dockitchen import notify, workspace
from json_golden import golden_file

DOC = json_cases.DOC
TOKEN_PATH = "canaryPATHtoken9f3"
TOKEN_QUERY = "canaryQUERYtoken7c1"
CANARIES = (TOKEN_PATH, TOKEN_QUERY)


# -- the receiver ---------------------------------------------------------------------------------------------------

class Receiver:
    def __init__(self):
        self.seen: list[dict] = []
        self.status = 200
        self.delay = 0.0
        recv = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if recv.delay:
                    time.sleep(recv.delay)
                recv.seen.append({"path": self.path, "ctype": self.headers.get("Content-Type"),
                                  "body": json.loads(body or b"null")})
                try:
                    self.send_response(recv.status)
                    self.end_headers()
                    self.wfile.write(b"ok")
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

    @property
    def canary(self) -> str:
        """A Slack-style URL: the token in the path, and another in the query."""
        return f"{self.base}/services/T0000/B0000/{TOKEN_PATH}?token={TOKEN_QUERY}"

    def bodies(self) -> list:
        return [s["body"] for s in self.seen]


@pytest.fixture
def hook():
    r = Receiver()
    yield r
    r.srv.shutdown()
    r.srv.server_close()


def closed_port_url() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/services/T0000/B0000/{TOKEN_PATH}?token={TOKEN_QUERY}"


# -- the workspace --------------------------------------------------------------------------------------------------

def git(root: Path, *args: str) -> str:
    """git in a case workspace, as its user (json_cases.build puts $HOME, with a .gitconfig, beside the workspace)."""
    env = {**os.environ, "HOME": str(root.parent / "home"), "USERPROFILE": str(root.parent / "home")}
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True, env=env).stdout


def set_notify(f, rules) -> None:
    """Put `notify:` (None: take it out) in the workspace file and commit it."""
    p = f.root / workspace.FILE
    data = yaml.safe_load(p.read_text()) or {}
    data.pop("notify", None)
    if rules is not None:
        data["notify"] = rules
    p.write_text(yaml.safe_dump(data, sort_keys=False))
    git(f.root, "add", workspace.FILE)
    if git(f.root, "status", "--porcelain", "--", workspace.FILE).strip():
        git(f.root, "commit", "-q", "-m", "notify")
    workspace._load.cache_clear()


ALL = ["request", "mention", "publish", "publish_failed"]


@pytest.fixture
def ws(tmp_path):
    f = json_cases.build(tmp_path)
    json_cases.add_page_destination(f)
    git(f.root, "add", "-A")
    git(f.root, "commit", "-q", "-m", "page destination")
    return f


def run(f, *argv, env: dict | None = None) -> tuple[int, str, str]:
    """`python -m dockitchen <argv>` in the workspace: os.environ, the case variables, then `env`."""
    full = {**os.environ, **f.env}
    for k in json_cases.UNSET:
        full.pop(k, None)
    full.update(env or {})
    p = subprocess.run([sys.executable, "-m", "dockitchen", *map(str, argv)], cwd=f.root, env=full,
                       capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout, p.stderr


def request(f, by: str = "ana", target: str = "page") -> Path:
    code, out, err = run(f, "publish-queue", "request", DOC, target, "--by", by)
    assert code == 0, out + err
    p = f.root / out.strip()
    git(f.root, "add", "-A")
    git(f.root, "commit", "-q", "-m", "request")
    return p


def pending_files(f) -> list[Path]:
    return sorted((f.docs / DOC / "publish_requests").glob("*.yaml"))


# -- bodies ---------------------------------------------------------------------------------------------------------

def test_slack_body_is_text_only(ws, hook):
    set_notify(ws, [{"on": ["request"], "kind": "slack", "secret": "SLACK_HOOK"}])
    code, out, err = run(ws, "comment", "add", DOC, "--request", "--assign", "bob", "--body", "Please look <!channel>",
                         env={"SLACK_HOOK": hook.canary})
    assert code == 0, out + err
    assert len(hook.seen) == 1
    s = hook.seen[0]
    assert s["ctype"] == "application/json"
    assert s["path"] == f"/services/T0000/B0000/{TOKEN_PATH}?token={TOKEN_QUERY}"
    assert s["body"] == {"text": "DocKitchen: pat asked bob for a review of alpha (s001): Please look &lt;!channel&gt;"}


def test_webhook_body_is_the_payload(ws, hook):
    set_notify(ws, [{"on": ["request"], "kind": "webhook", "secret": "OPS_HOOK"}])
    code, out, err = run(ws, "comment", "add", DOC, "--request", "--assign", "bob", "--body", "Check @sam's numbers",
                         env={"OPS_HOOK": hook.base + "/ops"})
    assert code == 0, out + err
    [body] = hook.bodies()
    assert list(body) == ["event", "doc", "step", "by", "text", "comment"]
    assert body["event"] == "request" and body["doc"] == DOC and body["step"] == "s001" and body["by"] == "pat"
    assert body["text"] == "DocKitchen: pat asked bob for a review of alpha (s001): Check @sam's numbers"
    c = body["comment"]
    assert list(c) == ["id", "kind", "body", "assignees", "mentions"]
    assert c["kind"] == "request" and c["body"] == "Check @sam's numbers" and c["assignees"] == ["bob"]
    assert c["mentions"] == ["sam"] and (ws.docs / DOC / "comments" / f"{c['id']}.yaml").is_file()


def test_text_for_is_one_line():
    long = "word " * 100 + "\n\nmore"
    t = notify.text_for("request", {"doc": "demo", "step": "s004", "by": "ana",
                                    "comment": {"assignees": ["bob"], "body": long}})
    assert "\n" not in t and t.startswith("DocKitchen: ana asked bob for a review of demo (s004): word word")
    assert len(t) == len("DocKitchen: ana asked bob for a review of demo (s004): ") + 200
    assert notify.text_for("publish", {"doc": "demo", "step": "s007", "publish": {
        "target": "site", "path": "docs/answers/demo.md"}}) == \
        "DocKitchen: published demo (s007) to site: docs/answers/demo.md"
    assert notify.text_for("publish_failed", {"doc": "demo", "publish": {"target": "site", "error": "no\nroom"}}) == \
        "DocKitchen: publishing demo to site failed: no room"


# -- events ---------------------------------------------------------------------------------------------------------

def test_request_notifies(ws, hook):
    set_notify(ws, [{"on": ["request"], "kind": "webhook", "secret": "OPS_HOOK"}])
    env = {"OPS_HOOK": hook.base + "/ops"}
    assert run(ws, "comment", "add", DOC, "--body", "A plain comment.", env=env)[0] == 0
    assert hook.seen == []                                  # not a request
    code, out, err = run(ws, "comment", "add", DOC, "--request", "--assign", "bob,jo", "--body", "Fix p1.", env=env)
    assert code == 0, out + err
    [body] = hook.bodies()
    assert body["event"] == "request" and body["comment"]["assignees"] == ["bob", "jo"]
    assert body["text"].startswith("DocKitchen: pat asked bob, jo for a review of alpha (s001): Fix p1.")


def test_mention_notifies(ws, hook):
    set_notify(ws, [{"on": ["mention"], "kind": "slack", "secret": "SLACK_HOOK"}])
    env = {"SLACK_HOOK": hook.canary}
    assert run(ws, "comment", "add", DOC, "--body", "mail me at pat@example.com", env=env)[0] == 0
    assert hook.seen == []                                  # an email address is not a mention
    code, out, err = run(ws, "comment", "add", DOC, "--body", "@bob have a look", "--json", env=env)
    assert code == 0, out + err
    cid = json.loads(out)["comment"]["id"]
    assert hook.bodies() == [{"text": "DocKitchen: pat mentioned bob on alpha (s001): @bob have a look"}]
    assert run(ws, "comment", "reply", DOC, cid, "--body", "Thanks @jo", env=env)[0] == 0
    assert hook.bodies()[-1] == {"text": "DocKitchen: pat mentioned jo on alpha (s001): Thanks @jo"}
    assert run(ws, "comment", "resolve", DOC, cid, env=env)[0] == 0
    assert len(hook.seen) == 2                              # resolving says nothing


def test_publish_done_and_failed_notify(ws, hook):
    set_notify(ws, [{"on": ["publish", "publish_failed"], "kind": "webhook", "secret": "OPS_HOOK"}])
    env = {"OPS_HOOK": hook.base + "/ops"}
    # a publish step by hand
    code, out, err = run(ws, "add", DOC, "publish", "--publisher", "file", "--set", "path=out/{slug}.md", "--json",
                         env=env)
    assert code == 0, out + err
    step = json.loads(out)["step"]
    code, out, err = run(ws, "publish", DOC, step, env=env)
    assert code == 0, out + err
    [body] = hook.bodies()
    assert body["event"] == "publish" and body["step"] == step and body["by"] == "pat"
    assert body["publish"] == {"target": "file", "path": "out/a-title.md", "error": None}
    assert body["text"] == f"DocKitchen: published alpha ({step}) to file: out/a-title.md"
    # a publish step that fails: the exit code stays 2
    code, out, err = run(ws, "add", DOC, "publish", "--publisher", "webhook", "--set", "url=" + closed_port_url(),
                         "--json", env=env)
    assert code == 0, out + err
    bad = json.loads(out)["step"]
    code, out, err = run(ws, "publish", DOC, bad, env=env)
    assert code == 2
    body = hook.bodies()[-1]
    assert body["event"] == "publish_failed" and body["step"] == bad and body["publish"]["path"] is None
    assert body["text"].startswith("DocKitchen: publishing alpha to webhook failed: webhook ")
    assert TOKEN_QUERY not in json.dumps(body)
    # any other failure notifies too, and the command fails as it did (Review M6)
    code, out, err = run(ws, "add", DOC, "publish", "--publisher", "file", "--set", "path=out/{slug}-dir.md",
                         "--after", step, "--json", env=env)
    assert code == 0, out + err
    odd = json.loads(out)["step"]
    (ws.root / "out" / "a-title-dir.md").mkdir(parents=True)      # a folder where the file goes: an OSError
    code, out, err = run(ws, "publish", DOC, odd, env=env)
    # Windows refuses to open a folder for writing with "permission denied", not "is a directory"
    assert code == 2 and ("PermissionError" if sys.platform == "win32" else "IsADirectoryError") in out + err, out + err
    body = hook.bodies()[-1]
    assert body["event"] == "publish_failed" and body["step"] == odd and body["publish"]["target"] == "file"
    # a dry run sends nothing
    n = len(hook.seen)
    assert run(ws, "publish", DOC, bad, "--dry-run", env=env)[0] == 0
    assert run(ws, "publish", DOC, "--to", "page", "--dry-run", env=env)[0] == 0
    assert len(hook.seen) == n
    # publish --to: its publish subprocess is off, so exactly one notification
    code, out, err = run(ws, "publish", DOC, "--to", "page", "--set", "slug=by-hand", env=env)
    assert code == 0, out + err
    assert len(hook.seen) == n + 1
    body = hook.bodies()[-1]
    assert body["event"] == "publish" and body["publish"]["target"] == "page"
    assert body["publish"]["path"] == "out/by-hand.md"


def test_publish_pending_sends_once_per_request(ws, hook):
    set_notify(ws, [{"on": ALL, "kind": "webhook", "secret": "OPS_HOOK"}])
    request(ws, by="ana")
    env = {"OPS_HOOK": hook.base + "/ops"}
    code, out, err = run(ws, "publish", "--pending", "--no-pull", "--no-push", "--json", env=env)
    results = json.loads(out)
    assert len(results) == 2 and code in (0, 1), out + err     # the case's `blog` request and ana's `page` one
    assert len(hook.seen) == len(results)
    by_target = {b["publish"]["target"]: b for b in hook.bodies()}
    for r in results:
        b = by_target[r["target"]]
        assert b["event"] == ("publish" if r["status"] == "done" else "publish_failed")
        assert b["step"] == r.get("step")
    page = by_target["page"]
    assert page["event"] == "publish" and page["by"] == "ana" and page["publish"]["path"] == "out/alpha.md"
    assert by_target["blog"]["by"] == "pat"
    n = len(hook.seen)
    assert run(ws, "publish", "--pending", "--no-pull", "--no-push", env=env)[0] == 0    # nothing pending
    assert len(hook.seen) == n


def test_publish_queue_process_notifies_and_dry_runs_do_not(ws, hook):
    set_notify(ws, [{"on": ALL, "kind": "webhook", "secret": "OPS_HOOK"}])
    request(ws, by="ana")
    env = {"OPS_HOOK": hook.base + "/ops"}
    assert run(ws, "publish", "--pending", "--dry-run", env=env)[0] == 0
    assert run(ws, "publish-queue", "process", "--dry-run", env=env)[0] == 0
    assert hook.seen == []
    code, out, err = run(ws, "publish-queue", "process", env=env)
    assert len(json.loads(out)) == 2 and len(hook.seen) == 2, out + err


# -- failures -------------------------------------------------------------------------------------------------------

def _inproc(f, monkeypatch, capsys, argv, env=None):
    from dockitchen.cli import main
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    workspace._load.cache_clear()
    capsys.readouterr()
    code = main([str(a) for a in argv])
    o = capsys.readouterr()
    return code, o.out, o.err


def _request_state(p: Path) -> dict:
    data = yaml.safe_load(p.read_text())
    out = {k: v for k, v in data.items() if k not in ("processed_at", "requested_at", "step")}
    if out.get("error"):        # the publish step's id is made from the time
        out["error"] = re.sub(r"\bs[0-9]{12}-[a-z0-9]+", "<step>", out["error"])
    return out


@pytest.mark.parametrize("how", ["500", "refused", "hang"])
def test_failed_send_is_a_warning(tmp_path, hook, monkeypatch, capsys, how):
    monkeypatch.setattr(notify, "TIMEOUT", 1)
    url = hook.canary
    if how == "500":
        hook.status = 500
    elif how == "refused":
        url = closed_port_url()
    else:
        hook.delay = 3
    outcome = {}
    for name in ("plain", "notify"):
        f = json_cases.build(tmp_path / name)
        json_cases.add_page_destination(f)
        git(f.root, "add", "-A")
        git(f.root, "commit", "-q", "-m", "page destination")
        if name == "notify":
            set_notify(f, [{"on": ALL, "kind": "slack", "secret": "SLACK_HOOK"}])
        request(f, by="ana")
        env = {"SLACK_HOOK": url}
        t0 = time.monotonic()
        c1 = _inproc(f, monkeypatch, capsys, ["comment", "add", DOC, "--request", "--assign", "bob", "--body", "@jo x"],
                     env)
        c2 = _inproc(f, monkeypatch, capsys, ["publish", "--pending", "--no-pull", "--no-push"], env)
        took = time.monotonic() - t0
        outcome[name] = {"codes": (c1[0], c2[0]), "requests": [_request_state(p) for p in pending_files(f)],
                         "out": c1[1] + c2[1], "err": c1[2] + c2[2], "took": took,
                         "log": git(f.root, "log", "--format=%s")}
    plain, sent = outcome["plain"], outcome["notify"]
    assert sent["codes"] == plain["codes"]
    assert sent["requests"] == plain["requests"]
    assert sent["out"].replace(str(tmp_path / "notify"), "").count("\n") == \
        plain["out"].replace(str(tmp_path / "plain"), "").count("\n")
    commits = lambda log: [re.sub(r"\b[sc][0-9-]{12,15}-pat\b", "<id>", ln)    # noqa: E731
                           for ln in log.splitlines() if ln != "notify"]                # (the test's own commit)
    assert commits(sent["log"]) == commits(plain["log"])
    warnings = [ln for ln in sent["err"].splitlines() if ln.startswith("warning: notification slack (secret SLACK_HOOK)")]
    assert len(warnings) == 4               # request, mention, and the two publishes
    assert "warning: notification" not in plain["err"]
    for c in CANARIES:
        assert c not in sent["out"] and c not in sent["err"]
    if how == "500":
        assert all(w.endswith("failed: answered 500") for w in warnings)
    if how == "hang":
        assert sent["took"] < plain["took"] + 4 * 2     # each of the 4 sends gave up after TIMEOUT (1 s), not 3 s


def test_send_never_raises_and_hides_the_url(monkeypatch, tmp_path):
    """Any value in the secret, even one urllib cannot split: a warning without the URL, never an exception."""
    root = tmp_path / "ws"
    root.mkdir()
    (root / workspace.FILE).write_text(yaml.safe_dump({"notify": [{"on": ["publish"], "kind": "slack",
                                                                   "secret": "SLACK_HOOK"}]}))
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.delenv("DOCKITCHEN_NOTIFY", raising=False)
    workspace._load.cache_clear()
    p = notify.payload("publish", "demo", "s001", "ana", publish={"target": "site", "path": "x.md"})
    for value in (f"http://[{TOKEN_PATH}/x?t={TOKEN_QUERY}", f"ftp://h/{TOKEN_PATH}?{TOKEN_QUERY}",
                  f"http://127.0.0.1:1/{TOKEN_PATH}?t={TOKEN_QUERY}", f"{TOKEN_PATH}{TOKEN_QUERY}",
                  f"http://user:{TOKEN_QUERY}@127.0.0.1:1/{TOKEN_PATH}",
                  f"http://127.0.0.1:1/services/T0/B0/{TOKEN_PATH}\n{TOKEN_PATH}?t={TOKEN_QUERY}",   # a wrapped paste
                  f"http://127.0.0.1:1/services/T0/B0/{TOKEN_PATH}\x7f{TOKEN_PATH}?t={TOKEN_QUERY}",
                  f"http://127.0.0.1:1/{TOKEN_PATH}\t?t={TOKEN_QUERY}"):
        monkeypatch.setenv("SLACK_HOOK", value)
        failures = notify.send("publish", p)
        assert len(failures) == 1 and failures[0].startswith("notification slack (secret SLACK_HOOK) failed: ")
        for c in CANARIES:
            assert c not in failures[0]
    workspace._load.cache_clear()


def test_control_characters_in_the_url_never_leak(monkeypatch):
    """http.client's InvalidURL quotes the URL with repr(): such a URL is refused before it is opened, and any
    library error other than a network one is reported by its type only."""
    for bad in ("\n", "\x7f", "\r", " "):
        url = f"http://127.0.0.1:1/services/T0/B0/{TOKEN_PATH}{bad}x?t={TOKEN_QUERY}"
        with pytest.raises(ValueError) as e:
            notify._post(url, {"text": "x"})
        assert str(e.value) == "the secret's value has a space, a line break or a control character"
    import http.client
    err = http.client.InvalidURL(f"URL can't contain control characters. '/{TOKEN_PATH}\\n?t={TOKEN_QUERY}'")
    assert notify._reason(err, f"http://h/{TOKEN_PATH}\n?t={TOKEN_QUERY}") == "InvalidURL"
    assert notify._reason(RuntimeError(TOKEN_PATH), "http://h/x") == "RuntimeError"


def test_publish_failed_error_is_scrubbed():
    p = notify.payload("publish_failed", "demo", "s002", "ana", publish={
        "target": "hook", "error": f"POST https://u:{TOKEN_QUERY}@h.example/x?token={TOKEN_QUERY}#f answered 500"})
    assert TOKEN_QUERY not in json.dumps(p)
    assert p["publish"]["error"] == "POST https://h.example/*** answered 500"
    assert p["text"] == "DocKitchen: publishing demo to hook failed: POST https://h.example/*** answered 500"
    # a URL without its scheme keeps its host only (Slack keeps its token in the path)
    p = notify.payload("publish_failed", "demo", "s002", "ana", publish={
        "target": "hook", "error": f"cannot reach hooks.example.test/services/T0/B0/{TOKEN_PATH} now"})
    assert TOKEN_PATH not in json.dumps(p)
    assert p["publish"]["error"] == "cannot reach hooks.example.test/*** now"


def test_url_never_printed(ws, hook):
    """Review Focus 5: the token in the path and in the query never reaches stdout, stderr, --json, a request file,
    a comment file or git, whether the send works or fails."""
    set_notify(ws, [{"on": ALL, "kind": "slack", "secret": "SLACK_HOOK"},
                    {"on": ALL, "kind": "webhook", "secret": "OPS_HOOK"}])
    request(ws, by="ana")
    seen = []
    for status, url in ((200, hook.canary), (500, hook.canary), (200, closed_port_url())):
        hook.status = status
        env = {"SLACK_HOOK": url, "OPS_HOOK": url}
        for argv in (("comment", "add", DOC, "--request", "--assign", "bob", "--body", "@jo look", "--json"),
                     ("comment", "add", DOC, "--body", "@jo look"),
                     ("workspace", "--json"), ("workspace",)):
            seen.append(run(ws, *argv, env=env))
    hook.status = 500
    env = {"SLACK_HOOK": hook.canary, "OPS_HOOK": closed_port_url()}
    seen.append(run(ws, "publish", "--pending", "--no-pull", "--no-push", "--json", env=env))
    code, out, err = run(ws, "add", DOC, "publish", "--publisher", "file", "--set", "path=out/{slug}.md", "--json",
                         env=env)
    seen.append((code, out, err))
    step = json.loads(out)["step"]
    seen.append(run(ws, "publish", DOC, step, "--json", env=env))
    seen.append(run(ws, "publish", DOC, "--to", "page", "--set", "slug=two", "--json", env=env))
    assert any("warning: notification" in e for _, _, e in seen)
    assert len(hook.seen) > 0
    texts = [o + e for _, o, e in seen]
    for p in ws.root.rglob("*"):
        if p.is_file() and ".git" not in p.parts:
            texts.append(p.read_text(errors="replace"))
    git(ws.root, "add", "-A")
    git(ws.root, "commit", "-q", "-m", "everything")
    texts.append(git(ws.root, "log", "-p", "--all"))
    for t in texts:
        for c in CANARIES:
            assert c not in t
        assert hook.base + "/services" not in t


# -- the workspace file ---------------------------------------------------------------------------------------------

def test_url_key_in_workspace_refused(ws):
    url = f"https://hooks.example.test/services/T0000/B0000/{TOKEN_PATH}?token={TOKEN_QUERY}"
    for rule in ({"on": ["request"], "kind": "slack", "url": url},
                 {"on": ["request"], "kind": "slack", "secret": "X", "webhook_url": url},
                 {"on": ["request"], "kind": "webhook", "webhook": url},
                 {"on": ["request"], "kind": "slack", "secret": url}):
        set_notify(ws, [rule])
        for argv in (("workspace", "--json"), ("comment", "add", DOC, "--body", "x")):
            code, out, err = run(ws, *argv)
            assert code == 2
            assert "notify: put the URL in a secret (secret: <name>), never in the workspace file" in out + err
            for c in CANARIES:
                assert c not in out + err


def test_unknown_event_refused(ws):
    set_notify(ws, [{"on": ["request", "deploy"], "kind": "slack", "secret": "X"}])
    code, out, err = run(ws, "workspace", "--json")
    assert code == 2 and "unknown event 'deploy'" in json.loads(out)["error"]
    for bad, msg in (({"notify": {"on": ["request"]}}, "notify must be a list"),
                     ([{"on": ["request"], "kind": "e mail", "secret": "X"}], "kind must be a notifier's name"),
                     ([{"on": ["request"], "kind": "slack"}], "needs secret"),
                     ([{"on": [], "kind": "slack", "secret": "X"}], "on must list events"),
                     (["slack"], "must be a mapping"),
                     ([{"on": ["request"], "kind": "slack", "secret": "X", "channel": "#a"}], "unknown key 'channel'"),
                     ([{"on": [f"https://h/{TOKEN_PATH}"], "kind": "slack", "secret": "X"}], "put the URL in a secret"),
                     ([{"on": ["request"], "kind": "slack", "secret": "X", "note": f"http://h/{TOKEN_PATH}"}],
                      "put the URL in a secret"),
                     ([{"on": ["request"], "kind": "slack", "secret": "X", f"http://h/{TOKEN_PATH}": 1}],
                      "put the URL in a secret")):
        with pytest.raises(workspace.WorkspaceError, match=msg) as e:
            notify.rules_from(bad["notify"] if isinstance(bad, dict) else bad)
        assert TOKEN_PATH not in str(e.value)
    assert notify.rules_from(None) == ()
    assert notify.rules_from([{"on": "publish", "kind": "webhook", "secret": "H"}]) == \
        (notify.Rule(on=("publish",), kind="webhook", secret="H"),)


def test_odd_keys_events_and_secret_names_are_not_echoed():
    """Review P21, P23, P24: an unknown key or event is named only when it is a plain lower-case word; a secret that
    is not a key's name (a token pasted in) is refused without being shown; a rule that holds itself is refused."""
    for rule, msg in (({"on": ["request"], "kind": "slack", "secret": "X", TOKEN_PATH: 1}, "unknown key \\(not shown\\)"),
                      ({"on": ["request", TOKEN_PATH], "kind": "slack", "secret": "X"}, "unknown event \\(not shown\\)"),
                      ({"on": ["request"], "kind": "slack", "secret": "xoxb-" + TOKEN_PATH}, "secret must be the name"),
                      ({"on": ["request"], "kind": "slack", "secret": "ghp_" + TOKEN_PATH}, "secret must be the name"),
                      ({"on": ["request"], "kind": "slack", "secret": "sk-abc"}, "secret must be the name"),
                      ({"on": ["request"], "kind": "slack", "secret": "has space"}, "secret must be the name"),
                      ({"on": ["request"], "kind": "slack", "secret": "X" * 65}, "secret must be the name")):
        with pytest.raises(workspace.WorkspaceError, match=msg) as e:
            notify.rules_from([rule])
        assert TOKEN_PATH not in str(e.value) and "has space" not in str(e.value)
    assert notify.rules_from([{"on": ["request"], "kind": "slack", "secret": "SLACK_HOOK.v-2"}])[0].secret == \
        "SLACK_HOOK.v-2"
    loop: dict = {"on": ["request"], "kind": "slack", "secret": "X"}
    loop["on"] = [loop]
    with pytest.raises(workspace.WorkspaceError, match="not plain data"):
        notify.rules_from([loop])
    looped = yaml.safe_load("notify:\n  - &a\n    on: [request]\n    kind: slack\n    secret: X\n    more: *a\n")
    with pytest.raises(workspace.WorkspaceError, match="not plain data"):
        notify.rules_from(looped["notify"])


def test_missing_secret_is_a_warning(ws, hook):
    set_notify(ws, [{"on": ["request"], "kind": "slack", "secret": "NOT_SET_HOOK"},
                    {"on": ["request"], "kind": "webhook", "secret": "OPS_HOOK"}])
    code, out, err = run(ws, "comment", "add", DOC, "--request", "--assign", "bob", "--body", "x", "--json",
                         env={"OPS_HOOK": hook.base + "/ops"})
    assert code == 0, out + err
    obj = json.loads(out)
    msg = ("notification slack (secret NOT_SET_HOOK) failed: secret NOT_SET_HOOK is not set "
           "(environment variable or keychain entry)")
    assert obj["warnings"] == [msg] and f"warning: {msg}" in err
    assert len(hook.seen) == 1                      # the other rule still sent


# -- never inside a step, off, the workspace shape ------------------------------------------------------------------

INPUTS = """import json, sys
from dockitchen.engine.runner import step_inputs
print(json.dumps(step_inputs(sys.argv[1], sys.argv[2]), sort_keys=True))
"""


def _inputs(f, step: str) -> dict:
    full = {**os.environ, **f.env}
    for k in json_cases.UNSET:
        full.pop(k, None)
    p = subprocess.run([sys.executable, "-c", INPUTS, DOC, step], cwd=f.root, env=full, capture_output=True,
                       text=True, check=True)
    return json.loads(p.stdout)


def test_no_send_inside_a_recorded_step(ws, hook):
    set_notify(ws, [{"on": ALL, "kind": "webhook", "secret": "OPS_HOOK"}])
    env = {"OPS_HOOK": hook.base + "/ops"}
    json_cases.add_step(ws, "s002", after="s001", action="revise", persona="writers/house",
                        body="Tighten it, @bob.\n")
    ws.responses.write_text(json.dumps([f"<text>{json_cases.DRAFT}More.\n</text>"]))
    code, out, err = run(ws, "run", DOC, "s002", "--no-review", "--no-steps", env=env)
    assert code == 0, out + err
    assert hook.seen == []
    run_dir = ws.docs / DOC / "build" / "s002" / "runs"
    [one] = list(run_dir.iterdir())
    recorded = yaml.safe_load((one / "inputs.yaml").read_text())
    with_notify = _inputs(ws, "s002")
    set_notify(ws, None)
    assert _inputs(ws, "s002") == with_notify == recorded
    code, out, err = run(ws, "check-replay", "--json")
    assert code == 0, out + err


def test_env_off(ws, hook):
    set_notify(ws, [{"on": ALL, "kind": "slack", "secret": "SLACK_HOOK"}])
    env = {"SLACK_HOOK": hook.canary, notify.ENV_OFF: "off"}
    code, out, err = run(ws, "comment", "add", DOC, "--request", "--assign", "bob", "--body", "@jo x", env=env)
    assert code == 0 and "warning" not in err
    code, out, err = run(ws, "publish", DOC, "--to", "page", env=env)
    assert code == 0, out + err
    assert hook.seen == []
    code, out, err = run(ws, "comment", "add", DOC, "--request", "--assign", "bob", "--body", "y",
                         env={"SLACK_HOOK": hook.canary})
    assert code == 0 and len(hook.seen) == 1


def test_workspace_json_unchanged(tmp_path, hook):
    f = json_cases.build(tmp_path / "a")
    code, out, err = json_cases.run_json(["workspace", "--json"], f.env, f.root)
    assert code == 0, out + err
    golden = golden_file("workspace").read_text(encoding="utf-8")
    assert json_cases.neutral(out, f) == golden
    set_notify(f, [{"on": ALL, "kind": "slack", "secret": "SLACK_HOOK"}])    # as_json never shows notify
    code, out, err = run(f, "workspace", "--json", env={"SLACK_HOOK": hook.canary})
    assert code == 0 and json_cases.neutral(out, f) == golden
    assert workspace.settings(f.root).notify == (notify.Rule(on=tuple(ALL), kind="slack", secret="SLACK_HOOK"),)
    workspace._load.cache_clear()
    shutil.rmtree(tmp_path / "a", ignore_errors=True)


def test_bare_on_key_as_documented(tmp_path):
    """0.5.1: YAML 1.1 reads a bare `on:` as the boolean true. The rule as the docs write it loads, the quoted spelling
    still does, and a rule with both is refused."""
    root = tmp_path / "ws"
    root.mkdir()
    (root / workspace.FILE).write_text("notify:\n  - on: [request, publish]\n    kind: slack\n    secret: SLACK_HOOK\n")
    workspace._load.cache_clear()
    try:
        assert workspace.settings(root).notify == \
            (notify.Rule(on=("request", "publish"), kind="slack", secret="SLACK_HOOK"),)
    finally:
        workspace._load.cache_clear()
    quoted = yaml.safe_load('- "on": [publish]\n  kind: webhook\n  secret: OPS_HOOK\n')
    assert notify.rules_from(quoted) == (notify.Rule(on=("publish",), kind="webhook", secret="OPS_HOOK"),)
    both = yaml.safe_load('- on: [request]\n  "on": [publish]\n  kind: slack\n  secret: X\n')
    with pytest.raises(workspace.WorkspaceError, match=f"{workspace.FILE}: notify entry 1: on is set twice"):
        notify.rules_from(both)
    with pytest.raises(workspace.WorkspaceError, match="^dk.yaml: notify entry 1: unknown key 'channel'"):
        notify.rules_from([{True: ["request"], "kind": "slack", "secret": "X", "channel": "#a"}], src="dk.yaml")
