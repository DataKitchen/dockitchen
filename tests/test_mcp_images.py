"""The `add_image` and `make_image` MCP tools (0.2.10): what the app's Add image and Make image buttons do, for a
client with only the MCP tools. `add_image` runs `dockitchen add-image` at once (the image's bytes as base64, or an
https URL); `make_image` starts a job of `dockitchen make-image` then `run`, the document's image maker resolved by
the command. Called in process through `mcp_tools.call` (each command still runs in a child process)."""
from __future__ import annotations

import base64
import json
import time

import pytest

import json_cases
from json_cases import DOC
from dockitchen import images_store, jobs, mcp_tools

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = json_cases.build(tmp_path_factory.mktemp("mcpimages"))
    json_cases._must(["new", "made", "--template", "post", "--input", "title=Made"], f.env, f.root)
    json_cases.add_step(f, "s001", doc="made", after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text>{json_cases.DRAFT}</text>"]))
    json_cases._must(["run", "made", "s001", "--no-review", "--no-steps"], f.env, f.root)
    f.responses.write_text("[]")
    json_cases.add_image_maker(f, "made")
    return f


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    from dockitchen import workspace
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(ws.root)
    workspace._load.cache_clear()


def call(ws, name, **arguments) -> dict:
    return mcp_tools.call(name, arguments, ws.root)


def _out(ws, doc=DOC) -> list[str]:
    d = ws.docs / doc / "images" / "out"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def _steps(doc=DOC) -> list[str]:
    from dockitchen.engine.steps import list_steps
    return [s.id for s in list_steps(doc)]


def _current(doc=DOC) -> str:
    from dockitchen.engine.steps import get_current
    return get_current(doc)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _wait(ws, job: str, timeout: float = 120) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = call(ws, "job_status", job=job)["structuredContent"]
        if st.get("status") != "running":
            return st
        time.sleep(0.2)
    raise AssertionError(f"job {job} still running")


# ---------- the listing ----------

def test_both_tools_are_listed_with_their_schemas():
    tools = {t["name"]: t for t in mcp_tools.listing()}
    add, make = tools["add_image"], tools["make_image"]
    assert add["annotations"]["readOnlyHint"] is False and make["annotations"]["readOnlyHint"] is False
    a = add["inputSchema"]
    assert set(a["required"]) == {"doc", "target", "alt"} and a["additionalProperties"] is False
    assert set(a["properties"]) == {"doc", "target", "alt", "caption", "where", "step", "url", "data", "upload",
                                    "filename", "version"}
    assert "very small images only" in a["properties"]["data"]["description"]
    assert a["properties"]["target"]["pattern"] == mcp_tools.ELEMENT
    assert a["properties"]["where"]["enum"] == ["after", "replace"]
    assert a["properties"]["step"]["pattern"] == mcp_tools.STEP
    assert a["properties"]["url"]["pattern"].startswith("^https://")
    m = make["inputSchema"]
    assert set(m["required"]) == {"doc", "target", "description"}
    assert set(m["properties"]) == {"doc", "target", "description", "where", "step", "version"}
    assert "image maker" in make["description"] and "max_calls" in make["description"]
    assert mcp_tools.TOOLS["make_image"].job and not mcp_tools.TOOLS["add_image"].job
    assert "add_image" in mcp_tools.WAIT_FOR_JOBS


# ---------- add_image ----------

def test_add_image_from_data(ws):
    before = _current()
    alt = "A chart {step} {file:x} $(rm -rf ~)"
    r = call(ws, "add_image", doc=DOC, target="p1", alt=alt, caption="Sales by month", data=_b64(PNG))
    assert r["isError"] is False, r
    obj = r["structuredContent"]
    assert obj["step"] != before and obj["image"].startswith("images/out/alpha-") and obj["path"].endswith(obj["step"])
    assert (ws.docs / DOC / obj["image"]).read_bytes() == PNG
    from dockitchen.engine.store import latest_document
    imgs = [e for e in latest_document(DOC, _current()).elements if e.kind == "image"]
    assert imgs and imgs[-1].image.alt == " ".join(alt.split())
    assert not any((ws.root / mcp_tools.STATE).glob("*/*"))     # the private folder is gone


def test_add_image_needs_data_or_url_not_both(ws):
    for extra in ({}, {"data": _b64(PNG), "url": "https://example.com/a.png"}):
        r = call(ws, "add_image", doc=DOC, target="p1", alt="X", **extra)
        assert r["isError"] and "url" in r["structuredContent"]["error"] and "data" in r["structuredContent"]["error"]


def test_add_image_bad_base64(ws):
    before = _steps()
    r = call(ws, "add_image", doc=DOC, target="p1", alt="X", data="not base64!!")
    assert r["isError"] and r["structuredContent"]["error"].startswith("arguments.data:")
    assert _steps() == before


def test_add_image_too_large(ws, monkeypatch):
    monkeypatch.setattr(images_store, "MAX_IMAGE_BYTES", 40)
    r = call(ws, "add_image", doc=DOC, target="p1", alt="X", data=_b64(PNG + b"\x00" * 64))
    assert r["isError"] and r["structuredContent"]["error"].startswith("arguments.data:")
    assert "larger than" in r["structuredContent"]["error"]


def test_add_image_not_an_image(ws):
    before = _out(ws)
    r = call(ws, "add_image", doc=DOC, target="p1", alt="X", data=_b64(b"<svg></svg>"))
    assert r["isError"] and "PNG" in r["structuredContent"]["error"]
    assert _out(ws) == before


def test_add_image_url_refusals_without_network(ws):
    before = _steps()
    for url in ("http://example.com/a.png", "file:///etc/passwd", "https://example.com/{step}.png",
                "https://example.com/{file:alt.txt}", "https://exa mple.com/a.png", "--url=https://x"):
        r = call(ws, "add_image", doc=DOC, target="p1", alt="X", url=url)
        assert r["isError"] and r["structuredContent"]["error"].startswith("arguments.url"), (url, r)
    # a private address is refused by the command (its fetch checks every address), nothing stored
    r = call(ws, "add_image", doc=DOC, target="p1", alt="X", url="https://127.0.0.1/a.png")
    assert r["isError"], r
    assert _steps() == before


def test_add_image_on_a_stale_draft(ws):
    before, steps = _out(ws), _steps()
    r = call(ws, "add_image", doc=DOC, target="p1", alt="X", step="seed", data=_b64(PNG))
    assert r["isError"] and "the draft changed" in r["structuredContent"]["error"]
    assert _out(ws) == before and _steps() == steps
    r = call(ws, "add_image", doc=DOC, target="p1", alt="Shown", step=_current(), data=_b64(PNG))
    assert r["isError"] is False, r


def test_add_image_target_pattern(ws):
    r = call(ws, "add_image", doc=DOC, target="--x", alt="X", data=_b64(PNG))
    assert r["isError"] and r["structuredContent"]["error"].startswith("arguments.target")


# ---------- make_image ----------

def test_make_image_without_a_maker(ws):
    r = call(ws, "make_image", doc=DOC, target="p1", description="A figure")
    assert r["isError"] is False, r                       # a job: its first command refuses
    st = _wait(ws, r["structuredContent"]["job"])
    assert st["status"] == "failed", st
    res = call(ws, "job_result", job=r["structuredContent"]["job"])["structuredContent"]
    assert res["error"] == "this document has no image maker", res


def test_make_image_runs_the_maker(ws):
    description = "A bar chart of sales {step} $(x)"
    r = call(ws, "make_image", doc="made", target="p1", description=description)
    assert r["isError"] is False, r
    st = _wait(ws, r["structuredContent"]["job"])
    assert st["status"] == "done" and st["job_code"] == 0, st
    res = call(ws, "job_result", job=r["structuredContent"]["job"])["structuredContent"]
    from dockitchen.engine.steps import list_steps
    from dockitchen.engine.store import latest_document
    step = {s.id: s for s in list_steps("made")}[res["step"]]
    assert step.action == "plugin" and step.plugin == json_cases.MAKER and step.body.strip() == description
    imgs = [e for e in latest_document("made", res["step"]).elements if e.kind == "image"]
    assert imgs and imgs[-1].image.alt == " ".join(description.split())


def test_make_image_on_a_stale_draft(ws):
    steps = _steps("made")
    r = call(ws, "make_image", doc="made", target="p1", description="A figure", step="seed")
    st = _wait(ws, r["structuredContent"]["job"])
    assert st["status"] == "failed"
    res = call(ws, "job_result", job=r["structuredContent"]["job"])["structuredContent"]
    assert res["error"].startswith("the draft changed: seed is not the current version"), res
    assert _steps("made") == steps


def test_make_image_checks_its_arguments(ws):
    for args, field in [({"target": "p1", "description": ""}, "description"),
                        ({"target": "p1", "description": "x", "where": "below"}, "where"),
                        ({"target": "p1", "description": "x", "maker": "acme-figure"}, "maker")]:
        r = call(ws, "make_image", doc="made", **args)
        assert r["isError"] and field in r["structuredContent"]["error"], (args, r)
    assert not (ws.root / jobs.DIR / "x").exists()


# ---------- remove_image (0.2.10) ----------

def test_remove_image(ws):
    tool = mcp_tools.TOOLS["remove_image"]
    assert not tool.job and "remove_image" in mcp_tools.WAIT_FOR_JOBS
    assert set(tool.input_schema["properties"]) == {"doc", "target", "step", "version"}
    assert set(tool.input_schema["required"]) == {"doc", "target"}
    doc = "made"            # p2 of "made": no other test uses it
    added = call(ws, "add_image", doc=doc, target="p2", alt="To go", where="replace", data=_b64(PNG))
    assert added["isError"] is False, added
    image = added["structuredContent"]["image"]
    steps = _steps(doc)
    r = call(ws, "remove_image", doc=doc, target="p1", step=_current(doc))
    assert r["isError"] and "not an image" in r["structuredContent"]["error"]
    r = call(ws, "remove_image", doc=doc, target="p2", step="seed")
    assert r["isError"] and "the draft changed" in r["structuredContent"]["error"]
    assert _steps(doc) == steps
    r = call(ws, "remove_image", doc=doc, target="p2", step=_current(doc))
    assert r["isError"] is False, r
    assert r["structuredContent"]["removed"] == "p2" and r["structuredContent"]["step"] == _current(doc)
    from dockitchen.engine.store import latest_document
    assert "p2" not in latest_document(doc, _current(doc)).ids() and (ws.docs / doc / image).is_file()


# ---------- review fixes (0.2.10): lenient base64, filename ----------

def test_add_image_data_url_prefix_and_line_breaks(ws):
    raw = _b64(PNG)
    wrapped = "data:image/png;base64," + "\r\n".join(raw[i:i + 20] for i in range(0, len(raw), 20)) + "\n"
    r = call(ws, "add_image", doc=DOC, target="p1", alt="Wrapped", data=wrapped, filename="dot.png")
    assert r["isError"] is False, r
    assert (ws.docs / DOC / r["structuredContent"]["image"]).read_bytes() == PNG


def test_add_image_bad_base64_says_what_is_expected(ws):
    r = call(ws, "add_image", doc=DOC, target="p1", alt="X", data="data:image/png;base64,***")
    err = r["structuredContent"]["error"]
    assert r["isError"] and err.startswith("arguments.data:") and "base64" in err and "image file" in err, err


def test_add_image_filename_is_optional_and_ignored():
    props = mcp_tools.TOOLS["add_image"].input_schema["properties"]
    assert props["filename"]["maxLength"] <= 255 and "sniffed" in props["filename"]["description"]
    assert props["data"]["maxLength"] > mcp_tools.DATA_RAW_MAX


def test_add_image_data_url_with_parameters(ws):
    data = "data:image/png;name=dot.png;charset=binary;base64," + _b64(PNG)
    r = call(ws, "add_image", doc=DOC, target="p1", alt="Params", data=data)
    assert r["isError"] is False, r


# ---------- revert, diff paragraphs, comment_resolve outcome (0.6.1) ----------

def test_revert_and_paragraph_diff(ws):
    tool = mcp_tools.TOOLS["revert"]
    assert not tool.job and not tool.read_only and "revert" in mcp_tools.WAIT_FOR_JOBS
    assert set(tool.input_schema["properties"]) == {"doc", "step", "paragraphs", "all", "version"}
    doc = "made"
    added = call(ws, "add_image", doc=doc, target="p1", alt="Chart", where="after", data=_b64(PNG))
    assert added["isError"] is False, added
    head = _current(doc)
    d = call(ws, "diff", doc=doc, a=head, paragraphs=True)
    assert d["isError"] is False, d
    rows = d["structuredContent"]["paragraphs"]
    assert rows and all({"para", "kind", "old", "new", "causes"} <= set(r) for r in rows)
    assert any(r["kind"] == "added" and r.get("block") == "image" for r in rows)
    assert rows[0]["causes"] and rows[0]["causes"][0]["kind"] == "edit"
    old = [s for s in _steps(doc) if s != head][-1]
    r = call(ws, "revert", doc=doc, step=old, all=True)
    assert r["isError"] and "not the current version" in r["structuredContent"]["error"]
    r = call(ws, "revert", doc=doc, step=head, all=True, version="seed")
    assert r["isError"]
    r = call(ws, "revert", doc=doc, step=head, all=True)
    assert r["isError"] is False, r
    out = r["structuredContent"]
    assert out["step"] == _current(doc) != head and out["reverts"] == head
    assert {x["para"] for x in rows} >= set(out["reverted"])
    undo = call(ws, "revert", doc=doc, step=out["step"], all=True, version=out["step"])
    assert undo["isError"] is False, undo


def test_comment_resolve_outcome(ws):
    tool = mcp_tools.TOOLS["comment_resolve"]
    assert tool.input_schema["properties"]["outcome"]["enum"] == ["done", "declined"]
    c = call(ws, "comment_add", doc="made", body="Say more.", target="p1")
    assert c["isError"] is False, c
    cid = c["structuredContent"]["comment"]["id"]
    r = call(ws, "comment_resolve", doc="made", id=cid, outcome="declined")
    assert r["isError"] is False, r
    assert r["structuredContent"]["comment"]["outcome"] == "declined"
    assert r["structuredContent"]["comment"]["status"] == "resolved"


# ---------- image_upload (0.6.2, H): a link for the bytes, so they never pass through the model ----------

PUBLIC = "https://dk.example.com"


def _who(name="Ann", account="acct-ann"):
    from dockitchen.identity import Requester
    return Requester(user_id=name.lower(), name=name, email=f"{name.lower()}@example.com", via="mcp", account=account)


def _upload_call(ws, name, requester=None, **arguments) -> dict:
    return mcp_tools.call(name, arguments, ws.root, requester=requester or _who(), public_url=PUBLIC)


def _link(ws, doc=DOC, requester=None) -> dict:
    r = _upload_call(ws, "image_upload", requester, doc=doc)
    assert r["isError"] is False, r
    return r["structuredContent"]


def test_image_upload_is_listed():
    t = {t["name"]: t for t in mcp_tools.listing(versioned=True)}["image_upload"]
    assert t["inputSchema"]["required"] == ["doc"] and set(t["inputSchema"]["properties"]) == {"doc"}
    assert "curl" in t["description"]


def test_image_upload_answers_a_curl_command(ws):
    import shlex
    from dockitchen import uploads
    out = _link(ws)
    assert out["upload"].startswith("u") and out["expires_in_s"] == 600
    url = f"{PUBLIC}/mcp/upload/{out['upload']}"
    assert out["url"] == url
    argv = shlex.split(out["curl"])
    assert argv[0] == "curl" and argv[-1] == url and "--data-binary" in argv and "@FILE" in argv
    tokens = [a for a in argv if a.startswith(uploads.TOKEN_HEADER + ": ")]
    assert len(tokens) == 1 and tokens[0].split(": ", 1)[1] not in url      # the token is in a header, not the URL
    assert argv[argv.index("-X") + 1] == "PUT"


def test_image_upload_needs_an_account_and_a_document(ws):
    r = mcp_tools.call("image_upload", {"doc": DOC}, ws.root, public_url=PUBLIC)
    assert r["isError"] and "signed-in" in r["structuredContent"]["error"]
    r = _upload_call(ws, "image_upload", doc="nosuchdoc")
    assert r["isError"] and "no document" in r["structuredContent"]["error"]


def _send(ws, out, data=PNG):
    from dockitchen import uploads
    token = out["curl"].split(uploads.TOKEN_HEADER + ": ", 1)[1].split("'", 1)[0]
    return uploads.receive(ws.root, out["upload"], token, data)


def test_add_image_from_an_upload(ws):
    out = _link(ws)
    _send(ws, out)
    r = _upload_call(ws, "add_image", doc=DOC, target="p1", alt="A dot", upload=out["upload"])
    assert r["isError"] is False, r
    assert (ws.docs / DOC / r["structuredContent"]["image"]).read_bytes() == PNG
    again = _upload_call(ws, "add_image", doc=DOC, target="p1", alt="A dot", upload=out["upload"])
    assert again["isError"] and "no upload" in again["structuredContent"]["error"]      # one use


def test_add_image_upload_wrong_document_and_wrong_person(ws):
    out = _link(ws)
    _send(ws, out)
    steps = _steps("made")
    r = _upload_call(ws, "add_image", doc="made", target="p1", alt="X", upload=out["upload"])
    assert r["isError"] and "another document" in r["structuredContent"]["error"]
    r = _upload_call(ws, "add_image", _who("Bob", "acct-bob"), doc=DOC, target="p1", alt="X", upload=out["upload"])
    assert r["isError"] and "no upload" in r["structuredContent"]["error"]
    assert _steps("made") == steps
    # neither used it up
    r = _upload_call(ws, "add_image", doc=DOC, target="p1", alt="X", upload=out["upload"])
    assert r["isError"] is False, r


def test_add_image_upload_kept_when_the_add_fails(ws):
    out = _link(ws)
    _send(ws, out)
    r = _upload_call(ws, "add_image", doc=DOC, target="p999", alt="X", upload=out["upload"])
    assert r["isError"], r
    r = _upload_call(ws, "add_image", doc=DOC, target="p1", alt="X", upload=out["upload"])
    assert r["isError"] is False, r


def test_add_image_upload_before_anything_was_sent(ws):
    out = _link(ws)
    r = _upload_call(ws, "add_image", doc=DOC, target="p1", alt="X", upload=out["upload"])
    assert r["isError"] and "nothing was sent" in r["structuredContent"]["error"]


def test_add_image_takes_one_source(ws):
    for extra in ({"data": _b64(PNG), "upload": "u" + "a" * 16}, {"url": "https://example.com/a.png",
                                                                 "upload": "u" + "a" * 16}):
        r = _upload_call(ws, "add_image", doc=DOC, target="p1", alt="X", **extra)
        assert r["isError"] and "upload" in r["structuredContent"]["error"], r
    r = _upload_call(ws, "add_image", doc=DOC, target="p1", alt="X", upload="../../etc")
    assert r["isError"] and r["structuredContent"]["error"].startswith("arguments.upload")
