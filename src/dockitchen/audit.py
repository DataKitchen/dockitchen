"""`dockitchen audit [--json]`: everything in the workspace that can run code, and every network host DocKitchen will
talk to (Design call 11).

    runs code:
    <kind>  <source>  <path>  <sha12>
    talks to:
    <host>  <why>  (<from>)

Code (`code_items`): the workspace's `steps/*.py` and its `actions` folder's Python files, every template's `plugins/`,
each document's recipe python steps and its `command` publish steps, the `plugins:` maps of the workspace and its org
pack (their manifests, the files a step manifest runs, a destination's module), the `publishers:` map, every
destination file whose `how` is `command` (its `argv`), the workspace's `venvs`, the installed entry points (with the
package each comes from) and the code that ships with DocKitchen. Installed and bundled code is marked
`trusted_by_install`: it runs without asking (Design call 10). Each item has the sha256 of its file (a command
destination: of `{"argv": ..., "destination": ...}` as canonical JSON), the key `dockitchen trust approve
--from-audit` reads.

Hosts (`hosts`): the model backends' provider hosts for the configured models, each git remote's host, the org pack
repo's host, the destinations' URL hosts and the `notify:` secrets' hosts. Only the host and port, never a path, a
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


def command_sha(destination: str, argv: list) -> str:
    """The key of a command destination's argv: sha256 of `{"argv": argv, "destination": name}` as canonical JSON."""
    text = json.dumps({"argv": argv, "destination": destination}, sort_keys=True, separators=(",", ":"))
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

def _python_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*.py") if p.is_file()) if folder.is_dir() else []


def _workspace_steps(s) -> list[dict]:
    out = [_item("python-step", p.relative_to(s.root).as_posix(), p, "workspace", "python, in the dockitchen process")
           for p in _python_files(s.root / "steps")]
    if s.actions is not None:
        base = s.actions / "actions"
        out += [_item("python-step", f"actions/{p.relative_to(base).as_posix()}", p, _source(s, p),
                      "python, in the dockitchen process") for p in _python_files(base)]
    return out


def _layer_files(s, kind: str, pattern: str) -> list[Path]:
    """The files matching `pattern` in each content layer, first layer wins per relative path."""
    seen: dict[str, Path] = {}
    for d in s.layers(kind):
        if d.is_dir():
            for p in sorted(d.glob(pattern)):
                seen.setdefault(p.relative_to(d).as_posix(), p)
    return [seen[k] for k in sorted(seen)]


def _templates(s) -> list[dict]:
    out = []
    for tfile in _layer_files(s, "templates", "*/template.yaml"):
        t = tfile.parent
        out += [_item("python-step", f"{t.name}/plugins/{p.relative_to(t / 'plugins').as_posix()}", p,
                      f"template:{t.name}", "python, in the dockitchen process or the venv its step names")
                for p in _python_files(t / "plugins")]
    return out


def _documents(s, hosts: list[dict], notes: list[str]) -> list[dict]:
    from dockitchen.engine.steps import load_step
    out = []
    docs = Path(s.docs)
    if not docs.is_dir():
        return out
    for d in sorted(p for p in docs.iterdir() if (p / "recipe" / "steps").is_dir()):
        doc, recipe = d.name, d / "recipe"
        for f in sorted((recipe / "steps").glob("*.md")):
            try:
                st = load_step(f)
            except Exception as e:  # noqa: BLE001 - one broken step file must not hide the rest
                notes.append(f"{doc}: cannot read {f.name}: {type(e).__name__}")
                continue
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
                out.append(_item("python-step", f"{st.id} {run}", path, f"document:{doc}", how))
            elif st.action == "publish" and st.publisher == "command" and isinstance(st.extra.get("argv"), list):
                argv = [str(a) for a in st.extra["argv"]]
                out.append(_item("command-destination", st.id, _real(f), f"document:{doc}", _argv_text(argv),
                                 sha=command_sha(st.id, argv)))
            if st.action == "publish":
                _url_hosts(st.extra, "destination", f"document {doc} step {st.id}", hosts)
    return out


def _argv_text(argv: list[str]) -> str:
    import shlex
    return " ".join(shlex.quote(a) for a in argv)


def _plugin_files(manifest: Path, data: dict) -> list[Path]:
    """The files a step manifest runs or hashes: `command` entries naming a file beside it, and `files`."""
    base = manifest.parent
    names = [str(a) for a in data.get("command") or [] if isinstance(a, str)] + \
            [str(a) for a in data.get("files") or [] if isinstance(a, str)]
    out: list[Path] = []
    for n in names:
        p = base / n
        if "{" not in n and p.is_file() and p not in out:
            out.append(p)
    return out


def _manifest_items(name: str, path: Path, source: str) -> list[dict]:
    data = _yaml(path)
    kind = data.get("kind") if isinstance(data, dict) else None
    if kind == "destination":
        out = [_item("destination-plugin", name, path, source, "manifest of a destination imported at publish")]
        module = data.get("module")
        if isinstance(module, str):
            out.append(_item("destination-plugin", name, path.parent / module, source,
                             "python, imported by the dockitchen process at publish"))
        return out
    if kind == "backend":
        return [_item("backend-plugin", name, path, source, "python, imported for model calls")]
    cmd = data.get("command") if isinstance(data, dict) else None
    runs = "subprocess: " + _argv_text([str(a) for a in cmd]) if isinstance(cmd, list) else "subprocess"
    return [_item("step-plugin", name, path, source, runs),
            *(_item("step-plugin", name, p, source, runs) for p in _plugin_files(path, data or {}))]


def _plugins_maps(s) -> list[dict]:
    """The `plugins:` and `publishers:` maps, a pack's entry with source `pack:<name>`, the workspace's `workspace`
    (both listed when the workspace overrides a pack entry: as the registry loads them)."""
    pack = f"pack:{s.org.name}" if s.org is not None else "pack"
    out = []
    for name, path in sorted(s.plugins.items()):
        own = name in s.pack_plugins and s.pack_plugins[name] == path
        out += _manifest_items(name, path, pack if own else "workspace")
        if not own and name in s.pack_plugins:
            out += _manifest_items(name, s.pack_plugins[name], pack)
    for name, path in sorted(s.publishers.items()):
        out.append(_item("destination-plugin", name, path, _source(s, path),
                         "python, imported by the dockitchen process at publish"))
    return out


def _destinations(s, hosts: list[dict]) -> list[dict]:
    out = []
    for f in _layer_files(s, "destinations", "*.yaml"):
        data = _yaml(f)
        if not isinstance(data, dict):
            continue
        name = str(data.get("name") or f.stem)
        settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
        argv = settings.get("argv")
        if data.get("how") == "command" and isinstance(argv, list):
            argv = [str(a) for a in argv]
            out.append(_item("command-destination", name, _real(f), _source(s, f), _argv_text(argv),
                             sha=command_sha(name, argv)))
        _url_hosts(settings, "destination", f"destination {name}", hosts)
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
        kind = _module_kind(path)
        mapped = {"backend": "backend-plugin", "step": "step-plugin", "destination": "destination-plugin"}.get(kind)
        if mapped is None:
            notes.append(f"entry point {ep.name} ({dist_name}): its kind is not readable without importing it; "
                         f"listed as step-plugin")
            mapped = "step-plugin"
        out.append(_item(mapped, ep.name, path if path is not None else module, f"entry-point:{dist_name}",
                         f"python module {module}, imported by the dockitchen process",
                         sha=None if path is not None else "", trusted=True))
    return out


def _bundled() -> list[dict]:
    from dockitchen import publishers, steps_bundled
    from dockitchen.plugins import registry
    import sys
    publishers.register()
    steps_bundled.register()
    out = []
    for name, file in sorted(BUNDLED_BACKENDS.items()):
        out.append(_item("backend-plugin", name, PACKAGE / "backends" / file, "bundled",
                         "python, in the dockitchen process", trusted=True))
    for (kind, name), p in sorted(registry._bundled.items()):
        if kind == "step" and isinstance(p.obj, dict) and p.obj.get("_path"):
            out.append(_item("step-plugin", name, Path(p.obj["_path"]), "bundled",
                             "subprocess: " + _argv_text([str(a) for a in p.obj.get("command") or []]), trusted=True))
        elif kind == "destination":
            mod = sys.modules.get(type(p.obj).__module__)
            if mod is not None and getattr(mod, "__file__", None):
                out.append(_item("destination-plugin", name, Path(mod.__file__), "bundled",
                                 "python, in the dockitchen process", trusted=True))
    return out


def _code(s, hosts: list[dict], notes: list[str]) -> list[dict]:
    items = [*_workspace_steps(s), *_templates(s), *_documents(s, hosts, notes), *_plugins_maps(s),
             *_destinations(s, hosts), *_venvs(s), *_entry_points(notes), *_bundled()]
    seen, out = set(), []
    for it in items:
        key = (it["kind"], it["path"], it["source"], it["name"])
        if key not in seen:
            seen.add(key)
            out.append(it)
    out.sort(key=lambda i: (i["trusted_by_install"], i["source"] != "workspace", i["source"], i["kind"], i["path"]))
    return out


def code_items(root: Path) -> list[dict]:
    """Every piece of code the workspace at `root` can run: `{kind, name, path, source, sha256, runs,
    trusted_by_install}` each (Design call 11)."""
    notes: list[str] = []
    s, _ = _settings(Path(root), notes)
    return _code(s, [], notes)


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


def _models(s) -> dict[str, list[str]]:
    """model string -> the roles (and document steps) that use it, from the user config and the workspace's and org
    pack's defaults, then the built-in default."""
    from dockitchen import backends, userconfig
    try:
        user = {} if os.environ.get("DOCKITCHEN_CHECK_REPLAY") else userconfig.load()
    except Exception:  # noqa: BLE001 - a broken user config: the workspace's and the built-in models
        user = {}
    ws = s.defaults.get("models") if isinstance(s.defaults.get("models"), dict) else {}
    meta = s.defaults.get("meta_review") if isinstance(s.defaults.get("meta_review"), dict) else {}
    out: dict[str, list[str]] = {}
    for role in backends.ROLES:
        model = ((user.get("models") or {}).get(role) or ws.get(role)
                 or (meta.get("model") if role == "meta-review" else None) or backends.builtin_model(role))
        out.setdefault(str(model), []).append(role)
    return out


def _model_hosts(s, hosts: list[dict], notes: list[str]) -> None:
    from dockitchen import backends, keys
    for model, roles in _models(s).items():
        name, model_id = backends.backend_name_for(model)
        frm = f"{', '.join(roles)}: {model}"
        if name == "fake":
            continue
        if name in CLI_BACKENDS:
            note = f"{', '.join(roles)} ({model}) runs {CLI_BACKENDS[name]}, which talks to the CLI's own hosts"
            if note not in notes:
                notes.append(note)
        elif name == "anthropic":
            base = os.environ.get("ANTHROPIC_BASE_URL")
            _add_host(hosts, host_of(base) if base else (PROVIDER_HOSTS["anthropic"], 443), "model", frm)
        elif name == "litellm":
            provider = model_id.split("/", 1)[0] if "/" in model_id else None
            if provider == "ollama":
                base = keys.get("OLLAMA_API_BASE") or OLLAMA_DEFAULT
                _add_host(hosts, host_of(base), "model", frm)
            elif provider in PROVIDER_HOSTS:
                _add_host(hosts, (PROVIDER_HOSTS[provider], 443), "model", frm)
            else:
                notes.append(f"{', '.join(roles)} ({model}): litellm picks the host for this model itself")
        else:
            notes.append(f"{', '.join(roles)} ({model}): the backend {name} talks to the hosts its own code picks")


def _git_hosts(root: Path, hosts: list[dict]) -> None:
    from dockitchen.orgpack import _git_env
    try:
        p = subprocess.run(["git", "config", "--get-regexp", r"^remote\..*\.url$"], cwd=root, capture_output=True,
                           text=True, env=_git_env(), timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return
    for line in p.stdout.splitlines() if p.returncode == 0 else []:
        key, _, url = line.partition(" ")
        remote = key[len("remote."):-len(".url")]
        _add_host(hosts, host_of(url), "git", f"git remote {remote}")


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


def _hosts(s, spec, root: Path, notes: list[str], found: list[dict]) -> list[dict]:
    hosts: list[dict] = []
    _model_hosts(s, hosts, notes)
    _git_hosts(root, hosts)
    if spec is not None and spec.repo:
        _add_host(hosts, host_of(spec.repo), "org-pack", f"org pack {spec.name}")
    hosts += [h for h in found if h not in hosts]
    _notify_hosts(s, hosts, notes)
    order = {w: i for i, w in enumerate(WHY)}
    hosts.sort(key=lambda h: (order[h["why"]], h["host"], h["port"] or 0, h["from"]))
    return hosts


def hosts(root: Path) -> list[dict]:
    """Every network host DocKitchen will talk to for the workspace at `root`: `{host, port, why, from}` each."""
    notes: list[str] = []
    s, spec = _settings(Path(root), notes)
    found: list[dict] = []
    _code(s, found, notes)
    return _hosts(s, spec, Path(root), notes, found)


def audit(root: Path) -> dict:
    """The whole report: `{workspace, runs_code, hosts, notes}`."""
    root = Path(root)
    notes: list[str] = []
    s, spec = _settings(root, notes)
    found: list[dict] = []
    code = _code(s, found, notes)
    return {"workspace": str(s.root), "runs_code": code, "hosts": _hosts(s, spec, root, notes, found),
            "notes": notes}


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
