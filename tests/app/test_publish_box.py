"""The Publish box (Step 2.5, Task 12): its API (a destination's checklist from the dry run, the LinkedIn preview, a
request for a queue destination, a job for any other, the notes' allowed keys, the status after) and the panel in
Chromium. The workspace is this module's own; every publish runs a fixture destination (the `file` publisher into
the workspace's out/ folder), never a real one."""
from __future__ import annotations

import json
import sys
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
    _destination(f, "local", label="Local file", runs="local", description="A Markdown file in out/.",
                 settings={"path": "out/local-{slug}.md"})
    _destination(f, "linkedin", label="LinkedIn", preview="linkedin", settings={"path": "out/li-{slug}.md"})
    _destination(f, "bare", label="No path")                                      # `file` without its required path
    _destination(f, "broken", label="Broken", runs="local", settings={"path": "out/blocker/{slug}.md"})   # fails when it runs:
    (f.root / "out").mkdir(exist_ok=True)
    (f.root / "out" / "blocker").write_text("a file where the folder would go\n")                  # out/blocker is a file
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
        if st and st["status"] not in ("running", "queued"):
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
    assert before == after


# ---------- GET: the checklist, the preview ----------

def test_checklist_from_validate(app, ws):
    info = rows(app)
    assert info["step"] == "s001" and info["head"] is None
    bare = dest(info, "bare")
    assert len(bare["checks"]) == 1 and bare["checks"][0]["ok"] is False
    assert bare["checks"][0]["text"].startswith("No path is missing a setting: path (a file path")
    assert dest(info, "page")["checks"] == [{"ok": True, "text": "Ready"}]
    assert dest(info, "page")["queue"] is True and dest(info, "local")["queue"] is False
    assert dest(info, "local")["help"] == "A Markdown file in out/."
    assert dest(info, "page")["help"] == "Publishes to Page."            # no internal names in the fallback
    assert info["words"] > 0 and info["sections"] == 2 and info["markdown"].startswith("# A title")
    assert info["destinations"][0]["template_choice"] is True        # the template's first destination
    assert [d["template_choice"] for d in info["destinations"]].count(True) == 1
    # publishing a destination whose checklist fails is refused, and nothing is written
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "bare"})
    assert r.status == 409 and "missing a setting: path" in r.json()["error"] and r.json()["problems"]
    assert requests(ws) == []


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
    assert requests(ws) == []
    from dockitchen.app.api.publish import parse_notes
    assert parse_notes("Slug: a-b\ntags: x,  y\n\ndate: 2026-12-13") == {"slug": "a-b", "tags": "x,y", "date": "2026-12-13"}


def test_queue_destination_publishes_as_a_job_on_a_server(app, ws):
    """`dockitchen serve` has no publish queue (Task 24): a `server-queue` destination is a publish job at once, for the
    signed-in account, pinned to the step the box showed, and no request file is made."""
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "page", "notes": "slug: pub-box\ntags: a, b",
                                               "version": rows(app)["version"]})
    assert r.status == 200, r.text
    out = r.json()
    assert out["queued"] is False and out["step"] == "s001" and out["job"].startswith("j")
    assert wait_done(app, out["job"])["status"] == "done"
    assert (ws.root / "out" / "pub-box.md").is_file()
    assert requests(ws) == []


def test_a_failed_publish_shows_in_the_history_with_its_reason(app, ws):
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "broken", "version": rows(app)["version"]})
    assert r.status == 200, r.text
    st = wait_done(app, r.json()["job"])
    assert st["status"] in ("failed", "done") and st.get("code") != 0
    first = next(h for h in rows(app)["history"] if h.get("failed"))
    assert first["target"] == "broken" and first["label"] == "Broken" and first["at"]
    assert first["error"] and "DOCKITCHEN_TRUST" not in first["error"] and len(first["error"]) <= 300


def test_direct_destination_publishes_as_job_then_status_updates(app, ws):
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "local", "notes": "slug: from-the-box",
                                               "version": rows(app)["version"]})
    assert r.status == 200, r.text
    out = r.json()
    assert out["queued"] is False and out["job"].startswith("j")
    assert wait_done(app, out["job"])["status"] == "done"
    assert (ws.root / "out" / "local-from-the-box.md").read_text().startswith("# A title")
    assert requests(ws) == []
    # a second publish while one runs is the job layer's 409; after it, the document and Documents say Published
    s = get(app, f"/api/docs/{DOC}").json()
    assert s["key"] == "published" and s["word"] == "Published" and s["tone"] == "ok"    # the chip
    row = next(d for d in get(app, "/api/documents").json()["documents"] if d["doc"] == DOC)
    assert row["key"] == "published" and row["word"] == "Published"
    info = rows(app)
    assert info["history"][0]["pending"] is False and info["history"][0]["label"]
    assert dest(info, "local")["published_at"]                       # "Published before (<date>): this replaces it."


def test_a_publish_that_works_clears_the_failed_row(app, ws):
    """The failed row stays until a publish to that destination succeeds; rows sort by the moment, though
    published.json writes local time and the jobs UTC."""
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "broken", "version": rows(app)["version"]})
    wait_done(app, r.json()["job"])
    assert [h["target"] for h in rows(app)["history"] if h.get("failed")] == ["broken"]
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "local", "notes": "slug: after-the-failure",
                                               "version": rows(app)["version"]})
    assert wait_done(app, r.json()["job"])["status"] == "done"
    hist = rows(app)["history"]
    assert hist[0]["path"] == "out/local-after-the-failure.md"        # newer than the failure, though in local time
    assert [h["target"] for h in hist if h.get("failed")] == ["broken"]  # another destination's publish leaves it
    blocker = ws.root / "out" / "blocker"
    blocker.unlink()                                                    # the destination works again
    try:
        r = post(app, f"/api/docs/{DOC}/publish", {"target": "broken", "notes": "slug: fixed",
                                                   "version": rows(app)["version"]})
        assert wait_done(app, r.json()["job"])["status"] == "done"
        assert not any(h.get("failed") for h in rows(app)["history"])
    finally:
        import shutil
        shutil.rmtree(blocker, ignore_errors=True)
        blocker.write_text("a file where the folder would go\n")


# ---------- the panel in Chromium ----------

@pytest.fixture(scope="module")
def box_ws(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("pubpage"))
    jc.add_page_destination(f)
    _destination(f, "local", label="Local file", runs="local", description="A Markdown file in out/.",
                 settings={"path": "out/local-{slug}.md"})
    _destination(f, "linkedin", label="LinkedIn", preview="linkedin", settings={"path": "out/li-{slug}.md"})
    _destination(f, "bare", label="No path")
    _destination(f, "broken", label="Broken", runs="local", settings={"path": "out/blocker/{slug}.md"})
    (f.root / "out").mkdir(exist_ok=True)
    (f.root / "out" / "blocker").write_text("a file where the folder would go\n")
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
    assert "No path is missing a setting: path" in bare.inner_text()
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


# ---------- Task 12 review fixes ----------

def test_direct_loads_the_destination_once(ws, monkeypatch):
    from dockitchen import publish_queue
    from dockitchen.engine import templates_lib as tl
    calls = []
    real = tl.load_destination
    monkeypatch.setattr(tl, "load_destination", lambda n: (calls.append(n), real(n))[1])
    assert publish_queue._direct("local")[0] == "file"
    assert calls == ["local"]
    assert publish_queue._direct("page") is None


def test_set_file_means_set(ws, tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("A title: with \"quotes\" and\nnewlines, [x]")
    a = jc.run_json(["publish", DOC, "--to", "local", "--dry-run", "--set", "slug=a-b", "--json"], ws.env, ws.root)
    b = jc.run_json(["publish", DOC, "--to", "local", "--dry-run", "--set-file", f"description={f}", "--json"], ws.env, ws.root)
    assert a[0] == b[0] == 0, (a, b)
    assert json.loads(b[1])["record"]["settings"]["description"] == f.read_text()
    from dockitchen.engine.cli import _file_settings, _settings
    assert _file_settings([f"tags={f}"]) == _settings([f"tags={f.read_text()}"])
    f.write_bytes(b"one\r\ntwo\r\n")                      # saved on Windows: the value has no \r
    assert _file_settings([f"description={f}"]) == {"description": "one\ntwo\n"}
    bad = jc.run_json(["publish", DOC, "--to", "local", "--dry-run", "--set-file", f"nope={tmp_path}/missing", "--json"], ws.env, ws.root)
    assert bad[0] == 2 and "cannot read" in bad[1] + bad[2]


def test_job_calls_hold_no_note_text(app, ws):
    note = "TOP-SECRET-TITLE with spaces; $(touch x) {step}"
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "local", "version": rows(app)["version"],
                                               "notes": "slug: free-text\ntitle: " + note.replace("{step}", "")})
    assert r.status == 200, r.text
    job = r.json()["job"]
    jj = json.loads((ws.root / ".dockitchen" / "jobs" / job / "job.json").read_text())
    assert "TOP-SECRET" not in json.dumps(jj["calls"]) and "free-text" not in json.dumps(jj["calls"])
    assert any(a.startswith("--set-file=title=") for a in jj["calls"][0])
    assert wait_done(app, job)["status"] == "done"
    assert (ws.root / "out" / "local-free-text.md").is_file()


@pytest.mark.trust_gate
def test_command_destination_needs_approval_in_the_checklist(tmp_path, monkeypatch):
    f = jc.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("DOCKITCHEN_TRUST", raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    _destination(f, "runner", label="Runner", runs="local", how="command", settings={"argv": ["true"]})
    _cli(f, "new", DOC, "--template", "post", "--input", "title=T")
    jc.add_step(f, "s001", doc=DOC, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))
    _cli(f, "run", DOC, "s001", "--no-review", "--no-steps")
    with running(f.root) as app:
        row = dest(rows(app), "runner")
        assert row["checks"][0]["ok"] is False and row["checks"][0]["text"].startswith("Needs approval: ")
        assert not (f.root / ".dockitchen" / "trust" / "pending").exists()          # a check asks nobody and records nothing
        r = post(app, f"/api/docs/{DOC}/publish", {"target": "runner"})
        assert r.status == 409 and "Needs approval" in r.json()["error"]
        from dockitchen import trust
        trust.approve([trust.command_destination_item(["true"], {})], "pat")
        assert dest(rows(app), "runner")["checks"] == [{"ok": True, "text": "Ready"}]


def test_box_copy_as_markdown_and_bottom_bar(page, box_proc):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=box_proc.url)
    box = open_box(page, box_proc, "long-one")
    # the panel ends where the canvas's bottom bar starts
    pb = box.bounding_box()
    foot = page.evaluate("() => { const f = document.querySelector('iframe.cv'); return f.getBoundingClientRect().top"
                         " + f.contentDocument.querySelector('.zfoot').getBoundingClientRect().top; }")
    assert abs(pb["y"] + pb["height"] - foot) <= 1
    copy = opt(box, "Copy as Markdown")
    assert "Nothing is recorded." in copy.inner_text()
    copy.locator("input").check()
    box.locator(".pubgo").click()
    box.get_by_role("button", name="Yes, publish").click()
    page.wait_for_selector(".pubconfirm:has-text('Copied to the clipboard.')")
    text = page.evaluate("() => navigator.clipboard.readText()")
    if sys.platform == "win32":     # Chromium keeps text on the Windows clipboard with \r\n line ends
        text = text.replace("\r\n", "\n")
    assert text.startswith("# Long\n\nParagraph 0") and "<!--" not in text
    box.get_by_role("button", name="Full screen").click()
    assert abs(box.bounding_box()["width"] - 1440) <= 1


def test_command_destination_secret_in_the_server_env_is_ready(tmp_path, monkeypatch):
    """0.5.2 (B4): the check runs in a child with the scrubbed worker environment; it gets the destination's own
    `PUBLISH_` secrets by the rule a publish job does, so a set secret is not reported missing (and its value is
    never shown). Unset, the message still appears."""
    f = jc.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("DOCKITCHEN_TRUST", raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    (f.root / "tools").mkdir()
    (f.root / "tools" / "post.sh").write_text("cat >/dev/null\n")
    settings = {"argv": ["sh", "tools/post.sh"], "secret": ["PUBLISH_X"], "files": ["tools/post.sh"]}
    _destination(f, "runner", label="Runner", runs="local", how="command", settings=settings)
    _cli(f, "new", DOC, "--template", "post", "--input", "title=T")
    jc.add_step(f, "s001", doc=DOC, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))
    _cli(f, "run", DOC, "s001", "--no-review", "--no-steps")
    from dockitchen import trust
    trust.approve([trust.command_destination_item(settings["argv"], settings)], "pat")
    with running(f.root) as app:
        monkeypatch.delenv("PUBLISH_X", raising=False)
        row = dest(rows(app), "runner")
        assert row["checks"][0]["ok"] is False and "PUBLISH_X" in row["checks"][0]["text"]
        assert "not set" in row["checks"][0]["text"]
        monkeypatch.setenv("PUBLISH_X", "s3cret-value")
        info = rows(app)
        assert dest(info, "runner")["checks"] == [{"ok": True, "text": "Ready"}]
        assert "s3cret-value" not in json.dumps(info)


# ---------- 0.5.3: the demo site on this computer opens in a new tab ----------

@pytest.fixture(scope="module")
def site_ws(tmp_path_factory):
    import os
    import shutil
    import subprocess
    from importlib import resources
    f = jc.build(tmp_path_factory.mktemp("localsite"))
    shutil.copytree(resources.files("dockitchen") / "data" / "starter" / "site", f.root / "site")
    (f.root / "org" / "destinations" / "local-site.yaml").write_bytes(
        (resources.files("dockitchen") / "data" / "starter" / "destinations" / "local-site.yaml").read_bytes())
    _cli(f, "new", "to-my-site", "--template", "post", "--input", "title=To my site", "--input", "audience=engineers")
    jc.add_step(f, "s001", doc="to-my-site", after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps(["<text># Hello from my laptop\n\n## Intro\n\nSome words.\n</text>"]))
    _cli(f, "run", "to-my-site", "s001", "--no-review", "--no-steps")
    f.responses.write_text("[]")
    for args in (("add", "-A"), ("commit", "-q", "-m", "a document for my site")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env={**os.environ, **f.env})
    return f


@pytest.fixture(scope="module")
def laptop_url(_chromium, site_ws):
    p = app_server(site_ws.root, site_ws.env, laptop=True)
    yield p
    p.stop()


def test_publish_opens_page_in_new_tab(page, laptop_url, site_ws):
    from .browser import open_laptop
    open_laptop(page, laptop_url, "/docs/to-my-site")
    canvas(page)
    page.wait_for_selector("#c-pub:not([hidden])")
    page.click("#c-pub")
    page.wait_for_selector(".pubpanel .pubopt")
    box = page.locator(".pubpanel")
    opt(box, "My site").locator("input").check()
    box.locator(".pubgo").click()
    with page.expect_popup() as popped:
        box.get_by_role("button", name="Yes, publish").click()
    tab = popped.value
    tab.wait_for_url("**/site/posts/*/", timeout=60000)
    assert tab.url == laptop_url.url + "/site/posts/to-my-site/"
    assert "Hello from my laptop" in tab.locator("h1").inner_text()
    page.wait_for_selector(".pubconfirm .pubopen")
    a = box.locator(".pubconfirm .pubopen")
    assert a.inner_text() == "Open your page" and a.get_attribute("target") == "_blank"
    assert a.get_attribute("href") == tab.url
    rec = json.loads((site_ws.docs / "to-my-site" / "published.json").read_text())["local-site"]
    assert rec["url"] == tab.url and rec["local"] is True
    page.wait_for_selector(f'.pubpanel .publink[href="{tab.url}"]')       # the history links it too
    tab.close()


def test_failed_local_publish_closes_the_tab_and_says_so(page, laptop_url, site_ws):
    from .browser import open_laptop
    broken = site_ws.root / "site" / "broken.md"
    broken.write_text("---\ntitle: [unclosed\n---\n\nx\n")          # the site no longer builds
    try:
        open_laptop(page, laptop_url, "/docs/to-my-site")
        canvas(page)
        page.wait_for_selector("#c-pub:not([hidden])")
        page.click("#c-pub")
        page.wait_for_selector(".pubpanel .pubopt")
        box = page.locator(".pubpanel")
        opt(box, "My site").locator("input").check()
        box.locator(".pubgo").click()
        with page.expect_popup() as popped:
            box.get_by_role("button", name="Yes, publish").click()
        tab = popped.value
        page.wait_for_selector(".pubconfirm .err", timeout=60000)
        assert box.locator(".pubconfirm .err").inner_text() == "It did not publish to your site. Jobs shows why."
        assert box.locator(".pubconfirm .pubopen").count() == 0
        assert tab.is_closed()
    finally:
        broken.unlink()


# ---------- 0.5.4: what the destination requires, checked before it publishes, and one revise to add it ----------

FIXED = ("# A title\n\n## Intro\n\nSome words.\n\n## Key points\n\n- One.\n\n## FAQ\n\n"
         "### What are the key points in this blog?\n\nOne.\n")


def test_requires_and_checks_refuse_before_publish_and_fix_adds_them(ws):
    _destination(ws, "geoblog", label="Geo blog", requires=["section:key-points", "section:faq"],
                 checks=["faq-first-key-points"], settings={"path": "out/blog-{slug}.md"})
    doc = "pubfix"                       # its own document: the tests above move DOC's main
    _cli(ws, "new", doc, "--template", "post", "--input", "title=Pub fix", "--input", "audience=engineers")
    jc.add_step(ws, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    ws.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))
    _cli(ws, "run", doc, "s001", "--no-review", "--no-steps")
    try:
        with running(ws.root) as app:     # its own server: a test above starts one on another workspace
            info = rows(app, doc)
            b = dest(info, "geoblog")
            text = b["checks"][0]["text"]
            assert b["checks"][0]["ok"] is False and text.startswith("Geo blog needs what this draft lacks:")
            assert "## Key points" in text and "What are the key points in this blog?" in text
            assert b["fix"] is True and "fix" not in dest(info, "page")
            assert "does not list Geo blog" in b["help"] and b["off_template"] is True
            assert "does not list" not in dest(info, "local")["help"]          # no rules: no note
            r = post(app, f"/api/docs/{doc}/publish", {"target": "geoblog"})
            assert r.status == 409 and "Key points" in r.json()["error"] and requests(ws, doc) == []
            assert post(app, f"/api/docs/{doc}/fix-for-publish", {"target": "page"}).status == 409   # nothing to add
            ws.responses.write_text(json.dumps([f"<text>{FIXED}</text>"]))
            r = post(app, f"/api/docs/{doc}/fix-for-publish", {"target": "geoblog"})
            assert r.status == 200, r.text
            assert r.json()["estimate_calls"] == 1 and any("Key points" in p for p in r.json()["problems"])
            st = wait_done(app, r.json()["job"])
            assert st["status"] == "done", st
            after = dest(rows(app, doc), "geoblog")
            assert after["checks"] == [{"ok": True, "text": "Ready"}] and "fix" not in after
            rev = sorted((ws.docs / doc / "recipe" / "steps").glob("*revise*.md"))[-1].read_text()
            assert "Before this publishes to Geo blog" in rev and "## Key points" in rev
    finally:
        (ws.root / "org" / "destinations" / "geoblog.yaml").unlink()
        ws.responses.write_text("[]")


def test_box_offers_the_revise_that_adds_what_the_destination_needs(page, box_proc, box_ws):
    """0.5.4: a destination refusing the draft for missing sections shows them, and a button that starts one revise;
    once it has run the destination is Ready."""
    _destination(box_ws, "geoblog", label="Geo blog", requires=["section:key-points"],
                 settings={"path": "out/geo-{slug}.md"})
    try:
        box = open_box(page, box_proc)
        geo = opt(box, "Geo blog")
        assert "Geo blog needs what this draft lacks" in geo.inner_text() and "Key points" in geo.inner_text()
        assert opt(box, "Page").locator(".pubfix").count() == 0
        box_ws.responses.write_text(json.dumps([f"<text>{FIXED}</text>"]))
        geo.locator(".pubfix").click()
        page.wait_for_selector(".pubconfirm:has-text('Revising the draft to add what Geo blog needs')")
        page.wait_for_function("() => { const o = [...document.querySelectorAll('.pubpanel .pubopt')]"
                               ".find((x) => x.textContent.includes('Geo blog')); return o && o.textContent.includes('Ready'); }",
                               timeout=60000)
        assert opt(box, "Geo blog").locator(".pubfix").count() == 0
    finally:
        (box_ws.root / "org" / "destinations" / "geoblog.yaml").unlink()
        box_ws.responses.write_text("[]")


# ---------- an open slot: Remove the slot (0.6) ----------

LEAD = "Here is what that looks like in practice: [story needed: a real time a team forgot why it made a decision]."
SLOTTED = (f"# A title\n\n## Intro\n\nTeams forget why. {LEAD} So write it down.\n\n[TODO]\n\n"
           "## FAQ\n\nA question.\n")


def _slotted_doc(f, doc):
    _cli(f, "new", doc, "--template", "post", "--input", "title=Slotted", "--input", "audience=engineers")
    jc.add_step(f, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text>{SLOTTED}</text>"]))
    _cli(f, "run", doc, "s001", "--no-review", "--no-steps")
    f.responses.write_text("[]")


def test_open_slot_refuses_and_remove_the_slot_makes_it_ready(ws):
    """A draft that honestly leaves a [story needed: ...] slot is refused; Remove the slot takes the sentence (lead-in
    and all) out as an edit step with no model call, a paragraph that was only a slot goes whole, and the box is Ready."""
    doc = "pubslot"                      # its own document and server: no order dependence
    _slotted_doc(ws, doc)
    with running(ws.root) as app:
        info = rows(app, doc)
        page = dest(info, "page")
        assert page["checks"][0]["ok"] is False and "2 open slots" in page["checks"][0]["text"]
        assert "Remove the slot" in page["checks"][0]["text"]
        slots = page["slots"]
        assert [s["kind"] for s in slots] == ["note", "note"]
        first, only = slots
        assert first["removes"] == [LEAD] and only["removes"] == ["[TODO]"]
        r = post(app, f"/api/docs/{doc}/publish", {"target": "page"})
        assert r.status == 409 and "open slot" in r.json()["error"]
        # the MCP's request_publish (and the CLI) go through the same check and say the same
        code, out, _ = jc.run_json(["publish", doc, "--to", "page", "--dry-run", "--json"], ws.env, ws.root)
        assert "2 open slots" in out and "Remove the slot" in out

        assert post(app, f"/api/docs/{doc}/slot.remove", {"target": first["id"], "step": "s000"}).status == 409
        r = post(app, f"/api/docs/{doc}/slot.remove", {"target": first["id"], "step": info["step"]})
        assert r.status == 200, r.text
        assert r.json()["taken"] == [LEAD] and r.json()["removed"] == first["id"]
        assert post(app, f"/api/docs/{doc}/slot.remove", {"target": first["id"]}).status == 400   # no slot left
        mid = dest(rows(app, doc), "page")
        assert "1 open slot " in mid["checks"][0]["text"] and [s["id"] for s in mid["slots"]] == [only["id"]]
        assert post(app, f"/api/docs/{doc}/slot.remove", {"target": only["id"]}).status == 200

        after = rows(app, doc)
        assert dest(after, "page")["checks"] == [{"ok": True, "text": "Ready"}] and "slots" not in dest(after, "page")
        text = after["markdown"]
        assert "Teams forget why. So write it down." in text
        assert "[" not in text and "in practice" not in text
        steps = sorted(p.name for p in (ws.docs / doc / "recipe" / "steps").glob("*.md"))
        assert sum("remove-slot" in n for n in steps) == 2 and not any("revise" in n for n in steps)


def test_box_offers_remove_the_slot(page, box_proc, box_ws):
    """0.6: a refused open slot shows Remove the slot (no model call) with the sentence it takes out; one press records
    the hand edit and the destination is Ready."""
    _slotted_doc(box_ws, "slotbox")
    box = open_box(page, box_proc, "slotbox")
    pg = opt(box, "Page")
    assert "open slots waiting on a person" in pg.inner_text()
    btns = pg.locator(".pubrmslot")
    assert btns.count() == 2 and "(no model call)" in btns.first.inner_text()
    assert "Takes out: " + LEAD in pg.inner_text()
    btns.first.click()
    page.wait_for_selector(".pubconfirm:has-text('as a hand edit')")
    page.wait_for_function("() => { const o = [...document.querySelectorAll('.pubpanel .pubopt')]"
                           ".find((x) => x.textContent.includes('Page')); return o && o.querySelectorAll('.pubrmslot').length === 1; }",
                           timeout=30000)
    opt(box, "Page").locator(".pubrmslot").click()
    page.wait_for_function("() => { const o = [...document.querySelectorAll('.pubpanel .pubopt')]"
                           ".find((x) => x.textContent.includes('Page')); return o && o.textContent.includes('Ready'); }",
                           timeout=30000)
    assert opt(box, "Page").locator(".pubrmslot").count() == 0


def test_plain_reads_a_missing_setting():
    from dockitchen.app.api.publish import plain
    out = plain("error: publish s261221192605-pat: page_draft needs setting: topic", "Acme answer")
    assert out == "Acme answer needs a topic setting: add \"topic: ...\" in Notes and publish again."


def test_box_shows_a_failed_publish_and_why(page, box_proc):
    box = open_box(page, box_proc)
    opt(box, "Broken").locator("input").check()
    box.locator(".pubgo").click()
    box.locator('[data-f="yes"]').click()
    row = box.locator(".publist .pubrow.fail").first
    row.wait_for(timeout=60000)
    text = row.inner_text()
    assert text.startswith("Did not publish") and "to Broken: " in text and "DOCKITCHEN_TRUST" not in text
