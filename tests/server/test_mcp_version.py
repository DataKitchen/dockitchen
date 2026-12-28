"""Step 2.6 M1, Task 22: the write tools carry the document version, and `edit` and `rebuild` exist (C11, C12).

The version is the document's `main` step (the shared version `status` reports). A non-edit write names the version
it read: when `main` has moved on it is refused with the read-again message and changes nothing. `edit` is checked
per paragraph: the version is the edit's base step, the paragraph's text there is compared with the current draft,
and only a paragraph that changed (or is gone) is a conflict. Every test runs a real `served` instance and reaches
it over HTTP."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from dockitchen import portable
from dockitchen.engine import heads
from dockitchen.engine.document import Document
from dockitchen.server.models import Job
from server.mcp_helpers import Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DOC = "draft-ready"
READ_AGAIN = re.compile(r"this document changed since your last read \(.+'s \w[\w-]* at .+\); read it again")
ELSEWHERE = "<text># A title\n\n## Intro\n\n<!-- p:p1 -->\nSome words now.\n\n## FAQ\n\n<!-- p:p2 -->\nA question.\n</text>"   # keeps the ids
SHORT = "<text># A title\n\n## Only\n\nOne short paragraph.\n</text>"


class Client:
    """A raw MCP client on a served instance, with the document helpers these tests share."""

    def __init__(self, s: dict, tmp_path: Path):
        self.s = s
        self.root: Path = s["cfg"].workspace
        self.responses = tmp_path / "responses-default.json"
        self.raw = Raw(s["url"], token_for(s))
        self.raw.initialize()

    def close(self) -> None:
        self.raw.close()

    def answers(self, *texts: str) -> None:
        self.responses.write_text(json.dumps(list(texts)))

    def tool(self, name: str, **args) -> dict:
        return self.raw.tool(name, **args)["structuredContent"]

    def status(self, doc: str = DOC) -> dict:
        return self.tool("status", doc=doc)

    def main(self, doc: str = DOC) -> str:
        return self.status(doc)["main"]

    def steps(self, doc: str = DOC) -> list[str]:
        return [row["id"] for row in self.status(doc)["steps"]]

    def folder(self, doc: str = DOC) -> Path:
        return self.root / "docs" / doc

    def text_at(self, step: str, doc: str = DOC) -> dict[str, str]:
        """paragraph id -> text of the document as `step` made it."""
        path = heads._run_document(self.folder(doc), step)
        assert path is not None, step
        return {e.id: e.text for e in Document.parse(path.read_text()).elements if e.id}

    def finish(self, started: dict) -> dict:
        assert "job" in started, started
        st = self.raw.wait(started["job"])
        assert st["status"] == "done", st
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:      # job_status says done a moment before the executor frees the document
            with self.s["app"].state.sessionmaker() as db:
                if db.get(Job, started["job"]).status == "done":
                    break
            time.sleep(0.1)
        return st

    def edit(self, paragraph: str, text: str, version: str | None = None, doc: str = DOC) -> dict:
        return self.tool("edit", doc=doc, version=version or self.main(doc), paragraph=paragraph, text=text)


@pytest.fixture
def client(served, tmp_path):
    c = Client(served(), tmp_path)
    yield c
    c.close()


def paragraphs(c: Client) -> list[tuple[str, str]]:
    """The body paragraphs of the current draft: id and text."""
    return [(pid, text) for pid, text in c.text_at(c.main()).items() if text.strip() and pid.startswith("p")]


def no_publish_requests(c: Client) -> list[Path]:
    return sorted(c.root.rglob("publish_requests/*.yaml"))


# ---- a write names the version it read

def test_write_without_version_refused(client):
    before = client.steps()
    for name, args in (("review", {}), ("rebuild", {}), ("pick_version", {"version": "s001"}),
                       ("request_publish", {}),
                       ("add_image", {"target": "p1", "alt": "a", "url": "https://example.com/a.png"})):
        r = client.raw.tool(name, doc=DOC, **args)
        assert r["isError"], name
        assert "version" in r["structuredContent"]["error"], (name, r)
    assert client.steps() == before


def test_new_document_needs_no_version(client):
    r = client.raw.tool("new_document", doc="fresh-doc", template="post",
                        inputs={"title": "Fresh", "audience": "engineers"})
    assert r["isError"] is False, r
    assert client.folder("fresh-doc").is_dir()
    # a comment on an existing document is the other write that takes none
    r = client.raw.tool("comment_add", doc=DOC, body="a note")
    assert r["isError"] is False, r


def test_stale_version_refused_with_read_again(client):
    old = client.main()
    pid, text = paragraphs(client)[0]
    client.finish(client.edit(pid, text + " Changed."))        # main moves on: `old` is now stale
    steps, requests, new_main = client.steps(), no_publish_requests(client), client.main()
    assert new_main != old
    calls = (("rebuild", {}), ("request_publish", {}), ("review", {}), ("branch", {"step": old, "yes": False}),
             ("run_step", {"step": old}), ("pick_version", {"version": old}))
    for name, args in calls:
        key = "document_version" if name == "pick_version" else "version"
        r = client.raw.tool(name, doc=DOC, **{key: old}, **args)
        out = r["structuredContent"]
        assert r["isError"] is True, (name, out)
        assert READ_AGAIN.search(out["error"]), (name, out)
        assert out["version"] == new_main                       # the answer says what to read against
    assert client.steps() == steps and no_publish_requests(client) == requests


def test_text_neutral_writes_take_a_version_but_do_not_need_one(client):
    """claim, unclaim, comment_reply and comment_resolve change no text: no version is fine, a current one is fine,
    and a stale one is still refused."""
    old = client.main()
    assert client.raw.tool("claim", doc=DOC, note="mine")["isError"] is False
    assert client.raw.tool("claim", doc=DOC, version=old, note="again")["isError"] is False
    pid, text = paragraphs(client)[0]
    client.finish(client.edit(pid, text + " Moved on."))
    assert client.raw.tool("unclaim", doc=DOC)["isError"] is False
    stale = client.raw.tool("claim", doc=DOC, version=old)
    assert stale["isError"] and READ_AGAIN.search(stale["structuredContent"]["error"])


def test_every_result_carries_version(client):
    main = client.main()
    results = [client.raw.tool("status", doc=DOC),
               client.raw.tool("claim", doc=DOC, version=main),
               client.raw.tool("review", doc=DOC),                         # refused: no version
               client.raw.tool("review", doc=DOC, version="s999"),         # refused: stale
               client.raw.tool("comment_add", doc=DOC, body="x"),
               client.raw.tool("edit", doc=DOC, version=main, paragraph="p999", text="x")]   # not in the document
    assert results[-1]["isError"] is True
    for r in results:
        assert r["structuredContent"]["version"] == main, r
    assert client.tool("review", doc=DOC, version=main)["version"] == main


# ---- edit

def test_edit_applies_on_current_version(client):
    pid, _ = paragraphs(client)[0]
    base = client.main()
    started = client.edit(pid, "A rewritten paragraph.")
    assert started["version"] == base and "conflict" not in started, started
    client.finish(started)
    assert client.main() != base
    assert client.text_at(client.main())[pid] == "A rewritten paragraph."


def test_edit_untouched_paragraph_with_old_base_applies(client):
    (first, _), (second, _) = paragraphs(client)[:2]
    base = client.main()
    client.finish(client.edit(first, "First, changed by someone else.", version=base))
    assert client.main() != base
    started = client.edit(second, "Second, edited on the old base.", version=base)     # `second` is untouched since
    assert "conflict" not in started, started
    client.finish(started)
    final = client.text_at(client.main())
    assert final[second] == "Second, edited on the old base." and final[first] == "First, changed by someone else."


def test_edit_changed_paragraph_returns_conflict_and_changes_nothing(client):
    pid, base_text = paragraphs(client)[0]
    base = client.main()
    client.finish(client.edit(pid, "Their version.", version=base))
    head, steps = client.main(), client.steps()
    r = client.raw.tool("edit", doc=DOC, version=base, paragraph=pid, text="My version.")
    out = r["structuredContent"]
    assert r["isError"] is False
    assert out["conflict"] is True and out["paragraph"] == pid
    assert out["current_text"] == "Their version." and out["version"] == head
    assert out["base_text"] == base_text
    assert out["line"] == f"{pid} changed while you were editing; read it again"
    assert "job" not in out
    assert client.steps() == steps and client.main() == head
    assert client.text_at(head)[pid] == "Their version."
    schema = next(t for t in client.raw.request("tools/list")["result"]["tools"] if t["name"] == "edit")["inputSchema"]
    assert "on_conflict" in schema["properties"]                # Task 34 added it


def test_edit_gone_paragraph_is_a_conflict_with_no_text(client):
    base = client.main()
    gone, gone_text = paragraphs(client)[-1]
    client.answers(*[SHORT] * 4)      # the draft, then the review round it starts
    client.finish(client.tool("draft", doc=DOC, version=base, instruction="Cut it down to one paragraph."))
    assert gone not in client.text_at(client.main()), "the redraft was meant to drop the last paragraph"
    r = client.raw.tool("edit", doc=DOC, version=base, paragraph=gone, text="Late edit.")
    out = r["structuredContent"]
    assert r["isError"] is False
    assert out["conflict"] is True and out["current_text"] is None and out["paragraph"] == gone
    assert out["base_text"] == gone_text
    assert out["version"] == client.main()


def test_edit_stops_when_the_paragraph_changes_before_the_job_runs(client, monkeypatch):
    """The engine re-checks the edit's `base:` when the step runs: a paragraph that changed after the MCP check (here the
    draft it sits on is replayed with another text, between the edit step being added and run) stops the chain, and
    the edit is not applied. The job's result says why."""
    from dockitchen import mcp_tools
    pid, _ = paragraphs(client)[0]
    head = client.main()
    real = mcp_tools.TOOLS["edit"].plan

    def plan(a, root, requester):
        calls, files = real(a, root, requester)
        return [calls[0], ["replay", a["doc"], head, "--yes"]], files        # add the edit, then change what it sits on
    monkeypatch.setattr(mcp_tools.TOOLS["edit"], "plan", plan)
    client.answers(*[ELSEWHERE] * 6)
    started = client.edit(pid, "My edit that must not land.", version=head)
    assert "conflict" not in started and "job" in started, started       # the MCP check passed: it was unchanged then
    client.raw.wait(started["job"])
    result = client.tool("job_result", job=started["job"])
    assert result["stop"]["reason"] == "edit-conflict", result      # why: the paragraph changed since the edit was made
    shown = heads.shown_step(client.folder(), client.main())         # the edit never ran: the draft it sits on shows
    assert all("My edit that must not land." not in t for t in client.text_at(shown).values())


# ---- rebuild

def test_rebuild_starts_job(client):
    base = client.main()
    pid, _ = paragraphs(client)[0]
    c = client.tool("comment_add", doc=DOC, body="Make the opening shorter.", target=pid)
    assert "error" not in c, c
    client.answers(SHORT)
    started = client.tool("rebuild", doc=DOC, version=base)
    assert started["status"] in ("queued", "running") and started["version"] == base, started
    client.finish(started)
    assert client.main() != base
    assert client.tool("comment_list", doc=DOC)["comments"] == []       # the comment it used is resolved


def test_rebuild_with_nothing_to_rebuild_is_refused(client):
    steps = client.steps()
    r = client.raw.tool("rebuild", doc=DOC, version=client.main())
    assert r["isError"] and "nothing to rebuild" in r["structuredContent"]["error"]
    assert client.steps() == steps


def test_rebuild_names_its_comments(client):
    pid, _ = paragraphs(client)[0]
    client.tool("comment_add", doc=DOC, body="One.", target=pid)
    client.tool("comment_add", doc=DOC, body="Two.", target=pid)
    open_ = client.tool("comment_list", doc=DOC)["comments"]
    assert len(open_) == 2
    r = client.raw.tool("rebuild", doc=DOC, version=client.main(), comments=["c20200101-000000-nobody"])
    assert r["isError"] and "not an open comment" in r["structuredContent"]["error"]
    client.answers(SHORT)
    client.finish(client.tool("rebuild", doc=DOC, version=client.main(), comments=[open_[0]["id"]]))
    left = client.tool("comment_list", doc=DOC)["comments"]
    assert [c["id"] for c in left] == [open_[1]["id"]]


# ---- the schemas

def test_schemas_carry_the_version():
    """The server's listing requires the version on a write to an existing document; the local (stdio) one does not
    (one person, no concurrent writers), but `edit` and `rebuild` need it always."""
    from dockitchen import mcp_tools
    for name, tool in mcp_tools.TOOLS.items():
        required = tool.input_schema.get("required", [])
        assert ("version" in required) == (name in ("edit", "edit_many", "rebuild", "pick_version")), name   # pick_version's is what to pick
    served_tools = {t["name"]: t["inputSchema"] for t in mcp_tools.listing(versioned=True)}
    writes = {"draft", "run_step", "review", "apply_points", "branch", "loop", "replay", "add_image", "make_image",
              "remove_image", "request_publish", "edit", "edit_many", "rebuild", "revert", "comment_reopen"}
    neutral = {"claim", "unclaim", "comment_reply", "comment_resolve"}       # take a version, do not need one
    for name in writes:
        assert "version" in served_tools[name]["required"], name
        assert served_tools[name]["properties"]["version"]["pattern"], name
    for name in neutral:
        assert "version" not in served_tools[name].get("required", []), name
        assert served_tools[name]["properties"]["version"]["pattern"], name
    assert "document_version" in served_tools["pick_version"]["required"]     # `version` there names what to pick
    for name in set(served_tools) - writes - neutral - {"pick_version"}:
        props = served_tools[name]["properties"]
        assert "version" not in props or name == "pick_version", name
        assert "document_version" not in props, name
