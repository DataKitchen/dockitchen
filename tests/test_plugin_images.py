"""Step plugins may name a workspace venv and max_calls; their image assets land in images/out/ (2026-12-14)."""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dockitchen import workspace
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.runner import plugin_max_calls, run_step
from dockitchen.engine.store import commit_run, new_run
from engine_helpers import SAMPLE, add

pytestmark = pytest.mark.usefixtures("engine_env")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "steps_images"


def _workspace_file() -> Path:
    return Path(os.environ["DOCKITCHEN_WORKSPACE"]) / workspace.FILE


def _configure(tmp_path, **manifest) -> None:
    """Register the maker plugin (its manifest extended with `manifest`) in the workspace's `plugins:` map."""
    d = tmp_path / "maker-plugin"
    d.mkdir(exist_ok=True)
    (d / "maker_step.py").write_text((FIXTURE / "maker_step.py").read_text())
    base = {"name": "maker", "api_version": 1, "kind": "step", "command": ["{python}", "maker_step.py"],
            "files": ["maker_step.py"], "timeout": 60}
    (d / "plugin.yaml").write_text(yaml.safe_dump({**base, **manifest}, sort_keys=False))
    data = yaml.safe_load(_workspace_file().read_text()) or {}
    data.setdefault("plugins", {})["maker"] = str(d / "plugin.yaml")
    _workspace_file().write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()


def _venvs(**venvs) -> None:
    data = yaml.safe_load(_workspace_file().read_text()) or {}
    data["venvs"] = {k: str(v) for k, v in venvs.items()}
    _workspace_file().write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()


@pytest.fixture
def doc(tmp_doc):
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(SAMPLE)
    commit_run(tmp_doc, "s001", run, {})
    return tmp_doc


def _alt_python(tmp_path, cfg: bool = False) -> Path:
    """Another interpreter at alt/: POSIX, a symlink to this one (with a pyvenv.cfg when `cfg`). Windows: a real venv,
    since its python.exe is a launcher that only runs beside the pyvenv.cfg it was made with."""
    alt = tmp_path / "alt"
    if os.name == "nt":
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(alt)], check=True)
        return alt / "Scripts" / "python.exe"
    link = alt / "bin" / "python"
    link.parent.mkdir(parents=True)
    link.symlink_to(sys.executable)
    if cfg:
        (alt / "pyvenv.cfg").write_text(f"home = {Path(os.path.realpath(sys.executable)).parent}\n")
    return link


def _step(doc, mode):
    return add(doc, "s002", after="s001", action="plugin", plugin="maker", extra={"params": {"mode": mode}})


def test_plugin_runs_in_named_venv(doc, tmp_path):
    # A pyvenv.cfg makes alt/ a venv, so Python reports the link as sys.executable on every build: without one, some
    # (Homebrew's on macOS) resolve the symlink and report the base interpreter instead.
    link = _alt_python(tmp_path, cfg=True)
    _configure(tmp_path, venv="alt")
    _venvs(alt=link)
    _step(doc, "exe")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    assert f"INTERPRETER {link}" in (r.run_dir / "document.md").read_text()
    assert f"interpreter {link}" in (r.run_dir / "call.md").read_text()


def test_plugin_missing_venv_stops(doc, tmp_path):
    _configure(tmp_path, venv="nope")
    _venvs(alt=sys.executable)
    _step(doc, "exe")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is not None and r.stop.reason == "python-error"
    assert "venv 'nope' is not set in this workspace (known: alt)" in r.stop.detail


def test_plugin_step_api_importable_in_venv(doc, tmp_path):
    """A fresh venv with no dockitchen installed: the step still imports dockitchen.step_api through PYTHONPATH."""
    venv = tmp_path / "fresh"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    probe = subprocess.run([str(py), "-c", "import dockitchen"], capture_output=True)
    assert probe.returncode != 0, "the venv must not have dockitchen installed"
    _configure(tmp_path, venv="fresh")
    _venvs(fresh=py)
    _step(doc, "exe")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    assert f"INTERPRETER {py}" in (r.run_dir / "document.md").read_text()


def test_plugin_image_asset_lands_in_images_out(doc, tmp_path):
    _configure(tmp_path)
    _step(doc, "image")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    data = (r.run_dir / "img-x.png").read_bytes()
    rel = f"images/out/{doc}-{hashlib.sha256(data).hexdigest()[:10]}.png"
    assert f"![X]({rel})" in (r.run_dir / "document.md").read_text()
    from dockitchen.engine.config import doc_paths
    assert (doc_paths(doc).root / rel).read_bytes() == data


def test_max_calls_default_and_set(tmp_path):
    _configure(tmp_path)
    assert plugin_max_calls("maker") == 1
    _configure(tmp_path, max_calls=2)
    assert plugin_max_calls("maker") == 2
    assert plugin_max_calls("no-such-plugin") == 1


def test_plugin_venv_file_missing_stops(doc, tmp_path):
    _configure(tmp_path, venv="alt")
    _venvs(alt=tmp_path / "gone" / "bin" / "python")
    _step(doc, "exe")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is not None and "venv 'alt' not found (looked for" in r.stop.detail


def test_plugin_pythonpath_holds_only_dockitchen(doc, tmp_path, monkeypatch):
    """The package's parent folder also holds another package: the venv's step cannot import it, but can import
    dockitchen.step_api (a wheel install's parent is the whole site-packages, which would shadow the venv's own)."""
    import shutil
    import dockitchen
    site = tmp_path / "site"
    shutil.copytree(Path(dockitchen.__file__).parent, site / "dockitchen",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (site / "acmepkg").mkdir()
    (site / "acmepkg" / "__init__.py").write_text("")
    monkeypatch.setattr(dockitchen, "__file__", str(site / "dockitchen" / "__init__.py"))   # parent holds acmepkg
    link = _alt_python(tmp_path)
    _configure(tmp_path, venv="alt")
    _venvs(alt=link)
    _step(doc, "acme")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    assert "ACMEPKG hidden dockitchen.step_api" in (r.run_dir / "document.md").read_text()
    assert not (r.run_dir / ".pyshim").exists()        # the per-run shim is gone, so never a saved output


@pytest.mark.trust_gate
def test_plugin_venv_is_trust_checked(doc, tmp_path):
    from dockitchen import trust
    link = tmp_path / "alt" / "bin" / "python"
    link.parent.mkdir(parents=True)
    link.symlink_to(sys.executable)
    cfg = tmp_path / "alt" / "pyvenv.cfg"
    cfg.write_text(f"home = {Path(os.path.realpath(sys.executable)).parent}\n")
    _configure(tmp_path, venv="alt")
    _venvs(alt=link)
    _step(doc, "exe")
    with pytest.raises(trust.TrustRefused) as e:        # first the plugin's own files
        run_step(doc, "s002", FakeBackend([]))
    trust.approve(e.value.items, "pat")
    with pytest.raises(trust.TrustRefused) as e:        # then the interpreter, as for a template plugin
        run_step(doc, "s002", FakeBackend([]))
    assert {i.kind for i in e.value.items} == {"venv"}
    trust.approve(e.value.items, "pat")
    assert run_step(doc, "s002", FakeBackend([])).stop is None
    cfg.write_text(cfg.read_text() + "version = changed\n")                  # a changed venv asks again
    with pytest.raises(trust.TrustRefused) as e:
        run_step(doc, "s002", FakeBackend([]))
    assert {i.kind for i in e.value.items} == {"venv"}


def test_non_image_asset_stays_and_unsaved_image_is_left_alone(doc, tmp_path):
    _configure(tmp_path)
    _step(doc, "assets")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    text = (r.run_dir / "document.md").read_text()
    assert "![Y](elsewhere.png)" in text and "images/out" not in text
    assert (r.run_dir / "notes.txt").is_file()
    from dockitchen.engine.config import doc_paths
    assert not (doc_paths(doc).root / "images" / "out").exists()


def test_max_calls_rejects_bool(tmp_path):
    _configure(tmp_path, max_calls=True)
    assert plugin_max_calls("maker") == 1


def test_linked_image_asset_is_not_copied(doc, tmp_path):
    """An image asset that is a symlink (to a file outside the run folder) stays where it is; the run log says why."""
    _configure(tmp_path)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"\x89PNG secret")
    d = tmp_path / "maker-plugin"
    (d / "maker_step.py").write_text((d / "maker_step.py").read_text().replace(
        'Path(ctx.run_dir, "img-x.png").write_bytes(PNG)',
        f'Path(ctx.run_dir, "img-x.png").symlink_to({str(outside)!r})'))
    _step(doc, "image")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    text = (r.run_dir / "document.md").read_text()
    assert "images/out" not in text
    assert "image asset img-x.png not copied to images/out" in (r.run_dir / "call.md").read_text()
    from dockitchen.engine.config import doc_paths
    assert not (doc_paths(doc).root / "images" / "out").exists()


def _calls_step(doc, n):
    return add(doc, "s002", after="s001", action="plugin", plugin="maker", extra={"params": {"mode": "calls", "calls": n}})


def test_max_calls_is_enforced(doc, tmp_path):
    """The manifest's max_calls is a ceiling, not only the app's estimate: a call past it gets a model error (2026-12-14)."""
    _configure(tmp_path, max_calls=2)
    _calls_step(doc, 3)
    r = run_step(doc, "s002", FakeBackend(["one", "two", "three"]))
    assert r.stop is None, r.stop
    text = (r.run_dir / "document.md").read_text()
    assert "CALL 1: one" in text and "CALL 2: two" in text
    assert "CALL 3 REFUSED: plugin maker may make at most 2 model calls a run (max_calls in its manifest)" in text
    assert r.calls == 2


def test_no_max_calls_means_no_ceiling(doc, tmp_path):
    _configure(tmp_path)
    _calls_step(doc, 3)
    r = run_step(doc, "s002", FakeBackend(["one", "two", "three"]))
    assert r.stop is None, r.stop
    assert "CALL 3: three" in (r.run_dir / "document.md").read_text()


def test_status_names_the_image_maker(tmp_doc, tmp_path, capsys):
    """`status` says which plugin Make image runs, so an agent can find the maker's name (2026-12-14)."""
    import json
    from dockitchen.cli import main
    doc = "acme-maker"
    assert main(["new", doc]) == 0
    capsys.readouterr()
    assert main(["status", doc, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["image_maker"] is None
    _configure(tmp_path, max_calls=2)
    data = yaml.safe_load(_workspace_file().read_text())
    data.setdefault("defaults", {})["image_maker"] = "maker"
    _workspace_file().write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()
    assert main(["status", doc]) == 0
    assert "image maker: maker (up to 2 model calls)" in capsys.readouterr().out
    assert main(["status", doc, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["image_maker"] == "maker"


def test_status_maker_without_max_calls_claims_no_ceiling(tmp_doc, tmp_path, capsys):
    """A maker whose manifest sets no max_calls has no ceiling: status prints its name only."""
    from dockitchen.cli import main
    assert main(["new", "acme-free"]) == 0
    _configure(tmp_path)
    data = yaml.safe_load(_workspace_file().read_text())
    data.setdefault("defaults", {})["image_maker"] = "maker"
    _workspace_file().write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()
    capsys.readouterr()
    assert main(["status", "acme-free"]) == 0
    out = capsys.readouterr().out
    assert "image maker: maker\n" in out and "model call" not in out
