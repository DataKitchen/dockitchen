"""Step 2.1, Task 1: the workspace file names its content folders and the dockitchen version it needs."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import dockitchen
from dockitchen.workspace import FILE, KEYS, WorkspaceError, check_requires, requires_status, settings

SRC = Path(dockitchen.__file__).resolve().parent


# -- content folders -------------------------------------------------------------------------------------------------

def test_content_dir_rules(tmp_workspace, monkeypatch, tmp_path):
    from dockitchen.engine.content import content_dir
    root = tmp_workspace()                                   # neither: <workspace root>/<kind>
    for kind in ("templates", "personas", "destinations"):
        assert content_dir(kind) == root.resolve() / kind
    root = tmp_workspace(templates="w/t", personas="w/p", destinations="../d")     # key only
    assert content_dir("templates") == root.resolve() / "w/t"
    assert content_dir("personas") == root.resolve() / "w/p"
    assert content_dir("destinations") == root.resolve().parent / "d"
    monkeypatch.delenv("DOCKITCHEN_WORKSPACE")
    monkeypatch.chdir(tmp_path)                              # env only: no workspace anywhere
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path / "sandbox"))
    assert content_dir("personas") == tmp_path / "sandbox" / "personas"
    with pytest.raises(ValueError, match="unknown content folder"):
        content_dir("docs")


def test_env_beats_key(tmp_workspace, monkeypatch, tmp_path):
    from dockitchen.engine.content import content_dir
    tmp_workspace(templates="w/t", personas="w/p", destinations="w/d")
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path / "sandbox"))
    for kind in ("templates", "personas", "destinations"):
        assert content_dir(kind) == tmp_path / "sandbox" / kind


def test_content_dirs_set(tmp_workspace):
    """With `personas: writing/personas` and the documents elsewhere, personas load from the key's folder."""
    from dockitchen.engine.personas import load_persona
    root = tmp_workspace(docs="docs", personas="writing/personas")
    (root / "writing/personas/reviewers").mkdir(parents=True)
    (root / "writing/personas/reviewers/skeptic.md").write_text("You doubt every claim.\n")
    (root / "docs/personas/reviewers").mkdir(parents=True)          # the old place must not be read
    (root / "docs/personas/reviewers/skeptic.md").write_text("WRONG FOLDER\n")
    p = load_persona("reviewers/skeptic")
    assert "You doubt every claim." in p.text and "WRONG FOLDER" not in p.text


def test_new_keys_parse_and_default(tmp_path):
    (tmp_path / FILE).write_text("")
    s = settings(tmp_path)
    assert s.templates is None and s.personas is None and s.destinations is None
    assert s.requires is None and s.upgrade_hint is None and s.site_repo_url is None
    assert s.defaults == {} and s.audiences == {} and s.legacy_kinds == {}
    assert s.publish_labels == {} and s.reviewer_labels == {} and s.title_words == {}
    assert s.procedures == {} and s.git == {"sync": "manual"}
    other = tmp_path / "o"
    other.mkdir()
    (other / FILE).write_text(
        "requires: dockitchen>=0.0.6\nupgrade_hint: run x\nsite_repo_url: git@h:r.git\n"
        "defaults: {voice: writers/v}\naudiences: {a: {seed: x}}\nlegacy_kinds: {rows: []}\n"
        "publish_labels: {gdoc: Doc}\nreviewer_labels: {r: R}\ntitle_words: {ai: AI, n: 3}\n"
        "procedures: {canvas: p/c.md}\ngit: {sync: auto}\nlater: 1\n")
    s = settings(other)
    assert (s.requires, s.upgrade_hint, s.site_repo_url) == ("dockitchen>=0.0.6", "run x", "git@h:r.git")
    assert s.defaults == {"voice": "writers/v"} and s.audiences == {"a": {"seed": "x"}}
    assert s.legacy_kinds == {"rows": []}
    assert s.publish_labels == {"gdoc": "Doc"} and s.reviewer_labels == {"r": "R"}
    assert s.title_words == {"ai": "AI", "n": "3"}
    assert s.procedures == {"canvas": other.resolve() / "p/c.md"}
    assert s.git == {"sync": "auto"} and s.extra == {"later": 1}
    j = s.as_json()
    assert j["procedures"] == {"canvas": str(other.resolve() / "p/c.md")} and j["git"] == {"sync": "auto"}
    assert set(KEYS) - {"notify", "team_documents", "publish"} <= set(j)
    assert "notify" not in j and s.notify == ()      # the rules are never shown (Step 2.4 Design call 10)
    # Step 2.6 Task 35: team_documents is read through the Settings attribute; `workspace --json` stays byte-identical
    assert "team_documents" not in j and s.team_documents == ()
    # 0.6.5: publish (agents_live) is read through the Settings attribute too (live_gate.agents_live)
    assert "publish" not in j and s.publish == {}


@pytest.mark.parametrize("text,match", [
    ("git: {sync: sometimes}\n", "git.sync"),
    ("title_words: [a]\n", "title_words"),
    ("requires: 6\n", "requires"),
    ("defaults: x\n", "defaults"),
])
def test_bad_new_keys(tmp_path, text, match):
    (tmp_path / FILE).write_text(text)
    with pytest.raises(WorkspaceError, match=match):
        settings(tmp_path)


# -- requires ---------------------------------------------------------------------------------------------------------

def _ws(folder: Path, text: str):
    folder.mkdir()
    (folder / FILE).write_text(text)
    return settings(folder)


def test_requires_status(tmp_path):
    ok = _ws(tmp_path / "a", "requires: dockitchen>=0.0.6\n")
    assert requires_status(ok, "0.0.6") == {"spec": "dockitchen>=0.0.6", "ok": True, "message": ""}
    assert requires_status(ok, "0.1.0")["ok"] and requires_status(ok, "0.0.10")["ok"]
    check_requires(ok, "0.0.6")                                              # no raise

    old = _ws(tmp_path / "b", "requires: dockitchen>=0.0.7\nupgrade_hint: see the README\n")
    st = requires_status(old, "0.0.6")
    assert st["ok"] is False and st["spec"] == "dockitchen>=0.0.7"
    assert st["message"] == "this workspace requires dockitchen>=0.0.7; installed 0.0.6. Upgrade: see the README"
    with pytest.raises(WorkspaceError) as e:
        check_requires(old, "0.0.6")
    assert str(e.value) == st["message"]

    pinned = _ws(tmp_path / "c", "requires: ==0.0.6\n")
    assert requires_status(pinned, "0.0.6")["ok"] and not requires_status(pinned, "0.0.7")["ok"]

    bad = _ws(tmp_path / "d", "requires: dockitchen~=1.0\n")
    st = requires_status(bad, "0.0.6")
    assert st["ok"] is False and "~=1.0" in st["message"] and ">=X.Y.Z" in st["message"]

    assert requires_status(_ws(tmp_path / "e", ""), "0.0.6") == {"spec": None, "ok": True, "message": ""}


def _run(args, cwd):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKITCHEN_WORKSPACE", "WRITER_DOCS")}
    return subprocess.run([sys.executable, "-m", "dockitchen", *args], cwd=cwd, env=env, capture_output=True,
                          text=True)


def test_cli_refuses_old(tmp_path):
    (tmp_path / FILE).write_text("requires: dockitchen>=99.0.0\nupgrade_hint: upgrade it\n")
    want = f"this workspace requires dockitchen>=99.0.0; installed {dockitchen.__version__}. Upgrade: upgrade it\n"
    for args in (["status", "x"], ["library", "--check"]):          # an engine command and a forwarding one
        r = _run(args, tmp_path)
        assert r.returncode == 2, (args, r.stdout, r.stderr)
        assert r.stderr == want and "Traceback" not in r.stdout + r.stderr
    r = _run(["workspace", "--json"], tmp_path)
    assert r.returncode == 0, r.stderr
    req = json.loads(r.stdout)["requires"]
    assert req["ok"] is False and req["spec"] == "dockitchen>=99.0.0" and req["message"] == want.strip()
    r = _run(["--version"], tmp_path)
    assert r.returncode == 0 and r.stdout.strip() == f"dockitchen {dockitchen.__version__}"
    r = _run(["hook", "library"], tmp_path)                       # the hook stays silent (M9, Ruling P1)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_audit_skips_the_requires_check(tmp_path):
    """`dockitchen audit` shows what a workspace would run before trusting it: it never refuses on `requires` (and
    so never fetches a pinned pack to check it)."""
    from dockitchen import cli
    assert "audit" in cli.NO_REQUIRES_CHECK
    (tmp_path / FILE).write_text("requires: dockitchen>=99.0.0\nupgrade_hint: upgrade it\n")
    r = _run(["audit", "--json"], tmp_path)
    assert "requires dockitchen" not in r.stderr and r.returncode != 2, (r.stdout, r.stderr)


def test_cli_runs_when_satisfied(tmp_path):
    (tmp_path / FILE).write_text(f"requires: dockitchen>={dockitchen.__version__}\n")
    r = _run(["workspace", "--json"], tmp_path)
    assert r.returncode == 0 and json.loads(r.stdout)["requires"]["ok"] is True
    r = _run(["status", "nope"], tmp_path)
    assert "requires dockitchen" not in r.stderr


# -- every content-folder read goes through engine.content -------------------------------------------------------------

DIRECT = re.compile(r"""\(\)\s*/\s*["'](personas|templates|destinations)["']""")


def test_no_direct_content_paths():
    """No `<something>() / "personas"` (docs_root(), _docs(), ...) outside engine/content.py: scans the package
    source, not this test file."""
    hits = []
    for f in sorted(SRC.rglob("*.py")):
        if f == SRC / "engine" / "content.py":
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if DIRECT.search(line):
                hits.append(f"{f.relative_to(SRC)}:{n}: {line.strip()}")
    assert not hits, "\n".join(hits)


def test_direct_pattern_catches_the_old_form():
    """The pattern above is not vacuous: it matches each form the 21 old sites used."""
    for line in ('d = docs_root() / "personas" / "reviewers"', "x = _docs() / 'templates'",
                 'return _workspace_docs() / "destinations"'):
        assert DIRECT.search(line), line
    assert not DIRECT.search('d = content_dir("personas") / "reviewers"')
