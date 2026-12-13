"""Step-making commands (Step 2.4, Design call 3): every command that changes a document's steps ends, on exit 0 or 1,
with one line `step <id>: <folder>`, the document's current step after the command and its folder, relative to the
workspace root (`<docs>/<doc>/build/<id>`, `<docs>/<doc>/recipe` for seed; absolute when the documents folder is
outside the root). Under `--json` the object carries `doc`, `step` and `path` instead of a link.

engine/cli.main calls `before` and `finish` around the command for every name in STEP_MAKING. A command run inside
another one in the same process (batch runs new, add and run) prints no line of its own: only the outermost does.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable

from dockitchen import jsonout

_DOC: Callable[[argparse.Namespace], list[str]] = lambda a: [a.doc]     # noqa: E731

# engine command -> the documents it changes
STEP_MAKING: dict[str, Callable[[argparse.Namespace], list[str]]] = {
    **{name: _DOC for name in ("new", "add", "run", "replay", "improve", "loop", "branch", "checkout", "drop",
                               "keep-edit", "retarget", "edit-to-revise", "prune", "delete")},
    "again": lambda a: [a.new_doc],
    "batch": lambda a: list(getattr(a, "created", None) or []),      # batch.cmd_batch sets args.created
    "publish": lambda a: [] if a.pending else [a.doc],
}

_depth = 0      # step-making commands running in this process (an in-process chain: batch -> new/add/run)


def step_folder(doc: str, step: str) -> str:
    """The step's folder, `/` separated: relative to the workspace root, absolute when it is outside the root."""
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.graph import SEED
    from dockitchen.workspace import current
    p = doc_paths(doc)
    folder = (p.recipe if step == SEED else p.build / step).resolve()
    ws = current()
    if ws is not None:
        try:
            return folder.relative_to(Path(ws.root).resolve()).as_posix()
        except ValueError:
            pass
    return folder.as_posix()


_warned: set[str] = set()     # claim warnings given in this in-process chain (said once each)


def before(cmd: str, args: argparse.Namespace) -> None:
    """Before a step-making command writes anything: for each document it changes, a claim someone else holds
    (claims.check, the local `.claims/` folder only) is a warning, or with `--respect-claims`
    ($DOCKITCHEN_RESPECT_CLAIMS) BadInput, exit 2. A command run inside another one checks its own documents too
    (batch's are known only then)."""
    global _depth
    from dockitchen import claims
    if _depth == 0:
        _warned.clear()
    for doc in STEP_MAKING[cmd](args):
        msg = claims.check(doc) if doc else None
        if msg is None:
            continue
        if claims.respected():
            from dockitchen.engine.cli import BadInput
            raise BadInput(msg + "; see dockitchen claims")
        if msg not in _warned:
            _warned.add(msg)
            jsonout.warn(msg)
    _depth += 1


def finish(cmd: str, args: argparse.Namespace, code: int) -> None:
    """After a step-making command (always called, also when it raised: then `code` is 2). On exit 0 or 1, for the
    outermost command, when it changed exactly one document that still exists: print its step line last and put
    `doc`, `step`, `path`. `delete` puts `deleted` (batch puts `created` itself). The command's work is done by now:
    a failure here is a warning, never a change of its exit code."""
    global _depth
    _depth -= 1
    if _depth > 0 or code not in (0, 1):
        return
    try:
        _link(cmd, args)
    except Exception as e:  # noqa: BLE001 - e.g. a state file that no longer reads
        jsonout.warn(f"no step line: {type(e).__name__}: {e}")


def _link(cmd: str, args: argparse.Namespace) -> None:
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import get_current
    docs = STEP_MAKING[cmd](args)
    if len(docs) != 1:
        return
    doc = docs[0]
    gone = not doc_paths(doc).state_file.exists()
    if cmd == "delete":
        jsonout.put(doc=doc, deleted=gone)
    if gone:
        return
    step = get_current(doc)
    path = step_folder(doc, step)
    print(f"step {step}: {path}")
    jsonout.put(doc=doc, step=step, path=path)
