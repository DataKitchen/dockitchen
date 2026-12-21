"""`dockitchen site`: turn the workspace's site folder into a web site (Step 2.2b Task 9).

    dockitchen site build [--site site] [--out _site] [--library DIR]
    dockitchen site check [--site site]
    dockitchen site workflow [--force]

`build` renders every `<site>/**/*.md` to `<out>/**/index.html` (front matter: `title`, `date`, `description`; a page
with `draft: true`, which `unpublish` sets, is left out) and
writes `<out>/index.html`: the page `<site>/index.md` (if there is one) and a list of the other pages, newest first.
The page frame is `<site>/_layout.html` with `{{title}}` and `{{content}}`, or a plain built-in one. Other files in
the site folder are copied as they are. The output depends only on the files, so two builds are byte-identical.
`check` reads every page that names its document (front matter `doc`) and says whether the page, and the images
beside it, still match what that document's publish step made (read-only; exit 1 when one differs).
`workflow` writes `.github/workflows/pages.yml` (a GitHub Pages deploy) unless the file is there.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime
import difflib
import html
import json
import os
import re
import shutil
import sys
from pathlib import Path

import yaml

from dockitchen import __version__, jsonout
from dockitchen.publishers.markdown_html import convert

HERE = Path(__file__).resolve().parent
FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)
DEFAULT_LAYOUT = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{title}}</title>
<style>body{font:17px/1.6 system-ui,sans-serif;margin:0}main{max-width:42rem;margin:2rem auto;padding:0 1rem}
code,pre{background:#f4f4f2}pre{padding:.75rem;overflow:auto}table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.25rem .5rem}</style>
</head>
<body>
<main>
{{content}}
</main>
</body>
</html>
"""


MARKER = ".dockitchen-site"


def _files(site: Path) -> list[Path]:
    """The regular files under the site folder, sorted, skipping hidden names and every symlink (a link could point
    out of the folder)."""
    found = []
    for dirpath, dirnames, filenames in os.walk(site, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (Path(dirpath) / d).is_symlink())
        found += [Path(dirpath) / f for f in filenames if not f.startswith(".") and not (Path(dirpath) / f).is_symlink()]
    return sorted(found, key=lambda p: p.relative_to(site).as_posix())


class SiteError(Exception):
    pass


def split_front(text: str, where: str = "page") -> tuple[dict, str]:
    m = FRONT.match(text)
    if not m:
        return {}, text
    try:
        front = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise SiteError(f"{where}: the front matter is not valid YAML: {str(e).splitlines()[0]}") from None
    if not isinstance(front, dict):
        raise SiteError(f"{where}: the front matter must be a mapping")
    return front, text[m.end():].lstrip("\n")


def render_layout(layout: str, title: str, content: str) -> str:
    """Fill {{title}} and {{content}} in one pass, so text inside a page that looks like a placeholder stays text."""
    values = {"title": html.escape(title), "content": content}
    return re.sub(r"\{\{(title|content)\}\}", lambda m: values[m.group(1)], layout)


def _first_heading(body: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


class Page:
    def __init__(self, site: Path, src: Path):
        self.rel = src.relative_to(site)
        front, self.body = split_front(src.read_text(), self.rel.as_posix())
        self.home = self.rel.as_posix() == "index.md"
        self.has_h1 = bool(_first_heading(self.body))
        self.title = str(front.get("title") or _first_heading(self.body) or ("Home" if self.home else self.rel.stem))
        self.date = str(front["date"]) if front.get("date") is not None else ""
        self.dest = (self.rel.parent if self.rel.name == "index.md" else self.rel.with_suffix("")) / "index.html"
        self.front_title = bool(front.get("title"))
        self.draft = front.get("draft") is True        # unpublished (0.5.2): the file stays, the page does not

    @property
    def url(self) -> str:
        parent = self.dest.parent.as_posix()
        return "/" if parent == "." else f"/{parent}/"

    def content(self) -> str:
        head = f"<h1>{html.escape(self.title)}</h1>\n" if self.front_title and not self.has_h1 else ""
        date = f'<p><time datetime="{html.escape(self.date)}">{html.escape(self.date)}</time></p>\n' \
            if self.date and not self.home else ""
        return head + date + convert(self.body)


def build(site: Path, out: Path, library: Path | None = None) -> int:
    """Render `site` into `out` (replaced). The number of pages."""
    if not site.is_dir():
        raise SiteError(f"no site folder at {site} (make it, or pass --site)")
    site, out = site.resolve(), out.resolve()
    if out == site or out in site.parents or site in out.parents:
        raise SiteError(f"the output folder {out} and the site folder {site} must be separate folders")
    lay = site / "_layout.html"
    layout = lay.read_text() if lay.is_file() and not lay.is_symlink() else DEFAULT_LAYOUT
    files = _files(site)
    pages = [pg for pg in (Page(site, p) for p in files if p.suffix == ".md") if not pg.draft]
    static = [p for p in files if p.suffix != ".md" and p.name != "_layout.html"]
    made: dict[str, str] = {}      # output path, lower case (a case-insensitive disk sees one file) -> its source
    for rel, src in [(p.dest.as_posix(), p.rel.as_posix()) for p in pages] + \
            [(p.relative_to(site).as_posix(), p.relative_to(site).as_posix()) for p in static]:
        if rel.lower() in made:
            raise SiteError(f"{made[rel.lower()]} and {src} both make {rel} (output names that differ only in case "
                            f"are one file on macOS and Windows)")
        made[rel.lower()] = src
    if out.exists():
        if out.is_dir() and (out / MARKER).is_file():
            shutil.rmtree(out)
        elif out.is_dir() and not any(out.iterdir()):
            pass
        else:
            raise SiteError(f"{out} is not empty and `site build` did not make it (no {MARKER} file); "
                            f"pass an empty or new --out folder, or delete it yourself")
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).write_text("made by dockitchen site build; the next build replaces this folder\n")
    for f in static:
        rel = f.relative_to(site)
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, out / rel)
    home = next((p for p in pages if p.dest == Path("index.html")), None)
    others = sorted((p for p in pages if p is not home), key=lambda p: p.rel.as_posix())
    others = sorted((p for p in others if p.date), key=lambda p: p.date, reverse=True) + [p for p in others if not p.date]
    listing = ""
    if others:
        items = "\n".join(f'<li><a href="{html.escape(p.url)}">{html.escape(p.title)}</a>'
                          + (f' <time datetime="{html.escape(p.date)}">{html.escape(p.date)}</time>' if p.date else "")
                          + "</li>" for p in others)
        listing = f"<h2>All pages</h2>\n<ul>\n{items}\n</ul>\n"
    for p in pages:
        target = out / p.dest
        target.parent.mkdir(parents=True, exist_ok=True)
        extra = listing if p is home else ""
        target.write_text(render_layout(layout, p.title, p.content() + extra))
    if home is None:
        (out / "index.html").write_text(render_layout(layout, "Home", listing))
    if library is not None and library.is_dir():
        shutil.copytree(library, out / "library")
    return len(pages)


def workflow(base: Path, force: bool = False) -> str:
    """Write .github/workflows/pages.yml under `base` unless it is there; the message to print."""
    path = base / ".github" / "workflows" / "pages.yml"
    if path.exists() and not force:
        return f"{path} already exists; left as it is (--force replaces it)"
    path.parent.mkdir(parents=True, exist_ok=True)
    ref = f"v{__version__}"
    path.write_text((HERE / "data" / "pages.yml").read_text().replace("@@REF@@", ref))
    return f"wrote {path} (installs dockitchen {ref}; turn on Pages: Settings, Pages, Source: GitHub Actions)"


@dataclasses.dataclass
class CheckResult:
    ok: list[str] = dataclasses.field(default_factory=list)
    problems: list[str] = dataclasses.field(default_factory=list)
    unchecked: list[str] = dataclasses.field(default_factory=list)


def _stamp(value) -> datetime.datetime:
    try:
        d = datetime.datetime.fromisoformat(str(value))
    except ValueError:
        return datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def _record_of(doc: str, names: set[str]) -> dict | None:
    """The newest published.json entry of `doc` whose path is one of `names`."""
    from dockitchen.engine.config import doc_paths
    try:
        recs = json.loads((doc_paths(doc).root / "published.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = [r for r in recs.values() if isinstance(r, dict) and str(r.get("path", "")) in names and r.get("step")]
    return max(found, key=lambda r: _stamp(r.get("at")), default=None)


def _check_page(site: Path, root: Path, src: Path, name: str, front: dict) -> list[str]:
    """What is wrong with one page that names its document (a list of messages, empty when it is fine)."""
    from dockitchen.engine import store
    from dockitchen.engine.config import doc_paths
    from dockitchen.publishers import get_publisher
    doc = str(front["doc"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", doc):
        return [f"the doc {doc!r} in the front matter is not a document name (lowercase letters, digits and dashes)"]
    rel_site = src.relative_to(site).as_posix()
    rec = _record_of(doc, {name, rel_site})
    if rec is None:
        return [f"no publish record of {doc} names {name}"]
    parent = store.latest_document(doc, str(rec["step"]))
    if parent is None:
        return [f"{doc} step {rec['step']} has no run to compare with"]
    section = src.parent.relative_to(site).as_posix()
    settings = {"section": section if section != "." else "pages", "slug": src.stem, "doc_root": str(doc_paths(doc).root)}
    if front.get("date") is not None:
        settings["date"] = str(front["date"])
    if front.get("description") is not None:
        settings["description"] = str(front["description"])
    try:
        made = get_publisher("website").page(parent, settings)
    except ValueError as e:
        return [f"cannot make the page again from {doc} {rec['step']}: {e}"]
    want = made.text.replace("\r\n", "\n")
    have = src.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n")
    problems = []
    if want != have:
        diff = list(difflib.unified_diff(want.splitlines(), have.splitlines(), f"{doc} {rec['step']}", "the page",
                                         n=1, lineterm=""))
        problems.append(f"the page differs from what {doc} {rec['step']} published:\n" + "\n".join(diff[:6]))
    folder = src.with_suffix("")
    for source, image in made.images:
        f = folder / image
        shown = f.relative_to(site).as_posix()
        if f.is_symlink() or not f.is_file():
            problems.append(f"the image {shown} is missing (or a symlink)")
        elif f.read_bytes() != source.read_bytes():
            problems.append(f"the image {shown} differs from its source {source.name}")
    return problems


def check(site: Path, root: Path) -> CheckResult:
    """Compare each page of the site folder with what its document's publish made. Reads only: it writes neither
    the site nor published.json. Page names are `/`-separated, relative to the workspace root (to the site folder
    when it is outside the root)."""
    if not site.is_dir():
        raise SiteError(f"no site folder at {site} (make it, or pass --site)")
    site, root = site.resolve(), root.resolve()
    result = CheckResult()
    for src in _files(site):
        if src.suffix != ".md":
            continue
        name = (src.relative_to(root) if src.is_relative_to(root) else src.relative_to(site)).as_posix()
        try:
            front, _ = split_front(src.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n"), name)
        except SiteError as e:
            result.problems.append(f"{name}: {e}")
            continue
        if not front.get("doc") or front.get("draft") is True:      # a draft is unpublished: nothing to match
            result.unchecked.append(name)
            continue
        problems = _check_page(site, root, src, name, front)
        result.problems += [f"{name}: {p}" for p in problems]
        if not problems:
            result.ok.append(name)
    return result


def _base() -> Path:
    from dockitchen import workspace
    try:
        return workspace.settings().root
    except workspace.WorkspaceError:
        return Path.cwd()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen site", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="render the site folder into _site")
    b.add_argument("--site", help="the site folder (default: site in the workspace)")
    b.add_argument("--out", help="the output folder (default: _site in the workspace)")
    b.add_argument("--library", help="copy this folder (the Library) into <out>/library")
    c = sub.add_parser("check", help="say whether the site's pages still match what their documents published")
    c.add_argument("--site", help="the site folder (default: site in the workspace)")
    w = sub.add_parser("workflow", help="write .github/workflows/pages.yml if it is not there")
    w.add_argument("--force", action="store_true", help="replace an existing pages.yml")
    a = ap.parse_args(argv)
    if a.cmd == "workflow":
        print(workflow(_base(), a.force))
        return 0
    base = _base()
    if a.cmd == "check":
        try:
            r = check(Path(a.site) if a.site else base / "site", base)
        except SiteError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        for line in r.ok:
            print(f"ok {line}")
        for line in r.unchecked:
            print(f"not checked {line} (no doc in front matter)")
        for line in r.problems:
            print(f"FAIL {line}")
        jsonout.put(ok=r.ok, problems=r.problems, unchecked=r.unchecked)
        return 1 if r.problems else 0
    try:
        n = build(Path(a.site) if a.site else base / "site", Path(a.out) if a.out else base / "_site",
                  Path(a.library) if a.library else None)
    except SiteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"built {n} pages into {a.out or base / '_site'}")
    jsonout.put(pages=n, out=str(a.out or base / "_site"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
