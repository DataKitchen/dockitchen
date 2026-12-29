"""0.7: `edit_many`, several paragraph edits in one call, checked together, written as one edit step, run as one job.

Each entry is checked with `edit`'s per-paragraph rule against the step the caller read at (`version`). When any entry
conflicts (its paragraph changed since, or is gone) nothing is written and the answer lists every conflict; sent again
with `on_conflict` per paragraph (keep, take or comment), the batch applies. Every test runs a real `served` instance
and reaches it over HTTP."""
from __future__ import annotations

import pytest

from dockitchen import portable
from server.test_mcp_version import DOC, Client, paragraphs

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

FOUR = ("<text># A title\n\n## Intro\n\nFirst words.\n\nSecond words.\n\nThird words.\n\n"
        "![A chart](images/out/c.png)\n*Caption: Sales*\n\n## FAQ\n\nA question.\n</text>")


@pytest.fixture
def client(served, tmp_path):
    c = Client(served(), tmp_path)
    c.answers(*[FOUR] * 4)          # the draft, then the review round it starts
    c.finish(c.tool("draft", doc=DOC, version=c.main(), instruction="Four paragraphs and a chart."))
    yield c
    c.close()


def many(c: Client, entries, version: str | None = None, **extra) -> dict:
    return c.raw.tool("edit_many", doc=DOC, version=version or c.main(),
                      edits=[{"paragraph": p, "text": t} for p, t in entries], **extra)


def jobs(c: Client) -> int:
    return len(list((c.root / ".dockitchen" / "jobs").glob("*"))) if (c.root / ".dockitchen" / "jobs").is_dir() else 0


def test_a_batch_of_three_is_one_step_and_one_job(client):
    (a, _), (b, _), (c3, _) = paragraphs(client)[:3]
    steps, base = client.steps(), client.main()
    r = many(client, [(a, "Uno."), (b, "Dos."), (c3, "Tres.")])
    out = r["structuredContent"]
    assert r["isError"] is False and "job" in out and "conflict" not in out, out
    client.finish(out)
    assert len(client.steps()) == len(steps) + 1            # one step
    final = client.text_at(client.main())
    assert (final[a], final[b], final[c3]) == ("Uno.", "Dos.", "Tres.")
    assert client.main() != base


def test_a_conflict_writes_nothing_and_lists_every_conflict(client):
    (a, a_text), (b, b_text), (c3, _) = paragraphs(client)[:3]
    base = client.main()
    client.finish(client.edit(a, "Theirs A.", version=base))
    client.finish(client.edit(b, "Theirs B.", version=client.main()))
    head, steps = client.main(), client.steps()
    out = many(client, [(a, "Mine A."), (b, "Mine B."), (c3, "Mine C.")], version=base)["structuredContent"]
    assert out["conflict"] is True and out["version"] == head and "job" not in out, out
    got = {c["paragraph"]: c for c in out["conflicts"]}
    assert set(got) == {a, b}
    assert got[a]["current_text"] == "Theirs A." and got[a]["base_text"] == a_text
    assert got[b]["current_text"] == "Theirs B." and got[b]["base_text"] == b_text
    assert got[a]["line"] == f"{a} changed while you were editing; read it again"
    assert client.steps() == steps and client.main() == head

    # a choice for only one conflict: still nothing written
    out = many(client, [(a, "Mine A."), (b, "Mine B."), (c3, "Mine C.")], version=base,
               on_conflict={a: "keep"})["structuredContent"]
    assert out["conflict"] is True and [c["paragraph"] for c in out["conflicts"]] == [b]
    assert client.steps() == steps

    # keep a, comment on b, and c applies as usual
    r = many(client, [(a, "Mine A."), (b, "Mine B."), (c3, "Mine C.")], version=base,
             on_conflict={a: "keep", b: "comment"})
    out = r["structuredContent"]
    assert r["isError"] is False and "job" in out, out
    assert [c["target"] for c in out["comments"]] == [b]
    client.finish(out)
    final = client.text_at(client.main())
    assert (final[a], final[b], final[c3]) == ("Mine A.", "Theirs B.", "Mine C.")
    left = client.tool("comment_list", doc=DOC)["comments"]
    assert any(c.get("target") == b and "Mine B." in c["body"] for c in left)


def test_a_failed_submit_files_no_comment_so_a_retry_files_it_once(client, monkeypatch):
    """A comment choice is filed by the job, after the edit lands: a submit that is refused (busy, over budget, no
    model) files nothing, and sending the batch again files the comment exactly once."""
    from dockitchen.server.busy import Busy
    from dockitchen.server.executor import Executor
    (a, _), (b, _), (c3, _) = paragraphs(client)[:3]
    base = client.main()
    client.finish(client.edit(b, "Theirs B.", version=base))
    real, refused = Executor.submit, []

    def submit_once(self, req):
        if not refused:
            refused.append(req.tool)
            raise Busy({"line": "busy: try again"})
        return real(self, req)
    monkeypatch.setattr(Executor, "submit", submit_once)
    args = dict(version=base, on_conflict={b: "comment"})
    out = many(client, [(a, "Mine A."), (b, "Mine B."), (c3, "Mine C.")], **args)["structuredContent"]
    assert refused and "job" not in out, out

    def mine():
        return [c for c in client.tool("comment_list", doc=DOC)["comments"] if "Mine B." in c["body"]]
    assert mine() == []
    r = many(client, [(a, "Mine A."), (b, "Mine B."), (c3, "Mine C.")], **args)
    out = r["structuredContent"]
    assert r["isError"] is False and "job" in out and [c["target"] for c in out["comments"]] == [b], out
    client.finish(out)
    final = client.text_at(client.main())
    assert (final[a], final[b], final[c3]) == ("Mine A.", "Theirs B.", "Mine C.")
    assert len(mine()) == 1 and mine()[0].get("target") == b


def test_only_comments_and_takes_file_the_comments_at_once(client):
    (a, _), (b, _) = paragraphs(client)[:2]
    base = client.main()
    client.finish(client.edit(a, "Theirs A.", version=base))
    client.finish(client.edit(b, "Theirs B.", version=client.main()))
    head, steps = client.main(), client.steps()
    out = many(client, [(a, "Mine A."), (b, "Mine B.")], version=base,
               on_conflict={a: "take", b: "comment"})["structuredContent"]
    assert "job" not in out and out["taken"] == [a] and out["version"] == head, out
    [filed] = out["comments"]
    assert filed["target"] == b and filed["comment"]
    assert client.steps() == steps
    left = client.tool("comment_list", doc=DOC)["comments"]
    assert [c["id"] for c in left if "Mine B." in c["body"]] == [filed["comment"]]


def test_take_drops_the_entry_and_all_take_writes_nothing(client):
    (a, _), (b, _) = paragraphs(client)[:2]
    base = client.main()
    client.finish(client.edit(a, "Theirs A.", version=base))
    head, steps = client.main(), client.steps()
    out = many(client, [(a, "Mine A.")], version=base, on_conflict={a: "take"})["structuredContent"]
    assert out.get("taken") == [a] and "job" not in out and out["version"] == head, out
    assert client.steps() == steps
    out = many(client, [(a, "Mine A."), (b, "Mine B.")], version=base, on_conflict={a: "take"})["structuredContent"]
    assert "job" in out and out["taken"] == [a], out
    client.finish(out)
    final = client.text_at(client.main())
    assert (final[a], final[b]) == ("Theirs A.", "Mine B.")


def test_a_gone_paragraph_is_a_conflict_with_an_offer(client):
    base = client.main()
    (a, _), (gone, gone_text) = paragraphs(client)[0], paragraphs(client)[2]
    short = f"<text># A title\n\n## Intro\n\n<!-- p:{a} -->\nFirst words.\n\n## FAQ\n\nA question.\n</text>"
    client.answers(*[short] * 4)
    client.finish(client.tool("draft", doc=DOC, version=base, instruction="Cut it."))
    assert gone not in client.text_at(client.main())
    out = many(client, [(a, "Mine A."), (gone, "Late.")], version=base)["structuredContent"]
    assert out["conflict"] is True, out
    [c] = [c for c in out["conflicts"] if c["paragraph"] == gone]
    assert c["current_text"] is None and c["base_text"] == gone_text and "offer" in c
    r = many(client, [(a, "Mine A."), (gone, "Late.")], version=base, on_conflict={gone: "keep"})
    assert r["isError"] is True and "gone" in r["structuredContent"]["error"]


@pytest.mark.parametrize("entries, says", [
    ([("P", "a"), ("P", "b")], "P is named twice"),
    ([("P", "a"), ("p999", "b")], "p999 is not in the document"),
    ([(f"p{i}", "x") for i in range(1, 52)], "at most 50 entries, got 51"),
    ([], "at least 1 entry, got 0"),
    ([("h:intro", "x")], "arguments.edits[0].paragraph: only paragraphs (p3) and images (img:name)"),
    ([("P", "a"), ("t", "x")], "arguments.edits[1].paragraph: only paragraphs (p3) and images (img:name)"),
    ([("first-paragraph", "x")], "only paragraphs (p3) and images (img:name)"),
])
def test_bad_batches_are_refused(client, entries, says):
    steps, first = client.steps(), paragraphs(client)[0][0]
    entries = [(first if p == "P" else p, t) for p, t in entries]
    says = says.replace("P is", f"{first} is")
    r = many(client, entries)
    assert r["isError"] is True and says in r["structuredContent"]["error"], r
    assert client.steps() == steps


def test_an_image_in_a_batch(client):
    img = next(pid for pid in client.text_at(client.main()) if pid.startswith("img:"))
    (a, _) = paragraphs(client)[0]
    out = many(client, [(a, "Uno."), (img, "![New chart](images/out/d.png)")])["structuredContent"]
    client.finish(out)
    from dockitchen.engine import heads
    from dockitchen.engine.document import Document
    d = Document.parse(heads._run_document(client.folder(), client.main()).read_text())
    assert d.get(a).text == "Uno." and d.get(img).image.path == "images/out/d.png"


def test_the_schema():
    from dockitchen import mcp_tools
    t = mcp_tools.TOOLS["edit_many"]
    assert t.job and not t.read_only
    s = mcp_tools.schema_of(t, versioned=True)
    assert s["required"] == ["doc", "version", "edits"]
    items = s["properties"]["edits"]
    assert items["maxItems"] == 50 and items["minItems"] == 1
    assert set(items["items"]["required"]) == {"paragraph", "text"}
    assert s["properties"]["on_conflict"]["additionalProperties"]["enum"] == ["keep", "take", "comment"]
    assert mcp_tools.TOOLS["edit"].input_schema["required"] == ["doc", "version", "paragraph", "text"]   # unchanged


def test_rebuild_and_replay_over_a_batch(client):
    """A rebuild (a revise from the comments) goes on top of a batch edit, and a replay from the batch reruns it with
    no model call."""
    (a, _), (b, _) = paragraphs(client)[:2]
    client.finish(many(client, [(a, "Uno."), (b, "Dos.")])["structuredContent"])
    batch_step = client.main()
    client.tool("comment_add", doc=DOC, body="Shorter.", target=a)
    revised = FOUR.replace("First words.", "Uno, shorter.").replace("Second words.", "Dos.")
    client.answers(revised, revised)
    client.finish(client.tool("rebuild", doc=DOC, version=batch_step))
    assert client.main() != batch_step
    plan = client.tool("replay", doc=DOC, version=client.main(), step=batch_step, yes=False)
    assert "error" not in plan, plan


def test_tricky_text_comes_through_a_batch_as_through_edit(client):
    """0.7.1: NEL (U+0085) and the other characters YAML treats specially reach the document exactly as `edit` puts
    them there."""
    (a, _), (b, _) = paragraphs(client)[:2]
    text = "Next\x85line, tab\there, \u2028sep, \"quotes\" and key: value"
    client.finish(client.edit(a, text, version=client.main()))
    single = client.text_at(client.main())[a]
    client.finish(many(client, [(a, "Reset."), (b, text)])["structuredContent"])
    assert client.text_at(client.main())[b] == single
    assert "\x85" in single
