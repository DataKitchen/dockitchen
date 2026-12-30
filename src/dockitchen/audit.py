"""`dockitchen audit [--json]`: everything in the workspace that can run code, and every network host DocKitchen will
talk to (Design call 11).

    runs code:
    <kind>  <source>  <path>  <sha12>
    talks to:
    <host>  <why>  (<from>)

Code (`code_items`): the workspace's `steps/*.py`, its `actions` folder's and `plugin_pythonpath` folders' Python
files, every .py in the template folders (`plugins/`, `_shared/`), a writer voice's `check.py`, each document's
recipe python steps and every .py in its recipe (its template snapshot's code included), its `command` publish
steps, the `plugins:` maps of the workspace and its org pack (each manifest and every .py beside it), the
`publishers:` map (every .py in each file's folder: they load as one package), every
destination whose `how` is `command` (its argv as the publish resolves it: the destination file, a template's
`set:`, each document's template snapshot), the workspace's `venvs`, the installed entry points (with the
package each comes from) and the code that ships with DocKitchen. Installed and bundled code is marked
`trusted_by_install`: it runs without asking (Design call 10). Each item has the sha256 of its file (a command
destination: of `{"argv": ..., "destination": ...}` as canonical JSON), the key `dockitchen trust approve
--from-audit` reads.

Hosts (`hosts`): the model backends' provider hosts for every model named (the roles' configured models, a step's,
a template step's or a reviewer's `model:`, a document's recorded default and judge models), each git remote's url
and pushurl host (after `url.<base>.insteadOf` rewrites), the org pack repo's host, the destinations' URL hosts and the `notify:` secrets' hosts. Only the host and port, never a path, a
query or a user part: a webhook's secret lives there.

Read-only: nothing is written, nothing is synced, no org pack is fetched, and no workspace code is imported or run
to list it (an entry point's kind is read from its module's source text). Outside a workspace: exit 2.

With --json: `{workspace, runs_code: [{kind, name, path, source, sha256, runs, trusted_by_install}], hosts: [{host,
port, why, from}], notes: [str]}`.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from dockitchen import jsonout

KINDS = ("python-step", "step-plugin", "backend-plugin", "destination-plugin", "command-destination", "venv")
# a plugin kind as the audit names it; image makers and notifiers come only installed or bundled (trusted by install),
# so they are not in KINDS, the kinds a workspace can hold
PLUGIN_KINDS = {"backend": "backend-plugin", "step": "step-plugin", "destination": "destination-plugin",
                "image_maker": "image-maker-plugin", "notifier": "notifier-plugin"}
WHY = ("model", "git", "destination", "org-pack", "notify")
GROUP = "dockitchen.plugins"
PACKAGE = Path(__file__).resolve().parent
# the hosts a model provider's API lives on (the litellm provider prefix, or the anthropic backend)
PROVIDER_HOSTS = {"anthropic": "api.anthropic.com", "openai": "api.openai.com",
                  "gemini": "generativelanguage.googleapis.com", "openrouter": "openrouter.ai"}
OLLAMA_DEFAULT = "http://localhost:11434"
CLI_BACKENDS = {"claude-cli": "the claude CLI", "codex-cli": "the codex CLI"}
BUNDLED_BACKENDS = {"claude-cli": "claude_cli.py", "anthropic": "anthropic_api.py", "litellm": "litellm_backend.py",
                    "codex-cli": "codex_cli.py", "fake": "fake.py"}
SCHEME_PORTS = {"https": 443, "http": 80, "ssh": 22, "git": 9418}


# -- helpers ------------------------------------------------------------------------------------------------------------

def _sha(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _trust_command_sha(name: str, argv: list, settings: dict, path: Path) -> str:
    """What trust will ask to approve for this destination: the argv key, plus its secret names and the files it runs."""
    from dockitchen import trust
    return trust.item_for_command(name, argv, "", "", trust.binds_spec(argv, settings, [Path(path).parent.parent])).sha256


def command_sha(destination: str, argv: list) -> str:
    """The key of a command destination, as `dockitchen trust` records it: the sha256 (hex) of the UTF-8 bytes of

        json.dumps({"argv": [str(a) for a in argv], "destination": destination},
                   sort_keys=True, separators=(",", ":"))           # ensure_ascii stays True

    `argv` is the RESOLVED argv, as the publish will run it: the destination file's `settings.argv`, overridden by
    the template's `set:` (as the document's template snapshot, recipe/template/destinations.yaml, records it), and
    by a publish step's own `argv`. `destination` is the destination's name, or the step id for a document's
    `publish` step with `publisher: command`."""
    text = json.dumps({"argv": [str(a) for a in argv], "destination": destination}, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _real(path: Path) -> str:
    return os.path.realpath(path)


def _item(kind: str, name: str, path: Path | str, source: str, runs: str, sha: str | None = None,
          trusted: bool = False) -> dict:
    return {"kind": kind, "name": name, "path": _real(Path(path)) if sha is None else str(path), "source": source,
            "sha256": _sha(Path(path)) if sha is None else sha, "runs": runs, "trusted_by_install": trusted}


def _source(s, path: Path, own: str = "workspace") -> str:
    """`pack:<name>` for a file under the org pack's folder, else `own`."""
    if s.org is not None and s.org_root is not None:
        p = Path(path)
        for q in (p, p.resolve()):
            if q.is_relative_to(Path(s.org_root)) or q.is_relative_to(Path(s.org_root).resolve()):
                return f"pack:{s.org.name}"
    return own


def host_of(url: str) -> tuple[str, int | None] | None:
    """(host, port) of a URL or an scp-like git address (`user@host:path`); None for a local path. The path, query and
    user part are never kept."""
    url = str(url or "").strip()
    if "://" in url:
        try:
            u = urlsplit(url)
            host, port = u.hostname, u.port
        except ValueError:
            return None
        if not host or u.scheme == "file":
            return None
        return host, port or SCHEME_PORTS.get(u.scheme.lower())
    if "@" in url.split(":", 1)[0] and ":" in url:              # user@host:path
        host = url.split(":", 1)[0].rsplit("@", 1)[1]
        return (host, 22) if host else None
    return None


def _yaml(path: Path):
    import yaml
    try:
        return yaml.safe_load(Path(path).read_text())
    except (OSError, ValueError, yaml.YAMLError):
        return None


# -- the workspace's settings, never fetching the org pack --------------------------------------------------------------

def _settings(root: Path, notes: list[str]):
    """The workspace's settings. A repo pack that is not in the cache yet is not fetched (an audit writes nothing and
    talks to no one): its code is left out and a note says so."""
    from dockitchen import orgpack, userconfig, workspace
    spec = orgpack.workspace_spec(root)
    if (spec is not None and spec.path is None and userconfig.org_override(spec.name) is None
            and not orgpack._finished(orgpack.cache_dir(spec))):
        data = dict(_yaml(Path(root) / workspace.FILE) or {})
        data.pop("org", None)
        notes.append(f"the org pack {spec.name} is not fetched on this machine, so its code is not listed; "
                     f"dockitchen org fetch, then audit again")
        return workspace._from_mapping(Path(root).resolve(), data), spec
    return workspace.settings(root), spec


# -- code ---------------------------------------------------------------------------------------------------------------

class _Found:
    """What listing the code finds besides code: hosts, notes, and the models named anywhere (model -> where)."""

    def __init__(self, notes: list[str]):
        self.hosts: list[dict] = []
        self.notes = notes
        self.models: dict[str, list[str]] = {}
        self.code: list[dict] = []

    def model(self, model, where: str) -> None:
        if isinstance(model, str) and model.strip():
            self.models.setdefault(model.strip(), [])
            if where not in self.models[model.strip()]:
                self.models[model.strip()].append(where)


def _python_files(folder: Path) -> list[Path]:
    return sorted(p for p in Path(folder).rglob("*.py") if p.is_file()) if Path(folder).is_dir() else []


def _workspace_steps(s) -> list[dict]:
    out = [_item("python-step", p.relative_to(s.root).as_posix(), p, "workspace", "python, in the dockitchen process")
           for p in _python_files(s.root / "steps")]
    if s.actions is not None:
        base = s.actions / "actions"
        out += [_item("python-step", f"actions/{p.relative_to(base).as_posix()}", p, _source(s, p),
                      "python, in the dockitchen process") for p in _python_files(base)]
    for folder in s.plugin_pythonpath:      # importable by every template plugin run in a venv
        out += [_item("python-step", p.name, p, _source(s, folder), "python, importable from plugin_pythonpath")
                for p in _python_files(folder)]
    return out


def _layer_files(s, kind: str, pattern: str) -> list[tuple[str, Path]]:
    """(relative path, file) matching `pattern` in each content layer, first layer wins per relative path."""
    seen: dict[str, Path] = {}
    for d in s.layers(kind):
        if d.is_dir():
            for p in sorted(d.glob(pattern)):
                if p.is_file():
                    seen.setdefault(p.relative_to(d).as_posix(), p)
    return sorted(seen.items())


def _destination_files(s) -> dict[str, dict]:
    """name -> the destination file's data (first layer wins)."""
    out = {}
    for _rel, f in _layer_files(s, "destinations", "*.yaml"):
        data = _yaml(f)
        if isinstance(data, dict):
            out[str(data.get("name") or f.stem)] = {**data, "_file": f}
    return out


def _resolved_destination(name: str, how, settings: dict, path: Path, source: str, frm: str,
                          found: _Found) -> list[dict]:
    """A destination as it will publish (its settings resolved): a command destination's argv, and every URL host."""
    _url_hosts(settings, "destination", frm, found.hosts)
    argv = settings.get("argv")
    if how == "command" and isinstance(argv, list):
        argv = [str(a) for a in argv]
        try:
            sha = _trust_command_sha(name, argv, settings, path)
        except ValueError as e:     # one bad `files:` entry must not hide the rest of the audit
            found.notes.append(f"destination {name}: not listed, it cannot be approved until this is fixed: {e}")
            return []
        return [_item("command-destination", name, _real(path), source, _argv_text(argv), sha=sha)]
    return []


def _templates(s, found: _Found) -> list[dict]:
    """Every .py in the template folders (a template step may `run:` any of them, `_shared/` included), each
    template's destinations as its `set:` resolves them, and the models its steps name."""
    out = []
    for rel, p in _layer_files(s, "templates", "**/*.py"):
        parts = rel.split("/")
        owner = parts[0] if len(parts) > 1 else "templates"
        out.append(_item("python-step", rel, p, f"template:{owner}",
                         "python, in the dockitchen process or the venv its step names"))
    from dockitchen.engine.templates_lib import merge
    dests = _destination_files(s)
    raws = {rel.split("/", 1)[0]: (_yaml(f), f) for rel, f in _layer_files(s, "templates", "*/template.yaml")}
    for folder, (t, f) in sorted(raws.items()):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or folder)
        parent = raws.get(str(t.get("extends") or ""), (None, None))[0]
        if isinstance(parent, dict):        # `extends` (one level): the child's `set:` over the parent's, as resolve
            try:
                t = merge(parent, t)
            except Exception:  # noqa: BLE001 - a template that does not merge is the engine's error to report
                found.notes.append(f"template {name}: cannot merge it with {t.get('extends')}")
        for st in t.get("steps") or []:
            if isinstance(st, dict):
                found.model(st.get("model"), f"template {name} step {st.get('id')}")
        meta = (t.get("review") or {}).get("meta") if isinstance(t.get("review"), dict) else None
        if isinstance(meta, dict):
            found.model(meta.get("model"), f"template {name} meta-review")
        for d in t.get("destinations") or []:
            dname = str(d.get("name") if isinstance(d, dict) else d)
            base = dests.get(dname, {})
            over = d.get("set") if isinstance(d, dict) and isinstance(d.get("set"), dict) else None
            if not over:
                continue
            settings = {**(base.get("settings") or {}), **over}
            out += _resolved_destination(dname, base.get("how"), settings, f, f"template:{name}",
                                         f"template {name} destination {dname}", found)
    return out


def _personas(s, found: _Found) -> list[dict]:
    """A writer voice's check.py (it runs on each draft) and the models reviewers' `model:` lines name."""
    from dockitchen.engine.personas import _header
    out = [_item("python-step", rel, p, _source(s, p), "python, a voice's check script")
           for rel, p in _layer_files(s, "personas", "**/check.py")]
    for rel, p in _layer_files(s, "personas", "reviewers/**/*.md"):
        try:
            who = rel[len("reviewers/"):-len(".md")]
            found.model(_header(p.read_text(encoding="utf-8")).get("model"), f"reviewer {who}")
        except (OSError, ValueError):
            pass
    return out


def _documents(s, found: _Found) -> list[dict]:
    """Each document: the python steps its recipe runs (and every .py in its recipe: siblings are importable), the
    template snapshot's code and destinations as they will publish, its command publish steps, and the models its
    state and steps name."""
    from dockitchen.engine.config import state_file_for
    from dockitchen.engine.steps import load_step
    out = []
    dests = _destination_files(s)
    docs = Path(s.docs)
    if not docs.is_dir():
        return out
    for d in sorted(p for p in docs.iterdir() if (p / "recipe" / "steps").is_dir()):
        doc, recipe = d.name, d / "recipe"
        src = f"document:{doc}"
        state = _yaml(state_file_for(d)) or {}
        if isinstance(state, dict):
            found.model(state.get("default_model"), f"document {doc}")
            found.model(state.get("judge_model"), f"document {doc} judge")
        for f in sorted((recipe / "steps").glob("*.md")):
            try:
                st = load_step(f)
            except Exception as e:  # noqa: BLE001 - one broken step file must not hide the rest
                found.notes.append(f"{doc}: cannot read {f.name}: {type(e).__name__}")
                continue
            found.model(st.model, f"document {doc} step {st.id}")
            if st.action == "python" and st.run:
                run = str(st.run)
                venv = st.extra.get("venv")
                how = f"python, in the workspace's venv {venv}" if venv else "python, in the dockitchen process"
                if run.startswith("template:"):
                    path = recipe / "template" / "files" / run.split(":", 1)[1]
                elif run.split("/", 1)[0] == "actions":
                    if s.actions is None:
                        out.append(_item("python-step", run, PACKAGE / run, "bundled", how, trusted=True))
                        continue
                    path = s.actions / run
                else:
                    path = recipe / run
                out.append(_item("python-step", f"{st.id} {run}", path, src, how))
            elif st.action == "publish":
                out += _resolved_destination(st.id, st.publisher, st.extra, f, src,
                                             f"document {doc} step {st.id}", found)
        for p in _python_files(recipe):
            out.append(_item("python-step", p.relative_to(recipe).as_posix(), p, src,
                             "python, in the dockitchen process"))
        snap_t = _yaml(recipe / "template" / "template.yaml")
        meta = ((snap_t.get("review") or {}).get("meta") if isinstance(snap_t, dict)
                and isinstance(snap_t.get("review"), dict) else None)
        if isinstance(meta, dict):
            found.model(meta.get("model"), f"document {doc} meta-review")
        snap = recipe / "template" / "destinations.yaml"
        for dest in _yaml(snap) or [] if snap.is_file() else []:
            if isinstance(dest, dict) and isinstance(dest.get("settings"), dict):
                name = str(dest.get("name"))
                # a publish takes `how` from the destination file as it is now, the settings from the snapshot
                how = dests[name].get("how") if name in dests else dest.get("how")
                out += _resolved_destination(name, how, dest["settings"], snap, src,
                                             f"document {doc} destination {name}", found)
    return out


def _argv_text(argv: list[str]) -> str:
    import shlex
    return " ".join(shlex.quote(a) for a in argv)


def _manifest_items(name: str, path: Path, source: str) -> list[dict]:
    """A plugins: manifest and the code beside it: every .py in its folder (a step's script and a destination's
    module import their neighbours)."""
    data = _yaml(path)
    data = data if isinstance(data, dict) else {}
    kind = data.get("kind")
    files = [p for p in _python_files(path.parent)]
    if kind == "destination":
        runs, k = "python, imported by the dockitchen process at publish", "destination-plugin"
        module = data.get("module")
        if isinstance(module, str) and (path.parent / module) not in files:
            files.append(path.parent / module)
    elif kind == "backend":
        runs, k = "python, imported for model calls", "backend-plugin"
    else:
        cmd = data.get("command")
        runs = "subprocess: " + _argv_text([str(a) for a in cmd]) if isinstance(cmd, list) else "subprocess"
        k = "step-plugin"
        base = path.parent
        for n in [*(data.get("command") or []), *(data.get("files") or [])]:
            p = base / str(n)
            if isinstance(n, str) and "{" not in n and p.is_file() and p not in files:
                files.append(p)
    return [_item(k, name, path, source, runs), *(_item(k, name, p, source, runs) for p in files)]


def _plugins_maps(s) -> list[dict]:
    """The `plugins:` and `publishers:` maps, a pack's entry with source `pack:<name>`, the workspace's `workspace`
    (both listed when the workspace overrides a pack entry: as the registry loads them). A publishers file's whole
    folder is listed: its files load as one package, so each can import the others."""
    pack = f"pack:{s.org.name}" if s.org is not None else "pack"
    out = []
    for name, path in sorted(s.plugins.items()):
        own = name in s.pack_plugins and s.pack_plugins[name] == path
        out += _manifest_items(name, path, pack if own else "workspace")
        if not own and name in s.pack_plugins:
            out += _manifest_items(name, s.pack_plugins[name], pack)
    for name, path in sorted(s.publishers.items()):
        runs = "python, imported by the dockitchen process at publish"
        out.append(_item("destination-plugin", name, path, _source(s, path), runs))
        out += [_item("destination-plugin", p.name, p, _source(s, p), runs) for p in _python_files(Path(path).parent)]
    return out


def _destinations(s, found: _Found) -> list[dict]:
    out = []
    for name, data in sorted(_destination_files(s).items()):
        settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
        out += _resolved_destination(name, data.get("how"), settings, data["_file"], _source(s, data["_file"]),
                                     f"destination {name}", found)
    return out


def _venvs(s) -> list[dict]:
    return [_item("venv", name, path, "workspace", "the interpreter for template plugins that name it",
                  sha=_sha(path)) for name, path in sorted(s.venvs.items())]


def _module_kind(path: Path | None) -> str | None:
    """The `KIND = "..."` a module's source text assigns at its top level, read without importing it."""
    if path is None:
        return None
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "KIND" for t in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    return None


def _module_file(dist, module: str) -> Path | None:
    """The file of `module` in the distribution's record, found without importing it."""
    rel = module.replace(".", "/")
    for f in getattr(dist, "files", None) or []:
        if str(f) in (f"{rel}.py", f"{rel}/__init__.py"):
            return Path(dist.locate_file(f))
    return None


def _entry_points(notes: list[str]) -> list[dict]:
    import importlib.metadata
    out = []
    for ep in sorted(importlib.metadata.entry_points(group=GROUP), key=lambda e: (e.name, e.value)):
        dist = getattr(ep, "dist", None)
        dist_name = getattr(dist, "name", None) or "unknown"
        module = ep.value.split(":", 1)[0].strip()
        path = _module_file(dist, module) if dist is not None else None
        if path is None:
            notes.append(f"entry point {ep.name} ({dist_name}): its module {module} is not in the package's record "
                         f"(an editable install?), so its file and sha256 are not shown")
        kind = _module_kind(path)
        mapped = PLUGIN_KINDS.get(kind)
        if mapped is None:
            notes.append(f"entry point {ep.name} ({dist_name}): its kind is not readable without importing it; "
                         f"listed as step-plugin")
            mapped = "step-plugin"
        out.append(_item(mapped, ep.name, path if path is not None else module, f"entry-point:{dist_name}",
                         f"python module {module}, imported by the dockitchen process",
                         sha=None if path is not None else "", trusted=True))
    return out


def _bundled() -> list[dict]:
    import sys

    from dockitchen.plugins import registry
    registry._register_bundled()
    out = []
    for name, file in sorted(BUNDLED_BACKENDS.items()):
        out.append(_item("backend-plugin", name, PACKAGE / "backends" / file, "bundled",
                         "python, in the dockitchen process", trusted=True))
    for (kind, name), p in sorted(registry._bundled.items()):
        if kind == "step" and isinstance(p.obj, dict) and p.obj.get("_path"):
            out.append(_item("step-plugin", name, Path(p.obj["_path"]), "bundled",
                             "subprocess: " + _argv_text([str(a) for a in p.obj.get("command") or []]), trusted=True))
        elif kind in ("destination", "image_maker", "notifier"):
            cls = p.obj if isinstance(p.obj, type) else type(p.obj)
            mod = sys.modules.get(cls.__module__)
            if mod is not None and getattr(mod, "__file__", None):
                out.append(_item(PLUGIN_KINDS[kind], name, Path(mod.__file__), "bundled",
                                 "python, in the dockitchen process", trusted=True))
    return out


def _code(s, found: _Found) -> list[dict]:
    items = [*_workspace_steps(s), *_templates(s, found), *_personas(s, found), *_documents(s, found),
             *_plugins_maps(s), *_destinations(s, found), *_venvs(s), *_entry_points(found.notes), *_bundled()]
    seen, out = set(), []
    for it in items:                    # the first listing of a file wins (a referenced step before the folder scan)
        key = (it["kind"], it["path"], it["source"], it["sha256"])
        if key not in seen:
            seen.add(key)
            out.append(it)
    out.sort(key=lambda i: (i["trusted_by_install"], i["source"] != "workspace", i["source"], i["kind"], i["path"]))
    return out


def code_items(root: Path) -> list[dict]:
    """Every piece of code the workspace at `root` can run: `{kind, name, path, source, sha256, runs,
    trusted_by_install}` each (Design call 11)."""
    found = _Found([])
    s, _ = _settings(Path(root), found.notes)
    return _code(s, found)


# -- hosts --------------------------------------------------------------------------------------------------------------

def _add_host(hosts: list[dict], hp: tuple[str, int | None] | None, why: str, frm: str) -> None:
    if hp is None:
        return
    row = {"host": hp[0], "port": hp[1], "why": why, "from": frm}
    if row not in hosts:
        hosts.append(row)


def _url_hosts(settings: dict, why: str, frm: str, hosts: list[dict]) -> None:
    """The host of each http(s) URL among a destination's settings (its `url`, or any other URL value)."""
    for v in settings.values() if isinstance(settings, dict) else ():
        if isinstance(v, str) and urlsplit(v.strip()).scheme in ("http", "https"):
            _add_host(hosts, host_of(v), why, frm)


def _role_models(s, found: _Found) -> None:
    """The model of each role from the user config and the workspace's and org pack's defaults, then the built-in."""
    from dockitchen import backends, userconfig
    try:
        user = {} if os.environ.get("DOCKITCHEN_CHECK_REPLAY") else userconfig.load()
    except Exception:  # noqa: BLE001 - a broken user config: the workspace's and the built-in models
        user = {}
    ws = s.defaults.get("models") if isinstance(s.defaults.get("models"), dict) else {}
    meta = s.defaults.get("meta_review") if isinstance(s.defaults.get("meta_review"), dict) else {}
    for role in backends.ROLES:
        model = ((user.get("models") or {}).get(role) or ws.get(role)
                 or (meta.get("model") if role == "meta-review" else None) or backends.builtin_model(role))
        found.model(str(model), role)
    from dockitchen.engine.runner import DEFAULT_MODEL
    found.model(DEFAULT_MODEL, "judge and score fallback")


PLUGIN_MODELS = "a step plugin may ask for any model when it runs (its `model` lines); those hosts are not listed"


# litellm reads these to send a provider's calls elsewhere (a proxy, a gateway)
LITELLM_BASES = {"openai": ("OPENAI_BASE_URL", "OPENAI_API_BASE"), "anthropic": ("ANTHROPIC_BASE_URL",
                 "ANTHROPIC_API_BASE"), "gemini": ("GEMINI_API_BASE",), "openrouter": ("OPENROUTER_API_BASE",)}


def _model_hosts(found: _Found) -> None:
    from dockitchen import backends, keys
    for model, where in found.models.items():
        name, model_id = backends.backend_name_for(model)
        frm = f"{', '.join(where)}: {model}"
        if name == "fake":
            continue
        if name in CLI_BACKENDS:
            note = f"{', '.join(where)} ({model}) runs {CLI_BACKENDS[name]}, which talks to the CLI's own hosts"
            if note not in found.notes:
                found.notes.append(note)
        elif name == "anthropic":
            base = os.environ.get("ANTHROPIC_BASE_URL")
            _add_host(found.hosts, host_of(base) if base else (PROVIDER_HOSTS["anthropic"], 443), "model", frm)
        elif name == "litellm":
            provider = model_id.split("/", 1)[0] if "/" in model_id else None
            base = next((os.environ[v] for v in LITELLM_BASES.get(provider or "", ()) if os.environ.get(v)), None)
            if provider == "ollama":
                _add_host(found.hosts, host_of(keys.get("OLLAMA_API_BASE") or OLLAMA_DEFAULT), "model", frm)
            elif base:
                _add_host(found.hosts, host_of(base), "model", frm)
            elif provider in PROVIDER_HOSTS:
                _add_host(found.hosts, (PROVIDER_HOSTS[provider], 443), "model", frm)
            else:
                found.notes.append(f"{', '.join(where)} ({model}): litellm picks the host for this model itself")
        else:
            found.notes.append(f"{', '.join(where)} ({model}): the backend {name} talks to the hosts its own code "
                               "picks")


def _git_config(root: Path, pattern: str) -> list[tuple[str, str]]:
    from dockitchen.orgpack import _git_env
    try:
        p = subprocess.run(["git", "config", "--get-regexp", pattern], cwd=root, capture_output=True, text=True,
                           env=_git_env(), timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [(k, v) for k, _, v in (ln.partition(" ") for ln in p.stdout.splitlines())] if p.returncode == 0 else []


def _git_hosts(root: Path, hosts: list[dict]) -> None:
    """Each remote's url and pushurl, and the hosts `url.<base>.insteadOf` rules rewrite them to."""
    rewrites = [(v, k[len("url."):k.lower().rindex(".")]) for k, v in
                _git_config(root, r"^url\..*\.(insteadof|pushinsteadof)$")]
    for key, url in _git_config(root, r"^remote\..*\.(url|pushurl)$"):
        remote = key[len("remote."):key.rindex(".")]
        for prefix, base in rewrites:
            if url.startswith(prefix):
                url = base + url[len(prefix):]
                break
        _add_host(hosts, host_of(url), "git", f"git remote {remote}")
    for _prefix, base in rewrites:
        _add_host(hosts, host_of(base), "git", "git url rewrite")


def _git_hooks(root: Path, notes: list[str]) -> None:
    """A note for each git hook of the workspace repo: the commits and pushes DocKitchen makes run them."""
    hooks_path = _git_config(root, r"^core\.hookspath$")
    from dockitchen.orgpack import _git_env
    try:
        p = subprocess.run(["git", "rev-parse", "--git-path", "hooks"], cwd=root, capture_output=True, text=True,
                           env=_git_env(), timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return
    if p.returncode != 0:
        return
    folder = Path(root) / p.stdout.strip()
    if hooks_path:
        notes.append(f"git core.hooksPath is {hooks_path[0][1]}: its hooks run on the commits and pushes DocKitchen "
                     "makes")
    if folder.is_dir():
        for h in sorted(x for x in folder.iterdir() if x.is_file() and not x.name.endswith(".sample")):
            notes.append(f"git hook {h.name} ({os.path.realpath(h)}) runs on the commits and pushes DocKitchen "
                         "makes")


def _notify_hosts(s, hosts: list[dict], notes: list[str]) -> None:
    """The host of each `notify:` rule's URL. The secret's value is read for its host only and never kept."""
    from dockitchen import keys
    for rule in s.notify:
        value = keys.get(rule.secret)
        if not value:
            notes.append(f"notify secret {rule.secret} is not set here, so its host is unknown")
            continue
        hp = host_of(value)
        del value
        if hp is None:
            notes.append(f"notify secret {rule.secret} does not hold a URL")
        _add_host(hosts, hp, "notify", f"notify {rule.kind} {rule.secret}")


def _hosts(s, spec, root: Path, found: _Found) -> list[dict]:
    hosts: list[dict] = []
    _role_models(s, found)
    _model_hosts(found)
    if any(i["kind"] == "step-plugin" and not i["trusted_by_install"] for i in found.code):
        found.notes.append(PLUGIN_MODELS)
    _git_hooks(root, found.notes)
    hosts += [h for h in found.hosts if h["why"] == "model"]
    _git_hosts(root, hosts)
    if spec is not None and spec.repo:
        _add_host(hosts, host_of(spec.repo), "org-pack", f"org pack {spec.name}")
    hosts += [h for h in found.hosts if h not in hosts]
    _notify_hosts(s, hosts, found.notes)
    order = {w: i for i, w in enumerate(WHY)}
    hosts.sort(key=lambda h: (order[h["why"]], h["host"], h["port"] or 0, h["from"]))
    return hosts


def hosts(root: Path) -> list[dict]:
    """Every network host DocKitchen will talk to for the workspace at `root`: `{host, port, why, from}` each."""
    return audit(root)["hosts"]


def audit(root: Path) -> dict:
    """The whole report: `{workspace, runs_code, hosts, notes}`."""
    root = Path(root)
    found = _Found([])
    s, spec = _settings(root, found.notes)
    code = found.code = _code(s, found)
    return {"workspace": str(s.root), "runs_code": code, "hosts": _hosts(s, spec, root, found), "notes": found.notes}


def lines(report: dict) -> list[str]:
    out = ["runs code:"]
    out += [f"{i['kind']}  {i['source']}  {i['path']}  {i['sha256'][:12] or '(missing)'}"
            for i in report["runs_code"]] or ["(nothing)"]
    out.append("talks to:")
    out += [f"{h['host']}  {h['why']}  ({h['from']})" for h in report["hosts"]] or ["(nothing)"]
    out += [f"note: {n}" for n in report["notes"]]
    return out


def main(argv: list[str] | None = None) -> int:
    from dockitchen import workspace
    ap = argparse.ArgumentParser(prog="dockitchen audit",
                                 description="List everything in the workspace that can run code and every network "
                                             "host DocKitchen will talk to. Writes nothing.")
    ap.parse_args(argv)
    report = audit(workspace.workspace_root())
    for line in lines(report):
        print(line)
    jsonout.put(**report)
    return 0
