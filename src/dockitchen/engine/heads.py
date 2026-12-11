"""The shared version (`main`) and the named versions in `heads.yaml`; each person's own pointer in `.state/<user>.yaml`.

- `<doc>/heads.yaml` is shared (it goes into git): `main`, the step the canvas, the Library card, the word count and
  publishing show, and `heads`, the named versions of a branch (engine/branches.py).
- `<doc>/.state/<user>.yaml` is one person's (never shared): `current`, the step this person has checked out, and
  `current_md_sha`, what DocKitchen last wrote to this person's `current.md` (the hand-edit check).

A person is **on main** when their `current` is absent or equals `main`. `steps.set_current` (a run, an added step, a
loop or a branch ending) moves `main` too while the person is on main, and only the person's `current` otherwise.
`checkout <step>` moves only the person. A pick (`checkout <version>`, the canvas's "Pick this version", a judge's
pick) moves `main` and puts the person back on main.

Until `dockitchen migrate` splits it (`split_heads_and_user_state`), a document keeps `current` and `heads` in its
state file; `read` falls back to them while there is no `heads.yaml`, and the first `write` moves them out of it.
`user` defaults to `identity.user()`. A document is given by its name, or by its folder as a Path.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

import yaml

from dockitchen.engine import ids
from dockitchen.engine.config import doc_paths, state_file_for, write_state

HEADS = "heads.yaml"
STATE_DIR = ".state"
SEED = "seed"
LEGACY = ("current", "heads")     # what heads.yaml takes over from the state file

Doc = Union[str, Path]


def _root(doc: Doc) -> Path:
    return doc if isinstance(doc, Path) else doc_paths(doc).root


def path(doc: Doc) -> Path:
    return _root(doc) / HEADS


def _load(p: Path) -> dict:
    if not p.is_file():
        return {}
    data = yaml.safe_load(p.read_text()) or {}
    return data if isinstance(data, dict) else {}


def _legacy(doc: Doc) -> dict:
    return _load(state_file_for(_root(doc)))


def read(doc: Doc) -> dict:
    """`{main: <step or None>, heads: {<name>: {...}}}`: from heads.yaml, else from the state file (not migrated)."""
    p = path(doc)
    if p.exists():
        data = _load(p)
    else:
        old = _legacy(doc)
        data = {"main": old.get("current"), "heads": old.get("heads")}
    main_ = data.get("main")
    return {"main": str(main_) if main_ else None, "heads": dict(data.get("heads") or {})}


def write(doc: Doc, data: dict) -> Path:
    """Write heads.yaml (`main`, and `heads` when there are any). The first write into a document that still keeps
    `current` and `heads` in its state file moves them out of it (every other key stays)."""
    p = path(doc)
    first = not p.exists()
    out = {}
    if data.get("main"):
        out["main"] = str(data["main"])
    if data.get("heads"):
        out["heads"] = dict(data["heads"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(out, sort_keys=False) if out else "")
    if first:
        sf = state_file_for(_root(doc))
        state = _load(sf)
        if any(k in state for k in LEGACY):
            write_state(sf, _dump({k: v for k, v in state.items() if k not in LEGACY}))
    return p


def _dump(data: dict) -> str:
    return yaml.safe_dump(data, sort_keys=False) if data else ""


def _latest_step(root: Path) -> str:
    from dockitchen.engine.steps import load_step
    d = root / "recipe" / "steps"
    return ids.latest([load_step(f).id for f in d.glob("s*.md")] if d.is_dir() else [], SEED)


def main(doc: Doc) -> str:
    """The shared version: `main`, else the state file's `current` (not migrated), else the latest step, else seed."""
    return read(doc)["main"] or _latest_step(_root(doc))


def main_document(doc: Doc):
    from dockitchen.engine import store
    return store.latest_document(str(doc), main(doc))


def set_main(doc: Doc, step: str) -> None:
    data = read(doc)
    data["main"] = step
    write(doc, data)


def heads(doc: Doc) -> dict:
    return read(doc)["heads"]


def set_heads(doc: Doc, hs: dict) -> None:
    """Replace the named versions; `main` stays as it is."""
    write(doc, {"main": read(doc)["main"], "heads": hs})


# ---- each person's own state ---------------------------------------------------------------------------------

def user_path(doc: Doc, user: Optional[str] = None) -> Path:
    if user is None:
        from dockitchen import identity
        user = identity.user()
    return _root(doc) / STATE_DIR / f"{user}.yaml"


def user_state(doc: Doc, user: Optional[str] = None) -> dict:
    return _load(user_path(doc, user))


def save_user_state(doc: Doc, data: dict, user: Optional[str] = None) -> Path:
    p = user_path(doc, user)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_dump(data))
    return p


def user_current(doc: Doc, user: Optional[str] = None) -> Optional[str]:
    """This person's checked-out step; None when they are on main. A step that is gone (someone pruned it) counts as
    none: they are back on main."""
    cur = user_state(doc, user).get("current")
    if not cur:
        return None
    cur = str(cur)
    if cur != SEED:
        from dockitchen.engine.steps import load_step
        d = _root(doc) / "recipe" / "steps"
        if not any(load_step(f).id == cur for f in d.glob(f"{cur}*.md")):
            return None
    return cur


def on_main(doc: Doc, user: Optional[str] = None) -> bool:
    cur = user_current(doc, user)
    return cur is None or cur == main(doc)


def set_user_current(doc: Doc, step: Optional[str], user: Optional[str] = None) -> None:
    """Move only this person (a checkout). `None`, or `main`'s own step, puts them on main: they follow `main` when
    someone else moves it."""
    st = user_state(doc, user)
    if step is None or str(step) == main(doc):
        if "current" not in st:
            return
        st.pop("current")
    else:
        st["current"] = str(step)
    save_user_state(doc, st, user)


def pick(doc: Doc, step: str, user: Optional[str] = None) -> None:
    """A pick: `main` moves to `step` and this person is on main again."""
    set_main(doc, step)
    set_user_current(doc, None, user)
