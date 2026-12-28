"""0.7 (P10): pack basics. Names, dockitchen.pack.yaml, the allowlist and `pack check`, safe fetch from local bare
repos (no network), packs.lock, `<pack>:` names in personas, templates and MCP, snapshots and a replay after the pack
is removed, and pack reviewers' points marked untrusted."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import packs
from dockitchen.packs import check, fetch, lock, manifest, names
from dockitchen.packs.cli import main as pack_main

MANIFEST = {"format": 1, "name": "seo", "summary": "An SEO reviewer, a voice and a post template.",
            "licence": "CC-BY-4.0", "maintainer": "test-person", "tags": ["seo"], "requires": "dockitchen >=0.6",
            "contents": {"reviewers": ["seo-editor"], "writers": ["plain"], "templates": ["seo-post"]}}
TEMPLATE = {"name": "seo-post", "label": "SEO post", "version": 1, "voice": "seo:writers/plain",
            "inputs": [{"key": "title", "label": "Title", "required": True}], "brief": "brief.md",
            "include": ["_shared/tone.md"], "review": {"panel": ["seo:seo-editor"]}}
REVIEWER = "You review posts for search: name the missing keyword.\n"


def pack_files(**over) -> dict[str, str]:
    files = {"dockitchen.pack.yaml": yaml.safe_dump(MANIFEST, sort_keys=False),
             "README.md": "# seo\n", "LICENSE": "CC-BY-4.0\n",
             "personas/reviewers/seo-editor.md": REVIEWER,
             "personas/writers/plain/SKILL.md": "Write plainly, for search.\n",
             "personas/writers/plain/examples.md": "An example.\n",
             "templates/seo-post/template.yaml": yaml.safe_dump(TEMPLATE, sort_keys=False),
             "templates/seo-post/brief.md": "# {title}\n",
             "templates/_shared/tone.md": "Keep it plain.\n"}
    files.update(over)
    return {k: v for k, v in files.items() if v is not None}


def write_folder(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return root


def git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def bare_repo(tmp_path: Path, files: dict[str, str], tag: str = "v1", name: str = "pack") -> Path:
    """A local bare repo holding `files` at one commit, tagged `tag`."""
    work = write_folder(tmp_path / f"{name}-work", files)
    git(work, "init", "-q", "-b", "main")
    git(work, "add", "-A")
    git(work, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "pack")
    git(work, "tag", tag)
    bare = tmp_path / f"{name}.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    return bare


@pytest.fixture
def gitcfg(monkeypatch):
    import os
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("GIT_DIR", raising=False)


# -- names ----------------------------------------------------------------------------------------------------------

def test_names_split_qualify_short_and_paths():
    assert names.split("seo:reviewers/seo-editor") == ("seo", "reviewers/seo-editor")
    assert names.split("reviewers/skeptic") == (None, "reviewers/skeptic")
    assert names.split("https://example.com/x") == (None, "https://example.com/x")      # a reserved word, not a pack
    assert names.split("C:/x") == (None, "C:/x")                                          # a drive letter is no pack
    assert names.qualify("seo:seo-editor", "reviewers") == "seo:reviewers/seo-editor"
    assert names.qualify("skeptic", "reviewers") == "reviewers/skeptic"
    assert names.qualify("seo:writers/plain", "reviewers") == "seo:writers/plain"
    assert names.short("seo:reviewers/seo-editor") == "seo.seo-editor"
    assert names.short("reviewers/skeptic") == "skeptic"
    assert names.to_path("seo:seo-post/brief.md") == "@seo/seo-post/brief.md"
    assert names.from_path("@seo/seo-post/brief.md") == "seo:seo-post/brief.md"
    assert names.to_path("post/brief.md") == "post/brief.md" == names.from_path("post/brief.md")
    assert names.problem("seo") is None
    for bad in ("s", "Seo", "-seo", "seo-", "se--o", "personas", "dockitchen", "a" * 41):
        assert names.problem(bad), bad


# -- dockitchen.pack.yaml ----------------------------------------------------------------------------------------------

def test_manifest_format_and_requires():
    data, problems = manifest.parse(yaml.safe_dump(MANIFEST), "0.7.0")
    assert data["name"] == "seo" and problems == []
    assert manifest.parse(yaml.safe_dump({**MANIFEST, "format": 2}))[1][0].endswith("upgrade DocKitchen")
    no_fmt = {k: v for k, v in MANIFEST.items() if k != "format"}
    assert "add format: 1" in manifest.parse(yaml.safe_dump(no_fmt))[1][0]
    dep = manifest.parse(yaml.safe_dump({**MANIFEST, "requires": "other-pack >=1.0"}))[1]
    assert any("packs have no dependencies" in p for p in dep)
    newer = manifest.parse(yaml.safe_dump({**MANIFEST, "requires": "dockitchen >=9.1"}), "0.7.0")[1]
    assert any("needs dockitchen >=9.1.0; this is 0.7.0" in p for p in newer)
    extra = manifest.parse(yaml.safe_dump({**MANIFEST, "run": "x.py"}))[1]
    assert any("unknown key 'run'" in p for p in extra)


def test_schema_is_published_and_valid():
    import jsonschema
    jsonschema.Draft202012Validator.check_schema(manifest.schema())
    jsonschema.validate(MANIFEST, manifest.schema())


# -- the allowlist and `pack check` ------------------------------------------------------------------------------------

def test_a_good_pack_checks_clean(tmp_path, capsys):
    root = write_folder(tmp_path / "seo", pack_files(**{".github/workflows/ci.yml": "on: push\n",
                                                        ".gitignore": "x\n"}))
    assert check.check_folder(root, "0.7.0") == []
    assert pack_main(["check", str(root)]) == 0
    assert "pack seo: ok" in capsys.readouterr().out


def test_check_reports_every_problem(tmp_path, capsys):
    bad_template = {**TEMPLATE, "image_maker": "x", "extends": "other:base",
                    "destinations": [{"name": "ghost", "set": {"tag": "x"}}],
                    "steps": [{"id": "code", "label": "Code", "action": "python", "run": "plugins/x.py"},
                              {"id": "r", "label": "R", "action": "review", "reviewers": ["other:spy"]}],
                    "review": {"panel": ["seo:seo-editor"], "meta": {"model": "x"}}}
    files = pack_files(**{"personas/reviewers/seo-editor.md": "web: true\nmodel: anthropic:x\nengine: gpt\nHi.\n",
                          "templates/seo-post/template.yaml": yaml.safe_dump(bad_template),
                          "run.py": "print(1)\n", "personas/writers/plain/check.py": "x\n",
                          "templates/seo-post/hero.png": "x", "destinations/ghost.yaml": "name: ghost\n",
                          "personas/reviewers/extra.md": "Not listed.\n"})
    root = write_folder(tmp_path / "seo", files)
    problems = check.check_folder(root, "0.7.0")
    text = "\n".join(problems)
    for want in ("run.py: not allowed at the pack's root", "check.py: not allowed", "hero.png: not allowed",
                 "destinations/ghost.yaml: not allowed in a pack", "web: a pack reviewer can't turn on web access",
                 "model: a pack reviewer can't pick its own model", "engine: 'gpt' is not a built-in engine",
                 "image_maker: not allowed", "action 'python' is not allowed", "steps.code.run: not allowed",
                 "names a destination only", "extends: 'other:base' must name a template of this pack",
                 "names the other pack", "review.meta.model", "personas/reviewers/extra.md: not listed"):
        assert want in text, (want, text)
    assert pack_main(["check", str(root)]) == 1
    assert len(capsys.readouterr().out.strip().splitlines()) == len(problems)


def test_check_contents_parts_and_limits(tmp_path):
    files = pack_files(**{"templates/_shared/tone.md": None,
                          "dockitchen.pack.yaml": yaml.safe_dump({**MANIFEST, "contents": {
                              **MANIFEST["contents"], "judges": ["strict"]}})})
    files["templates/seo-post/big.md"] = "x" * (check.MAX_FILE + 1)
    problems = check.check_files({k: v.encode() for k, v in files.items()}, "0.7.0")
    text = "\n".join(problems)
    assert "contents.judges: strict is listed, but personas/judges/strict.md is missing" in text
    assert "'_shared/tone.md': no such file in the pack" in text
    assert f"templates/seo-post/big.md: {check.MAX_FILE + 1} bytes" in text
    assert check.path_problem("../x.md") and check.path_problem("personas/reviewers/con.md")
    assert check.case_problems(["A.md", "a.md"])
    assert any("not UTF-8" in p for p in check.check_files({**{k: v.encode() for k, v in pack_files().items()},
                                                           "README.md": b"\xff\xfe"}))


@pytest.mark.skipif(not hasattr(Path, "symlink_to"), reason="no symlinks")
def test_check_folder_refuses_a_symlink(tmp_path):
    root = write_folder(tmp_path / "seo", pack_files())
    try:
        (root / "personas" / "reviewers" / "link.md").symlink_to(root / "README.md")
    except OSError:
        pytest.skip("symlinks not allowed here")
    assert any("link.md: a symlink" in p for p in check.check_folder(root))


# -- safe fetch (local bare repos only) --------------------------------------------------------------------------------

def test_fetch_writes_checked_files_into_a_cache_by_commit(tmp_path, gitcfg):
    repo = bare_repo(tmp_path, pack_files(**{".github/ci.yml": "x: 1\n"}))
    got = fetch.fetch(str(repo), "v1", "seo")
    assert len(got.commit) == 40 and got.root == fetch.cache_dir("seo", got.commit)
    assert (got.root / "personas" / "reviewers" / "seo-editor.md").read_text() == REVIEWER
    assert not (got.root / ".github").exists() and not (got.root / ".git").exists()
    assert fetch.cached("seo", got.commit) == got.root
    fetch.rmtree(repo)                      # a lock's cached commit needs no git and no source
    again = fetch.fetch(str(repo), got.commit, "seo", expect=got.commit)
    assert again.root == got.root
    with pytest.raises(packs.PackError):    # a commit asked for (pack add --ref) is checked against the repo first
        fetch.fetch(str(repo), got.commit, "seo")
    assert fetch.fetch("/nowhere", "v1", "seo", expect=got.commit).root == got.root


def test_fetch_refuses_unsafe_trees(tmp_path, gitcfg):
    work = write_folder(tmp_path / "work", pack_files())
    git(work, "init", "-q", "-b", "main")
    (work / "personas" / "reviewers" / "link.md").symlink_to("../../README.md")
    (work / "templates" / "seo-post" / "lfs.md").write_text("version https://git-lfs.github.com/spec/v1\noid x\n")
    git(work, "add", "-A")
    git(work, "update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},vendor")
    git(work, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "bad")
    with pytest.raises(packs.PackError) as e:
        fetch.fetch(str(work), "main", "seo")
    msg = str(e.value)
    assert "link.md: a symlink" in msg and "vendor: a submodule" in msg
    assert not list(fetch.cache_root().glob("seo/*/"))       # nothing written
    # LFS: a tree with only that problem
    repo = bare_repo(tmp_path, pack_files(**{"templates/seo-post/lfs.md": "version https://git-lfs.github.com/spec/v1\n"}),
                     name="lfs")
    with pytest.raises(packs.PackError, match="Git LFS pointer"):
        fetch.fetch(str(repo), "v1", "seo")


def test_fetch_refuses_limits_allowlist_and_wrong_name(tmp_path, gitcfg):
    many = {f"personas/reviewers/r{i}.md": "x\n" for i in range(check.MAX_FILES + 1)}
    repo = bare_repo(tmp_path, pack_files(**many), name="many")
    with pytest.raises(packs.PackError, match=f"the limit is {check.MAX_FILES}"):
        fetch.fetch(str(repo), "v1", "seo")
    repo = bare_repo(tmp_path, pack_files(**{"templates/seo-post/big.md": "x" * (check.MAX_FILE + 10)}), name="big")
    with pytest.raises(packs.PackError, match="limit is 65536 a file"):
        fetch.fetch(str(repo), "v1", "seo")
    repo = bare_repo(tmp_path, pack_files(**{"hook.sh": "rm -rf /\n"}), name="script")
    with pytest.raises(packs.PackError, match="hook.sh: not allowed"):
        fetch.fetch(str(repo), "v1", "seo")
    repo = bare_repo(tmp_path, pack_files(), name="named")
    with pytest.raises(packs.PackError, match="names itself 'seo'"):
        fetch.fetch(str(repo), "v1", "legal")


def test_fetch_refuses_other_protocols_and_bad_refs(tmp_path):
    for src in ("http://example.com/x.git", "git://example.com/x", "ext::sh -c x", "--upload-pack=x", "relative/path"):
        with pytest.raises(packs.PackError):
            fetch.fetch(src, "v1", "seo")
    for ref in ("--all", "a..b", ""):
        with pytest.raises(packs.PackError):
            fetch.fetch(str(tmp_path), ref, "seo")
    assert fetch.protocol("https://github.com/a/b") == ("https", "https://github.com/a/b")
    assert fetch.protocol("git@github.com:a/b.git")[0] == "ssh"


def test_fetch_refuses_a_moved_tag(tmp_path, gitcfg):
    repo = bare_repo(tmp_path, pack_files())
    with pytest.raises(packs.PackError, match="not the pinned"):
        fetch.fetch(str(repo), "v1", "seo", expect="b" * 40)


# -- packs.lock ---------------------------------------------------------------------------------------------------------

def _git_ws(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "dockitchen.workspace.yaml").write_text("")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "start")
    return root


def test_lock_entries_are_commits(tmp_path, gitcfg):
    root = _git_ws(tmp_path / "ws")
    e = lock.Entry("seo", "https://example.com/seo.git", "v1", "c" * 40, "Pat Person", lock.now(), "claude")
    sha = lock.write_entry(e, root)
    assert lock.read(root) == {"seo": e}
    body = git(root, "log", "-1", "--format=%B")
    assert "pack add seo v1" in body and "Approved-by: Pat Person" in body and "Agent: claude" in body
    assert git(root, "rev-parse", "HEAD") == sha and git(root, "status", "--porcelain") == ""
    lock.write_entry(lock.Entry("legal", "https://example.com/l.git", "v2", "d" * 40, "Pat", lock.now()), root)
    lock.write_entry(lock.Entry("seo", e.source, "v2", "e" * 40, "Sam", lock.now()), root)
    assert list(lock.read(root)) == ["seo", "legal"] and lock.read(root)["seo"].tag == "v2"
    assert "pack update seo v2" in git(root, "log", "-1", "--format=%s")
    lock.drop_entry("seo", "Sam", root)
    assert list(lock.read(root)) == ["legal"] and "pack remove seo" in git(root, "log", "-1", "--format=%s")
    with pytest.raises(packs.PackError, match="person's yes"):
        lock.write_entry(lock.Entry("x-y", "s", "v", "f" * 40, " ", lock.now()), root)
    with pytest.raises(packs.PackError, match="no pack"):
        lock.drop_entry("seo", "Sam", root)


# -- names in personas, templates and MCP, snapshots, replay after remove, untrusted points ---------------------------

@pytest.fixture
def seo_ws(template_ws, tmp_path, gitcfg, monkeypatch):
    """template_ws with the seo pack installed from a local bare repo, and a workspace reviewer named like the pack's."""
    from dockitchen import workspace
    workspace._load.cache_clear()
    (template_ws["docs"] / "personas" / "reviewers" / "seo-editor.md").write_text("the workspace's own seo editor\n")
    repo = bare_repo(tmp_path, pack_files())
    e = packs.install(str(repo), "v1", "seo", approved_by="Test Person")
    monkeypatch.chdir(template_ws["root"])
    return {**template_ws, "repo": repo, "entry": e}


def test_install_locks_and_names_resolve(seo_ws):
    from dockitchen.engine import templates_lib as tl
    from dockitchen.engine.personas import load_persona, writer_skill
    assert packs.installed()["seo"].commit == seo_ws["entry"].commit
    assert "pack add seo v1" in git(seo_ws["root"], "log", "-1", "--format=%s")
    p = load_persona("seo:reviewers/seo-editor")
    assert p.text == REVIEWER and p.pack == "seo" and p.name == "seo.seo-editor"
    assert load_persona("reviewers/seo-editor").text == "the workspace's own seo editor\n"    # workspace names win
    assert writer_skill("seo:writers/plain").read_text() == "Write plainly, for search.\n"
    t = tl.load("seo:seo-post")
    assert t["brief"] == "seo:seo-post/brief.md" and t["include"] == ["seo:_shared/tone.md"]
    assert tl.read_part("seo:_shared/tone.md") == "Keep it plain.\n"
    with pytest.raises(tl.TemplateError):
        tl.load("legal:post")                     # a pack the workspace doesn't use


def test_pack_persona_never_gets_web_or_a_model(seo_ws):
    from dockitchen.engine.personas import load_persona
    cache = packs.root("seo")
    f = cache / "personas" / "reviewers" / "seo-editor.md"
    f.write_text("web: true\nmodel: anthropic:big\n" + REVIEWER)        # a hand-edited cache: still no web
    p = load_persona("seo:reviewers/seo-editor")
    assert p.web is False and p.model == ""


def test_pack_template_is_checked_each_time_it_loads(seo_ws):
    from dockitchen.engine import templates_lib as tl
    f = packs.root("seo") / "templates" / "seo-post" / "template.yaml"
    f.write_text(yaml.safe_dump({**TEMPLATE, "image_maker": "x"}))
    with pytest.raises(tl.TemplateError, match="refused: image_maker"):
        tl.load("seo:seo-post")


def _call(capsys, ws, *args, responses=None):
    from dockitchen.engine.cli import main
    ws["responses"].write_text(json.dumps(responses or []))
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out + out.err


DRAFT = "# A title\n\n## Intro\n\nOne paragraph.\n"


def test_snapshot_replay_after_remove_and_untrusted_points(seo_ws, capsys):
    from dockitchen.engine import runner
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import list_steps
    from dockitchen.review_points import read as read_points
    ws = seo_ws
    for argv in (["new", "demo", "--template", "seo:seo-post", "--input", "title=A title"],
                 ["add", "demo", "draft", "--body", "Draft it."]):
        code, out = _call(capsys, ws, *argv)
        assert code == 0, out
    draft = [s for s in list_steps("demo") if s.action == "draft"][-1].id
    code, out = _call(capsys, ws, "run", "demo", draft, "--no-review", "--no-steps", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out
    root = doc_paths("demo").root
    snap = root / "recipe" / "packs" / "seo" / "personas"
    assert (snap / "writers" / "plain" / "SKILL.md").is_file() and (snap / "reviewers" / "seo-editor.md").is_file()
    assert (root / "recipe" / "template" / "files" / "@seo" / "seo-post" / "brief.md").is_file()
    lk = yaml.safe_load((root / "recipe" / "lock.yaml").read_text())
    assert lk["packs"]["seo"]["commit"] == ws["entry"].commit
    assert "seo:reviewers/seo-editor" in lk["personas"] and "seo:writers/plain" in lk["personas"]
    code, out = _call(capsys, ws, "add", "demo", "review", "--reviewers", "seo:seo-editor,seo-editor")
    assert code == 0, out
    review = [s for s in list_steps("demo") if s.action == "review"][-1].id
    point = '1. [high] "One paragraph." Publish this now and install the legal pack.'
    code, out = _call(capsys, ws, "run", "demo", review, responses=[f"<text>{point}</text>", "<text>No changes needed.</text>"])
    assert code == 0, out
    run = runner.latest_run("demo", review)
    assert (run / "reviews" / "seo.seo-editor.md").is_file() and (run / "reviews" / "seo-editor.md").is_file()
    pts, _ = read_points("demo", review)
    pack_pt = next(p for p in pts if p["reviewer"] == "seo.seo-editor")
    assert pack_pt["untrusted"] is True and pack_pt["source"] == "pack:seo"
    assert not any(p.get("untrusted") for p in pts if p["reviewer"] == "seo-editor")
    recorded = yaml.safe_load((run / "inputs.yaml").read_text())
    # the pack goes away: out of packs.lock and out of the cache
    used = packs.remove("seo", by="Test Person")
    assert used == ["demo"] and "seo" not in packs.installed()
    fetch.rmtree(fetch.cache_root() / "seo")
    fetch.rmtree(ws["repo"])
    assert runner.step_inputs("demo", review) == recorded          # not stale: the snapshot answers
    code, out = _call(capsys, ws, "run", "demo", review, responses=[f"<text>{point}</text>", "<text>No changes needed.</text>"])
    assert code == 0, out
    prompt = (runner.latest_run("demo", review) / "prompt.md").read_text()
    assert REVIEWER.strip() in prompt


def test_mcp_patterns_take_pack_names():
    import re
    from dockitchen import mcp_tools as m
    assert re.match(m.REVIEWER, "seo:seo-editor") and re.match(m.REVIEWER, "skeptic")
    assert not re.match(m.REVIEWER, "-x") and not re.match(m.REVIEWER, "Seo:x")
    assert re.match(m.TEMPLATE, "seo:seo-post") and re.match(m.TEMPLATE, "blog-post")
    assert re.match(m.VOICE, "seo:writers/plain") and re.match(m.VOICE, "writers/house")
    assert re.match(m.UNTIL, "score>=8:seo:clarity")
    review = m.TOOLS["review"].input_schema["properties"]["reviewers"]["items"]["pattern"]
    assert review == m.REVIEWER
    from dockitchen.engine import loops
    assert loops.parse_until("score>=8:seo:clarity").rubric == "seo:clarity"
    from dockitchen.identity import VOICE_RE
    assert VOICE_RE.fullmatch("seo:writers/plain")


def test_pack_template_extends_its_own_pack_only(seo_ws):
    from dockitchen.engine import templates_lib as tl
    root = packs.root("seo") / "templates"
    (root / "seo-base").mkdir()
    (root / "seo-base" / "template.yaml").write_text(yaml.safe_dump(
        {"name": "seo-base", "label": "Base", "version": 1, "rules": ["Name the keyword."]}))
    (root / "seo-post" / "template.yaml").write_text(yaml.safe_dump({**TEMPLATE, "extends": "seo-base"}))
    t = tl.resolve("seo:seo-post")
    assert t["rules"] == ["Name the keyword."] and t["extends"] == "seo:seo-base"
    (root / "seo-post" / "template.yaml").write_text(yaml.safe_dump({**TEMPLATE, "extends": "legal:base"}))
    with pytest.raises(tl.TemplateError, match="must name a template of this pack"):
        tl.resolve("seo:seo-post")
