"""Python steps: load a step's `run(doc, target, note, ctx)` function by path and give it a Ctx."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Callable

from .config import doc_paths
from .document import Document


def actions_root() -> Path:
    """Where `run: actions/x.py` resolves: the workspace's `actions` folder, else the package's own folder. The import
    stays in here: the plugin host imports this module bare (as engine.pyexec), without the dockitchen package."""
    from dockitchen.workspace import settings
    a = settings().actions
    return a if a is not None else Path(__file__).resolve().parents[1]


PyStep = Callable[[Document, "str | None", str, "Ctx"], Document]


class Ctx:
    """What a Python step can do besides changing the document: log, and save files."""

    def __init__(self, run_dir: Path, params: dict | None = None, doc_root: Path | None = None):
        self.run_dir = Path(run_dir)
        self.logs: list[str] = []
        self.saved: list[str] = []
        self.params: dict = dict(params or {})      # a template step's `params:` (template plugins, Stage 2)
        self.doc_root = Path(doc_root) if doc_root else None   # the document's folder (images/out/ lives here)
        self.assets: list[str] = []

    def add_asset(self, path) -> None:
        """Record a file the step made under the document's folder (an image under images/out/)."""
        p = str(path)
        if p not in self.assets:
            self.assets.append(p)

    def log(self, msg: str) -> None:
        self.logs.append(str(msg))

    def save_file(self, name: str, data: bytes) -> Path:
        if not name or Path(name).name != name or name.startswith("."):
            raise ValueError(f"save_file needs a plain file name, got {name!r}")
        path = self.run_dir / name
        path.write_bytes(data)
        if name not in self.saved:
            self.saved.append(name)
        return path


def resolve_run_path(doc: str, run: str) -> Path:
    """`code/x.py` is under the document's recipe/; `actions/x.py` is under actions_root(); `template:<t>/plugins/x.py` is
    the copy in the document's template snapshot (recipe/template/files/), so a replay runs the code it ran with."""
    if run.startswith("template:"):
        rel = Path(run.split(":", 1)[1])
        if ".." in rel.parts or rel.is_absolute():
            raise ValueError(f"bad template plugin path {run!r}")
        from dockitchen.engine.templates_lib import snapshot_dir
        return snapshot_dir(doc) / "files" / rel
    rel = Path(run)
    if rel.parts and rel.parts[0] == "actions":
        return actions_root() / rel
    return doc_paths(doc).recipe / rel


def install_step_api_alias() -> None:
    """Step code imports `engine.document` (recipe/code/*.py and template snapshots). Make that name the package's own
    module, so Element/Document are the classes the engine uses. In the plugin host `engine` is already the real
    package (this module is `engine.pyexec` there), so this does nothing."""
    import sys
    from . import document
    sys.modules.setdefault("engine", sys.modules[__package__])
    sys.modules.setdefault("engine.document", document)


def load_py_step(path: Path) -> PyStep:
    install_step_api_alias()
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"python step not found: {path}")
    name = f"writer_pystep_{abs(hash(str(path.resolve())))}"
    import sys
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    try:        # Step 2.5 Task 8: run the bytes the trust gate hashed, read once (not the file read again)
        from dockitchen.trust import checked_bytes
    except ImportError:         # the plugin host, without the dockitchen package: its parent checked the file
        checked_bytes = None
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True   # no __pycache__ inside recipes or snapshots
    try:
        if checked_bytes is None:
            spec.loader.exec_module(module)
        else:
            exec(compile(checked_bytes(path), str(path), "exec"), module.__dict__)  # noqa: S102 - approved code
    finally:
        sys.dont_write_bytecode = keep
    fn = getattr(module, "run", None)
    if not callable(fn):
        raise AttributeError(f"{path} has no run(doc, target, note, ctx) function")
    return fn
