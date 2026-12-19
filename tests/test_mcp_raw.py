"""Step 2.4, Task 10: `dockitchen mcp`, driven by a scripted raw JSON-RPC client (one line per message).

The server is the real `python -m dockitchen mcp` in a child process on json_cases' workspace (document `alpha` with
a run draft s001, the fake backend). Review Focus 3: arguments shaped as flags or carrying shell text are refused (or
travel as data), nothing runs; outside any workspace the server starts, lists its tools, and every tool says "no
workspace"."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen import jobs, mcp_server, mcp_tools
from dockitchen.engine.steps import list_steps

DRAFT = json_cases.DRAFT


class Client:
    """A raw MCP client: writes one JSON line, reads one JSON line."""

    def __init__(self, cwd: Path, env: dict, stderr: Path):
        self.err = stderr.open("w")
        self.proc = subprocess.Popen([sys.executable, "-m", "dockitchen", "mcp"], cwd=cwd, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err,
                                     text=True, encoding="utf-8")
        self.n = 0
        self.lines: list[str] = []      # every stdout line read

    def send(self, obj) -> None:
        self.proc.stdin.write((obj if isinstance(obj, str) else json.dumps(obj)) + "\n")
        self.proc.stdin.flush()

    def read(self) -> dict:
        line = self.proc.stdout.readline()
        assert line, "the server closed stdout"
        self.lines.append(line)
        return json.loads(line)

    def request(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, **({"params": params} if params else {})})
        answer = self.read()
        assert answer["id"] == self.n, answer
        return answer

    def tool(self, name: str, **arguments) -> dict:
        answer = self.request("tools/call", {"name": name, "arguments": arguments})
        return answer["result"]

    def wait(self, job: str, timeout: float = 120) -> dict:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = self.tool("job_status", job=job)["structuredContent"]
            if st.get("status") != "running":
                return st
            time.sleep(0.1)
        raise AssertionError(f"job {job} still running")

    def close(self) -> tuple[int, str]:
        """Close stdin (EOF): the exit code and anything left on stdout."""
        self.proc.stdin.close()
        rest = self.proc.stdout.read()
        code = self.proc.wait(timeout=30)
        self.err.close()
        return code, rest


def _env(extra: dict) -> dict:
    env = {**os.environ, **extra}
    for k in json_cases.UNSET:
        env.pop(k, None)
    return env


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


@pytest.fixture
def client(ws, tmp_path):
    c = Client(ws.root, _env(ws.env), tmp_path / "server-stderr.txt")
    yield c
    if c.proc.poll() is None:
        c.proc.kill()
        c.proc.wait()
    c.err.close()


def tree(root: Path) -> dict[str, bytes]:
    """Every file under root (but .git) and its bytes."""
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(root).parts}


def test_initialize_negotiates_version(client):
    for version in mcp_server.PROTOCOL_VERSIONS:
        r = client.request("initialize", {"protocolVersion": version, "capabilities": {},
                                          "clientInfo": {"name": "raw", "version": "1"}})["result"]
        assert r["protocolVersion"] == version
    assert r["capabilities"] == {"tools": {"listChanged": False}}
    assert r["serverInfo"]["name"] == "dockitchen" and r["serverInfo"]["version"]
    assert "job_status" in r["instructions"]


def test_unknown_version_gets_the_first(client):
    r = client.request("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}})["result"]
    assert r["protocolVersion"] == mcp_server.PROTOCOL_VERSIONS[0] == "2025-11-25"


def test_tools_list_schemas_are_valid(client):
    tools = client.request("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == list(mcp_tools.TOOLS)
    for t in tools:
        jsonschema.Draft202012Validator.check_schema(t["inputSchema"])
        assert t["inputSchema"]["type"] == "object", t["name"]
        assert t["description"] and isinstance(t["annotations"]["readOnlyHint"], bool)


def test_every_tool_of_the_brief_is_there():
    assert set(mcp_tools.TOOLS) == {
        "workspace", "list_documents", "status", "list_templates", "show_template", "diff", "review_points", "new_document", "draft",
        "run_step", "review", "apply_points", "branch", "loop", "replay", "pick_version", "request_publish",
        "comment_add", "comment_list", "comment_reply", "comment_resolve", "claim", "unclaim", "claims",
        "job_status", "job_result", "job_cancel", "add_image", "make_image", "remove_image", "edit", "rebuild"}


def test_ping(client):
    assert client.request("ping")["result"] == {}


def test_unknown_method_32601(client):
    r = client.request("resources/list")
    assert r["error"]["code"] == -32601 and "resources/list" in r["error"]["message"]


def test_unknown_tool_32602(client):
    r = client.request("tools/call", {"name": "rm", "arguments": {}})
    assert r["error"]["code"] == -32602 and "rm" in r["error"]["message"]
    r = client.request("tools/call", {"name": "status", "arguments": ["alpha"]})
    assert r["error"]["code"] == -32602


def test_parse_error_32700(client):
    client.send("{not json")
    r = client.read()
    assert r == {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": r["error"]["message"]}}
    assert client.request("ping")["result"] == {}          # still serving


def test_batch_array_32600(client):
    client.send([{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    r = client.read()
    assert r["id"] is None and r["error"]["code"] == -32600
    client.send({"jsonrpc": "2.0", "id": 7, "method": 3})
    assert client.read()["error"]["code"] == -32600


def test_notification_gets_no_reply(client):
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    client.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
    client.send({"jsonrpc": "2.0", "id": 99, "result": {}})        # a response to nothing: ignored too
    client.n = 41
    assert client.request("ping") == {"jsonrpc": "2.0", "id": 42, "result": {}}     # the next line is the ping's


def test_eof_exits_zero(client):
    client.request("ping")
    assert client.close() == (0, "")


def test_stdout_is_only_protocol(client, ws):
    """Tools whose commands write to stderr (git, a run), a refused argument, a bad line: stdout has only answers."""
    client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    client.request("tools/list")
    client.tool("status", doc="alpha")
    client.tool("status", doc="nope")
    client.tool("diff", doc="alpha", a="s001")
    client.tool("claim", doc="alpha", note="mine")
    client.tool("replay", doc="alpha", step="seed", yes=False)
    client.tool("status", doc="--help")
    client.send("[]")
    client.read()
    code, rest = client.close()
    assert code == 0 and rest == ""
    for line in client.lines:
        msg = json.loads(line)
        assert msg["jsonrpc"] == "2.0" and "id" in msg and ("result" in msg) != ("error" in msg), line


def test_status_tool_returns_structured_content(client):
    r = client.tool("status", doc="alpha")
    assert r["isError"] is False
    obj = r["structuredContent"]
    assert obj["doc"] == "alpha" and obj["current"] == "s001" and obj["code"] == 0
    assert r["content"] == [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}]
    bad = client.tool("status", doc="nope")
    assert bad["isError"] is True and set(bad["structuredContent"]) == {"error", "code"}


def test_review_points_tool_is_read_only(client, ws):
    """review_points lists a review's numbered points (who, number, severity, picked) and changes nothing."""
    step = json_cases.add_review(ws)
    json_cases._must(["meta-review", "alpha", step], ws.env, ws.root)       # the meta-reviewer picks point 1
    before = tree(ws.root)
    r = client.tool("review_points", doc="alpha", step=step)
    assert r["isError"] is False, r
    obj = r["structuredContent"]
    assert obj["step"] == step and obj["picked"] == ["1. Cut the intro."]
    assert obj["points"] == [{"reviewer": "editor", "number": 1, "severity": "high", "text": "Cut the intro.",
                              "picked": True}]
    assert tree(ws.root) == before
    bad = client.tool("review_points", doc="alpha", step="s001")       # a draft, not a review
    assert bad["isError"] is True and "not a review" in bad["structuredContent"]["error"]
    assert next(t for t in mcp_tools.listing() if t["name"] == "review_points")["annotations"]["readOnlyHint"] is True


def test_flag_like_argument_refused(client, ws):
    """Review Focus 3: a flag-shaped document, shell text as a step: refused naming the field, nothing run."""
    before = tree(ws.root)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws.root, capture_output=True, text=True).stdout
    for name, args, field in [
            ("status", {"doc": "--yes"}, "arguments.doc"),
            ("draft", {"doc": "--yes", "instruction": "x"}, "arguments.doc"),
            ("run_step", {"doc": "alpha", "step": "s1; rm -rf ~"}, "arguments.step"),
            ("replay", {"doc": "alpha", "step": "--yes", "yes": True}, "arguments.step"),
            ("pick_version", {"doc": "alpha", "version": "-s001"}, "arguments.version"),
            ("show_template", {"template": "--help"}, "arguments.template"),
            ("review_points", {"doc": "--yes", "step": "s001"}, "arguments.doc"),
            ("review_points", {"doc": "alpha", "step": "-s001; rm"}, "arguments.step"),
            ("review", {"doc": "alpha", "reviewers": ["--all"]}, "arguments.reviewers[0]"),
            ("comment_resolve", {"doc": "alpha", "id": "--note=x"}, "arguments.id"),
            ("job_status", {"job": "../../etc"}, "arguments.job"),
            ("loop", {"doc": "alpha", "step": "s001", "until": "--yes", "yes": True}, "arguments.until"),
            ("request_publish", {"doc": "alpha", "target": "-x"}, "arguments.target"),
            ("status", {"doc": "alpha", "extra": 1}, "unknown key 'extra'"),
            ("status", {}, "missing doc"),
            ("claim", {"doc": "alpha", "note": "see {step}"}, "arguments.note"),
            ("comment_add", {"doc": "alpha", "body": "b", "quote": "use {file:body.md}"}, "arguments.quote"),
            ("request_publish", {"doc": "alpha", "settings": {"slug": "{step}"}}, "arguments.settings.slug")]:
        r = client.tool(name, **args)
        assert r["isError"] is True, (name, r)
        assert field in r["structuredContent"]["error"], (name, r)
        assert r["structuredContent"]["code"] == 2
    assert tree(ws.root) == before
    assert not (ws.root / jobs.DIR).exists()
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws.root, capture_output=True, text=True).stdout == head


def test_shell_text_travels_as_data(client, ws):
    """A body with newlines, `$(...)`, quotes and `{step}`, inputs with quotes: stored as given, never run."""
    canary = ws.root.parent / "pwned"
    body = f"line one\n$(touch {canary}) `touch {canary}` \"dq\" 'sq' {{step}} --yes\n"
    r = client.tool("comment_add", doc="alpha", body=body, quote="Some words.")
    assert r["isError"] is False, r
    cid = r["structuredContent"]["comment"]["id"]
    saved = yaml.safe_load((ws.docs / "alpha" / "comments" / f"{cid}.yaml").read_text())
    assert saved["body"] == body and saved["anchor_quote"] == "Some words."
    title = 'He said "hi" & it\'s $(touch ' + str(canary) + ")"
    r = client.tool("new_document", doc="beta", template="post", inputs={"title": title, "audience": "a\nb"})
    assert r["isError"] is False, r
    assert title in (ws.docs / "beta" / "recipe" / "seed.md").read_text()
    assert not canary.exists()
    assert [p.name for p in (ws.root / mcp_tools.STATE).iterdir()] == [".gitignore"]   # a sync tool's files: gone


def test_outside_workspace_tools_error(tmp_path):
    """Review Focus 3: no workspace anywhere: the server starts, lists its tools, and every tool says why."""
    home = tmp_path / "home"
    home.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    env = _env({"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config")})
    env.pop("DOCKITCHEN_WORKSPACE", None)
    c = Client(empty, env, tmp_path / "err.txt")
    try:
        assert c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})["result"]
        assert len(c.request("tools/list")["result"]["tools"]) == len(mcp_tools.TOOLS)
        for name in ("workspace", "status", "draft", "job_status"):
            r = c.tool(name, doc="alpha", instruction="x", job="j20261213-000000-abcdef")
            assert r["isError"] is True and r["structuredContent"]["error"].startswith("no workspace: "), r
        code, rest = c.close()
    finally:
        if c.proc.poll() is None:
            c.proc.kill()
    assert code == 0 and rest == ""
    assert list(empty.iterdir()) == []
    assert "no workspace" in (tmp_path / "err.txt").read_text()


def test_draft_job_then_result(client, ws):
    ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    instruction = "Redraft it for buyers.\n$(rm -rf ~) {step} {file:x} \"quoted\"\n"
    r = client.tool("draft", doc="alpha", instruction=instruction)
    assert r["isError"] is False, r
    started = r["structuredContent"]
    assert started["status"] == "running" and started["doc"] == "alpha"
    st = client.wait(started["job"])
    assert st["status"] == "done" and st["job_code"] == 0, st
    res = client.tool("job_result", job=started["job"])
    assert res["isError"] is False
    step = res["structuredContent"]["step"]
    assert step and step != "s001" and res["structuredContent"]["path"] == f"docs/alpha/build/{step}"
    made = {s.id: s for s in list_steps("alpha")}[step]
    assert made.action == "draft" and made.scope == "document" and made.body == instruction


def test_second_job_on_a_document_refused(client, ws):
    ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    first = jobs.start(ws.root, "draft", "alpha", [["status", "alpha"]])
    try:
        # the worker may already be done: only a refusal that names the first job counts
        r = client.tool("run_step", doc="alpha", step="s001", no_review=True)
        if r["isError"]:
            assert r["structuredContent"]["error"] == f"job {first['job']} is still running on alpha"
        else:
            client.wait(r["structuredContent"]["job"])
    finally:
        while jobs.status(first["job"], ws.root)["status"] == "running":
            time.sleep(0.1)


def test_plan_without_yes_is_synchronous(client, ws):
    r = client.tool("replay", doc="alpha", step="seed", yes=False)
    assert r["isError"] is False and "job" not in r["structuredContent"]
    assert r["structuredContent"]["calls"] == 1
    assert not (ws.root / jobs.DIR).exists()


def test_review_defaults_to_the_panel(client, ws):
    ws.responses.write_text(json.dumps(["<text>1. Too slow.</text>"] * 3))
    st = client.wait(client.tool("review", doc="alpha")["structuredContent"]["job"])
    assert st["status"] == "done", st
    made = {s.id: s for s in list_steps("alpha")}[st["step"]]
    assert made.action == "review" and made.reviewers == ["editor"] and made.scope == "document"


def test_handle_in_process():
    ctx = mcp_server.Context(root=None, error="none here")
    assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, ctx) is None
    r = mcp_server.handle({"jsonrpc": "2.0", "id": "a", "method": "tools/call",
                           "params": {"name": "claims", "arguments": {}}}, ctx)
    assert r["result"]["isError"] and r["result"]["structuredContent"]["error"] == "no workspace: none here"


# --- fix round 1 ---

def test_bad_bytes_and_long_lines_are_parse_errors(client):
    """A line that is not UTF-8, or longer than MAX_LINE: -32700 with id null, and the server keeps serving."""
    client.n = 0
    stream = client.proc.stdin.buffer
    client.proc.stdin.flush()
    stream.write(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n{"x": "\xff"}\n'
                 b'{"jsonrpc": "2.0", "id": 2, "method": "ping"}\n')
    stream.write(b"[" * (mcp_server.MAX_LINE + 10) + b"\n" + b'{"jsonrpc": "2.0", "id": 3, "method": "ping"}\n')
    stream.flush()
    answers = [client.read() for _ in range(5)]
    assert answers[0] == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert answers[1]["id"] is None and answers[1]["error"]["code"] == -32700 and "UTF-8" in answers[1]["error"]["message"]
    assert answers[2] == {"jsonrpc": "2.0", "id": 2, "result": {}}
    assert answers[3]["id"] is None and answers[3]["error"]["code"] == -32700 and "longer" in answers[3]["error"]["message"]
    assert answers[4] == {"jsonrpc": "2.0", "id": 3, "result": {}}
    assert client.close() == (0, "")


def test_branch_instructions_never_reach_argv(client, ws):
    """A version's instruction (free text) goes through --versions-file: never in job.json, the log or argv."""
    secret = "Open with the customer's $(quote) {step}: CANARY-INSTRUCTION"
    versions = [{"name": "short", "instruction": secret}, {"name": "long", "instruction": "Make it longer."}]
    plan = client.tool("branch", doc="alpha", step="s001", versions=versions, then="none", yes=False)
    assert plan["isError"] is False, plan
    assert any(ln.startswith("version short:") for ln in plan["structuredContent"]["lines"])
    assert any(ln.startswith("version long:") for ln in plan["structuredContent"]["lines"])
    ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"] * 4))
    r = client.tool("branch", doc="alpha", step="s001", versions=versions, then="none", yes=True)
    assert r["isError"] is False, r
    job = r["structuredContent"]["job"]
    client.wait(job)
    d = ws.root / jobs.DIR / job
    for name in ("job.json", "log.txt"):
        assert "CANARY-INSTRUCTION" not in (d / name).read_text(), name
    calls = json.loads((d / "job.json").read_text())["calls"]
    assert calls == [["branch", "alpha", "s001", "--versions-file={file:versions.yaml}", "--then=none", "--yes"]]
    assert yaml.safe_load((d / "files" / "versions.yaml").read_text())["short"] == secret
    dup = client.tool("branch", doc="alpha", step="s001", versions=versions[:1] * 2, yes=False)
    assert dup["isError"] and "arguments.versions" in dup["structuredContent"]["error"]


def test_versions_file_matches_version(ws, tmp_path):
    """`branch --versions-file` plans the same versions as `--version`."""
    f = tmp_path / "v.yaml"
    f.write_text(yaml.safe_dump({"a": "Shorter: cut it.", "b": "Longer."}))
    by_file = json.loads(json_cases._must(["branch", "alpha", "s001", "--versions-file", str(f), "--then", "none",
                                           "--json"], ws.env, ws.root))
    by_flag = json.loads(json_cases._must(["branch", "alpha", "s001", "--version", "a: Shorter: cut it.",
                                           "--version", "b: Longer.", "--then", "none", "--json"], ws.env, ws.root))
    assert by_file["lines"] == by_flag["lines"]
    f.write_text("- not a mapping\n")
    code, out, _ = json_cases.run_json(["branch", "alpha", "s001", "--versions-file", str(f), "--json"], ws.env, ws.root)
    assert code == 2 and "versions-file" in json.loads(out)["error"]
    # Review P29-31: a version name that is not one, a file that is not UTF-8, a file over 1 MB
    for text, why in (({"a: --then x": "y"}, "bad version name"), (b"\xff\xfe not utf-8", "UnicodeDecodeError"),
                      (b"a: " + b"x" * 1_000_001, "over 1 MB")):
        if isinstance(text, dict):
            f.write_text(yaml.safe_dump(text))
        else:
            f.write_bytes(text)
        code, out, _ = json_cases.run_json(["branch", "alpha", "s001", "--versions-file", str(f), "--json"], ws.env,
                                           ws.root)
        assert code == 2 and why in json.loads(out)["error"], out


def test_unicode_tricks_refused_before_anything_is_written(client, ws):
    before = tree(ws.root)
    client.n += 1
    client.send('{"jsonrpc": "2.0", "id": %d, "method": "tools/call", "params": {"name": "draft", "arguments": '
                '{"doc": "alpha", "instruction": "bad \\ud800 text"}}}' % client.n)
    r = client.read()["result"]
    assert r["isError"] and "arguments.instruction" in r["structuredContent"]["error"]
    r = client.tool("run_step", doc="alpha", step="s٣٣٣")      # Arabic-Indic digits are not [0-9]
    assert r["isError"] and "arguments.step" in r["structuredContent"]["error"]
    r = client.tool("request_publish", doc="alpha", settings={"slug": "x" * (mcp_tools.SETTING_MAX + 1)})
    assert r["isError"] and "arguments.settings.slug" in r["structuredContent"]["error"]
    assert tree(ws.root) == before
    assert not (ws.root / jobs.DIR).exists()


def test_pick_version_waits_for_a_live_job(client, ws):
    """pick_version on a document a job is working on is refused, naming the job."""
    from dockitchen import portable
    job_id = jobs.new_id()
    d = jobs.ensure_dir(ws.root) / job_id
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"id": job_id, "tool": "draft", "doc": "alpha", "calls": [["status"]],
                                            "status": "running", "pid": None, "locked": True,
                                            "started_at": "2026-12-13T10:00:00+00:00", "workspace": str(ws.root)}))
    held = portable.hold_lock(d / jobs.ALIVE)
    try:
        r = client.tool("pick_version", doc="alpha", version="s001")
        assert r["isError"] and r["structuredContent"]["error"].startswith(f"job {job_id} is still running on alpha")
        assert client.tool("status", doc="alpha")["isError"] is False       # reading is fine
    finally:
        held.close()
    assert client.tool("pick_version", doc="alpha", version="s001")["isError"] is False


def test_max_line_counts_bytes_before_the_newline():
    """Review P32: a line of exactly MAX_LINE bytes (newline not counted) is read; one byte more is refused, and the
    next line is still read."""
    import io
    ok = b'"' + b"x" * (mcp_server.MAX_LINE - 2) + b'"'
    assert len(ok) == mcp_server.MAX_LINE
    got = list(mcp_server._lines(io.BytesIO(ok + b"\n" + ok + b"y\n" + b"next\n")))
    assert got[0] == ok.decode() + "\n"
    assert isinstance(got[1], mcp_server._BAD) and "longer than" in got[1]
    assert got[2] == "next\n" and len(got) == 3


def test_add_image_through_the_server(client, ws):
    """add_image's base64 data travels in one message line (up to 10 MB of image fits MAX_LINE) and lands at once."""
    import base64
    png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002"
                        "000001e221bc330000000049454e44ae426082")
    assert mcp_server.MAX_LINE > (10_000_000 // 3 + 1) * 4 + 1000
    r = client.tool("add_image", doc="alpha", target="p1", alt="A dot", data=base64.b64encode(png).decode())
    assert r["isError"] is False, r
    assert (ws.docs / "alpha" / r["structuredContent"]["image"]).read_bytes() == png
    assert list_steps("alpha")[-1].id == r["structuredContent"]["step"]
