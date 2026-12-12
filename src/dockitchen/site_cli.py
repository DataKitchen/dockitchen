"""`dockitchen site`: turn the workspace's site folder into a web site (Step 2.2b Task 9).

    dockitchen site build [--site site] [--out _site] [--library DIR]
    dockitchen site workflow [--force]

`build` renders every `<site>/**/*.md` to `<out>/**/index.html` (front matter: `title`, `date`, `description`) and
writes `<out>/index.html`: the page `<site>/index.md` (if there is one) and a list of the other pages, newest first.
The page frame is `<site>/_layout.html` with `{{title}}` and `{{content}}`, or a plain built-in one. Other files in
the site folder are copied as they are. The output depends only on the files, so two builds are byte-identical.
`workflow` writes `.github/workflows/pages.yml` (a GitHub Pages deploy) unless the file is there.
"""
from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import sys
from pathlib import Path

import yaml

from dockitchen import __version__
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
    pages = [Page(site, p) for p in files if p.suffix == ".md"]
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
    w = sub.add_parser("workflow", help="write .github/workflows/pages.yml if it is not there")
    w.add_argument("--force", action="store_true", help="replace an existing pages.yml")
    a = ap.parse_args(argv)
    if a.cmd == "workflow":
        print(workflow(_base(), a.force))
        return 0
    base = _base()
    try:
        n = build(Path(a.site) if a.site else base / "site", Path(a.out) if a.out else base / "_site",
                  Path(a.library) if a.library else None)
    except SiteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"built {n} pages into {a.out or base / '_site'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
