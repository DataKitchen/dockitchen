"""The Publish box (Step 2.5, Task 12): its API (a destination's checklist from the dry run, the LinkedIn preview, a
request for a queue destination, a job for any other, the notes' allowed keys, the status after) and the panel in
Chromium. The workspace is this module's own; every publish runs a fixture destination (the `file` publisher into
the workspace's out/ folder), never a real one."""
from __future__ import annotations

import json
import time

import pytest
import yaml

import json_cases as jc

from .browser import app_server, open_app
from .compare import mockup_page, set_viewport, shot_pair
from .http import get, post, running
from .test_doc_page import canvas

DOC = "pubbox"


def _cli(ws, *argv):
    code, out, err = jc.run_json([*argv, "--json"], ws.env, ws.root)
    assert code in (0, 1), (argv, out, err)
    return json.loads(out)


def _destination(ws, name, **fields):
    body = {"name": name, "label": fields.pop("label", name.title()), "runs": fields.pop("runs", "server-queue"),
            "how": "file", **fields}
    (ws.root / "org" / "destinations" / f"{name}.yaml").write_text(yaml.safe_dump(body, sort_keys=False))


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("pubbox"))
    jc.add_page_destination(f)                                                    # page: server-queue, file
    _destination(f, "local", label="Local file", runs="claude-session", description="A Markdown file in out/.",
                 settings={"path": "out/local-{slug}.md"})
    _destination(f, "linkedin", label="LinkedIn", preview="linkedin", settings={"path": "out/li-{slug}.md"})
    _destination(f, "bare", label="No path")                                      # `file` without its required path
    _cli(f, "new", DOC, "--template", "post", "--input", "title=Pub box", "--input", "audience=engineers")
    jc.add_step(f, "s001", doc=DOC, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))
    _cli(f, "run", DOC, "s001", "--no-review", "--no-steps")
    f.responses.write_text("[]")
    import os
    import subprocess
    for args in (("add", "-A"), ("commit", "-q", "-m", "a document to publish")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env={**os.environ, **f.env})
    return f


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root) as a:
        yield a


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()


def rows(app, doc=DOC, head=None):
    r = get(app, f"/api/docs/{doc}/publish" + (f"?head={head}" if head else ""))
    assert r.status == 200, r.text
    return r.json()


def dest(info, name):
    return next(d for d in info["destinations"] if d["name"] == name)


def requests(ws, doc=DOC):
    d = ws.docs / doc / "publish_requests"
    return sorted(d.glob("*.yaml")) if d.is_dir() else []


def wait_done(app, job, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        jobs = get(app, "/api/jobs").json()["jobs"]
        st = next((j for j in jobs if j["job"] == job), None)
        if st and st["status"] != "running":
            return st
        time.sleep(0.3)
    raise AssertionError("the job did not finish")


# ---------- the dry run's additions ----------

def test_dry_run_json_gains_problems_and_preview(ws):
    code, out, err = jc.run_json(["publish", DOC, "--to", "page", "--dry-run", "--json"], ws.env, ws.root)
    assert code == 0, err
    rec = json.loads(out)["record"]
    assert rec["status"] == "would-publish" and rec["problems"] == []
    assert rec["preview"].startswith("would write the document as markdown to out/")
    code, out, err = jc.run_json(["publish", DOC, "--to", "bare", "--dry-run", "--json"], ws.env, ws.root)
    rec = json.loads(out)["record"]
    assert rec["status"] == "would-publish" and "file needs path" in rec["problems"][0] and "preview" not in rec


def test_dry_run_writes_nothing(ws):
    import subprocess
    before = subprocess.run(["git", "status", "--porcelain"], cwd=ws.root, capture_output=True, text=True).stdout
    jc.run_json(["publish", DOC, "--to", "page", "--dry-run", "--json"], ws.env, ws.root)
    after = subprocess.run(["git", "status", "--porcelain"], cwd=ws.root, capture_output=True, text=True).stdout
    assert before == after and not (ws.root / "out").exists()


# ---------- GET: the checklist, the preview ----------

def test_checklist_from_validate(app, ws):
    info = rows(app)
    assert info["step"] == "s001" and info["head"] is None
    bare = dest(info, "bare")
    assert bare["checks"] == [{"ok": False, "text": bare["checks"][0]["text"]}] and "file needs path" in bare["checks"][0]["text"]
    assert dest(info, "page")["checks"] == [{"ok": True, "text": "Ready"}]
    assert dest(info, "page")["queue"] is True and dest(info, "local")["queue"] is False
    assert dest(info, "local")["help"] == "A Markdown file in out/."
    assert info["destinations"][0]["template_choice"] is True        # the template's first destination
    assert [d["template_choice"] for d in info["destinations"]].count(True) == 1
    # publishing a destination whose checklist fails is refused, and nothing is written
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "bare"})
    assert r.status == 409 and "file needs path" in r.json()["error"] and r.json()["problems"]
    assert requests(ws) == [] and get(app, "/api/jobs").json()["jobs"] == []


def test_linkedin_preview_only_where_asked(app):
    info = rows(app)
    pv = dest(info, "linkedin")["preview"]
    assert pv["limit"] == 3000 and pv["cut_at"] == 210 and pv["chars"] == len(pv["text"])
    assert pv["text"].startswith("A title\n\nIntro\n\nSome words.")
    assert "preview" not in dest(info, "page")


def test_unknown_version_and_document(app):
    assert get(app, f"/api/docs/{DOC}/publish?head=nope").status == 404
    assert get(app, "/api/docs/ghost/publish").status == 404
    assert get(app, f"/api/docs/{DOC}/publish?head=BAD_NAME").status == 400


# ---------- POST ----------

def test_notes_only_allowed_keys(app, ws):
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "notes": "slug: x\nurl: http://evil.example\nargv: [\"sh\"]"})
    assert r.status == 400 and "argv, url" in r.json()["error"] and "allowed:" in r.json()["error"]
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "notes": "no colon here"})
    assert r.status == 400 and '"key: value"' in r.json()["error"]
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "notes": "slug: {file:x}"})
    assert r.status == 400
    assert requests(ws) == [] and get(app, "/api/jobs").json()["jobs"] == []
    from dockitchen.app.api.publish import parse_notes
    assert parse_notes("Slug: a-b\ntags: x,  y\n\ndate: 2026-12-13") == {"slug": "a-b", "tags": "x,y", "date": "2026-12-13"}


def test_queue_destination_requests(app, ws):
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "notes": "slug: pub-box\ntags: a, b"})
    assert r.status == 200, r.text
    out = r.json()
    assert out["queued"] is True and out["step"] == "s001" and out["file"].endswith("-page.yaml")
    (path,) = requests(ws)
    req = yaml.safe_load(path.read_text())
    assert req["target"] == "page" and req["status"] == "pending" and req["step"] == "s001"
    assert req["settings"] == {"slug": "pub-box", "tags": ["a", "b"]}
    h = rows(app)["history"]
    assert h[0]["pending"] is True and h[0]["target"] == "page"
    assert not (ws.root / "out").exists()                           # a request publishes nothing by itself
    path.unlink()


def test_direct_destination_publishes_as_job_then_site_updates(app, ws):
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "local", "notes": "slug: from-the-box"})
    assert r.status == 200, r.text
    out = r.json()
    assert out["queued"] is False and out["job"].startswith("j")
    assert wait_done(app, out["job"])["status"] == "done"
    assert (ws.root / "out" / "local-from-the-box.md").read_text().startswith("# A title")
    assert requests(ws) == []
    # a second publish while one runs is the job layer's 409; after it, the document and Documents say Published
    s = get(app, f"/api/docs/{DOC}").json()
    assert s["key"] == "published" and s["word"] == "Published"
    row = next(d for d in get(app, "/api/documents").json()["documents"] if d["doc"] == DOC)
    assert row["key"] == "published" and row["word"] == "Published"
    info = rows(app)
    assert info["history"][0]["pending"] is False and info["history"][0]["label"]
    assert dest(info, "local")["published_at"]                       # "Published before (<date>): this replaces it."


def test_published_status_after(app, ws):
    s = get(app, f"/api/docs/{DOC}").json()
    assert s["key"] == "published" and s["tone"] == "ok" and s["word"] == "Published"


# ---------- the panel in Chromium ----------

@pytest.fixture(scope="module")
def box_ws(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("pubpage"))
    jc.add_page_destination(f)
    _destination(f, "local", label="Local file", runs="claude-session", description="A Markdown file in out/.",
                 settings={"path": "out/local-{slug}.md"})
    _destination(f, "linkedin", label="LinkedIn", preview="linkedin", settings={"path": "out/li-{slug}.md"})
    _destination(f, "bare", label="No path")
    long = "\n\n".join(f"Paragraph {i} about the thing, with a [link](https://example.com) and **bold** words." for i in range(60))
    (f.docs / jc.DOC / "recipe").mkdir(exist_ok=True)
    _cli(f, "new", "long-one", "--template", "post", "--input", "title=Long")
    jc.add_step(f, "s001", doc="long-one", after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text># Long\n\n{long}\n\n## FAQ\n\nA question.</text>"]))
    _cli(f, "run", "long-one", "s001", "--no-review", "--no-steps")
    f.responses.write_text("[]")
    import os
    import subprocess
    for args in (("add", "-A"), ("commit", "-q", "-m", "docs")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env={**os.environ, **f.env})
    return f


@pytest.fixture(scope="module")
def box_proc(_chromium, box_ws):
    p = app_server(box_ws.root, box_ws.env)
    yield p
    p.stop()


def open_box(page, proc, doc=jc.DOC):
    open_app(page, proc, f"/docs/{doc}")
    canvas(page)
    page.wait_for_selector("#c-pub:not([hidden])")
    page.click("#c-pub")
    page.wait_for_selector(".pubpanel .pubopt")
    return page.locator(".pubpanel")


def opt(box, label):
    """The destination option whose title is exactly `label`."""
    return box.locator(".pubopt").filter(has=box.page.get_by_text(label, exact=True))


def test_box_checklists_preview_and_notes(page, box_proc):
    box = open_box(page, box_proc, "long-one")
    assert box.locator("h2").inner_text() == "Publish"
    assert "Publishes the latest draft (s001" in box.inner_text()
    assert box.locator(".pubopt").count() >= 4
    first = box.locator(".pubopt").first
    assert "Template's choice" in first.inner_text()
    bare = opt(box, "No path")
    assert "Problem: " in bare.inner_text() and "file needs path" in bare.inner_text()
    ready = opt(box, "Page")
    assert "Ready" in ready.inner_text()
    li = opt(box, "LinkedIn")
    assert "/ 3,000 characters (over the limit)" in li.inner_text()          # 60 paragraphs: over
    assert li.locator(".count.over").count() == 1
    assert "…see more" in li.locator(".lipv .cut").inner_text()
    assert box.locator("textarea").get_attribute("placeholder") == "Slug, tags, date…"
    # a destination whose checks fail cannot be published
    bare.locator("input").check()
    assert box.locator(".pubgo").is_disabled() and "Fix the problems listed under No path" in box.inner_text()
    ready.locator("input").check()
    assert box.locator(".pubgo").is_enabled()


def test_box_confirm_then_publishing_line(page, box_proc, box_ws):
    box = open_box(page, box_proc)
    opt(box, "Local file").locator("input").check()
    box.locator("textarea").fill("slug: box-shot")
    box.locator(".pubgo").click()
    assert "Publish the latest draft as Local file?" in box.locator(".pubconfirm").inner_text()
    box.locator(".pubconfirm", has_text="Publish the latest").get_by_role("button", name="Cancel").click()
    assert box.locator(".pubconfirm").is_hidden()
    box.locator(".pubgo").click()
    box.get_by_role("button", name="Yes, publish").click()
    page.wait_for_selector(".pubconfirm:has-text('Publishing. Progress is in Jobs; the result shows below when it is done.')")
    assert box.locator(".pubgo").is_disabled()
    page.wait_for_function("() => document.querySelector('#c-status').textContent === 'Published'", timeout=60000)
    page.wait_for_selector(".pubpanel .pubrow.done")
    assert "Published " in box.locator(".pubrow.done").first.inner_text()
    assert (box_ws.root / "out" / "local-box-shot.md").is_file()
    box.get_by_role("button", name="Close").click()
    assert page.locator(".pubpanel").count() == 0


def test_box_refused_notes_shown_in_the_confirm(page, box_proc):
    box = open_box(page, box_proc, "long-one")
    opt(box, "Page").locator("input").check()
    box.locator("textarea").fill("url: http://x.example")
    box.locator(".pubgo").click()
    box.get_by_role("button", name="Yes, publish").click()
    page.wait_for_selector(".pubconfirm .err")
    assert "may not set url" in box.locator(".pubconfirm .err").inner_text()


@pytest.mark.parametrize("width", (1440, 1100, 390))
def test_like_mockup_shots(page, box_proc, width):
    set_viewport(page, width)
    box = open_box(page, box_proc, "long-one")
    mock = mockup_page(page, "doc-answer-what-larder-checks", width)
    mock.dispatch_event(".card.k-publish", "click")
    mock.wait_for_selector("#c-insp.open .pubopts")
    a, m = shot_pair("publish", page, mock, width)
    assert a.stat().st_size > 1000 and m.stat().st_size > 1000
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert box.evaluate("(e) => e.scrollWidth <= e.clientWidth")
    pw = box.bounding_box()["width"]
    assert (abs(pw - width) <= 1) if width <= 560 else (pw < width)
    probes = ((".pubopt.sel", ["border-radius", "padding-top", "border-top-width", "font-size", "line-height"]),
              (".pubopt:not(.sel)", ["border-radius", "padding-top", "border-top-width", "font-size"]),
              (".pubopts", ["row-gap"]), (".pubnote", ["font-size", "row-gap"]), (".pubtxt > span", ["font-size"]))
    read = """([root, sel, props]) => { const e = document.querySelector(root + ' ' + sel), cs = getComputedStyle(e), o = {};
      for (const p of props) o[p] = cs.getPropertyValue(p); return o; }"""
    for sel, props in probes:
        assert page.evaluate(read, [".pubpanel", sel, props]) == mock.evaluate(read, ["#c-insp", sel, props]), sel
    mock.close()
    set_viewport(page, 1440)
