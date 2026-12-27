"""`dockitchen pack new <name> --from <items>`: a pack folder made from the person's own voices, reviewers and templates.

    new("my-voice", ["voices/house", "reviewers/editor", "templates/post"]) -> Made

1. Each item is copied from the workspace's content folders into a staging folder, laid out as a pack
   (check.py's allowlist): a voice's SKILL.md and the Markdown beside it, a reviewer's file, a template's
   template.yaml with the Markdown in its folder and the `_shared/` parts it names.
2. What a pack can't hold is taken out, and each thing taken out is listed: a file that isn't Markdown (a voice's
   check.py), a reviewer's `web:` or `model:` line, a template key the allowlist refuses (`image_maker`, a
   destination's settings, a model). A template's names for items the pack holds get the pack's prefix
   (`reviewers/editor` -> `my-voice:reviewers/editor`); a name of something the pack doesn't hold is left for the
   workspace that adds the pack to supply, and listed as a note.
3. DocKitchen writes dockitchen.pack.yaml (`format: 1`), a README.md and a LICENSE.
4. `leaks --path` runs on the staged folder (the workspace's leak words, if any, and the built-in patterns for
   emails, internal hosts and keys), then `pack check`. A hit or a problem stops it: nothing is saved.
5. Only then is the folder written to `<workspace>/packs/<name>/` and committed. `dry_run` stops before step 5, so
   the app can show the files, what was taken out and any problem before the person saves.

`pack share` (share.py) pushes that folder to a git repo the person owns. "Share", never "publish": publish is what a
document does to a site.
"""
from __future__ import annotations

import copy
import datetime as dt
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml

from . import PackError, check, manifest, names

FOLDER = "packs"                 # <workspace>/packs/<name>/: the packs this workspace made
LICENCE = "CC-BY-4.0"            # the suggested licence for packs (the design's open question 5)
GROUPS = {"voices": "writers", "writers": "writers", "reviewers": "reviewers", "judges": "judges",
          "rubrics": "rubrics", "illustrators": "illustrators", "templates": "templates"}
KEEP_ON_REMAKE = ("README.md", "LICENSE")       # a person may have edited these: `--force` keeps them
SHARE_FILE = ".share.yaml"                      # share.py's record; a dot file, so never shared or checked
_ITEM = re.compile(r"\A[a-z0-9][a-z0-9-]{0,63}\Z")


@dataclass
class Made:
    name: str
    folder: Path                                   # where it was saved (or would be, with dry_run)
    files: list[str] = field(default_factory=list)          # every file in the pack, relative
    took_out: list[str] = field(default_factory=list)       # each thing taken out, and why
    notes: list[str] = field(default_factory=list)          # names the pack doesn't hold, and other things to know
    leaks: list[str] = field(default_factory=list)          # leaks --path hits (nothing is saved when any)
    problems: list[str] = field(default_factory=list)       # pack check problems (nothing is saved when any)
    saved: bool = False
    commit: str = ""

    @property
    def ok(self) -> bool:
        return not self.leaks and not self.problems

    def as_json(self) -> dict:
        return {"name": self.name, "folder": str(self.folder), "files": self.files, "took_out": self.took_out,
                "notes": self.notes, "leaks": self.leaks, "problems": self.problems, "ok": self.ok,
                "saved": self.saved, "commit": self.commit}


def workspace_root() -> Path:
    from dockitchen.workspace import WorkspaceError, settings
    try:
        return settings().root
    except WorkspaceError as e:
        raise PackError(f"pack new and pack share work in a workspace: {e}") from None


def folder_of(name: str, root: Path | None = None) -> Path:
    if why := names.problem(name):
        raise PackError(why)
    return (root or workspace_root()) / FOLDER / name


def made(root: Path | None = None) -> list[str]:
    """The names of the packs this workspace made (folders under packs/ that hold a pack file)."""
    base = (root or workspace_root()) / FOLDER
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if (p / manifest.FILE).is_file() and not names.problem(p.name))


def parse_item(item: str) -> tuple[str, str]:
    """`voices/house` -> ("writers", "house"); PackError naming the forms it takes."""
    group, sep, n = str(item).strip().strip("/").partition("/")
    if not sep or group not in GROUPS or not _ITEM.match(n):
        raise PackError(f"--from {item!r}: name an item as voices/<name>, reviewers/<name>, judges/<name>, "
                        "rubrics/<name>, illustrators/<name> or templates/<name>")
    return GROUPS[group], n


# -- gathering --------------------------------------------------------------------------------------------------------

def _voice_dir(n: str) -> Path:
    from dockitchen.engine.personas import writer_skill
    skill = writer_skill(f"writers/{n}")
    if not skill.is_file():
        raise PackError(f"voices/{n}: no such voice in this workspace (looked for {skill})")
    return skill.parent


def _persona_file(group: str, n: str) -> Path:
    from dockitchen.engine.content import find
    f = find("personas", f"{group}/{n}.md")
    if f.is_symlink():
        raise PackError(f"{group}/{n}: {f} is a symlink; a pack holds plain files only")
    if not f.is_file():
        raise PackError(f"{group}/{n}: no such {group[:-1]} in this workspace (looked for {f})")
    return f


def _template_dir(n: str) -> Path:
    from dockitchen.engine.content import find
    f = find("templates", f"{n}/template.yaml")
    if f.is_symlink():
        raise PackError(f"templates/{n}: {f} is a symlink; a pack holds plain files only")
    if not f.is_file():
        raise PackError(f"templates/{n}: no such template in this workspace (looked for {f})")
    return f.parent


def _copy_tree(src: Path, dest_rel: str, out: dict[str, bytes], took_out: list[str], label: str) -> None:
    """Every Markdown file under `src` into `out` at `dest_rel/...`; anything else listed in took_out."""
    for f in sorted(src.rglob("*")):
        rel = f.relative_to(src).as_posix()
        if check.ignored(rel) or f.is_dir():
            continue
        if f.is_symlink():
            took_out.append(f"{label}/{rel}: a symlink (a pack holds plain files only)")
        elif f.suffix == ".md":
            out[f"{dest_rel}/{rel}"] = f.read_bytes()
        elif not (dest_rel.startswith("templates/") and rel == "template.yaml"):
            what = "code" if f.suffix in (".py", ".sh", ".js") else "not Markdown"
            took_out.append(f"{label}/{rel}: {what}; a pack holds only Markdown and YAML")


def _strip_reviewer(text: str, label: str, took_out: list[str]) -> str:
    """Drop a reviewer's `web:` and `model:` header lines (a pack reviewer can't use them)."""
    from dockitchen.engine.personas import _HEADER_KEYS
    lines = text.lstrip().splitlines(keepends=True)
    keep = []
    in_header = True
    for line in lines:
        key, sep, value = line.partition(":")
        k = key.strip().lower()
        if in_header and sep and k in _HEADER_KEYS:
            if k == "web" and value.strip().lower() not in ("", "false"):
                took_out.append(f"{label}: its web: line (a pack reviewer can't turn on web access)")
                continue
            if k == "model":
                took_out.append(f"{label}: its model: line (a pack reviewer can't pick its own model)")
                continue
        else:
            in_header = False
        keep.append(line)
    return "".join(keep)


# -- templates --------------------------------------------------------------------------------------------------------

def _clean_template(t: dict, label: str, took_out: list[str]) -> dict:
    """The template with what a pack template may not hold taken out (each listed)."""
    t = copy.deepcopy(t)
    for k in [k for k in t if k not in check.TEMPLATE_KEYS]:
        t.pop(k)
        took_out.append(f"{label}: its {k}: key (not allowed in a pack template)")
    images = t.get("images")
    if isinstance(images, dict) and isinstance(images.get("hero"), dict) and "generator" in images["hero"]:
        images["hero"].pop("generator")
        took_out.append(f"{label}: images.hero.generator (an image generator is code)")
    review = t.get("review")
    if isinstance(review, dict) and isinstance(review.get("meta"), dict) and "model" in review["meta"]:
        review["meta"].pop("model")
        took_out.append(f"{label}: review.meta.model (a pack template can't pick a model)")
    if isinstance(t.get("destinations"), list):
        out = []
        for d in t["destinations"]:
            if isinstance(d, dict) and set(d) - {"name"}:
                took_out.append(f"{label}: the settings of destination {d.get('name')!r} (a pack names a "
                                "destination only)")
                d = d.get("name")
            out.append(d)
        t["destinations"] = out
    for i in t.get("inputs") or []:
        if isinstance(i, dict) and i.get("type") == "file" and "default" in i:
            i.pop("default")
            took_out.append(f"{label}: the default of file input {i.get('key')!r}")
    return t


def _prefix(ref: str, group: str, pack: str, held: dict[str, set[str]]) -> tuple[str, bool]:
    """(the name as the pack writes it, whether the pack holds it). A name of an item the pack holds gets the
    pack's prefix; any other name stays as it is."""
    other, rest = names.split(ref)
    if other is not None:
        return ref, other == pack
    g, n = rest.split("/", 1) if "/" in rest else (group, rest)
    if n in held.get(g, set()):
        return f"{pack}:{rest}", True
    return ref, False


def _rename_refs(t: dict, pack: str, held: dict[str, set[str]], label: str, notes: list[str]) -> None:
    """Give the names of items the pack holds the pack's prefix, in place (the places check._refs reads)."""
    def fix(ref, group: str, where: str) -> str:
        new, ok = _prefix(str(ref), group, pack, held)
        if not ok:
            notes.append(f"{label}: {where} names {ref!r}, which the pack doesn't hold; a workspace that adds the "
                         "pack must have it (add it with --from to share it too)")
        return new

    review = t.get("review") if isinstance(t.get("review"), dict) else None
    if review is not None:
        if isinstance(review.get("panel"), list):
            review["panel"] = [fix(r, "reviewers", "review.panel") for r in review["panel"]]
        meta = review.get("meta")
        if isinstance(meta, dict) and meta.get("persona"):
            meta["persona"] = fix(meta["persona"], "judges", "review.meta.persona")
    if t.get("voice"):
        t["voice"] = fix(t["voice"], "writers", "voice")
    for st in t.get("steps") or []:
        if not isinstance(st, dict):
            continue
        sid = st.get("id")
        for key in ("reviewers", "panel"):
            if isinstance(st.get(key), list):
                st[key] = [fix(r, "reviewers", f"steps.{sid}.{key}") for r in st[key]]
        until = str(st.get("until") or "")
        if ":" in until:
            head, rubric = until.split(":", 1)
            st["until"] = f"{head}:{fix(rubric, 'rubrics', f'steps.{sid}.until')}"
        for v in st.get("versions") or []:
            if not isinstance(v, dict):
                continue
            if v.get("voice"):
                v["voice"] = fix(v["voice"], "writers", f"steps.{sid}.versions.voice")
            if isinstance(v.get("panel"), list):
                v["panel"] = [fix(r, "reviewers", f"steps.{sid}.versions.panel") for r in v["panel"]]


def _shared_parts(t: dict) -> list[str]:
    """The `_shared/...` files a template names (brief, guidance, priorities, includes, step bodies)."""
    found = [t.get("brief"), *(t.get("include") or [])]
    if isinstance(t.get("shape"), dict):
        found.append(t["shape"].get("guidance"))
    review = t.get("review")
    if isinstance(review, dict) and isinstance(review.get("meta"), dict):
        found.append(review["meta"].get("priorities"))
    for st in t.get("steps") or []:
        if isinstance(st, dict):
            found.append(st.get("body"))
            found += [v.get("body") for v in st.get("versions") or [] if isinstance(v, dict)]
    return sorted({str(f) for f in found if f and str(f).startswith("_shared/")
                   and ".." not in PurePosixPath(str(f)).parts})


# -- the pack's own files ---------------------------------------------------------------------------------------------

def _summary(held: dict[str, set[str]]) -> str:
    parts = []
    for group, one, many in (("writers", "a voice", "voices"), ("reviewers", "a reviewer", "reviewers"),
                             ("judges", "a judge", "judges"), ("rubrics", "a rubric", "rubrics"),
                             ("illustrators", "an illustrator", "illustrators"),
                             ("templates", "a template", "templates")):
        n = len(held.get(group, ()))
        if n:
            parts.append(one if n == 1 else f"{n} {many}")
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"{text[0].upper()}{text[1:]} for DocKitchen."


def default_maintainer() -> str:
    """The person's git handle: git's `github.user`, else their DocKitchen user name."""
    import subprocess
    try:
        r = subprocess.run(["git", "config", "github.user"], capture_output=True, text=True, timeout=10)
        handle = r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        handle = ""
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", handle):
        return handle
    from dockitchen import identity
    return identity.user()


def _requires() -> str:
    from dockitchen import __version__
    m = re.match(r"(\d+)\.(\d+)", __version__)
    return f"dockitchen >={m.group(1)}.{m.group(2)}" if m else "dockitchen >=0.7"


def _readme(data: dict) -> str:
    c = data["contents"]
    lines = [f"# {data['name']}", "", data["summary"], "", "A DocKitchen content pack: Markdown and YAML only. "
             "Nothing in it runs.", "", "## What it holds", ""]
    for key, word in (("writers", "Voice"), ("reviewers", "Reviewer"), ("judges", "Judge"), ("rubrics", "Rubric"),
                      ("illustrators", "Illustrator"), ("templates", "Template")):
        for n in c.get(key) or []:
            ref = f"{data['name']}:{n}" if key == "templates" else f"{data['name']}:{key}/{n}"
            lines.append(f"- {word} `{ref}`")
    lines += ["", "## Use it", "", "In a DocKitchen workspace, add it by this repo's address:", "",
              "```", "dockitchen pack add <this repo's git URL>", "```", "",
              f"Its items then appear in the pickers as `{data['name']}:...`.", "",
              "## Licence", "", f"{data['licence']}; see LICENSE.", ""]
    return "\n".join(lines)


def _licence_text(licence: str, maintainer: str) -> str:
    year = dt.date.today().year
    if licence == "CC-BY-4.0":
        return (f"Copyright {year} {maintainer}\n\n"
                "This work is licensed under the Creative Commons Attribution 4.0 International License (CC BY 4.0).\n"
                "You may share and adapt it for any purpose, if you give appropriate credit.\n\n"
                "The full licence: https://creativecommons.org/licenses/by/4.0/legalcode\n")
    return (f"Copyright {year} {maintainer}\n\nLicensed under {licence}.\n\n"
            f"The full licence: https://spdx.org/licenses/{licence}.html\n")


# -- new --------------------------------------------------------------------------------------------------------------

def new(name: str, items: list[str], *, summary: str = "", licence: str = LICENCE, maintainer: str = "",
        tags: list[str] | tuple = (), force: bool = False, dry_run: bool = False, by: str = "",
        root: Path | None = None, words_file: str | None = None, commit: bool = True) -> Made:
    """Build the pack `name` from `items` (`voices/house`, `reviewers/editor`, `templates/post`): see the module
    text. PackError for a bad name, an unknown item, or a pack folder that exists (without `force`)."""
    root = root or workspace_root()
    dest = folder_of(name, root)
    if not items:
        raise PackError("name what goes in the pack: --from voices/<name> reviewers/<name> templates/<name> ...")
    if dest.exists() and not force and not dry_run:
        raise PackError(f"{dest} exists: pass --force to make it again (its README.md and LICENSE are kept)")
    wanted: list[tuple[str, str]] = []
    for it in items:
        g = parse_item(it)
        if g not in wanted:
            wanted.append(g)
    held: dict[str, set[str]] = {}
    for g, n in wanted:
        held.setdefault(g, set()).add(n)

    m = Made(name=name, folder=dest)
    files: dict[str, bytes] = {}
    templates: dict[str, dict] = {}
    for group, n in wanted:
        if group == "writers":
            src = _voice_dir(n)
            _copy_tree(src, f"personas/writers/{n}", files, m.took_out, f"voices/{n}")
        elif group == "templates":
            src = _template_dir(n)
            try:
                t = yaml.safe_load((src / "template.yaml").read_text(encoding="utf-8"))
            except yaml.YAMLError as e:
                raise PackError(f"templates/{n}/template.yaml: YAML does not parse: {str(e).splitlines()[0]}") from None
            if not isinstance(t, dict):
                raise PackError(f"templates/{n}/template.yaml: not a mapping")
            templates[n] = t
            _copy_tree(src, f"templates/{n}", files, m.took_out, f"templates/{n}")
        else:
            label = f"{group}/{n}"
            text = _persona_file(group, n).read_text(encoding="utf-8")
            if group == "reviewers":
                text = _strip_reviewer(text, label, m.took_out)
            files[f"personas/{group}/{n}.md"] = text.encode("utf-8")
    from dockitchen.engine.content import find
    for n, t in templates.items():
        label = f"templates/{n}"
        t = _clean_template(t, label, m.took_out)
        _rename_refs(t, name, held, label, m.notes)
        ext = t.get("extends")
        if ext is not None and str(ext) not in held.get("templates", set()):
            m.notes.append(f"{label}: extends {ext!r}; add templates/{ext} with --from (a pack template can only "
                           "extend a template of its own pack)")
        files[f"templates/{n}/template.yaml"] = yaml.safe_dump(t, sort_keys=False, allow_unicode=True).encode("utf-8")
        for part in _shared_parts(t):
            f = find("templates", part)
            if f.is_symlink():
                m.took_out.append(f"templates/{part}: a symlink (a pack holds plain files only)")
            elif f.is_file() and f.suffix == ".md":
                files[f"templates/{part}"] = f.read_bytes()

    data = {"format": manifest.FORMAT, "name": name,
            "summary": " ".join((summary or _summary(held)).split())[:200],
            "licence": licence or LICENCE, "maintainer": maintainer or default_maintainer(),
            **({"tags": list(tags)} if tags else {}), "requires": _requires(),
            "contents": {k: sorted(held[k]) for k in ("writers", "reviewers", "judges", "rubrics", "illustrators",
                                                      "templates") if held.get(k)}}
    files[manifest.FILE] = yaml.safe_dump(data, sort_keys=False, allow_unicode=True).encode("utf-8")
    for keep in KEEP_ON_REMAKE:
        if (dest / keep).is_file():
            files[keep] = (dest / keep).read_bytes()
    files.setdefault("README.md", _readme(data).encode("utf-8"))
    files.setdefault("LICENSE", _licence_text(data["licence"], data["maintainer"]).encode("utf-8"))
    m.files = sorted(files)

    stage = Path(tempfile.mkdtemp(prefix="dockitchen-pack-new-"))
    try:
        _write(stage, files)
        m.leaks = scan(stage, root, words_file)
        from dockitchen import __version__
        m.problems = check.check_folder(stage, __version__)
        if not m.ok or dry_run:
            return m
        _replace(dest, stage)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    m.saved = True
    if commit:
        m.commit = _commit(root, dest, f"DocKitchen: pack new {name}", by)
    return m


def scan(folder: Path, root: Path, words_file: str | None = None) -> list[str]:
    """`leaks --path` on a folder: the hit lines. The words: `words_file`, else $DOCKITCHEN_LEAK_WORDS and the
    workspace's .leaks-words (so the app's Save as pack and a team server's workers use the workspace's words); the
    workspace's .leaks-allow cuts text out first."""
    from dockitchen import leaks
    try:
        words = leaks.words_from(words_file, workspace=root)
        allow = leaks.allow_from(root / ".leaks-allow")
    except leaks.LeaksError as e:
        raise PackError(f"leaks: {e}") from None
    hits, _, _ = leaks.scan_path(folder, words, allow)
    return [h[1] for h in hits]


def _write(folder: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        f = folder.joinpath(*rel.split("/"))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)


def _replace(dest: Path, stage: Path) -> None:
    """dest's pack files become the staged ones; its dot files (the share record) stay."""
    if dest.exists():
        for p in sorted(dest.iterdir()):
            if p.name.startswith("."):
                continue
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    dest.mkdir(parents=True, exist_ok=True)
    for p in sorted(stage.rglob("*")):
        if p.is_file():
            t = dest / p.relative_to(stage)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, t)


def _commit(root: Path, folder: Path, message: str, by: str) -> str:
    """Commit the pack folder in the workspace's git repo; "" when the workspace isn't one or nothing changed."""
    from dockitchen import gitsync
    top = gitsync._run(root, "rev-parse", "--show-toplevel").stdout.strip()
    if not top:
        return ""
    rel = folder.resolve().relative_to(Path(top).resolve()).as_posix()
    if not gitsync._run(top, "status", "--porcelain", "--", rel).stdout.strip():
        return ""
    try:
        return gitsync.commit(Path(top), [rel], message, requested_by=by or None)
    except gitsync.SyncError as e:
        raise PackError(f"the pack is saved in {folder} but not committed: {e}") from None
