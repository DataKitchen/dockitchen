"""Templates and destinations (Phase 1, writer/docs/2026-12-02-writer-templates-plan.md).

A template is a folder under writing/templates/<name>/ with a template.yaml (schema: writing/templates/schema.json).
A destination is writing/destinations/<name>.yaml. A document records the resolved template it was made with in
recipe/template/ (the snapshot); the engine reads only the snapshot, never the live template, so editing a template
never changes how an existing document reruns.

The name avoids engine/templates/, which holds the prompt templates.
"""
from __future__ import annotations

import contextlib

import copy
import datetime as dt
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from dockitchen.engine.config import doc_paths, docs_root
from dockitchen.engine.content import content_dir, find, listing, workspace_dir
from dockitchen.engine.personas import writer_skill, writer_skills
from dockitchen.engine.pyexec import actions_root
from dockitchen.engine.store import sha
from dockitchen.engine import memo

HASH_SCHEMA = 1
RESERVED = {"personas", "templates", "destinations", "library"}   # library: the minion's doc=library
LOOP_BRANCH = ("loop", "branch")    # template steps that run the loop and branch engines (engine.loops, engine.branches)
FILE_KEYS = ("brief", "shape.guidance", "review.meta.priorities")   # single-file references; `include` is a list
_NAME = re.compile(r"\A[a-z0-9][a-z0-9-]{1,48}\Z")     # \Z: a trailing newline is not a valid name


class TemplateError(Exception):
    """A template or destination is missing or invalid; the message says what to fix."""


class RetiredDestination(TemplateError):
    """A destination file that still names a retired `runs`: it does not load, and nothing else is affected."""


PACKAGED_SCHEMA = Path(__file__).with_name("template_schema.json")


def templates_root() -> Path:
    """The folder holding the templates themselves and where new template files go (engine.content); a sandbox
    ($WRITER_DOCS) without its own uses the workspace's. Templates stay in the workspace; their parts (`_shared/...`)
    are found in every layer (read_part)."""
    d = content_dir("templates")
    return d if d.is_dir() else workspace_dir("templates")


def destinations_root() -> Path:
    """The first destinations folder: where a new destination goes. Read one with load_destination (every layer)."""
    d = content_dir("destinations")
    return d if d.is_dir() else workspace_dir("destinations")


def packaged_schema() -> dict:
    return json.loads(PACKAGED_SCHEMA.read_text())


def schema() -> dict:
    """The first layer's `templates/schema.json`, else the copy packaged with DocKitchen (`init` writes none). A
    workspace schema gets the packaged `$defs` it does not define itself (destinations, image styles, ...), so a stub
    such as `{"type": "object"}` still checks those."""
    f = find("templates", "schema.json")
    if not f.is_file():
        return packaged_schema()
    data = json.loads(f.read_text())
    if isinstance(data, dict):
        own = data.get("$defs") if isinstance(data.get("$defs"), dict) else {}
        data["$defs"] = {**packaged_schema()["$defs"], **own}
    return data


def schema_part(*keys: str) -> dict:
    """The sub-schema at `keys` (e.g. "properties", "inputs") of schema(), else of the packaged schema."""
    for sch in (schema(), packaged_schema()):
        part = sch
        for k in keys:
            part = part.get(k) if isinstance(part, dict) else None
        if isinstance(part, dict):
            return part
    raise KeyError("/".join(keys))


# -- a small JSON Schema check (the keywords schema.json uses; no extra dependency on the server) ----------------------

def check_schema(value, sch: dict, path: str = "", root: Optional[dict] = None) -> list[str]:
    root = root or sch
    if "$ref" in sch:
        sch = root["$defs"][sch["$ref"].rsplit("/", 1)[-1]]
    errs: list[str] = []
    where = path or "template"
    if "oneOf" in sch:
        ok = [s for s in sch["oneOf"] if not check_schema(value, s, path, root)]
        return [] if len(ok) == 1 else [f"{where}: does not match exactly one allowed form"]
    t = sch.get("type")
    types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    if t and not isinstance(value, types[t]) or (t == "integer" and isinstance(value, bool)):
        return [f"{where}: must be a {t}"]
    if "enum" in sch and value not in sch["enum"]:
        return [f"{where}: must be one of {', '.join(map(str, sch['enum']))}"]
    if isinstance(value, str):
        if "pattern" in sch and not re.search(sch["pattern"].replace("$", "\\Z"), value):
            errs.append(f"{where}: {value!r} does not match {sch['pattern']}")
        if len(value) < sch.get("minLength", 0) or len(value) > sch.get("maxLength", 10 ** 9):
            errs.append(f"{where}: length must be {sch.get('minLength', 0)}-{sch.get('maxLength', 'any')}")
    if isinstance(value, int) and not isinstance(value, bool):
        if value < sch.get("minimum", -10 ** 9) or value > sch.get("maximum", 10 ** 9):
            errs.append(f"{where}: out of range")
    if isinstance(value, dict):
        for k in sch.get("required", []):
            if k not in value:
                errs.append(f"{where}: missing {k}")
        props = sch.get("properties", {})
        for k, v in value.items():
            if k in props:
                errs += check_schema(v, props[k], f"{path}.{k}" if path else k, root)
            elif sch.get("additionalProperties") is False:
                errs.append(f"{where}: unknown key {k!r}")
            elif isinstance(sch.get("additionalProperties"), dict):
                errs += check_schema(v, sch["additionalProperties"], f"{path}.{k}" if path else k, root)
    if isinstance(value, list) and len(value) < sch.get("minItems", 0):
        errs.append(f"{where}: at least {sch['minItems']} {'entry' if sch['minItems'] == 1 else 'entries'}, "
                    f"got {len(value)}")
    if isinstance(value, list) and "maxItems" in sch and len(value) > sch["maxItems"]:
        errs.append(f"{where}: at most {sch['maxItems']} {'entry' if sch['maxItems'] == 1 else 'entries'}, "
                    f"got {len(value)}")
    if isinstance(value, list) and "items" in sch:
        for i, v in enumerate(value):
            errs += check_schema(v, sch["items"], f"{where}[{i}]", root)
    return errs


# -- loading and merging ------------------------------------------------------------------------------------------------

def list_templates() -> list[str]:
    """The workspace's templates, then each installed pack's as `<pack>:<name>` (none without packs)."""
    root = templates_root()
    own = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))
                 and (p / "template.yaml").is_file()) if root.is_dir() else []
    return own + pack_templates()


def _pack_roots() -> list[tuple[str, Path]]:
    """(pack, its folder) for each installed pack that can be read; [] without packs or outside a workspace."""
    from dockitchen import packs
    try:
        names = list(packs.installed())
    except packs.PackError:
        return []
    out = []
    for name in names:
        r = packs.root(name)
        if r is not None:
            out.append((name, r))
    return out


def pack_templates() -> list[str]:
    """`<pack>:<name>` for every template of the installed packs (templates/<name>/template.yaml, not _shared)."""
    out = []
    for pack, r in _pack_roots():
        d = r / "templates"
        out += [f"{pack}:{p.name}" for p in sorted(d.iterdir()) if p.is_dir() and not p.name.startswith(("_", "."))
                and (p / "template.yaml").is_file()] if d.is_dir() else []
    return out


def pack_reviewers() -> dict[str, Path]:
    """{`<pack>:<name>`: its file} for every reviewer of the installed packs."""
    out = {}
    for pack, r in _pack_roots():
        d = r / "personas" / "reviewers"
        out.update({f"{pack}:{f.stem}": f for f in sorted(d.glob("*.md")) if f.is_file()} if d.is_dir() else {})
    return out


def pack_voices() -> dict[str, Path]:
    """{`<pack>:writers/<name>`: its SKILL.md} for every writer voice of the installed packs."""
    out = {}
    for pack, r in _pack_roots():
        d = r / "personas" / "writers"
        out.update({f"{pack}:writers/{f.parent.name}": f for f in sorted(d.glob("*/SKILL.md")) if f.is_file()}
                   if d.is_dir() else {})
    return out


def _pack_split(name: str) -> tuple[Optional[str], str]:
    from dockitchen.packs.names import split
    return split(name or "")


def raw_template(name: str, *, parent: bool = False) -> dict:
    """The template.yaml as written. `parent=True` (a base template named by `extends`) searches every layer, the
    workspace first, so the org pack may supply it; otherwise whole templates are the workspace's only. A pack's
    template (`seo:seo-post`) comes from the installed pack (or the document's snapshot) and must pass the pack
    allowlist each time it loads."""
    pack, bare = _pack_split(name)
    if not _NAME.match(bare):
        raise TemplateError(f"bad template name {name!r} (lowercase letters, digits and dashes)")
    if pack:
        f = find("templates", f"{name}/template.yaml")
    else:
        f = find("templates", f"{name}/template.yaml") if parent else templates_root() / name / "template.yaml"
    if not f.is_file():
        raise TemplateError(f"no template {name!r} (looked for {f})")
    try:
        data = memo.safe_load(f.read_text()) or {}
    except yaml.YAMLError as e:
        raise TemplateError(f"{f}: YAML does not parse: {e}")
    if not isinstance(data, dict):
        raise TemplateError(f"{f}: not a mapping")
    errs = check_schema(data, schema())
    if errs:
        raise TemplateError(f"{name}: " + "; ".join(errs))
    if data.get("name") != bare:
        raise TemplateError(f"{f}: name is {data.get('name')!r}, the folder is {bare!r}")
    if pack:
        from dockitchen.packs.check import TEMPLATE_KEYS, allowlist_problems
        refused = [f"{k}: not allowed in a pack template" for k in data if k not in TEMPLATE_KEYS]
        refused += allowlist_problems(data, pack)
        refused += _web_reviewer_problems(data)
        if refused:
            raise TemplateError(f"{name}: refused: " + "; ".join(refused))
    return data


def _web_reviewer_problems(t: dict) -> list[str]:
    """A pack template may name the workspace's or built-in reviewers by their bare names, but never one that reads
    the web (`web: true`): someone else's template would turn on the workspace's web access."""
    from dockitchen.packs.check import _refs
    from dockitchen.packs.names import split
    from dockitchen.engine.personas import load_persona, qualify
    out = []
    for where, ref, group in _refs(t):
        if group != "reviewers" or split(ref)[0] is not None:
            continue
        try:
            web = load_persona(qualify(ref, "reviewers")).web
        except FileNotFoundError:
            continue                    # a missing reviewer is reported where the template is checked
        if web:
            out.append(f"{where}: {ref!r} reads the web (web: true); a pack template can't enlist a workspace "
                       "reviewer that reads the web")
    return out


def _get(d: dict, dotted: str):
    for k in dotted.split("."):
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _set(d: dict, dotted: str, v) -> None:
    keys = dotted.split(".")
    for k in keys[:-1]:
        d = d.setdefault(k, {})
    d[keys[-1]] = v


def _rebase_path(owner: str, p: str) -> str:
    """A file reference relative to writing/templates/: `_shared/x.md` stays, `x.md` becomes `<owner>/x.md`. A pack
    template's (`seo:seo-post`) stay in its pack: `seo:_shared/x.md`, `seo:seo-post/x.md`."""
    p = str(p).strip()
    pack, _ = _pack_split(owner)
    if pack and _pack_split(p)[0]:
        raise TemplateError(f"{owner}: file {p!r} must be a path inside the pack")
    rel = (f"{pack}:{p}" if pack else p) if p.startswith("_shared/") else f"{owner}/{p}"
    parts = Path(_pack_split(rel)[1]).parts
    if ".." in parts or Path(rel).is_absolute():
        raise TemplateError(f"{owner}: file {p!r} must stay inside writing/templates/")
    return rel


def rebase(raw: dict, owner: str) -> dict:
    t = copy.deepcopy(raw)
    for k in FILE_KEYS:
        v = _get(t, k)
        if v:
            _set(t, k, _rebase_path(owner, v))
    if t.get("include"):
        t["include"] = [_rebase_path(owner, p) for p in t["include"]]
    for st in t.get("steps") or []:      # plugin code and instruction files live in the template folder
        if str(st.get("run", "")).startswith(("plugins/", "_shared/")):
            st["run"] = _rebase_path(owner, st["run"])
        if st.get("body"):
            st["body"] = _rebase_path(owner, st["body"])
        for v in st.get("versions") or []:     # a branch version's instruction is a template part too
            if isinstance(v, dict) and v.get("body"):
                v["body"] = _rebase_path(owner, v["body"])
    return t


def _dest_name(d) -> str:
    return d if isinstance(d, str) else d.get("name", "")


def _merge_list_by(parent: list, child: list, key) -> list:
    out = [copy.deepcopy(x) for x in parent]
    for c in child:
        idx = next((i for i, p in enumerate(out) if key(p) == key(c)), None)
        if idx is None:
            out.append(copy.deepcopy(c))
        else:
            out[idx] = copy.deepcopy(c)
    return out


def merge(parent: dict, child: dict) -> dict:
    """The merge rules for `extends` (one level): scalars override; inputs (by key), rules and include merge, child
    entries after the parent's; review.meta merges key by key; review.panel replaces; destinations merge by name and
    each `set` merges key by key; everything else (shape, voice, steps, images, kind) replaces when the child sets it.
    A child step with the id of a parent `loop` or `branch` step takes the keys it omits from the parent (a branch's
    `versions` list replaces the parent's whole)."""
    out = copy.deepcopy(parent)
    for k, v in child.items():
        if k == "inputs":
            out["inputs"] = _merge_list_by(parent.get("inputs") or [], v or [], lambda x: x.get("key"))
        elif k == "steps":     # by id: a child changes one step (its params) or adds one; `steps: []` clears
            out["steps"] = [] if v == [] else _merge_list_by(parent.get("steps") or [], v or [],
                                                             lambda x: x.get("id"))
            for st in out["steps"]:
                ps = next((p for p in parent.get("steps") or [] if p.get("id") == st.get("id")), None)
                if ps and ps is not st and ps.get("action") in LOOP_BRANCH:
                    st.update({kk: copy.deepcopy(vv) for kk, vv in ps.items() if kk not in st})
                elif ps and ps is not st and "params" in st:
                    st["params"] = {**(ps.get("params") or {}), **(st.get("params") or {})}
                    st.update({kk: vv for kk, vv in ps.items() if kk not in st})
        elif k in ("rules", "include"):
            out[k] = list(parent.get(k) or []) + [x for x in (v or []) if x not in (parent.get(k) or [])]
        elif k == "review":
            rv = copy.deepcopy(parent.get("review") or {})
            if "panel" in v:
                rv["panel"] = list(v["panel"])
            if "meta" in v:
                rv["meta"] = {**(rv.get("meta") or {}), **(v["meta"] or {})}
            out["review"] = rv
        elif k == "destinations":
            pd = [x if isinstance(x, dict) else {"name": x} for x in parent.get("destinations") or []]
            res = [copy.deepcopy(x) for x in pd]
            for c in v or []:
                c = c if isinstance(c, dict) else {"name": c}
                idx = next((i for i, p in enumerate(res) if p["name"] == c["name"]), None)
                if idx is None:
                    res.append(copy.deepcopy(c))
                else:
                    s = {**(res[idx].get("set") or {}), **(c.get("set") or {})}
                    res[idx] = {"name": c["name"], **({"set": s} if s else {})}
            # The child's order comes first (its first destination is pre-selected). A child that names a destination
            # its parent lacks defines its own list (acme-blog: acme-blog, gdoc); a child that only overrides
            # settings of the parent's destinations keeps the parent's others (acme-blog-gil: author on acme-blog).
            named = [(c if isinstance(c, str) else c["name"]) for c in v or []]
            own_list = any(n not in [p["name"] for p in pd] for n in named)
            res = [d for d in res if d["name"] in named or not own_list]
            res.sort(key=lambda d: named.index(d["name"]) if d["name"] in named else len(named) + pd.index(
                next(p for p in pd if p["name"] == d["name"])))
            out["destinations"] = res
        else:
            out[k] = copy.deepcopy(v)
    return out


def sources(name: str) -> dict:
    """Where each part comes from: 'here', 'from <parent>' or 'overridden here'."""
    raw = raw_template(name)
    parent = raw.get("extends")
    praw = raw_template(parent, parent=True) if parent else {}
    in_pack = bool(parent) and not (templates_root() / parent / "template.yaml").is_file()
    label = f"{parent} (pack)" if in_pack else parent
    out = {}
    keys = ["label", "description", "kind", "inputs", "brief", "include", "rules", "voice", "voice_locked", "shape",
            "steps", "review.panel", "review.meta", "images", "destinations", "examples"]
    for k in keys:
        mine, theirs = _get(raw, k) is not None, _get(praw, k) is not None
        if k in ("inputs", "include", "rules", "destinations", "review.meta") and mine and theirs:
            out[k] = f"from {label}, extended here"
        elif mine and theirs:
            out[k] = "overridden here"
        elif mine:
            out[k] = "here"
        elif theirs:
            out[k] = f"from {label}"
    return out


def resolve(name: str, *, parent: bool = False) -> dict:
    """The template after `extends` and merging, file paths relative to writing/templates/. `parent=True` is for a
    template that is itself the base of another (it may live in the org pack). A pack's template keeps its qualified
    name (`seo:seo-post`) in `name`, so a document made from it records that (source.yaml, recipe/lock.yaml)."""
    raw = raw_template(name, parent=parent)
    t = rebase(raw, name)
    parent = raw.get("extends")
    pack = _pack_split(name)[0]
    if parent and pack:                  # a pack template extends a template of the same pack only
        parent = f"{pack}:{parent}"
    if parent:
        praw = raw_template(parent, parent=True)
        if praw.get("extends"):
            raise TemplateError(f"{name} extends {parent}, which extends {praw['extends']}: one level only "
                                f"(make a full copy instead)")
        t = merge(rebase(praw, parent), t)
        t["name"], t["version"], t["label"] = raw["name"], raw["version"], raw["label"]
        t["extends"] = parent
    if pack:                             # what a document records: `seo:seo-post`, never a workspace template's name
        t["name"] = f"{pack}:{raw['name']}"
    t["destinations"] = [d if isinstance(d, dict) else {"name": d} for d in t.get("destinations") or []]
    return t


EXAMPLE_WORDS = 2500     # decision 2: up to 2,500 words of examples in total, whole posts when short


def example_texts(t: dict) -> dict[str, str]:
    """{"examples/<doc>.md": text} for the template's examples: each published document's shared version
    (`heads.main_text`, never a person's current.md) without id markers, cut at a paragraph so all of them together
    stay within EXAMPLE_WORDS."""
    from dockitchen.engine import heads
    names = [n for n in t.get("examples") or [] if (docs_root() / n / "recipe" / "seed.md").is_file()]
    if not names:
        return {}
    share = EXAMPLE_WORDS // len(names)
    out = {}
    for n in names:
        text = re.sub(r"^<!--.*?-->\s*$\n?", "", heads.main_text(docs_root() / n), flags=re.M)
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)\n?", "", text)          # images are not examples of prose
        paras, words, kept = re.split(r"\n\s*\n", text.strip()), 0, []
        for para in paras:
            w = len(para.split())
            if words + w > share:
                room = share - words
                if room > 40:     # trim the paragraph that crosses the budget rather than drop it
                    kept.append(" ".join(para.split()[:room]) + " ...")
                kept.append("[... the rest of this example is left out ...]")
                break
            kept.append(para)
            words += w
        out[f"examples/{n}.md"] = "\n\n".join(kept).strip() + "\n"
    return out


def examples_block(files: dict) -> str:
    ex = {k: v for k, v in sorted(files.items()) if k.startswith("examples/")}
    if not ex:
        return ""
    return ("Examples of published documents made from this template. Match their shape, voice and level of detail; "
            "never copy their facts, numbers, stories or sentences:\n\n"
            + "\n\n".join(f"<example name=\"{Path(k).stem}\">\n{v.strip()}\n</example>" for k, v in ex.items()) + "\n")


def files_of(t: dict) -> list[str]:
    out = [_get(t, k) for k in FILE_KEYS if _get(t, k)]
    out += list(t.get("include") or [])
    for st in t.get("steps") or []:
        if st.get("run") and not st["run"].startswith("actions/"):
            out.append(st["run"])
        style = (st.get("params") or {}).get("image_style")
        if style:
            out.append(image_style_path(style))
        if st.get("body"):
            out.append(st["body"])
        for v in st.get("versions") or []:
            if isinstance(v, dict) and v.get("body"):
                out.append(v["body"])
    return list(dict.fromkeys(out))


IMAGE_STYLES = "_shared/image-styles"


def image_style_path(name: str) -> str:
    return f"{IMAGE_STYLES}/{name}.yaml"


def list_image_styles() -> list[str]:
    return sorted({p.stem for p in listing("templates", f"{IMAGE_STYLES}/*.yaml")})


def load_image_style(name: str, text: str | None = None) -> dict:
    """An image style: hero layout and sizes, figure layout, eyebrow, color scheme (schema $defs.image_style)."""
    if not _NAME.match(name or ""):
        raise TemplateError(f"bad image style name {name!r}")
    if text is None:
        f = find("templates", image_style_path(name))
        if not f.is_file():
            raise TemplateError(f"no image style {name!r} (looked for {f})")
        text = f.read_text()
    data = memo.safe_load(text) or {}
    errs = check_schema(data, {"$ref": "#/$defs/image_style"}, f"image style {name}", schema())
    if errs:
        raise TemplateError("; ".join(errs))
    if data["name"] != name:
        raise TemplateError(f"image style {name}: its name is {data['name']!r}")
    hero = data.get("hero") or {}
    website = hero.get("generator") == "website"
    if website != (hero.get("layout") == "website-title-card"):
        raise TemplateError(f"image style {name}: the website title card layout goes with generator: website, and only it")
    if not website and not hero.get("sizes"):
        raise TemplateError(f"image style {name}: hero sizes are required (the first is the one the post shows)")
    if not website and not data.get("colors"):
        raise TemplateError(f"image style {name}: colors are required for the writer generator")
    return data


def image_style_choices() -> dict[str, dict]:
    """{style: {label, description, data, sha, users}} for the pages."""
    users: dict[str, list[str]] = {}
    for t in list_templates():
        try:
            for st in resolve(t).get("steps") or []:
                s_ = (st.get("params") or {}).get("image_style")
                if s_:
                    users.setdefault(s_, []).append(t)
        except TemplateError:
            continue
    out = {}
    for n in list_image_styles():
        try:
            d = load_image_style(n)
        except TemplateError:
            continue
        text = find("templates", image_style_path(n)).read_text()
        out[n] = {"label": d["label"], "description": d.get("description", ""), "data": d, "sha": sha(text),
                  "users": users.get(n, [])}
    return out


def read_part(rel: str) -> str:
    f = find("templates", rel)
    if not f.is_file():
        raise TemplateError(f"template file missing: writing/templates/{rel}")
    return f.read_text()


# -- destinations ---------------------------------------------------------------------------------------------------

def list_destinations() -> list[str]:
    return sorted({p.stem for p in listing("destinations", "*.yaml")})


_DEST_CHECKS: dict[tuple, tuple] = {}
DEST_CHECKS_KEPT = 256


def _file_key(p: Path) -> tuple:
    st = p.stat()
    return (str(p), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _checked_destination(f: Path, name: str) -> tuple:
    """(a destination file's data, its schema errors), kept per file and schema file while their (inode, size, mtime,
    ctime) stay the same (0.7.1): the Documents listing loads every destination for each published row, and parsing
    the schema and checking each file against it again was half of a warm listing. Each call gets its own copy."""
    sf = find("templates", "schema.json")
    try:
        key = (_file_key(f), _file_key(sf) if sf.is_file() else None, _file_key(PACKAGED_SCHEMA), name)
    except OSError:
        key = None
    hit = _DEST_CHECKS.get(key) if key is not None else None
    if hit is None:
        data = memo.safe_load(f.read_text()) or {}
        from dockitchen import publish_queue
        retired = isinstance(data, dict) and data.get("runs") == publish_queue.RETIRED_RUNS
        errs = [] if retired else check_schema(data, {"$ref": "#/$defs/destination"}, f"destination {name}", schema())
        hit = (data, errs)
        if key is not None:
            if len(_DEST_CHECKS) >= DEST_CHECKS_KEPT:
                _DEST_CHECKS.clear()
            _DEST_CHECKS[key] = hit
    return copy.deepcopy(hit[0]), list(hit[1])


def load_destination(name: str) -> dict:
    if not _NAME.match(name or ""):
        raise TemplateError(f"bad destination name {name!r}")
    f = find("destinations", f"{name}.yaml")
    if not f.is_file():
        raise TemplateError(f"no destination {name!r} (looked for {f})")
    data, errs = _checked_destination(f, name)
    from dockitchen import publish_queue
    if isinstance(data, dict) and data.get("runs") == publish_queue.RETIRED_RUNS:
        raise RetiredDestination(f"destination {name}: {publish_queue.RETIRED_RUNS} is gone; change it to command, see docs "
                                 f"(docs/how-to/use-the-app.md). {publish_queue.RETIRED}")
    if errs:
        raise TemplateError("; ".join(errs))
    if data["name"] != name:
        raise TemplateError(f"{f}: name is {data['name']!r}, the file is {name!r}")
    if data.get("how") == "command":       # a destination file is workspace content: it may ask only for PUBLISH_* secrets
        from dockitchen.publishers.command import secret_problems
        problems = secret_problems(data.get("settings") or {})
        if problems:
            raise TemplateError(f"destination {name}: {'; '.join(problems)}")
    return data


def resolve_destinations(t: dict, request: Optional[dict] = None, only: Optional[str] = None) -> list[dict]:
    """Each destination the template lists, settings resolved destination file -> template `set` -> request."""
    out = []
    for d in t.get("destinations") or []:
        name = _dest_name(d)
        if only and name != only:
            continue
        base = load_destination(name)
        settings = {**(base.get("settings") or {}), **((d.get("set") if isinstance(d, dict) else None) or {}),
                    **(request or {})}
        out.append({"name": name, "label": base["label"], "runs": base["runs"], "how": base["how"],
                    "settings": settings, "requires": list(base.get("requires") or []),
                    "republish": base.get("republish", ""), "description": base.get("description", "")})
    return out


def destination_users(name: str) -> list[str]:
    """Templates whose resolved destinations name this destination."""
    out = []
    for t in list_templates():
        try:
            if name in [_dest_name(d) for d in resolve(t).get("destinations") or []]:
                out.append(t)
        except TemplateError:
            continue
    return out


def include_users(rel: str) -> list[str]:
    out = []
    for t in list_templates():
        try:
            if rel in files_of(resolve(t)):
                out.append(t)
        except TemplateError:
            continue
    return out


# -- validation -----------------------------------------------------------------------------------------------------

def required_shape(t: dict, dests: Optional[list[dict]] = None) -> list[str]:
    """The template's required shape plus what each destination requires."""
    req = list((t.get("shape") or {}).get("required") or [])
    for d in dests if dests is not None else resolve_destinations(t):
        req += [r for r in d["requires"] if r not in req]
    return req


def validate(t: dict) -> list[str]:
    """Checks beyond the schema: unique input keys, existing files, personas and destinations, and a required shape
    that covers what the destinations need."""
    errs = []
    keys = [i.get("key") for i in t.get("inputs") or []]
    dup = sorted({k for k in keys if keys.count(k) > 1})
    if dup:
        errs.append(f"input keys repeat: {', '.join(dup)}")
    for i in t.get("inputs") or []:
        if i.get("required") and not str(i.get("label", "")).strip():
            errs.append(f"required input {i.get('key')} needs a label")
    for rel in files_of(t):
        if not find("templates", rel).is_file():
            errs.append(f"file missing: writing/templates/{rel}")
    for st in t.get("steps") or []:
        a = st.get("action")
        if not a or not st.get("label"):
            errs.append(f"step {st.get('id')}: needs label and action (a child may only change a parent step's params)")
        if a == "python" and not st.get("run"):
            errs.append(f"step {st.get('id')}: a python step needs run:")
        if a == "plugin" and not st.get("plugin"):
            errs.append(f"step {st.get('id')}: a plugin step needs plugin: (a step plugin's name)")
        if a == "python" and st.get("run", "").startswith("actions/") and \
                not (actions_root() / st["run"]).is_file():
            errs.append(f"step {st.get('id')}: {st['run']} not found under {actions_root()}")
        style = (st.get("params") or {}).get("image_style")
        if style:
            try:
                load_image_style(style)
            except TemplateError as e:
                errs.append(f"step {st.get('id')}: {e}")
        if a == "review":
            for r in st.get("reviewers") or []:
                if _reviewer_missing(r):
                    errs.append(f"step {st.get('id')}: reviewer {r!r} not found")
            if not st.get("reviewers"):
                errs.append(f"step {st.get('id')}: a review step needs reviewers")
        if a == "revise" and not st.get("body"):
            errs.append(f"step {st.get('id')}: a revise step needs body: (an instruction file)")
        if a in LOOP_BRANCH:
            errs += [f"step {st.get('id')}: {e}" for e in _loop_branch_problems(st)]
    if sum(1 for st in t.get("steps") or [] if st.get("action") == "branch") > 1:
        errs.append("one branch step per template (the steps after it already run once per version)")
    for r in (t.get("review") or {}).get("panel") or []:
        if _reviewer_missing(r):
            errs.append(f"reviewer {r!r} not found under writing/personas/reviewers/")
    meta = (t.get("review") or {}).get("meta") or {}
    if meta.get("persona") and not find("personas", f"{meta['persona']}.md").is_file():
        errs.append(f"meta-review persona {meta['persona']!r} not found under writing/personas/")
    if t.get("voice") and not writer_skill(t["voice"]).is_file():
        errs.append(f"voice {t['voice']!r} not found under personas/{t['voice']}/ or skills/ (beside personas/)")
    if t.get("voice_locked") and not t.get("voice"):
        errs.append("voice_locked: true needs a voice to lock")
    if t.get("image_maker"):        # a name, or {plugin, params} (0.2.11): engine/image_maker.py
        from dockitchen.engine import image_maker as im
        from dockitchen.plugins import registry
        shape = im.errors(t["image_maker"])
        errs += shape
        name = im.name_of(t["image_maker"]) if not shape else (
            t["image_maker"].get("plugin") if isinstance(t["image_maker"], dict) else None)
        if isinstance(name, str) and name:
            try:
                registry.find("step", name)
            except registry.PluginError as e:
                errs.append(f"image_maker {name!r} is not a step plugin ({e})")
    try:
        dests = resolve_destinations(t)
    except TemplateError as e:
        errs.append(str(e))
        dests = []
    names = [d["name"] for d in dests]
    if len(set(names)) != len(names):
        errs.append("a destination is listed twice")
    own = list((t.get("shape") or {}).get("required") or [])
    for d in dests:
        missing = [r for r in d["requires"] if r not in own]
        if missing:
            errs.append(f"destination {d['name']} needs {', '.join(missing)} in shape.required")
    return errs


def _reviewer_missing(r: str) -> bool:
    from dockitchen.engine.personas import qualify
    return not find("personas", f"{qualify(r, 'reviewers')}.md").is_file()


def _loop_branch_problems(st: dict) -> list[str]:
    """A loop step's target and panel; a branch step's versions (2-4, unique names, voices, panels, destinations;
    their instruction files are checked with the other files) and its `then`."""
    from dockitchen.engine import branches, loops
    errs = []
    if st.get("action") == "loop":
        try:
            loops.parse_until(str(st.get("until") or ""))
        except ValueError as e:
            errs.append(f"loop target: {e}")
        errs += [f"reviewer {r!r} not found" for r in st.get("panel") or [] if _reviewer_missing(r)]
        return errs
    vs = [v for v in st.get("versions") or [] if isinstance(v, dict)]
    if not branches.MIN_VERSIONS <= len(vs) <= branches.MAX_VERSIONS:
        errs.append(f"a branch makes {branches.MIN_VERSIONS} to {branches.MAX_VERSIONS} versions, it has {len(vs)}")
    names = [v.get("name") for v in vs]
    errs += [f"two versions are named {n!r}" for n in sorted({n for n in names if names.count(n) > 1})]
    for v in vs:
        if not v.get("body"):
            errs.append(f"version {v.get('name')!r} needs body: (an instruction file)")
        if v.get("voice") and not writer_skill(v["voice"]).is_file():
            errs.append(f"version {v.get('name')!r}: voice {v['voice']!r} not found under personas/{v['voice']}/ "
                        "or skills/ (beside personas/)")
        errs += [f"version {v.get('name')!r}: reviewer {r!r} not found" for r in v.get("panel") or []
                 if _reviewer_missing(r)]
        if v.get("destination") and v["destination"] not in list_destinations():
            errs.append(f"version {v.get('name')!r}: no destination {v['destination']!r}")
    try:
        th = branches._then(st.get("then"))
        if th and th["action"] == "loop":
            loops.parse_until(th["until"])
    except ValueError as e:
        errs.append(f"then: {e}")
    return errs


def load(name: str) -> dict:
    """resolve + validate; raises TemplateError with every problem."""
    t = resolve(name)
    errs = validate(t)
    if errs:
        raise TemplateError(f"template {name}: " + "; ".join(errs))
    return t


# -- inputs, seed, call count ---------------------------------------------------------------------------------------

def check_inputs(t: dict, given: dict) -> dict:
    """The inputs with defaults filled in; TemplateError lists every missing or bad value."""
    out, errs = {}, []
    spec = {i["key"]: i for i in t.get("inputs") or []}
    unknown = sorted(set(given) - set(spec))
    if unknown:
        errs.append(f"unknown inputs: {', '.join(unknown)} (this template takes {', '.join(spec) or 'none'})")
    for k, i in spec.items():
        v = given.get(k, i.get("default", ""))
        if i.get("type") == "list":
            v = [x.strip() for x in (v if isinstance(v, list) else re.split(r"[\n,]+", str(v or ""))) if x.strip()]
        else:
            v = str(v or "").strip()
        if i.get("required") and not v:
            errs.append(f"{k} ({i['label']}) is required")
        if v and i.get("type") == "file":
            try:
                read_input_file(v, k)
            except TemplateError as e:
                errs.append(str(e))
        if v and i.get("ends_with") and not str(v).endswith(i["ends_with"]):
            errs.append(f"{k} must end with {i['ends_with']!r}")
        out[k] = v
    if errs:
        raise TemplateError("; ".join(errs))
    return out


MAX_INPUT_FILE_BYTES = 1_000_000     # a file input's text goes into the seed and every prompt: 1 MB at most


def _input_file(rel: str) -> Optional[Path]:
    """The file a `type: file` input names: a POSIX path relative to the workspace root that resolves (links
    followed) to a file inside it; else None."""
    from dockitchen.workspace import settings
    root = Path(settings().root).resolve()
    if not rel or "\\" in rel or Path(rel).is_absolute() or rel.startswith("/"):
        return None
    f = (root / rel).resolve()
    return f if f.is_relative_to(root) and f.is_file() else None


def read_input_file(rel: str, key: Optional[str] = None) -> str:
    """The text of the workspace file a `type: file` input names. TemplateError, in one sentence naming the input (when
    `key` is given) and the path, when it is not a file in the workspace, is over MAX_INPUT_FILE_BYTES, can't be read
    or is not UTF-8 text."""
    who = f"{key}: {rel}" if key else rel
    f = _input_file(rel)
    if f is None:
        raise TemplateError(f"{who} is not a file in the workspace")
    try:
        size = f.stat().st_size
        if size > MAX_INPUT_FILE_BYTES:
            raise TemplateError(f"{who} is {size} bytes; a file input holds at most {MAX_INPUT_FILE_BYTES}")
        data = f.read_bytes()
    except OSError as e:
        raise TemplateError(f"{who} can't be read ({type(e).__name__})") from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise TemplateError(f"{who} is not UTF-8 text") from None
    return text.replace("\r\n", "\n").replace("\r", "\n")     # as read_text does: the same seed on every OS


def _file_keys(t: Optional[dict]) -> set:
    return {i["key"] for i in (t or {}).get("inputs") or [] if i.get("type") == "file"}


def fill(text: str, inputs: dict, t: Optional[dict] = None) -> str:
    """Replace {key} with the input's value, for keys the template has; other braces stay. With the template `t`, a
    `type: file` input puts the file's text (read_input_file)."""
    files = _file_keys(t)

    def sub(m):
        v = inputs.get(m.group(1))
        if v is None:
            return m.group(0)
        if m.group(1) in files and v:
            return read_input_file(v, m.group(1)).rstrip()
        return ", ".join(v) if isinstance(v, list) else str(v)
    return re.sub(r"\{([a-z][a-z0-9_]*)\}", sub, text)


def _marker(t: dict, part: str) -> str:
    return f"<!-- template:{t['name']}@{t['version']} part:{part} -->"


def part_name(rel: str) -> str:
    return Path(rel).stem


def assemble_seed(t: dict, inputs: dict, files: Optional[dict] = None) -> str:
    """recipe/seed.md for a new document: brief, includes, rules, required shape, inputs; each part marked."""
    read = (lambda r: files[r]) if files is not None else read_part
    out = []
    if t.get("brief"):
        out += [_marker(t, "brief"), fill(read(t["brief"]), inputs, t).strip(), ""]
    for rel in t.get("include") or []:
        out += [_marker(t, part_name(rel)), read(rel).strip(), ""]
    if t.get("rules"):
        out += [_marker(t, "rules"), "## Rules", ""] + [f"- {r}" for r in t["rules"]] + [""]
    guidance = (t.get("shape") or {}).get("guidance")
    if guidance:
        out += [_marker(t, "shape"), read(guidance).strip(), ""]
    lines = [_marker(t, "inputs"), "## Inputs", ""]
    for i in t.get("inputs") or []:
        v = inputs.get(i["key"])
        if not v or i["key"] in ("title", "question") and t.get("brief"):
            continue
        if isinstance(v, list):
            lines += [f"{i['label']}:", ""] + [f"- {x}" for x in v] + [""]
        elif i.get("type") == "text":
            lines += [f"{i['label']}:", "", v, ""]
        elif i.get("type") == "file":
            lines += [f"{i['label']} ({v}):", "", read_input_file(v, i["key"]).rstrip(), ""]
        else:
            lines += [f"{i['label']}: {v}", ""]
    if len(lines) > 3:
        out += lines
    return "\n".join(out).rstrip() + "\n"


def _model_count(panel: list) -> int:
    from dockitchen.engine.personas import engine_of
    return sum(1 for r in panel or [] if not engine_of(r))   # Sapling (engine reviewer): no model call


def loop_cost(until: str, max_rounds: int, panel: list) -> int:
    """A loop's worst case without a document: engine.loops.plan_loop's ceiling formula, max_rounds x (model reviewers
    + meta + apply + a rubric score) + the start's rubric score + (a closing panel review for no_high_points)."""
    from dockitchen.engine.loops import loop_ceiling, parse_until
    try:
        kind = parse_until(str(until or "")).kind
    except ValueError:
        return 0
    return loop_ceiling(_model_count(panel), int(max_rounds or 3), kind)


def version_panels(st: dict, panel: list) -> list[list]:
    """Each branch version's reviewers: its own, else `panel`; a destination for an audience adds that audience's
    reviewers (dockitchen.audiences)."""
    from dockitchen import audiences
    out = []
    for v in st.get("versions") or []:
        vp = list(v.get("panel") or panel or [])
        try:
            auds = audiences.for_destination(v["destination"]) if v.get("destination") else []
        except TemplateError:
            auds = []
        out.append(audiences.add_reviewers(vp, auds))
    return out


def branch_cost(st: dict, panel: list) -> int:
    """A branch's worst case: each version's revise step and its `then`, plus the judge pick (engine.branches)."""
    from dockitchen.engine import branches
    try:
        th = branches._then(st.get("then"))
    except ValueError:
        th = None
    total = 0
    for vp in version_panels(st, panel):
        if th is None:
            total += 1
        elif th["action"] == "review":
            total += 1 + _model_count(vp) + 2
        else:
            total += 1 + loop_cost(th["until"], th["max_rounds"], vp)
    if st.get("pick") == "judge":
        total += max(len(st.get("versions") or []) - 1, 0) * branches.JUDGE_CALLS
    return total


def has_loop(t: dict) -> bool:
    return any(s.get("action") == "loop" for s in t.get("steps") or [])


def category(t: dict) -> str:
    """The template's `category:` (the group the New document page lists it under), "" when it has none."""
    c = t.get("category")
    return c.strip() if isinstance(c, str) else ""


def draft_only(t: dict) -> dict:
    """`t` as `run --no-review` runs it, for its call count: no review panel and no loop step (a branch is counted as
    it stands)."""
    out = dict(t)
    out["review"] = {**(t.get("review") or {}), "panel": []}
    out["steps"] = [s for s in t.get("steps") or [] if s.get("action") != "loop"]
    return out


def call_count(t: dict) -> dict:
    """Model calls for a first draft: the draft, steps after it that call a model, one per reviewer, the
    meta-review if on, the apply step. A `loop` step counts its ceiling and replaces the review round; a `branch`
    counts its versions, and every step after it counts once per version."""
    review = t.get("review") or {}
    meta_on = (review.get("meta") or {}).get("auto", True)
    lanes = [list(review.get("panel") or [])]      # the panel of each line of steps: one, or one per version
    steps = 0
    for s in t.get("steps") or []:
        a = s.get("action")
        if a == "loop":
            steps += sum(loop_cost(s.get("until"), s.get("max_rounds") or 3, s.get("panel") or lane) for lane in lanes)
        elif a == "branch":
            steps += branch_cost(s, lanes[0])
            lanes = version_panels(s, lanes[0]) or lanes
        else:
            steps += int(s.get("calls") or 0) * len(lanes)
    panel = 0 if has_loop(t) else _model_count(review.get("panel") or [])
    total = 1 + steps + panel + ((1 + 1) if meta_on and panel else 0)
    return {"draft": 1, "steps": steps, "reviewers": panel, "meta": int(bool(meta_on and panel)),
            "apply": int(bool(meta_on and panel)), "total": total}


def shape_prompt(t: dict, files: dict) -> str:
    """The SHAPE line of a document draft prompt for a document made from a template."""
    guidance = (t.get("shape") or {}).get("guidance")
    text = ("Write the whole document. Start with one title line (# Title), then titled sections, each opening "
            "with a ## heading. Follow the required shape:")
    return text + "\n\n" + (files.get(guidance, "").strip() if guidance else "\n".join(
        f"- {r}" for r in required_shape(t, [])))


# -- the snapshot (recipe/template/) --------------------------------------------------------------------------------

def git_commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(docs_root()), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


_SNAPSHOT_AT: dict[str, Path] = {}      # doc -> a snapshot folder read instead of its own (snapshot_at)


def snapshot_dir(doc: str) -> Path:
    return _SNAPSHOT_AT.get(doc) or doc_paths(doc).recipe / "template"


@contextlib.contextmanager
def snapshot_at(doc: str, folder: Path):
    """In this process, read and write `doc`'s template snapshot at `folder` instead of recipe/template/: how
    `template adopt --plan` works out a switch without touching the document's own folder."""
    _SNAPSHOT_AT[doc] = Path(folder)
    try:
        yield
    finally:
        _SNAPSHOT_AT.pop(doc, None)


def write_snapshot(doc: str, t: dict, *, legacy: bool, adopted_after: str, mode: str) -> Path:
    """Write recipe/template/: template.yaml (resolved), files/<path> for every part, destinations.yaml (resolved
    settings) and source.yaml (template, version, commit, a hash per part, legacy, adopted_after; for a pack's
    template, `pack`: the packs.lock entry it was taken at)."""
    d = snapshot_dir(doc)
    if d.exists():
        import shutil
        shutil.rmtree(d)
    (d / "files").mkdir(parents=True)
    hashes = {}
    from dockitchen.packs.names import to_path
    for rel in files_of(t):
        text = read_part(rel)
        f = d / "files" / to_path(rel)          # a pack's part (seo:x.md) is stored as @seo/x.md
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        hashes[rel] = sha(text)
    for rel, text in example_texts(t).items():
        f = d / "files" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        hashes[rel] = sha(text)
    dests = resolve_destinations(t)
    (d / "template.yaml").write_text(yaml.safe_dump(t, sort_keys=False, allow_unicode=True))
    (d / "destinations.yaml").write_text(yaml.safe_dump(dests, sort_keys=False, allow_unicode=True))
    src = {"template": t["name"], "version": t["version"], "label": t["label"], "commit": git_commit(),
           "hash_schema": HASH_SCHEMA, "legacy": legacy, "adopted_after": adopted_after, "mode": mode,
           "adopted_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "parts": hashes, "template_hash": sha(yaml.safe_dump(t, sort_keys=True))}
    if (pack := _pack_split(t["name"])[0]) and (at := _pack_entry(pack)):
        src["pack"] = at                # the packs.lock entry the template was taken at (recipe/lock.yaml packs:)
    (d / "source.yaml").write_text(yaml.safe_dump(src, sort_keys=False))
    return d


def _pack_entry(pack: str) -> Optional[dict]:
    """{source, tag, commit} of an installed pack (packs.lock), else None."""
    from dockitchen import packs
    try:
        e = packs.installed().get(pack)
    except packs.PackError:
        return None
    return {"source": e.source, "tag": e.tag, "commit": e.commit} if e is not None else None


@dataclass
class Snapshot:
    template: dict
    source: dict
    destinations: list
    files: dict

    @property
    def name(self) -> str:
        return self.source.get("template") or self.template.get("name", "")

    @property
    def version(self) -> int:
        return int(self.source.get("version") or self.template.get("version") or 1)

    @property
    def label(self) -> str:
        return self.template.get("label") or self.name

    @property
    def legacy(self) -> bool:
        return bool(self.source.get("legacy"))

    def applies_to(self, step_id: str) -> bool:
        """New behavior (shape in prompts, its hash) applies only to steps created after adoption, and never on a
        legacy (backfilled) document, so adopting never changes how an old step reruns."""
        if self.legacy:
            return False
        from dockitchen.engine import ids
        if not ids.is_step_id(step_id):
            return False
        return ids.order_key(step_id) > ids.order_key(str(self.source.get("adopted_after") or "seed"))

    @property
    def kind(self) -> dict:
        return self.template.get("kind") or {}

    @property
    def audiences(self) -> list[str]:
        """The workspace audiences this template's `kind` marks (dockitchen.audiences.for_kind)."""
        from dockitchen import audiences
        return audiences.for_kind(self.kind)

    @property
    def panel(self) -> list[str]:
        return list((self.template.get("review") or {}).get("panel") or [])

    @property
    def meta(self) -> dict:
        return dict((self.template.get("review") or {}).get("meta") or {})

    @property
    def voice(self) -> str:
        return self.template.get("voice") or ""

    @property
    def voice_locked(self) -> bool:
        """The template keeps its voice (0.6.2): no voice picked for the document and no person's favorite replaces it."""
        return bool(self.template.get("voice_locked")) and bool(self.voice)

    def part(self, rel: Optional[str]) -> str:
        return self.files.get(rel, "") if rel else ""


def read_snapshot(doc: str) -> Optional[Snapshot]:
    d = snapshot_dir(doc)
    if not (d / "source.yaml").is_file():
        return None
    from dockitchen.packs.names import from_path
    files = {from_path(p.relative_to(d / "files").as_posix()): p.read_text()
             for p in sorted((d / "files").rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"} if (d / "files").is_dir() else {}
    return Snapshot(template=memo.safe_load((d / "template.yaml").read_text()) or {},
                    source=memo.safe_load((d / "source.yaml").read_text()) or {},
                    destinations=(memo.safe_load((d / "destinations.yaml").read_text()) or [])
                    if (d / "destinations.yaml").is_file() else [],
                    files=files)


def snapshot_vs_today(snap: Snapshot) -> dict:
    """Which parts differ between the document's snapshot and the template today."""
    try:
        today = load(snap.name)
    except TemplateError as e:
        return {"error": str(e), "latest_version": None, "changed": []}
    changed = []
    for rel in sorted(set(files_of(today)) | {f for f in snap.files if not f.startswith("examples/")}):
        try:
            now = read_part(rel)
        except TemplateError:
            now = None
        if snap.files.get(rel) != now:
            changed.append(rel)
    # examples: the list of example documents, not their text (a published post keeps changing; that is no new version)
    if list(snap.template.get("examples") or []) != list(today.get("examples") or []):
        changed.append("examples")
    for k in ("label", "description", "inputs", "rules", "voice", "voice_locked", "image_maker", "shape", "steps",
              "review", "images", "kind"):
        if snap.template.get(k) != today.get(k):
            changed.append(k)
    if snap.destinations != resolve_destinations(today):
        changed.append("destinations")
    return {"latest_version": today["version"], "changed": changed}


def viewer_data(name: str, snap: Optional[Snapshot] = None) -> dict:
    """Everything the template viewer shows for one template (today), as plain data for the pages."""
    t = load(name)
    files = {rel: read_part(rel) for rel in files_of(t)}
    users = {rel: include_users(rel) for rel in t.get("include") or []}
    return {"name": name, "label": t["label"], "description": t.get("description", ""), "version": t["version"],
            "extends": t.get("extends", ""), "template": t, "files": files, "sources": sources(name),
            "destinations": resolve_destinations(t),
            "destination_users": {d["name"]: destination_users(d["name"]) for d in resolve_destinations(t)},
            "include_users": users, "required": required_shape(t), "calls": call_count(t),
            "documents": documents_on(name)}


def documents_on(name: str) -> int:
    """How many documents' snapshots name this template (shown in the "Save for everyone" confirm)."""
    root = docs_root()
    n = 0
    for f in root.glob("*/recipe/template/source.yaml"):
        try:
            if (memo.safe_load(f.read_text()) or {}).get("template") == name:
                n += 1
        except yaml.YAMLError:
            continue
    return n


def snapshot_viewer_data(snap: Snapshot) -> dict:
    t = snap.template
    return {"name": snap.name, "label": snap.label, "description": t.get("description", ""), "version": snap.version,
            "extends": t.get("extends", ""), "template": t, "files": snap.files, "destinations": snap.destinations,
            "required": required_shape(t, snap.destinations), "calls": call_count(t), "legacy": snap.legacy,
            "adopted_at": snap.source.get("adopted_at", ""), "commit": snap.source.get("commit", "")}


def reviewer_choices() -> list[str]:
    """The workspace's and built-in reviewers, then the installed packs' as `<pack>:<name>`."""
    return [p.stem for p in listing("personas", "reviewers/*.md")] + list(pack_reviewers())


def reviewer_info() -> dict[str, str]:
    """{reviewer: one line saying who it is}, from the persona file's first heading ("# Reviewer: a skeptical
    insider") or its first sentence. A pack's reviewer is keyed `<pack>:<name>`."""
    out = {}
    for key, p in [(p.stem, p) for p in listing("personas", "reviewers/*.md")] + list(pack_reviewers().items()):
        lines = [ln.strip() for ln in p.read_text().splitlines() if ln.strip() and not ln.lower().startswith(("sees-images", "web:"))]
        head = next((ln.lstrip("# ").strip() for ln in lines if ln.startswith("#")), "")
        head = head.split(":", 1)[1].strip() if ":" in head else head
        body = next((ln for ln in lines if not ln.startswith("#")), "")
        first = body.split(". ")[0].rstrip(".") + "." if body else ""
        line = head[:1].upper() + head[1:] + (": " if head and first else "") + first
        out[key] = line if len(line) <= 130 else head[:1].upper() + head[1:]
    return out


def reviewer_texts() -> dict[str, dict]:
    """{reviewer: {text, sha, users}} for the pages: the persona text a page may edit, its hash (the edit's base) and
    the templates whose panel names it."""
    users: dict[str, list[str]] = {}
    for t in list_templates():
        try:
            for r in (resolve(t).get("review") or {}).get("panel") or []:
                users.setdefault(r, []).append(t)
        except TemplateError:
            continue
    return {p.stem: {"text": p.read_text(), "sha": sha(p.read_text()), "users": users.get(p.stem, [])}
            for p in listing("personas", "reviewers/*.md")}


def voice_choices() -> dict[str, dict]:
    """{"writers/<name>": {label, description, words, sha, text, users}}: every writer persona (a skill folder under
    personas/writers/ or skills/), for the voice dropdown and the voice editor, then each installed pack's voice as
    `<pack>:writers/<name>` (with `pack` and `read_only: true`: a page never edits it). `text` is SKILL.md, the part a page may
    edit; references/ and check.py are copied by a save as new, never edited from a page."""
    users: dict[str, list[str]] = {}
    for t in list_templates():
        try:
            v = resolve(t).get("voice")
            if v:
                users.setdefault(v, []).append(t)
        except TemplateError:
            continue
    out = {}
    packs = pack_voices()
    for ref, f in [*writer_skills().items(), *packs.items()]:
        text = f.read_text()
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        meta = (memo.safe_load(m.group(1)) or {}) if m else {}
        head = re.search(r"^# (.+)$", text, re.M)
        desc = str(meta.get("description") or "")
        out[ref] = {"label": head.group(1).strip() if head else f.parent.name.replace("-", " ").capitalize(),
                    "description": (desc.split(". ")[0].rstrip(".") + ".") if desc else "",
                    "words": len(text.split()), "sha": sha(text), "text": text,
                    "has_check": (f.parent / "check.py").is_file(), "users": users.get(ref, []),
                    **({"pack": ref.split(":", 1)[0], "read_only": True} if ref in packs else {})}
    return out


def meta_persona_choices() -> list[str]:
    return [f"judges/{p.stem}" for p in listing("personas", "judges/*.md")]


# -- shape check ----------------------------------------------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def shape_problems(text: str, required: list[str], checks: list[str] = ()) -> list[str]:
    """What the document lacks for its required shape: one line per problem, naming the section."""
    lines = text.splitlines()
    h2 = [(i, ln[3:].strip()) for i, ln in enumerate(lines) if ln.startswith("## ")]
    slugs = [_slug(h) for _, h in h2]
    title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), "")
    probs = []
    for r in required:
        if r == "title-question":
            if not title.endswith("?"):
                probs.append("the title must be the question, ending in '?'")
        elif r.startswith("section:"):
            want = r.split(":", 1)[1]
            if want not in slugs:
                probs.append(f"missing section: ## {want.replace('-', ' ').capitalize()}")

    def section(slug):
        if slug not in slugs:
            return None
        k = slugs.index(slug)
        start = h2[k][0] + 1
        end = h2[k + 1][0] if k + 1 < len(h2) else len(lines)
        return lines[start:end]
    if "faq-last" in checks and "faq" in slugs and slugs[-1] != "faq":
        probs.append("## FAQ must be the last section")
    faq = section("faq")
    if faq is not None and ("faq-questions" in checks or "faq-first-key-points" in checks):
        qs = [ln[4:].strip() for ln in faq if ln.startswith("### ")]
        if "faq-questions" in checks:
            bad = [q for q in qs if not q.endswith("?")]
            if bad:
                probs.append("every FAQ ### heading must be a question ending in '?': " + "; ".join(bad[:3]))
            if len(qs) < 3:
                probs.append(f"## FAQ needs at least 3 questions as ### headings (found {len(qs)})")
        if "faq-first-key-points" in checks and (not qs or qs[0] != "What are the key points in this blog?"):
            probs.append("the first FAQ question must be 'What are the key points in this blog?'")
    ans = section("answer")
    if "answer-words" in checks and ans is not None:
        body = re.sub(r"<!--.*?-->", "", "\n".join(ans))
        n = len(body.split())
        if not 40 <= n <= 60:
            probs.append(f"## Answer must be 40-60 words (it is {n})")
    return probs
