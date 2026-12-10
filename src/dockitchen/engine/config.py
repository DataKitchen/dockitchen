import os
from dataclasses import dataclass
from pathlib import Path


def docs_root() -> Path:
    """Folder holding all documents: $WRITER_DOCS, else <repo>/writing."""
    env = os.environ.get("WRITER_DOCS")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "writing"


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
        state_file=root / "writer.yaml",
    )
