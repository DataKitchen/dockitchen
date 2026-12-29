"""Step 2.6 M1, Task 19 (C16): `tests/test_mcp_raw.py`'s 29 tests, one to one, against the MCP over streamable HTTP.

The server is a real `served` instance (uvicorn in a thread, embedded Postgres, the fake backend) on json_cases'
workspace (document `alpha` with a run draft s001), reached by a raw client: one POST per JSON-RPC message with a
valid bearer token, the answer read from JSON or SSE. Rows the plan marks "same" keep the stdio test's name and
assertions (every result now also names the instance); the stdio-framing rows get the HTTP check that guards the
same thing. Review Focus 3: arguments shaped as flags or carrying shell text are refused (or travel as data),
nothing runs; the tools work only in the instance's workspace."""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jsonschema
import mcp.types as types
import pytest
import yaml
from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS

import json_cases
from dockitchen import jobs, mcp_tools, portable
from dockitchen.engine.steps import list_steps
from dockitchen.server import mcp_http, middleware
from dockitchen.server.models import Job
from server.mcp_helpers import ACCEPT, Raw, VersionedRaw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DRAFT = json_cases.DRAFT


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path / "cases")
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


@pytest.fixture
def server(ws, served):
    return served(workspace=ws.root)


@pytest.fixture
def client(server):
    c = VersionedRaw(server["url"], token_for(server))
    c.initialize()
    yield c
    c.close()


# The versions the retired stdio `dockitchen mcp` negotiated (Step 2.4); its clients must find one of them here.
STDIO_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

# Task 19's table: every test of the retired tests/test_mcp_raw.py (29) and its counterpart in this file (C16).
PORTED_FROM_STDIO = {
    **{name: name for name in (
        "test_initialize_negotiates_version", "test_tools_list_schemas_are_valid",
        "test_every_tool_of_the_brief_is_there", "test_ping", "test_unknown_method_32601", "test_unknown_tool_32602",
        "test_parse_error_32700", "test_notification_gets_no_reply", "test_status_tool_returns_structured_content",
        "test_review_points_tool_is_read_only", "test_flag_like_argument_refused", "test_shell_text_travels_as_data",
        "test_draft_job_then_result", "test_plan_without_yes_is_synchronous", "test_review_defaults_to_the_panel",
        "test_branch_instructions_never_reach_argv", "test_versions_file_matches_version",
        "test_unicode_tricks_refused_before_anything_is_written", "test_pick_version_waits_for_a_live_job",
        "test_add_image_through_the_server", "test_batch_array_32600", "test_second_job_on_a_document_refused")},
    "test_unknown_version_gets_the_first": "test_unknown_protocol_version_gets_a_supported_one",
    "test_outside_workspace_tools_error": "test_tools_confined_to_instance_workspace",
    "test_eof_exits_zero": "test_session_delete_ends_session",
    "test_stdout_is_only_protocol": "test_responses_are_only_jsonrpc_or_sse",
    "test_handle_in_process": "test_call_tool_handler_in_process",
    "test_bad_bytes_and_long_lines_are_parse_errors": "test_bad_bytes_parse_error_and_body_over_1mib_413",
    "test_max_line_counts_bytes_before_the_newline": "test_body_limit_counts_bytes_not_characters",
}


def test_mcp_raw_ported_before_delete():
    """Every one of the 29 stdio tests has its streamable-HTTP counterpart in this file (Task 25 deletes
    tests/test_mcp_raw.py only once this holds), and the stdio file is gone."""
    import ast
    here = Path(__file__)
    defined = {n.name for n in ast.parse(here.read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef)}
    assert len(PORTED_FROM_STDIO) == 29
    missing = sorted(set(PORTED_FROM_STDIO.values()) - defined)
    assert missing == [], f"ported tests missing from {here.name}: {missing}"
    assert not (here.parents[1] / "test_mcp_raw.py").exists()


def tree(root: Path) -> dict[str, bytes]:
    """Every file under root (but .git and the server's own job folders, which a refused call never makes) and its
    bytes. The change stamp (changestamp.py, which every `dockitchen` command replaces when it ends, read-only or not)
    is a marker for readers, not workspace content: left out."""
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(root).parts
            and p.relative_to(root).parts[:2] != (".dockitchen", "stamp")}


def sc(result: dict) -> dict:
    """A result's object without the instance and tool set every result names (checked separately)."""
    return {k: v for k, v in result["structuredContent"].items() if k not in ("instance", "tool_set")}


def pause(server) -> None:
    server["app"].state.executor.pause("fake", datetime.now(timezone.utc) + timedelta(hours=1))


def test_initialize_negotiates_version(server):
    shared = [v for v in STDIO_PROTOCOL_VERSIONS if v in SUPPORTED_PROTOCOL_VERSIONS]
    assert "2025-06-18" in shared
    token = token_for(server)
    for version in shared:
        c = Raw(server["url"], token)
        try:
            r = c.initialize(version)["result"]
        finally:
            c.close()
        assert r["protocolVersion"] == version
    assert r["capabilities"]["tools"] == {"listChanged": False}
    assert r["serverInfo"]["name"] == "dockitchen-default" and r["serverInfo"]["version"]
    assert "job_status" in r["instructions"]


def test_unknown_protocol_version_gets_a_supported_one(server):
    c = Raw(server["url"], token_for(server))
    try:
        r = c.initialize("1999-01-01")["result"]
    finally:
        c.close()
    assert r["protocolVersion"] in SUPPORTED_PROTOCOL_VERSIONS


def test_tools_list_schemas_are_valid(client):
    tools = client.request("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == list(mcp_tools.TOOLS)
    for t in tools:
        jsonschema.Draft202012Validator.check_schema(t["inputSchema"])
        assert t["inputSchema"]["type"] == "object", t["name"]
        assert t["description"] and isinstance(t["annotations"]["readOnlyHint"], bool)


def test_every_tool_of_the_brief_is_there():
    assert set(mcp_tools.TOOLS) == {
        "workspace", "list_documents", "status", "open_document", "list_templates", "show_template", "diff", "review_points",
        "new_document", "draft", "run_step", "review", "apply_points", "branch", "loop", "replay", "pick_version",
        "request_publish", "unpublish", "comment_add", "comment_list", "comment_reply", "comment_resolve", "comment_reopen", "claim",
        "unclaim", "claims", "job_status", "job_result", "job_cancel", "image_upload", "add_image", "make_image", "remove_image", "edit", "rebuild",
        "revert", "request_pack",
        "request_review", "reviews_waiting", "review_cancel", "review_move",     # 0.7: human review (no accept)
        "edit_many"}                                                            # 0.7: batch edits


def test_ping(client):
    assert client.request("ping")["result"] == {}


def test_unknown_method_32601(client):
    r = client.request("resources/list")
    assert r["error"]["code"] == -32601


def test_unknown_tool_32602(client):
    r = client.request("tools/call", {"name": "rm", "arguments": {}})
    assert r["error"]["code"] == -32602 and "rm" in r["error"]["message"]
    r = client.request("tools/call", {"name": "status", "arguments": ["alpha"]})
    assert r["error"]["code"] == -32602


def test_parse_error_32700(client):
    r = client.post("{not json")
    msg = r.json()
    assert r.status_code == 400
    assert msg == {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": msg["error"]["message"]}}
    assert client.request("ping")["result"] == {}          # still serving


def test_batch_array_32600(client, ws):
    """A JSON array body (a batch) is refused with an error and runs nothing."""
    before = tree(ws.root)
    r = client.post([{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "claim", "arguments": {"doc": "alpha", "note": "mine"}}}])
    assert r.status_code == 400
    assert r.json()["id"] is None and r.json()["error"]["code"] == -32600
    r = client.post({"jsonrpc": "2.0", "id": 7, "method": 3})
    assert r.status_code >= 400 and client.messages(r)[0]["error"]["code"] in (-32600, -32602, -32700)
    assert tree(ws.root) == before
    assert client.request("ping")["result"] == {}


def test_notification_gets_no_reply(client):
    assert client.notify("notifications/cancelled", {"requestId": 1}).content == b""
    r = client.post({"jsonrpc": "2.0", "id": 99, "result": {}})        # a response to nothing: no answer either
    assert r.status_code == 202 and r.content == b""
    client.n = 41
    assert client.request("ping") == {"jsonrpc": "2.0", "id": 42, "result": {}}


def test_session_delete_ends_session(client):
    client.request("ping")
    r = client.http.delete(client.url, headers=client.headers())
    assert r.status_code == 200
    r = client.post({"jsonrpc": "2.0", "id": 5, "method": "ping"})
    assert r.status_code == 404


def test_responses_are_only_jsonrpc_or_sse(client, caplog):
    """Every /mcp answer is application/json or text/event-stream, each JSON-RPC message an answer, and the server's
    log holds no tool output."""
    caplog.set_level(logging.INFO)
    client.request("tools/list")
    client.tool("status", doc="alpha")
    client.tool("status", doc="nope")
    client.tool("diff", doc="alpha", a="s001")
    client.tool("claim", doc="alpha", note="CANARY-NOTE")
    client.tool("replay", doc="alpha", step="seed", yes=False)
    client.tool("status", doc="--help")
    client.post("[]")
    client.post("{not json")
    client.post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, Authorization="Bearer nope")
    for r in client.responses:
        ctype = r.headers.get("content-type", "")
        assert r.status_code == 202 or ctype.startswith(("application/json", "text/event-stream")), (r, ctype)
        for msg in client.messages(r) if r.status_code != 401 else []:
            assert msg["jsonrpc"] == "2.0" and "id" in msg and ("result" in msg) != ("error" in msg), msg
    app_log = "\n".join(rec.getMessage() for rec in caplog.records if not rec.name.startswith(("httpx", "httpcore")))
    assert "CANARY-NOTE" not in app_log and "s001  after seed" not in app_log


def test_status_tool_returns_structured_content(client):
    r = client.tool("status", doc="alpha")
    assert r["isError"] is False
    obj = r["structuredContent"]
    assert obj["doc"] == "alpha" and obj["current"] == "s001" and obj["code"] == 0 and obj["instance"] == "default"
    assert r["content"] == [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}]
    bad = client.tool("status", doc="nope")
    assert bad["isError"] is True and set(sc(bad)) == {"error", "code"}
    assert bad["structuredContent"]["instance"] == "default"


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
                              "picked": True, "web": False, "needs_person": False, "held": False,
                              "settled": False}]
    assert tree(ws.root) == before
    bad = client.tool("review_points", doc="alpha", step="s001")       # a draft, not a review
    assert bad["isError"] is True and "not a review" in bad["structuredContent"]["error"]
    assert next(t for t in mcp_tools.listing() if t["name"] == "review_points")["annotations"]["readOnlyHint"] is True


def test_flag_like_argument_refused(client, ws, server):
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
    with server["app"].state.sessionmaker() as db:
        assert db.query(Job).count() == 0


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


def test_tools_confined_to_instance_workspace(tmp_path, ws, served, monkeypatch):
    """The tools work in the instance's workspace only: another workspace named by the server's own environment
    (DOCKITCHEN_WORKSPACE) or holding the asked document is never reached."""
    other = json_cases.build(tmp_path / "other")
    json_cases._must(["new", "gamma", "--template", "post", "--input", "title=Elsewhere"], other.env, other.root)
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(other.root))
    monkeypatch.chdir(other.root)
    s = served(workspace=ws.root)
    c = Raw(s["url"], token_for(s))
    try:
        c.initialize()
        r = c.tool("workspace")
        assert r["isError"] is False and Path(r["structuredContent"]["root"]).resolve() == ws.root.resolve(), r
        names = [d["name"] for d in c.tool("list_documents")["structuredContent"]["documents"]]
        assert "alpha" in names and "gamma" not in names
        assert c.tool("status", doc="gamma")["isError"] is True
    finally:
        c.close()


def test_draft_job_then_result(client, ws):
    ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    instruction = "Redraft it for buyers.\n$(rm -rf ~) {step} {file:x} \"quoted\"\n"
    r = client.tool("draft", doc="alpha", instruction=instruction)
    assert r["isError"] is False, r
    started = r["structuredContent"]
    assert started["status"] == "queued" and started["doc"] == "alpha"        # the executor runs it
    st = client.wait(started["job"])
    assert st["status"] == "done" and st["job_code"] == 0, st
    res = client.tool("job_result", job=started["job"])
    assert res["isError"] is False
    step = res["structuredContent"]["step"]
    assert step and step != "s001" and res["structuredContent"]["path"] == f"docs/alpha/build/{step}"
    made = {s.id: s for s in list_steps("alpha")}[step]
    assert made.action == "draft" and made.scope == "document" and made.body == instruction


def test_second_job_on_a_document_refused(client, ws, server):
    """The second job on a busy document gets the busy result (the spec's replacement for the error) and starts
    nothing."""
    pause(server)       # the first stays queued, so the document is certainly busy
    first = client.tool("draft", doc="alpha", instruction="One.")["structuredContent"]
    r = client.tool("run_step", doc="alpha", step="s001", no_review=True)
    assert r["isError"] is False
    busy = r["structuredContent"]
    assert busy["busy"] is True and busy["job"] == first["job"] and busy["instance"] == "default"
    assert [p.name for p in (ws.root / jobs.DIR).iterdir() if p.is_dir()] == [first["job"]]
    with server["app"].state.sessionmaker() as db:
        assert [j.id for j in db.query(Job).all()] == [first["job"]]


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


def test_call_tool_handler_in_process(ws, server):
    """The low-level `call_tool` handler, called without HTTP: an unknown tool is a JSON-RPC error, a call with no
    authenticated account is refused, and an authenticated one runs as that account."""
    from mcp.server.lowlevel.server import request_ctx
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken
    from mcp.shared.context import RequestContext
    from mcp.shared.exceptions import McpError
    srv = mcp_http.build_server(server["cfg"], server["app"].state.executor)
    handler = srv.request_handlers[types.CallToolRequest]

    def call(name, arguments=None):
        req = types.CallToolRequest(params=types.CallToolRequestParams(name=name, arguments=arguments or {}))
        return asyncio.run(handler(req)).root

    with pytest.raises(McpError) as e:
        call("rm")
    assert e.value.error.code == types.INVALID_PARAMS
    r = call("claims")
    assert r.isError and "signed-in account" in r.structuredContent["error"]

    owner = server["owner"]
    who = {"id": str(owner.id), "user_id": owner.user_id, "name": owner.name, "email": owner.email, "role": "admin"}
    user = AuthenticatedUser(AccessToken(token="t", client_id="c", scopes=[], claims={"account": who}))

    class Req:
        scope = {"user": user}
    tok = request_ctx.set(RequestContext(request_id=1, meta=None, session=None, lifespan_context=None,
                                         request=Req()))
    try:
        r = call("status", {"doc": "alpha"})
    finally:
        request_ctx.reset(tok)
    assert r.isError is False and r.structuredContent["doc"] == "alpha" and r.structuredContent["instance"] == "default"


def test_bad_bytes_parse_error_and_body_over_1mib_413(client):
    """A body that is not UTF-8 is a parse error (-32700) and the server keeps serving; a body over 1 MiB gets 413
    before anything reads it."""
    r = client.post(b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "x": "\xff"}')
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700 and r.json()["id"] is None
    assert "UTF-8" in r.json()["error"]["message"]
    assert client.request("ping")["result"] == {}
    r = client.post(b"[" * (middleware.MAX_BODY + 10))
    assert r.status_code == 413
    assert client.request("ping")["result"] == {}


def test_body_limit_counts_bytes_not_characters(client):
    """A body of exactly MAX_BODY bytes is read; one whose characters are fewer than MAX_BODY but whose UTF-8 bytes
    are more is refused."""
    head = b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"_meta": {"pad": "'
    tail = b'"}}}'
    pad = middleware.MAX_BODY - len(head) - len(tail)
    exact = head + b"x" * pad + tail
    assert len(exact) == middleware.MAX_BODY
    r = client.post(exact)
    assert r.status_code == 200 and client.messages(r)[0]["result"] == {}
    wide = head + ("é" * (pad // 2 + 8)).encode() + tail       # fewer characters than MAX_BODY, more bytes
    assert len(wide.decode()) < middleware.MAX_BODY < len(wide)
    assert client.post(wide).status_code == 413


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
    r = client.answer('{"jsonrpc": "2.0", "id": %d, "method": "tools/call", "params": {"name": "draft", "arguments": '
                      '{"doc": "alpha", "version": "s001", "instruction": "bad \\ud800 text"}}}' % client.n)["result"]
    assert r["isError"] and "arguments.instruction" in r["structuredContent"]["error"]
    r = client.tool("run_step", doc="alpha", step="s٣٣٣")      # Arabic-Indic digits are not [0-9]
    assert r["isError"] and "arguments.step" in r["structuredContent"]["error"]
    r = client.tool("request_publish", doc="alpha", settings={"slug": "x" * (mcp_tools.SETTING_MAX + 1)})
    assert r["isError"] and "arguments.settings.slug" in r["structuredContent"]["error"]
    assert tree(ws.root) == before
    assert not (ws.root / jobs.DIR).exists()


def test_pick_version_waits_for_a_live_job(client, ws):
    """pick_version on a document a job is working on is refused, naming the job."""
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


def test_add_image_through_the_server(client, ws):
    """add_image's base64 data travels in one request body and lands at once."""
    import base64
    png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002"
                        "000001e221bc330000000049454e44ae426082")
    r = client.tool("add_image", doc="alpha", target="p1", alt="A dot", data=base64.b64encode(png).decode())
    assert r["isError"] is False, r
    assert (ws.docs / "alpha" / r["structuredContent"]["image"]).read_bytes() == png
    assert list_steps("alpha")[-1].id == r["structuredContent"]["step"]


def test_no_token_never_reaches_a_tool(server, ws):
    """Not a stdio row: the same calls with no token or a wrong one are refused at the door and change nothing."""
    before = tree(ws.root)
    for auth in ({}, {"Authorization": "Bearer nope"}):
        r = httpx.post(server["url"] + "/mcp", headers={"Accept": ACCEPT, "Content-Type": "application/json", **auth},
                       content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "claim", "arguments": {"doc": "alpha"}}}))
        assert r.status_code == 401
    assert tree(ws.root) == before
