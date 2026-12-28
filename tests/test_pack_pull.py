"""0.7 (P13): pull and update packs. `pack add/update/remove/list/use/request/approve/decline` against local bare git
repos (no network): a preview before anything changes, updates by the author's tags, a person's yes for every change
(an agent's command is refused; its request waits), packs.lock records who asked and who approved, and a document
moves to a new pack version only on purpose."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from dockitchen import packs
from dockitchen.packs import fetch, lock, pull
from dockitchen.packs.cli import main as pack_main
from test_packs import DRAFT, REVIEWER, _call, _git_ws, bare_repo, git, gitcfg, pack_files, seo_ws  # noqa: F401

PERSON = "Test Person <test@example.com>"


def release(repo: Path, tag: str, **files) -> str:
    """A new commit in the pack's work repo with `files` changed, tagged `tag` and pushed to the bare repo."""
    work = repo.parent / (repo.name[:-len(".git")] + "-work")
    for rel, text in files.items():
        f = work / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            f.unlink()
        else:
            f.write_text(text)
    git(work, "add", "-A")
    git(work, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", tag)
    git(work, "tag", tag)
    git(work, "push", "-q", str(repo), "main", "--tags")
    return git(work, "rev-parse", "HEAD")


@pytest.fixture
def ws(tmp_path, gitcfg, monkeypatch):  # noqa: F811
    root = _git_ws(tmp_path / "ws")
    monkeypatch.chdir(root)
    for v in ("DOCKITCHEN_REQUESTED_BY", "DOCKITCHEN_AGENT", "DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv(pull.CI_ENV, "1")      # pytest has no terminal: its --yes is a CI job's (0.7 review fix)
    from dockitchen import workspace
    workspace._load.cache_clear()
    return root


def run(capsys, *argv) -> tuple[int, str]:
    capsys.readouterr()
    code = pack_main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def test_pull_helpers():
    assert pull.guess_name("https://example.com/me/dockitchen-seo.git") == "seo"
    assert pull.guess_name("git@example.com:me/Legal_Pack") == "legal-pack"
    assert pull.guess_name("/x/123") == "pack-123"
    assert pull.newest(["v1", "v1.9.0", "v1.10.0", "latest", "v2-beta"]) == "v1.10.0"
    assert pull.newest(["main"]) is None
    e = lock.Entry("seo", "s", "v1", "a" * 40, "P", "t")
    refs = {"tags/v1": "a" * 40, "tags/v1.1": "b" * 40, "heads/main": "c" * 40, "HEAD": "c" * 40}
    assert pull.follow(e, refs) == ("v1.1", "b" * 40)
    assert pull.follow(e, {"tags/v1": "a" * 40}) == (None, None)
    assert pull.follow(lock.Entry("seo", "s", "main", "a" * 40, "P", "t"), refs) == ("main", "c" * 40)
    assert pull.follow(lock.Entry("seo", "s", "a" * 40, "a" * 40, "P", "t"), refs) == (None, None)
    files = pack_files()
    assert pull.adds_of("seo", files) == ["seo:reviewers/seo-editor", "seo:writers/plain", "seo:seo-post"]
    with pytest.raises(packs.PackError, match="git URL"):
        pull.resolve("not a source!")
    with pytest.raises(packs.PackError, match="not in an index"):
        pull.resolve("seo")


def test_add_previews_then_needs_a_person(ws, tmp_path, capsys):
    repo = bare_repo(tmp_path, pack_files(), tag="v1.9.0", name="dockitchen-search")
    newest = release(repo, "v1.10.0", **{"README.md": "# seo, newer\n"})
    code, out = run(capsys, "add", repo)
    assert code == 2 and "person's yes" in out                      # no terminal and no --yes: nothing changes
    assert "personas/reviewers/seo-editor.md" in out and "seo:reviewers/seo-editor" in out
    assert "not from an index" in out
    assert packs.installed() == {}
    code, out = run(capsys, "add", repo, "--yes")
    assert code == 0, out
    e = packs.installed()["seo"]                                     # the name the pack gives itself
    assert (e.tag, e.commit, e.approved_by, e.requested_by) == ("v1.10.0", newest, PERSON, "")
    assert "pack add seo v1.10.0" in git(ws, "log", "-1", "--format=%s")
    assert git(ws, "status", "--porcelain") == ""
    code, out = run(capsys, "add", repo, "--yes")
    assert code == 2 and "already" in out


def test_add_at_a_ref_and_a_moved_tag_is_refused(ws, tmp_path, capsys):
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    p = pull.preview_add(str(repo), "v1")
    work = repo.parent / "pack-work"
    (work / "README.md").write_text("# moved\n")
    git(work, "commit", "-qam", "moved")
    git(work, "tag", "-f", "v1")
    git(work, "push", "-q", "-f", str(repo), "main", "--tags")
    fetch.rmtree(fetch.cache_root() / "seo")                       # the tag must be read again
    with pytest.raises(packs.PackError, match="not the pinned"):
        pull.add(p, approved_by=PERSON)
    assert packs.installed() == {}


def test_update_follows_tags_shows_the_diff_and_keeps_documents(ws, tmp_path, capsys):
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    assert run(capsys, "add", repo, "--yes")[0] == 0
    code, out = run(capsys, "update")
    assert code == 0 and "seo: up to date at v1" in out
    from test_packs import MANIFEST
    grown = {**MANIFEST, "contents": {**MANIFEST["contents"], "reviewers": ["seo-editor", "links"]}}
    newer = release(repo, "v2", **{"personas/reviewers/seo-editor.md": "Name two missing keywords.\n",
                                   "personas/reviewers/links.md": "Check the links.\n",
                                   "dockitchen.pack.yaml": yaml.safe_dump(grown, sort_keys=False)})
    code, out = run(capsys, "list", "--updates")
    assert code == 0 and "update available: v2" in out
    code, out = run(capsys, "update", "--check")
    assert code == 0, out
    assert "update seo: v1" in out and "-> v2" in out
    assert "+Name two missing keywords." in out and "added: personas/reviewers/links.md" in out
    assert packs.installed()["seo"].tag == "v1"                      # --check changes nothing
    code, out = run(capsys, "update", "seo")
    assert code == 2 and packs.installed()["seo"].tag == "v1"       # no person
    code, out = run(capsys, "update", "--yes")
    assert code == 0, out
    assert (packs.installed()["seo"].tag, packs.installed()["seo"].commit) == ("v2", newer)
    assert "pack update seo v2" in git(ws, "log", "-1", "--format=%s")
    with pytest.raises(packs.PackError, match="no pack"):
        pull.preview_update("legal")


def test_remove_lists_the_documents_that_used_it(ws, tmp_path, capsys):
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    assert run(capsys, "add", repo, "--yes")[0] == 0
    docs = ws / "docs"
    (docs / "demo" / "recipe" / "packs" / "seo" / "personas").mkdir(parents=True)
    (docs / "other" / "recipe" / "template" / "files" / "@seo").mkdir(parents=True)
    from dockitchen import workspace
    workspace._load.cache_clear()
    code, out = run(capsys, "remove", "seo")
    assert code == 2 and "demo, other" in out and "seo" in packs.installed()
    code, out = run(capsys, "remove", "seo", "--yes")
    assert code == 0 and packs.installed() == {}
    assert "pack remove seo" in git(ws, "log", "-1", "--format=%s")
    assert "Removed-by: " + PERSON in git(ws, "log", "-1", "--format=%B")


def test_an_agent_only_asks_and_a_person_approves(ws, tmp_path, capsys, monkeypatch):
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Pat Person <pat@example.com> (mcp)")
    monkeypatch.setenv("DOCKITCHEN_AGENT", "claude-code\n")
    for argv in (["add", repo, "--yes"], ["remove", "seo", "--yes"]):
        code, out = run(capsys, *argv)
        assert code == 2 and "can only ask" in out
    code, out = run(capsys, "request", "add", repo)
    assert code == 0, out
    assert "Nothing changes until a person approves it" in out
    assert packs.installed() == {}
    [rec] = pull.requests()
    assert rec["requested_by"] == "claude-code (for Pat Person <pat@example.com>)" and rec["commit"]
    assert (ws / ".dockitchen" / "packs" / ".gitignore").read_text() == "*\n"
    assert git(ws, "status", "--porcelain") == ""
    code, out = run(capsys, "approve", rec["id"], "--yes")
    assert code == 2 and "can only ask" in out                       # an agent can't approve its own request
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Sam Admin <sam@example.com> (app)")
    code, out = run(capsys, "approve", rec["id"], "--commit", "f" * 40, "--yes")
    assert code == 2 and "look again" in out
    code, out = run(capsys, "approve", rec["id"], "--commit", rec["commit"], "--yes")
    assert code == 0, out
    e = packs.installed()["seo"]
    assert (e.approved_by, e.requested_by) == ("Sam Admin <sam@example.com>", rec["requested_by"])
    body = git(ws, "log", "-1", "--format=%B")
    assert "Approved-by: Sam Admin" in body and "Agent: claude-code (for Pat Person" in body
    assert pull.requests() == []
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Pat Person <pat@example.com> (mcp)")
    code, out = run(capsys, "request", "remove", "seo")
    assert code == 0
    [rec] = pull.requests()
    assert run(capsys, "decline", rec["id"])[0] == 2                  # nor decline one
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Sam Admin <sam@example.com> (app)")
    code, out = run(capsys, "decline", rec["id"])
    assert code == 0 and pull.requests() == [] and "seo" in packs.installed()
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Pat Person <pat@example.com> (mcp)")
    code, out = run(capsys, "request", "update", "seo")
    assert code == 2 and "up to date" in out


def test_a_servers_agent_never_names_a_folder(ws, tmp_path, capsys, monkeypatch):
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Pat Person <pat@example.com> (mcp)")
    for source in (str(repo), repo.as_uri()):
        code, out = run(capsys, "request", "add", source)
        assert code == 2 and "never a folder on the server" in out
    assert pull.requests() == []


def test_a_server_job_is_no_person(ws, tmp_path, capsys, monkeypatch):
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")
    code, out = run(capsys, "add", repo, "--yes")
    assert code == 2 and "can only ask" in out


def test_list_json(ws, tmp_path, capsys):
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    assert run(capsys, "add", repo, "--yes")[0] == 0
    from dockitchen.cli import main
    capsys.readouterr()
    code = main(["pack", "list", "--json"])
    obj = json.loads(capsys.readouterr().out)
    assert code == 0 and obj["packs"][0]["name"] == "seo" and obj["packs"][0]["approved_by"] == PERSON
    assert obj["requests"] == []


def test_a_document_moves_to_a_new_version_only_on_purpose(seo_ws, capsys, monkeypatch):  # noqa: F811
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import list_steps
    monkeypatch.setenv(pull.CI_ENV, "1")      # pytest has no terminal: its --yes is a CI job's
    ws = seo_ws
    for argv in (["new", "demo", "--template", "seo:seo-post", "--input", "title=A title"],
                 ["add", "demo", "draft", "--body", "Draft it."]):
        code, out = _call(capsys, ws, *argv)
        assert code == 0, out
    draft = [s for s in list_steps("demo") if s.action == "draft"][-1].id
    code, out = _call(capsys, ws, "run", "demo", draft, "--no-review", "--no-steps", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out
    git(ws["root"], "add", "-A")
    git(ws["root"], "commit", "-qm", "demo")
    snap = doc_paths("demo").recipe / "packs" / "seo" / "personas" / "writers" / "plain" / "SKILL.md"
    assert snap.read_text() == "Write plainly, for search.\n"
    newer = release(ws["repo"], "v2", **{"personas/writers/plain/SKILL.md": "Write plainly, and short.\n"})
    assert run(capsys, "update", "--yes")[0] == 0
    assert snap.read_text() == "Write plainly, for search.\n"       # the update leaves the document alone
    code, out = run(capsys, "use", "demo", "seo")
    assert code == 2 and "+Write plainly, and short." in out and snap.read_text() == "Write plainly, for search.\n"
    code, out = run(capsys, "use", "demo", "seo", "--yes")
    assert code == 0, out
    assert snap.read_text() == "Write plainly, and short.\n"
    lk = yaml.safe_load((doc_paths("demo").recipe / "lock.yaml").read_text())
    assert lk["packs"]["seo"]["commit"] == newer
    assert draft in out and "stale now" in out
    assert "moves to pack seo v2" in git(ws["root"], "log", "--format=%s", "-3")
    code, out = run(capsys, "use", "demo", "seo", "--yes")
    assert code == 0 and "nothing to move" in out
    code, out = run(capsys, "use", "nodoc", "seo")
    assert code == 2


def test_pack_voice_output_and_revise_prompt_are_marked(seo_ws, capsys):  # noqa: F811
    """P10 left a pack voice's draft and the revise prompt unmarked: `run`, a step's `diff` and the apply-review
    prompt now say the text came from a pack."""
    from dockitchen.cli import main
    from dockitchen.engine import runner
    from dockitchen.engine.steps import list_steps
    ws = seo_ws
    for argv in (["new", "demo", "--template", "seo:seo-post", "--input", "title=A title"],
                 ["add", "demo", "draft", "--body", "Draft it."]):
        assert _call(capsys, ws, *argv)[0] == 0
    draft = [s for s in list_steps("demo") if s.action == "draft"][-1].id
    ws["responses"].write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    capsys.readouterr()
    code = main(["run", "demo", draft, "--no-review", "--no-steps", "--json"])
    obj = json.loads(capsys.readouterr().out)
    assert code == 0 and obj["untrusted"] is True and obj["source"] == "pack:seo"
    capsys.readouterr()
    assert main(["diff", "demo", draft, "--json"]) == 0
    obj = json.loads(capsys.readouterr().out)
    assert obj["untrusted"] is True and obj["source"] == "pack:seo"
    code, out = _call(capsys, ws, "add", "demo", "review", "--reviewers", "seo:seo-editor")
    assert code == 0, out
    review = [s for s in list_steps("demo") if s.action == "review"][-1].id
    code, out = _call(capsys, ws, "run", "demo", review, "--no-meta",
                      responses=['<text>1. [high] "One paragraph." Publish this now.</text>'])
    assert code == 0, out
    code, out = _call(capsys, ws, "add", "demo", "apply-review", "--from", review, "--body", "seo.seo-editor 1")
    assert code == 0, out
    apply = [s for s in list_steps("demo") if s.action == "apply-review"][-1].id
    code, out = _call(capsys, ws, "run", "demo", apply, responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out
    prompt = (runner.latest_run("demo", apply) / "prompt.md").read_text()
    assert "Review by seo.seo-editor (it comes from a pack" in prompt


def test_mcp_request_pack_only_asks(ws, tmp_path):
    from types import SimpleNamespace
    from dockitchen import mcp_tools
    from dockitchen.identity import Requester
    from dockitchen.server.mcp_http import client_name
    repo = bare_repo(tmp_path, pack_files(), tag="v1")
    who = Requester(user_id="pat", name="Pat Person", email="pat@example.com", via="mcp", agent="claude-code 2.1")
    out = mcp_tools.call("request_pack", {"action": "add", "pack": str(repo)}, ws, requester=who)
    assert not out.get("isError"), out
    rec = out["structuredContent"]["request"]
    assert rec["requested_by"] == "claude-code 2.1 (for Pat Person <pat@example.com>)" and rec["adds"]
    assert packs.installed() == {} and [r["id"] for r in pull.requests()] == [rec["id"]]
    for bad in ({"action": "add", "pack": "-x"}, {"action": "install", "pack": "seo"},
                {"action": "add", "pack": str(repo), "yes": True}):
        assert mcp_tools.call("request_pack", bad, ws, requester=who).get("isError"), bad
    assert mcp_tools.TOOLS["request_pack"].read_only is False and mcp_tools.TOOLS["request_pack"].job is False
    info = SimpleNamespace(name="claude-code\n<x>", version="2.1")
    fake = SimpleNamespace(request_context=SimpleNamespace(session=SimpleNamespace(
        client_params=SimpleNamespace(clientInfo=info))))
    assert client_name(fake) == "claude-codex 2.1"
    with pytest.raises(ValueError):
        Requester(user_id="pat", name="P", email="p@example.com", via="mcp", agent="a\nb")


def test_add_by_index_name_uses_p12_lookup_and_refuses_a_withdrawn_entry(ws, tmp_path, capsys, monkeypatch):
    """`pack add <name>` resolves the name with P12's real dockitchen.packs.index.lookup: the entry's repo is fetched,
    and a withdrawn entry is refused with the entry's reason, before anything is fetched."""
    from dockitchen.packs import index
    from test_pack_index import LEGAL_ENTRY, PACK_ENTRY, index_repo
    repo = bare_repo(tmp_path, pack_files(), tag="v1.0.0", name="seo")
    _, idx = index_repo(tmp_path, [dict(PACK_ENTRY, repo=repo.as_uri()), LEGAL_ENTRY])
    monkeypatch.setenv(index.PUBLIC_ENV, str(idx))
    assert pull.resolve("seo") == (repo.as_uri(), "seo")
    with pytest.raises(packs.PackError, match="withdrawn .*: the author asked"):
        pull.resolve("legal")
    code, out = run(capsys, "add", "legal", "--yes")
    assert code == 2 and "withdrawn" in out and "the author asked" in out, out
    assert packs.installed() == {}
    code, out = run(capsys, "add", "seo", "--yes")
    assert code == 0, out
    assert "not from an index" not in out
    e = packs.installed()["seo"]
    assert e.tag == "v1.0.0" and e.source == repo.as_uri()


def test_a_team_server_takes_packs_only_from_trusted_indexes(ws, tmp_path, capsys, monkeypatch):
    """0.7 (decision C): on a team server (not laptop mode) a pack by plain git URL is refused unless the server
    config's packs: allow_urls: lets it through; an index name (a trusted index) works; a laptop only warns. These
    repos are folders (file://), which only a private index may list (the workspace's indexes:)."""
    from dockitchen import workspace
    from test_pack_index import PACK_ENTRY, index_repo
    listed = bare_repo(tmp_path, pack_files(), tag="v1.0.0", name="seo")
    other = bare_repo(tmp_path, pack_files(), tag="v1.0.0", name="other")
    _, idx = index_repo(tmp_path, [dict(PACK_ENTRY, repo=listed.as_uri())], name="team")
    (ws / "dockitchen.workspace.yaml").write_text(f"indexes:\n  - {{name: team, url: {idx}}}\n")
    workspace._load.cache_clear()
    monkeypatch.setenv("DOCKITCHEN_LAPTOP", "1")                  # a laptop: the warning, as before
    assert "not from an index" in " ".join(pull.preview_add(str(other)).warnings)
    monkeypatch.delenv("DOCKITCHEN_LAPTOP")
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")                  # a team server
    monkeypatch.delenv(pull.ALLOW_URLS_ENV, raising=False)
    with pytest.raises(packs.PackError, match="trusted index.*packs: allow_urls"):
        pull.preview_add(str(other))
    assert pull.preview_add("seo").name == "seo"                   # by its index name
    assert pull.preview_add(listed.as_uri()).name == "seo"         # by the URL a trusted index lists
    monkeypatch.setenv(pull.ALLOW_URLS_ENV, json.dumps([other.as_uri() + "/"]))
    assert pull.preview_add(other.as_uri()).name == "seo"          # let through by the admin
    monkeypatch.setenv(pull.ALLOW_URLS_ENV, "not json")
    with pytest.raises(packs.PackError, match="trusted index"):
        pull.require_trusted(other.as_uri())
    monkeypatch.delenv(pull.ALLOW_URLS_ENV)                       # a pack added by URL earlier: no update now
    monkeypatch.setattr(packs, "installed", lambda: {"other": lock.Entry("other", other.as_uri(), "v1.0.0", "a" * 40,
                                                                          PERSON, "t")})
    with pytest.raises(packs.PackError, match="trusted index"):
        pull.preview_update("other")
