"""Task 3: workspace settings (dockitchen.workspace.yaml) replace every path the code computed from its own location."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dockitchen import workspace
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
    assert s.actions is None and s.site_repo is None and s.agent_rules is None
    assert s.venvs == {}
    assert s.plugin_deps == () and s.plugin_pythonpath == ()


def test_unknown_keys_are_kept(tmp_path):
    (tmp_path / FILE).write_text("docs: d\nlater_key: 3\n")
    assert settings(tmp_path).extra == {"later_key": 3}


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


def test_site_repo_unset_is_an_error(tmp_workspace):
    from dockitchen.publishers import answer_draft, blog_draft
    tmp_workspace()
    for mod in (blog_draft, answer_draft):
        with pytest.raises(ValueError, match="set site_repo in dockitchen.workspace.yaml or pass --set site_repo=<path>"):
            mod._default_repo()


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


# -- equivalence with the code in sales-and-marketing/writer (before Task 4 runs it through the package) ------

SAM = Path("/Users/chris.bergh/PycharmProjects/sales-and-marketing")
# Task 4's workspace file, verbatim (the plan, Task 4 "Produces").
TASK4_YAML = """\
# DataKitchen's DocKitchen workspace (Step 2.0 keys; Step 2.1 adds the rest)
docs: writing
state: writer                 # flow_canvases.json, library.json, library/
actions: writer               # `run: actions/x.py` steps (code hashed in recorded runs; do not move)
site_repo: ../datakitchen-website
plugin_deps: [writer/images/dk_brand.py, writer/images/logo.png]
plugin_pythonpath: [writer/images]
venvs:
  context-observability: context-observability/.venv/bin/python
  writer: writer/.venv/bin/python
agent_rules: writer/docs/workspace-rules.md   # file created in Task 9
"""

OLD_SCRIPT = r"""
import json, sys
from pathlib import Path
from engine import config, page, pyexec, runner, sapling, templates_lib
from engine.steps import Step
import flow_canvas, library, meta_review, publish_queue
from hooks import library_hook
from publishers import answer_draft, blog_draft
import engine.plugin_host as ph
S = str
hero = {"params": {"style_spec": {"hero": {"generator": "website"}}}}
print(json.dumps({
    "docs_root": S(config.docs_root()),
    "repo_writing": S(templates_lib._REPO_WRITING),
    "roots": sorted({S(page.REPO), S(runner.REPO), S(sapling.REPO), S(flow_canvas.REPO), S(library.REPO),
                     S(publish_queue.REPO), S(meta_review.ROOT)}),
    "library_docs": S(library.DOCS),
    "library_out": S(library.OUT),
    "canvases_json": S(library.HERE / "flow_canvases.json"),
    "library_json": S(library_hook.HERE / "library.json"),
    "venvs": {k: S(v) for k, v in runner.VENVS.items()},
    "actions": S(pyexec.resolve_run_path("x", "actions/geo.py")),
    "site_repo": sorted({S(blog_draft._default_repo()), S(answer_draft._default_repo())}),
    "pythonpath": [S(ph.WRITER / "images")],
    "env_file": S(sapling.REPO / ".env"),
    "hash_plain": runner.plugin_deps_hash(Step(id="s1", after="s0", action="python", run="template:t/p.py")),
    "hash_hero": runner.plugin_deps_hash(Step(id="s1", after="s0", action="python", run="template:t/p.py",
                                              extra=hero)),
}))
"""


def _old_values() -> dict:
    py = SAM / "writer" / ".venv" / "bin" / "python"
    env = {k: v for k, v in os.environ.items() if k not in ("WRITER_DOCS", "DOCKITCHEN_WORKSPACE", "PYTHONPATH")}
    env["PYTHONPATH"] = str(SAM / "writer")
    # -B: write no __pycache__ into sales-and-marketing
    r = subprocess.run([str(py), "-B", "-c", OLD_SCRIPT], cwd=SAM / "writer", env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.needs_sales_and_marketing
@pytest.mark.skipif(not (SAM / "writer" / ".venv" / "bin" / "python").exists(), reason="needs sales-and-marketing")
@pytest.mark.skipif(not (SAM / "writer" / "engine").is_dir(),
                    reason="sales-and-marketing/writer/engine is gone (Task 8 cutover); the equivalence was proven "
                           "before it, at sales-and-marketing commits f05dad1 and dd7782e")
def test_settings_match_old_writer_paths(tmp_path, monkeypatch):
    """Task 4's yaml, its paths made absolute into sales-and-marketing, in a temp workspace: every path the package
    now reads from settings() equals what the old constants in sales-and-marketing/writer compute."""
    from dockitchen import library
    from dockitchen.engine import runner
    from dockitchen.engine.config import docs_root
    from dockitchen.engine.pyexec import resolve_run_path
    from dockitchen.engine.steps import Step
    from dockitchen.engine.templates_lib import destinations_root, templates_root
    from dockitchen.publishers import answer_draft, blog_draft

    data = yaml.safe_load(TASK4_YAML)
    ab = lambda v: os.path.normpath(SAM / v)  # noqa: E731
    absolute = {k: (ab(v) if isinstance(v, str) else [ab(x) for x in v] if isinstance(v, list)
                    else {n: ab(p) for n, p in v.items()}) for k, v in data.items()}
    (tmp_path / FILE).write_text(yaml.safe_dump(absolute))
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(tmp_path))
    s = settings()
    # the verbatim file, read as if it sat at the sales-and-marketing root, gives the same paths
    verbatim = workspace._from_mapping(SAM.resolve(), data)
    assert {k: v for k, v in vars(verbatim).items() if k != "root"} == {k: v for k, v in vars(s).items() if k != "root"}

    old = _old_values()
    assert str(docs_root()) == old["docs_root"] == str(s.docs) == old["library_docs"] == old["repo_writing"]
    assert str(templates_root()) == str(Path(old["repo_writing"]) / "templates")
    assert str(destinations_root()) == str(Path(old["repo_writing"]) / "destinations")
    assert old["roots"] == [str(SAM.resolve())] == [str(verbatim.root)]
    assert str(library._out()) == old["library_out"]
    assert str(s.state / "flow_canvases.json") == old["canvases_json"]
    assert str(s.state / "library.json") == old["library_json"]
    assert {k: str(v) for k, v in s.venvs.items()} == old["venvs"]
    assert str(resolve_run_path("x", "actions/geo.py")) == old["actions"]
    assert [str(blog_draft._default_repo())] == [str(answer_draft._default_repo())] == old["site_repo"]
    assert [str(p) for p in s.plugin_pythonpath] == old["pythonpath"]
    assert str(verbatim.root / ".env") == old["env_file"]
    hero = {"params": {"style_spec": {"hero": {"generator": "website"}}}}
    assert runner.plugin_deps_hash(Step(id="s1", after="s0", action="python", run="template:t/p.py")) == \
        old["hash_plain"]
    assert runner.plugin_deps_hash(Step(id="s1", after="s0", action="python", run="template:t/p.py", extra=hero)) \
        == old["hash_hero"]


def test_settings_is_frozen(tmp_path):
    (tmp_path / FILE).write_text("")
    s = settings(tmp_path)
    assert isinstance(s, Settings)
    with pytest.raises(Exception):
        s.docs = tmp_path
