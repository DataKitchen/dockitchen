"""Step 2.1, Task 4: named workspaces in the user's config, and `--workspace` as a name or a path."""
import json
import subprocess

import pytest
import yaml

from dockitchen import cli, userconfig, workspace
from dockitchen.workspace import ENV, FILE, WorkspaceError


@pytest.fixture
def ws(tmp_path):
    def make(name):
        root = tmp_path / name
        root.mkdir()
        (root / FILE).write_text("")
        return root
    return make


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_config_path_is_in_tmp(tmp_path):
    assert str(userconfig.path()).startswith(str(tmp_path.parent)), "tests must not see the real ~/.config"


def test_add_list_use_remove(ws, capsys):
    a, b = ws("a"), ws("b")
    assert run(capsys, "workspace", "add", "alpha", str(a))[0] == 0
    assert run(capsys, "workspace", "add", "beta", str(b))[0] == 0
    code, out, _ = run(capsys, "workspace", "list", "--json")
    data = json.loads(out)
    assert code == 0 and data["current"] == "alpha"          # the first one added is current
    assert {w["name"]: w["path"] for w in data["workspaces"]} == {"alpha": str(a.resolve()), "beta": str(b.resolve())}
    assert run(capsys, "workspace", "use", "beta")[0] == 0
    assert yaml.safe_load(userconfig.path().read_text())["current"] == "beta"
    assert "* beta" in run(capsys, "workspace", "list")[1]
    assert run(capsys, "workspace", "remove", "beta")[0] == 0
    cfg = userconfig.load()
    assert list(cfg["workspaces"]) == ["alpha"] and cfg["current"] is None
    code, _, err = run(capsys, "workspace", "use", "beta")
    assert code == 2 and "unknown workspace 'beta'; known: alpha" in err


def test_add_records_origin_and_branch(ws, capsys):
    a = ws("a")
    subprocess.run(["git", "init", "-q", "-b", "main", str(a)], check=True)
    subprocess.run(["git", "-C", str(a), "remote", "add", "origin", "git@example.com:x/y.git"], check=True)
    run(capsys, "workspace", "add", "alpha", str(a))
    entry = userconfig.load()["workspaces"]["alpha"]
    assert entry["remote"] == "git@example.com:x/y.git" and entry["branch"] == "main"


def test_add_requires_file(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    code, _, err = run(capsys, "workspace", "add", "x", str(empty))
    assert code == 2 and FILE in err
    assert not userconfig.path().exists()
    with pytest.raises(WorkspaceError, match=FILE):
        userconfig.add("x", empty)


def test_remove_keeps_files(ws, capsys):
    a = ws("a")
    (a / "keep.txt").write_text("x")
    run(capsys, "workspace", "add", "alpha", str(a))
    assert run(capsys, "workspace", "remove", "alpha")[0] == 0
    assert (a / FILE).is_file() and (a / "keep.txt").read_text() == "x"


def test_resolve_name_or_path(ws, tmp_path, monkeypatch):
    a = ws("a")
    userconfig.add("alpha", a)
    assert workspace.resolve("alpha") == a.resolve()                      # a name
    assert workspace.resolve(str(a)) == a.resolve()                       # a path (has /)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))                     # ~ on Windows
    assert workspace.resolve("~/a") == a.resolve()                        # ~ is a path
    monkeypatch.chdir(tmp_path)
    assert workspace.resolve("a") == a.resolve()                          # an existing folder holding the file
    with pytest.raises(WorkspaceError) as e:
        workspace.resolve("nope")
    assert str(e.value) == "unknown workspace 'nope'; known: alpha (dockitchen workspace list)"
    with pytest.raises(WorkspaceError, match="has no"):
        workspace.resolve("./nope")


def test_unknown_name_exits_2(capsys, monkeypatch):
    code, _, err = run(capsys, "--workspace", "nope", "workspace")
    assert code == 2 and err.strip() == "unknown workspace 'nope'; known: none (dockitchen workspace list)"
    code, out, _ = run(capsys, "--workspace", "nope", "workspace", "--json")     # --json: the error object (2.4)
    assert code == 2 and json.loads(out) == {"error": "unknown workspace 'nope'; known: none (dockitchen workspace "
                                                      "list)", "code": 2}
    monkeypatch.setenv(ENV, "nope")
    code, _, err = run(capsys, "workspace")
    assert code == 2 and "unknown workspace 'nope'" in err
    code, out, _ = run(capsys, "workspace", "--json")
    assert code == 2 and "unknown workspace 'nope'" in json.loads(out)["error"]


def test_flag_beats_env(ws, monkeypatch, capsys):
    a, b = ws("a"), ws("b")
    userconfig.add("alpha", a)
    monkeypatch.setenv(ENV, str(b))
    code, out, _ = run(capsys, "--workspace", "alpha", "workspace", "--json")
    assert code == 0 and json.loads(out)["root"] == str(a.resolve())
    code, out, _ = run(capsys, "workspace", "--workspace=alpha", "--json")      # anywhere in the command line
    assert json.loads(out)["root"] == str(a.resolve())
    import os
    assert os.environ[ENV] == str(b)                                       # the flag does not leak out of main


def test_env_may_be_a_name(ws, monkeypatch, capsys):
    a = ws("a")
    userconfig.add("alpha", a)
    monkeypatch.setenv(ENV, "alpha")
    code, out, _ = run(capsys, "workspace", "--json")
    assert code == 0 and json.loads(out)["root"] == str(a.resolve())


def test_cwd_beats_current(ws, monkeypatch, capsys):
    a, b = ws("a"), ws("b")
    userconfig.add("alpha", a)
    userconfig.add("beta", b)
    userconfig.use("alpha")
    monkeypatch.chdir(b)
    code, out, _ = run(capsys, "workspace", "--json")
    assert json.loads(out)["root"] == str(b.resolve())


def test_current_outside(ws, tmp_path, monkeypatch, capsys):
    a = ws("a")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)
    code, out, _ = run(capsys, "workspace", "--json")                       # nothing named: the Step 2.0 error
    assert code == 2 and f"no {FILE} in" in json.loads(out)["error"]
    userconfig.add("alpha", a)
    code, out, _ = run(capsys, "workspace", "--json")
    assert code == 0 and json.loads(out)["root"] == str(a.resolve())
    (a / FILE).unlink()                                                    # a current that has gone away says so
    code, out, _ = run(capsys, "workspace", "--json")
    assert code == 2 and "workspace 'alpha' points to" in json.loads(out)["error"]


def test_save_is_atomic_and_leaves_no_temp(ws):
    userconfig.add("alpha", ws("a"))
    assert [p.name for p in userconfig.path().parent.iterdir()] == ["config.yaml"]
