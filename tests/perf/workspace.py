"""The perf tests' workspace: the app tests' workspace (`tests/app/workspace.py`, a document in each state, the fake
backend) plus one document with a longer history, `rich`, then `n` documents copied from four of them in turn (`rich`,
`published`, `two-versions`, `waiting-picks`), each with its own title, all committed. Copying the folders is what
makes 200 documents cheap: only `rich` runs through the CLI.

`rich` is what a document looks like after a working session: a draft, a review round with its meta-review, a revise,
a second review round, two named versions and a comment (nine steps)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from app.workspace import DRAFT, Fixture, _answers, _drafted, _js, build_app_ws

SOURCES = ("rich", "published", "two-versions", "waiting-picks")

# A draft long enough to be a real post: ten body paragraphs (p1..p10 once the engine numbers them) and an FAQ.
LONG = ("<text># A title\n\n## Intro\n\n" + "\n\n".join(
    f"Paragraph {i} says something about profiling a table, in about as many words as a real paragraph has, "
    f"so the document reads like a post and not like a fixture." for i in range(1, 11))
    + "\n\n## FAQ\n\nA question.\n</text>")


def _rich(f: Fixture) -> None:
    doc = "rich"
    _drafted(f, doc)
    review = _js(f, "add", doc, "review", "--reviewers", "editor")["step"]
    _answers(f, "<text>1. [high] Cut the intro.\n2. [low] Add a link.</text>")
    _js(f, "run", doc, review, "--no-meta")
    _answers(f, "## Apply\n1. [editor 1] Cut the intro.\n## Rejected\n2. [editor 2] Add a link.\n")
    _js(f, "meta-review", doc, review)
    revise = _js(f, "add", doc, "revise", "--body", "Cut the intro.")["step"]
    _answers(f, LONG)
    _js(f, "run", doc, revise, "--no-review", "--no-steps")
    review2 = _js(f, "add", doc, "review", "--reviewers", "editor")["step"]
    _answers(f, "<text>1. [medium] The FAQ is thin.</text>")
    _js(f, "run", doc, review2, "--no-meta")
    _answers(f, "## Apply\n1. [editor 1] The FAQ is thin.\n## Rejected\n")
    _js(f, "meta-review", doc, review2)
    _answers(f, LONG, LONG)
    _js(f, "branch", doc, revise, "--version", "a: Shorter.", "--version", "b: Longer.", "--then", "none", "--yes")
    _js(f, "comment", "add", doc, "--body", "The second paragraph needs a number.")


def _tracked(root: Path, doc: str) -> list[str]:
    out = subprocess.run(["git", "ls-files", f"docs/{doc}"], cwd=root, check=True, capture_output=True, text=True)
    return [line for line in out.stdout.splitlines() if line]


def build_perf_ws(base: Path, n: int, sources: tuple[str, ...] | None = None) -> Fixture:
    """The workspace under `base` (an empty folder) with `n` copied documents, `doc-0001`.., copied from `sources` in
    turn (default: SOURCES); `rich` and the app workspace's six stay too."""
    sources = sources or SOURCES
    f = build_app_ws(base)
    f.responses.write_text(json.dumps([DRAFT] * 4))
    _rich(f)
    f.responses.write_text("[]")
    env = {**os.environ, **f.env}
    subprocess.run(["git", "add", "-A"], cwd=f.root, check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "rich"], cwd=f.root, check=True, capture_output=True, env=env)
    files = {src: _tracked(f.root, src) for src in sources}
    for i in range(1, n + 1):
        src, name = sources[(i - 1) % len(sources)], f"doc-{i:04d}"
        for rel in files[src]:
            to = f.root / "docs" / name / Path(rel).relative_to(f"docs/{src}")
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f.root / rel, to)
        inputs = f.root / "docs" / name / "recipe" / "inputs.yaml"
        if inputs.is_file():
            inputs.write_text(inputs.read_text(encoding="utf-8").replace(src, f"Post {i}"), encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=f.root, check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", f"{n} documents"], cwd=f.root, check=True, capture_output=True,
                   env=env)
    return f
