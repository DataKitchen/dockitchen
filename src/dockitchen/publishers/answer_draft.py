"""Write the document as an /answers/ page into the datakitchen-website repo.

The answers collection keeps the quotable parts in front matter, so the document
carries them as sections the publisher reads by heading:

- `## Answer`: its first paragraph becomes `answer` (40-60 words).
- `## Key takeaways`: each paragraph becomes one `key_takeaways` item.
- `## FAQ`: each `###` subheading is a question, its first paragraph the answer.

Everything else after the title is the body. Images are copied into
`public/images/answers/<slug>/` and their paths rewritten to the site URL.

Never runs git: pushing that repo deploys the live site.
"""
from __future__ import annotations

import datetime
import re
import shutil
from pathlib import Path

import yaml

from dockitchen.engine.document import Document, Element, ImageRef

from . import PublishResult, published_by_this_doc, require_site_repo

ANSWERS_DIR = Path("sites/main/src/content/answers")
PUBLIC_DIR = Path("sites/main/public")
IMAGES_DIR = PUBLIC_DIR / "images/answers"
SLUG_RE = re.compile(r"[a-z0-9-]+")
LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
FRONT_SECTIONS = {"h:answer", "h:key-takeaways", "h:faq"}


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip() + '"'


def _default_repo() -> Path:
    """The workspace's site_repo (the website repo this publisher writes into)."""
    from dockitchen.workspace import settings
    repo = settings().site_repo
    if repo is None:
        raise ValueError("set site_repo in dockitchen.workspace.yaml or pass --set site_repo=<path>")
    return repo


def _plain(text: str) -> str:
    """Markdown links to their text: `answer` and takeaways are quoted as plain text."""
    return LINK_RE.sub(r"\1", text).strip()


def _html_links(text: str) -> str:
    """FAQ text may carry inline <a> links; the schema strips tags for JSON-LD."""
    return LINK_RE.sub(r'<a href="\2">\1</a>', text).strip()


def split_sections(doc: Document) -> tuple[str, dict[str, list[Element]], list[Element]]:
    """(title, {section heading id: its elements}, body elements). A section runs to
    the next level-2 heading; `###` subsections stay inside their section."""
    title, sections, body = "", {}, []
    current = None
    for e in doc.elements:
        if e.kind == "title":
            title = e.text
            continue
        if e.kind == "heading" and e.level == 2:
            # A reloaded answer (load_answer after earlier versions) gets h:answer-2 etc.: ids are never reused.
            base = re.sub(r"-\d+$", "", e.id or "")
            current = base if base in FRONT_SECTIONS else None
            if current:
                sections[current] = []
                continue
        # An HTML block (a <figure> hero loaded back with load_answer) is body, even under a front section.
        if current and not (e.kind == "paragraph" and e.text.lstrip().startswith("<")):
            sections[current].append(e)
        else:
            body.append(e)
    return title, sections, body


def _faq(elements: list[Element]) -> list[dict]:
    out, q = [], None
    for e in elements:
        if e.kind == "heading":
            q = e.text.strip()
        elif e.kind == "paragraph" and q:
            out.append({"title": q, "text": _html_links(e.text)})
            q = None
    return out


def _as_date(value) -> datetime.date:
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value))


def _read_front(path: Path) -> dict:
    text = path.read_text()
    if not text.startswith("---"):
        raise ValueError(f"{path} has no front matter")
    return yaml.safe_load(text.split("---", 2)[1]) or {}


def _emit(key: str, value) -> list[str]:
    """One front-matter key in the site's style: quoted strings, bare dates and
    booleans, lists of strings or of {title, url}/{title, text} maps."""
    if isinstance(value, bool):
        return [f"{key}: {'true' if value else 'false'}"]
    if isinstance(value, (datetime.date, datetime.datetime)):
        return [f"{key}: {_as_date(value):%Y-%m-%d}"]
    if isinstance(value, str):
        return [f"{key}: {_q(value)}"]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return [f"{key}:"] + [f"  - {_q(v)}" for v in value]
    if isinstance(value, list) and all(isinstance(v, dict) and all(isinstance(x, str) for x in v.values()) for v in value):
        out = [f"{key}:"]
        for item in value:
            first = True
            for k, v in item.items():
                out.append(f"{'  - ' if first else '    '}{k}: {_q(v)}")
                first = False
        return out
    return yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True).rstrip("\n").split("\n")


def answer_draft(doc: Document, settings: dict) -> PublishResult:
    """Write a new answer, or with `update=true` rewrite an existing one: keep its
    `date` and every front-matter field this document does not own, set `updated`."""
    # Only an answer this document published (published.json) is updated automatically; pass update=true otherwise.
    _u = str(settings.get("update", "auto")).lower()
    if _u == "auto" and settings.get("slug"):
        if not SLUG_RE.fullmatch(str(settings["slug"])):
            raise ValueError(f"answer_draft slug {settings['slug']!r} must be lowercase letters, digits and hyphens")
        _p = Path(settings.get("site_repo") or _default_repo()) / ANSWERS_DIR / f"{settings['slug']}.md"
        _u = "true" if _p.exists() and published_by_this_doc(settings.get("doc_root"), _p) else "false"
    update = _u == "true"
    for key in ("slug",) if update else ("slug", "description", "topic"):
        if not settings.get(key):
            raise ValueError(f"answer_draft needs setting: {key}")
    slug = str(settings["slug"])
    if not SLUG_RE.fullmatch(slug):
        raise ValueError(f"answer_draft slug {slug!r} must be lowercase letters, digits and hyphens")
    repo = Path(settings.get("site_repo") or _default_repo())
    require_site_repo(repo)
    path = repo / ANSWERS_DIR / f"{slug}.md"
    if update:
        if not path.exists():
            raise FileNotFoundError(f"update=true but {path} does not exist")
        existing = _read_front(path)
    else:
        if path.exists():
            raise FileExistsError(f"refusing to overwrite {path}")
        existing = {}
    date = settings.get("date") or existing.get("date") or datetime.date.today()
    date = _as_date(date)

    title, sections, body = split_sections(doc)
    if not title.strip().endswith("?"):
        raise ValueError("an answer title is the question and must end in '?'")
    missing = FRONT_SECTIONS - sections.keys()
    if missing:
        raise ValueError(f"answer_draft needs sections: {', '.join(sorted(missing))}")
    answer = next((_plain(e.text) for e in sections["h:answer"] if e.kind == "paragraph"), "")
    takeaways = [_plain(e.text) for e in sections["h:key-takeaways"] if e.kind == "paragraph"]
    faq = _faq(sections["h:faq"])
    if len(takeaways) < 3 or len(faq) < 3:
        raise ValueError(f"an answer needs 3+ key takeaways and 3+ FAQ entries (got {len(takeaways)}, {len(faq)})")

    related = []
    if settings.get("related_file"):
        related = yaml.safe_load(Path(settings["related_file"]).expanduser().read_text()) or []

    # Images: copy each resolved file into the site and point the body at its URL.
    doc_root = Path(settings.get("doc_root") or ".")
    copied, todo = [], []
    out_body = []
    for e in body:
        if e.kind == "image" and e.image:
            im = e.image
            # A site URL the site already serves (e.g. an answer loaded back with load_answer)
            # stays as it is: no copy, no TODO.
            if im.path.startswith("/") and not im.placeholder and (repo / PUBLIC_DIR / im.path.lstrip("/")).is_file():
                out_body.append(e)
                continue
            src = (doc_root / im.path) if not Path(im.path).is_absolute() else Path(im.path)
            if im.placeholder or not src.is_file():
                todo.append(e.id)
                out_body.append(Element(e.id, "paragraph", None, f"<!-- TODO image: {im.alt or e.id} -->"))
                continue
            dest_dir = repo / IMAGES_DIR / slug
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest_dir / src.name)
            copied.append(str(dest_dir / src.name))
            out_body.append(Element(e.id, "image", None, e.text,
                                    ImageRef(f"/images/answers/{slug}/{src.name}", im.alt, im.caption, False)))
        else:
            out_body.append(e)
    blocks, fig = [], 0
    for e in out_body:
        if e.kind == "image" and e.image:
            # Site convention (blog and answers): the alt text on the image, then an
            # italic "Figure N:" caption line.
            fig += 1
            cap = f"\n_Figure {fig}: {e.image.caption.strip()}_" if e.image.caption.strip() else ""
            blocks.append(f"![{e.image.alt}]({e.image.path}){cap}")
        else:
            blocks.append(Document([e]).render(markers=False).strip("\n"))
    text = "\n\n".join(b for b in blocks if b) + "\n"
    webp_note = None
    if copied:     # image sizing: the site serves WebP (+ -400/-800 variants); make them and point the page at the .webp
        from .blog_draft import _make_webp
        webp_note = _make_webp(repo, repo / IMAGES_DIR / slug)
        for c in copied:
            w = Path(c).with_suffix(".webp")
            if w.exists():
                text = text.replace(f"/images/answers/{slug}/{Path(c).name}", f"/images/answers/{slug}/{w.name}")

    fm: dict = dict(existing)
    # Social card (Chris, 2026-12-01): the hero's 1200x627 JPEG twin (<hero>-og.jpg, written by dk_brand) becomes ogImage.
    hero = next((e for e in doc.elements if e.id == "img:hero" and e.kind == "image" and e.image and not e.image.placeholder), None)
    if hero:
        hp = doc_root / hero.image.path if not Path(hero.image.path).is_absolute() else Path(hero.image.path)
        og_src = hp.with_name(hp.stem + "-og.jpg")
        if og_src.is_file():
            dest = repo / IMAGES_DIR / slug
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(og_src, dest / og_src.name)
            fm.update({"ogImage": f"/images/answers/{slug}/{og_src.name}", "ogImageWidth": 1200, "ogImageHeight": 627,
                       "ogImageAlt": hero.image.alt or title})
    fm["title"] = title
    for key in ("seo_title", "description", "audience", "topic", "about_product"):
        if settings.get(key):
            fm[key] = str(settings[key])
    fm.setdefault("audience", "data-teams")
    fm.setdefault("author", "Chris Bergh")
    fm["answer"] = answer
    fm["date"] = date
    if update:
        fm["updated"] = _as_date(settings.get("updated") or datetime.date.today())
    if "draft" in settings and settings["draft"] is not None:
        fm["draft"] = str(settings["draft"]).lower() != "false"
    if not update:
        fm.setdefault("draft", True)  # an update keeps the page's own draft state, or its absence
    fm["key_takeaways"] = takeaways
    if related:
        fm["related"] = related
    fm["faq"] = faq

    # New pages get the site's usual key order; an update keeps the file's order
    # and slots `updated` right after `date`.
    order = ["title", "seo_title", "description", "answer", "audience", "topic", "author",
             "date", "updated", "about_product", "draft", "key_takeaways", "related", "faq"]
    keys = list(existing) if update else [k for k in order if k in fm]
    keys += [k for k in order if k in fm and k not in keys]
    keys += [k for k in fm if k not in keys]
    if "updated" in keys:
        keys.remove("updated")
        keys.insert(keys.index("date") + 1, "updated")
    lines = ["---"]
    for k in keys:
        lines += _emit(k, fm[k])
    lines.append("---")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n\n" + text)

    return PublishResult("answer_draft", {
        **({"webp_note": webp_note} if webp_note else {}),
        "path": str(path),
        "images_copied": copied,
        "open_placeholders": todo,
        "note": ("answer updated" if update else "answer written") + "; not committed or pushed",
    })
