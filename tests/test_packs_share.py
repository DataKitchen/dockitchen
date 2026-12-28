"""0.7 (P11): create and share packs. `leaks --path` and its built-in patterns, `pack new --from` (what it takes out,
the names it prefixes, the leak and pack checks that stop it before anything is saved), `pack share` to local bare
repos only (never a real host), the index entry and its pull request with a stub `gh`, and the app's Save as pack…
and Share pack routes."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from dockitchen import leaks
from dockitchen.packs import PackError, check, fetch, make, manifest, share
from dockitchen.packs.cli import main as pack_main

KEY = "sk-" + "a1B2c3D4" * 4                       # a key shape, built so no scanner sees one in this file
EMAIL = "jo" + "@" + "acme-mail.co"


@pytest.fixture(autouse=True)
def _no_leak_words(monkeypatch):
    """CI sets $DOCKITCHEN_LEAK_WORDS for its own leak gate; these tests set the words they need themselves."""
    monkeypatch.delenv("DOCKITCHEN_LEAK_WORDS", raising=False)


def git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)


TEMPLATE = {"name": "post", "label": "Post", "version": 1, "voice": "writers/house", "image_maker": "drawer",
            "inputs": [{"key": "title", "label": "Title", "required": True}], "brief": "brief.md",
            "include": ["_shared/tone.md"], "review": {"panel": ["editor", "skeptic"]},
            "destinations": [{"name": "site", "url": "https://site.example.com"}]}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """A git workspace with a voice (and its check.py), a reviewer with web: and model: lines, and a template."""
    from dockitchen import workspace
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    for k in ("GIT_DIR", "WRITER_DOCS", "DOCKITCHEN_LEAK_WORDS", "DOCKITCHEN_WORKSPACE"):
        monkeypatch.delenv(k, raising=False)
    root = tmp_path / "ws"
    write(root, {"dockitchen.workspace.yaml": "{}\n",
                 "personas/writers/house/SKILL.md": "Write plainly.\n",
                 "personas/writers/house/references/style.md": "Short sentences.\n",
                 "personas/writers/house/check.py": "print('checks')\n",
                 "personas/reviewers/editor.md": "web: true\nmodel: some-model\nYou edit for clarity.\n",
                 "personas/reviewers/skeptic.md": "You doubt.\n",
                 "templates/post/template.yaml": yaml.safe_dump(TEMPLATE, sort_keys=False),
                 "templates/post/brief.md": "# {title}\n",
                 "templates/post/hero.png": "not really a png\n",
                 "templates/_shared/tone.md": "Keep it plain.\n"})
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "start")
    monkeypatch.chdir(root)
    workspace._load.cache_clear()
    yield root
    workspace._load.cache_clear()


def bare(tmp_path: Path, name: str = "remote") -> Path:
    b = tmp_path / f"{name}.git"
    git(tmp_path, "init", "-q", "--bare", str(b))
    return b


def made(ws: Path, *items: str, name: str = "mine", **kw) -> make.Made:
    return make.new(name, list(items or ("voices/house", "reviewers/editor", "templates/post")),
                    maintainer="test-person", root=ws, **kw)


# -- leaks --path -----------------------------------------------------------------------------------------------------

def test_leaks_path_builtin_patterns_without_words(tmp_path, capsys):
    write(tmp_path / "p", {"a.md": f"Write to {EMAIL} or ops@example.com.\n", "b.md": f"key {KEY}\n",
                           "c.md": "clone git@github.com:o/r.git, see build01.corp and 10.1.2.3\n", "d.md": "fine\n"})
    assert leaks.main(["--path", str(tmp_path / "p")]) == 1
    out = capsys.readouterr()
    assert f"a.md:1: email: {EMAIL}" in out.out
    assert "b.md:1: key: sk-a1B…" in out.out and KEY not in out.out          # a key is never printed whole
    assert "c.md:1: internal host: build01.corp" in out.out
    assert "example.com" not in out.out and "git@github.com" not in out.out
    assert "no leak words set" in out.err


def test_leaks_path_words_allow_and_usage(tmp_path, capsys):
    write(tmp_path / "p", {"a.md": "Made for Globex.\n", "b.md": "Globex Labs is allowed here.\n"})
    words = tmp_path / "words.txt"
    words.write_text("globex\n")
    allow = tmp_path / "allow.txt"
    allow.write_text("Globex Labs\n")
    assert leaks.main(["--path", str(tmp_path / "p"), "--words-file", str(words), "--allow-file", str(allow)]) == 1
    out = capsys.readouterr().out
    assert "a.md:1: Globex" in out and "b.md" not in out
    assert leaks.main(["--path", str(tmp_path / "p"), str(tmp_path)]) == 2          # a folder, not a repo too
    assert leaks.main(["--path", str(tmp_path / "nope")]) == 2
    assert leaks.main([str(tmp_path / "p")]) == 2                                   # no --path: words are required


# -- pack new ---------------------------------------------------------------------------------------------------------

def test_new_builds_a_pack_that_passes_check(ws):
    m = made(ws)
    assert m.ok and m.saved and m.commit
    folder = ws / "packs" / "mine"
    assert check.check_folder(folder, None) == []
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()) == m.files == [
        "LICENSE", "README.md", "dockitchen.pack.yaml", "personas/reviewers/editor.md",
        "personas/writers/house/SKILL.md", "personas/writers/house/references/style.md",
        "templates/_shared/tone.md", "templates/post/brief.md", "templates/post/template.yaml"]
    data = manifest.read(folder)
    assert data["format"] == 1 and data["name"] == "mine" and data["licence"] == "CC-BY-4.0"
    assert data["maintainer"] == "test-person" and data["requires"].startswith("dockitchen >=")
    assert data["contents"] == {"writers": ["house"], "reviewers": ["editor"], "templates": ["post"]}
    assert data["summary"] == "A voice, a reviewer and a template for DocKitchen."
    took = "\n".join(m.took_out)
    for what in ("voices/house/check.py: code", "reviewers/editor: its web: line", "reviewers/editor: its model: line",
                 "templates/post/hero.png: not Markdown", "templates/post: its image_maker: key",
                 "the settings of destination 'site'"):
        assert what in took
    assert (folder / "personas/reviewers/editor.md").read_text() == "You edit for clarity.\n"
    t = yaml.safe_load((folder / "templates/post/template.yaml").read_text())
    assert t["voice"] == "mine:writers/house" and t["review"]["panel"] == ["mine:editor", "skeptic"]
    assert t["destinations"] == ["site"] and "image_maker" not in t
    assert any("'skeptic', which the pack doesn't hold" in n for n in m.notes)
    assert "mine:reviewers/editor" in (folder / "README.md").read_text()
    assert "Creative Commons Attribution 4.0" in (folder / "LICENSE").read_text()
    assert git(ws, "log", "-1", "--format=%s") == "DocKitchen: pack new mine"
    assert git(ws, "status", "--porcelain") == ""
    # the workspace's own items are untouched
    assert (ws / "personas/reviewers/editor.md").read_text().startswith("web: true")


def test_new_leak_hit_saves_nothing(ws, monkeypatch, capsys):
    (ws / "personas/reviewers/skeptic.md").write_text(f"You doubt. Ask {EMAIL}.\n")
    assert pack_main(["new", "mine", "--from", "reviewers/skeptic", "--maintainer", "test-person"]) == 1
    out = capsys.readouterr().out
    assert f"leak: personas/reviewers/skeptic.md:1: email: {EMAIL}" in out and "not saved" in out
    assert not (ws / "packs").exists()
    (ws / "personas/reviewers/skeptic.md").write_text("You doubt everything Globex says.\n")
    monkeypatch.setenv("DOCKITCHEN_LEAK_WORDS", "globex")
    m = made(ws, "reviewers/skeptic")
    assert not m.saved and m.leaks == ["personas/reviewers/skeptic.md:1: Globex"]
    assert not (ws / "packs").exists()
    (ws / ".leaks-allow").write_text("Globex\n")                    # the workspace's allow file cuts it out
    assert made(ws, "reviewers/skeptic").saved


def test_new_pack_check_problem_saves_nothing(ws):
    t = dict(TEMPLATE, steps=[{"id": "go", "label": "Go", "action": "revise", "body": "brief.md", "run": "x.py"}])
    (ws / "templates/post/template.yaml").write_text(yaml.safe_dump(t, sort_keys=False))
    m = made(ws, "templates/post")
    assert not m.saved and any("steps.go.run: not allowed in a pack template" in p for p in m.problems)
    assert not (ws / "packs").exists()


def test_new_dry_run_force_and_bad_items(ws, capsys):
    m = made(ws, dry_run=True)
    assert m.ok and not m.saved and not (ws / "packs").exists()
    made(ws)
    (ws / "packs/mine/README.md").write_text("# mine\n\nMy own words.\n")
    with pytest.raises(PackError, match="exists: pass --force"):
        made(ws)
    again = made(ws, "reviewers/editor", force=True)
    assert again.saved and (ws / "packs/mine/README.md").read_text() == "# mine\n\nMy own words.\n"
    assert not (ws / "packs/mine/templates").exists()               # remade: only what was asked for
    for bad in (["voice/house"], ["reviewers/nobody"], ["reviewers/../x"]):
        with pytest.raises(PackError):
            made(ws, *bad, name="other")
    with pytest.raises(PackError, match="reserved"):
        made(ws, name="packs")
    assert pack_main(["new", "x1", "--from", "reviewers/nobody"]) == 2
    assert "no such reviewer" in capsys.readouterr().err


# -- pack share -------------------------------------------------------------------------------------------------------

def test_share_pushes_tags_records_and_fetches_back(ws, tmp_path, capsys):
    made(ws)
    remote = bare(tmp_path)
    assert pack_main(["share", "mine", "--repo", str(remote)]) == 0
    assert "shared mine v1.0.0" in capsys.readouterr().out
    assert git(remote, "tag") == "v1.0.0"
    assert git(remote, "log", "-1", "--format=%s", "main") == "Share mine v1.0.0"
    pushed = git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert sorted(pushed) == made_files(ws) and ".share.yaml" not in pushed
    rec = share.record(ws / "packs/mine")
    assert rec["repo"] == str(remote) and rec["tag"] == "v1.0.0" and rec["branch"] == "main"
    assert rec["commit"] == git(remote, "rev-parse", "v1.0.0^{commit}")
    assert git(ws, "log", "-1", "--format=%s") == "DocKitchen: pack share mine v1.0.0"
    # what was shared passes P10's safe fetch, as `pack add` will run it
    got = fetch.fetch(str(remote), "v1.0.0", "mine")
    assert (got.root / "templates/post/template.yaml").is_file()

    with pytest.raises(PackError, match="nothing changed since the last share"):
        share.share("mine", root=ws)
    (ws / "personas/reviewers/editor.md").write_text("You edit harder.\n")
    made(ws, force=True)
    out = share.share("mine", root=ws)                              # the repo is remembered
    assert out.tag == "v1.1.0" and out.changed and git(remote, "tag").split() == ["v1.0.0", "v1.1.0"]
    with pytest.raises(PackError, match="already has the tag v1.1.0"):
        share.share("mine", tag="v1.1.0", root=ws)
    same = share.share("mine", tag="v2.0.0", root=ws)               # an explicit tag on the same files is allowed
    assert not same.changed and same.commit == out.commit


def made_files(ws: Path) -> list[str]:
    folder = ws / "packs/mine"
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                  if p.is_file() and not check.ignored(p.relative_to(folder).as_posix()))


def test_share_refuses_a_repo_with_other_files(ws, tmp_path):
    made(ws)
    other = tmp_path / "other"
    write(other, {"app.py": "print(1)\n"})
    git(other, "init", "-q", "-b", "main")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "x")
    remote = tmp_path / "other.git"
    git(tmp_path, "clone", "-q", "--bare", str(other), str(remote))
    before = git(remote, "show-ref")
    with pytest.raises(PackError, match="holds files and no dockitchen.pack.yaml"):
        share.share("mine", repo=str(remote), root=ws)
    with pytest.raises(PackError, match="holds files and no dockitchen.pack.yaml"):
        share.share("mine", repo=str(remote), branch="packs", root=ws)
    assert git(remote, "show-ref") == before
    assert not (ws / "packs/mine/.share.yaml").exists()


def test_share_checks_again_before_pushing(ws, tmp_path, capsys):
    made(ws)
    remote = bare(tmp_path)
    (ws / "packs/mine/personas/reviewers/editor.md").write_text(f"Edit. {KEY}\n")
    (ws / "packs/mine/run.sh").write_text("echo\n")
    assert pack_main(["share", "mine", "--repo", str(remote)]) == 1
    out = capsys.readouterr().out
    assert "problem: leaks: personas/reviewers/editor.md:1: key: sk-a1B…" in out and KEY not in out
    assert "problem: run.sh: not allowed" in out and "nothing was pushed" in out
    assert subprocess.run(["git", "show-ref"], cwd=remote, capture_output=True).stdout == b""     # nothing pushed


def test_share_needs_a_repo_and_refuses_bad_urls(ws, capsys):
    made(ws)
    with pytest.raises(PackError, match="give --repo"):
        share.share("mine", root=ws)
    for bad, why in (("http://git.example.com/a/b", "https:// or SSH"), ("git://git.example.com/a/b", "https:// or SSH"),
                     ("https://me:tok@git.example.com/a/b", "credential helper"), ("--upload-pack=x", "dash")):
        assert why in share.repo_problem(bad)
    assert share.repo_problem("git@github.com:you/p.git") is None
    assert share.https_url("git@github.com:you/p.git") == "https://github.com/you/p"
    assert share.https_url("ssh://git@git.example.com:22/you/p.git") == "https://git.example.com/you/p"
    assert share.https_url("https://github.com/you/p.git") == "https://github.com/you/p"
    with pytest.raises(PackError, match="no pack 'nope' made"):
        share.share("nope", repo="git@github.com:you/p.git", root=ws)
    assert share.next_tag([]) == "v1.0.0"
    assert share.next_tag(["v1.0.0", "v1.4.2", "junk"]) == "v1.5.0"
    assert share.next_tag([], "2.1.0") == "v2.1.0"


# -- the index entry and its pull request -----------------------------------------------------------------------------

def test_list_writes_the_entry_and_asks_before_a_pr(ws, tmp_path, capsys):
    made(ws)
    remote = bare(tmp_path)
    assert pack_main(["share", "mine", "--repo", str(remote), "--list", "--contact", "https://example.com/me"]) == 0
    out = capsys.readouterr().out
    entry = yaml.safe_load((ws / "packs/mine/.index-entry.yaml").read_text())
    assert entry == {"kind": "pack", "name": "mine", "repo": str(remote), "licence": "CC-BY-4.0",
                     "summary": "A voice, a reviewer and a template for DocKitchen.", "maintainer": "test-person",
                     "contact": "https://example.com/me"}
    assert "index entry (entries/mine.yaml)" in out and "--list --pr" in out    # no terminal: no PR, only how
    e = share.index_entry(manifest.read(ws / "packs/mine"), "git@github.com:test-person/dockitchen-mine.git")
    assert e["repo"] == "https://github.com/test-person/dockitchen-mine"
    assert e["contact"] == "https://github.com/test-person/dockitchen-mine/issues"
    # --pr with a repo that has no https address is refused before anything is pushed
    assert pack_main(["share", "mine", "--repo", str(bare(tmp_path, "r2")), "--list", "--pr"]) == 2
    assert "https address" in capsys.readouterr().err
    assert pack_main(["share", "mine", "--pr"]) == 2


def test_list_needs_a_contact_when_the_repo_has_no_https_address(ws, tmp_path, capsys):
    """P12's entry schema requires `contact`: with no https issues page to default to, --list needs --contact (asked
    on a terminal), checked before anything is pushed."""
    made(ws)
    remote = bare(tmp_path)
    assert pack_main(["share", "mine", "--repo", str(remote), "--list"]) == 2
    assert "needs a contact" in capsys.readouterr().err
    assert git(remote, "for-each-ref") == ""                                   # nothing was pushed
    assert pack_main(["share", "mine", "--repo", str(remote), "--list", "--contact", "me"]) == 2
    assert "email address or an https URL" in capsys.readouterr().err
    assert git(remote, "for-each-ref") == ""
    assert pack_main(["share", "mine", "--repo", str(remote), "--list", "--contact", "me@example.com"]) == 0
    entry = yaml.safe_load((ws / "packs/mine/.index-entry.yaml").read_text())
    assert entry["contact"] == "me@example.com"
    from dockitchen.packs import index
    assert index.entry_problems({**entry, "repo": remote.as_uri()}, "entries/mine.yaml") == []
    with pytest.raises(PackError, match="needs a contact"):
        share.index_entry(manifest.read(ws / "packs/mine"), str(remote))


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    """A `gh` first on PATH that maps the index and the fork to local bare repos and records every call."""
    upstream_work = tmp_path / "index-work"
    write(upstream_work, {"README.md": "# index\n", "entries/seo.yaml": "kind: pack\nname: seo\n"})
    git(upstream_work, "init", "-q", "-b", "main")
    git(upstream_work, "add", "-A")
    git(upstream_work, "commit", "-qm", "index")
    upstream = tmp_path / "index.git"
    fork = tmp_path / "fork.git"
    git(tmp_path, "clone", "-q", "--bare", str(upstream_work), str(upstream))
    git(tmp_path, "clone", "-q", "--bare", str(upstream_work), str(fork))
    log = tmp_path / "gh.jsonl"
    bindir = tmp_path / "ghbin"
    bindir.mkdir()
    script = (
        "import json, sys\n"
        "a = sys.argv[1:]\n"
        "body = open(a[a.index('--body-file') + 1]).read() if '--body-file' in a else None\n"
        f"open({str(log)!r}, 'a').write(json.dumps({{'argv': a, 'body': body}}) + '\\n')\n"
        "if a[:2] == ['api', 'user']: print('test-person')\n"
        "elif a[:2] == ['repo', 'view'] and a[2] == 'DataKitchen/dockitchen-index': print(" + repr(str(upstream)) + ")\n"
        "elif a[:2] == ['repo', 'view']: print(" + repr(str(fork)) + ")\n"
        "elif a[:2] == ['pr', 'create']: print('https://git.example.com/DataKitchen/dockitchen-index/pull/9')\n")
    if sys.platform == "win32":
        (bindir / "gh.py").write_text(script)
        (bindir / "gh.cmd").write_text(f'@"{sys.executable}" "%~dp0gh.py" %*\r\n')
    else:
        (bindir / "gh").write_text(f"#!{sys.executable}\n{script}")
        (bindir / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return types.SimpleNamespace(log=log, upstream=upstream, fork=fork)


def test_open_index_pr_with_a_stub_gh(ws, fake_gh):
    made(ws)
    entry = share.index_entry(manifest.read(ws / "packs/mine"), "https://git.example.com/test-person/dockitchen-mine")
    url = share.open_index_pr(entry, tag="v1.0.0")
    assert url == "https://git.example.com/DataKitchen/dockitchen-index/pull/9"
    calls = [json.loads(ln) for ln in fake_gh.log.read_text().splitlines()]
    assert [c["argv"][:2] for c in calls] == [["api", "user"], ["repo", "fork"], ["repo", "view"], ["repo", "view"],
                                              ["pr", "create"]]
    pr = calls[-1]["argv"]
    assert pr[pr.index("--repo") + 1] == "DataKitchen/dockitchen-index"
    assert pr[pr.index("--head") + 1] == "test-person:pack-mine-v1.0.0" and pr[pr.index("--base") + 1] == "main"
    assert pr[pr.index("--title") + 1] == "Add pack mine"
    assert "https://git.example.com/test-person/dockitchen-mine" in calls[-1]["body"]
    # the branch went to the fork, never to the index itself
    assert git(fake_gh.fork, "show", "pack-mine-v1.0.0:entries/mine.yaml").endswith("contact: "
                                                                                     "https://git.example.com/"
                                                                                     "test-person/dockitchen-mine/issues")
    assert subprocess.run(["git", "rev-parse", "--verify", "pack-mine-v1.0.0"], cwd=fake_gh.upstream,
                          capture_output=True).returncode != 0


def test_open_index_pr_without_gh(ws, monkeypatch):
    monkeypatch.setattr(share.shutil, "which", lambda name: None)
    entry = {"kind": "pack", "name": "mine", "repo": "https://git.example.com/a/b"}
    with pytest.raises(PackError, match="needs gh"):
        share.open_index_pr(entry)
    with pytest.raises(PackError, match="owner/repo"):
        share.open_index_pr(entry, index="not a repo")


# -- the app ----------------------------------------------------------------------------------------------------------

def _req(body=None, cfg=None):
    from dockitchen.app.routes import Request
    return Request(method="POST", path="/api/packs/share", params={}, query={}, body=body,
                   server=types.SimpleNamespace(cfg=cfg) if cfg is not None else None)


def test_app_share_refused_on_a_team_server():
    from dockitchen.app.api import packmake
    from dockitchen.app.routes import ApiError
    team = types.SimpleNamespace(laptop=False, single_user=False)
    with pytest.raises(ApiError) as e:
        packmake.pack_share(_req({"name": "mine"}, team))
    assert e.value.status == 409 and "dockitchen pack share mine" in e.value.message
    assert packmake.can_share(_req(cfg=types.SimpleNamespace(laptop=True, single_user=False)))
    assert packmake.can_share(_req(cfg=types.SimpleNamespace(laptop=False, single_user=True)))
    with pytest.raises(ApiError) as e:
        packmake.pack_new(_req({"name": "Bad Name", "from": ["voices/house"]}))
    assert e.value.status == 400
    with pytest.raises(ApiError) as e:
        packmake.pack_new(_req({"name": "mine", "from": ["../x"]}))
    assert e.value.status == 400
    with pytest.raises(ApiError) as e:
        packmake.pack_share(_req({"name": "mine", "repo": "http://git.example.com/a"},
                                 types.SimpleNamespace(laptop=True, single_user=True)))
    assert e.value.status == 400


def test_app_save_as_pack_and_share(tmp_path, monkeypatch):
    import json_cases as jc
    from dockitchen import workspace
    from dockitchen.app import bridge

    sys.path.insert(0, str(Path(__file__).parent))
    from app.http import get, post, running
    fx = jc.build(tmp_path / "base")
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    workspace._load.cache_clear()
    bridge.set_root(fx.root)
    remote = bare(tmp_path)
    with running(fx.root) as app:
        r = get(app, "/api/packs/made")
        assert r.status == 200, r.text
        got = r.json()
        items = {i["item"] for i in got["items"]}
        assert {"voices/house", "reviewers/editor", "templates/post", "templates/notes"} <= items
        assert got["packs"] == [] and got["can_share"] is True
        body = {"name": "cases-pack", "from": ["reviewers/editor", "templates/post"], "summary": "An editor and a post."}
        r = post(app, "/api/packs/new", body)
        assert r.status == 200, r.text
        dry = r.json()
        assert dry["ok"] and not dry["saved"] and not (fx.root / "packs").exists()
        assert "templates/post/template.yaml" in dry["files"]
        r = post(app, "/api/packs/new", {**body, "save": True})
        assert r.status == 200 and r.json()["saved"] and r.json()["commit"]
        assert manifest.read(fx.root / "packs/cases-pack")["summary"] == "An editor and a post."
        r = post(app, "/api/packs/share", {"name": "cases-pack", "repo": str(remote), "list": True})
        assert r.status == 400 and "needs a contact" in r.text            # a local repo: no issues page to use
        r = post(app, "/api/packs/share", {"name": "cases-pack", "repo": str(remote), "list": True, "contact": "me"})
        assert r.status == 400 and "email address or an https URL" in r.text
        r = post(app, "/api/packs/share", {"name": "cases-pack", "repo": str(remote), "list": True,
                                           "contact": "https://example.com/me"})
        assert r.status == 200, r.text
        s = r.json()
        assert s["tag"] == "v1.0.0" and "kind: pack" in s["entry"] and s["pr"] == ""
        made_list = get(app, "/api/packs/made").json()["packs"]
        assert made_list[0]["name"] == "cases-pack" and made_list[0]["shared"]["tag"] == "v1.0.0"
        r = post(app, "/api/packs/new", {"name": "other-pack", "from": ["reviewers/nobody"], "save": True})
        assert r.status == 400 and "no such" in r.json()["error"]
    assert git(remote, "tag") == "v1.0.0"
