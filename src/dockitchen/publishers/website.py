"""The `website` destination: write the document as a Markdown page into the workspace's site folder.

Settings: `site_dir` (a folder inside the workspace, default `site`; it must exist), `section` (a folder in it,
default `pages`), `slug` (default: from the title), `date` (YYYY-MM-DD, default today), `description` (default: the
document's first paragraph, cut short), `update` (true to replace a page that is already there; without it a publish
never overwrites). The page is `<site_dir>/<section>/<slug>.md`: front matter `{title, date, description}`, then the
document without its title heading and without marker comments. The record is `{path, slug}`, with `path` relative to
the workspace root. `dockitchen site build` turns the folder into a web site. Never runs git."""
from __future__ import annotations

import datetime
import re
from pathlib import Path

import yaml

from dockitchen.engine.document import Document

from .base import PublishResult, slug_of, title_of

SECTION_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
DESCRIPTION_MAX = 160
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


class WebsiteDestination:
    name = "website"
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

    def _plan(self, doc, settings: dict) -> tuple[Path, Path, str]:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if not title_of(doc).strip():
            raise ValueError("website needs a document with a title")
        root, site = self._site(settings)
        slug = slug_of(doc, settings)
        return root, site / settings.get("section", "pages") / f"{slug}.md", slug

    def preview(self, doc, settings: dict) -> str:
        root, target, _ = self._plan(doc, settings)
        verb = "replace" if target.exists() else "write"
        return f"would {verb} the page {target.relative_to(root).as_posix()}"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        root, target, slug = self._plan(doc, settings)
        rel = target.relative_to(root).as_posix()
        if target.exists() and not _flag(settings.get("update", False)):
            raise ValueError(f"refusing to overwrite {rel}: set update: true to replace it")
        if dry_run:
            return PublishResult(target="(dry run)", record={"path": rel, "slug": slug})
        date = datetime.date.fromisoformat(str(settings["date"])) if settings.get("date") is not None \
            else datetime.date.today()
        front = {"title": title_of(doc).strip(), "date": date,
                 "description": str(settings.get("description") or describe(doc))}
        body = Document([e for e in doc.elements if e.kind != "title"]).render(markers=False).strip("\n")
        text = "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=10**6) + f"---\n\n{body}\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return PublishResult(target="website", record={"path": rel, "slug": slug})


DESTINATION = WebsiteDestination
