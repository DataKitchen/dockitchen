"""The workspace: the folder holding `dockitchen.workspace.yaml`, and the paths it names.

DocKitchen never computes a workspace path from where its own code is installed. Every path comes from this file,
relative to the folder that holds it:

    docs: writing                 # the documents (default: docs)
    state: .dockitchen            # flow_canvases.json, library.json, library/ (default: .dockitchen)
    actions: <dir>                # `run: actions/x.py` steps resolve under <dir>/actions/ (default: the package)
    site_repo: ../website         # the website repo the website publishers write into (no default)
    plugin_deps: [a.py, logo.png] # files hashed into a template plugin's `deps` input
    plugin_pythonpath: [lib]      # PYTHONPATH for template plugins run in another venv
    venvs: {name: path/to/python} # interpreters a template plugin may name with `venv:`
    agent_rules: rules.md         # workspace rules for the agent
    instructions: panel.html      # an HTML fragment the Instructions panel shows as an extra tab (no default)
    templates: <dir>              # the content folders (default: <root>/templates, personas, destinations)
    personas: <dir>
    destinations: <dir>
    requires: dockitchen>=X.Y.Z   # the version this workspace needs (>= or == only); upgrade_hint: what to do
    defaults / audiences / legacy_kinds: {...}             # maps the engine reads
    publish_labels / reviewer_labels / title_words: {...}  # string-to-string maps the pages read
    site_repo_url: <url>          # the website repo's clone URL
    procedures: {name: path}      # procedure files the pages and messages name: canvas, library, geo
    git: {sync: manual|auto}      # default manual
    notify: [{on: [request, mention, publish, publish_failed], kind: slack|webhook, secret: NAME}]
                                  # the URL only in the named secret (notify.py)
    publishers: {name: path}      # publisher modules by name
    plugins: {name: path}         # plugin manifests (plugin.yaml) by name (plugins/registry.py)
    include_labels: {...}         # include file stem -> label; the first entry is the house-rules include
    library_title: <text>         # the Library page's title and heading (default: DocKitchen Writing Library)
    kind_accent: <regex>          # document kinds matching it get the pages' accent color
    site_hero_script: <path>      # the website's hero image script, relative to site_repo (hashed into image steps)
    publisher_kinds: {name: kind} # publisher name -> blog|answer, for the template backfill's published records
    voice_references: [paths]     # files in a writer voice's folder appended to its text, in order
    team_documents: [doc, ...]    # documents only the server changes, or `all` (default none; onlywriter.py)
    org: {name, repo, rev}        # an organization pack: a git repo pinned by commit (orgpack.py)
    publish: {agents_live: false} # agents publish drafts only (live_gate.py; default true: agents may publish live)

docs/reference/workspace-file.md documents every key.

With `org:`, the pack's `dockitchen.org.yaml` sits under this file: the pack fills what the workspace leaves out.
Scalars and paths: the workspace wins. Maps: merged per entry, the workspace's entry wins. Lists: the workspace's list
replaces the pack's. A path resolves against the folder of the file that names it (the workspace root or the pack
root). A pack that can't be checked out stops every command (orgpack.OrgError); there is no fallback.

The workspace is, in order: `--workspace` (it sets $DOCKITCHEN_WORKSPACE), $DOCKITCHEN_WORKSPACE (a name or a path),
the nearest folder at or above the current directory holding the file, the `current` workspace in the user's config
(userconfig.py).
"""
from __future__ import annotations

import functools
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from dockitchen import portable
from dockitchen.engine import memo

if TYPE_CHECKING:
    from dockitchen.orgpack import OrgSpec

FILE = "dockitchen.workspace.yaml"
ENV = "DOCKITCHEN_WORKSPACE"


class WorkspaceError(Exception):
    """No workspace, or its file can't be read; the message says what to do."""


def resolve(value: str, source: str = "") -> Path:
    """The workspace folder a `--workspace` / $DOCKITCHEN_WORKSPACE value names. A value with `/` or `~` (on Windows
    also `\\` or a drive `:`), or a folder here that holds the workspace file, is a path; anything else is a name in the
    user's config."""
    seps = "/~\\:" if portable.WINDOWS else "/~"
    if any(c in value for c in seps) or (Path(value) / FILE).is_file():
        root = Path(value).expanduser()
        if not (root / FILE).is_file():
            raise WorkspaceError(f"{source}{value} has no {FILE}")
        return root.resolve()
    from dockitchen import userconfig
    workspaces = userconfig.load()["workspaces"]
    if value not in workspaces:
        raise WorkspaceError(f"unknown workspace '{value}'; known: {', '.join(sorted(workspaces)) or 'none'} "
                             "(dockitchen workspace list)")
    root = Path(str(workspaces[value].get("path") or "")).expanduser()
    if not (root / FILE).is_file():
        raise WorkspaceError(f"workspace '{value}' points to {root}, which has no {FILE} "
                             "(dockitchen workspace list)")
    return root.resolve()


def workspace_root(start: Path | None = None) -> Path:
    """$DOCKITCHEN_WORKSPACE (the `--workspace` flag sets it; a name or a path), else the nearest folder at or above
    `start` (default: the current folder) holding the file, else the config's `current` workspace. Found once per
    read-only scope (engine/memo.py)."""
    key = ("workspace-root", os.environ.get(ENV), None if start is None else str(start))
    return memo.remember(key, lambda: _find_root(start))


def _find_root(start: Path | None) -> Path:
    env = os.environ.get(ENV)
    if env:
        return resolve(env, f"{ENV}=")
    start = Path(start) if start is not None else Path.cwd()
    for d in (start, *start.parents):
        if (d / FILE).is_file():
            return d.resolve()
    from dockitchen import userconfig
    cfg = userconfig.load()
    if cfg.get("current"):
        return resolve(cfg["current"])
    raise WorkspaceError(f"no {FILE} in {start} or any folder above it; cd into a workspace or set {ENV}")


@dataclass(frozen=True)
class Settings:
    root: Path
    docs: Path
    state: Path
    actions: Path | None
    site_repo: Path | None
    plugin_deps: tuple[Path, ...]
    plugin_pythonpath: tuple[Path, ...]
    venvs: dict[str, Path]
    agent_rules: Path | None
    instructions: Path | None = None
    templates: Path | None = None                 # None: <root>/templates (engine.content.content_dir)
    personas: Path | None = None
    destinations: Path | None = None
    requires: str | None = None                   # "dockitchen>=X.Y.Z" or "dockitchen==X.Y.Z" (requires_status)
    upgrade_hint: str | None = None
    defaults: dict = field(default_factory=dict)
    audiences: dict = field(default_factory=dict)
    legacy_kinds: dict = field(default_factory=dict)
    publish_labels: dict[str, str] = field(default_factory=dict)
    reviewer_labels: dict[str, str] = field(default_factory=dict)
    title_words: dict[str, str] = field(default_factory=dict)
    site_repo_url: str | None = None
    procedures: dict[str, Path] = field(default_factory=dict)
    git: dict = field(default_factory=lambda: {"sync": "manual"})
    extra: dict = field(default_factory=dict)     # keys this version does not read
    publishers: dict[str, Path] = field(default_factory=dict)
    plugins: dict[str, Path] = field(default_factory=dict)       # workspace and pack merged, workspace wins
    pack_plugins: dict[str, Path] = field(default_factory=dict)  # the pack's own, so the registry can tell the two apart
    include_labels: dict[str, str] = field(default_factory=dict)
    kind_accent: str | None = None
    library_title: str | None = None              # None: the page's own "DocKitchen Writing Library"
    site_hero_script: str | None = None           # relative to site_repo; a string, never resolved against a root
    publisher_kinds: dict[str, str] = field(default_factory=dict)  # publisher name -> kind (template_cli backfill)
    voice_references: tuple[str, ...] = ()        # relative to each writer voice's folder (personas.load_persona)
    org: OrgSpec | None = None
    org_root: Path | None = None                  # the pack's folder: the cache checkout or the local override
    notify: tuple = ()                            # notify.Rule per `notify:` entry; never in as_json (Design call 10)
    team_documents: tuple[str, ...] | str = ()    # documents only the server changes, or "all" (onlywriter.py)
    publish: dict = field(default_factory=dict)   # {agents_live: bool} when the file says (live_gate.agents_live)

    def as_json(self) -> dict:
        s = lambda p: None if p is None else str(p)  # noqa: E731
        return {"root": s(self.root), "docs": s(self.docs), "state": s(self.state), "actions": s(self.actions),
                "site_repo": s(self.site_repo), "plugin_deps": [s(p) for p in self.plugin_deps],
                "plugin_pythonpath": [s(p) for p in self.plugin_pythonpath],
                "venvs": {k: s(v) for k, v in self.venvs.items()}, "agent_rules": s(self.agent_rules),
                "instructions": s(self.instructions), "templates": s(self.templates), "personas": s(self.personas),
                "destinations": s(self.destinations), "requires": self.requires, "upgrade_hint": self.upgrade_hint,
                "defaults": self.defaults, "audiences": self.audiences, "legacy_kinds": self.legacy_kinds,
                "publish_labels": self.publish_labels, "reviewer_labels": self.reviewer_labels,
                "title_words": self.title_words, "site_repo_url": self.site_repo_url,
                "procedures": {k: s(v) for k, v in self.procedures.items()}, "git": self.git, "extra": self.extra,
                "org": None if self.org is None else {"name": self.org.name, "repo": self.org.repo,
                                                      "rev": self.org.rev, "path": self.org.rel},
                "org_root": s(self.org_root), "publishers": {k: s(v) for k, v in self.publishers.items()},
                "plugins": {k: s(v) for k, v in self.plugins.items()},
                "include_labels": self.include_labels, "kind_accent": self.kind_accent, "library_title": self.library_title,
                "site_hero_script": self.site_hero_script, "publisher_kinds": self.publisher_kinds,
                "voice_references": list(self.voice_references)}

    def layers(self, kind: str) -> tuple[Path, ...]:
        """The folders holding `kind` (templates, personas, destinations), first wins: the workspace's own, then the
        pack's `<org_root>/<kind>` when there is a pack."""
        if kind not in CONTENT_KINDS:
            raise ValueError(f"unknown content folder {kind!r}; one of {', '.join(CONTENT_KINDS)}")
        own = getattr(self, kind) or self.root / kind
        if self.org_root is None:
            return (own,)
        if getattr(self, kind) is None and not own.is_dir() and self._pack_in_workspace():
            # a pack folder inside the workspace is the workspace's own content: with no folder of its own for this
            # kind, new files go to the pack (org/<name>/<kind>), not to a stray folder beside it
            return (self.org_root / kind, own)
        return (own, self.org_root / kind)

    def _pack_in_workspace(self) -> bool:
        """True for a `path:` pack that is the workspace's own folder (not the user config's local clone, and not a
        repo/rev pack's cache, which stay read-only and keep their own layering)."""
        if self.org is None or self.org.path is None:
            return False
        from dockitchen import orgpack
        return not orgpack.is_override(self)

    def procedure_paths(self) -> dict[str, str]:
        """The procedure files as pages and messages name them: relative to the workspace root (where the session
        that reads them runs) when they are inside it."""
        return {k: p.relative_to(self.root).as_posix() if p.is_relative_to(self.root) else str(p)
                for k, p in self.procedures.items()}


KEYS = ("docs", "state", "actions", "site_repo", "plugin_deps", "plugin_pythonpath", "venvs", "agent_rules",
        "instructions", "templates", "personas", "destinations", "requires", "upgrade_hint", "defaults", "audiences",
        "legacy_kinds", "publish_labels", "reviewer_labels", "title_words", "site_repo_url", "procedures", "git",
        "publishers", "plugins", "include_labels", "kind_accent", "site_hero_script", "library_title", "org",
        "publisher_kinds", "voice_references", "notify", "team_documents", "publish")
GIT_SYNC = ("manual", "auto")
CONTENT_KINDS = ("templates", "personas", "destinations")


def _path(root: Path, value, key: str, src: str = FILE) -> Path:
    """root / value, normalized. The root is already resolved; the value is joined lexically (`..` collapses) and its
    last parts are not resolved, so a venv's bin/python stays the venv's (resolving it gives the base interpreter) and
    a path is the same one the code computed from its own resolved location before the workspace file."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise WorkspaceError(f"{src}: {key} must be a path, got {value!r}")
    try:
        return Path(os.path.normpath(root / Path(value).expanduser()))
    except (RuntimeError, ValueError):        # `~name` for an account that does not exist
        raise WorkspaceError(f"{src}: {key}: no home folder for {value.split('/')[0]!r}") from None


def _paths(root: Path, value, key: str, src: str = FILE) -> tuple[Path, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise WorkspaceError(f"{src}: {key} must be a list of paths, got {value!r}")
    return tuple(_path(root, v, key, src) for v in value)


def _mapping(data: dict, key: str, src: str = FILE) -> dict:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise WorkspaceError(f"{src}: {key} must be a mapping, got {value!r}")
    return value


def _str_map(data: dict, key: str, src: str = FILE) -> dict[str, str]:
    value = _mapping(data, key, src)
    bad = [k for k, v in value.items() if v is None or isinstance(v, (dict, list))]
    if bad:
        raise WorkspaceError(f"{src}: {key} must map a word to a text, got {bad[0]!r}: {value[bad[0]]!r}")
    return {str(k): str(v) for k, v in value.items()}


def _opt_str(data: dict, key: str, src: str = FILE) -> str | None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise WorkspaceError(f"{src}: {key} must be a text, got {value!r}")
    return value


def _rel_paths(data: dict, key: str, src: str = FILE) -> tuple[str, ...]:
    """A list of relative paths kept as written (each is resolved later, against a folder the reader picks); no
    absolute path and no `..`."""
    value = data.get(key)
    if value is None:
        return ()
    bad = WorkspaceError(f"{src}: {key} must be a list of relative paths, got {value!r}")
    if not isinstance(value, list):
        raise bad
    for v in value:
        if not isinstance(v, str) or not v.strip() or v.startswith(("/", "~")) or ".." in Path(v).parts:
            raise bad
    return tuple(value)


def _path_map(root: Path, data: dict, key: str, src: str = FILE) -> dict[str, Path]:
    """A map from a name to a path, each resolved against `root` (the folder of the file that declares it)."""
    return {str(k): _path(root, v, f"{key}.{k}", src) for k, v in _mapping(data, key, src).items()}


def _git(data: dict) -> dict:
    git = {"sync": "manual", **_mapping(data, "git")}
    if git["sync"] not in GIT_SYNC:
        raise WorkspaceError(f"{FILE}: git.sync must be manual or auto, got {git['sync']!r}")
    return git


def _team_documents(data: dict) -> tuple[str, ...] | str:
    """`team_documents:` a list of document names, or `all`; absent means none (the M2 default)."""
    value = data.get("team_documents")
    if value is None:
        return ()
    if value == "all":
        return "all"
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise WorkspaceError(f"{FILE}: team_documents must be a list of document names or `all`, got {value!r}")
    return tuple(value)


def _publish(data: dict) -> dict:
    """`publish:` {agents_live: true|false}; absent means agents may publish live (live_gate.agents_live)."""
    value = _mapping(data, "publish")
    unknown = sorted(set(value) - {"agents_live"}, key=str)     # key=str: YAML keys may be numbers
    if unknown:
        raise WorkspaceError(f"{FILE}: publish: unknown keys {unknown} (known: agents_live)")
    if "agents_live" in value and not isinstance(value["agents_live"], bool):
        raise WorkspaceError(f"{FILE}: publish.agents_live must be true or false, got {value['agents_live']!r}")
    return dict(value)


def _notify(data: dict) -> tuple:
    from dockitchen import notify
    return notify.rules_from(data.get("notify"))


def _from_mapping(root: Path, data: dict) -> Settings:
    pack, org = None, None
    if data.get("org") is not None:
        from dockitchen import orgpack
        org = orgpack.spec_from(data["org"], root)
        pack = orgpack.load(org)
    has = lambda k: pack is None or data.get(k) is not None    # noqa: E731  the workspace sets k (or there is no pack)
    one = lambda k, mine: mine if has(k) else getattr(pack, k)  # noqa: E731  scalars, paths, lists: the workspace wins
    each = lambda k, mine: mine if pack is None else {**getattr(pack, k), **mine}  # noqa: E731  maps: per entry
    opt = lambda k: None if data.get(k) is None else _path(root, data[k], k)  # noqa: E731
    venvs = data.get("venvs") or {}
    if not isinstance(venvs, dict):
        raise WorkspaceError(f"{FILE}: venvs must map a name to a python path, got {venvs!r}")
    return Settings(
        root=root,
        docs=_path(root, data.get("docs") or "docs", "docs"),
        state=_path(root, data.get("state") or ".dockitchen", "state"),
        actions=one("actions", opt("actions")),
        site_repo=opt("site_repo"),
        plugin_deps=one("plugin_deps", _paths(root, data.get("plugin_deps"), "plugin_deps")),
        plugin_pythonpath=one("plugin_pythonpath", _paths(root, data.get("plugin_pythonpath"), "plugin_pythonpath")),
        venvs={str(k): _path(root, v, f"venvs.{k}") for k, v in venvs.items()},
        agent_rules=one("agent_rules", opt("agent_rules")),
        instructions=one("instructions", opt("instructions")),
        templates=opt("templates"),
        personas=opt("personas"),
        destinations=opt("destinations"),
        requires=_opt_str(data, "requires"),
        upgrade_hint=_opt_str(data, "upgrade_hint"),
        defaults=each("defaults", _mapping(data, "defaults")),
        audiences=each("audiences", _mapping(data, "audiences")),
        legacy_kinds=each("legacy_kinds", _mapping(data, "legacy_kinds")),
        publish_labels=each("publish_labels", _str_map(data, "publish_labels")),
        reviewer_labels=each("reviewer_labels", _str_map(data, "reviewer_labels")),
        title_words=each("title_words", _str_map(data, "title_words")),
        site_repo_url=one("site_repo_url", _opt_str(data, "site_repo_url")),
        procedures=each("procedures", _path_map(root, data, "procedures")),
        git=_git(data),
        extra={k: v for k, v in data.items() if k not in KEYS},
        publishers=each("publishers", _path_map(root, data, "publishers")),
        plugins=each("plugins", _path_map(root, data, "plugins")),
        pack_plugins={} if pack is None else dict(pack.plugins),
        include_labels=each("include_labels", _str_map(data, "include_labels")),
        library_title=one("library_title", _opt_str(data, "library_title")),
        kind_accent=one("kind_accent", _opt_str(data, "kind_accent")),
        site_hero_script=one("site_hero_script", _opt_str(data, "site_hero_script")),
        publisher_kinds=each("publisher_kinds", _str_map(data, "publisher_kinds")),
        voice_references=one("voice_references", _rel_paths(data, "voice_references")),
        org=org,
        org_root=None if pack is None else pack.root,
        notify=_notify(data),
        team_documents=_team_documents(data),
        publish=_publish(data),
    )


@functools.cache
def _load(root: Path) -> Settings:
    import yaml
    f = root / FILE
    try:
        data = memo.safe_load(f.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise WorkspaceError(f"{f}: {e}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise WorkspaceError(f"{f}: expected a mapping of keys to values")
    return _from_mapping(root, data)


ENV_SITE_REPO = "DOCKITCHEN_SITE_REPO"      # a server's own site clone (its config's publish.site_repo; sitepush.py)


_WARNED: set = set()        # (root, sentence) already warned in this process
_CHECKED: dict = {}         # id() -> weakref of the loaded settings already checked (Settings is not hashable)


def _warn_clashes(s: Settings) -> None:
    """Warn once per process for each `publishers:` or `plugins:` entry named like a built-in (registry.builtin_clashes):
    it is never used, and saying so when the workspace loads beats finding out at publish time. Never raises."""
    import weakref
    seen = _CHECKED.get(id(s))
    if not (s.publishers or s.plugins) or (seen is not None and seen() is s):
        return
    _CHECKED[id(s)] = weakref.ref(s)        # settings are cached per root (_load): each loaded one is checked once
    try:
        from dockitchen import jsonout
        from dockitchen.plugins import registry
        for line in registry.builtin_clashes(s):
            if (s.root, line) not in _WARNED:
                _WARNED.add((s.root, line))
                jsonout.warn(line)
    except Exception:  # noqa: BLE001 - a warning never stops a workspace from loading
        pass


def settings(root: Path | None = None) -> Settings:
    """The workspace's settings (cached per root). $DOCKITCHEN_SITE_REPO, which a server sets from its configuration
    for itself and its workers, replaces `site_repo`."""
    s = _load(workspace_root() if root is None else Path(root).resolve())
    _warn_clashes(s)
    site = (os.environ.get(ENV_SITE_REPO) or "").strip()
    if site and s.site_repo != Path(site).expanduser():
        import dataclasses
        s = dataclasses.replace(s, site_repo=Path(site).expanduser())
    return s


def current() -> Settings | None:
    """The workspace's settings, or None outside any workspace (callers then use their neutral defaults)."""
    try:
        return settings()
    except WorkspaceError:
        return None


def procedure(name: str) -> str | None:
    """One procedure file (`procedures.<name>`) as messages name it, relative to the workspace root; None when the
    workspace has none (the message then names no file)."""
    s = current()
    return s.procedure_paths().get(name) if s is not None else None


def meta_defaults() -> dict:
    """The meta-review settings before a template's review.meta: the engine's defaults overlaid with the
    workspace's `defaults.meta_review`. The model is the meta-review role's (backends.resolve_model: the user's
    `models.meta-review`, then `defaults.models.meta-review`, then `defaults.meta_review.model`, then the built-in)."""
    from dockitchen.backends import resolve_model
    out = {"persona": "judges/meta-reviewer", "model": None, "priorities": "", "max_picks": None, "auto": True}
    s = current()
    meta = (s.defaults.get("meta_review") if s is not None else None) or {}
    if not isinstance(meta, dict):
        raise WorkspaceError(f"{FILE}: defaults.meta_review must be a mapping, got {meta!r}")
    out.update(meta)
    out["model"] = resolve_model("meta-review")
    return out


_SPEC = re.compile(r"\A\s*(?:dockitchen\s*)?(>=|==)\s*(\d+)\.(\d+)\.(\d+)\s*\Z")


def requires_status(s: Settings, installed: str) -> dict:
    """{"spec", "ok", "message"}: does the installed dockitchen satisfy the workspace's `requires`? Only
    `>=X.Y.Z` and `==X.Y.Z` (optionally after `dockitchen`) are accepted; any other form is not ok."""
    spec = s.requires
    if spec is None:
        return {"spec": None, "ok": True, "message": ""}
    m = _SPEC.match(spec)
    if not m:
        return {"spec": spec, "ok": False,
                "message": f"{FILE}: requires must be dockitchen>=X.Y.Z or dockitchen==X.Y.Z, got {spec!r}"}
    op, want = m.group(1), tuple(int(x) for x in m.groups()[1:])
    h = re.match(r"(\d+)\.(\d+)\.(\d+)", installed)
    have = tuple(int(x) for x in h.groups()) if h else None
    ok = have is not None and (have >= want if op == ">=" else have == want)
    if ok:
        return {"spec": spec, "ok": True, "message": ""}
    msg = f"this workspace requires dockitchen{op}{'.'.join(map(str, want))}; installed {installed}."
    if s.upgrade_hint:
        msg += f" Upgrade: {s.upgrade_hint}"
    return {"spec": spec, "ok": False, "message": msg}


def check_requires(s: Settings, installed: str) -> None:
    """Raise WorkspaceError(message) when the installed version does not satisfy `requires`."""
    st = requires_status(s, installed)
    if not st["ok"]:
        raise WorkspaceError(st["message"])


def main(argv: list[str] | None = None) -> int:
    """`dockitchen workspace [--json]`: the workspace this command finds, and every path it resolves."""
    import argparse
    import json
    if argv and argv[0] in ("list", "add", "use", "remove"):
        from dockitchen import setup_cli
        return setup_cli.main(argv)
    ap = argparse.ArgumentParser(prog="dockitchen workspace", description="Show the workspace and its paths "
                                 "(or: list | add <name> [<path>] | use <name> | remove <name>)")
    ap.add_argument("--json", action="store_true", help="print the settings as JSON")
    a = ap.parse_args(argv)
    from dockitchen import __version__
    s = settings()
    data = {"version": __version__, **s.as_json(),           # the skill compares the version with its own
            "requires": requires_status(s, __version__)}     # reported even when it is not met
    if a.json:
        print(json.dumps(data, indent=1))
        return 0
    for k, v in data.items():
        if isinstance(v, dict):
            print(f"{k}:" + ("" if v else " {}"))
            for n, p in v.items():
                print(f"  {n}: {p}")
        elif isinstance(v, list):
            print(f"{k}: [{', '.join(v)}]")
        else:
            print(f"{k}: {v}")
    return 0
