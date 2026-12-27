"""Trust for code (Step 2.5, Design call 10): code from a workspace, a template or an org pack runs only after the
person approved it, by its content.

Code that asks first, as `dockitchen audit` lists it: a python step file and what it can import (every .py in the
document's recipe, its template snapshot included, or in the whole `actions` folder, subfolders included), a writer
voice's `check.py` (a draft asks before the model call; a guard step and `dockitchen test` ask too), a step plugin
named by the workspace's or the org pack's `plugins:` map (its manifest, every .py in its folder and below and the
files it names; `dockitchen plugin check` asks too), a destination plugin file (and the publisher files next to it, which it may
import), a template plugin's `venv` interpreter (and the `plugin_pythonpath` folders' .py files), and a `command`
destination's argv as the publish resolves it. Installed packages (entry points) and DocKitchen's own
bundled code are trusted by install and never ask.

An approval is per content: a file's sha256, wherever the file is (a template's snapshot copy in a new document
asks no more than the template did). It is kept in the user's `<config dir>/dockitchen/trust.yaml`:

    approved:
      <sha256>: {path, paths: [the real paths it was approved at], kind, source, approved_at, by}

A changed file (a new sha256) asks again; moving or copying it does not. Two items key on more than bytes: a
`command` destination's sha256 is that of the canonical JSON `{"argv": [...], "destination": <name>}`, and a `venv`'s
is that of the venv's path, its `pyvenv.cfg`, its interpreter's bytes and the site-packages files that run at start
(`.pth`, `sitecustomize.py`, `usercustomize.py`): approving one venv never approves another, and the venv is trusted
as a whole install (a module changed inside it does not ask again). An approval also holds its kind: a file's never
approves a command or a venv with the same sha256.

The code that runs is the bytes the gate hashed: `checked_bytes(path)` reads a file once for the loader and refuses
when it no longer has the sha256 the gate let run.

`require(items)` is the gate the engine calls before it loads or runs such code:
- every item approved (or bundled): return;
- `DOCKITCHEN_TRUST=all` (or the global `--trust-all`): run it, with one warning on stderr per process;
- on a terminal (stdin and stderr are TTYs, `--json` off, `DOCKITCHEN_TRUST` not `refuse`): show what will run and
  ask `Run it? [y/N]`; yes approves and runs, anything else refuses;
- otherwise refuse: write `.dockitchen/trust/pending/<sha256>.json` in the workspace (the app and
  `dockitchen trust list --pending` read it) and raise TrustRefused, which the CLI turns into exit 2 with
  `unapproved code: <kind> <path> (<source>); approve it with dockitchen trust approve <path>, or in the app`.

`DOCKITCHEN_TRUST_FILE=<path>` adds approvals (same format, read only). Nothing here is written under a document's
`recipe/`, `build/` or `steps/`, and nothing reaches a prompt, a snapshot or a step's inputs: trust is a gate in
front of running code, never part of what a run records.

`dockitchen trust list [--pending] | approve <path>... | --pending | --from-audit <file> [--yes] | forget <sha>`.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from dockitchen import jsonout
from dockitchen.workspace import WorkspaceError

ENV = "DOCKITCHEN_TRUST"            # all | refuse | unset
ENV_FILE = "DOCKITCHEN_TRUST_FILE"  # extra approvals, same format as the store
STORE = "trust.yaml"                # under the user config dir: store_path()
PENDING = Path(".dockitchen") / "trust" / "pending"
PREVIEW_LINES = 40
KINDS = ("python-step", "step-plugin", "backend-plugin", "destination-plugin", "command-destination", "venv")
FLAG = "--trust-all"

_warned = False
_checked: dict[str, str] = {}      # real path -> the sha256 the gate let run (checked_bytes runs those bytes only)


@dataclass(frozen=True)
class CodeItem:
    kind: str
    name: str
    path: str           # the real path (a command destination: its destination file, else the document's folder)
    source: str         # workspace | pack:<name> | template:<name> | document:<doc> | entry-point:<dist> | bundled
    sha256: str
    preview: str        # the first 40 lines (a command destination: its argv)

    def line(self) -> str:
        return f"{self.kind} {self.path} ({self.source})"


class TrustRefused(WorkspaceError):
    """Code that is not approved, refused: one line per item. A WorkspaceError, so every command says it in one line
    on stderr and exits 2 (and `--json` makes it the error object), as with no workspace."""

    def __init__(self, items: list[CodeItem]):
        self.items = list(items)
        super().__init__("\n".join(f"unapproved code: {i.line()}; approve it with dockitchen trust approve "
                                   f"{_quote(i.path)}, or in the app" for i in self.items))


def _quote(path: str) -> str:
    """The path as one argument of a command line for this system's shell: POSIX quoting, or on Windows double
    quotes only when it holds a space (single quotes and backslashes are not special there)."""
    if sys.platform == "win32":
        import subprocess
        return subprocess.list2cmdline([path])
    import shlex
    return shlex.quote(path)


# -- items ---------------------------------------------------------------------------------------------------------

def _package_root() -> Path:
    return Path(__file__).resolve().parent


def is_bundled(path) -> bool:
    """Is `path` DocKitchen's own installed code (trusted by install)?"""
    try:
        Path(path).resolve().relative_to(_package_root())
        return True
    except ValueError:
        return False


def _preview(data: bytes) -> str:
    if b"\x00" in data[:8192]:
        return f"(a binary file, {len(data)} bytes)"
    lines = data.decode("utf-8", errors="replace").splitlines()
    more = len(lines) - PREVIEW_LINES
    return "\n".join(lines[:PREVIEW_LINES]) + (f"\n… {more} more lines" if more > 0 else "")


def item_for_file(kind: str, path, source: str, name: str | None = None) -> CodeItem:
    """The item for a file: its real path, the sha256 of its bytes and its first lines. FileNotFoundError when it is
    not there."""
    real = Path(path).resolve()
    data = real.read_bytes()
    return CodeItem(kind, name or real.name, str(real), source, hashlib.sha256(data).hexdigest(), _preview(data))


def command_sha(dest_name: str, argv: list[str], binds: dict | None = None) -> str:
    """The key of a command: `{"argv", "destination"}`, plus `"binds"` (the secret names it is handed and the sha256
    of each workspace or pack file it runs) when it has any, so a destination with neither keeps its old key."""
    body = {"argv": [str(a) for a in argv], "destination": dest_name}
    if binds:
        body["binds"] = binds
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_PATHISH = re.compile(r"[A-Za-z0-9_./\-]+\.[A-Za-z0-9]+")
BINDS: dict[str, dict] = {}        # item sha -> the binds spec it was made from (kept for the pending record)


def _roots(roots_from: list | None) -> list[Path]:
    """The folders a command's files may live in: the workspace and the org pack's layers. With `roots_from` (the audit,
    which must not load settings: that could fetch a pack) only the workspace folder and those."""
    roots: list[Path] = []
    if roots_from is not None:
        from dockitchen import workspace
        try:
            roots.append(Path(workspace.workspace_root()).resolve())
        except Exception:  # noqa: BLE001
            pass
        roots += [Path(r).resolve() for r in roots_from]
        return roots
    root = _root()
    if root is not None:
        roots.append(Path(root).resolve())
    try:
        from dockitchen.engine import content
        roots += [d.parent.resolve() for d in content.content_dirs("destinations")]
    except Exception:  # noqa: BLE001 - no layers here: the workspace root alone
        pass
    return roots


def _listed(name: str, roots: list[Path]) -> str:
    """The real path of one `files:` entry, against the workspace or pack root (an absolute path as it is). ValueError
    when it is missing or its real path (links followed) is outside every root: refused, never dropped."""
    p = Path(os.path.expandvars(name))
    cands = [p] if p.is_absolute() else [r / p for r in roots]
    for c in cands:
        if os.path.lexists(c):
            try:
                real = c.resolve(strict=True)
            except OSError:
                raise ValueError(f"files: {name} does not exist (a link that points nowhere)") from None
            if not real.is_file():
                raise ValueError(f"files: {name} is not a file")
            if not any(_inside(real, r) for r in roots):
                raise ValueError(f"files: {name} is outside the workspace and the org pack ({real}): "
                                 "a command may run only code that is inside them")
            return str(real)
    raise ValueError(f"files: {name} does not exist in the workspace or the org pack")


def binds_spec(argv: list[str], settings: dict | None, roots_from: list | None = None) -> dict:
    """What a command's approval covers besides its argv (Task 37): the `secret` names it is handed, and the real path
    of each file the destination lists under `files:` (its code, which is hashed by content). A command that names a
    `secret` must list `files:`. {} when there is neither. ValueError for a missing or outside file."""
    settings = settings or {}
    sec = settings.get("secret")
    names = sorted([sec] if isinstance(sec, str) else [str(x) for x in sec] if isinstance(sec, list) else [])
    listed = settings.get("files")
    if names and not listed:
        raise ValueError("a command that names a secret must list files: the code it runs "
                         "(everything it imports too: only the listed files are covered by the approval)")
    if listed is not None and (not isinstance(listed, list) or not all(isinstance(f, str) and f for f in listed)):
        raise ValueError("files: must be a list of paths")
    out: dict = {}
    if names:
        out["secret"] = names
    if listed:
        roots = _roots(roots_from)
        out["files"] = sorted({_listed(f, roots) for f in listed})
    return out


def unlisted_argv_files(argv: list[str], settings: dict | None, roots_from: list | None = None) -> list[str]:
    """A helper only, it decides nothing: the workspace or pack files an argv token (or a path inside a `sh -c` string)
    names that `files:` does not list, for a warning."""
    roots = _roots(roots_from)
    try:
        listed = set(binds_spec(argv, settings, roots_from).get("files") or [])
    except ValueError:
        listed = set()
    found: list[str] = []
    for tok in [str(a) for a in argv]:
        for cand in [tok, *_PATHISH.findall(tok)]:
            for c in {cand, cand.lstrip("/")}:
                p = Path(c)
                for f in ([p] if p.is_absolute() else [r / p for r in roots]):
                    try:
                        real = f.resolve()
                    except OSError:
                        continue
                    if real.is_file() and any(_inside(real, r) for r in roots) and str(real) not in listed \
                            and str(real) not in found:
                        found.append(str(real))
    return found


def _binds(spec: dict) -> dict:
    """The spec with each file replaced by the sha256 of its bytes (`missing` when it is gone)."""
    out = dict(spec)
    if spec.get("files"):
        digest = {}
        for f in spec["files"]:
            try:
                digest[f] = hashlib.sha256(Path(f).read_bytes()).hexdigest()
            except OSError:
                digest[f] = "missing"
        out["files"] = digest
    return out


def item_for_command(dest_name: str, argv: list[str], source: str, path: str = "", spec: dict | None = None) -> CodeItem:
    """A `command` destination: sha256 of the canonical JSON `{"argv", "destination"}` (plus `binds`, see command_sha)."""
    import shlex
    binds = _binds(spec) if spec else None
    sha = command_sha(dest_name, argv, binds)
    preview = " ".join(shlex.quote(str(a)) for a in argv)
    if spec:
        BINDS[sha] = spec
        preview += "".join([f"\nsecret: {', '.join(spec['secret'])}" if spec.get("secret") else "",
                            "".join(f"\nfile: {f}" for f in spec.get("files") or [])])
    return CodeItem("command-destination", dest_name, path or f"destination:{dest_name}", source, sha, preview)


def _settings():
    from dockitchen import workspace
    try:
        return workspace.settings()
    except WorkspaceError:
        return None


def _inside(path: Path, folder) -> bool:
    if folder is None:
        return False
    try:
        Path(path).resolve().relative_to(Path(folder).resolve())
        return True
    except ValueError:
        return False


def source_of(path) -> str:
    """Where a workspace file comes from: `pack:<name>` inside the org pack, `document:<doc>` inside a document's
    folder, else `workspace`."""
    s = _settings()
    if s is not None and s.org_root is not None and _inside(path, s.org_root):
        return f"pack:{s.org.name if s.org is not None else Path(s.org_root).name}"
    if s is not None and _inside(path, s.docs):
        from dockitchen.engine.config import is_doc
        rel = Path(path).resolve().relative_to(Path(s.docs).resolve())
        if len(rel.parts) > 1 and is_doc(Path(s.docs) / rel.parts[0]):
            return f"document:{rel.parts[0]}"
    return "workspace"


def _py_files(folder: Path) -> list[Path]:
    return sorted(p for p in Path(folder).rglob("*.py") if p.is_file()) if Path(folder).is_dir() else []


def python_step_items(doc: str, run: str, path) -> list[CodeItem]:
    """A python step's file and the code it can import, as `dockitchen audit` lists them: in a document's recipe
    (its own code or its template snapshot, `template:<t>/...`) every .py in that recipe; in the `actions` folder
    every .py there. Sources: `template:<t>`, `document:<doc>`, or the actions folder's (workspace or pack). Bundled
    code: none."""
    if is_bundled(path) or not Path(path).is_file():     # a missing file: the step says so when it loads it
        return []
    path = Path(path).resolve()
    from dockitchen.engine.config import doc_paths
    recipe = doc_paths(doc).recipe.resolve()
    folder = recipe if _inside(path, recipe) else path.parent
    if run.startswith("template:"):
        parts = Path(run.split(":", 1)[1]).parts
        source = f"template:{parts[0] if parts else '?'}"
    elif Path(run).parts[:1] == ("actions",):
        source = source_of(path)
        from dockitchen.engine.pyexec import actions_root
        folder = Path(actions_root()) / "actions"       # the whole actions folder, as the audit lists it
    else:
        source = f"document:{doc}"
    others = [p for p in _py_files(folder) if p.resolve() != path]
    return [item_for_file("python-step", path, source, name=run),
            *(item_for_file("python-step", p, source) for p in others)]


def voice_check_items(script) -> list[CodeItem]:
    """A writer voice's check.py (it runs on every draft in that voice)."""
    if script is None or is_bundled(script) or not Path(script).is_file():
        return []
    return [item_for_file("python-step", script, source_of(script), name="check.py")]


def _sha_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def venv_item(name: str, python) -> CodeItem:
    """A template plugin's interpreter from the workspace's `venvs:` map (a pack never sets venvs). Its sha256 covers
    the venv's place and what runs at its start: the interpreter path as named (not resolved: two venvs share one
    base binary), the resolved binary's bytes, `pyvenv.cfg`, and every site-packages `.pth`, `sitecustomize.py` and
    `usercustomize.py`. The venv is trusted as a whole install: a module changed inside it does not ask again.
    FileNotFoundError when the interpreter is not there."""
    py = Path(python).expanduser().absolute()
    binary = py.resolve()
    venv = py.parent.parent
    cfg = venv / "pyvenv.cfg"
    pats = [f"{sp}/{f}" for sp in ("lib/python*/site-packages", "Lib/site-packages")
            for f in ("*.pth", "sitecustomize.py", "usercustomize.py")]
    pth = sorted({p for pat in pats for p in venv.glob(pat) if p.is_file()}) if cfg.is_file() else []
    parts = {"path": str(py), "interpreter": _sha_file(binary),
             "pyvenv.cfg": _sha_file(cfg) if cfg.is_file() else "",
             "startup": {p.relative_to(venv).as_posix(): _sha_file(p) for p in pth}}
    sha = hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    lines = [f"interpreter {binary}"]
    if cfg.is_file():
        lines += [f"{cfg}:", *cfg.read_text(encoding="utf-8", errors="replace").splitlines()[:PREVIEW_LINES]]
    lines += [f"runs at start: {p.relative_to(venv).as_posix()}" for p in pth]
    return CodeItem("venv", name, str(py), "workspace", sha, "\n".join(lines))


def venv_items(name: str, python) -> list[CodeItem]:
    """The interpreter and every .py in the workspace's `plugin_pythonpath` folders (on the plugin's PYTHONPATH)."""
    s = _settings()
    extra = [p for folder in (s.plugin_pythonpath if s is not None else ()) for p in _py_files(folder)]
    return [venv_item(name, python), *(item_for_file("python-step", p, source_of(p)) for p in extra
                                       if not is_bundled(p))]


def _pack_name() -> str:
    s = _settings()
    if s is not None and s.org is not None:
        return s.org.name
    return "pack"


def plugin_source(registry_source: str) -> str | None:
    """The trust source of a registry Plugin's `source`; None for entry points and bundled code (trusted)."""
    head = registry_source.split(":", 1)[0]
    if head == "workspace":
        return "workspace"
    if head == "pack":
        return f"pack:{_pack_name()}"
    return None


def step_plugin_items(name: str, registry_source: str, manifest: dict) -> list[CodeItem]:
    """A workspace's or pack's step plugin: its manifest file, each `command` entry that names a file in its folder,
    and each `files:` entry. An entry point or a bundled step: none."""
    source = plugin_source(registry_source)
    path = manifest.get("_path")
    if source is None or not path:
        return []
    folder = Path(path).resolve().parent
    files = [Path(path), *_py_files(folder)]       # every .py in its folder and below, as the audit lists
    for arg in [*(manifest.get("command") or []), *(manifest.get("files") or [])]:
        p = Path(str(arg))
        p = p if p.is_absolute() else folder / p
        if p.is_file() and p.resolve() not in [f.resolve() for f in files]:
            files.append(p)
    return [item_for_file("step-plugin", f, source, name=name) for f in files if not is_bundled(f)]


def destination_file_items(path) -> list[CodeItem]:
    """A destination plugin file and every other .py file in its folder and below (it may import them)."""
    path = Path(path).resolve()
    if is_bundled(path):
        return []
    source = source_of(path)
    files = [path] + [p for p in _py_files(path.parent) if p.resolve() != path]
    return [item_for_file("destination-plugin", f, source) for f in files]


def command_destination_item(argv: list[str], settings: dict) -> CodeItem:
    """The item for a `command` publish: named after the destination file whose settings hold this argv (its
    workspace or pack source); else after the document whose step set it."""
    from dockitchen.engine import templates_lib as tl
    try:
        for name in tl.list_destinations():
            try:
                d = tl.load_destination(name)
            except tl.RetiredDestination:       # a retired file is not this command's destination
                continue
            if (d.get("settings") or {}).get("argv") == list(argv):
                f = tl.find("destinations", f"{name}.yaml").resolve()
                return item_for_command(name, argv, source_of(f), str(f), binds_spec(argv, settings))
    except Exception:  # noqa: BLE001 - a broken destination file: the document's own argv, below
        pass
    root = settings.get("doc_root")
    doc = Path(str(root)).name if root else "?"
    st = _command_step(doc, argv) if root else None
    if st is not None:            # as `dockitchen audit` names it: the publish step's id and its file
        return item_for_command(st.id, argv, f"document:{doc}", str(Path(st.path).resolve()), binds_spec(argv, settings))
    return item_for_command("command", argv, f"document:{doc}", str(Path(str(root)).resolve()) if root else "",
                            binds_spec(argv, settings))


def _command_step(doc: str, argv: list[str], path: str | None = None):
    """The document's `command` publish step whose argv is `argv` (or whose file is `path`); None when none."""
    from dockitchen.engine.steps import list_steps
    try:
        steps = list_steps(doc)
    except Exception:  # noqa: BLE001 - not a document here
        return None
    for st in steps:
        if st.action != "publish" or st.publisher != "command" or not isinstance(st.extra.get("argv"), list):
            continue
        if path is not None:
            if st.path and str(Path(st.path).resolve()) == str(Path(path).resolve()):
                return st
        elif [str(a) for a in st.extra["argv"]] == list(argv):
            return st
    return None


# -- the store ------------------------------------------------------------------------------------------------------

def store_path() -> Path:
    """`$XDG_CONFIG_HOME/dockitchen/trust.yaml`, else `~/.config/dockitchen/trust.yaml` (beside config.yaml). On a server
    (DOCKITCHEN_SERVER, which its workers inherit) never beside DOCKITCHEN_USER_CONFIG: that names the server's models
    file, which the workers are handed in the state folder, and the server's Run it and its workers must read one file."""
    from dockitchen import userconfig
    if os.environ.get("DOCKITCHEN_SERVER"):
        base = os.environ.get("XDG_CONFIG_HOME")
        return (Path(base).expanduser() if base else Path.home() / ".config") / "dockitchen" / STORE
    return userconfig.path().with_name(STORE)


def _read(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    approved = data.get("approved") if isinstance(data, dict) else None
    return {str(k): v for k, v in approved.items() if isinstance(v, dict)} if isinstance(approved, dict) else {}


def _paths(entry: dict) -> list[str]:
    out = [str(p) for p in entry.get("paths") or [] if p]
    if entry.get("path") and str(entry["path"]) not in out:
        out.append(str(entry["path"]))
    return out


def _approvals() -> list[dict]:
    """The store's entries and the trust file's, each `{<sha256>: entry}`."""
    out = [_read(store_path())]
    extra = os.environ.get(ENV_FILE)
    if extra:
        out.append(_read(Path(extra).expanduser()))
    return out


def _family(kind) -> str:
    """What an approval is of: a file's bytes, a command's name and argv, or a venv."""
    return {"command-destination": "command", "venv": "venv"}.get(str(kind or ""), "file")


def approved(item: CodeItem) -> bool:
    """By sha256 and the kind of thing approved: the same bytes are the same approval wherever they are (a venv's and a
    command's sha256 already hold their place and name), but a file's approval never approves a command or a venv
    with the same sha256, nor the other way round."""
    if item.source == "bundled" or item.source.startswith("entry-point:"):
        return True
    want = _family(item.kind)
    return any(item.sha256 in a and _family(a[item.sha256].get("kind")) == want for a in _approvals())


@contextlib.contextmanager
def _store_lock():
    """Held around each read-change-write of trust.yaml, so an approval in the app and one at a terminal at the same
    moment both persist (`portable.file_lock`: flock on POSIX, msvcrt on Windows)."""
    from dockitchen import portable
    f = store_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    with portable.file_lock(f.with_name(f".{STORE}.lock")):
        yield


def _save(entries: dict) -> None:
    f = store_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump({"approved": entries}, sort_keys=True, allow_unicode=True)
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=".trust-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, f)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def approve(items: list[CodeItem], by: str) -> None:
    """Remember each item (its sha256 and real path) and drop it from the workspace's pending folder."""
    with _store_lock():
        entries = _read(store_path())
        for i in items:
            entry = entries.get(i.sha256) or {}
            entries[i.sha256] = {"path": i.path, "paths": sorted(set(_paths(entry)) | {i.path}), "kind": i.kind,
                                 "source": i.source, "approved_at": _now(), "by": by}
        _save(entries)
    root = _root()
    if root is not None:
        for i in items:
            (root / PENDING / f"{i.sha256}.json").unlink(missing_ok=True)


def forget(sha: str) -> list[str]:
    """Forget the approval whose sha256 is `sha` or starts with it (at least 6 characters): the shas forgotten.
    ValueError when none or more than one match."""
    sha = sha.strip().lower()
    if len(sha) < 6:
        raise ValueError("name at least 6 characters of the sha256 (dockitchen trust list shows 12)")
    with _store_lock():
        entries = _read(store_path())
        hits = [k for k in entries if k.startswith(sha)]
        if not hits:
            raise ValueError(f"no approval {sha}")
        if len(hits) > 1:
            raise ValueError(f"{sha} names {len(hits)} approvals; give more of the sha256")
        del entries[hits[0]]
        _save(entries)
    return hits


# -- pending ----------------------------------------------------------------------------------------------------------

def _root() -> Path | None:
    s = _settings()
    return Path(s.root) if s is not None else None


def pending_dir(root: Path) -> Path:
    return Path(root) / PENDING


def _write_pending(items: list[CodeItem], argv: dict[str, list[str]] | None = None) -> None:
    """One file per item under `.dockitchen/trust/pending/` (the folder ignores itself), for the app and
    `trust list --pending`. Never under a document."""
    root = _root()
    if root is None:
        return
    d = pending_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    ignore = d.parent / ".gitignore"
    if not ignore.is_file() or ignore.read_text(encoding="utf-8") != "*\n":
        ignore.write_text("*\n", encoding="utf-8")
    from dockitchen.jobs import JOB_DIR_ENV
    # The job whose call asks: its folder's name, as the worker set it for the call. The parent's pid alone does not
    # name it on Windows, where a venv's python.exe starts the interpreter as a child of its own.
    job_dir = os.environ.get(JOB_DIR_ENV)
    for i in items:
        record = {**asdict(i), "asked_at": _now(), "ppid": os.getppid(), **({"job": Path(job_dir).name} if job_dir else {})}
        if i.kind == "command-destination" and argv and i.sha256 in argv:
            record["argv"] = argv[i.sha256]
        if i.kind == "command-destination" and i.sha256 in BINDS:
            record["binds"] = BINDS[i.sha256]
        tmp = d / f".{i.sha256}.{os.getpid()}.{uuid.uuid4().hex}.tmp"     # never shared with another process
        try:
            tmp.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, d / f"{i.sha256}.json")
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise


def pending_records(root: Path) -> list[dict]:
    d = pending_dir(root)
    out = []
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("sha256") == f.stem:
            out.append(rec)
    return out


def item_of(rec: dict) -> CodeItem:
    return CodeItem(**{k: str(rec.get(k) or "") for k in ("kind", "name", "path", "source", "sha256", "preview")})


def pending(root: Path) -> list[CodeItem]:
    """The items the workspace at `root` refused and nobody approved since."""
    return [item_of(r) for r in pending_records(root)]


def current(rec: dict) -> CodeItem | None:
    """The item a pending record names, as it is now: the file read again (None when it is gone), or a command's
    argv hashed again."""
    if rec.get("kind") == "command-destination":
        argv = rec.get("argv")
        if not isinstance(argv, list):
            return None
        return item_for_command(str(rec.get("name")), [str(a) for a in argv], str(rec.get("source")),
                                str(rec.get("path")), rec.get("binds") if isinstance(rec.get("binds"), dict) else None)
    try:
        if rec.get("kind") == "venv":
            return venv_item(str(rec.get("name")), str(rec.get("path")))
        return item_for_file(str(rec.get("kind")), str(rec.get("path")), str(rec.get("source")),
                             name=str(rec.get("name") or "") or None)
    except OSError:
        return None


# -- the gate ---------------------------------------------------------------------------------------------------------

def take_flag(argv: list[str]) -> list[str]:
    """Pull the global `--trust-all` out of argv (before `--`): it sets DOCKITCHEN_TRUST=all for this run and the
    commands it starts."""
    head = argv[:argv.index("--")] if "--" in argv else argv
    if FLAG not in head:
        return argv
    os.environ[ENV] = "all"
    return [a for a in head if a != FLAG] + argv[len(head):]


def _interactive() -> bool:
    try:
        return sys.stdin.isatty() and sys.stderr.isatty() and not jsonout.active()
    except (AttributeError, ValueError):
        return False


def _show(items: list[CodeItem], out) -> None:
    for i in items:
        print(f"{i.kind}  {i.source}  {i.path}  {i.sha256[:12]}", file=out)
        for ln in i.preview.splitlines():
            print(f"    | {ln}", file=out)


def _ask(items: list[CodeItem], question: str) -> bool:
    sources = ", ".join(dict.fromkeys(i.source for i in items))
    print(f"This runs code from {sources} that you have not approved:", file=sys.stderr)
    _show(items, sys.stderr)
    sys.stderr.flush()
    try:
        answer = input(question)
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def _unique(items) -> list[CodeItem]:
    seen, out = set(), []
    for i in items:
        if (i.sha256, i.path) not in seen:
            seen.add((i.sha256, i.path))
            out.append(i)
    return out


def _remember(items: list[CodeItem]) -> None:
    for i in items:
        if i.kind not in ("command-destination", "venv"):
            _checked[i.path] = i.sha256


def checked_bytes(path) -> bytes:
    """The bytes to run for `path`, read once: when the gate let a sha256 run at that path and the file now holds
    other bytes (it changed between the check and the load), refuse rather than run what nobody looked at."""
    real = Path(path).resolve()
    data = real.read_bytes()
    want = _checked.get(str(real))
    if want is not None and hashlib.sha256(data).hexdigest() != want:
        raise WorkspaceError(f"unapproved code: {real} changed after it was checked; run it again to be asked")
    return data


def require(items) -> None:
    """Return when every item may run; else ask on a terminal, or refuse (TrustRefused) and record it as pending."""
    global _warned
    items = [items] if isinstance(items, CodeItem) else list(items)
    todo = _unique(i for i in items if not approved(i))
    if not todo:
        _remember(items)
        return
    mode = (os.environ.get(ENV) or "").strip().lower()
    if mode == "all":
        if not _warned:
            _warned = True
            print(f"warning: {ENV}=all: code nobody approved runs without asking ({todo[0].line()})",
                  file=sys.stderr, flush=True)
        _remember(items)
        return
    if mode != "refuse" and _interactive():
        if _ask(todo, "Run it? [y/N] "):
            from dockitchen import identity
            approve(todo, identity.user())
            _remember(items)
            return
        raise TrustRefused(todo)
    argv = {}
    for i in todo:
        if i.kind == "command-destination":
            argv[i.sha256] = _argv_of(i)
    _write_pending(todo, argv)
    raise TrustRefused(todo)


def _argv_of(item: CodeItem) -> list[str]:
    import shlex
    try:
        return shlex.split(item.preview)
    except ValueError:
        return []


# -- the command ----------------------------------------------------------------------------------------------------

def _row(i: CodeItem, status: str | None = None) -> dict:
    out = {"sha256": i.sha256, "kind": i.kind, "name": i.name, "source": i.source, "path": i.path}
    return {**out, "status": status} if status else out


def _list(args) -> int:
    rows: list[tuple[CodeItem, str]] = []
    root = _root()
    pend = pending(root) if root is not None else []
    if not args.pending:
        for sha, entry in sorted(_read(store_path()).items()):
            for p in _paths(entry):
                rows.append((CodeItem(str(entry.get("kind") or "?"), Path(p).name, p,
                                      str(entry.get("source") or "?"), sha, ""), "approved"))
    rows += [(i, "pending") for i in pend]
    seen = {i.sha256 for i in pend}
    rows += [(i, "pending") for i in unapproved_destinations() if i.sha256 not in seen]
    for i, status in rows:
        print(f"{i.sha256[:12]}  {i.kind}  {i.source}  {i.path}  {status}")
    if not rows:
        print("nothing pending" if args.pending else "nothing approved or pending")
    jsonout.put(items=[_row(i, s) for i, s in rows])
    return 0


def _audit_items(file: Path) -> tuple[list[CodeItem], list[dict]]:
    """The items of an audit's `runs_code` list (dockitchen audit --json), read again from disk; an entry whose
    content changed since the audit, or that cannot be read, is refused."""
    try:
        data = json.loads(Path(file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read the audit {file}: {e}") from None
    entries = data.get("runs_code") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError(f"{file} holds no runs_code list (make it with dockitchen audit --json)")
    items, refused = [], []
    for e in entries:
        if not isinstance(e, dict) or e.get("trusted_by_install"):
            continue
        kind, path, source = str(e.get("kind") or ""), str(e.get("path") or ""), str(e.get("source") or "workspace")
        name = str(e.get("name") or "") or None
        want = str(e.get("sha256") or "")
        try:
            if kind == "venv":       # the audit hashes the interpreter's bytes; the approval is the whole venv's
                s = _settings()
                py = s.venvs.get(name or "") if s is not None else None
                if py is None:
                    raise ValueError("no venv by that name in this workspace")
                if want and _sha_file(Path(py).resolve()) != want:
                    refused.append({"path": path, "reason": "it changed since the audit; run dockitchen audit again"})
                    continue
                items.append(venv_item(str(name), py))
                continue
            if kind == "command-destination" and source.startswith("document:"):
                st = _command_step(source.split(":", 1)[1], [], path=path)
                if st is None:
                    raise ValueError("no command publish step in that file")
                got = [item_for_command(st.id, [str(a) for a in st.extra["argv"]], source,
                                        str(Path(path).resolve()), binds_spec(st.extra["argv"], st.extra))]
            elif kind == "command-destination":
                dest = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
                argv = (dest.get("settings") or {}).get("argv")
                if not isinstance(argv, list):
                    raise ValueError("no settings.argv in the destination file")
                got = [item_for_command(str(dest.get("name") or name or Path(path).stem), [str(a) for a in argv],
                                        source, str(Path(path).resolve()), binds_spec(argv, dest.get("settings"), [Path(path).parent.parent]))]
            elif kind == "step-plugin" and Path(path).name.endswith((".yaml", ".yml")):
                manifest = {**(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}), "_path": path}
                got = [CodeItem(i.kind, i.name, i.path, source, i.sha256, i.preview)
                       for i in step_plugin_items(name or Path(path).parent.name, "workspace", manifest)]
            else:
                got = [item_for_file(kind or "python-step", path, source, name=name)]
        except (OSError, ValueError, yaml.YAMLError) as err:
            refused.append({"path": path, "reason": f"cannot read it: {err}"})
            continue
        mine = next((i for i in got if i.path == str(Path(path).resolve())), got[0] if got else None)
        if want and mine is not None and mine.sha256 != want:
            refused.append({"path": path, "reason": "it changed since the audit; run dockitchen audit again"})
            continue
        items += got
    return _unique(items), refused


def _destination_command(dest: dict) -> CodeItem | None:
    """A `how: command` destination's trust item, the very one a publish asks for (publish_queue._unapproved); None
    for any other destination."""
    settings = dest.get("settings") or {} if isinstance(dest, dict) else {}
    argv = settings.get("argv") if isinstance(settings, dict) else None
    if dest.get("how") != "command" or not isinstance(argv, list) or not argv \
            or not all(isinstance(a, str) for a in argv):
        return None
    return command_destination_item(argv, settings)


def destination_item(name: str) -> CodeItem:
    """`trust approve --destination <name>`: the command destination's item. ValueError when there is no such
    destination or it does not run a command."""
    from dockitchen.engine import templates_lib as tl
    try:
        dest = tl.load_destination(name)
    except Exception as e:      # noqa: BLE001 - named in the message
        raise ValueError(f"no destination {name!r}: {e}") from None
    item = _destination_command(dest)
    if item is None:
        raise ValueError(f"destination {name!r} does not run a command (how: {dest.get('how')}); nothing to approve")
    return item


def unapproved_destinations() -> list[CodeItem]:
    """The workspace's and pack's command destinations nobody approved: what the Publish box shows as Needs
    approval, so `trust list --pending` lists them too."""
    from dockitchen.engine import templates_lib as tl
    out: list[CodeItem] = []
    try:
        names = tl.list_destinations()
    except Exception:       # noqa: BLE001 - no workspace or a broken one: nothing to list
        return []
    for name in names:
        try:
            item = _destination_command(tl.load_destination(name))
        except Exception:   # noqa: BLE001 - a broken or retired destination file asks nothing
            continue
        if item is not None and not approved(item):
            out.append(item)
    return out


def _guess(path: Path) -> CodeItem:
    """A file named on the command line: the pending item at that path when there is one; a command destination's
    file (a destinations/*.yaml with `how: command`) is that destination's command item, as a publish asks for it;
    else a python step (a .py file), a step plugin (a plugin.yaml) or a file, from where it lives."""
    root = _root()
    real = str(path.resolve())
    if root is not None:
        for rec in pending_records(root):
            if rec.get("path") == real:
                now = current(rec)
                if now is not None:
                    return now
    if path.suffix in (".yaml", ".yml") and path.name != "plugin.yaml":
        try:
            dest = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, UnicodeDecodeError):
            dest = None
        item = _destination_command(dest) if isinstance(dest, dict) else None
        if item is not None:
            return item
    kind = "python-step" if path.suffix == ".py" else "step-plugin" if path.name == "plugin.yaml" else "python-step"
    return item_for_file(kind, path, source_of(path))


def _approve(args) -> int:
    modes = sum(bool(x) for x in (args.paths or args.destination, args.pending, args.from_audit, args.sha))
    if modes != 1:
        print("dockitchen trust approve: name the files or --destination, or --pending, or --from-audit <file> "
              "(one of them)", file=sys.stderr)
        return 2
    items: list[CodeItem] = []
    refused: list[dict] = []
    root = _root()
    if args.paths or args.destination:
        for p in args.paths:
            try:
                items.append(_guess(Path(p).expanduser()))
            except OSError as e:
                refused.append({"path": p, "reason": f"cannot read it: {e.strerror or e}"})
        for name in args.destination or []:
            try:
                items.append(destination_item(name))
            except ValueError as e:
                refused.append({"path": name, "reason": str(e)})
    elif args.from_audit:
        try:
            items, refused = _audit_items(Path(args.from_audit).expanduser())
        except ValueError as e:
            print(f"dockitchen trust approve: {e}", file=sys.stderr)
            return 2
    else:
        recs = pending_records(root) if root is not None else []
        # what `trust list --pending` shows besides the records: command destinations nobody approved
        dests = [i for i in unapproved_destinations() if i.sha256 not in {r["sha256"] for r in recs}]
        if args.sha:
            wanted = {s.lower() for s in args.sha}
            found = {r["sha256"] for r in recs} | {i.sha256 for i in dests}
            refused += [{"path": s, "reason": "not pending"} for s in sorted(wanted - found)]
            recs = [r for r in recs if r["sha256"] in wanted]
            dests = [i for i in dests if i.sha256 in wanted]
        items += dests
        for rec in recs:
            now = current(rec)
            if now is None:
                refused.append({"path": str(rec.get("path")), "reason": "it is gone"})
            elif now.sha256 != rec["sha256"]:
                refused.append({"path": str(rec.get("path")), "reason": "the file changed; look again"})
            else:
                items.append(now)
    items = _unique(items)
    for r in refused:
        print(f"not approved: {r['path']}: {r['reason']}", file=sys.stderr)
    jsonout.put(approved=[], refused=refused)
    if not items:
        print("nothing to approve")
        return 2 if refused else 0
    if not args.yes:
        if not _interactive():
            print("dockitchen trust approve: not on a terminal; read the list (dockitchen trust list --pending) "
                  "and pass --yes to approve it", file=sys.stderr)
            return 2
        if not _ask(items, f"Approve {len(items)} item{'s' if len(items) != 1 else ''}? [y/N] "):
            print("nothing approved")
            return 2
    else:
        _show(items, sys.stdout)
    from dockitchen import identity
    approve(items, identity.user())
    print(f"approved {len(items)} item{'s' if len(items) != 1 else ''}")
    jsonout.put(approved=[_row(i) for i in items], refused=refused)
    return 2 if refused else 0


def _forget(args) -> int:
    try:
        gone = forget(args.sha)
    except ValueError as e:
        print(f"dockitchen trust forget: {e}", file=sys.stderr)
        return 2
    print(f"forgot {gone[0][:12]}")
    jsonout.put(forgot=gone)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen trust",
                                 description="Approve code from a workspace, template or org pack before it runs.")
    sp = ap.add_subparsers(dest="action", required=True)
    ls = sp.add_parser("list", help="the approved code and what waits for approval (<sha12> <kind> <source> <path> "
                                    "approved|pending)")
    ls.add_argument("--pending", action="store_true", help="only what this workspace refused and nobody approved")
    ap_ = sp.add_parser("approve", help="approve files, everything pending, or an audit's list")
    ap_.add_argument("paths", nargs="*", metavar="PATH", help="files to approve as they are now")
    ap_.add_argument("--pending", action="store_true", help="everything this workspace refused, unchanged since")
    ap_.add_argument("--from-audit", metavar="FILE", help="the runs_code list of dockitchen audit --json")
    ap_.add_argument("--destination", action="append", metavar="NAME",
                     help="a command destination by name (repeatable), as its publish asks for it")
    ap_.add_argument("--sha", action="append", metavar="SHA256",
                     help="a pending item by its sha256 (repeatable); refused when its file changed since")
    ap_.add_argument("--yes", action="store_true", help="approve without asking (needed when not on a terminal)")
    fg = sp.add_parser("forget", help="forget an approval: the next run asks again")
    fg.add_argument("sha", metavar="SHA", help="the sha256, or its first 12 characters (dockitchen trust list)")
    args = ap.parse_args(argv)
    return {"list": _list, "approve": _approve, "forget": _forget}[args.action](args)
