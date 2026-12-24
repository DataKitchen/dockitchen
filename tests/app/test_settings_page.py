"""Settings and Instructions (Step 2.5, Task 6): the API (lists, models, Pull and Push, no secret, the workspace's
instructions as text), the Settings page in a browser (save line, buttons, no-remote state, hostile text) and
screenshot pairs with the mockup. The Instructions page's browser tests are in test_instructions_page.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import types

import pytest
import yaml

import json_cases as jc
from dockitchen import workspace
from dockitchen.app import bridge
from dockitchen.workspace import FILE

from .browser import app_server, open_app
from .compare import box, mockup_page, set_viewport, shot_pair, styles
from .http import get, post, running

CANARY = "sk-canary-0123456789-never-shown"
HOSTILE = "<img src=x onerror=\"window.__pwned=1\"><script>window.__pwned=2</script>"


def git(root, *args, env=None):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True,
                          env={**os.environ, **(env or {})}).stdout.strip()


def make_ws(tmp_path, remote: bool = True) -> jc.Fixture:
    base = tmp_path / "base"
    base.mkdir()
    fx = jc.build(base)
    if remote:
        origin = tmp_path / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        git(fx.root, "remote", "add", "origin", str(origin), env=fx.env)
        git(fx.root, "push", "-q", "-u", "origin", "main", env=fx.env)
    return fx


def commit_file(root, name, env):
    (root / name).write_text(name + "\n")
    git(root, "add", name, env=env)
    git(root, "commit", "-qm", f"add {name}", env=env)


@pytest.fixture
def f(tmp_path, monkeypatch) -> jc.Fixture:
    """The json-cases workspace with an origin it tracks; this process runs as it (reads) and so do its children."""
    fx = make_ws(tmp_path)
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    workspace._load.cache_clear()
    bridge.set_root(fx.root)
    return fx


@pytest.fixture
def api(f):
    with running(f.root) as app:
        yield app


def own_server(fx):
    """A browser test's own app on its own workspace (the shared one is read-only for every other test)."""
    p = app_server(fx.root, fx.env)
    return p


@pytest.fixture
def own(_chromium, tmp_path):                                
    fx = make_ws(tmp_path)
    p = own_server(fx)
    yield fx, p
    p.stop()


# ---------- the API ----------

def test_settings_api_shape(api, f):
    r = get(api, "/api/settings")
    assert r.status == 200, r.text
    s = r.json()
    assert set(s) == {"reviewers", "voices", "image_styles", "git", "models", "access"}
    assert [x["label"] for x in s["reviewers"]] == ["editor"] and s["reviewers"][0]["who"] == "an editor"
    assert s["reviewers"][0]["used_by"] == "Post"
    assert [(v["label"], v["size"]) for v in s["voices"]] == [("house", 2)]
    assert s["image_styles"] == []
    assert (s["git"]["remote"], s["git"]["branch"], s["git"]["state"]) == ("origin", "main", "clean")
    assert s["models"]["writer"] == "claude-sonnet-5-5" and s["models"]["judge"] == "claude-opus-5-5"
    assert {"claude-sonnet-5-5", "claude-opus-5-5"} <= set(s["models"]["choices"])
    assert all(isinstance(x, str) for x in s["access"]) and any(x.startswith("fake ") for x in s["access"])


def test_settings_api_never_holds_a_secret(api, f, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", CANARY)
    monkeypatch.setenv("OPENAI_API_KEY", CANARY)
    kr = types.ModuleType("keyring")
    kr.get_password = lambda service, name: CANARY
    kr.set_password = lambda *a: None
    monkeypatch.setitem(sys.modules, "keyring", kr)
    (f.root / "ws-instructions.html").write_text("<p>Rules</p>")
    texts = [get(api, p).text for p in ("/api/settings", "/api/instructions", "/api/workspace")]
    texts.append(post(api, "/api/settings/models", {"writer": "claude-haiku-5-5"}).text)
    texts.append(post(api, "/api/settings/git/pull", {}).text)
    assert all(t for t in texts) and not any(CANARY in t for t in texts)
    assert CANARY not in (f.root / FILE).read_text()


def test_settings_models_post(api, f):
    """On a server the models are the server's setting (Task 23): kept in its state folder for every job, never in the
    workspace file."""
    from dockitchen.server import settings_models
    before = (f.root / FILE).read_text()
    r = post(api, "/api/settings/models", {"writer": "claude-haiku-5-5", "judge": "claude-sonnet-5-5"})
    assert r.status == 200 and r.json()["models"]["writer"] == "claude-haiku-5-5", r.text
    assert settings_models.effective(api.app.state.web.cfg).roles == {"writer": "claude-haiku-5-5",
                                                                      "meta-review": "claude-sonnet-5-5"}
    assert (f.root / FILE).read_text() == before
    again = get(api, "/api/settings").json()["models"]
    assert (again["writer"], again["judge"]) == ("claude-haiku-5-5", "claude-sonnet-5-5")
    for body in ({}, {"writer": "a b"}, {"writer": "x\ny"}, {"writer": 3}, {"nobody": "m"}, {"judge": "-"}):
        r = post(api, "/api/settings/models", body)
        assert r.status == 400 and r.json()["error"], body
    assert (f.root / FILE).read_text() == before


def test_settings_item_edit_saves_and_commits(api, f):
    s = get(api, "/api/settings").json()
    assert s["reviewers"][0]["name"] == "editor" and s["voices"][0]["name"] == "writers/house"
    r = post(api, "/api/settings/item", {"kind": "reviewer", "name": "editor"})
    assert r.status == 200, r.text
    it = r.json()
    assert it["text"].strip() and len(it["sha"]) >= 6 and it["path"].endswith("reviewers/editor.md")
    assert not it["path"].startswith("/")
    new = it["text"].rstrip() + "\nAlso check every number.\n"
    r = post(api, "/api/settings/item/save", {"kind": "reviewer", "name": "editor", "text": new, "base_sha": it["sha"]})
    assert r.status == 200, r.text
    out = r.json()
    assert "Also check every number." in out["text"] and out["sha"] != it["sha"] and out["commit"]
    assert "Reviewer: editor" in git(f.root, "log", "-1", "--format=%s")
    # the page's old text is refused: someone saved since it was read
    r = post(api, "/api/settings/item/save", {"kind": "reviewer", "name": "editor", "text": new + "x\n", "base_sha": it["sha"]})
    assert r.status == 400 and "changed since" in r.json()["error"]
    # a voice
    v = post(api, "/api/settings/item", {"kind": "voice", "name": "writers/house"}).json()
    r = post(api, "/api/settings/item/save", {"kind": "voice", "name": "writers/house",
                                              "text": v["text"].rstrip() + "\nShort words.\n", "base_sha": v["sha"]})
    assert r.status == 200 and "Short words." in r.json()["text"], r.text


def test_settings_item_refusals(api, f):
    for body in ({"kind": "persona", "name": "editor"}, {"kind": "reviewer", "name": "../x"}, {"kind": "reviewer"}):
        r = post(api, "/api/settings/item", body)
        assert r.status == 400, body
    assert post(api, "/api/settings/item", {"kind": "reviewer", "name": "nobody"}).status == 404
    it = post(api, "/api/settings/item", {"kind": "reviewer", "name": "editor"}).json()
    for body in ({"text": "", "base_sha": it["sha"]}, {"text": "x"}, {"text": "x", "base_sha": "zz"}):
        r = post(api, "/api/settings/item/save", {"kind": "reviewer", "name": "editor", **body})
        assert r.status == 400, body
    r = post(api, "/api/settings/item/save", {"kind": "reviewer", "name": "editor", "text": it["text"], "base_sha": it["sha"]})
    assert r.status == 400 and "nothing changed" in r.json()["error"]


def test_settings_edit_in_place(page, own):
    fx, p = own
    open_app(page, p, "/settings")
    page.click("button[aria-label='Edit reviewer editor']")
    ta = page.wait_for_selector("textarea.edtext")
    ta.fill(ta.input_value().rstrip() + "\nBe brief.\n")
    page.click(".editor .btn.pri")
    page.wait_for_function("() => /Saved/.test(document.querySelector('.editor .savebar .sub').textContent)")
    assert "Be brief." in (fx.root / git(fx.root, "ls-files", "*reviewers/editor.md").splitlines()[0]).read_text()
    assert page.evaluate("() => document.querySelector('textarea.edtext').scrollTop") == 0
    page.fill("textarea.edtext", "typed")
    assert page.text_content(".editor .btn:not(.pri)") == "Discard changes"
    page.click(".editor .btn:not(.pri)")
    assert page.query_selector("textarea.edtext") is None
    assert "Be brief." in (fx.root / git(fx.root, "ls-files", "*reviewers/editor.md").splitlines()[0]).read_text()


def test_settings_models_post_ignores_the_workspace_file(api, f):
    """A hand-written flow mapping in the workspace file does not matter: the server's models are not kept there."""
    (f.root / FILE).write_text("defaults: {models: {writer: a}}\n")
    r = post(api, "/api/settings/models", {"writer": "claude-haiku-5-5"})
    assert r.status == 200 and (f.root / FILE).read_text() == "defaults: {models: {writer: a}}\n"


def test_settings_git_pull_push_api(api, f, tmp_path):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True, capture_output=True)
    commit_file(other, "theirs.txt", f.env)
    git(other, "push", "-q", env=f.env)
    r = post(api, "/api/settings/git/pull", {})
    assert r.status == 200 and r.json()["pulled"] == 1 and (f.root / "theirs.txt").is_file()
    assert post(api, "/api/settings/git/push", {}).json()["pushed"] == 0
    commit_file(f.root, "mine.txt", f.env)
    assert get(api, "/api/settings").json()["git"]["state"] == "1 to push"
    assert post(api, "/api/settings/git/push", {}).json()["pushed"] == 1
    assert get(api, "/api/settings/nothing").status == 404
    assert get(api, "/api/settings/git/pull").status in (404, 405)


def test_settings_reads_write_nothing(api, f):
    def snap():
        return {str(p): p.stat().st_mtime_ns for p in f.root.rglob("*")
                if ".dockitchen" not in p.parts and ".git" not in p.parts and p.is_file()}
    before, status = snap(), git(f.root, "status", "--porcelain")
    for path in ("/api/settings", "/api/instructions"):
        assert get(api, path).status == 200
    assert snap() == before and git(f.root, "status", "--porcelain") == status


def test_settings_no_remote_and_no_repo_api(tmp_path, monkeypatch):
    fx = make_ws(tmp_path, remote=False)
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    workspace._load.cache_clear()
    bridge.set_root(fx.root)
    with running(fx.root) as app:
        g = get(app, "/api/settings").json()["git"]
        assert g["remote"] is None and g["branch"] == "main" and g["last_pull"] is None
        r = post(app, "/api/settings/git/pull", {})
        assert r.status == 400 and "no remote" in r.json()["error"]
        assert post(app, "/api/settings/git/push", {}).status == 400
    subprocess.run(["rm", "-rf", str(fx.root / ".git")], check=True)
    with running(fx.root) as app:
        g = get(app, "/api/settings").json()["git"]
        assert (g["remote"], g["branch"], g["state"]) == (None, None, "not a git repo")


def test_instructions_api_text_blocks(api, f):
    assert get(api, "/api/instructions").json() == {"workspace": None}
    (f.root / "ws.html").write_text(f"<!--tab: House rules-->\n<h2>Rules</h2><p>Be <b>brief</b>. {HOSTILE}</p>"
                                    "<ul><li>One</li><li>Two</li></ul><style>p{x:y}</style>")
    data = yaml.safe_load((f.root / FILE).read_text())
    data["instructions"] = "ws.html"
    (f.root / FILE).write_text(yaml.safe_dump(data))
    blocks = get(api, "/api/instructions").json()["workspace"]
    assert [b["kind"] for b in blocks] == ["h", "p", "li", "li"]
    assert blocks[0]["text"] == "Rules" and blocks[1]["text"] == "Be brief."
    assert "<" not in json.dumps(blocks) and "pwned" not in json.dumps(blocks)


# ---------- the pages in a browser ----------

def visible_text(page, sel: str) -> str:
    return page.locator(sel).first.inner_text()


def test_settings_save_then_saved_line(page, own):
    fx, proc = own
    open_app(page, proc, "/settings")
    assert visible_text(page, "#set-msg") == "No changes" and page.locator("#set-save").is_disabled()
    assert page.locator("#set-writer").input_value() == "claude-sonnet-5-5"
    page.select_option("#set-judge", "claude-sonnet-5-5")
    assert visible_text(page, "#set-msg") == "Unsaved changes" and page.locator("#set-save").is_enabled()
    page.select_option("#set-judge", "claude-opus-5-5")
    assert visible_text(page, "#set-msg") == "No changes"           # back to the saved value: nothing to save
    page.select_option("#set-writer", "claude-haiku-5-5")
    page.click("#set-save")
    page.wait_for_function("() => /^Saved for every job on this server at \\d\\d:\\d\\d$/.test(document.querySelector('#set-msg').textContent)")
    assert page.locator("#set-save").is_disabled()
    assert "models" not in (yaml.safe_load((fx.root / FILE).read_text()).get("defaults") or {})     # the server's, not the workspace's
    page.reload()
    page.wait_for_selector("#set-writer")
    assert page.locator("#set-writer").input_value() == "claude-haiku-5-5"
    assert visible_text(page, "#set-msg") == "No changes"
    labels = page.locator("#set-writer option").all_inner_texts()
    assert "Claude Sonnet 5.5" in labels and "Claude Opus 5.5" in labels
    # a voice's note with no end stop still reads as its own sentence before the size (Task 16)
    assert "house voice. 2 words of house rules." in page.locator(".panel", has_text="Voices").inner_text()


def test_models_save_under_auto_sync_makes_no_workspace_commit(page, _chromium, tmp_path):
    fx = make_ws(tmp_path)
    data = yaml.safe_load((fx.root / FILE).read_text())
    data["git"] = {"sync": "auto"}
    (fx.root / FILE).write_text(yaml.safe_dump(data))
    git(fx.root, "commit", "-qam", "auto", env=fx.env)
    git(fx.root, "push", "-q", env=fx.env)
    proc = own_server(fx)
    try:
        open_app(page, proc, "/settings")
        assert visible_text(page, "#git-where") == "origin · main · clean"
        page.select_option("#set-writer", "claude-haiku-5-5")
        page.click("#set-save")
        page.wait_for_function("() => /^Saved /.test(document.querySelector('#set-msg').textContent)")
        page.wait_for_function("() => document.querySelector('#git-where').textContent === 'origin · main · clean'")
        assert git(fx.root, "log", "-1", "--format=%s", env=fx.env) == "auto"       # a server setting, not a commit
        assert git(fx.root, "status", "--porcelain", env=fx.env) == ""
    finally:
        proc.stop()


def test_settings_save_error_is_shown(page, own):
    fx, proc = own
    open_app(page, proc, "/settings")
    page.route("**/api/settings/models", lambda route: route.fulfill(
        status=400, content_type="application/json", body='{"error": "claude-bogus-9 has no price"}'))
    page.select_option("#set-writer", "claude-haiku-5-5")
    page.click("#set-save")
    page.wait_for_selector(".savebar ~ .err:visible, .err[role=alert]:visible")
    assert "claude-bogus-9 has no price" in page.locator(".err[role=alert]:visible").first.inner_text()
    assert visible_text(page, "#set-msg") == "Unsaved changes" and page.locator("#set-save").is_enabled()


def test_pull_push_buttons(page, own, tmp_path):
    fx, proc = own
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True, capture_output=True)
    open_app(page, proc, "/settings")
    assert visible_text(page, "#git-where") == "origin · main · clean"
    assert visible_text(page, "#git-msg") == "Not pulled yet"
    page.click("#git-pull")
    page.wait_for_function("() => /^Up to date with origin\\/main at \\d\\d:\\d\\d$/.test(document.querySelector('#git-msg').textContent)")
    page.click("#git-push")
    page.wait_for_function("() => document.querySelector('#git-msg').textContent === 'Nothing to push. Commits are made when a step finishes.'")
    commit_file(other, "theirs.txt", fx.env)
    git(other, "push", "-q", env=fx.env)
    page.click("#git-pull")
    page.wait_for_function("() => /^Pulled 1 commit at \\d\\d:\\d\\d$/.test(document.querySelector('#git-msg').textContent)")
    assert (fx.root / "theirs.txt").is_file()
    commit_file(fx.root, "mine.txt", fx.env)
    page.click("#git-push")
    page.wait_for_function("() => /^Pushed 1 commit at \\d\\d:\\d\\d$/.test(document.querySelector('#git-msg').textContent)")
    assert git(tmp_path / "origin.git", "log", "--format=%s", "-1", "main") == "add mine.txt"
    page.wait_for_function("() => document.querySelector('#git-where').textContent === 'origin · main · clean'")
    # diverged on other files (0.5.2): the pull rebases the local commit onto the remote
    git(other, "pull", "-q", env=fx.env)
    commit_file(other, "theirs2.txt", fx.env)
    git(other, "push", "-q", env=fx.env)
    commit_file(fx.root, "mine2.txt", fx.env)
    page.click("#git-pull")
    page.wait_for_function("() => /^Pulled 1 commit at \\d\\d:\\d\\d$/.test(document.querySelector('#git-msg').textContent)")
    assert (fx.root / "theirs2.txt").is_file() and git(fx.root, "log", "--merges", "--oneline") == ""
    # a pull that cannot be rebased (both sides changed one file) says why and keeps the buttons usable
    git(fx.root, "push", "-q", env=fx.env)
    git(other, "pull", "-q", env=fx.env)
    (other / "same.txt").write_text("theirs\n"); git(other, "add", "same.txt", env=fx.env)
    git(other, "commit", "-qm", "theirs same", env=fx.env); git(other, "push", "-q", env=fx.env)
    (fx.root / "same.txt").write_text("mine\n"); git(fx.root, "add", "same.txt", env=fx.env)
    git(fx.root, "commit", "-qm", "mine same", env=fx.env)
    page.click("#git-pull")
    page.wait_for_selector(".err[role=alert]:visible")
    said = page.locator(".err[role=alert]:visible").first.inner_text()
    assert "diverged" in said and "conflicts in same.txt" in said and "undone" in said, said
    assert visible_text(page, "#git-msg") == "Pull failed" and page.locator("#git-pull").is_enabled()
    assert (fx.root / "same.txt").read_text() == "mine\n"


def test_no_remote_state(page, _chromium, tmp_path):                
    fx = make_ws(tmp_path, remote=False)
    proc = own_server(fx)
    try:
        open_app(page, proc, "/settings")
        assert visible_text(page, "#git-where") == "No remote · main · clean"
        assert page.locator("#git-pull").is_disabled() and page.locator("#git-push").is_disabled()
        assert "no git remote" in visible_text(page, "#git-msg")
        assert page.locator(".sgrid .panel:not(.yv)").count() == 4   # the rest of the page still draws (Your voice aside)
    finally:
        proc.stop()
    subprocess.run(["rm", "-rf", str(fx.root / ".git")], check=True)
    proc = own_server(fx)
    try:
        open_app(page, proc, "/settings")
        assert visible_text(page, "#git-where") == "Not a git repo"
        assert page.locator("#git-pull").is_disabled()
    finally:
        proc.stop()


def test_settings_hostile_text_is_text(page, own):
    fx, proc = own
    (fx.root / "org" / "personas" / "reviewers" / "evil.md").write_text(HOSTILE + "\n")
    open_app(page, proc, "/settings")
    page.wait_for_selector("table")
    assert page.evaluate("() => window.__pwned === undefined && document.querySelectorAll('#main img, #main script').length === 0")
    assert HOSTILE in page.locator("table").inner_text()
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")


# ---------- like the mockup ----------

def like(page, mock, sel, props):
    a, m = styles(page, sel, props), styles(mock, sel, props)
    assert a == m, f"{sel}: {[(k, a[k], m[k]) for k in a if a[k] != m[k]]}"


@pytest.mark.parametrize("width", [1440, 760, 390])
def test_like_mockup_shots(page, proc, width):
    open_app(page, proc, "/settings")
    page.wait_for_selector("#set-save")
    mock = mockup_page(page, "settings", width)
    set_viewport(page, width)
    page.wait_for_timeout(100)
    page.wait_for_selector("#set-save")
    shot_pair("settings", page, mock, width)
    like(page, mock, ".ph h1", ["font-size", "font-weight", "line-height", "margin-top"])
    like(page, mock, ".ph p", ["color", "font-size"])
    like(page, mock, ".sgrid", ["display", "row-gap"])
    like(page, mock, ".sgrid .panel", ["border-top-width", "border-top-color", "border-top-left-radius", "background-color"])
    like(page, mock, ".sgrid .panel h2", ["font-size", "font-weight", "padding-top", "padding-left", "border-bottom-width"])
    like(page, mock, ".srow", ["display", "padding-top", "padding-left", "border-bottom-color"])
    like(page, mock, "#main .empty", ["text-align", "padding-top", "color"])
    like(page, mock, "#set-writer", ["height", "border-top-left-radius", "border-top-color", "font-size"])
    like(page, mock, ".savebar", ["display", "justify-content", "border-top-width", "padding-top"])
    like(page, mock, ".savebar .btn.pri", ["height", "border-top-left-radius", "background-color"])
    like(page, mock, ".srow .inline .btn.sm", ["height", "border-top-left-radius", "font-size"])
    assert abs(box(page, "#set-writer")[3] - 34) <= 0.5 and abs(box(page, "#git-pull")[3] - 28) <= 0.5
    # the panels stack in the same order, the full width of the page
    names = lambda p: p.evaluate("() => [...document.querySelectorAll('.sgrid .panel > h2')].map((h) => h.textContent)")  # noqa: E731
    # the signed-in owner's Your voice panel (0.6.2) comes first; the mockup predates it
    assert names(page) == ["Your voice"] + names(mock) and names(mock) == ["Reviewers", "Voices", "Image styles", "Connections"]
    a, m = box(page, ".sgrid .panel"), box(mock, ".sgrid .panel")
    assert abs(a[2] - m[2]) <= 2 and abs(a[0] - m[0]) <= 2
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    assert page.evaluate("() => !document.querySelector('.sgrid').matches(':empty')")
    mock.close()


def test_settings_your_voice(page, own):
    """0.6.2 G: a signed-in account's Your voice panel (first, above Reviewers) picks its favorite voice and saves it on
    change; "The template's voice" clears it. With no account (`account: false`) there is no panel."""
    fx, p = own
    posts, account = [], [False]

    def me_voice(route):
        if route.request.method == "POST":
            posts.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json", body=json.dumps(posts[-1]))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "voice": "writers/house", "account": account[0],
                "voices": [{"name": "writers/house", "label": "House"}, {"name": "writers/mine", "label": "Mine"}]}))
    page.route("**/api/me/voice", me_voice)
    open_app(page, p, "/settings")
    page.wait_for_selector("#set-save")
    page.wait_for_timeout(300)
    assert page.locator(".yv").count() == 0
    account[0] = True
    open_app(page, p, "/settings")
    page.wait_for_selector(".yv #yv-pick")
    names = page.evaluate("() => [...document.querySelectorAll('.sgrid .panel > h2')].map((h) => h.textContent)")
    assert names[0] == "Your voice"
    assert page.locator("#yv-pick").input_value() == "writers/house"
    page.select_option("#yv-pick", "writers/mine")
    page.wait_for_function("() => /Saved/.test(document.querySelector('.yv-msg').textContent)")
    page.select_option("#yv-pick", "")
    for _ in range(100):
        if len(posts) == 2:
            break
        page.wait_for_timeout(50)
    assert posts == [{"voice": "writers/mine"}, {"voice": None}]
