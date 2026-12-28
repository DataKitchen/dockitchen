"""Destinations (Step 2.2b Task 8): the interface, the bundled file / command / webhook, lookup order, dry run."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from dockitchen import workspace
from dockitchen.engine.config import doc_paths
from dockitchen.engine.store import latest_run
from dockitchen.plugins import registry
from dockitchen.publishers import PublishResult, get_publisher
from dockitchen.publishers.base import Destination, LegacyFunction
from engine_helpers import DOC, FIRST, add
from fakecli import alive, kill

pytestmark = pytest.mark.usefixtures("engine_env")


@pytest.fixture
def drafted(cli):
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    code, out = cli("run", DOC, "s001", responses_list=[FIRST])
    assert code == 0, out
    return cli


def publish_step(publisher, **extra):
    add(DOC, "s002", after="s001", action="publish", publisher=publisher, extra=extra)


def published(doc=DOC):
    return doc_paths(doc).root / "published.json"


def record_of(out):
    """The YAML record after the `published ...` line (other lines, such as a canvas warning on stderr and the step
    line that ends stdout, are skipped)."""
    lines = out.splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.startswith("published "))
    assert sum(ln.startswith("step ") for ln in lines[i + 1:]) == 1
    return yaml.safe_load("\n".join(ln for ln in lines[i + 1:] if not ln.startswith(("warning:", "step "))))


def runs_of(step):
    d = doc_paths(DOC).build / step / "runs"
    return sorted(d.iterdir()) if d.is_dir() else []


# -- lookup ---------------------------------------------------------------------------------------------------------

def test_bundled_destinations_are_registered_and_satisfy_the_interface():
    for name in ("file", "command", "webhook"):
        p = registry.find("destination", name)
        assert p.source == "bundled"
        assert get_publisher(name).name == name
        assert isinstance(get_publisher(name), Destination)


def test_legacy_pack_function_wins_by_name(engine_env, tmp_path):
    pub = engine_env / "pubs"
    pub.mkdir()
    (pub / "mine.py").write_text("from dockitchen.publishers import PublishResult\n\n\n"
                                 "def mine(doc, settings):\n    return PublishResult('mine', {'x': 1})\n")
    ws = yaml.safe_load((engine_env / workspace.FILE).read_text())
    ws["publishers"]["mine"] = "pubs/mine.py"
    (engine_env / workspace.FILE).write_text(yaml.safe_dump(ws))
    workspace._load.cache_clear()
    d = get_publisher("mine")
    assert isinstance(d, LegacyFunction)
    assert d.publish(None, {}).record == {"x": 1}
    assert d.validate({}) == []


def test_a_publishers_map_entry_named_like_a_built_in_is_refused(engine_env, capsys):
    """0.7 (decision B): a built-in always wins, also over the old `publishers:` map; the publish warns "rename it"."""
    pub = engine_env / "pubs"
    pub.mkdir(exist_ok=True)
    (pub / "file.py").write_text("def file(doc, settings):\n    raise AssertionError('never used')\n")
    ws = yaml.safe_load((engine_env / workspace.FILE).read_text())
    ws["publishers"]["file"] = "pubs/file.py"
    (engine_env / workspace.FILE).write_text(yaml.safe_dump(ws))
    workspace._load.cache_clear()
    d = get_publisher("file")
    assert not isinstance(d, LegacyFunction)
    assert "rename it" in capsys.readouterr().err
    from dockitchen import publishers
    assert [(e.name, e.kind) for e in publishers.map_clashes()] == [("file", "destination")]


def test_legacy_function_dry_run_does_not_call_it():
    def boom(doc, settings):
        raise AssertionError("called")
    r = LegacyFunction(boom).publish(None, {}, dry_run=True)
    assert r == PublishResult(target="(dry run)", record={})


def _mine_plugin(engine_env, name):
    (engine_env / "plug").mkdir()
    (engine_env / "plug" / "plugin.yaml").write_text(
        "api_version: 1\nkind: destination\nmodule: mine.py\n")
    (engine_env / "plug" / "mine.py").write_text(
        "from dockitchen.publishers import PublishResult\n\n\nclass Mine:\n    name = 'file'\n"
        "    def validate(self, settings): return []\n"
        "    def preview(self, doc, settings): return 'mine'\n"
        "    def publish(self, doc, settings, dry_run=False): return PublishResult('mine', {})\n\n\n"
        "DESTINATION = Mine\n")
    ws = yaml.safe_load((engine_env / workspace.FILE).read_text())
    ws["plugins"] = {name: "plug/plugin.yaml"}
    (engine_env / workspace.FILE).write_text(yaml.safe_dump(ws))
    workspace._load.cache_clear()


def test_destination_plugin_from_manifest_is_used(engine_env):
    _mine_plugin(engine_env, "mine")
    assert get_publisher("mine").preview(None, {}) == "mine"
    assert registry.find("destination", "mine").source.startswith("workspace:")


def test_destination_plugin_named_like_a_builtin_is_refused(engine_env):
    """0.7 P2: a built-in always wins a name clash (before, a workspace manifest named `file` replaced the built-in)."""
    _mine_plugin(engine_env, "file")
    assert registry.find("destination", "file").source == "bundled"
    assert type(get_publisher("file")).__name__ == "FileDestination"
    [clash] = [e for e in registry.refused() if e.name == "file"]
    assert clash.kind == "destination" and clash.source.startswith("workspace:")
    assert "built-in destination named file" in clash.reason and "rename it" in clash.reason


def test_manifest_without_module_is_refused(engine_env):
    (engine_env / "plug").mkdir()
    (engine_env / "plug" / "plugin.yaml").write_text("api_version: 1\nkind: destination\n")
    ws = yaml.safe_load((engine_env / workspace.FILE).read_text())
    ws["plugins"] = {"nomod": "plug/plugin.yaml"}
    (engine_env / workspace.FILE).write_text(yaml.safe_dump(ws))
    workspace._load.cache_clear()
    with pytest.raises(ValueError, match="module"):
        get_publisher("nomod")


def test_unknown_publisher_names_known():
    with pytest.raises(ValueError, match=r"unknown publisher: nope; .*file"):
        get_publisher("nope")


# -- file -----------------------------------------------------------------------------------------------------------

def test_file_writes_markdown_and_records_published_json(drafted, engine_env):
    publish_step("file", path="out/{slug}.md", slug="my-post")
    code, out = drafted("publish", DOC, "s002")
    assert code == 0, out
    target = engine_env / "out" / "my-post.md"
    assert "# Title" in target.read_text() and "<!--" not in target.read_text()
    assert any(ln.startswith("published s002 with file; run dir: ") for ln in out.splitlines())
    assert record_of(out) == {"path": "out/my-post.md"}
    assert json.loads(published().read_text())["file"]["path"] == "out/my-post.md"
    assert latest_run(DOC, "s002") is not None


def test_file_html_format(drafted, engine_env):
    publish_step("file", path="out/{slug}.html", slug="p", format="html")
    assert drafted("publish", DOC, "s002")[0] == 0
    html = (engine_env / "out" / "p.html").read_text()
    assert "<h1>Title</h1>" in html and "<p>One.</p>" in html


@pytest.mark.parametrize("path", ["../escape/{slug}.md", "/tmp/abs-{slug}.md", "out/../../x.md"])
def test_file_path_escape_refused(drafted, engine_env, path):
    publish_step("file", path=path, slug="s")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "inside the workspace" in out
    assert not published().exists() and runs_of("s002") == []
    assert not (engine_env.parent / "escape").exists()


@pytest.mark.parametrize("link", ["file-out", "file-in", "folder-out", "folder-in"])
def test_file_never_writes_through_a_symlink(drafted, engine_env, tmp_path, link):
    """T8-4: a symlink at the target, or a folder on its way, is refused, whether it points out of the workspace or at
    another file inside it; neither file behind it changes."""
    outside, inside = tmp_path / "outside", engine_env / "keep"
    for d in (outside, inside):
        d.mkdir(exist_ok=True)
        (d / "p.md").write_text("precious\n")
    (engine_env / "out").mkdir()
    if link.startswith("file"):
        (engine_env / "out" / "p.md").symlink_to((outside if link == "file-out" else inside) / "p.md")
        publish_step("file", path="out/{slug}.md", slug="p")
    else:
        (engine_env / "out" / "via").symlink_to(outside if link == "folder-out" else inside)
        publish_step("file", path="out/via/{slug}.md", slug="p")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and ("symlink" in out or "inside the workspace" in out), out
    assert (outside / "p.md").read_text() == (inside / "p.md").read_text() == "precious\n"
    assert not published().exists()


def test_file_missing_path_and_bad_format_are_bad_input(drafted):
    publish_step("file")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "path" in out
    publish_step("file", path="a.md", format="pdf")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "format" in out
    assert runs_of("s002") == [] and not published().exists()


# -- command --------------------------------------------------------------------------------------------------------

def test_command_gets_document_on_stdin_and_env(drafted, tmp_path):
    script = tmp_path / "sink.py"
    out_file = tmp_path / "got.json"
    script.write_text("import json, os, sys\n"
                      f"json.dump({{'doc': os.environ['DOCKITCHEN_DOC'], 'slug': os.environ['DOCKITCHEN_SLUG'],"
                      f" 'stdin': sys.stdin.read(), 'secret': os.environ.get('SECRET_THING')}}, open({str(out_file)!r}, 'w'))\n"
                      "print('one')\nprint('two')\n")
    publish_step("command", argv=[sys.executable, str(script)], slug="cmd-slug")
    code, out = drafted("publish", DOC, "s002")
    assert code == 0, out
    got = json.loads(out_file.read_text())
    assert got["doc"] == DOC and got["slug"] == "cmd-slug" and "# Title" in got["stdin"]
    assert record_of(out) == {"exit": 0, "stdout": "one\ntwo"}
    rec = json.loads(published().read_text())["command"]      # 0.5.2 (B6): a command publish is recorded too
    assert rec["kind"] == "command" and rec["step"] == "s002" and rec["slug"] == "cmd-slug" and "url" not in rec


def test_command_env_is_minimal(drafted, tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "hunter2")
    script = tmp_path / "env.py"
    script.write_text("import os\nprint(sorted(os.environ))\n")
    publish_step("command", argv=[sys.executable, str(script)])
    code, out = drafted("publish", DOC, "s002")
    assert code == 0 and "SOME_API_KEY" not in out and "DOCKITCHEN_DOC" in out


def test_command_stdout_keeps_last_20_lines(drafted, tmp_path):
    script = tmp_path / "many.py"
    script.write_text("for i in range(50): print(i)\n")
    publish_step("command", argv=[sys.executable, str(script)])
    code, out = drafted("publish", DOC, "s002")
    assert code == 0
    rec = record_of(out)
    assert rec["stdout"].splitlines() == [str(i) for i in range(30, 50)]


def test_command_failure_leaves_nothing(drafted, tmp_path):
    script = tmp_path / "bad.py"
    script.write_text("import sys\nprint('boom happened', file=sys.stderr)\nsys.exit(3)\n")
    publish_step("command", argv=[sys.executable, str(script)])
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "boom happened" in out and "3" in out
    assert runs_of("s002") == [] and not published().exists()


def test_command_missing_program_and_bad_argv(drafted):
    publish_step("command", argv=["/no/such/program-xyz"])
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "program-xyz" in out
    publish_step("command", argv="echo hi")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "argv" in out
    assert runs_of("s002") == []


def test_command_runs_without_a_shell(drafted, tmp_path):
    marker = tmp_path / "pwned"
    publish_step("command", argv=["echo", f"x; touch {marker}"])
    assert drafted("publish", DOC, "s002")[0] == 0
    assert not marker.exists()


def test_command_timeout_kills_the_whole_process_group(engine_env, tmp_path, monkeypatch):
    """T8-1: on a timeout the program and every child it started are killed, so a publish script's `git push` cannot
    finish after DocKitchen reported the failure."""
    import time
    from dockitchen.engine.document import Document
    from dockitchen.publishers import command
    monkeypatch.setattr(command, "TIMEOUT", 2)
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "spawn.py"
    script.write_text("import subprocess, sys, time\n"
                      "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
                      " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                      f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
                      "time.sleep(60)\n")
    start = time.monotonic()
    with pytest.raises(ValueError, match="did not finish in 2 s"):
        get_publisher("command").publish(Document.parse("# T\n\nText.\n"),
                                         {"argv": [sys.executable, str(script)]})
    assert time.monotonic() - start < 20
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 5
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not alive(pid)


# -- webhook --------------------------------------------------------------------------------------------------------

@pytest.fixture
def server():
    seen = []
    state = {"status": 200}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append({"auth": self.headers.get("Authorization"), "ctype": self.headers.get("Content-Type"),
                         "body": json.loads(body)})
            self.send_response(state["status"])
            self.end_headers()
            self.wfile.write(b"nope")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/hook", seen, state
    srv.shutdown()


def test_webhook_posts_json_with_bearer(drafted, server, monkeypatch):
    url, seen, _ = server
    monkeypatch.setenv("HOOK_TOKEN", "s3cret-value")
    publish_step("webhook", url=url, secret="HOOK_TOKEN", slug="w")
    code, out = drafted("publish", DOC, "s002")
    assert code == 0, out
    assert seen[0]["auth"] == "Bearer s3cret-value" and seen[0]["ctype"] == "application/json"
    assert set(seen[0]["body"]) == {"slug", "title", "markdown", "html"}
    assert seen[0]["body"]["slug"] == "w" and seen[0]["body"]["title"] == "Title"
    assert record_of(out) == {"status": 200}
    assert "s3cret-value" not in out
    assert not published().exists()


def test_webhook_without_secret_sends_no_auth(drafted, server):
    url, seen, _ = server
    publish_step("webhook", url=url)
    assert drafted("publish", DOC, "s002")[0] == 0
    assert seen[0]["auth"] is None


def test_webhook_500_leaves_nothing_and_hides_secret(drafted, server, monkeypatch):
    url, seen, state = server
    state["status"] = 500
    monkeypatch.setenv("HOOK_TOKEN", "s3cret-value")
    publish_step("webhook", url=url, secret="HOOK_TOKEN")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "500" in out and "s3cret-value" not in out
    assert runs_of("s002") == [] and not published().exists()


def test_webhook_error_and_preview_hide_url_userinfo_and_query(drafted, server):
    """T8-3: a Slack- or Discord-style URL carries its secret in the query or the user part; errors and the dry run
    show only scheme, host and path."""
    url, _, state = server
    state["status"] = 500
    publish_step("webhook", url=url + "?token=tok-456#frag")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "answered 500" in out and url in out
    assert "tok-456" not in out and "frag" not in out
    publish_step("webhook", url=url.replace("http://", "http://user:pw-123@") + "?token=tok-456")
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 0 and url in out and "pw-123" not in out and "tok-456" not in out
    publish_step("webhook", url="http://user:pw-123@127.0.0.1:9/hook?token=tok-456")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "failed" in out and "pw-123" not in out and "tok-456" not in out


def test_webhook_missing_key_and_bad_url(drafted, server, monkeypatch):
    url, seen, _ = server
    monkeypatch.delenv("NOT_SET_KEY", raising=False)
    publish_step("webhook", url=url, secret="NOT_SET_KEY")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "NOT_SET_KEY" in out and seen == []
    publish_step("webhook", url="ftp://x/y")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "url" in out
    publish_step("webhook", url="http://127.0.0.1:1/none")      # refused connection
    assert drafted("publish", DOC, "s002")[0] == 2
    assert runs_of("s002") == []


# -- dry run --------------------------------------------------------------------------------------------------------

def test_dry_run_writes_nothing(drafted, engine_env, tmp_path):
    publish_step("file", path="out/{slug}.md", slug="dry")
    before = sorted(p for p in doc_paths(DOC).root.rglob("*"))
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 0, out
    assert "out/dry.md" in out and not out.startswith("published")
    assert not (engine_env / "out").exists() and not published().exists() and runs_of("s002") == []
    assert sorted(p for p in doc_paths(DOC).root.rglob("*")) == before


def test_dry_run_command_and_webhook_do_not_run(drafted, tmp_path, server):
    url, seen, _ = server
    marker = tmp_path / "ran"
    publish_step("command", argv=["touch", str(marker)])
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 0 and "touch" in out and not marker.exists()
    publish_step("webhook", url=url)
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 0 and url in out and seen == []


def test_dry_run_still_validates(drafted):
    publish_step("file", path="../x.md", slug="s")
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 2


def test_dry_run_of_legacy_publisher_calls_nothing(drafted, engine_env):
    pub = engine_env / "pubs"
    pub.mkdir()
    (pub / "legacy.py").write_text("def legacy(doc, settings):\n    raise AssertionError('called')\n")
    ws = yaml.safe_load((engine_env / workspace.FILE).read_text())
    ws["publishers"]["legacy"] = "pubs/legacy.py"
    (engine_env / workspace.FILE).write_text(yaml.safe_dump(ws))
    workspace._load.cache_clear()
    publish_step("legacy")
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 0 and runs_of("s002") == []


def test_command_kills_its_group_on_any_exception(engine_env, tmp_path, monkeypatch):
    """Re-review 1: an interrupt (here KeyboardInterrupt from communicate) kills the program's whole group too."""
    import subprocess
    import time
    from dockitchen.engine.document import Document
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "spawn.py"
    script.write_text("import subprocess, sys, time\n"
                      "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
                      " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                      f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
                      "time.sleep(60)\n")
    real = subprocess.Popen.communicate
    first = []

    def interrupted(self, *a, **kw):
        if not first:
            first.append(1)
            deadline = time.monotonic() + 10
            while not pidfile.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            raise KeyboardInterrupt
        return real(self, *a, **kw)

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupted)
    with pytest.raises(KeyboardInterrupt):
        get_publisher("command").publish(Document.parse("# T\n\nText.\n"), {"argv": [sys.executable, str(script)]})
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 5
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not alive(pid)


def test_command_kill_gives_up_reading_an_escaped_child(engine_env, tmp_path, monkeypatch):
    """Re-review 2: a grandchild that left the group (setsid) and holds stdout cannot hang the publish after the
    kill: the read after it has a short limit."""
    import time
    from dockitchen.engine.document import Document
    from dockitchen.publishers import command
    monkeypatch.setattr(command, "TIMEOUT", 1)
    monkeypatch.setattr(command, "REAP_TIMEOUT", 1, raising=False)
    pidfile = tmp_path / "escaped.pid"
    script = tmp_path / "escape.py"
    script.write_text("import subprocess, sys, time\n"
                      "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],"
                      " start_new_session=True)\n"
                      f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
                      "time.sleep(60)\n")
    start = time.monotonic()
    try:
        with pytest.raises(ValueError, match="did not finish"):
            get_publisher("command").publish(Document.parse("# T\n\nText.\n"),
                                             {"argv": [sys.executable, str(script)]})
        assert time.monotonic() - start < 15
    finally:
        if pidfile.exists():
            kill(int(pidfile.read_text()))
