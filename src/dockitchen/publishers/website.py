"""The `website` destination: write the document as a Markdown page into the workspace's site folder.

Settings: `site_dir` (a folder inside the workspace, default `site`; it must exist), `section` (a folder in it,
default `pages`), `slug` (default: from the title), `date` (YYYY-MM-DD, default today), `description` (default: the
document's first paragraph, cut short), `update` (true to replace any page that is already there; without it a
publish replaces only a page whose front matter `doc` is this document, and refuses any other). The page is
`<site_dir>/<section>/<slug>.md`: front matter `{title, date, description, doc}` (`doc` is the document's name,
left out when unknown), then the document without its title heading and without marker comments. Each image of the
document that is a local file (a path relative to the document folder), as an image element or as `![alt](path)`
inside a paragraph, is copied to `<site_dir>/<section>/<slug>/<name>` and its link becomes `<name>`, which is where
`site build` puts the page's index.html; an image outside the document folder (`..`, an absolute path, a symlink
out) or missing refuses the publish. A URL is left as it is. The record is `{path, slug}` (plus `images`, the
copied files, when there are any), with paths relative to the workspace root. `dockitchen site build` turns the
folder into a web site; `dockitchen site check` says whether the pages still match what their documents published.
`unpublish` (0.5.2) hides the page and keeps the file: it sets `draft: true` in the page's front matter, which
`site build` leaves out; a publish again writes the page without it. `draft: true` (0.6.2: what every publish an agent
makes carries when `publish: agents_live` is false, live_gate.py) writes the page with `draft: true` in its front matter from the start, so it never shows
on the site, and the record says `draft: true`. Never runs git."""
from __future__ import annotations

import dataclasses
import datetime
import re
import shutil
from pathlib import Path

import yaml

from dockitchen.engine.document import Document

from .base import PublishResult, doc_name, set_draft, slug_of, title_of

SECTION_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
DESCRIPTION_MAX = 160
URL_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*:|//|#)")
FENCE_RE = re.compile(r"\s*(```|~~~)")
# a code span (left alone) or an image `![alt](path "title")` / `![alt](<path with spaces>)`
INLINE_RE = re.compile(r"(?P<code>(`+).*?(?<!`)\2(?!`))|!\[(?P<alt>[^\]]*)\]\((?:<(?P<angle>[^>\n]+)>|(?P<plain>[^)\s<]+))(?P<rest>(?:\s+[^)]*)?)\)")
_YES, _NO = {"true", "yes", "1"}, {"false", "no", "0", ""}


def _flag(value) -> bool | None:
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    return True if s in _YES else False if s in _NO else None


def _plain(text: str) -> str:
    """Markdown with its marks taken off, on one line."""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"`+([^`]*)`+|\*\*|__|(?<![\w*])\*(?=\S)|(?<=\S)\*(?![\w*])", lambda m: m.group(1) or "", text)
    return " ".join(text.split())


def describe(doc) -> str:
    """The first paragraph of prose, plain, cut at a word near DESCRIPTION_MAX characters."""
    for e in doc.elements:
        if e.kind in ("title", "heading", "image"):
            continue
        if re.match(r"```|~~~|[-*+] |\d+[.)] |\||>", e.text):
            continue
        text = _plain(e.text)
        if len(text) <= DESCRIPTION_MAX:
            return text
        return text[:DESCRIPTION_MAX + 1].rsplit(" ", 1)[0].rstrip(".,;:!?-") + "..."
    return ""


@dataclasses.dataclass
class Page:
    """What a document becomes on the site: the file (`path`, set when planned for a site), its text, and the
    images to copy beside it as (source file, name)."""
    path: Path
    text: str
    images: list[tuple[Path, str]]


class WebsiteDestination:
    name = "website"
    drafts = True           # it can hold a draft (live_gate.can_draft): `draft: true` keeps the page off the site
    CONTRACT_SETTINGS = {"section": "pages"}

    def validate(self, settings: dict) -> list[str]:
        problems = []
        section = settings.get("section", "pages")
        if not isinstance(section, str) or not SECTION_RE.fullmatch(section):
            problems.append(f"website section {section!r} must be lowercase letters, digits and hyphens")
        if settings.get("slug") is not None:
            try:
                slug_of(None, {"slug": settings["slug"]})
            except ValueError as e:
                problems.append(f"website {e}")
        if settings.get("date") is not None:
            try:
                datetime.date.fromisoformat(str(settings["date"]))
            except ValueError:
                problems.append(f"website date {settings['date']!r} must be YYYY-MM-DD")
        if "update" in settings and _flag(settings["update"]) is None:
            problems.append(f"website update must be true or false, got {settings['update']!r}")
        if not problems:
            try:
                self._site(settings)
            except ValueError as e:
                problems.append(str(e))
        return problems

    @staticmethod
    def _site(settings: dict) -> tuple[Path, Path]:
        """(workspace root, the site folder); ValueError when it is outside the root or is not there."""
        from dockitchen import workspace
        try:
            root = workspace.settings().root.resolve()
        except workspace.WorkspaceError as e:
            raise ValueError(f"website needs a workspace to write into: {e}") from None
        name = settings.get("site_dir", "site")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("website site_dir must be a folder name inside the workspace")
        site = (root / name).resolve()
        if not site.is_relative_to(root) or site == root:
            raise ValueError(f"website site_dir {name!r} must stay inside the workspace ({root})")
        if not site.is_dir():
            raise ValueError(f"website site_dir {name!r} does not exist (make the folder {site} first)")
        return root, site

    @staticmethod
    def _resolver(settings: dict):
        """(resolve, images): `resolve(path)` is the name next to the page for a local image path, or None for a URL;
        ValueError for one outside the document folder (after symlinks) or not there. `images` fills with
        (source file, name), one per file. Two files with one name: the later is `<n>-name`."""
        images: list[tuple[Path, str]] = []
        names: dict[Path, str] = {}

        def resolve(path: str) -> str | None:
            if URL_RE.match(path):
                return None
            if not settings.get("doc_root"):
                raise ValueError(f"website needs doc_root to copy the image {path}")
            folder = Path(str(settings["doc_root"])).resolve()
            src = (folder / path).resolve()
            if not src.is_relative_to(folder):
                raise ValueError(f"website: the image {path} is outside the document folder {folder}")
            if not src.is_file():
                raise ValueError(f"website: the image {path} is not there ({src})")
            name = names.get(src)
            if name is None:
                name = src.name if src.name not in names.values() else f"{len(names) + 1}-{src.name}"
                names[src] = name
                images.append((src, name))
            return name

        return resolve, images

    def page(self, doc, settings: dict) -> Page:
        """The page the document makes under these settings (`date`, `description`, `doc_root`), without writing
        anything; ValueError for an image that is outside the document folder or missing."""
        resolve, images = self._resolver(settings)
        elements = []
        for e in doc.elements:
            if e.kind == "image" and e.image is not None and not e.image.placeholder and e.image.path:
                name = resolve(e.image.path)
                if name is not None:
                    e = dataclasses.replace(e, image=dataclasses.replace(e.image, path=name))
            elif e.kind == "paragraph":
                def relink(m):
                    if m.group("code"):
                        return m.group(0)
                    name = resolve(m.group("angle") or m.group("plain"))
                    if name is None:
                        return m.group(0)
                    shown = f"<{name}>" if re.search(r"[\s()]", name) else name
                    return f"![{m.group('alt')}]({shown}{m.group('rest')})"
                lines, fenced = [], False
                for line in e.text.split("\n"):
                    if FENCE_RE.match(line):
                        fenced = not fenced
                    elif not fenced and not line.startswith(("    ", "\t")):
                        line = INLINE_RE.sub(relink, line)
                    lines.append(line)
                e = dataclasses.replace(e, text="\n".join(lines))
            elements.append(e)
        date = datetime.date.fromisoformat(str(settings["date"])) if settings.get("date") is not None \
            else datetime.date.today()
        front = {"title": title_of(doc).strip(), "date": date,
                 "description": str(settings.get("description") or describe(doc))}
        if doc_name(settings):
            front["doc"] = doc_name(settings)
        if _flag(settings.get("draft")) is True:
            front["draft"] = True
        body = Document([e for e in elements if e.kind != "title"]).render(markers=False).strip("\n")
        text = "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=10**6) + f"---\n\n{body}\n"
        return Page(Path(), text, images)

    def _plan(self, doc, settings: dict) -> tuple[Path, Path, str, Page]:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if not title_of(doc).strip():
            raise ValueError("website needs a document with a title")
        root, site = self._site(settings)
        slug = slug_of(doc, settings)
        target = site / settings.get("section", "pages") / f"{slug}.md"
        page = dataclasses.replace(self.page(doc, settings), path=target)
        folder = target.with_suffix("")
        for p in (target.parent, target, folder, *(folder / name for _, name in page.images)):
            if p.is_symlink():
                raise ValueError(f"website: {p.relative_to(root).as_posix()} is a symlink; the website destination "
                                 f"never writes through one")
        return root, target, slug, page

    def live_page(self, doc, settings: dict) -> str | None:
        """The page a publish with `settings` would write (`doc`: the document, for a slug from its title; None when
        only `slug` may say), as a workspace path, when it is there and live (its front matter has no `draft: true`);
        else None. Agents may not change a live page (live_gate.py), whichever document or version put it there."""
        try:
            if not settings.get("slug") and doc is None:
                return None
            root, site = self._site(settings)
            target = site / settings.get("section", "pages") / f"{slug_of(doc, settings)}.md"
            if not target.is_file():
                return None
            from dockitchen.site_cli import split_front
            rel = target.relative_to(root).as_posix()
            front = split_front(target.read_bytes().decode("utf-8").replace("\r\n", "\n"), rel)[0]
        except Exception:  # noqa: BLE001 - a page that cannot be read is treated as live: an agent leaves it alone
            return "a page that cannot be read"
        return None if _flag(front.get("draft")) is True else rel

    def preview(self, doc, settings: dict) -> str:
        root, target, _, _ = self._plan(doc, settings)
        if target.exists():
            self._may_replace(target, target.relative_to(root).as_posix(), settings)
        verb = "replace" if target.exists() else "write"
        return f"would {verb} the page {target.relative_to(root).as_posix()}"

    @staticmethod
    def _may_replace(target: Path, rel: str, settings: dict) -> None:
        """ValueError unless the page may be overwritten: `update: true`, or its front matter `doc` is this document."""
        if _flag(settings.get("update", False)):
            return
        from dockitchen.site_cli import SiteError, split_front
        try:
            other = str(split_front(target.read_bytes().decode("utf-8").replace("\r\n", "\n"), rel)[0].get("doc") or "")
        except (SiteError, OSError, UnicodeDecodeError):
            other = ""
        if other and other == doc_name(settings):
            return
        who = f"it is {other}'s page" if other else "it has no doc in its front matter"
        raise ValueError(f"refusing to overwrite {rel}: {who} (set update: true to replace it)")

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        root, target, slug, page = self._plan(doc, settings)
        rel = target.relative_to(root).as_posix()
        if target.exists():
            self._may_replace(target, rel, settings)
        if dry_run:
            return PublishResult(target="(dry run)", record={"path": rel, "slug": slug})
        folder = target.with_suffix("")
        copied = []
        for src, name in page.images:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, folder / name)
            copied.append((folder / name).relative_to(root).as_posix())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(page.text.encode("utf-8"))      # LF on every OS: the same bytes everywhere
        return PublishResult(target="website", record={"path": rel, "slug": slug, **({"images": copied} if copied else {}),
                                                       **({"draft": True} if _flag(settings.get("draft")) else {})})

    def unpublish(self, doc, settings: dict, record: dict) -> PublishResult:
        """Hide the page `record` names and keep the file: `draft: true` in its front matter (base.set_draft)."""
        from dockitchen import workspace
        rel = str(record.get("path") or "")
        if not rel:
            raise ValueError("website: the publish record names no page")
        root = workspace.settings().root.resolve()
        target = root / rel
        if target.is_symlink() or not target.resolve().is_relative_to(root):
            raise ValueError(f"website: {rel} is outside the workspace or a symlink; the website destination never "
                             f"writes through one")
        if not target.is_file():
            raise ValueError(f"website: the page {rel} is not there any more")
        text = target.read_bytes().decode("utf-8")
        target.write_bytes(set_draft(text, rel).encode("utf-8"))
        return PublishResult(target="website", record={"path": rel, "slug": record.get("slug") or target.stem,
                                                       "draft": True})


DESTINATION = WebsiteDestination
