"""The `website` destination, `dockitchen site build` and `dockitchen site workflow` (Step 2.2b Task 9)."""
import datetime
import json
from pathlib import Path

import pytest
import yaml

from dockitchen import cli as top_cli
from dockitchen.engine.config import doc_paths
from dockitchen.engine.document import Document
from dockitchen.plugins import registry
from dockitchen.publishers import get_publisher
from dockitchen.publishers.base import Destination
from engine_helpers import DOC, FIRST, add

pytestmark = pytest.mark.usefixtures("engine_env")

BODY = ("<!-- t -->\n# How does Larder work?\n\n<!-- h:a -->\n## Answer\n\n<!-- p:p1 -->\n"
        "Larder runs the `sh` blocks in a runbook. It reports each failing [step](https://x.test/s).\n\n"
        "<!-- p:p2 -->\n- one\n- two\n")


@pytest.fixture
def drafted(cli):
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    code, out = cli("run", DOC, "s001", responses_list=[FIRST])
    assert code == 0, out
    return cli


def publish_step(**extra):
    add(DOC, "s002", after="s001", action="publish", publisher="website", extra=extra)


def settings(engine_env, **over):
    return {"doc_root": str(engine_env / "docs" / "my-doc"), **over}


def other(engine_env, **over):
    """Settings of another document, for the overwrite rule."""
    return {"doc_root": str(engine_env / "docs" / "other-doc"), **over}


@pytest.fixture
def site(engine_env):
    (engine_env / "site").mkdir()
    return engine_env / "site"


def front_and_body(path):
    text = path.read_text()
    _, front, body = text.split("---\n", 2)
    return yaml.safe_load(front), body


# -- the destination ------------------------------------------------------------------------------------------------

def test_website_is_a_bundled_destination():
    assert registry.find("destination", "website").source == "bundled"
    assert isinstance(get_publisher("website"), Destination)


def test_publish_writes_page_with_front_matter(engine_env, site):
    r = get_publisher("website").publish(Document.parse(BODY), settings(engine_env, date="2026-12-12"))
    page = site / "pages" / "how-does-larder-work.md"
    assert r.target == "website"
    assert r.record == {"path": "site/pages/how-does-larder-work.md", "slug": "how-does-larder-work"}
    front, body = front_and_body(page)
    assert front == {"title": "How does Larder work?", "date": datetime.date(2026, 12, 12),
                     "doc": "my-doc", "description": "Larder runs the sh blocks in a runbook. It reports each failing step."}
    assert "<!--" not in page.read_text() and "# How does" not in body
    assert "## Answer" in body and "- two" in body


def test_settings_section_slug_site_dir_description(engine_env):
    (engine_env / "web").mkdir()
    r = get_publisher("website").publish(Document.parse(BODY), settings(
        engine_env, site_dir="web", section="answers", slug="What is Larder", date="2026-01-02",
        description="Given."))
    assert r.record == {"path": "web/answers/what-is-larder.md", "slug": "what-is-larder"}
    assert front_and_body(engine_env / "web" / "answers" / "what-is-larder.md")[0]["description"] == "Given."


def test_date_may_be_a_yaml_date_and_defaults_to_today(engine_env, site):
    d = get_publisher("website")
    d.publish(Document.parse(BODY), settings(engine_env, date=datetime.date(2026, 3, 4), slug="a"))
    assert front_and_body(site / "pages" / "a.md")[0]["date"] == datetime.date(2026, 3, 4)
    d.publish(Document.parse(BODY), settings(engine_env, slug="b"))
    assert front_and_body(site / "pages" / "b.md")[0]["date"] == datetime.date.today()


def test_long_description_is_cut_at_a_word(engine_env, site):
    doc = Document.parse("<!-- t -->\n# T\n\n<!-- p:p1 -->\n" + "word " * 100 + "\n")
    get_publisher("website").publish(doc, settings(engine_env, slug="t"))
    desc = front_and_body(site / "pages" / "t.md")[0]["description"]
    assert 100 < len(desc) <= 163 and desc.endswith("word...")


def test_refuses_to_overwrite_unless_update(engine_env, site):
    d, doc = get_publisher("website"), Document.parse(BODY)
    d.publish(doc, settings(engine_env, slug="p", date="2026-01-01"))
    first = (site / "pages" / "p.md").read_text()
    with pytest.raises(ValueError, match="update: true"):
        d.publish(Document.parse(BODY.replace("Larder runs", "It runs")), other(engine_env, slug="p"))
    assert (site / "pages" / "p.md").read_text() == first
    r = d.publish(Document.parse(BODY.replace("Larder runs", "It runs")),
                  settings(engine_env, slug="p", date="2026-01-01", update=True))
    assert r.record["path"] == "site/pages/p.md" and "It runs" in (site / "pages" / "p.md").read_text()


def test_update_may_be_the_string_true(engine_env, site):
    d, doc = get_publisher("website"), Document.parse(BODY)
    d.publish(doc, settings(engine_env, slug="p"))
    d.publish(doc, other(engine_env, slug="p", update="true"))
    with pytest.raises(ValueError):
        d.publish(doc, {"doc_root": str(engine_env / "docs" / "third"), "slug": "p", "update": "false"})


@pytest.mark.parametrize("over, why", [
    ({"section": "../x"}, "section"), ({"section": "A b"}, "section"), ({"section": ""}, "section"),
    ({"slug": "!!!"}, "slug"), ({"date": "yesterday"}, "date"), ({"site_dir": "../out"}, "inside the workspace"),
    ({"site_dir": "/tmp"}, "inside the workspace"), ({"site_dir": "nope"}, "does not exist"),
    ({"update": "maybe"}, "update"),
])
def test_bad_settings_are_refused_and_nothing_is_written(engine_env, site, over, why):
    d = get_publisher("website")
    problems = d.validate(settings(engine_env, **over))
    assert problems and why in "; ".join(problems)
    with pytest.raises(ValueError, match=why):
        d.publish(Document.parse(BODY), settings(engine_env, **over))
    assert list(site.iterdir()) == []


def test_missing_site_folder_names_it(engine_env):
    with pytest.raises(ValueError, match=r"site_dir 'site' does not exist"):
        get_publisher("website").publish(Document.parse(BODY), settings(engine_env))


def test_dry_run_writes_nothing_and_preview_says_where(engine_env, site):
    d = get_publisher("website")
    r = d.publish(Document.parse(BODY), settings(engine_env, slug="p"), dry_run=True)
    assert r.target == "(dry run)" and list(site.iterdir()) == []
    assert "site/pages/p.md" in d.preview(Document.parse(BODY), settings(engine_env, slug="p"))


def test_publish_step_records_path_and_slug_in_published_json(drafted, engine_env, site):
    publish_step(slug="my-post", section="answers", date="2026-12-12")
    code, out = drafted("publish", DOC, "s002")
    assert code == 0, out
    assert (site / "answers" / "my-post.md").is_file()
    rec = json.loads((doc_paths(DOC).root / "published.json").read_text())["website"]
    assert rec["path"] == "site/answers/my-post.md" and rec["slug"] == "my-post" and rec["step"] == "s002"
    assert "published s002 with website" in out


def test_publish_step_fails_cleanly_when_the_folder_is_missing(drafted, engine_env):
    publish_step(slug="x", site_dir="missing")
    code, out = drafted("publish", DOC, "s002")
    assert code == 2 and "does not exist" in out
    assert not (doc_paths(DOC).root / "published.json").exists()
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 2


def test_dry_run_publish_step_writes_nothing(drafted, engine_env, site):
    publish_step(slug="x")
    code, out = drafted("publish", DOC, "s002", "--dry-run")
    assert code == 0 and "site/pages/x.md" in out
    assert list(site.iterdir()) == [] and not (doc_paths(DOC).root / "published.json").exists()


# -- dockitchen site build ------------------------------------------------------------------------------------------

def write_site(site):
    (site / "answers").mkdir(parents=True, exist_ok=True)
    (site / "index.md").write_text("# Home\n\nWelcome.\n")
    (site / "answers" / "old.md").write_text("---\ntitle: Old one\ndate: 2026-01-05\n---\n\nOld *text*.\n")
    (site / "answers" / "new.md").write_text(
        "---\ntitle: New <one>\ndate: 2026-02-01\ndescription: d\n---\n\n## Part\n\n```sh\nls <x>\n```\n")
    (site / "undated.md").write_text("# Undated page\n\nBody.\n")
    (site / "logo.svg").write_text("<svg/>")


def build(args, capsys):
    code = top_cli.main(["site", "build", *args])
    return code, capsys.readouterr()


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_build_renders_pages_and_lists_newest_first(engine_env, site, capsys):
    write_site(site)
    code, cap = build([], capsys)
    assert code == 0 and "built 4 pages into" in cap.out
    out = engine_env / "_site"
    assert sorted(tree(out)) == [".dockitchen-site", "answers/new/index.html", "answers/old/index.html", "index.html", "logo.svg",
                                 "undated/index.html"]
    home = (out / "index.html").read_text()
    assert "<h1>Home</h1>" in home and "Welcome." in home
    order = [home.index(t) for t in ("New &lt;one&gt;", "Old one", "Undated page")]
    assert order == sorted(order)
    assert '<a href="/answers/new/">New &lt;one&gt;</a>' in home
    page = (out / "answers" / "new" / "index.html").read_text()
    assert "<title>New &lt;one&gt;</title>" in page and "<h1>New &lt;one&gt;</h1>" in page
    assert '<pre><code class="language-sh">ls &lt;x&gt;' in page and "2026-02-01" in page
    assert "<h1>Undated page</h1>" in (out / "undated" / "index.html").read_text()
    assert (out / "undated" / "index.html").read_text().count("<h1>") == 1


def test_two_builds_are_byte_identical(engine_env, site, capsys):
    write_site(site)
    build([], capsys)
    first = tree(engine_env / "_site")
    build([], capsys)
    assert tree(engine_env / "_site") == first
    build(["--out", str(engine_env / "other")], capsys)
    assert tree(engine_env / "other") == first


def test_build_uses_the_sites_own_layout(engine_env, site, capsys):
    write_site(site)
    (site / "_layout.html").write_text("<html><title>{{title}}</title><body>{{content}}</body></html>")
    build([], capsys)
    page = (engine_env / "_site" / "answers" / "old" / "index.html").read_text()
    assert page.startswith("<html><title>Old one</title><body>") and "Old <em>text</em>." in page
    assert not (engine_env / "_site" / "_layout.html").exists()


def test_text_that_looks_like_a_placeholder_stays_text(engine_env, site, capsys):
    (site / "a.md").write_text("---\ntitle: A\n---\n\nUse {{title}} and {{content}} here.\n")
    (site / "_layout.html").write_text("<title>{{title}}</title>{{content}}")
    build([], capsys)
    assert "Use {{title}} and {{content}} here." in (engine_env / "_site" / "a" / "index.html").read_text()


def test_build_copies_the_library(engine_env, site, capsys, tmp_path):
    write_site(site)
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "index.html").write_text("library")
    build(["--library", str(lib)], capsys)
    assert (engine_env / "_site" / "library" / "index.html").read_text() == "library"


def test_build_with_no_site_folder_fails_with_the_reason(engine_env, capsys):
    code, cap = build([], capsys)
    assert code == 2 and "no site folder" in cap.err


def test_build_refuses_an_out_folder_that_holds_the_site(engine_env, site, capsys):
    write_site(site)
    code, cap = build(["--out", str(engine_env)], capsys)
    assert code == 2 and "site" in cap.err and (site / "index.md").exists()


def test_build_only_clears_an_out_folder_it_made(engine_env, site, capsys):
    write_site(site)
    mine = engine_env / "precious"
    mine.mkdir()
    (mine / "keep.txt").write_text("mine")
    code, cap = build(["--out", str(mine)], capsys)
    assert code == 2 and ".dockitchen-site" in cap.err and (mine / "keep.txt").read_text() == "mine"
    code, cap = build(["--out", str(engine_env)], capsys)
    assert code == 2 and (site / "index.md").exists()
    empty = engine_env / "empty"
    empty.mkdir()
    assert build(["--out", str(empty)], capsys)[0] == 0
    (empty / "stale.html").write_text("old")
    assert build(["--out", str(empty)], capsys)[0] == 0       # it made the folder: the next build replaces it
    assert not (empty / "stale.html").exists()


def test_build_skips_symlinks(engine_env, site, capsys, tmp_path):
    write_site(site)
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "s.md").write_text("# Secret\n")
    (outside / "s.txt").write_text("secret")
    (site / "link.md").symlink_to(outside / "s.md")
    (site / "link.txt").symlink_to(outside / "s.txt")
    (site / "linkdir").symlink_to(outside, target_is_directory=True)
    code, cap = build([], capsys)
    assert code == 0 and "built 4 pages" in cap.out
    names = sorted(tree(engine_env / "_site"))
    assert not any("link" in n or "secret" in n.lower() for n in names)


def test_build_names_two_pages_with_one_output(engine_env, site, capsys):
    (site / "a").mkdir()
    (site / "a.md").write_text("# A\n")
    (site / "a" / "index.md").write_text("# A again\n")
    code, cap = build([], capsys)
    assert code == 2 and "a.md" in cap.err and "a/index.md" in cap.err and "a/index.html" in cap.err
    assert not (engine_env / "_site").exists()


def test_build_names_two_outputs_that_differ_only_in_case(engine_env, site, capsys):
    """T9-c: `About/index.md` and `about.md` would overwrite each other on a case-insensitive disk (macOS, Windows)."""
    (site / "About").mkdir()
    (site / "About" / "index.md").write_text("# About\n")
    (site / "about.md").write_text("# about\n")
    code, cap = build([], capsys)
    assert code == 2 and "About/index.md" in cap.err and "about.md" in cap.err, cap.err
    assert not (engine_env / "_site").exists()


def test_build_reports_a_bad_front_matter(engine_env, site, capsys):
    (site / "bad.md").write_text("---\ntitle: [unclosed\n---\n\nx\n")
    code, cap = build([], capsys)
    assert code == 2 and "bad.md" in cap.err


# -- dockitchen site workflow ---------------------------------------------------------------------------------------

def test_workflow_writes_pages_yml_once(engine_env, capsys):
    path = engine_env / ".github" / "workflows" / "pages.yml"
    assert top_cli.main(["site", "workflow"]) == 0
    text = path.read_text()
    wf = yaml.safe_load(text)
    assert wf["name"] == "pages" and "dockitchen site build" in text and "@@" not in text
    assert wf["jobs"]["pages"]["steps"]
    path.write_text("mine\n")
    capsys.readouterr()
    assert top_cli.main(["site", "workflow"]) == 0
    assert path.read_text() == "mine\n" and "already exists" in capsys.readouterr().out


# -- images (I8) ----------------------------------------------------------------------------------------------------

IMG_BODY = ("<!-- t -->\n# Pictures\n\n<!-- p:p1 -->\nText.\n\n<!-- img:hero -->\n![A hero](build/s003/runs/1/hero.png)\n"
            "*Caption: The hero*\n\n<!-- img:web -->\n![Remote](https://example.com/x.png)\n")


def _doc_with_image(engine_env, rel="build/s003/runs/1/hero.png"):
    root = engine_env / "docs" / "my-doc"
    (root / Path(rel).parent).mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(b"\x89PNG fake")
    return root


def test_publish_copies_local_images_next_to_the_page(engine_env, site):
    _doc_with_image(engine_env)
    r = get_publisher("website").publish(Document.parse(IMG_BODY), settings(engine_env, date="2026-12-12"))
    page = site / "pages" / "pictures.md"
    assert (site / "pages" / "pictures" / "hero.png").read_bytes() == b"\x89PNG fake"
    body = front_and_body(page)[1]
    assert "![A hero](hero.png)" in body and "*Caption: The hero*" in body
    assert "![Remote](https://example.com/x.png)" in body                     # a URL is left as it is
    assert r.record == {"path": "site/pages/pictures.md", "slug": "pictures", "images": ["site/pages/pictures/hero.png"]}
    from dockitchen.site_cli import build
    build(site, engine_env / "_site")
    html = (engine_env / "_site" / "pages" / "pictures" / "index.html").read_text()
    assert 'src="hero.png"' in html and (engine_env / "_site" / "pages" / "pictures" / "hero.png").is_file()


@pytest.mark.parametrize("path", ["../outside.png", "/etc/hosts", "build/link.png"])
def test_publish_refuses_an_image_outside_the_document_folder(engine_env, site, path):
    root = _doc_with_image(engine_env)
    (engine_env / "docs" / "outside.png").write_bytes(b"x")
    (root / "build" / "link.png").symlink_to(engine_env / "docs" / "outside.png")
    doc = Document.parse(IMG_BODY.replace("build/s003/runs/1/hero.png", path))
    with pytest.raises(ValueError, match="outside the document folder"):
        get_publisher("website").publish(doc, settings(engine_env))
    with pytest.raises(ValueError, match="outside the document folder"):
        get_publisher("website").preview(doc, settings(engine_env))
    assert not (site / "pages").exists()


def test_publish_refuses_a_missing_image(engine_env, site):
    (engine_env / "docs" / "my-doc").mkdir(parents=True)
    with pytest.raises(ValueError, match="image build/s003/runs/1/hero.png is not there"):
        get_publisher("website").publish(Document.parse(IMG_BODY), settings(engine_env))
    assert not (site / "pages").exists()


def test_two_images_with_one_name_both_survive(engine_env, site):
    _doc_with_image(engine_env)
    _doc_with_image(engine_env, "build/s004/runs/1/hero.png").joinpath("build/s004/runs/1/hero.png").write_bytes(b"2")
    body = IMG_BODY + "\n<!-- img:two -->\n![Two](build/s004/runs/1/hero.png)\n"
    r = get_publisher("website").publish(Document.parse(body), settings(engine_env))
    assert r.record["images"] == ["site/pages/pictures/hero.png", "site/pages/pictures/2-hero.png"]
    assert (site / "pages" / "pictures" / "2-hero.png").read_bytes() == b"2"
    assert "![Two](2-hero.png)" in front_and_body(site / "pages" / "pictures.md")[1]


@pytest.mark.parametrize("where", ["section", "page", "image-folder", "image"])
def test_publish_refuses_a_symlink_inside_the_site(engine_env, site, tmp_path, where):
    """Re-review 4: the section folder, the page, the image folder or a copied image being a symlink is refused, so
    a publish never writes through one (to another file, inside or outside the workspace)."""
    _doc_with_image(engine_env)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "hero.png").write_bytes(b"precious")
    (elsewhere / "pictures.md").write_text("precious\n")
    if where == "section":
        (site / "pages").symlink_to(elsewhere)
    else:
        (site / "pages").mkdir()
        if where == "page":
            (site / "pages" / "pictures.md").symlink_to(elsewhere / "pictures.md")
        elif where == "image-folder":
            (site / "pages" / "pictures").symlink_to(elsewhere)
        else:
            (site / "pages" / "pictures").mkdir()
            (site / "pages" / "pictures" / "hero.png").symlink_to(elsewhere / "hero.png")
    for call in ("preview", "publish"):
        kw = {"update": "true"}
        with pytest.raises(ValueError, match="symlink"):
            getattr(get_publisher("website"), call)(Document.parse(IMG_BODY), settings(engine_env, **kw))
    assert (elsewhere / "hero.png").read_bytes() == b"precious"
    assert (elsewhere / "pictures.md").read_text() == "precious\n"


# -- doc in front matter, the overwrite rule, inline images (Step 2.3 Task 5) ---------------------------------------

def test_front_matter_has_doc(engine_env, site):
    get_publisher("website").publish(Document.parse(BODY), settings(engine_env, slug="p"))
    assert front_and_body(site / "pages" / "p.md")[0]["doc"] == "my-doc"
    get_publisher("website").publish(Document.parse(BODY), {"slug": "q"})       # no doc_root: no doc key
    assert "doc" not in front_and_body(site / "pages" / "q.md")[0]


def test_republish_of_the_same_doc_updates(engine_env, site):
    d = get_publisher("website")
    d.publish(Document.parse(BODY), settings(engine_env, slug="p", date="2026-01-01"))
    r = d.publish(Document.parse(BODY.replace("Larder runs", "It runs")), settings(engine_env, slug="p", date="2026-01-01"))
    assert r.record["path"] == "site/pages/p.md" and "It runs" in (site / "pages" / "p.md").read_text()
    assert "would replace" in d.preview(Document.parse(BODY), settings(engine_env, slug="p"))


def test_another_docs_page_refused(engine_env, site):
    d = get_publisher("website")
    d.publish(Document.parse(BODY), settings(engine_env, slug="p"))
    first = (site / "pages" / "p.md").read_text()
    with pytest.raises(ValueError, match=r"refusing to overwrite site/pages/p.md: it is my-doc's page "
                                         r"\(set update: true to replace it\)"):
        d.publish(Document.parse(BODY), other(engine_env, slug="p"))
    assert (site / "pages" / "p.md").read_text() == first
    d.publish(Document.parse(BODY), other(engine_env, slug="p", update=True))
    assert front_and_body(site / "pages" / "p.md")[0]["doc"] == "other-doc"


def test_page_without_doc_refused_without_update(engine_env, site):
    (site / "pages").mkdir()
    (site / "pages" / "p.md").write_text("---\ntitle: Old\n---\n\nhand written\n")
    with pytest.raises(ValueError, match="site/pages/p.md: it has no doc"):
        get_publisher("website").publish(Document.parse(BODY), settings(engine_env, slug="p"))
    assert "hand written" in (site / "pages" / "p.md").read_text()
    get_publisher("website").publish(Document.parse(BODY), settings(engine_env, slug="p", update=True))
    assert front_and_body(site / "pages" / "p.md")[0]["doc"] == "my-doc"


PARA_BODY = ("<!-- t -->\n# Inline\n\n<!-- p:p1 -->\nSee ![chart](build/s003/runs/1/hero.png) and "
             "![web](https://example.com/x.png) here.\n\n<!-- p:p2 -->\n```md\n![code](build/nope.png)\n```\n")


def test_paragraph_image_copied_and_relinked(engine_env, site):
    _doc_with_image(engine_env)
    r = get_publisher("website").publish(Document.parse(PARA_BODY), settings(engine_env, slug="i"))
    assert (site / "pages" / "i" / "hero.png").read_bytes() == b"\x89PNG fake"
    body = front_and_body(site / "pages" / "i.md")[1]
    assert "See ![chart](hero.png) and ![web](https://example.com/x.png) here." in body
    assert "![code](build/nope.png)" in body                                  # inside a code fence: left alone
    assert r.record["images"] == ["site/pages/i/hero.png"]


def test_paragraph_image_outside_the_doc_refused(engine_env, site):
    _doc_with_image(engine_env)
    doc = Document.parse(PARA_BODY.replace("build/s003/runs/1/hero.png", "../outside.png"))
    for call in ("preview", "publish"):
        with pytest.raises(ValueError, match="outside the document folder"):
            getattr(get_publisher("website"), call)(doc, settings(engine_env, slug="i"))
    assert not (site / "pages").exists()
    missing = Document.parse(PARA_BODY.replace("build/s003/runs/1/hero.png", "build/gone.png"))
    with pytest.raises(ValueError, match="is not there"):
        get_publisher("website").publish(missing, settings(engine_env, slug="i"))


def test_code_spans_and_indented_code_keep_image_syntax(engine_env, site):
    text = ("<!-- t -->\n# Code\n\n<!-- p:p1 -->\nWrite `![x](gone.png)` for an image.\n\n<!-- p:p2 -->\n"
            "Example:\n    ![y](gone2.png)\n\n<!-- p:p3 -->\nText\n```\n![z](gone3.png)\n```\n")
    r = get_publisher("website").publish(Document.parse(text), settings(engine_env, slug="c"))
    body = front_and_body(site / "pages" / "c.md")[1]
    for kept in ("`![x](gone.png)`", "    ![y](gone2.png)", "![z](gone3.png)"):
        assert kept in body
    assert "images" not in r.record


def test_image_path_with_spaces_in_angle_brackets_is_relinked(engine_env, site):
    _doc_with_image(engine_env, "build/my img.png")
    body = "<!-- t -->\n# Sp\n\n<!-- p:p1 -->\nSee ![a](<build/my img.png>) now.\n"
    get_publisher("website").publish(Document.parse(body), settings(engine_env, slug="sp"))
    assert (site / "pages" / "sp" / "my img.png").read_bytes() == b"\x89PNG fake"
    assert "See ![a](<my img.png>) now." in front_and_body(site / "pages" / "sp.md")[1]


def test_preview_does_not_promise_a_replace_that_publish_refuses(engine_env, site):
    d = get_publisher("website")
    d.publish(Document.parse(BODY), settings(engine_env, slug="p"))
    with pytest.raises(ValueError, match="refusing to overwrite"):
        d.preview(Document.parse(BODY), other(engine_env, slug="p"))
