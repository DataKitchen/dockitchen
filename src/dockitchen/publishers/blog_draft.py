"""Write the document as a DRAFT blog post into the datakitchen-website repo.

Never runs git: pushing that repo deploys the live site.
"""
from __future__ import annotations

import datetime
import re
import shutil

import yaml
from pathlib import Path

from dockitchen.engine.document import Document, Element, ImageRef

from . import PublishResult, published_by_this_doc, require_site_repo

BLOG_DIR = Path("sites/main/src/content/blog")
# Pharma-only posts live in the pharma site (pharma.datakitchen.io only); their images still go under main's public/.
BLOG_DIRS = {"main": BLOG_DIR, "pharma": Path("sites/pharma/src/content/blog")}
PUBLIC_DIR = Path("sites/main/public")
SLUG_RE = re.compile(r"[a-z0-9-]+")


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _default_repo() -> Path:
    """The workspace's site_repo (the website repo this publisher writes into)."""
    from dockitchen.workspace import settings
    repo = settings().site_repo
    if repo is None:
        raise ValueError("set site_repo in dockitchen.workspace.yaml or pass --set site_repo=<path>")
    return repo


DEFAULT_TAGS = {"main": ["Data Quality", "DataOps TestGen"], "pharma": ["Pharma", "Data Quality"]}
# Closing cards from the blog style guide. Pharma posts live on pharma.datakitchen.io: its own contact page.
DEFAULT_CTA = {
    "main": [{"text": "Install Open Source TestGen", "subtext": "Free, no vendor lock-in", "url": "/install/testgen/"},
             {"text": "Request a Demo", "subtext": "See TestGen Enterprise", "url": "/request-a-demo/"}],
    "pharma": [{"text": "Talk to Our Data Team", "subtext": "A dedicated data team for your commercial and clinical data",
                "url": "/contact/"}],
}
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
# Emphasis markers (_x_, *x*, **x**): the plain-text mirrors are shown and quoted as text, so drop them.
_EMPH = re.compile(r"(?<![\w*])(\*\*|\*|_)(?=\S)(.+?)(?<=\S)\1(?![\w*])")


def _plain(s: str) -> str:
    return _EMPH.sub(r"\2", _LINK.sub(r"\1", s))


def _geo_split(elements):
    """(key point elements, FAQ elements incl. its ## heading, everything else)."""
    kp, faq, rest, cur = [], [], [], None
    for e in elements:
        if e.kind == "heading" and e.level == 2:
            t = e.text.strip().lower()
            cur = "kp" if t in ("key points", "key takeaways") else "faq" if t in ("faq", "frequently asked questions") else None
            if cur == "faq":
                faq.append(Element(e.id, "heading", 2, "FAQ"))
                continue
            if cur == "kp":
                continue
        if e.kind == "paragraph" and e.text.strip() == "---":
            continue                                                       # the FAQ rule is added back on output
        (kp if cur == "kp" else faq if cur == "faq" else rest).append(e)
    return kp, faq, rest


def _takeaways(elements) -> list[str]:
    out = []
    for e in elements:
        if e.kind != "paragraph":
            continue
        for line in e.text.splitlines():
            line = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line).strip()
            if line:
                out.append(_plain(line))
    return out


def _faq_pairs(elements) -> list[dict]:
    """Plain-text mirror of the visible FAQ (no link syntax), as the site's FAQPage schema needs."""
    out, q = [], None
    for e in elements:
        if e.kind == "heading" and (e.level or 0) >= 3:
            q = e.text.strip()
        elif e.kind == "paragraph" and q:
            out.append({"title": q, "text": " ".join(_plain(e.text).split())})
            q = None
    return out


def _make_webp(repo: Path, img_dir: Path):
    """Run the site's own WebP generator on this post's image folder. Returns a note if it could not run."""
    import subprocess
    site_main = repo / "sites" / "main"
    script = repo / "shared" / "scripts" / "generate-webp.mjs"
    if not script.exists():
        return "WebP not generated: shared/scripts/generate-webp.mjs not found"
    try:
        r = subprocess.run(["node", str(script), str(img_dir.relative_to(site_main))], cwd=site_main,
                           capture_output=True, text=True, timeout=300)
        return None if r.returncode == 0 else "WebP not generated: " + (r.stderr or r.stdout).strip()[-300:]
    except (OSError, subprocess.SubprocessError) as e:
        return f"WebP not generated ({e}); run `npm run generate-webp` in sites/main"


def _front(path: Path) -> dict:
    text = path.read_text()
    if not text.startswith("---"):
        return {}
    try:
        return yaml.safe_load(text.split("---", 2)[1]) or {}
    except yaml.YAMLError:
        return {}


def _unresolved(im) -> bool:
    """An image the site cannot show yet: an open placeholder or a file still under build/."""
    return im.placeholder or im.path.startswith("build/")


def _render_body(doc: Document) -> str:
    blocks, fig = [], 0
    for e in doc.elements:
        if e.kind == "title":
            continue
        if e.kind == "image" and e.image and _unresolved(e.image):
            alt = e.image.alt.replace("--", "- -") or e.id
            blocks.append(f"<!-- TODO image: {alt} -->")
        elif e.kind == "image" and e.image:
            # Site convention (blog and answers): alt text on the image, then an italic "Figure N:" caption line.
            fig += 1
            cap = e.image.caption.strip()
            blocks.append(f"![{e.image.alt}]({e.image.path})" + (f"\n_Figure {fig}: {cap}_" if cap else ""))
        else:
            blocks.append(Document([e]).render(markers=False).strip("\n"))
    return "\n\n".join(blocks) + "\n" if blocks else ""


def blog_draft(doc: Document, settings: dict) -> PublishResult:
    for key in ("slug", "description"):
        if not settings.get(key):
            raise ValueError(f"blog_draft needs setting: {key}")
    slug, description = str(settings["slug"]), settings["description"]
    if not SLUG_RE.fullmatch(slug):
        raise ValueError(f"blog_draft slug {slug!r} must be lowercase letters, digits and hyphens")
    tags = list(settings.get("tags") or [])
    date = settings.get("date") or datetime.date.today()
    if isinstance(date, str):
        date = datetime.date.fromisoformat(date)
    elif isinstance(date, datetime.datetime):
        date = date.date()
    repo = Path(settings.get("site_repo") or _default_repo())
    require_site_repo(repo)
    site = str(settings.get("site") or "main")
    if site not in BLOG_DIRS:
        raise ValueError(f"blog_draft site {site!r} must be one of {', '.join(BLOG_DIRS)}")
    blog_dir = BLOG_DIRS[site]
    path = repo / blog_dir / f"{date:%Y}" / f"{date:%m-%d}-{slug}.md"
    # Published already (Chris, 2026-12-01): when this document wrote that file (published.json), overwrite it in place,
    # keeping its date, its draft flag (a live post stays live) and the front matter this document does not own; set
    # `updated`. Someone else's post with the same slug is refused unless overwrite=true is passed explicitly.
    same = re.compile(rf"\d{{2}}-\d{{2}}-{re.escape(slug)}\.md")  # MM-DD-<slug>.md, any year
    taken = sorted(f for d in BLOG_DIRS.values() for f in (repo / d).glob(f"**/*-{slug}.md") if same.fullmatch(f.name))
    existing, overwrote = {}, None
    if taken:
        other = [f for f in taken if (repo / blog_dir) not in f.parents]
        if other:
            raise FileExistsError(f"slug {slug!r} is already used by {other[0]} on the other site; pick another slug")
        ow = str(settings.get("overwrite", "auto")).lower()
        if ow == "false" or (ow != "true" and not published_by_this_doc(settings.get("doc_root"), taken[0])):
            raise FileExistsError(f"slug {slug!r} is already used by {taken[0]}, which this document did not publish; "
                                  "pick another slug (or pass overwrite=true to replace it)")
        path, overwrote = taken[0], str(taken[0])
        existing = _front(path)
        if existing.get("date"):
            ed = existing["date"]
            date = ed if isinstance(ed, datetime.date) else datetime.date.fromisoformat(str(ed)[:10])

    title = next((e.text for e in doc.elements if e.kind == "title"), "")
    tags = tags or list(existing.get("tags") or []) or list(settings.get("default_tags") or DEFAULT_TAGS[site])   # destination file default_tags (Phase 1)
    # SEO/GEO block (Chris, 2026-12-01; rules in the website repo's .claude/docs/blog-style-guide.md and geo-checklist.md):
    # `## Key points` becomes key_takeaways; `## FAQ` stays as the last section (after a --- rule) and is mirrored as
    # plain text in `faq`. geo=false skips this for short posts and news.
    geo = str(settings.get("geo", "true")).lower() != "false"
    key_points, faq_elems, rest = _geo_split(doc.elements)
    takeaways = _takeaways(key_points)
    faq = _faq_pairs(faq_elems)
    if geo:
        problems = []
        if len(takeaways) < 3:
            problems.append(f"a '## Key points' section with 3-6 standalone claims (found {len(takeaways)})")
        if len(faq) < 5:
            problems.append(f"a '## FAQ' section with 5-6 questions as ### headings (found {len(faq)})")
        elif faq[0]["title"].strip().lower() != "what are the key points in this blog?":
            problems.append("the first FAQ question must be 'What are the key points in this blog?'")
        bad = [q["title"] for q in faq if not q["title"].strip().endswith("?")]
        if bad:
            problems.append("every FAQ heading must be a question ending in '?': " + "; ".join(bad[:3]))
        if problems:
            raise ValueError("blog_draft needs the SEO/GEO block: " + " and ".join(problems)
                             + ". Run the GEO step (writer/docs/geo-step.md) first, or pass geo=false for a short post.")
    doc = Document(rest + ([Element("rule:faq", "paragraph", None, "---")] + faq_elems if faq_elems else []))
    # Images (Chris, 2026-12-01): copy each rendered file to /images/blog/YYYY/MM/<slug>/ and point the post at it.
    doc_root = Path(settings.get("doc_root") or ".")
    copied, copied_src, hero_url, used = [], set(), None, set()
    elems = []
    site_og = None
    for e in doc.elements:
        if (e.id == "img:hero" and e.kind == "image" and e.image and not _unresolved(e.image)
                and e.image.path.startswith("/images/") and (repo / PUBLIC_DIR / e.image.path.lstrip("/")).is_file()):
            # A hero already on the site (a revision of a live post reusing site images): it is the post's
            # front-matter image, not a body image; its social card is the `<stem>-og.jpg` beside it, if there is one.
            hero_url = e.image.path
            og_rel = Path(hero_url.lstrip("/")).with_name(Path(hero_url).stem + "-og.jpg")
            if (repo / PUBLIC_DIR / og_rel).is_file():
                site_og = {"ogImage": "/" + og_rel.as_posix(), "ogImageWidth": 1200, "ogImageHeight": 627,
                           "ogImageAlt": e.image.alt or ""}
            continue
        if e.kind == "image" and e.image and not _unresolved(e.image) and not e.image.path.startswith(("http", "/")):
            src = doc_root / e.image.path
            if src.is_file():
                name, k = src.name, 2
                while name in used:                                      # two figures called chart.png
                    name = f"{src.stem}-{k}{src.suffix}"; k += 1
                used.add(name)
                rel = Path("images/blog") / f"{date:%Y}" / f"{date:%m}" / slug / name
                (repo / PUBLIC_DIR / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, repo / PUBLIC_DIR / rel)
                copied.append(str(repo / PUBLIC_DIR / rel)); copied_src.add(e.image.path)
                url = "/" + rel.as_posix()
                if e.id == "img:hero":
                    hero_url = url
                    continue          # the hero is the post's image: front matter, not body
                e = Element(e.id, "image", None, e.text, ImageRef(url, e.image.alt, e.image.caption, False))
        elems.append(e)
    orig, doc = doc.elements, Document(elems)
    # Image sizing: the site serves WebP (+ -400/-800 variants); make them now and point the post at the .webp.
    webp_note = None
    if copied:
        img_dir = (repo / PUBLIC_DIR / "images/blog" / f"{date:%Y}" / f"{date:%m}" / slug)
        webp_note = _make_webp(repo, img_dir)
        def to_webp(url):
            w = Path(url).with_suffix(".webp").as_posix()
            return w if (repo / PUBLIC_DIR / w.lstrip("/")).exists() else url
        doc = Document([Element(e.id, "image", None, e.text, ImageRef(to_webp(e.image.path), e.image.alt, e.image.caption, False))
                        if e.kind == "image" and e.image and e.image.path.startswith("/images/") else e for e in doc.elements])
        hero_png = hero_url
        hero_url = to_webp(hero_url) if hero_url else None
    # Social card: a JPEG twin of the hero at 1200x627 (dk_brand writes <hero>-og.jpg beside the hero).
    og = None
    hero_el = next((e for e in orig if e.id == "img:hero" and e.kind == "image" and e.image), None)
    if hero_el and hero_url:
        og_src = (doc_root / hero_el.image.path).with_name(Path(hero_el.image.path).stem + "-og.jpg")
        if og_src.is_file():
            og_rel = Path(hero_png.lstrip("/")).with_name(og_src.name)
            shutil.copy2(og_src, repo / PUBLIC_DIR / og_rel)
            copied.append(str(repo / PUBLIC_DIR / og_rel))
            og = {"ogImage": "/" + og_rel.as_posix(), "ogImageWidth": 1200, "ogImageHeight": 627,
                  "ogImageAlt": hero_el.image.alt or title}
    if og is None and site_og:
        og = {**site_og, "ogImageAlt": site_og["ogImageAlt"] or title}
    body = _render_body(doc)
    owned = {"title", "description", "author", "date", "updated", "tags", "draft", "image", "slug", "key_takeaways", "faq",
             "ogImage", "ogImageWidth", "ogImageHeight", "ogImageAlt", "schemaType", "cta"}
    extra = {}
    if takeaways:
        extra["key_takeaways"] = takeaways
    if faq:
        extra["faq"] = faq
    if og:
        extra.update(og)
    if settings.get("schemaType") or existing.get("schemaType"):
        extra["schemaType"] = settings.get("schemaType") or existing.get("schemaType")
    cta = existing.get("cta") or DEFAULT_CTA.get(site)
    if cta:
        extra["cta"] = cta
    keep = {k: v for k, v in existing.items() if k not in owned}
    draft = existing.get("draft", True) if overwrote else True
    if settings.get("draft") is not None:   # an explicit setting wins (the publish queue sends draft=false)
        draft = str(settings["draft"]).lower() != "false"
    front = "\n".join([
        "---",
        f"title: {_q(title)}",
        f"description: {_q(description)}",
        f"author: {_q(settings.get('author') or 'Chris Bergh')}",   # --set author="Gil Benghiat" (Gil, 2026-12-02)
        f"date: {date:%Y-%m-%d}",
        *([f"updated: {datetime.date.today():%Y-%m-%d}"] if overwrote else []),
        "tags: [" + ", ".join(_q(t) for t in tags) + "]",
        f"draft: {'true' if draft else 'false'}",
        *([f"image: {_q(hero_url or existing.get('image'))}"] if (hero_url or existing.get("image")) else []),
        f"slug: {_q(slug)}",
        *([yaml.safe_dump(extra, sort_keys=False, allow_unicode=True, width=10**6).rstrip("\n")] if extra else []),
        *([yaml.safe_dump(keep, sort_keys=False, allow_unicode=True, width=10**6).rstrip("\n")] if keep else []),
        "---",
    ])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(front + "\n\n" + body)

    images = [(e.id, e.image) for e in orig if e.kind == "image" and e.image]
    left = [im.path for _, im in images if not im.placeholder and im.path not in copied_src
            and not (im.path.startswith("/") and (repo / PUBLIC_DIR / im.path.lstrip("/")).is_file())]  # already on the site
    return PublishResult("blog_draft", {
        "path": str(path),
        "open_placeholders": [i for i, im in images if im.placeholder],
        "site": site,
        "overwrote": overwrote,
        "images_copied": copied,
        "tags": tags,
        "key_takeaways": len(takeaways),
        "faq_questions": len(faq),
        "og_image": (og or {}).get("ogImage"),
        **({"webp_note": webp_note} if webp_note else {}),
        "images_to_copy": left,
        **({"images_note": "these images were not copied into the website; copy them and fix the paths by hand"} if left else {}),
        "note": "draft written; not committed or pushed",
    })
