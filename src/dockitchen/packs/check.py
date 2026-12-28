"""The allowlist: what a pack may hold. Only what is listed here loads; everything else is refused, never asked about.

Files (paths relative to the pack's root):

    dockitchen.pack.yaml                   the pack file (manifest.py)
    LICENSE, *.md                          at the root: README.md, CHANGELOG.md ...
    personas/<group>/<name>.md             group: reviewers, judges, rubrics, illustrators
    personas/writers/<name>/SKILL.md       a writer voice, and any *.md beside it (its references)
    templates/<name>/template.yaml         a template, and any *.md in its folder (its parts)
    templates/_shared/**/*.md              parts the pack's templates share

A path with a part starting with a dot (`.github/`, `.gitignore`) is ignored: never read, never written. Anything else
(a script, an image, a `check.py`, a `destinations/` folder) is refused. Every file is UTF-8 text.

Keys: a template may use only TEMPLATE_KEYS; its steps only `review`, `revise`, `loop` and `branch`, and none of
STEP_REFUSED; its destinations are names only; it may not set `image_maker`, `images.hero.generator`,
`review.meta.model` or a file input with a default; `extends` names a template of the same pack. A reviewer may not
turn on `web:` or pick a `model:`, and `engine:` names a built-in engine. A pack's own contents are named with its
prefix (`seo:seo-editor`); naming another pack's is refused (packs have no dependencies).

`check_files` reports every problem it finds, so `dockitchen pack check` and safe fetch show them all at once.
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

import yaml

from . import manifest, names

MANIFEST = manifest.FILE
MAX_FILE = 64 * 1024            # bytes in one file
MAX_TOTAL = 256 * 1024          # bytes in all
MAX_FILES = 200

PERSONA_GROUPS = ("reviewers", "judges", "rubrics", "illustrators")
TEMPLATE_KEYS = frozenset({"name", "label", "description", "category", "version", "kind", "brief", "rules", "voice",
                           "voice_locked", "shape", "review", "examples", "inputs", "images", "destinations", "steps",
                           "extends", "include"})
STEP_ACTIONS = ("review", "revise", "loop", "branch")
STEP_REFUSED = ("run", "plugin", "params", "venv", "secrets")
ENGINES = ("sapling",)          # reviewer engines built into DocKitchen
_WIN_RESERVED = re.compile(r"\A(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?\Z", re.I)
_BAD_CHARS = re.compile(r'[<>:"|?*\\\x00-\x1f]')
_PART = re.compile(r"\A[A-Za-z0-9._-]+\Z")     # a path part: ASCII letters, digits, dot, dash and underscore only


def ignored(rel: str) -> bool:
    """A path with any part starting with a dot: never read or written."""
    return any(part.startswith(".") for part in PurePosixPath(rel).parts)


def path_problem(rel: str) -> str | None:
    """Why `rel` can't be a file in a pack (unsafe or not on the allowlist), or None."""
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or rel.startswith("/") or ".." in p.parts or "" in rel.split("/"):
        return "not a plain relative path"
    for part in p.parts:
        if _BAD_CHARS.search(part) or part.endswith((".", " ")) or _WIN_RESERVED.match(part):
            return f"{part!r} is not a portable file name"
        if not _PART.match(part):
            return f"{part!r}: a pack's file names use ASCII letters, digits, '.', '-' and '_' only"
    parts = p.parts
    if len(parts) == 1:
        if rel in (MANIFEST, "LICENSE") or p.suffix == ".md":
            return None
        return "not allowed at the pack's root (dockitchen.pack.yaml, LICENSE and Markdown only)"
    top = parts[0]
    if top == "personas":
        if len(parts) == 3 and parts[1] in PERSONA_GROUPS and p.suffix == ".md":
            return None
        if len(parts) >= 4 and parts[1] == "writers" and p.suffix == ".md":
            return None
        return ("not allowed: personas/<reviewers|judges|rubrics|illustrators>/<name>.md or "
                "personas/writers/<name>/*.md only")
    if top == "templates":
        if p.suffix == ".md" and len(parts) >= 3:
            return None
        if len(parts) == 3 and parts[2] == "template.yaml" and parts[1] != "_shared":
            return None
        return "not allowed: templates/<name>/template.yaml and Markdown parts only"
    return "not allowed in a pack (only Markdown and YAML under personas/ and templates/)"


def limit_problems(sizes: dict[str, int]) -> list[str]:
    """The size and file-count limits, for files that are not ignored."""
    out = []
    if len(sizes) > MAX_FILES:
        out.append(f"the pack has {len(sizes)} files; the limit is {MAX_FILES}")
    out += [f"{rel}: {n} bytes; the limit is {MAX_FILE} a file" for rel, n in sorted(sizes.items()) if n > MAX_FILE]
    total = sum(sizes.values())
    if total > MAX_TOTAL:
        out.append(f"the pack holds {total} bytes; the limit is {MAX_TOTAL} in all")
    return out


def case_problems(paths) -> list[str]:
    """Paths that are the same when case is ignored (one would overwrite the other on macOS and Windows)."""
    seen: dict[str, str] = {}
    out = []
    for rel in sorted(paths):
        k = rel.lower()
        if k in seen:
            out.append(f"{rel}: the same name as {seen[k]} when case is ignored")
        seen.setdefault(k, rel)
    return out


def check_files(files: dict[str, bytes], installed: str | None = None) -> list[str]:
    """Every problem with a pack given as {relative path: bytes}: paths, limits, text, the pack file, its contents
    list, each template's keys and each reviewer's header. [] means it loads."""
    files = {rel: data for rel, data in files.items() if not ignored(rel)}
    out = [f"{rel}: {why}" for rel in sorted(files) if (why := path_problem(rel))]
    out += limit_problems({rel: len(data) for rel, data in files.items()})
    out += case_problems(files)
    texts: dict[str, str] = {}
    for rel, data in sorted(files.items()):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            out.append(f"{rel}: not UTF-8 text")
            continue
        if "\x00" in text:
            out.append(f"{rel}: not text (holds a NUL byte)")
            continue
        texts[rel] = text
    if MANIFEST not in texts:
        if MANIFEST not in files:
            out.append(f"{MANIFEST}: missing; every pack has one")
        return out
    data, problems = manifest.parse(texts[MANIFEST], installed)
    out += problems
    if data is None:
        return out
    pack = str(data.get("name") or "")
    out += _contents_problems(data.get("contents") or {}, texts)
    for rel, text in sorted(texts.items()):
        parts = PurePosixPath(rel).parts
        if parts[:2] == ("personas", "reviewers") and len(parts) == 3:
            out += [f"{rel}: {p}" for p in persona_problems(text)]
        elif len(parts) == 3 and parts[0] == "templates" and parts[2] == "template.yaml":
            out += [f"{rel}: {p}" for p in template_problems(text, parts[1], pack, data.get("contents") or {}, texts)]
    return out


def check_folder(folder: str | Path, installed: str | None = None) -> list[str]:
    """check_files on a folder on disk (a pack someone is writing). A symlink anywhere is a problem; `.git` and every
    other dot path are skipped."""
    root = Path(folder)
    if not root.is_dir():
        return [f"{folder}: not a folder"]
    files: dict[str, bytes] = {}
    out = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if ignored(rel):
            continue
        if p.is_symlink():
            out.append(f"{rel}: a symlink; a pack holds plain files only")
        elif p.is_file():
            if p.stat().st_size > MAX_TOTAL:
                files[rel] = b"\x00" * (MAX_TOTAL + 1)       # too big to read: the limits report it
            else:
                files[rel] = p.read_bytes()
    return out + check_files(files, installed)


# -- contents ---------------------------------------------------------------------------------------------------------

def present(texts) -> dict[str, set[str]]:
    """What the files hold, by contents key: persona names, writer folders, template folders."""
    found: dict[str, set[str]] = {k: set() for k in (*PERSONA_GROUPS, "writers", "templates")}
    for rel in texts:
        parts = PurePosixPath(rel).parts
        if len(parts) == 3 and parts[0] == "personas" and parts[1] in PERSONA_GROUPS and rel.endswith(".md"):
            found[parts[1]].add(parts[2][:-3])
        elif len(parts) == 4 and parts[:2] == ("personas", "writers") and parts[3] == "SKILL.md":
            found["writers"].add(parts[2])
        elif len(parts) == 3 and parts[0] == "templates" and parts[2] == "template.yaml":
            found["templates"].add(parts[1])
    return found


def _contents_problems(contents: dict, texts) -> list[str]:
    if not isinstance(contents, dict):
        return []
    out = []
    found = present(texts)
    for key, have in found.items():
        listed = {str(x) for x in contents.get(key) or []}
        where = {"writers": "personas/writers/{}/SKILL.md", "templates": "templates/{}/template.yaml"}.get(
            key, f"personas/{key}/{{}}.md")
        out += [f"contents.{key}: {n} is listed, but {where.format(n)} is missing" for n in sorted(listed - have)]
        out += [f"{where.format(n)}: not listed in contents.{key}" for n in sorted(have - listed)]
    return out


# -- personas ---------------------------------------------------------------------------------------------------------

def persona_problems(text: str) -> list[str]:
    """A pack reviewer's header (engine/personas.py reads the same lines): no web access, no model of its own, a
    built-in engine only."""
    from dockitchen.engine.personas import _header
    head = _header(text)
    out = []
    if head.get("web", "").lower() not in ("", "false"):
        out.append("web: a pack reviewer can't turn on web access")
    if "model" in head:
        out.append("model: a pack reviewer can't pick its own model")
    if head.get("engine") and head["engine"].lower() not in ENGINES:
        out.append(f"engine: {head['engine']!r} is not a built-in engine ({', '.join(ENGINES)})")
    return out


# -- templates --------------------------------------------------------------------------------------------------------

def template_problems(text: str, folder: str, pack: str, contents: dict, texts=None) -> list[str]:
    """One pack template's problems: the template schema, then the allowlist."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return [f"YAML does not parse: {str(e).splitlines()[0]}"]
    if not isinstance(data, dict):
        return ["not a mapping"]
    from dockitchen.engine import templates_lib
    out = [e for e in templates_lib.check_schema(data, templates_lib.packaged_schema())]
    if data.get("name") != folder:
        out.append(f"name is {data.get('name')!r}, the folder is {folder!r}")
    out += [f"{k}: not allowed in a pack template" for k in data if k not in TEMPLATE_KEYS]
    out += allowlist_problems(data, pack, contents)
    if texts is not None:
        out += _part_problems(data, folder, texts)
    return out


def allowlist_problems(t: dict, pack: str, contents: dict | None = None) -> list[str]:
    """The keys a pack template may not use, and the names it may not reach (another pack's contents). Also run on
    an installed pack template each time it loads (templates_lib.raw_template)."""
    out = []
    contents = contents if isinstance(contents, dict) else None
    if "image_maker" in t:
        out.append("image_maker: not allowed in a pack template (an image maker is code)")
    images = t.get("images")
    if isinstance(images, dict) and isinstance(images.get("hero"), dict) and "generator" in images["hero"]:
        out.append("images.hero.generator: not allowed in a pack template")
    meta = (t.get("review") or {}).get("meta") if isinstance(t.get("review"), dict) else None
    if isinstance(meta, dict) and "model" in meta:
        out.append("review.meta.model: a pack template can't pick a model")
    for d in t.get("destinations") or []:
        if isinstance(d, dict) and set(d) - {"name"}:
            out.append(f"destinations: {d.get('name')!r} names a destination only; a pack can't configure one")
    for i in t.get("inputs") or []:
        if isinstance(i, dict) and i.get("type") == "file" and "default" in i:
            out.append(f"inputs.{i.get('key')}: a file input can't have a default in a pack")
    ext = t.get("extends")
    if ext is not None:
        other, rest = names.split(str(ext))
        if other is not None or (contents is not None and rest not in (contents.get("templates") or [])):
            out.append(f"extends: {ext!r} must name a template of this pack")
    for st in t.get("steps") or []:
        if not isinstance(st, dict):
            continue
        sid = st.get("id")
        if st.get("action") is not None and st.get("action") not in STEP_ACTIONS:
            out.append(f"steps.{sid}: action {st.get('action')!r} is not allowed in a pack "
                       f"({', '.join(STEP_ACTIONS)})")
        out += [f"steps.{sid}.{k}: not allowed in a pack template" for k in STEP_REFUSED if k in st]
    for where, ref, group in _refs(t):
        other, rest = names.split(ref)
        if other is None:
            continue                     # a built-in or workspace name: the workspace supplies it
        if other != pack:
            out.append(f"{where}: {ref!r} names the {other} pack; a pack can only name its own contents")
        elif contents is not None:
            short = rest.split("/", 1)[1] if "/" in rest else rest
            if short not in (contents.get(group) or []):
                out.append(f"{where}: {ref!r} is not in this pack's contents.{group}")
    return out


def _refs(t: dict):
    """(where, name, contents key) for every persona or template name a template holds."""
    review = t.get("review") if isinstance(t.get("review"), dict) else {}
    for r in review.get("panel") or []:
        yield "review.panel", str(r), "reviewers"
    if isinstance(review.get("meta"), dict) and review["meta"].get("persona"):
        p = str(review["meta"]["persona"])
        yield "review.meta.persona", p, _group(p, "judges")
    if t.get("voice"):
        yield "voice", str(t["voice"]), "writers"
    for st in t.get("steps") or []:
        if not isinstance(st, dict):
            continue
        for key in ("reviewers", "panel"):
            for r in st.get(key) or []:
                yield f"steps.{st.get('id')}.{key}", str(r), _group(str(r), "reviewers")
        until = str(st.get("until") or "")
        if ":" in until:
            yield f"steps.{st.get('id')}.until", until.split(":", 1)[1], "rubrics"
        then = st.get("then") if isinstance(st.get("then"), dict) else {}
        then_until = str(then.get("until") or "")
        if ":" in then_until:             # a branch's then: {action: loop, until: score>=8:<rubric>}
            yield f"steps.{st.get('id')}.then.until", then_until.split(":", 1)[1], "rubrics"
        for v in st.get("versions") or []:
            if isinstance(v, dict):
                if v.get("voice"):
                    yield f"steps.{st.get('id')}.versions.voice", str(v["voice"]), "writers"
                for r in v.get("panel") or []:
                    yield f"steps.{st.get('id')}.versions.panel", str(r), "reviewers"


def _group(ref: str, default: str) -> str:
    rest = names.split(ref)[1]
    return rest.split("/", 1)[0] if "/" in rest else default


def _part_problems(t: dict, folder: str, texts) -> list[str]:
    """Every file a template names is a Markdown file of this pack (its folder or templates/_shared/)."""
    out = []
    files = [t.get("brief"), (t.get("shape") or {}).get("guidance") if isinstance(t.get("shape"), dict) else None,
             ((t.get("review") or {}).get("meta") or {}).get("priorities") if isinstance(t.get("review"), dict)
             and isinstance(t["review"].get("meta"), dict) else None, *(t.get("include") or [])]
    for st in t.get("steps") or []:
        if isinstance(st, dict):
            files.append(st.get("body"))
            files += [v.get("body") for v in st.get("versions") or [] if isinstance(v, dict)]
    for f in files:
        if not f:
            continue
        f = str(f)
        rel = f"templates/{f}" if f.startswith("_shared/") else f"templates/{folder}/{f}"
        if ".." in PurePosixPath(f).parts or f.startswith("/") or names.pack_of(f):
            out.append(f"{f!r}: a part is a path inside the pack")
        elif rel not in texts:
            out.append(f"{f!r}: no such file in the pack ({rel})")
    return out
