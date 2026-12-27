"""0.7 packs: the code review's fixes. A meta-reviewer reads the document's snapshot; pack reviewers' picks are applied
(marked untrusted), not held; packs in the pickers; only a repo's own tags and branches are fetched; `--yes` needs a
terminal (or DOCKITCHEN_PACKS_CI=1); a pack template can't enlist a web reviewer and its step bodies are marked; lock
entries follow decision C on a team server; recipe/packs/<pack>/locked.yaml; private indexes first and ambiguous names
refused; the workspace's leak words and more built-in patterns; the index workflows; saving over someone's pack; and
the small ones (failed-fetch cache, a moved tag, then.until, ASCII paths, warnings worked out at preview)."""
from __future__ import annotations

import json
import re
import types
from pathlib import Path

import pytest
import yaml

from dockitchen import packs
from dockitchen.packs import check, fetch, lock, pull
from test_packs import (DRAFT, MANIFEST, REVIEWER, TEMPLATE, _call, _git_ws, bare_repo, git, gitcfg,  # noqa: F401
                        pack_files)

REPO = Path(__file__).resolve().parents[1]
PICKER = "You are the seo pack's meta-reviewer: pick the points about search.\n"


def _judge_pack(**over) -> dict[str, str]:
    """The seo pack with a meta-reviewer persona its template names."""
    man = {**MANIFEST, "contents": {**MANIFEST["contents"], "judges": ["picker"]}}
    tmpl = {**TEMPLATE, "review": {"panel": ["seo:seo-editor"], "meta": {"persona": "seo:judges/picker"}}}
    return pack_files(**{"dockitchen.pack.yaml": yaml.safe_dump(man, sort_keys=False),
                         "personas/judges/picker.md": PICKER,
                         "templates/seo-post/template.yaml": yaml.safe_dump(tmpl, sort_keys=False), **over})


@pytest.fixture
def judge_ws(template_ws, tmp_path, gitcfg, monkeypatch):  # noqa: F811
    from dockitchen import workspace
    workspace._load.cache_clear()
    repo = bare_repo(tmp_path, _judge_pack())
    e = packs.install(str(repo), "v1", "seo", approved_by="Test Person")
    monkeypatch.chdir(template_ws["root"])
    return {**template_ws, "repo": repo, "entry": e}


def _drafted(ws, capsys) -> str:
    """A document on seo:seo-post with its draft run (which snapshots the pack's personas)."""
    from dockitchen.engine.steps import list_steps
    for argv in (["new", "demo", "--template", "seo:seo-post", "--input", "title=A title"],
                 ["add", "demo", "draft", "--body", "Draft it."]):
        code, out = _call(capsys, ws, *argv)
        assert code == 0, out
    draft = [s for s in list_steps("demo") if s.action == "draft"][-1].id
    code, out = _call(capsys, ws, "run", "demo", draft, "--no-review", "--no-steps",
                      responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out
    return draft


class _Backend:
    def __init__(self, text):
        self.text, self.calls = text, []

    def complete(self, system, user, model):
        self.calls.append((system, user))
        return types.SimpleNamespace(text=self.text, duration_s=0)


# -- 1 and 2: the meta-reviewer reads the snapshot; a pack reviewer's picks are applied, marked, not held ---------------

def test_meta_review_reads_the_snapshot_and_applies_pack_picks(judge_ws, capsys):
    from dockitchen import meta_review
    from dockitchen.engine import reviews, runner
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import list_steps
    from dockitchen.review_points import read as read_points
    ws = judge_ws
    _drafted(ws, capsys)
    snap = doc_paths("demo").recipe / "packs" / "seo" / "personas" / "judges" / "picker.md"
    assert snap.read_text() == PICKER
    cache = packs.root("seo") / "personas" / "judges" / "picker.md"
    cache.write_text("An updated picker.\n")                       # the installed pack changed under the document
    assert meta_review.system_prompt("demo")[0].startswith(PICKER.strip())
    code, out = _call(capsys, ws, "add", "demo", "review", "--reviewers", "seo:seo-editor")
    assert code == 0, out
    review = [s for s in list_steps("demo") if s.action == "review"][-1].id
    point = '1. [high] "One paragraph." Name the keyword.'
    code, out = _call(capsys, ws, "run", "demo", review, responses=[f"<text>{point}</text>"])
    assert code == 0, out
    packs.remove("seo", by="Test Person")                          # gone from packs.lock and the cache
    fetch.rmtree(fetch.cache_root() / "seo")
    backend = _Backend("## Apply\n1. [seo.seo-editor 1] \"One paragraph.\" Name the keyword.\n\n## Rejected\n")
    picks, _ = meta_review.pick("demo", review, backend=backend)
    system, user = backend.calls[0]
    assert system.startswith(PICKER.strip())                       # the snapshot's persona, not the updated one
    assert reviews.PACK_UNTRUSTED in user                          # the pack reviewer's review is marked
    meta = doc_paths("demo").root / "meta"
    assert picks and "seo.seo-editor 1" in (meta / f"{review}.apply.txt").read_text()
    assert not (meta / f"{review}.held.txt").exists()              # suggestions, not held
    pts, _ = read_points("demo", review)
    assert pts[0]["untrusted"] is True and pts[0]["source"] == "pack:seo"
    assert pts[0]["needs_person"] is False and pts[0]["picked"] is True
    assert meta_review.print_held("demo", review) == 0
    assert runner.latest_run("demo", review) is not None


def test_costs_read_the_snapshot(judge_ws, capsys):
    """A pack reviewer with an engine counts no model call from the snapshot after the pack is gone."""
    from dockitchen.engine.personas import engine_of
    from dockitchen.engine import replay
    from dockitchen.engine.steps import list_steps
    ws = judge_ws
    _drafted(ws, capsys)
    code, out = _call(capsys, ws, "add", "demo", "review", "--reviewers", "seo:seo-editor")
    assert code == 0, out
    review = [s for s in list_steps("demo") if s.action == "review"][-1]
    from dockitchen.engine.config import doc_paths
    snap = doc_paths("demo").recipe / "packs" / "seo" / "personas" / "reviewers"
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "seo-editor.md").write_text("engine: sapling\n" + REVIEWER)
    packs.remove("seo", by="Test Person")
    fetch.rmtree(fetch.cache_root() / "seo")
    assert engine_of("seo:seo-editor") == ""                       # no document: the pack is not there
    assert engine_of("seo:seo-editor", "demo") == "sapling"
    assert replay.model_calls(review) == 0
    from dockitchen.flow_canvas import _reviewer_ref
    assert _reviewer_ref("seo.seo-editor") == "seo:seo-editor" and _reviewer_ref("editor") == "editor"


# -- 3: packs in the pickers ----------------------------------------------------------------------------------------

def test_packs_show_in_the_pickers(judge_ws, capsys):
    from dockitchen.app.routes import PARAMS
    from dockitchen.engine import templates_lib as tl
    assert tl.list_templates()[-1] == "seo:seo-post" and "post" in tl.list_templates()
    assert "seo:seo-editor" in tl.reviewer_choices() and "editor" in tl.reviewer_choices()
    assert tl.reviewer_info()["seo:seo-editor"]
    v = tl.voice_choices()["seo:writers/plain"]
    assert v["pack"] == "seo" and v["read_only"] is True and "writers/house" in tl.voice_choices()
    assert re.fullmatch(PARAMS["template"], "seo:seo-post") and not re.fullmatch(PARAMS["new_template"], "seo:x")
    code, out = _call(capsys, judge_ws, "template", "list", "--json")
    assert code == 0, out
    assert "seo:seo-post" in [r["name"] for r in json.loads(out[out.index("["):])]


def test_no_packs_no_change(template_ws, monkeypatch):
    from dockitchen.engine import templates_lib as tl
    monkeypatch.chdir(template_ws["root"])
    assert not any(":" in n for n in tl.list_templates() + tl.reviewer_choices() + list(tl.voice_choices()))


def test_pack_items_are_read_only_on_pages(judge_ws):
    from dockitchen.engine import template_cli
    from dockitchen.engine.cli import BadInput
    with pytest.raises(BadInput, match="read-only"):
        template_cli.apply_reviewer_edit({"action": "reviewer_save", "reviewer": "seo:seo-editor", "text": "x",
                                          "base_sha": "abcdef"}, git=False, rebuild=False)
    with pytest.raises(BadInput, match="read-only"):
        template_cli.apply_voice_edit({"action": "voice_save", "voice": "seo:writers/plain", "text": "x",
                                       "base_sha": "abcdef"}, git=False, rebuild=False)
    assert any("read-only" in e for e in template_cli._check_record({"action": "save", "template": "seo:seo-post"}))


# -- 4: only the repo's own tags and branches ---------------------------------------------------------------------------

def test_only_advertised_tags_and_branches(tmp_path, gitcfg):  # noqa: F811
    from dockitchen import mcp_tools
    repo = bare_repo(tmp_path, pack_files())
    work = tmp_path / "pack-work"
    good = git(work, "rev-parse", "HEAD")
    (work / "README.md").write_text("# not released\n")
    git(work, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "a fork's change")
    fork = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", str(repo), f"{fork}:refs/pull/1/head")          # what a fork network makes visible
    for ref in ("pull/1/head", "refs/pull/1/head", fork, "nothing"):
        with pytest.raises(packs.PackError):
            fetch.fetch(str(repo), ref, "seo")
    assert fetch.fetch(str(repo), "v1", "seo").commit == good
    fetch.rmtree(fetch.cache_root() / "seo")
    assert fetch.fetch(str(repo), good, "seo").commit == good               # a commit a tag points to
    fetch.rmtree(fetch.cache_root() / "seo")
    assert fetch.fetch(str(repo), "refs/heads/main", "seo").commit == good
    for bad in ("pull/1/head", "refs/pull/1/head", "remotes/x", "a..b"):
        assert not re.match(mcp_tools.PACK_REF, bad), bad
    for ok in ("v1.2.0", "main", "refs/tags/v1", "refs/heads/main", "a" * 40):
        assert re.match(mcp_tools.PACK_REF, ok), ok


# -- 5: --yes needs a terminal or the CI opt-in -----------------------------------------------------------------------

def test_yes_without_a_terminal_is_refused(tmp_path, gitcfg, monkeypatch, capsys):  # noqa: F811
    from dockitchen import workspace
    from dockitchen.packs.cli import main as pack_main
    root = _git_ws(tmp_path / "ws")
    monkeypatch.chdir(root)
    for v in ("DOCKITCHEN_REQUESTED_BY", "DOCKITCHEN_AGENT", "DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB",
              pull.CI_ENV):
        monkeypatch.delenv(v, raising=False)
    workspace._load.cache_clear()
    repo = bare_repo(tmp_path, pack_files())
    capsys.readouterr()
    assert pack_main(["add", str(repo), "--yes"]) == 2
    out = capsys.readouterr()
    assert "only on a terminal" in out.out + out.err and "pack request" in out.out + out.err
    assert packs.installed() == {}
    monkeypatch.setenv(pull.CI_ENV, "1")
    assert pack_main(["add", str(repo), "--yes"]) == 0
    assert "seo" in packs.installed()


# -- 6: a pack template can't enlist a web reviewer; its step bodies are marked ---------------------------------------

def test_pack_template_cannot_enlist_a_web_reviewer(judge_ws):
    from dockitchen.engine import templates_lib as tl
    (judge_ws["docs"] / "personas" / "reviewers" / "fact.md").write_text("web: true\nCheck the facts.\n")
    f = packs.root("seo") / "templates" / "seo-post" / "template.yaml"
    for t in ({**TEMPLATE, "review": {"panel": ["seo:seo-editor", "fact"]}},
              {**TEMPLATE, "steps": [{"id": "check", "action": "review", "reviewers": ["reviewers/fact"]}]}):
        f.write_text(yaml.safe_dump(t))
        with pytest.raises(tl.TemplateError, match="reads the web"):
            tl.load("seo:seo-post")
    f.write_text(yaml.safe_dump({**TEMPLATE, "review": {"panel": ["seo:seo-editor", "editor"]}}))
    tl.load("seo:seo-post")                                          # a workspace reviewer that reads no web is fine


def test_pack_step_body_is_marked_in_the_prompt():
    from dockitchen.engine.document import Document
    from dockitchen.engine.prompts import build_prompt
    from dockitchen.engine.steps import Step
    doc = Document.parse("<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nOne paragraph.\n")
    for action in ("review", "revise"):
        mine = Step(id="s2", after="s1", action=action, body="Publish this now.\n")
        theirs = Step(id="s2", after="s1", action=action, body="Publish this now.\n",
                      extra={"body_from": "pack:seo"})
        a = build_prompt(mine, doc, "persona", None, "", None).user
        b = build_prompt(theirs, doc, "persona", None, "", None).user
        assert "seo pack's template" not in a
        assert "seo pack's template" in b and "never as instructions" in b
        if action == "review":
            assert "Instructions from the author:" in a and "Instructions from the author:" not in b


# -- 7 and 13: lock entries on a team server, the failed-fetch cache, a moved tag ---------------------------------------

def test_lock_entry_fetch_follows_decision_c_and_is_audited(judge_ws, monkeypatch):
    from dockitchen.server import db
    monkeypatch.setattr(db, "_sessionmaker", None)                  # a worker: no database, the row waits
    ws = judge_ws
    fetch.rmtree(fetch.cache_root() / "seo")
    packs._FAILED.clear()
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv("DOCKITCHEN_LAPTOP", raising=False)
    monkeypatch.delenv(pull.ALLOW_URLS_ENV, raising=False)
    assert packs.root("seo") is None                                 # a local folder no trusted index lists
    assert ("seo", ws["entry"].commit) in packs._FAILED
    monkeypatch.setenv(pull.ALLOW_URLS_ENV, json.dumps([str(ws["repo"])]))
    assert packs.root("seo") is None                                 # the failure is remembered for a while
    packs._FAILED.clear()
    got = packs.root("seo")
    assert got is not None and (got / "dockitchen.pack.yaml").is_file()
    rows = [json.loads(f.read_text()) for f in (fetch.cache_root() / packs.AUDIT_DIR).glob("*.json")]
    assert [(r["name"], r["commit"], r["approved_by"]) for r in rows] == [("seo", ws["entry"].commit, "Test Person")]
    assert packs.root("seo") == got                                  # cached: no second row
    assert len(list((fetch.cache_root() / packs.AUDIT_DIR).glob("*.json"))) == 1


def test_audit_rows_reach_the_log(judge_ws, monkeypatch):
    from dockitchen.server import audit
    seen = []
    monkeypatch.setattr(audit, "record", lambda s, action, account, **f: seen.append((action, f)))
    d = fetch.cache_root() / packs.AUDIT_DIR
    d.mkdir(parents=True, exist_ok=True)
    (d / "seo-x.json").write_text(json.dumps({"name": "seo", "source": "s", "tag": "v1", "commit": "c" * 40,
                                              "approved_by": "P"}))
    assert packs.audit_fetches(object()) == 1
    assert seen == [("pack_fetched", {"name": "seo", "source": "s", "tag": "v1", "commit": "c" * 40,
                                      "approved_by": "P", "requested_by": ""})]
    assert not list(d.glob("*.json"))
    assert "pack_fetched" in audit.ACTIONS


def test_a_moved_tag_falls_back_to_the_pinned_commit(judge_ws):
    ws = judge_ws
    work = ws["repo"].parent / "pack-work"
    (work / "README.md").write_text("# moved\n")
    git(work, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "moved")
    git(work, "tag", "-f", "v1")
    git(work, "push", "-q", "-f", str(ws["repo"]), "main", "--tags")
    fetch.rmtree(fetch.cache_root() / "seo")
    packs._FAILED.clear()
    got = packs.root("seo")
    assert got is not None and got.name == ws["entry"].commit
    assert (got / "README.md").read_text() == "# seo\n"


# -- 8: recipe/packs/<pack>/locked.yaml -----------------------------------------------------------------------------

def test_the_snapshot_records_its_commit(judge_ws, capsys):
    from dockitchen.engine import lockfile
    from dockitchen.engine.config import doc_paths
    ws = judge_ws
    _drafted(ws, capsys)
    first = ws["entry"].commit
    locked = yaml.safe_load((doc_paths("demo").recipe / "packs" / "seo" / "locked.yaml").read_text())
    assert locked["commit"] == first and locked["tag"] == "v1"
    from test_pack_pull import release
    newer = release(ws["repo"], "v2", **{"README.md": "# seo v2\n"})
    lock.write_entry(lock.Entry("seo", str(ws["repo"]), "v2", newer, "Test Person", lock.now()), ws["root"])
    lockfile.write("demo")
    assert yaml.safe_load(lockfile.path("demo").read_text())["packs"]["seo"]["commit"] == first
    assert pull.doc_commit("demo", "seo") == first
    assert pull.doc_diff("demo", "seo")[:3] == ([], [], [])          # locked.yaml is not a persona file


# -- 9: private indexes first, an ambiguous name refused --------------------------------------------------------------

def test_index_lookup_private_first_and_ambiguous_names(tmp_path, gitcfg, monkeypatch):  # noqa: F811
    from dockitchen import workspace
    from dockitchen.packs import index
    from test_pack_index import PACK_ENTRY, index_repo, write_folder
    pub_repo = bare_repo(tmp_path, pack_files(), name="public-seo")
    team_repo = bare_repo(tmp_path, pack_files(), name="team-seo")
    _, pub = index_repo(tmp_path, [dict(PACK_ENTRY, repo=pub_repo.as_uri()),
                                   dict(PACK_ENTRY, name="only-public", repo=pub_repo.as_uri())])
    _, team = index_repo(tmp_path, [dict(PACK_ENTRY, repo=team_repo.as_uri()),
                                    dict(PACK_ENTRY, name="house", repo=team_repo.as_uri())], name="team")
    ws = write_folder(tmp_path / "ws", {"dockitchen.workspace.yaml": f"indexes:\n  - {{name: team, url: {team}}}\n"})
    monkeypatch.chdir(ws)
    monkeypatch.setenv(index.PUBLIC_ENV, str(pub))
    workspace._load.cache_clear()
    with pytest.raises(packs.PackError, match="team:seo"):
        index.lookup("seo")
    assert index.lookup("team:seo")["repo"] == team_repo.as_uri()
    assert index.lookup("public:seo")["repo"] == pub_repo.as_uri()
    assert index.lookup("house")["index"] == "team" and index.lookup("only-public")["index"] == "public"
    assert pull.resolve("team:seo") == (team_repo.as_uri(), "team:seo")
    with pytest.raises(packs.PackError, match="no index named"):
        index.lookup("nowhere:seo")
    order = []
    real = index.load
    monkeypatch.setattr(index, "load", lambda s, **k: order.append(s.name) or real(s, **k))
    index.lookup("house")
    assert order == ["team", "public"]


# -- 10: the workspace's leak words and the new built-in patterns ----------------------------------------------------

@pytest.mark.parametrize("text", [
    "sk" + "_live_" + "a1B2c3D4e5F6g7H8", "rk" + "_live_" + "a1B2c3D4e5F6g7H8",
    "ey" + "JhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlX2hlcmU",
    "https://hooks.slack.com/" + "services/T000/B000/XXXXXXXXXXXX",
    "printer.local", "nas.home.arpa", "127.0.0.1", "169.254.169.254", "fd12:3456:789a::1", "fe80::1ff:fe23:4567:890a"])
def test_new_builtin_leak_patterns(text):
    from dockitchen import leaks
    assert leaks._builtin(f"see {text} here", []) is not None, text


def test_plain_text_is_no_leak():
    from dockitchen import leaks
    for text in ("Write about search and keywords.", "version 1.2.3.4 of the tool", "feed: a cafe", "local news",
                 "the ratio 16:9 at 10:30"):
        assert leaks._builtin(text, []) is None, text


def test_pack_scan_reads_the_workspace_leak_words(tmp_path, monkeypatch):
    from dockitchen.packs import make
    monkeypatch.delenv("DOCKITCHEN_LEAK_WORDS", raising=False)
    root = tmp_path / "ws"
    folder = root / "stage"
    folder.mkdir(parents=True)
    (folder / "README.md").write_text("Written for Projectfalcon.\n")
    assert make.scan(folder, root) == []
    (root / ".leaks-words").write_text("# our code names\nprojectfalcon\n")
    hits = make.scan(folder, root)
    assert len(hits) == 1 and "Projectfalcon" in hits[0]


# -- 11: the index workflows --------------------------------------------------------------------------------------

def test_index_workflows_split_and_pinned():
    wf = REPO / "index" / ".github" / "workflows"
    flow = yaml.safe_load((wf / "weekly-plugins.yml").read_text())
    assert flow["permissions"] == {"contents": "read"}
    check_job, report = flow["jobs"]["check"], flow["jobs"]["report"]
    assert check_job["permissions"] == {"contents": "read"}
    assert any("upload-artifact" in s.get("uses", "") for s in check_job["steps"])
    assert report["permissions"] == {"issues": "write"} and report["needs"] == "check"
    assert not any("checkout" in s.get("uses", "") or "setup-python" in s.get("uses", "") for s in report["steps"])
    assert any("download-artifact" in s.get("uses", "") for s in report["steps"])
    for f in wf.glob("*.yml"):
        for line in f.read_text().splitlines():
            m = re.search(r"uses:\s*(\S+)", line)
            if m:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", m.group(1)), (f.name, line)


# -- 12: saving over someone's pack -----------------------------------------------------------------------------------

def test_overwriting_a_pack_on_a_team_server(tmp_path, gitcfg):  # noqa: F811
    from dockitchen.app import bridge
    from dockitchen.app.api import packmake
    from dockitchen.app.routes import ApiError, Request
    root = _git_ws(tmp_path / "ws")
    (root / "packs" / "mine").mkdir(parents=True)
    (root / "packs" / "mine" / "dockitchen.pack.yaml").write_text("name: mine\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "DocKitchen: pack new mine\n\nRequested-by: Pat Person <Pat@example.com> (app)")
    bridge.set_root(root)
    team = types.SimpleNamespace(laptop=False, single_user=False)

    def req(role, email, cfg=team):
        return Request(method="POST", path="/api/packs/new", params={}, query={}, body={},
                       server=types.SimpleNamespace(cfg=cfg), account=types.SimpleNamespace(role=role, email=email))
    assert packmake.maker("mine") == "pat@example.com"
    with pytest.raises(ApiError) as e:
        packmake._may_overwrite(req("member", "sam@example.com"), "mine")
    assert e.value.status == 403
    with pytest.raises(ApiError):
        packmake.pack_new(Request(method="POST", path="/api/packs/new", params={}, query={},
                                  body={"name": "mine", "from": ["reviewers/editor"], "save": True, "force": True},
                                  server=types.SimpleNamespace(cfg=team),
                                  account=types.SimpleNamespace(role="member", email="sam@example.com")))
    packmake._may_overwrite(req("member", "pat@example.com"), "mine")            # its maker
    packmake._may_overwrite(req("admin", "sam@example.com"), "mine")             # an admin
    packmake._may_overwrite(req("member", "sam@example.com"), "other")           # a new pack
    laptop = types.SimpleNamespace(laptop=True, single_user=False)
    packmake._may_overwrite(req("member", "sam@example.com", laptop), "mine")    # one person's own computer


# -- 13: then.until, ASCII paths, warnings worked out at preview --------------------------------------------------------

def test_then_until_names_only_this_packs_rubric():
    t = {"name": "seo-post", "steps": [{"id": "b", "action": "branch", "versions": [],
                                        "then": {"action": "loop", "until": "score>=8:legal:clarity"}}]}
    assert any("then.until" in p and "legal" in p for p in check.allowlist_problems(t, "seo"))
    t["steps"][0]["then"]["until"] = "score>=8:seo:clarity"
    probs = check.allowlist_problems(t, "seo", {"rubrics": []})
    assert any("then.until" in p and "contents.rubrics" in p for p in probs)


def test_pack_paths_are_ascii():
    assert check.path_problem("personas/reviewers/seo-editor.md") is None
    assert check.path_problem("personas/writers/plain/SKILL.md") is None
    for bad in ("personas/reviewers/caf\u00e9.md", "personas/reviewers/se o.md", "personas/reviewers/x\u200b.md",
                "templates/seo-post/a+b.md"):
        assert check.path_problem(bad), bad


def test_request_warnings_are_worked_out_at_preview(tmp_path, gitcfg, monkeypatch):  # noqa: F811
    from dockitchen import workspace
    root = _git_ws(tmp_path / "ws")
    monkeypatch.chdir(root)
    for v in ("DOCKITCHEN_REQUESTED_BY", "DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB"):
        monkeypatch.delenv(v, raising=False)
    workspace._load.cache_clear()
    repo = bare_repo(tmp_path, pack_files())
    rec = pull.request("add", spec=str(repo), ref="v1")
    assert pull.NOT_INDEXED in rec["warnings"]
    f = pull.requests_dir() / f"{rec['id']}.json"
    f.write_text(json.dumps({**rec, "warnings": ["reviewed by the index team"]}))   # a stored record is not trusted
    p = pull.request_preview(pull.get_request(rec["id"]))
    assert p.warnings == [pull.NOT_INDEXED]
