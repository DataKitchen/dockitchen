import os
import sys
from dataclasses import dataclass
from pathlib import Path


def docs_root() -> Path:
    """Folder holding all documents: $WRITER_DOCS, else the workspace's `docs`. The import stays in here: the plugin
    host imports this module bare (as engine.config), without the dockitchen package."""
    env = os.environ.get("WRITER_DOCS")
    if env:
        return Path(env)
    from dockitchen.workspace import settings
    return settings().docs


STATE = "state.yaml"
OLD_STATE = "writer.yaml"       # the state file's name before 0.0.6; `dockitchen migrate` renames it


_WARNED: set[str] = set()      # warns once per folder per process, on purpose (not on every read)


def _warn_both(root: Path) -> None:
    """Once per folder and process: `writer.yaml` sits beside `state.yaml`, and only `state.yaml` is read."""
    if str(root) not in _WARNED:
        _WARNED.add(str(root))
        print(f"warning: {root.name} has both writer.yaml and state.yaml; state.yaml is used and writer.yaml is "
              f"ignored, so check state.yaml has everything and delete writer.yaml.", file=sys.stderr)


def state_file_for(root: Path) -> Path:
    """A document folder's state file: `state.yaml` when it exists, else `writer.yaml` when that exists (a document
    not migrated yet), else `state.yaml`."""
    root = Path(root)
    new = root / STATE
    if new.exists():
        if (root / OLD_STATE).exists():
            _warn_both(root)
        return new
    old = root / OLD_STATE
    return old if old.exists() else new


def is_doc(path: Path) -> bool:
    """Whether a folder is a document: it holds `state.yaml` or `writer.yaml`."""
    return (Path(path) / STATE).is_file() or (Path(path) / OLD_STATE).is_file()


def write_state(state_file: Path, text: str) -> Path:
    """Write a document's state. It always lands in `state.yaml`: the first write into a document that still has only
    `writer.yaml` moves it (the old file is removed). When both exist, `writer.yaml` stays for `migrate` to report."""
    root = Path(state_file).parent
    new, old = root / STATE, root / OLD_STATE
    first = not new.exists()
    root.mkdir(parents=True, exist_ok=True)
    new.write_text(text)
    if first and old.exists():
        old.unlink()
    return new


@dataclass(frozen=True)
class DocPaths:
    root: Path
    recipe: Path
    seed: Path
    steps_dir: Path
    code_dir: Path
    build: Path
    graph_md: Path
    current_md: Path
    state_file: Path


def doc_paths(name: str) -> DocPaths:
    root = docs_root() / name
    recipe = root / "recipe"
    return DocPaths(
        root=root,
        recipe=recipe,
        seed=recipe / "seed.md",
        steps_dir=recipe / "steps",
        code_dir=recipe / "code",
        build=root / "build",
        graph_md=root / "graph.md",
        current_md=root / "current.md",
        state_file=state_file_for(root),
    )
