"""Writer library page (2026-12-01): every Writer document, newest first, with a small hero image, a link to
its flow canvas, and a "New document" form that sends the request to Claude.

    dockitchen library      # writes <state>/library/index.html + data.json + thumbs/

Publish <state>/library/index.html with files from <state>/library/files.json (paths relative to the workspace root)
and capabilities {"db": {}, "user": {}, "comments": {}}. Its link is in <state>/library.json.
How to handle a "New document" request: the workspace's `procedures.library` file.
"""
import datetime as dt
import html as _esc
import json
import re
import subprocess
from pathlib import Path
from dockitchen.engine import memo

HERE = Path(__file__).resolve().parent     # the package: library.html, flow_canvas.py, engine/
SKIP = {"personas", "templates", "destinations"}     # not documents (`dockitchen new` refuses these names too)

import sys
from dockitchen.engine.content import content_dirs  # noqa: E402
from dockitchen.engine import heads  # noqa: E402
from dockitchen.engine.config import state_file_for  # noqa: E402
from dockitchen.flow_canvas import words as canvas_words  # noqa: E402
from dockitchen.workspace import settings as workspace_settings  # noqa: E402


# Workspace paths, read when used (importing this module needs no workspace).
def _root() -> Path:
    return workspace_settings().root


def _docs() -> Path:
    return workspace_settings().docs


def _doc_dirs() -> list[Path]:
    """The document folders; a workspace with no docs folder yet has none."""
    docs = _docs()
    return [p for p in docs.iterdir() if p.is_dir()] if docs.is_dir() else []


def _state() -> Path:
    return workspace_settings().state       # flow_canvases.json, library.json


def _out() -> Path:
    return workspace_settings().state / "library"


GENERATED = ("data.json", "files.json", "index.html")     # rewritten by every step command (build)
THUMB_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")       # thumbs/<doc>.<ext>, rebuilt from the document's hero


def generated() -> list[Path]:
    """The Library files the engine rewrites after every step command (`build`): `<state>/library/data.json`,
    `files.json`, `index.html` and the thumbnails in `thumbs/` (jpg, jpeg, png, webp). gitsync puts them back to HEAD when they would block a pull, since the next
    command writes them again."""
    out = _out()
    thumbs = out / "thumbs"
    pics = sorted(f for f in thumbs.iterdir()
                  if f.is_file() and not f.is_symlink() and f.suffix.lower() in THUMB_SUFFIXES) \
        if thumbs.is_dir() else []
    return [out / n for n in GENERATED] + pics


def viewers() -> list[Path]:
    """Every document's canvas page (`<doc>/flow/` data.json, files.json and index.html). The engine writes a
    document's own after its step, and any older than the code (canvas_status), so after an upgrade the first step
    command rewrites them all; each is committed by its document's next step."""
    return [f for n in GENERATED for f in sorted(_docs().glob(f"*/flow/{n}")) if not f.is_symlink()]


_OUT_FILES = {"PENDING": "PENDING",          # local: the built page differs from the last one published (gitignored)
              "PUBLISHED": "published.sha",  # local: signature of the last published build (gitignored)
              "DELETED": "deleted.json"}     # committed: documents removed since they were listed (cards hidden)


def __getattr__(name):
    """REPO, DOCS, OUT, PENDING, PUBLISHED, DELETED as before, now from the workspace."""
    if name in _OUT_FILES:
        return _out() / _OUT_FILES[name]
    paths = {"REPO": _root, "DOCS": _docs, "OUT": _out}
    if name in paths:
        return paths[name]()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _docs_rel() -> str:
    """The documents folder relative to the workspace root, as git names it (`writing`)."""
    return _docs().relative_to(_root()).as_posix()


def _git(*args) -> str:
    """A read: --no-optional-locks, so `git status` never refreshes the index under .git/index.lock while another
    process (a job on another document) commits in the same clone, which would make that commit fail (0.6.2)."""
    try:
        return subprocess.run(["git", "--no-optional-locks", "-C", str(_root()), *args], capture_output=True, text=True,
                              check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return ""


_TIMES: dict | None = None


def _all_times() -> dict:
    """{doc: (commit times touching its runs or seed, uncommitted run folders)} from one git log and one git status."""
    global _TIMES
    if _TIMES is None:
        _TIMES = {}
        when = None
        prefix = _docs_rel()
        split = lambda f: [prefix, *f[len(prefix) + 1:].split("/")] if f.startswith(prefix + "/") else [f]  # noqa: E731
        for line in _git("log", "--format=@%ct", "--name-only", "--", prefix).splitlines():
            if line.startswith("@"):
                when = float(line[1:])
            elif line and when is not None:
                parts = split(line)
                if len(parts) > 2 and (parts[2] == "build" and "runs" in parts or parts[2:] == ["recipe", "seed.md"]):
                    _TIMES.setdefault(parts[1], (set(), set()))[0].add(when)
        for line in _git("status", "--porcelain", "--untracked-files=all", "--", prefix).splitlines():
            parts = split(line[3:])
            if len(parts) > 5 and parts[2] == "build" and parts[4] == "runs":
                _TIMES.setdefault(parts[1], (set(), set()))[1].add(_root().joinpath(*parts[:6]))
    return _TIMES


def _run_times(d: Path) -> tuple[list[float], list[float]]:
    """(commit times of the doc's runs, mtimes of runs not committed yet). Dates come from git so every machine builds
    the same data.json (2026-12-02); only work not yet committed falls back to this machine's file times."""
    committed, dirty = _all_times().get(d.name, (set(), set()))
    local = [r.stat().st_mtime for r in dirty if r.exists()]
    if not committed and not local:
        local = [r.stat().st_mtime for r in (d / "build").glob("*/runs/*")] or [(d / "recipe" / "seed.md").stat().st_mtime]
    return list(committed), local


def last_run(d: Path) -> float:
    committed, local = _run_times(d)
    return max(committed + local)


def first_run(d: Path) -> float:
    committed, local = _run_times(d)
    return min(committed or local)


def hero(d: Path, md: str):
    """The hero image: the image under <!-- img:hero -->, else the first local image in the post."""
    m = re.search(r"<!-- img:hero[^>]*-->\s*!\[[^\]]*\]\(([^)\s]+)\)", md) or re.search(r"!\[[^\]]*\]\(([^)\s]+)\)", md)
    if not m or m.group(1) == "pending" or m.group(1).startswith(("http", "/")):
        return None
    p = (d / m.group(1)).resolve()
    if not p.is_relative_to(d.resolve()):       # ../../outside.png: a document's hero stays in its own folder
        return None
    return p if p.exists() else None


THUMB_SIZE = 480         # the longest side of a Library thumbnail, in pixels
THUMB_QUALITY = 78
_thumb_warned: list[bool] = [False]     # a failed thumbnail warns once per command, not once per document


def thumb(src: Path, doc: str):
    """A JPEG at most 480px on its longest side (quality 78) so the page stays small, made with Pillow on every
    platform. Rebuilt when the hero file or its mtime changes; on any failure (an odd image) the card falls back to a
    title tile, and the command warns once."""
    dst = _out() / "thumbs" / f"{doc}.jpg"
    stamp = dst.with_suffix(".src")
    sig = f"{src}:{src.stat().st_mtime_ns}"
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or not stamp.exists() or stamp.read_text() != sig:
            _make_thumb(src, dst)
            stamp.write_text(sig)
        return f"thumbs/{doc}.jpg"
    except Exception as e:  # noqa: BLE001 - Pillow raises many kinds; any of them means a title tile
        if not _thumb_warned[0]:
            _thumb_warned[0] = True
            print(f"warning: no thumbnail for {doc} (and any other that fails in this command): {e}", file=sys.stderr)
        return None


THUMB_FORMATS = ("PNG", "JPEG", "WEBP", "GIF")   # the set images_store.sniff_type accepts; nothing else is decoded
THUMB_MAX_PIXELS = 40_000_000                   # refuse a bigger image before decoding it (a decompression bomb)


def _make_thumb(src: Path, dst: Path) -> None:
    """Write `src` as a JPEG of at most THUMB_SIZE on its longest side (never enlarged), through a temp file so a
    failure leaves no half-written thumbnail.
    The hero comes from workspace content, so it is untrusted: Pillow picks a decoder from the bytes, not the file
    name, so only THUMB_FORMATS are allowed (a PSD or EPS named hero.png is refused), and an image over
    THUMB_MAX_PIXELS is refused from its header, before any pixel is decoded. Pillow's own DecompressionBombWarning
    is an error here too. Every refusal raises, which thumb() turns into a title tile."""
    import warnings

    from PIL import Image, ImageOps
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(src, formats=THUMB_FORMATS) as im:
            if im.width * im.height > THUMB_MAX_PIXELS:
                raise ValueError(f"image is {im.width}x{im.height}, over the {THUMB_MAX_PIXELS:,} pixel limit")
            im = ImageOps.exif_transpose(im)
            if im.mode in ("I;16", "I;16L", "I;16B"):       # 16-bit grey: scaled to 8 bits, never clipped to white
                im = im.point(lambda v: v / 256).convert("L")
            elif im.mode in ("PA", "La", "RGBa"):           # exotic alpha modes: resampling wants plain RGBA/LA
                im = im.convert("LA" if im.mode == "La" else "RGBA")
            im.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.Resampling.LANCZOS)
            if im.mode in ("RGBA", "LA") or (im.mode in ("P", "L", "1") and "transparency" in im.info):
                rgba = im.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
                im = flat
            elif im.mode != "RGB":
                im = im.convert("RGB")
            tmp = dst.with_suffix(".tmp")
            try:
                im.save(tmp, "JPEG", quality=THUMB_QUALITY, optimize=True)
                tmp.replace(dst)
            finally:
                tmp.unlink(missing_ok=True)


def canvas_status(d: Path) -> str:
    """The flow canvas's status line ("Up to date", "2 steps not run yet", ...).
    flow/ is git-ignored, so a machine that pulled new canvas or engine code still has canvases built by the old code
    (the Mac server's Library said "Up to date" where the laptop said "10 steps out of date", 2026-12-04). Rebuild a
    canvas that is missing or older than that code before reading its status."""
    f = d / "flow" / "data.json"
    try:
        code = [HERE / "flow_canvas.py", HERE / "flow_canvas.html", *(HERE / "engine").glob("*.py")]
        newest = max(p.stat().st_mtime for p in code if p.exists())
        if not f.exists() or f.stat().st_mtime < newest:
            from dockitchen import flow_canvas
            flow_canvas.build_canvas(d.name)
    except Exception as e:
        print(f"warning: canvas for {d.name} not rebuilt: {e}", file=sys.stderr)
    try:
        return json.loads(f.read_text()).get("status", "") if f.exists() else ""
    except ValueError:
        return ""


def publish_label(key: str) -> str:
    """How the pages name a publish target (`<publisher>:<site>`, `gdoc`, a destination name): the workspace's
    publish_labels, else the destination's label, else the key itself."""
    from dockitchen.workspace import current
    s = current()
    if s is not None and key in s.publish_labels:
        return s.publish_labels[key]
    try:      # a destination name (Phase 1 records), e.g. "acme-blog"
        from dockitchen.engine.templates_lib import load_destination
        return load_destination(key)["label"]
    except Exception:  # noqa: BLE001
        return key


def reviewer_label(name: str) -> str:
    """A reviewer's short label (`engineer 3` in the meta-reviewer's picks): the workspace's reviewer_labels, else
    the reviewer's own name."""
    from dockitchen.workspace import current
    s = current()
    return s.reviewer_labels.get(name, name) if s is not None else name


def page_labels() -> dict:
    """The words the pages take from the workspace (or its pack), never from their own text: every destination's
    name, label and description; the reviewer and include labels; the regex marking a kind with the accent."""
    from dockitchen.engine import templates_lib as tl
    from dockitchen.workspace import current
    s = current()
    dests = []
    for n in tl.list_destinations():
        try:
            d = tl.load_destination(n)
        except tl.TemplateError:
            continue
        dests.append({"name": n, "label": d["label"], "description": d.get("description") or ""})
    return {"destinations": dests, "reviewer_labels": dict(s.reviewer_labels) if s else {},
            "include_labels": dict(s.include_labels) if s else {}, "kind_accent": s.kind_accent if s else None,
            # the Slack channel a button press posts its wake-up to (2026-12-18): every person who presses a button
            # must be a member, or the post fails (Aarthy, 2026-12-14: the old hard-coded channel was private)
            "wake_channel": str((s.defaults or {}).get("wake_channel") or "") if s else "",
            "wake_owner": str((s.defaults or {}).get("wake_owner") or "") if s else ""}


def last_publish(d: Path):
    """The newest entry in writing/<doc>/published.json, as {label, at}."""
    f = d / "published.json"
    try:
        recs = json.loads(f.read_text()) if f.exists() else {}
    except ValueError:
        return None
    from dockitchen.unpublish import live
    recs = live(recs)       # an unpublished entry (0.5.2) is not a publish any more
    if not recs:
        return None
    k, v = max(recs.items(), key=lambda kv: kv[1].get("at", ""))
    k = str(k).split("@", 1)[0]     # a version's publish is keyed <target>@<head> (2026-12-09)
    return {"label": publish_label(k), "at": v.get("at", "")}


def web_published(d: Path) -> bool:
    """Published to a website (engine.cli.locks_delete: not a Google Doc, not a command unless `website: true`, not
    unpublished): such a document cannot be deleted from the Library."""
    from dockitchen.engine.cli import locks_delete
    recs = _read_json(d / "published.json", {})
    return any(locks_delete(k, v) for k, v in (recs.items() if isinstance(recs, dict) else []))


def versions_of(d: Path) -> dict:
    """The card's versions line (2026-12-09): {heads: [labels]} for named versions and {loop: "AI score 0.62 → 0.27"}
    for the last loop (recipe/loops/<id>.yaml, kind loop) with both numbers. Keys only when there is something."""
    out = {}
    try:
        from dockitchen.engine import heads
        hs = heads.heads(Path(d))
    except (OSError, ValueError):
        hs = {}
    if hs:
        out["heads"] = [str((h or {}).get("label") or k) for k, h in hs.items()]
    recs = []
    for f in sorted((d / "recipe" / "loops").glob("*.yaml")):
        try:
            r = memo.safe_load(f.read_text()) or {}
        except (OSError, ValueError):
            continue
        if isinstance(r, dict) and r.get("kind") == "loop":
            recs.append(r)
    if recs:
        last = max(recs, key=lambda r: str(r.get("id", "")))
        from dockitchen.engine.loops import _LABEL, parse_until
        try:        # a bad record (unknown target, numbers that are not numbers) leaves the loop line out
            k = parse_until(str(last.get("until") or "")).kind
            b, a = last.get("before"), last.get("after")
            if k in _LABEL and b is not None and a is not None:
                f = (lambda v: f"{float(v):.2f}") if k == "ai_score" else (lambda v: f"{float(v):g}")
                out["loop"] = f"{_LABEL[k]} {f(b)} → {f(a)}"
        except (ValueError, TypeError, KeyError):
            pass
    return out


def kind(seed: str, md: str, doc: str | None = None) -> str:
    """The card label: the template's label from the document's snapshot, else the seed regex."""
    from dockitchen import doc_kind
    return doc_kind.for_doc(doc)["label"] if doc else doc_kind.label(seed)


def templates_data() -> dict:
    """Everything the New document picker and the template viewer need (Phase 1): each template today, plus the
    choices a page may pick from when editing (reviewers, meta-review personas, destinations)."""
    from dockitchen.engine import templates_lib as tl
    out = []
    for name in tl.list_templates():
        try:
            out.append(tl.viewer_data(name))
        except tl.TemplateError as e:
            print(f"warning: template {name}: {e}", file=sys.stderr)
    dests = []
    for n in tl.list_destinations():
        try:
            d = tl.load_destination(n)
            dests.append({"name": n, "label": d["label"], "runs": d["runs"], "how": d["how"],
                          "settings": d.get("settings") or {}, "requires": d.get("requires") or []})
        except tl.TemplateError:
            continue
    return {"templates": out, "choices": {"reviewers": tl.reviewer_choices(), "reviewer_info": tl.reviewer_info(),
                                          "reviewer_texts": tl.reviewer_texts(),
                                          "voices": tl.voice_choices(),
                                          "image_styles": tl.image_style_choices(),
                                          "meta_personas": tl.meta_persona_choices(),
                                          "destinations": dests}}


WORKSPACE_TAB_LABEL = "This workspace"


DEFAULT_TITLE = "DocKitchen Writing Library"     # the text in library.html


def library_page() -> str:
    """The Library page, with the `library_title` setting (workspace, else pack) in its <title> and heading when it
    differs from the page's own."""
    page = page_html(HERE / "library.html")
    title = workspace_settings().library_title
    if title and title != DEFAULT_TITLE:
        t = _esc.escape(title)
        page = (page.replace(f"<title>{DEFAULT_TITLE}</title>", f"<title>{t}</title>", 1)
                    .replace(f"<h1>{DEFAULT_TITLE}</h1>", f"<h1>{t}</h1>", 1))
    return page


def instructions_html() -> str:
    """The Instructions panel: the package's generic text (page_html writes in its install line), plus the
    workspace's `instructions:` fragment as one more tab when that is set. The fragment may start with a
    `<!--tab: Label-->` comment naming its tab."""
    import html as _html
    from dockitchen.workspace import WorkspaceError
    panel = (HERE / "instructions.html").read_text()      # page_html writes its install line and marketplace in
    tab = section = ""
    try:
        frag_path = workspace_settings().instructions
    except WorkspaceError:
        frag_path = None     # no workspace (a page built outside one): the generic text alone
    if frag_path is not None:
        try:
            frag = frag_path.read_text()
        except OSError as e:
            raise WorkspaceError(f"instructions: {frag_path}: {e.strerror or e}") from None
        m = re.match(r"\s*<!--\s*tab:\s*(.*?)\s*-->", frag)
        label = (m.group(1) if m else "") or WORKSPACE_TAB_LABEL
        body = frag[m.end():] if m else frag
        tab = ('<button type="button" role="tab" id="hw-t-ws" aria-controls="hw-ws" aria-selected="false">'
               f'{_html.escape(label)}</button>')
        section = (f'<section class="hw-sec hw-ws" id="hw-ws" role="tabpanel" aria-labelledby="hw-t-ws" hidden>\n'
                   f'{body.strip()}\n</section>')
    return panel.replace("<!--WORKSPACE_TAB-->", tab, 1).replace("<!--WORKSPACE_SECTION-->", section, 1)


def page_html(template_file: Path) -> str:
    """A page with the shared instructions and the template viewer inlined (one implementation for both pages). The
    Library's "Get the DocKitchen app" section (0.2.2) gets its install line, for the version of the package that
    built the page, and the plugin's marketplace from get_app."""
    from dockitchen import __version__, get_app
    html = template_file.read_text().replace("<!--INSTRUCTIONS-->", instructions_html(), 1)
    viewer = HERE / "template_viewer.html"
    if viewer.exists():
        html = html.replace("<!--TEMPLATE_VIEWER-->", viewer.read_text(), 1)
    return (html.replace("<!--DOCKITCHEN_INSTALL_LINE-->", _esc.escape(get_app.install_line(__version__)))
                .replace("<!--DOCKITCHEN_MARKETPLACE-->", _esc.escape(get_app.MARKETPLACE)))


def _pending() -> Path:
    return _out() / _OUT_FILES["PENDING"]


def _published() -> Path:
    return _out() / _OUT_FILES["PUBLISHED"]


def _deleted() -> Path:
    return _out() / _OUT_FILES["DELETED"]


def _read_json(f: Path, default):
    try:
        return json.loads(f.read_text()) if f.exists() else default
    except ValueError:
        return default


def signature() -> str:
    """A hash of what a publish sends: the page, data.json and every thumbnail it lists."""
    import hashlib
    h = hashlib.sha256()
    for name in ("index.html", "data.json"):
        f = _out() / name
        h.update(f.read_bytes() if f.exists() else b"")
    for rel in sorted(_read_json(_out() / "files.json", {})):
        f = _out() / rel
        if rel.startswith("thumbs/") and f.exists():
            h.update(rel.encode() + f.read_bytes())
    return h.hexdigest()[:16]


def _mark_pending() -> bool:
    sig = signature()
    if _published().exists() and _published().read_text().strip() == sig:
        _pending().unlink(missing_ok=True)
        return False
    _pending().write_text(sig + "\n")
    return True


def mark_published() -> None:
    """Record that the current build is what the Library artifact shows (run right after publishing it)."""
    _published().write_text(signature() + "\n")
    _pending().unlink(missing_ok=True)


def record_deleted(doc: str, canvas) -> None:
    rows = [r for r in _read_json(_deleted(), []) if r.get("doc") != doc]
    rows.append({"doc": doc, "canvas": canvas, "at": dt.datetime.now().astimezone().isoformat(timespec="minutes")})
    _deleted().write_text(json.dumps(rows, indent=1) + "\n")


def stale() -> bool:
    """Cheap check: has a document appeared, vanished, or changed since data.json was written?"""
    data_f = _out() / "data.json"
    if not data_f.exists():
        return True
    listed = {r["doc"] for r in _read_json(data_f, {}).get("docs", [])}
    present = {d.name for d in _doc_dirs() if d.is_dir() and d.name not in SKIP and (d / "recipe" / "seed.md").exists()}
    if listed != present:
        return True
    built = data_f.stat().st_mtime
    for name in present:
        d = _docs() / name
        for f in (heads.path(d), state_file_for(d), heads.main_source(d), d / "recipe" / "seed.md", d / "published.json"):
            if f is not None and f.exists() and f.stat().st_mtime > built:      # main moved, or main's text changed
                return True
    for d in (*content_dirs("templates"), *content_dirs("destinations")):     # a template or destination changed
        if d.is_dir() and any(f.stat().st_mtime > built for f in d.rglob("*") if f.is_file()):
            return True
    for name in present:
        snap = _docs() / name / "recipe" / "template" / "source.yaml"
        if snap.exists() and snap.stat().st_mtime > built:
            return True
    canvases_f = _state() / "flow_canvases.json"
    return canvases_f.exists() and canvases_f.stat().st_mtime > built      # none yet: nothing to be newer


def _template_of(doc: str):
    from dockitchen.engine.templates_lib import read_snapshot
    snap = read_snapshot(doc)
    return {"name": snap.name, "version": snap.version, "label": snap.label} if snap else None


def build():
    _thumb_warned[0] = False      # one thumbnail warning per build
    canvases_f = _state() / "flow_canvases.json"
    canvases = json.loads(canvases_f.read_text()) if canvases_f.is_file() else {}     # a fresh clone has none yet
    before = {r["doc"]: r.get("canvas") for r in _read_json(_out() / "data.json", {}).get("docs", [])}
    rows = []
    for d in sorted(p for p in _doc_dirs() if p.name not in SKIP):
        seed_p = d / "recipe" / "seed.md"
        if not seed_p.exists():
            continue
        md = heads.main_text(d)      # the shared version, never this machine's current.md (Review Focus 5)
        seed = seed_p.read_text()
        t = re.search(r"^# (.+)$", md, re.M) or re.search(r"^# (.+)$", seed, re.M)
        steps = len(list((d / "recipe" / "steps").glob("s*.md")))
        img = hero(d, md)
        rows.append({
            "doc": d.name,
            "title": t.group(1).strip() if t else d.name,
            "kind": kind(seed, md, d.name),
            "template": _template_of(d.name),
            "words": canvas_words(md),     # same count as the canvas draft cards
            "steps": steps,
            "updated": dt.datetime.fromtimestamp(last_run(d), dt.timezone.utc).isoformat(timespec="minutes"),
            "started": dt.datetime.fromtimestamp(first_run(d), dt.timezone.utc).date().isoformat(),
            "canvas": canvases.get(d.name),
            "thumb": thumb(img, d.name) if img else None,
            "status": canvas_status(d),
            "published": last_publish(d),
            "web_published": web_published(d),
            **versions_of(d),
        })
    rows.sort(key=lambda r: r["updated"], reverse=True)
    _out().mkdir(parents=True, exist_ok=True)
    present = {r["doc"] for r in rows}
    for doc, canvas in before.items():      # a document folder removed by hand still counts as deleted
        if doc not in present and doc not in {r.get("doc") for r in _read_json(_deleted(), [])}:
            record_deleted(doc, canvas)
    deleted = sorted({r["doc"] for r in _read_json(_deleted(), [])} - present)
    data = {"built": rows[0]["updated"] if rows else "", "docs": rows, "deleted": deleted, **templates_data(),
            **page_labels(), "procedures": workspace_settings().procedure_paths()}
    (_out() / "data.json").write_text(json.dumps(data, indent=1))
    (_out() / "index.html").write_text(library_page())
    # repo-relative, so every machine writes the same files.json (2026-12-02); prefix the repo root to publish
    rel = lambda f: (_out() / f).relative_to(_root()).as_posix()
    files = {"data.json": rel("data.json")}
    files.update({r["thumb"]: rel(r["thumb"]) for r in rows if r["thumb"]})
    (_out() / "files.json").write_text(json.dumps(files, indent=1))
    _mark_pending()
    return data


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Build the DocKitchen Writing Library page")
    ap.add_argument("--published", action="store_true", help="record the current build as published (after the Artifact publish)")
    ap.add_argument("--check", action="store_true", help="rebuild only if documents changed; print PENDING if it needs publishing")
    a = ap.parse_args(argv)
    from dockitchen import jsonout
    jsonout.put(path=str(_out() / "index.html"))
    if a.published:
        mark_published()
        print("library marked published")
    elif a.check:
        if stale():
            build()
        print("PENDING" if _pending().exists() else "up to date")
    else:
        d = build()
        print(f"{len(d['docs'])} documents -> {_out() / 'index.html'}" + ("  (needs publishing)" if _pending().exists() else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
