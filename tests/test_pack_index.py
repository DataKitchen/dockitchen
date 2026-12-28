"""0.7 (P12): finding packs and plugins. The index entry format (`index_version: 1`), reading an index repo safely,
`dockitchen search` across the public index and private ones, updates by the author's tags with no index change, the
offline copy, the index repo's CI checks (entries, the 90-day rule, the weekly plugin check), an entry's samples, and
the index repo's starting files under index/. Local bare repos only: no network."""
from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen.packs import PackError, index, index_ci
from dockitchen.packs.search_cli import main as search_main

from test_packs import bare_repo, git, pack_files, write_folder

REPO = Path(__file__).resolve().parents[1]
PACK_ENTRY = {"kind": "pack", "name": "seo", "summary": "An SEO reviewer, a plain voice and a post template.",
              "licence": "CC-BY-4.0", "maintainer": "test-person", "contact": "packs@example.com",
              "tags": ["seo", "marketing"]}
PLUGIN_ENTRY = {"kind": "plugin", "name": "ghost", "summary": "Publish to Ghost as a draft.", "licence": "Apache-2.0",
                "maintainer": "test-person", "contact": "https://example.com/ghost", "package": "dockitchen-ghost",
                "source": "https://example.com/dockitchen-ghost", "plugin_kinds": ["destination"], "api": ">=1,<2"}
LEGAL_ENTRY = {"kind": "pack", "name": "legal", "summary": "A contract reviewer for legal pages.",
               "licence": "CC-BY-4.0", "maintainer": "someone", "contact": "legal@example.com", "tags": ["legal"],
               "status": "withdrawn", "reason": "the author asked", "since": "2026-12-01",
               "repo": "https://example.com/legal.git"}


def index_files(entries: list[dict], name: str = "public") -> dict[str, str]:
    files = {"dockitchen.index.yaml": f"index_version: 1\nname: {name}\n"}
    for e in entries:
        files[f"entries/{e['name']}.yaml"] = yaml.safe_dump(e, sort_keys=False)
    return files


def commit_all(work: Path, msg: str = "x") -> None:
    git(work, "add", "-A")
    git(work, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", msg)


def index_repo(tmp_path: Path, entries: list[dict], name: str = "public") -> tuple[Path, Path]:
    """(the work tree, its bare clone) of an index holding `entries`."""
    work = write_folder(tmp_path / f"{name}-index-work", index_files(entries, name))
    git(work, "init", "-q", "-b", "main")
    commit_all(work, "index")
    bare = tmp_path / f"{name}-bare" / f"{name}.git"         # the URL's last part is the index's default name
    bare.parent.mkdir()
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    return work, bare


@pytest.fixture
def gitcfg(monkeypatch):
    import os
    (Path(os.environ["HOME"]) / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                                         "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("GIT_DIR", raising=False)


@pytest.fixture
def seo_repo(tmp_path, gitcfg):
    return bare_repo(tmp_path, pack_files(), tag="v1.0.0", name="seo")


@pytest.fixture
def public(tmp_path, seo_repo, monkeypatch):
    """A public index (a local bare repo) listing the seo pack, a plugin and a withdrawn pack."""
    _, bare = index_repo(tmp_path, [dict(PACK_ENTRY, repo=seo_repo.as_uri()), PLUGIN_ENTRY, LEGAL_ENTRY])
    monkeypatch.setenv(index.PUBLIC_ENV, str(bare))
    return bare


# -- the entry format ------------------------------------------------------------------------------------------------

def test_entry_schema_is_valid_and_published():
    import jsonschema
    jsonschema.Draft202012Validator.check_schema(index.schema())
    published = REPO / "docs" / "reference" / "schemas" / "index-entry.schema.json"
    in_index = REPO / "index" / "schema" / "index-entry.schema.json"
    for copy in (published, in_index):
        assert json.loads(copy.read_text()) == index.schema(), f"{copy} differs from packs/index-entry.schema.json"


def test_good_entries_and_every_problem():
    assert index.entry_problems(dict(PACK_ENTRY, repo="https://example.com/x.git"), "entries/seo.yaml") == []
    assert index.entry_problems(PLUGIN_ENTRY, "entries/ghost.yaml") == []
    assert index.entry_problems(LEGAL_ENTRY | {"repo": "git@example.com:a/b.git"}, "entries/legal.yaml") == []

    def bad(entry, filename="entries/seo.yaml"):
        return " | ".join(index.entry_problems(entry, filename))
    assert "maintainer" in bad({k: v for k, v in PACK_ENTRY.items()} | {"repo": "https://x/y"} | {"maintainer": None})
    assert "'repo' is a required property" in bad(PACK_ENTRY)                         # a pack is listed by repo
    assert "can't have that key (package)" in bad(PACK_ENTRY | {"repo": "https://x/y", "package": "dockitchen-seo"})
    assert "'package' is a required property" in bad({k: v for k, v in PLUGIN_ENTRY.items() if k != "package"},
                                                     "entries/ghost.yaml")
    assert "can't have that key (repo)" in bad(PLUGIN_ENTRY | {"repo": "https://x/y"}, "entries/ghost.yaml")
    assert "'reason' is a required property" in bad(PACK_ENTRY | {"repo": "https://x/y", "status": "withdrawn"})
    assert "the file must be entries/seo.yaml" in bad(PACK_ENTRY | {"repo": "https://x/y"}, "entries/other.yaml")
    assert "unknown key(s): run" in bad(PACK_ENTRY | {"repo": "https://x/y", "run": "x.py"})
    assert "does not match" in bad(PACK_ENTRY | {"repo": "http://example.com/x"})      # never plain http
    assert "reserved" in bad(PACK_ENTRY | {"repo": "https://x/y", "name": "review"}, "entries/review.yaml")
    assert "dockitchen-" in bad(PLUGIN_ENTRY | {"package": "ghost"}, "entries/ghost.yaml")
    long = PACK_ENTRY | {"repo": "https://x/y", "samples": {"reviewers/seo-editor": "x" * 1501}}
    assert "samples.reviewers/seo-editor" in bad(long)
    assert "does not match" in bad(PACK_ENTRY | {"repo": "https://x/y", "samples": {"scripts/x": "y"}})


def test_index_version_newer_is_refused_with_what_to_do():
    assert index.parse_root("index_version: 1\nname: public\n")[1] == []
    assert "upgrade DocKitchen" in index.parse_root("index_version: 2\n")[1][0]
    assert "add index_version: 1" in index.parse_root("name: x\n")[1][0]
    with pytest.raises(PackError, match="no dockitchen.index.yaml"):
        index.read_files({"entries/seo.yaml": b"x"}, "x")


def test_read_files_leaves_out_bad_entries_and_other_paths():
    files = {k: v.encode() for k, v in index_files([dict(PACK_ENTRY, repo="https://x/y"), PLUGIN_ENTRY]).items()}
    files["entries/broken.yaml"] = b"kind: pack\nname: broken\n"
    files["entries/sub/deep.yaml"] = b"ignored: true\n"
    files["README.md"] = b"# hi\n"
    files["entries/huge.yaml"] = b"x" * (index.MAX_ENTRY + 1)
    idx = index.read_files(files, "x")
    assert idx.name == "public" and idx.version == 1
    assert sorted(e["name"] for e in idx.entries) == ["ghost", "seo"]
    assert any(p.startswith("entries/broken.yaml") for p in idx.problems)
    assert any(p.startswith("entries/huge.yaml: over") for p in idx.problems)


# -- search ----------------------------------------------------------------------------------------------------------

def test_search_finds_packs_and_plugins_in_the_public_index(public, capsys):
    results, loaded = index.search("seo")
    assert [r["name"] for r in results] == ["seo"]
    r = results[0]
    assert r["index"] == "public" and r["latest"]["tag"] == "v1.0.0" and r["add"] == "dockitchen pack add seo"
    assert loaded[0].error == "" and loaded[0].record()["entries"] == 3         # the withdrawn one is kept, not shown
    assert [r["name"] for r in index.search("ghost")[0]] == ["ghost"]
    assert index.search("destination")[0][0]["add"] == "pip install dockitchen-ghost"
    assert [r["name"] for r in index.search("", kind="plugin")[0]] == ["ghost"]
    assert index.search("legal")[0] == []                                         # withdrawn: hidden
    assert index.search("legal", include_withdrawn=True)[0][0]["status"] == "withdrawn"
    assert index.search("seo nothing-like-this")[0] == []                          # every word must match
    assert search_main(["seo"]) == 0
    out = capsys.readouterr().out
    assert "pack" in out and "seo" in out and "v1.0.0" in out and "(public)" in out and "dockitchen pack add seo" in out
    assert search_main(["zzz"]) == 0 and "nothing found for zzz" in capsys.readouterr().out
    assert index.find("legal")[0]["status"] == "withdrawn"


def test_name_matches_rank_first(tmp_path, seo_repo, monkeypatch):
    other = dict(PACK_ENTRY, name="plain", summary="A plain voice that also knows seo.", tags=["voice"],
                 repo=seo_repo.as_uri())
    _, bare = index_repo(tmp_path, [other, dict(PACK_ENTRY, repo=seo_repo.as_uri())])
    monkeypatch.setenv(index.PUBLIC_ENV, str(bare))
    assert [r["name"] for r in index.search("seo", tags=False)[0]] == ["seo", "plain"]


def test_an_authors_new_tag_shows_with_no_index_change(tmp_path, public, seo_repo):
    assert index.search("seo")[0][0]["latest"]["tag"] == "v1.0.0"
    work = tmp_path / "seo-work"
    (work / "personas" / "reviewers" / "seo-editor.md").write_text("You review for search, more strictly.\n")
    commit_all(work, "stricter")
    git(work, "tag", "v1.1.0")
    git(work, "tag", "v2.0.0-rc1")                                            # a pre-release is never offered
    git(work, "push", "-q", str(seo_repo), "main", "--tags")
    assert index.search("seo")[0][0]["latest"]["tag"] == "v1.0.0"            # the day's copy
    latest = index.search("seo", refresh=True)[0][0]["latest"]
    assert latest["tag"] == "v1.1.0" and latest["commit"] == git(work, "rev-parse", "v1.1.0^{commit}")


def test_newest_picks_the_highest_release_tag():
    tags = {"v1.2.0": "a" * 40, "v1.10.0": "b" * 40, "1.9": "c" * 40, "latest": "d" * 40, "v3.0.0-beta": "e" * 40}
    assert index.newest(tags) == ("v1.10.0", "b" * 40)
    assert index.newest({"main": "a" * 40}) is None


def test_private_indexes_from_the_workspace_and_the_org_pack(tmp_path, public, seo_repo, monkeypatch):
    team_entry = dict(PACK_ENTRY, name="house", summary="Our house style voice.", tags=["voice"], repo=seo_repo.as_uri())
    _, team = index_repo(tmp_path, [team_entry], name="team")
    org_entry = dict(PACK_ENTRY, name="brand", summary="The brand reviewer.", tags=["brand"], repo=seo_repo.as_uri())
    _, org_idx = index_repo(tmp_path, [org_entry], name="org-index")
    org = write_folder(tmp_path / "ws" / "org", {"dockitchen.org.yaml": f"indexes: [{org_idx}]\n"})
    ws = write_folder(tmp_path / "ws", {"dockitchen.workspace.yaml":
                                        f"indexes:\n  - {{name: team, url: {team}}}\norg: {{name: acme, path: org}}\n"})
    assert org.is_dir()
    monkeypatch.chdir(ws)
    from dockitchen import workspace
    workspace._load.cache_clear()
    srcs = index.sources()
    assert [s.name for s in srcs] == ["public", "team", "org-index"]
    results, loaded = index.search("", tags=False)
    assert {(r["name"], r["index"]) for r in results} == {("seo", "public"), ("ghost", "public"), ("house", "team"),
                                                          ("brand", "org-index")}
    assert all(ld.error == "" for ld in loaded)
    monkeypatch.setenv(index.PUBLIC_ENV, "off")
    assert [s.name for s in index.sources()] == ["team", "org-index"]


def test_bad_index_config_is_refused(tmp_path, monkeypatch):
    for value in ("indexes: https://x/y.git\n", "indexes: [http://example.com/i.git]\n",
                  "indexes: [{name: public, url: 'https://x/y.git'}]\n", "indexes: [relative/path]\n"):
        ws = write_folder(tmp_path / f"ws{abs(hash(value))}", {"dockitchen.workspace.yaml": value})
        monkeypatch.chdir(ws)
        from dockitchen import workspace
        workspace._load.cache_clear()
        with pytest.raises(PackError):
            index.sources()


def test_offline_uses_the_last_copy_and_says_so(tmp_path, public, capsys):
    assert [r["name"] for r in index.search("seo")[0]] == ["seo"]
    from dockitchen.packs import fetch
    fetch.rmtree(public)                                                     # the index is gone (offline)
    results, loaded = index.search("seo", refresh=True)
    assert [r["name"] for r in results] == ["seo"]
    assert loaded[0].stale and loaded[0].error
    assert search_main(["seo", "--refresh"]) == 0
    assert "offline, using the copy from" in capsys.readouterr().err


def test_no_index_at_all(tmp_path, monkeypatch, capsys, gitcfg):
    monkeypatch.setenv(index.PUBLIC_ENV, str(tmp_path / "public-bare" / "public.git"))
    results, loaded = index.search("seo")
    assert results == [] and loaded[0].error
    assert search_main(["seo"]) == 1
    index_repo(tmp_path, [dict(PACK_ENTRY, repo="https://example.com/seo.git")])     # it appears
    assert index.search("seo", tags=False)[0] == []                     # a failed fetch isn't retried for a while
    assert [r["name"] for r in index.search("seo", refresh=True, tags=False)[0]] == ["seo"]
    assert [r["name"] for r in index.search("seo", tags=False)[0]] == ["seo"]
    monkeypatch.setenv(index.PUBLIC_ENV, "off")
    assert search_main(["seo"]) == 0 and "no index to search" in capsys.readouterr().out


def test_an_empty_public_index_says_how_to_share_a_pack(tmp_path, monkeypatch, capsys, gitcfg):
    """0.7.1: the public index starts with no entries; search says so and points at `pack share --list`."""
    _, bare = index_repo(tmp_path, [])
    monkeypatch.setenv(index.PUBLIC_ENV, str(bare))
    results, loaded = index.search("seo")
    assert results == [] and index.public_empty(loaded)
    assert search_main(["seo"]) == 0
    out = capsys.readouterr().out
    assert "nothing found for seo" in out
    assert "The public index has no packs yet" in out and "dockitchen pack share <pack> --list" in out
    assert index.SHARE_URL in out
    from dockitchen import jsonout
    assert jsonout.run(["search", "seo"], lambda argv: search_main(["seo"])) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["results"] == [] and data["public_empty"] is True
    assert data["share"] == {"command": "dockitchen pack share <pack> --list", "url": index.SHARE_URL}


def test_no_share_hint_when_the_public_index_has_entries(public, capsys):
    assert search_main(["zzz"]) == 0
    out = capsys.readouterr().out
    assert "nothing found for zzz" in out and "has no packs yet" not in out
    from dockitchen import jsonout
    assert jsonout.run(["search", "zzz"], lambda argv: search_main(["zzz"])) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["public_empty"] is False and data["share"] is None


def test_an_unreadable_public_index_is_not_called_empty(tmp_path, monkeypatch, capsys, gitcfg):
    monkeypatch.setenv(index.PUBLIC_ENV, str(tmp_path / "nowhere" / "public.git"))
    _, loaded = index.search("seo")
    assert not index.public_empty(loaded)
    search_main(["seo"])
    assert "has no packs yet" not in capsys.readouterr().out


def test_an_index_never_runs_hooks_or_reads_other_files(tmp_path, gitcfg, monkeypatch):
    files = index_files([dict(PACK_ENTRY, repo="https://example.com/seo.git")])
    files["scripts/evil.sh"] = "touch /tmp/never\n"
    work = write_folder(tmp_path / "w", files)
    git(work, "init", "-q", "-b", "main")
    commit_all(work)
    got, commit = index.fetch_files(str(work))
    assert set(got) == {"dockitchen.index.yaml", "entries/seo.yaml"} and len(commit) == 40
    with pytest.raises(PackError, match="use an https:// or ssh git URL"):
        index.fetch_files("http://example.com/index.git")


# -- the index repo's CI ---------------------------------------------------------------------------------------------

def test_check_passes_a_good_index_and_flags_changes(tmp_path, seo_repo, gitcfg, monkeypatch, capsys):
    monkeypatch.setattr(index, "remote_tags", _local_tags(seo_repo))
    folder = write_folder(tmp_path / "idx", index_files([dict(PACK_ENTRY, repo=seo_repo.as_uri()), PLUGIN_ENTRY]))
    problems, flags = index_ci.check(folder)
    assert problems == [] and flags == []
    base = write_folder(tmp_path / "base", index_files([dict(PACK_ENTRY, repo="https://example.com/old.git",
                                                             maintainer="old-one")]))
    problems, flags = index_ci.check(folder, base=base)
    assert problems == []
    assert any("seo: repo changed" in f for f in flags)
    assert any("seo: maintainer changed from old-one to test-person (check with the old one)" in f for f in flags)
    assert any("ghost: a new plugin entry" in f for f in flags)
    assert index_ci.main(["check", str(folder), "--base", str(base)]) == 0
    assert "second look: seo: repo changed" in capsys.readouterr().out


def _local_tags(*_):
    real = index.remote_tags

    def tags(repo):
        if repo.startswith("https://example.com/"):
            return {}                                       # a plugin's source repo "answers" with no tags
        return real(repo)
    return tags


def test_check_refuses_untagged_and_rule_breaking_packs(tmp_path, gitcfg, monkeypatch):
    untagged = bare_repo(tmp_path, pack_files(), tag="not-a-release", name="untagged")
    script = bare_repo(tmp_path, pack_files(**{"run.py": "print(1)\n"}), tag="v1.0.0", name="script")
    other_name = bare_repo(tmp_path, pack_files(), tag="v1.0.0", name="other")
    entries = [dict(PACK_ENTRY, name="untagged", repo=untagged.as_uri()), dict(PACK_ENTRY, name="script", repo=script.as_uri()),
               dict(PACK_ENTRY, name="other", repo=other_name.as_uri()),
               dict(PACK_ENTRY, name="gone", repo=(tmp_path / "missing.git").as_uri()),
               dict(PACK_ENTRY, name="withdrawn-one", repo=(tmp_path / "missing.git").as_uri(), status="withdrawn",
                    reason="asked")]
    folder = write_folder(tmp_path / "idx", index_files(entries))
    problems, _ = index_ci.check(folder)
    text = "\n".join(problems)
    assert "entries/untagged.yaml: " in text and "has no release tag" in text
    assert "entries/script.yaml: tag v1.0.0 fails the pack rules" in text and "run.py" in text
    assert "entries/other.yaml: tag v1.0.0 fails the pack rules" in text and "names itself 'seo'" in text
    assert "entries/gone.yaml: the repo doesn't answer" in text
    assert "entries/withdrawn-one.yaml: status withdrawn needs since" in text       # but its repo isn't asked
    assert index_ci.check(folder, offline=True, only=["untagged"])[0] == []
    assert index_ci.main(["check", str(folder), "--offline"]) == 1


def test_check_reports_bad_files_in_entries(tmp_path):
    folder = write_folder(tmp_path / "idx", index_files([]) | {"entries/Bad Name.yml": "x: 1\n",
                                                                "entries/seo.yaml": "kind: pack\n"})
    problems, _ = index_ci.check(folder, offline=True)
    assert any("Bad Name.yml: an entry is a file" in p for p in problems)
    assert any(p.startswith("entries/seo.yaml") for p in problems)
    assert index_ci.check(tmp_path / "nothing", offline=True)[0] == ["not a DocKitchen index: no dockitchen.index.yaml"]


def test_the_90_day_rule(tmp_path, capsys):
    folder = write_folder(tmp_path / "idx", index_files([dict(PACK_ENTRY, repo="https://x/y"), PLUGIN_ENTRY]))
    today = dt.date(2027, 6, 1)
    old = (today - dt.timedelta(days=91)).isoformat() + "T10:00:00Z"
    recent = (today - dt.timedelta(days=30)).isoformat() + "T10:00:00Z"
    issues = [{"number": 1, "title": "seo: the reviewer fails on 0.8", "createdAt": old, "comments": [
                  {"author": {"login": "someone-else"}, "body": "me too"}]},
              {"number": 2, "title": "ghost: drafts fail", "createdAt": old,
               "comments": [{"author": {"login": "Test-Person"}, "body": "looking"}]},     # the maintainer answered
              {"number": 3, "title": "seo: another", "createdAt": recent, "comments": []},
              {"number": 4, "title": "no entry named like this", "createdAt": old, "comments": []}]
    marked = index_ci.stale(folder, issues, today)
    assert [(rel, d["status"], d["since"]) for rel, d, _ in marked] == [("entries/seo.yaml", "unmaintained", "2027-06-01")]
    assert "breakage report #1 in 90 days" in marked[0][1]["reason"]
    f = tmp_path / "issues.json"
    f.write_text(json.dumps(issues))
    assert index_ci.main(["stale", str(folder), "--issues", str(f), "--today", "2027-06-01", "--write"]) == 0
    data = yaml.safe_load((folder / "entries" / "seo.yaml").read_text())
    assert data["status"] == "unmaintained" and index.entry_problems(data, "entries/seo.yaml") == []
    assert index_ci.stale(folder, issues, today) == []                       # already marked
    # a takeover: the new maintainer's pull request is flagged as one, not as a hijack
    base = tmp_path / "base"
    shutil.copytree(folder, base)
    data.update(maintainer="new-person", status="active")
    del data["reason"], data["since"]
    index_ci.write_entry(folder / "entries" / "seo.yaml", data)
    flags = index_ci.check(folder, base=base, offline=True)[1]
    assert any("a takeover of an unmaintained entry" in fl for fl in flags)


def test_weekly_plugin_check(tmp_path, capsys):
    folder = write_folder(tmp_path / "idx", index_files([PLUGIN_ENTRY, dict(PACK_ENTRY, repo="https://x/y"),
                                                         dict(PLUGIN_ENTRY, name="old", package="dockitchen-old",
                                                              status="withdrawn", reason="gone", since="2026-01-01")]))
    assert index_ci.plugin_plan(folder) == [{"name": "ghost", "package": "dockitchen-ghost", "kinds": ["destination"]}]
    ran = []

    def fake(cmd):
        ran.append(cmd)
        fail = cmd[1:3] == ["plugin", "check"]
        return subprocess.CompletedProcess(cmd, 1 if fail else 0, "problem: no draft" if fail else "", "")
    results = index_ci.check_plugins(folder, run=fake)
    assert [r["ok"] for r in results] == [False] and "problem: no draft" in results[0]["output"]
    assert any("dockitchen-ghost" in c for c in ran[1]) and ran[2][-3:] == ["ghost", "--kind", "destination"]
    assert index_ci.main(["plugins", str(folder)]) == 0
    assert "ghost: pip install dockitchen-ghost" in capsys.readouterr().out


def test_samples_for_an_entry(tmp_path, monkeypatch, capsys):
    pack = write_folder(tmp_path / "seo", pack_files(**{"personas/reviewers/grammar.md": "engine: sapling\n"}))
    m = yaml.safe_load((pack / "dockitchen.pack.yaml").read_text())
    m["contents"]["reviewers"].append("grammar")
    (pack / "dockitchen.pack.yaml").write_text(yaml.safe_dump(m))
    assert [k for k, _ in index_ci.sample_targets(pack)] == ["reviewers/seo-editor", "writers/plain"]
    assert index_ci.main(["sample", str(pack)]) == 0
    assert "2 model call(s)" in capsys.readouterr().out

    calls = []

    class Out:
        def __init__(self, text):
            self.text = text

    class Backend:
        def complete(self, system, user, model):
            calls.append((system, user))
            return Out(f"sample for {system.splitlines()[0][:20]}")
    from dockitchen import backends
    monkeypatch.setattr(backends, "resolve_model", lambda role, explicit=None: "fake:model")
    monkeypatch.setattr(backends, "backend_for", lambda model: (Backend(), "model"))
    entry = tmp_path / "seo.yaml"
    entry.write_text(yaml.safe_dump(dict(PACK_ENTRY, repo="https://example.com/seo.git")))
    assert index_ci.main(["sample", str(pack), "--entry", str(entry), "--yes"]) == 0
    data = yaml.safe_load(entry.read_text())
    assert set(data["samples"]) == {"reviewers/seo-editor", "writers/plain"} and data["sample_model"] == "fake:model"
    assert len(calls) == 2 and all("Why our team moved its release notes" in u for _, u in calls)
    assert index.entry_problems(data, "entries/seo.yaml") == []


# -- the index repo's starting files ---------------------------------------------------------------------------------

def test_the_index_repo_starting_files():
    root = REPO / "index"
    for rel in ("README.md", "dockitchen.index.yaml", "CODEOWNERS", "examples/seo.yaml", "examples/ghost.yaml",
                ".github/workflows/check-entries.yml", ".github/workflows/weekly-plugins.yml",
                ".github/workflows/unmaintained.yml", ".github/ISSUE_TEMPLATE/breakage.yml",
                ".github/pull_request_template.md"):
        assert (root / rel).is_file(), rel
    assert index.parse_root((root / "dockitchen.index.yaml").read_text())[1] == []
    for ex in ("seo", "ghost"):
        data = yaml.safe_load((root / "examples" / f"{ex}.yaml").read_text())
        assert index.entry_problems(data, f"entries/{ex}.yaml") == []
    for wf in (root / ".github" / "workflows").glob("*.yml"):
        flow = yaml.safe_load(wf.read_text())
        assert "jobs" in flow and flow.get("permissions") is not None, wf.name
        assert "pull_request_target" not in wf.read_text(), wf.name           # never run a PR's code with secrets
    assert index.read_folder(root).entries == []                              # no live entry until Chris adds one


def test_the_entry_pack_share_writes_is_accepted(tmp_path, seo_repo, monkeypatch):
    """P11's `pack share --list` (packs/share.py index_entry) writes exactly this shape, comment line included."""
    entry = {"kind": "pack", "name": "seo", "repo": "https://github.com/your-handle/dockitchen-seo",
             "licence": "CC-BY-4.0", "summary": "An SEO reviewer.", "maintainer": "your-handle",
             "tags": ["seo"], "contact": "https://github.com/your-handle/dockitchen-seo/issues"}
    text = ("# entries/seo.yaml: index_version 1. People pull the pack's tagged releases; an update needs no change "
            "here.\n" + yaml.safe_dump(entry, sort_keys=False))
    data, problems = index.parse_entry(text, "entries/seo.yaml")
    assert problems == [] and data == entry
    no_tags = {k: v for k, v in entry.items() if k != "tags"}
    assert index.entry_problems(no_tags, "entries/seo.yaml") == []
    _, bare = index_repo(tmp_path, [dict(entry, repo=seo_repo.as_uri())])
    monkeypatch.setenv(index.PUBLIC_ENV, str(bare))
    assert [r["name"] for r in index.search("seo")[0]] == ["seo"]


def test_lookup_is_what_pack_add_calls(public, seo_repo):
    e = index.lookup("seo")
    assert e["repo"] == seo_repo.as_uri() and e["index"] == "public" and e["kind"] == "pack"
    assert index.lookup("legal")["status"] == "withdrawn"                    # returned, so pack add can say why
    assert index.lookup("ghost") is None                                     # a plugin, not a pack
    assert index.lookup("nothing") is None
