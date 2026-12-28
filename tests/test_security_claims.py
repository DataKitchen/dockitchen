"""SECURITY.md's claims, each with the test that proves it (Step 2.5 Task 9).

Every claim in SECURITY.md is followed by `<!-- claim: <id> -->`; `CLAIMS` maps each id to the test node that fails
when the claim stops being true. The tests here run DocKitchen as child processes with tests/security on PYTHONPATH,
so its sitecustomize records every socket connect and every file written (audit hooks: nothing can go around them)."""
from __future__ import annotations

import ast
import http.client
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

import json_cases
import serve_proc

ROOT = Path(__file__).resolve().parents[1]
SECURITY = Path(__file__).resolve().parent / "security"
POSIX = os.name == "posix"
CANARY = "sk-canary-7d1e0b5a9c"

CLAIMS: dict[str, str] = {
    "no-telemetry": "tests/test_security_claims.py::test_no_telemetry",
    "network-only-configured": "tests/test_security_claims.py::test_network_only_configured",
    "no-writes-outside": "tests/test_security_claims.py::test_no_writes_outside",
    "secrets-never-printed": "tests/test_security_claims.py::test_secrets_never_printed",
    "keys-not-exported": "tests/test_security_claims.py::test_keychain_key_never_reaches_a_child",
    "server-agents-live-recorded":
        "tests/server/test_agent_live_publish.py::test_mcp_request_publish_goes_live_and_records_the_agent",
    "server-agents-live-switch":
        "tests/server/test_agent_live_publish.py::test_mcp_request_publish_live_is_refused_and_audited",
    "server-human-review-hold": "tests/server/test_human_review_api.py::test_ask_hold_accept_publish",
    "code-trust-boundary": "tests/test_trust.py::test_python_step_unapproved_refused_noninteractive",
    "trust-all-override": "tests/test_trust.py::test_global_trust_all_flag",
    "trust-refuse": "tests/test_trust.py::test_refuse_mode_never_asks",
    "trust-file": "tests/test_trust.py::test_trust_file_allows",
    "server-code-approval-off": "tests/server/test_executor.py::test_code_approval_off_lets_a_worker_run_unapproved_code",
    "action-trust-default": "tests/test_github_action.py::test_action_trust_defaults_to_all",
    "trust-change-asks-again": "tests/test_trust.py::test_changed_file_asks_again",
    "installed-trusted": "tests/test_trust.py::test_bundled_steps_never_ask",
    "audit-lists-code": "tests/test_audit.py::test_audit_lists_each_kind",
    "audit-read-only": "tests/test_audit.py::test_audit_writes_nothing",
    "model-output-never-runs": "tests/test_model_output_never_runs.py::test_shell_in_model_text_not_run",
    "step-timeout": "tests/test_step_protocol.py::test_hang_is_killed_at_the_plugin_timeout",
    "step-minimal-env": "tests/test_step_protocol.py::test_minimal_env",
    "step-secrets-declared": "tests/test_step_protocol.py::test_declared_secret_visible_undeclared_not",
    "step-no-backend-key": "tests/test_step_protocol.py::test_a_step_may_not_declare_a_backend_key_as_a_secret",
    "command-no-shell": "tests/test_destinations.py::test_command_runs_without_a_shell",
    "command-timeout": "tests/test_destinations.py::test_command_timeout_kills_the_whole_process_group",
    "server-local-only": "tests/server/test_serve_boot.py::test_single_user_bind_non_loopback_refused",
    "server-tls-off-loopback": "tests/server/test_serve_boot.py::test_non_loopback_without_tls_refused",
    "server-session": "tests/test_security_claims.py::test_serve_needs_a_signed_in_session",
    "server-host-check": "tests/server/test_serve_boot.py::test_bad_host_421",
    "server-csrf": "tests/test_security_claims.py::test_serve_refuses_cross_site_changes",
    "server-no-cors": "tests/server/test_web_security.py::test_options_403_and_no_cors_headers_anywhere",
    "server-csp": "tests/server/test_web_security.py::test_security_headers_on_every_response",
    "server-site-private": "tests/server/test_web_ported.py::test_site_folder_is_private_and_unpredictable",
    "laptop-key-file-private": "tests/server/test_laptop_setup.py::test_key_saved_only_in_secrets_file",
    "laptop-key-endpoint-local-only": "tests/server/test_laptop_setup.py::test_setup_key_refuses_foreign_host_and_origin",
}


# -- recording --------------------------------------------------------------------------------------------------------

def recorded_env(f: json_cases.Fixture, log: Path, **extra: str) -> dict:
    """The case workspace's environment, plus the recorder (tests/security first on PYTHONPATH), no bytecode files
    (the interpreter's own writes are not DocKitchen's), and a temp folder of the test's own."""
    # a short temp folder of the test's own: the server's embedded Postgres puts its Unix socket there when the state
    # folder's path is too long for one (about 100 bytes)
    tmp = Path(tempfile.mkdtemp(prefix="dksec-"))
    return {**f.env, "PYTHONPATH": os.pathsep.join([str(SECURITY), os.environ.get("PYTHONPATH", "")]),
            "DOCKITCHEN_SECURITY_LOG": str(log), "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp),
            "TEMP": str(tmp), "TMP": str(tmp), **extra}


def events(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []


def must(f: json_cases.Fixture, env: dict, *argv: str) -> str:
    code, out, err = json_cases.run_json(list(argv), env, f.root)
    assert code == 0, f"dockitchen {' '.join(argv)} exited {code}:\n{out}{err}"
    return out


def say(f: json_cases.Fixture, *replies: str) -> None:
    f.responses.write_text(json.dumps(list(replies)))


@contextmanager
def serve_running(f: json_cases.Fixture, env: dict, name: str = "serve"):
    """`dockitchen serve --single-user` on the case workspace in a child process (tests/serve_proc.py: a generated
    config, the owner made first, signed in): yields `Served` (its port, the session's cookies and CSRF token, and
    once it has stopped its output). Its state folder is in the temp folder; the recorder sees it as any process."""
    base = Path(env.get("TMPDIR") or f.root.parent) / name
    with serve_proc.running(base, f.root, env=env, cwd=f.root) as served:
        yield served


def get(port: int, path: str, cookies: str | None = None) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}", **({"Cookie": cookies} if cookies else {})})
        r = conn.getresponse()
        return r.status, r.read().decode("utf-8", "replace")
    finally:
        conn.close()


DRAFT2 = json_cases.DRAFT.replace("Some words.", "Fewer words.")


def session(f: json_cases.Fixture, env: dict, doc: str = "beta") -> None:
    """A whole session on the fake backend: new, draft, review, apply the points, publish --to a `file`
    destination, then the server: start `dockitchen serve --single-user`, open one page and the workspace API."""
    must(f, env, "new", doc, "--template", "post", "--input", "title=Beta")
    step = json.loads(must(f, env, "add", doc, "draft", "--scope=document", "--body", "Draft it.", "--json"))["step"]
    say(f, f"<text>{json_cases.DRAFT}</text>")
    must(f, env, "run", doc, step, "--no-review", "--no-steps")
    review = json.loads(must(f, env, "add", doc, "review", "--scope=document", "--json"))["step"]
    say(f, "<text>1. Cut the intro.</text>")
    must(f, env, "run", doc, review)
    apply = json.loads(must(f, env, "add", doc, "apply-review", f"--from-review={review}", "--body",
                            "- Cut the intro.", "--json"))["step"]
    say(f, f"<text>{DRAFT2}</text>")
    must(f, env, "run", doc, apply)
    json_cases.add_page_destination(f)
    must(f, env, "publish", doc, "--to", "page")
    with serve_running(f, env) as srv:
        assert get(srv.port, "/")[0] == 303                    # no session: to the sign-in page
        assert get(srv.port, "/documents", srv.cookies)[0] == 200
        assert get(srv.port, "/api/workspace", srv.cookies)[0] == 200


@pytest.fixture(scope="module")
def fake_session(tmp_path_factory):
    """One recorded session for the no-telemetry and no-writes tests: (fixture, env, events)."""
    f = json_cases.build(tmp_path_factory.mktemp("session"))
    # the state folder outside the workspace folder, as a workspace file may name it (`state: ../x`)
    data = yaml.safe_load((f.root / "dockitchen.workspace.yaml").read_text())
    data["state"] = "../dkstate"
    (f.root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump(data))
    log = f.root.parent / "session.jsonl"
    env = recorded_env(f, log)
    session(f, env)
    return f, env, events(log)


def named_folders(f: json_cases.Fixture, env: dict) -> list[Path]:
    """The folders the workspace file names (`dockitchen workspace --json`): docs, state, templates, actions..."""
    data = json.loads(must(f, {k: v for k, v in env.items() if k != "DOCKITCHEN_SECURITY_LOG"}, "workspace",
                           "--json"))
    out = []
    for key in ("docs", "state", "actions", "site_repo", "templates", "personas", "destinations", "org_root"):
        if data.get(key):
            out.append(Path(data[key]))
    return out


# -- the claims -------------------------------------------------------------------------------------------------------

def test_no_telemetry(fake_session):
    """No connection leaves this computer: every connect of every DocKitchen process is to 127.0.0.1."""
    f, env, seen = fake_session
    pids = {e["pid"] for e in seen}
    assert len(pids) >= 8, "the recorder did not see the session's processes"
    connects = [e for e in seen if e["event"] == "connect"]
    outside = [e for e in connects if not (isinstance(e["address"], list) and e["address"][0] == "127.0.0.1")]
    assert outside == [], outside


def _inside(path: str, roots: list[Path]) -> bool:
    p = Path(os.path.realpath(path))
    return any(p == r or p.is_relative_to(r) for r in roots)


def test_no_writes_outside(fake_session):
    """Every file written, made, moved or removed is under the workspace folder or a folder its workspace file names
    (here `state:` is outside it), the cache, the user config folder or the temp folder."""
    f, env, seen = fake_session
    named = named_folders(f, env)
    state = Path(os.path.realpath(f.root.parent / "dkstate"))
    assert state in [Path(os.path.realpath(p)) for p in named]
    roots = [Path(os.path.realpath(p)) for p in (f.root, *named, env["DOCKITCHEN_CACHE"],
                                                 Path(env["XDG_CONFIG_HOME"]) / "dockitchen", env["TMPDIR"])]
    writes = [e for e in seen if e["event"] != "connect"]
    assert any(_inside(e["path"], [Path(os.path.realpath(f.root))]) for e in writes), "no write recorded at all"
    assert any(_inside(e["path"], [state]) for e in writes), "nothing written to the state folder"
    outside = sorted({e["path"] for e in writes if not _inside(e["path"], roots) and e["path"] != os.devnull})
    assert outside == [], outside


class _ModelServer(http.server.ThreadingHTTPServer):
    """A local stand-in for a model provider, a webhook and a notification receiver on 127.0.0.1: it answers every
    POST and records its path."""

    def __init__(self):
        self.paths: list[str] = []
        self.replies: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.paths.append(self.path)
                text = outer.replies.pop(0) if outer.replies and self.path == "/model" else "ok"
                body = json.dumps({"text": text}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)


LOCAL_BACKEND = '''"""A model backend installed as a package: it calls the model server at $LOCAL_MODEL_URL."""
import json, os, urllib.request
from dockitchen.backends import Completion
KIND, NAME, API_VERSION = "backend", "localmodel", 1


class Local:
    name = "localmodel"

    def complete(self, system, user, model, read_dirs=None):
        req = urllib.request.Request(os.environ["LOCAL_MODEL_URL"], data=json.dumps({"model": model}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            text = json.load(r)["text"]
        return Completion(text=text, model=model, input_tokens=1, output_tokens=1, duration_s=0.0)


BACKEND = Local
'''


def _install_backend(base: Path) -> Path:
    """The `localmodel` backend as an installed package (an entry point) in `base`, a folder for PYTHONPATH."""
    base.mkdir(parents=True)
    (base / "localmodel.py").write_text(LOCAL_BACKEND)
    info = base / "localmodel-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: localmodel\nVersion: 1.0\n")
    (info / "entry_points.txt").write_text("[dockitchen.plugins]\nlocalmodel = localmodel\n")
    (info / "RECORD").write_text("localmodel.py,,\n")
    return base


def test_network_only_configured(tmp_path):
    """With a model server, a webhook destination and a notification URL configured (all on a local server) and a
    bare git remote with auto-sync: the only connections are to that server, and the audit names its host."""
    server = _ModelServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        f = json_cases.build(tmp_path)
        bare = tmp_path / "remote.git"
        git = {**os.environ, **f.env}
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True, env=git)
        subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=f.root, check=True, env=git)
        subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=f.root, check=True, capture_output=True,
                       env=git)
        data = yaml.safe_load((f.root / "dockitchen.workspace.yaml").read_text())
        data["git"] = {"sync": "auto"}
        data["notify"] = [{"on": ["publish"], "kind": "webhook", "secret": "NOTIFY_HOOK"}]
        (f.root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump(data))
        (f.root / "org" / "destinations" / "hook.yaml").write_text(yaml.safe_dump(
            {"name": "hook", "label": "Hook", "runs": "server-queue", "how": "webhook",
             "settings": {"url": f"http://127.0.0.1:{port}/hook"}}))
        subprocess.run(["git", "commit", "-qam", "configure"], cwd=f.root, check=True, env=git)
        subprocess.run(["git", "add", "-A"], cwd=f.root, check=True, env=git)
        subprocess.run(["git", "commit", "-qm", "hook"], cwd=f.root, check=True, env=git)
        subprocess.run(["git", "push", "-q"], cwd=f.root, check=True, capture_output=True, env=git)
        config = Path(f.env["XDG_CONFIG_HOME"]) / "dockitchen" / "config.yaml"
        cfg = yaml.safe_load(config.read_text()) or {}
        cfg["models"] = {role: "localmodel:m1" for role in ("writer", "reviewer", "meta-review", "design", "template")}
        config.write_text(yaml.safe_dump(cfg))
        log = tmp_path / "net.jsonl"
        env = recorded_env(f, log, WRITER_BACKEND="", LOCAL_MODEL_URL=f"http://127.0.0.1:{port}/model",
                           NOTIFY_HOOK=f"http://127.0.0.1:{port}/notify",
                           PYTHONPATH=os.pathsep.join([str(SECURITY), str(_install_backend(tmp_path / "pkgs"))]))
        must(f, env, "new", "gamma", "--template", "post", "--input", "title=Gamma")
        step = json.loads(must(f, env, "add", "gamma", "draft", "--scope=document", "--body", "Draft it.",
                               "--json"))["step"]
        server.replies[:] = [f"<text>{json_cases.DRAFT}</text>"]
        must(f, env, "run", "gamma", step, "--no-review", "--no-steps")
        must(f, env, "publish", "gamma", "--to", "hook")
        assert set(server.paths) == {"/model", "/hook", "/notify"}, server.paths
        connects = [e for e in events(log) if e["event"] == "connect"]
        assert connects, "the recorder saw no connection"
        assert {tuple(e["address"]) for e in connects} == {("127.0.0.1", port)}, connects
        assert subprocess.run(["git", "status", "-sb"], cwd=f.root, capture_output=True, text=True,
                              env=git).stdout.splitlines()[0] == "## main...origin/main"    # auto-sync pushed
        report = json.loads(must(f, env, "audit", "--json"))
        assert {(h["host"], h["port"], h["why"]) for h in report["hosts"]} >= {("127.0.0.1", port, "destination"),
                                                                              ("127.0.0.1", port, "notify")}
        assert any("localmodel" in n for n in report["notes"]), report["notes"]
    finally:
        server.shutdown()
        server.server_close()


def test_secrets_never_printed(tmp_path):
    """A canary model key, webhook secret and notification URL: absent from the output of doctor, connect model,
    audit, the server's pages and API, a failed backend call and a failed publish, and from every file in the
    workspace."""
    f = json_cases.build(tmp_path)
    log = tmp_path / "secrets.jsonl"
    config = Path(f.env["XDG_CONFIG_HOME"]) / "dockitchen" / "config.yaml"
    cfg = yaml.safe_load(config.read_text()) or {}
    cfg["models"] = {"writer": "anthropic:claude-canary"}
    config.write_text(yaml.safe_dump(cfg))
    data = yaml.safe_load((f.root / "dockitchen.workspace.yaml").read_text())
    data["notify"] = [{"on": ["publish", "publish_failed"], "kind": "webhook", "secret": "NOTIFY_HOOK"}]
    (f.root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump(data))
    (f.root / "org" / "destinations" / "hook.yaml").write_text(yaml.safe_dump(
        {"name": "hook", "label": "Hook", "runs": "server-queue", "how": "webhook",
         "settings": {"url": "http://127.0.0.1:9/hook", "secret": "HOOK_TOKEN"}}))
    env = recorded_env(f, log, WRITER_BACKEND="", ANTHROPIC_API_KEY=CANARY, HOOK_TOKEN=CANARY,
                       ANTHROPIC_BASE_URL="http://127.0.0.1:9",      # a closed port: an SDK, if installed, fails here
                       NOTIFY_HOOK=f"http://127.0.0.1:9/notify/{CANARY}?key={CANARY}")
    shown: list[str] = []

    def run(*argv: str) -> int:
        code, out, err = json_cases.run_json(list(argv), env, f.root)
        shown.extend([out, err])
        return code

    for argv in (["doctor"], ["doctor", "--json"], ["connect", "model"], ["connect", "model", "--json"],
                 ["audit"], ["audit", "--json"]):
        assert run(*argv) in (0, 1), shown[-1]
    # a failed backend call: a document made now records the anthropic writer model, called with the canary key
    must(f, env, "new", "delta", "--template", "post", "--input", "title=Delta")
    step = json.loads(must(f, env, "add", "delta", "draft", "--scope=document", "--body", "Draft it.",
                           "--json"))["step"]
    assert run("run", "delta", step, "--no-review", "--no-steps") != 0
    # The failure came from the anthropic backend, with the canary key, whichever extras are installed: without the
    # `anthropic` SDK the error names it; with it, the SDK's call to ANTHROPIC_BASE_URL (the closed port) fails.
    failed = shown[-2] + shown[-1]
    assert "anthropic" in failed.lower() or "127.0.0.1:9 " in failed, failed
    # a failed publish: the webhook (its secret) and the notification of the failure (its URL)
    assert run("publish", json_cases.DOC, "s001", "--to", "hook") != 0
    assert any("hook" in s for s in shown[-2:])
    with serve_running(f, env) as srv:
        for path in ("/", "/settings", "/api/workspace", "/api/settings", f"/api/docs/{json_cases.DOC}/state"):
            shown.append(get(srv.port, path, srv.cookies)[1])
    shown.extend(srv.output)
    for text in shown:
        assert CANARY not in (text or "")
    files = [p for p in f.root.rglob("*") if p.is_file()]
    assert [p for p in files if CANARY.encode() in p.read_bytes()] == []


def test_keychain_key_never_reaches_a_child(monkeypatch, tmp_path):
    """A key only in the keychain, read and used for a model call in this process, is absent from this process's
    environment and from the environment of a step plugin and of a `command` destination it starts afterwards."""
    import types
    from types import SimpleNamespace as NS

    from dockitchen import keys
    from dockitchen.backends import get_backend
    from dockitchen.engine import step_host
    from dockitchen.engine.document import Document
    from dockitchen.publishers.command import CommandDestination
    store = {("dockitchen", name): CANARY for name in keys.BACKEND_KEYS}
    keyring = types.ModuleType("keyring")
    keyring.get_password = lambda service, name: store.get((service, name))
    monkeypatch.setitem(sys.modules, "keyring", keyring)
    for name in keys.KNOWN:
        monkeypatch.delenv(name, raising=False)
    calls = []

    def completion(**kw):
        calls.append(kw)
        return NS(choices=[NS(message=NS(content="hi"))], model="m", usage=NS(prompt_tokens=1, completion_tokens=1))

    monkeypatch.setitem(sys.modules, "litellm", NS(completion=completion, completion_cost=lambda r: 0.0))
    get_backend("litellm").complete("s", "u", "openai/gpt-x")
    assert calls[0]["api_key"] == CANARY                # read from the keychain and used for the call
    assert CANARY not in repr(dict(os.environ))
    dump = tmp_path / "env.txt"
    script = tmp_path / "dump.py"
    script.write_text(f"import json, os, sys\nopen({str(dump)!r}, 'a').write(repr(dict(os.environ)) + '\\n')\n"
                      "sys.stdin.readline()\nprint(json.dumps({'type': 'result', 'document': 'x'}))\n")
    manifest = {"name": "dump", "api_version": 1, "kind": "step", "command": ["{python}", "dump.py"],
                "secrets": ["ECHO_TOKEN"], "_path": str(tmp_path / "plugin.yaml")}
    job = {"document": "x", "target": None, "note": "", "params": {}, "sources": {}, "run_dir": str(tmp_path),
           "doc_root": str(tmp_path)}
    res = step_host.run_plugin_step(manifest, job, model_cb=lambda *a, **k: "")
    assert res.error is None, res.error
    CommandDestination().publish(Document.parse("# T\n\nHi.\n"), {"argv": [sys.executable, str(script)]})
    seen = dump.read_text().splitlines()
    assert len(seen) == 2 and all("PATH" in line for line in seen)
    assert CANARY not in dump.read_text()


def _post(port: int, path: str, headers: dict, body: str = "{}") -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request("POST", path, body=body.encode(), headers={"Host": f"127.0.0.1:{port}", **headers})
        r = conn.getresponse()
        r.read()
        return r.status
    finally:
        conn.close()


@pytest.fixture(scope="module")
def case_ws(tmp_path_factory):
    return json_cases.build(tmp_path_factory.mktemp("appcase"))


def test_serve_needs_a_signed_in_session(case_ws, tmp_path):
    """Every page and API call needs a session made by signing in to this server: none, a forged one, or one another
    server signed (its own key) is refused (401 for the API), and the sign-in page is the only way in."""
    f = case_ws
    env = {**f.env, "TMPDIR": tempfile.mkdtemp(prefix="dksec-")}
    with serve_running(f, env, "a") as a, serve_running(f, env, "b") as b:
        assert a.port != b.port and a.cookies != b.cookies and len(a.csrf) >= 32
        assert get(a.port, "/api/workspace")[0] == 401
        assert get(a.port, "/")[0] == 303 and get(a.port, "/signin")[0] == 200
        forged = "; ".join(c + "x" for c in a.cookies.split("; "))     # each value no longer its signature
        assert get(a.port, "/api/workspace", forged)[0] == 401
        assert get(a.port, "/api/workspace", b.cookies)[0] == 401
        assert get(b.port, "/api/workspace", a.cookies)[0] == 401
        assert get(a.port, "/api/workspace", a.cookies)[0] == 200 and get(b.port, "/api/workspace", b.cookies)[0] == 200


def test_serve_refuses_cross_site_changes(case_ws, tmp_path):
    """A change needs the server's own Origin, a JSON body and the session's CSRF token in a header: each one missing
    or wrong is 403."""
    f = case_ws
    with serve_running(f, {**f.env, "TMPDIR": tempfile.mkdtemp(prefix="dksec-")}) as srv:
        port = srv.port
        good = {"Cookie": srv.cookies, "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json",
                serve_proc.CSRF: srv.csrf}
        change = '{"name": "claims"}'                                     # a real write route: make a token
        assert _post(port, "/api/tokens.create", good, change) == 201          # the checks pass
        bad = [{k: v for k, v in good.items() if k != serve_proc.CSRF},
               {**good, serve_proc.CSRF: "x" * len(srv.csrf)},
               {k: v for k, v in good.items() if k != "Origin"},
               {**good, "Origin": "http://evil.example.com"},
               {**good, "Origin": f"http://127.0.0.1:{port + 1}"},
               {**good, "Content-Type": "text/plain"},
               {**good, "Content-Type": "application/x-www-form-urlencoded"},
               {**good, "Content-Type": "multipart/form-data; boundary=x"}]
        for headers in bad:
            assert _post(port, "/api/tokens.create", headers, change) == 403, headers


def _node_exists(node: str) -> bool:
    """Does the test node `file::name` (or `file::Class::name`, any `[param]` cut) exist in the source?"""
    file, *names = node.split("::")
    path = ROOT / file
    if not path.is_file() or not names:
        return False
    body = ast.parse(path.read_text(encoding="utf-8")).body
    for name in (n.split("[", 1)[0] for n in names):
        found = next((n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                      and n.name == name), None)
        if found is None:
            return False
        body = getattr(found, "body", [])
    return True


def test_every_claim_has_a_test_and_back():
    """Each `<!-- claim: id -->` in SECURITY.md has a test in CLAIMS, each CLAIMS entry a claim, and each test
    exists."""
    markers = re.findall(r"<!-- claim: ([a-z0-9-]+) -->", (ROOT / "SECURITY.md").read_text(encoding="utf-8"))
    assert len(markers) == len(set(markers)), "a claim id is used twice"
    assert set(markers) == set(CLAIMS), (f"claims without a test: {sorted(set(markers) - set(CLAIMS))}; "
                                         f"tests without a claim: {sorted(set(CLAIMS) - set(markers))}")
    missing = {k: v for k, v in CLAIMS.items() if not _node_exists(v)}
    assert missing == {}, f"claim tests that do not exist: {missing}"
