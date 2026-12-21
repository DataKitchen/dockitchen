"""0.5.3 Task 12: the first page and the Next card, on a laptop-mode server (`laptop: true`) running the starter kit.

The first page (`/new?first=1`, where `/` goes on a laptop with no documents) is one prompt box, the short post's cost
line and Write it. `/api/workspace` says `laptop`, `published_any` and `documents`. The Next card shows on a laptop
once any document has a live publish, until its x is pressed (remembered in this browser)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

from dockitchen import starter
from dockitchen.app.api.templates import slug
from dockitchen.server import laptop
from dockitchen.server.signin import LAUNCH_PATH
from server.harness import free_port

from .browser import AppProc, _stop_orphan_postgres
from .http import get, post, request, set_cookies

COST = re.compile(r"^About \d+ model calls, roughly \$\d+\.\d\d$")
NEXT_LINKS = {"Invite a reviewer": "docs/how-to/set-it-up-for-a-team.md",
              "Connect a GitHub or GitLab repo": "docs/how-to/connect-a-repo.md",
              "Publish to your real site": "docs/how-to/write-a-destination.md"}


def _git(ws: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)


def laptop_server(docs: tuple[str, ...] = (), published: tuple[str, ...] = (), models: dict | None = None) -> AppProc:
    """A `dockitchen serve` in laptop mode (fake backend) on a fresh starter-kit workspace with `docs` made from
    short-post, `published` of them carrying a live publish record. Signed in through the launch link, so `get`/`post`
    work on the result."""
    base = Path(tempfile.mkdtemp(prefix="dklap-"))
    ws = base / "ws"
    starter.copy_into(ws)
    _git(ws, "init", "-q", "-b", "main")
    _git(ws, "-c", "user.name=Pat", "-c", "user.email=pat@example.com", "add", "-A")
    _git(ws, "-c", "user.name=Pat", "-c", "user.email=pat@example.com", "commit", "-q", "-m", "Starter kit")
    (base / "responses.json").write_text("[]")
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "DOCKITCHEN_WORKSPACE": str(ws), "DOCKITCHEN_PORTS_DIR": str(base / "ports"),
           "WRITER_FAKE_RESPONSES": str(base / "responses.json"), "GIT_AUTHOR_NAME": "Pat", "GIT_COMMITTER_NAME": "Pat",
           "GIT_AUTHOR_EMAIL": "pat@example.com", "GIT_COMMITTER_EMAIL": "pat@example.com"}
    for d in docs:
        r = subprocess.run([sys.executable, "-m", "dockitchen", "new", d, "--template", "short-post", "--input",
                            f"topic=About {d}"], cwd=ws, env=env, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr
    for d in published:
        (ws / "docs" / d / "published.json").write_text(json.dumps(
            {"local-site:posts@s1": {"at": "2026-12-20T10:00:00+00:00", "url": f"/site/posts/{d}/"}}))
    port = free_port()
    state = base / "state"
    cfg = base / "serve.yaml"
    cfg.write_text(yaml.safe_dump({"instance": "laptop", "port": port, "single_user": True, "laptop": True,
                                   "state_dir": str(state), "workspace": str(ws),
                                   "models": models or {"backend": "fake"}}))
    p = subprocess.Popen([sys.executable, "-m", "dockitchen", "serve", "--config", str(cfg)], cwd=ws, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    lines: list[str] = []
    while True:
        line = p.stdout.readline()
        if not line:
            err = p.stderr.read()
            p.wait()
            _stop_orphan_postgres(state / "pgdata")
            raise AssertionError(f"dockitchen serve exited {p.returncode} before it was ready:\n{''.join(lines)}{err}")
        lines.append(line)
        if line.startswith("ready "):
            break
    out = AppProc(p, f"http://127.0.0.1:{port}", port, base=base, lines=lines)
    out.drain()
    out.ws = ws
    r = request(port, "GET", f"{LAUNCH_PATH}?t={laptop.mint_launch_token(state)}")
    assert r.status == 303, r.text
    got = set_cookies(r)
    out.cookies = "; ".join(f"{k}={v}" for k, v in got.items())
    out.csrf = next(v for k, v in got.items() if k.endswith("_csrf"))
    return out


def open_laptop(page, srv: AppProc, path: str | None = None):
    """Sign the browser in with a fresh launch link (it lands on `/`), then open `path` when given."""
    page.dk_allowed.add(srv.origin)
    page.goto(f"{srv.url}{LAUNCH_PATH}?t={laptop.mint_launch_token(srv.base / 'state')}")
    page.wait_for_selector("html[data-dk-ready]")
    if path is not None:
        page.goto(srv.url + path)
        page.wait_for_selector("html[data-dk-ready]")
    return page


@pytest.fixture(scope="module")
def laptop_url(_chromium):
    """One laptop server with no documents, for the tests that only read."""
    srv = laptop_server()
    yield srv
    srv.stop()


def first_page(page):
    page.wait_for_selector("#main[data-new-drawn]")
    return page


# ---------- the API ----------

def test_workspace_says_laptop_and_counts(laptop_url):
    w = get(laptop_url, "/api/workspace").json()
    assert (w["laptop"], w["published_any"], w["documents"]) == (True, False, 0)


def test_short_post_has_a_dollar_estimate(laptop_url):
    r = get(laptop_url, "/api/templates").json()
    t = next(x for x in r["templates"] if x["name"] == "short-post")
    assert r["subscription"] is False and t["estimate_usd"] > 0 and t["calls"] > t["calls_draft"]


def test_title_names_the_document_and_the_topic_keeps_the_whole_prompt():
    srv = laptop_server()
    try:
        prompt = "Why small teams should write things down. It saves the same question twice."
        r = post(srv, "/api/templates/short-post/start", {"title": "Why small teams should write things down",
                                                          "notes": "", "inputs": {"topic": prompt, "notes": ""},
                                                          "draft": False, "reviews": True})
        assert r.status == 200, r.text
        assert r.json()["doc"] == "why-small-teams-should-write-things-down"
        inputs = yaml.safe_load((srv.ws / "docs" / r.json()["doc"] / "recipe" / "inputs.yaml").read_text())
        assert inputs["topic"] == prompt and inputs["notes"] == ""
        assert get(srv, "/api/workspace").json()["documents"] == 1
    finally:
        srv.stop()


# ---------- the first page ----------

def test_first_page_cost_line_and_write_it(page, laptop_url):
    open_laptop(page, laptop_url, "/new?first=1")
    first_page(page)
    assert page.locator("h1").inner_text() == "What do you want to write about?"
    box = page.locator("textarea#nd-first-box")
    assert box.get_attribute("rows") == "6" and page.locator("textarea").count() == 1
    assert COST.match(page.locator("#nd-first-cost").inner_text())
    go = page.get_by_role("button", name="Write it")
    assert go.is_disabled()
    box.fill("   ")
    assert go.is_disabled()
    box.fill("Why small teams should write things down.")
    assert go.is_enabled()
    box.fill("")
    assert go.is_disabled()
    assert not page.evaluate("document.body.classList.contains('ndmode')")


def test_home_goes_to_first_page_with_no_documents(page, laptop_url):
    open_laptop(page, laptop_url)       # the launch link lands on `/`
    first_page(page)
    assert page.url == laptop_url.url + "/new?first=1"
    assert page.locator("h1").inner_text() == "What do you want to write about?"
    page.goto(laptop_url.url + "/documents")            # the Documents page itself stays reachable
    page.wait_for_selector("html[data-dk-ready=documents]")
    assert page.url.endswith("/documents")


@pytest.mark.parametrize("width", [390, 1440])
def test_first_page_390_and_1440(page, laptop_url, width, tmp_path):
    page.set_viewport_size({"width": width, "height": 800})
    open_laptop(page, laptop_url, "/new?first=1")
    first_page(page)
    page.locator("#nd-first-box").fill("Why small teams should write things down.")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    box = page.locator("#nd-first-box").bounding_box()
    go = page.get_by_role("button", name="Write it").bounding_box()
    assert go["height"] >= 24 and go["width"] >= 24
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    shots = os.environ.get("DK_SHOTS")
    page.screenshot(path=str(Path(shots or tmp_path) / f"first-page-{width}.png"), full_page=True)


def test_write_it_starts_short_post_with_title_from_first_sentence(page):
    srv = laptop_server()
    try:
        open_laptop(page, srv, "/new?first=1")
        first_page(page)
        prompt = ("Why every small team should keep a decision log that anyone can read and search later on. "
                  "We tried it for a year.")
        page.locator("#nd-first-box").fill(prompt)
        with page.expect_request(lambda r: r.url.endswith("/api/templates/short-post/start") and r.method == "POST") as req:
            page.get_by_role("button", name="Write it").click()
        body = json.loads(req.value.post_data)
        assert body == {"title": "Why every small team should keep a decision log that anyone",
                        "notes": "", "inputs": {"topic": prompt, "notes": ""}, "draft": True, "reviews": True}
        assert len(body["title"]) <= 60
        page.wait_for_url(srv.url + "/docs/" + slug(body["title"]))
        page.wait_for_selector("html[data-dk-ready=doc]")
    finally:
        srv.stop()


def test_first_title_rules(page, laptop_url):
    open_laptop(page, laptop_url, "/new?first=1")
    first_page(page)
    cases = {"Short one. And more.": "Short one", "Is it worth it? Maybe.": "Is it worth it?",
             "  many   spaces\nhere  ": "many spaces here", "x" * 70: "x" * 60,
             "A sentence with no stop at all that runs on past sixty characters for sure": (
                 "A sentence with no stop at all that runs on past sixty")}
    for text, want in cases.items():
        assert page.evaluate("t => DK.newdoc.firstTitle(t)", text) == want


# ---------- the Next card ----------

def _next(page):
    return page.locator("section.dk-next")


def test_next_card_after_first_publish_and_dismiss(page):
    srv = laptop_server(docs=("one", "two"), published=("two",))
    try:
        assert get(srv, "/api/workspace").json()["published_any"] is True
        open_laptop(page, srv)                          # documents exist: `/` stays on Documents
        page.wait_for_selector("html[data-dk-ready=documents]")
        card = _next(page)
        card.wait_for()
        assert card.locator("h2").inner_text() == "Next steps"
        links = {a.inner_text(): a.get_attribute("href") for a in card.locator("a").all()}
        assert set(links) == set(NEXT_LINKS)
        for label, path in NEXT_LINKS.items():
            assert re.fullmatch(r"https://github\.com/DataKitchen/dockitchen/blob/(main|v[\w.]+)/" + re.escape(path),
                                links[label])
        assert all(a.get_attribute("target") == "_blank" and "noopener" in a.get_attribute("rel")
                   for a in card.locator("a").all())
        page.goto(srv.url + "/docs/two")                # the canvas shows it too
        page.wait_for_selector("html[data-dk-ready=doc]")
        _next(page).wait_for()
        page.get_by_role("button", name="Dismiss next steps").click()
        assert _next(page).count() == 0
        assert page.evaluate("localStorage.getItem('dk-next-dismissed')") == "1"
        page.goto(srv.url + "/documents")
        page.wait_for_selector("html[data-dk-ready=documents]")
        page.wait_for_selector("tbody tr")
        page.wait_for_timeout(300)
        assert _next(page).count() == 0
    finally:
        srv.stop()


def test_no_next_card_before_a_publish(page):
    srv = laptop_server(docs=("one",))
    try:
        open_laptop(page, srv)
        page.wait_for_selector("html[data-dk-ready=documents]")
        page.wait_for_selector("tbody tr")
        page.wait_for_timeout(300)
        assert _next(page).count() == 0
        assert page.url == srv.url + "/"                # one document: `/` is the Documents page, as before
    finally:
        srv.stop()
