"""Task 3: workspace settings (dockitchen.workspace.yaml) replace every path the code computed from its own location."""
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import dockitchen
from dockitchen.workspace import FILE, Settings, WorkspaceError, settings, workspace_root

NO_WS = ("no dockitchen.workspace.yaml in {cwd} or any folder above it; cd into a workspace or set "
         "DOCKITCHEN_WORKSPACE")


def test_finds_root_walking_up(tmp_path):
    (tmp_path / FILE).write_text("")
    start = tmp_path / "a" / "b"
    start.mkdir(parents=True)
    assert workspace_root(start) == tmp_path.resolve()


def test_env_wins(monkeypatch, tmp_path):
    here, there = tmp_path / "here", tmp_path / "there"
    for d in (here, there):
        d.mkdir()
        (d / FILE).write_text("")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(there))
    assert workspace_root(here) == there.resolve()


def test_env_without_file_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(tmp_path))
    with pytest.raises(WorkspaceError, match="DOCKITCHEN_WORKSPACE"):
        workspace_root()


def test_no_workspace_raises(tmp_path):
    with pytest.raises(WorkspaceError) as e:
        workspace_root(tmp_path)
    assert str(e.value) == NO_WS.format(cwd=tmp_path)


def test_no_workspace_message(tmp_path, monkeypatch):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKITCHEN_WORKSPACE", "WRITER_DOCS")}
    r = subprocess.run([sys.executable, "-m", "dockitchen", "status", "x"], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert r.stderr == NO_WS.format(cwd=tmp_path.resolve()) + "\n"
    assert "Traceback" not in r.stdout + r.stderr


def test_no_workspace_message_forwarding(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKITCHEN_WORKSPACE", "WRITER_DOCS")}
    r = subprocess.run([sys.executable, "-m", "dockitchen", "library", "--check"], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert r.stderr == NO_WS.format(cwd=tmp_path.resolve()) + "\n"


def test_relative_and_symlinked_paths(tmp_path):
    real_root = tmp_path / "real" / "ws"
    real_root.mkdir(parents=True)
    (tmp_path / "real" / "site").mkdir()
    (real_root / FILE).write_text("site_repo: ../site\ndocs: writing\n")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real")
    s = settings(workspace_root(link / "ws"))
    assert s.root == real_root.resolve()
    assert s.site_repo == (real_root.parent / "site").resolve()
    assert s.docs == real_root.resolve() / "writing"


def test_venv_python_symlink_is_kept(tmp_path):
    """A venv's bin/python is a symlink to the base interpreter; following it would leave the venv."""
    bin_ = tmp_path / "v" / ".venv" / "bin"
    bin_.mkdir(parents=True)
    (bin_ / "python").symlink_to(sys.executable)
    (tmp_path / FILE).write_text("venvs:\n  py: v/.venv/bin/python\n")
    assert settings(tmp_path).venvs == {"py": tmp_path.resolve() / "v/.venv/bin/python"}


def test_defaults_have_no_vendor_values(tmp_path):
    (tmp_path / FILE).write_text("")
    s = settings(tmp_path)
    root = tmp_path.resolve()
    assert s.root == root
    assert s.docs == root / "docs"
    assert s.state == root / ".dockitchen"
    assert s.actions is None and s.site_repo is None and s.agent_rules is None and s.instructions is None
    assert s.venvs == {}
    assert s.plugin_deps == () and s.plugin_pythonpath == ()


def test_unknown_keys_are_kept(tmp_path):
    (tmp_path / FILE).write_text("docs: d\nlater_key: 3\n")
    assert settings(tmp_path).extra == {"later_key": 3}


def test_instructions_is_a_path_not_an_extra_key(tmp_path):
    """`instructions:` names an HTML fragment the Instructions panel shows as an extra tab (Chris, 2026-12-10)."""
    (tmp_path / FILE).write_text("instructions: docs/panel.html\n")
    s = settings(tmp_path)
    assert s.instructions == tmp_path.resolve() / "docs/panel.html"
    assert s.extra == {}
    assert s.as_json()["instructions"] == str(tmp_path.resolve() / "docs/panel.html")


def test_bad_file_is_a_workspace_error(tmp_path):
    (tmp_path / FILE).write_text("- a list\n")
    with pytest.raises(WorkspaceError, match="mapping"):
        settings(tmp_path)


def test_settings_cached_per_root(tmp_workspace):
    a = tmp_workspace(docs="one")
    assert settings() is settings(a)
    b = tmp_workspace(docs="two")
    assert settings().docs == b.resolve() / "two"
    assert settings(a).docs == a.resolve() / "one"


def test_writer_docs_env_still_wins(monkeypatch, tmp_path):
    from dockitchen.engine.config import docs_root
    monkeypatch.chdir(tmp_path)                          # no workspace anywhere
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path / "docs"))
    assert docs_root() == tmp_path / "docs"


def test_docs_root_from_workspace(tmp_workspace):
    from dockitchen.engine.config import docs_root
    root = tmp_workspace(docs="writing")
    assert docs_root() == root.resolve() / "writing"


def test_config_imports_nothing_from_dockitchen_at_module_level():
    import ast
    import dockitchen.engine.config as config
    tree = ast.parse(Path(config.__file__).read_text())
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert not [n for n in top if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("dockitchen")]
    assert not [n for n in top if isinstance(n, ast.ImportFrom) and n.level]


def test_actions_path(tmp_workspace, tmp_path):
    from dockitchen.engine.pyexec import resolve_run_path
    root = tmp_workspace(actions="w")
    assert resolve_run_path("d", "actions/x.py") == root.resolve() / "w" / "actions" / "x.py"
    tmp_workspace()
    import dockitchen
    assert resolve_run_path("d", "actions/x.py") == Path(dockitchen.__file__).resolve().parent / "actions" / "x.py"


def test_plugin_host_step_api(tmp_workspace, tmp_path):
    """Review Focus 2: step code importing engine.document runs in the plugin host, its Document is the class the
    host parsed with, and plugin_pythonpath reaches the plugin (as dk_brand did through writer/images)."""
    from dockitchen.engine.document import Document
    from dockitchen.engine.pyexec import Ctx
    from dockitchen.engine.runner import _python_in_venv, _Run
    from dockitchen.engine.steps import Step
    libdir = tmp_path / "lib"
    libdir.mkdir()
    (libdir / "stubmod.py").write_text("WORD = 'from-stubmod'\n")
    plugin = tmp_path / "plug.py"
    plugin.write_text(
        "from engine.document import Document, Element\n"
        "import stubmod\n"
        "def run(doc, target, note, ctx):\n"
        "    assert isinstance(doc, Document) and all(isinstance(e, Element) for e in doc.elements)\n"
        "    doc.elements.append(Element(id='', kind='paragraph', level=None, text=stubmod.WORD))\n"
        "    ctx.log('ok')\n"
        "    return doc\n")
    tmp_workspace(venvs={"py": sys.executable}, plugin_pythonpath=[str(libdir)])
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    st = Step(id="s002", after="s001", action="python", run="template:x/plugins/plug.py", extra={"venv": "py"})
    r = _Run(doc="demo", step=st, parent=Document.parse("# Title\n\nBody.\n"), run_dir=run_dir)
    ctx = Ctx(run_dir, doc_root=tmp_path)
    d = _python_in_venv(r, plugin, ctx)
    assert "from-stubmod" in d.render()
    assert ctx.logs == ["ok"]


def test_unknown_venv_names_known_ones(tmp_workspace, tmp_path):
    from dockitchen.engine.document import Document
    from dockitchen.engine.pyexec import Ctx
    from dockitchen.engine.runner import _python_in_venv, _Run, _Stopped
    from dockitchen.engine.steps import Step
    tmp_workspace(venvs={"py": sys.executable})
    st = Step(id="s002", after="s001", action="python", run="x.py", extra={"venv": "nope"})
    r = _Run(doc="demo", step=st, parent=Document.parse("# T\n"), run_dir=tmp_path)
    with pytest.raises(_Stopped, match="known: py"):
        _python_in_venv(r, tmp_path / "x.py", Ctx(tmp_path))


def test_workspace_command_json(tmp_workspace, capsys):
    from dockitchen import cli
    root = tmp_workspace(docs="writing", site_repo="../site", venvs={"py": "v/bin/python"}, plugin_deps=["a/b.py"])
    assert cli.main(["workspace", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    r = root.resolve()
    assert out["root"] == str(r)
    assert out["docs"] == str(r / "writing")
    assert out["state"] == str(r / ".dockitchen")
    assert out["site_repo"] == str(r.parent / "site")
    assert out["actions"] is None
    assert out["venvs"] == {"py": str(r / "v/bin/python")}
    assert out["plugin_deps"] == [str(r / "a/b.py")]
    assert out["plugin_pythonpath"] == []
    assert out["version"] == dockitchen.__version__     # the skill compares it with its own version


def test_workspace_command_text(tmp_workspace, capsys):
    from dockitchen import cli
    root = tmp_workspace(docs="writing")
    assert cli.main(["workspace"]) == 0
    out = capsys.readouterr().out
    assert f"root: {root.resolve()}" in out and f"docs: {root.resolve() / 'writing'}" in out


def test_workspace_listed_in_help():
    out = subprocess.run([sys.executable, "-m", "dockitchen", "--help"], capture_output=True, text=True,
                         check=True).stdout
    assert "  workspace" in out


def test_settings_is_frozen(tmp_path):
    (tmp_path / FILE).write_text("")
    s = settings(tmp_path)
    assert isinstance(s, Settings)
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.docs = tmp_path


def test_a_windows_path_is_a_path_not_a_name(monkeypatch):
    """On Windows `C:\\docs\\ws` (no `/`) is a folder, so a wrong one says which file is missing."""
    from dockitchen import portable, workspace
    monkeypatch.setattr(portable, "WINDOWS", True)
    with pytest.raises(WorkspaceError, match=r"has no dockitchen\.workspace\.yaml"):
        workspace.resolve("C:\\nowhere\\ws")
