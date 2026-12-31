"""0.5.3 Task 9: the key screen (`/setup`) and the Settings "AI model" card, on a laptop-mode server in this process
with no model chosen yet. The provider checks are stubbed (nothing calls a provider): `check_key` accepts or refuses,
`claude_code_available` says whether Claude Code is installed.

Until a model is chosen every page route goes to /setup. A key card shows the provider's label, the one sentence on how
to make a key, its two links (new tab, no opener), a password box and Save; a refusal shows the server's reason in the
card; a good key clears the box and opens `/new?first=1`. The key is never kept in the browser's storage or the URL."""
from __future__ import annotations

import dataclasses
import os
import re
import shutil
from pathlib import Path

import pytest

from dockitchen import portable, providers
from dockitchen.server import laptop
from dockitchen.server.config import ModelSetting, ServerConfig
from dockitchen.server.signin import LAUNCH_PATH
from server.harness import free_port, start_uvicorn, stop_uvicorn

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX file modes and server")

KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY")
SECRET = "sk-ant-api03-SECRETSECRET"
SHOTS = Path(os.environ.get("DK_SHOTS_DIR", "")) if os.environ.get("DK_SHOTS_DIR") else None


@pytest.fixture(scope="module")
def lap(_chromium, app_ws, tmp_path_factory):
    """One laptop-mode server (no model yet) for this module; `laptop_url` puts it back to no model before each test."""
    from dockitchen import server as server_mod
    base = tmp_path_factory.mktemp("lap")
    mp = pytest.MonkeyPatch()
    try:
        mp.setenv("DOCKITCHEN_PORTS_DIR", str(base / "ports"))
        mp.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
        mp.setenv("WRITER_BACKEND", "fake")
        mp.setattr("getpass.getuser", lambda: "zoe")
        (base / "responses.json").write_text("[]")
        mp.setenv("WRITER_FAKE_RESPONSES", str(base / "responses.json"))
        root = base / "workspace"
        shutil.copytree(app_ws.root, root, symlinks=True)
        mp.setenv("DOCKITCHEN_WORKSPACE", str(root))
        port = free_port()
        cfg_file = base / "server.yaml"
        cfg_file.write_text(f"instance: laptop\nlaptop: true\nsingle_user: true\nport: {port}\n")
        cfg_file.chmod(0o600)
        cfg = ServerConfig(state_dir=base / ".state", workspace=root, instance="laptop", port=port, single_user=True,
                           laptop=True, public_url=f"http://127.0.0.1:{port}", models=ModelSetting(),
                           config_path=cfg_file)
        prepared = server_mod.prepare(cfg)
        try:
            server_mod._owner_and_admins(cfg)
            app = server_mod.create_app(cfg, executor=prepared.executor, keys=prepared.keys)
            srv = start_uvicorn(cfg, app)
        except BaseException:
            prepared.close()
            raise
        try:
            yield {"cfg": cfg, "app": app, "url": cfg.public_url}
        finally:
            try:
                stop_uvicorn(srv)
            finally:
                prepared.close()
    finally:
        mp.undo()


def _no_model(app, cfg) -> None:
    fresh = dataclasses.replace(app.state.cfg, models=ModelSetting())
    app.state.cfg = fresh
    app.state.executor.cfg = fresh
    app.state.web.cfg = fresh
    cfg.config_path.write_text(f"instance: laptop\nlaptop: true\nsingle_user: true\nport: {cfg.port}\n")
    (Path(cfg.state_dir) / laptop.SECRETS).unlink(missing_ok=True)


@pytest.fixture
def checks(monkeypatch):
    """What the stubbed checks saw; `checks.refuse = True` makes check_key refuse, `checks.code = True` shows Claude
    Code as installed."""
    class Checks:
        refuse = False
        code = False
        seen: list = []
    c = Checks()
    c.seen = []

    def check_key(provider, key, **_):
        c.seen.append((provider, key))
        if c.refuse:
            raise providers.KeyRefused(f"{providers.PROVIDERS[provider].label} did not accept this key: invalid x-api-key")

    monkeypatch.setattr(providers, "check_key", check_key)
    monkeypatch.setattr(providers, "claude_code_available", lambda: c.code)
    monkeypatch.setattr(providers, "check_claude_code", lambda **_: c.seen.append(("claude-code", None)))
    return c


@pytest.fixture
def laptop_url(page, lap, checks, monkeypatch):
    """The laptop server's URL with no model chosen, the browser signed in (by the launch link, as `dockitchen start`)."""
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(lap["cfg"].workspace))     # the autouse fixture clears it per test
    for name in KEY_NAMES:          # recorded, so whatever a save puts in os.environ is undone after the test
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    _no_model(lap["app"], lap["cfg"])
    page.dk_allowed.add(lap["url"])
    page.goto(f"{lap['url']}{LAUNCH_PATH}?t={laptop.mint_launch_token(Path(lap['cfg'].state_dir))}")
    page.wait_for_selector("html[data-dk-ready]")
    yield lap["url"]
    _no_model(lap["app"], lap["cfg"])


def setup_screen(page):
    page.wait_for_selector("#main [data-setup-drawn]")
    return page


def card(page, provider: str):
    return page.locator(f'#main .sk-card[data-provider="{provider}"]')


def no_key_in_browser(page) -> None:
    stored = page.evaluate("""() => { const all = [];
      for (const s of [localStorage, sessionStorage]) for (let i = 0; i < s.length; i++) all.push(s.key(i) + '=' + s.getItem(s.key(i)));
      return all.join('\\n'); }""")
    assert SECRET not in stored and "SECRET" not in page.url
    assert page.evaluate("(k) => document.documentElement.outerHTML.includes(k)", SECRET) is False
    assert page.evaluate("(k) => [...document.querySelectorAll('input')].some(i => i.value.includes(k))", SECRET) is False


# ---------- the redirect

def test_setup_redirects_every_page_until_set(page, laptop_url):
    for path in ("/documents", "/", "/settings", "/templates", "/new"):
        page.goto(laptop_url + path)
        page.wait_for_url(re.compile(r"/setup$"))
        setup_screen(page)
    assert page.locator("#main h1").inner_text() == "Connect an AI model"
    assert page.locator("#main .sk-intro").inner_text() == "DocKitchen writes with an AI model. Pick the one you have a key for."
    more = page.locator("#main .sk-more a").evaluate_all("as => as.map(a => [a.getAttribute('href'), a.target, a.rel])")
    docs = "https://datakitchen.github.io/dockitchen/"          # the demo and the docs, for someone with no key yet
    assert more == [[docs, "_blank", "noopener noreferrer"], [docs + "how-to/use-the-app/", "_blank", "noopener noreferrer"]]
    page.click('#navtabs a[data-tab="documents"]', force=True)        # in-app links come back too
    page.wait_for_url(re.compile(r"/setup$"))


def test_shell_says_laptop_only_on_a_laptop(page, laptop_url, proc):
    page.goto(laptop_url + "/setup")
    assert page.locator('meta[name="dk-laptop"]').count() == 1
    from .http import get
    assert 'name="dk-laptop"' not in get(proc, "/documents").text
    assert get(proc, "/setup").status == 404               # not a page on a server that is not a laptop's


# ---------- the cards

def test_provider_links_open_new_tabs(page, laptop_url):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    assert page.locator("#main .sk-card").evaluate_all("cs => cs.map(c => c.dataset.provider)") == ["anthropic", "openai", "gemini"]
    for pid, p in (("anthropic", providers.PROVIDERS["anthropic"]), ("openai", providers.PROVIDERS["openai"]),
                   ("gemini", providers.PROVIDERS["gemini"])):
        c = card(page, pid)
        assert c.locator("h2").inner_text() == p.label
        assert c.locator(".sk-how").inner_text() == providers.HOW
        links = c.locator("a").evaluate_all("as => as.map(a => [a.textContent, a.href, a.target, a.rel])")
        assert [(t, h) for t, h, _, _ in links] == [("Get a key", p.key_page), ("How to make a key", p.help_page)]
        for _, href, target, rel in links:
            assert href.startswith("https://") and target == "_blank"
            assert "noopener" in rel.split() and "noreferrer" in rel.split()
        box = c.locator("input")
        assert box.get_attribute("type") == "password" and box.get_attribute("autocomplete") == "off"
        assert box.get_attribute("spellcheck") == "false"
        assert c.locator("button[type=submit]").inner_text() == "Save"
        assert c.locator("label").evaluate("l => l.control !== null")      # the box has a label


def test_show_toggle(page, laptop_url):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    c = card(page, "openai")
    c.locator("input").fill("sk-proj-abc")
    c.locator(".sk-show").click()
    assert c.locator("input").get_attribute("type") == "text"
    assert c.locator(".sk-show").get_attribute("aria-pressed") == "true"
    c.locator(".sk-show").click()
    assert c.locator("input").get_attribute("type") == "password"


def test_bad_key_shows_reason_and_keeps_screen(page, laptop_url, checks, lap):
    checks.refuse = True
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    c = card(page, "anthropic")
    c.locator("input").fill(SECRET)
    c.locator("button[type=submit]").click()
    alert = c.locator('[role="alert"]')
    alert.wait_for(state="visible")
    assert alert.inner_text() == "Anthropic did not accept this key: invalid x-api-key"
    assert page.url.endswith("/setup")
    assert checks.seen == [("anthropic", SECRET)]
    assert lap["app"].state.cfg.models.backend is None
    assert c.locator("button[type=submit]").is_enabled()
    assert SECRET not in page.evaluate("() => JSON.stringify(Object.assign({}, localStorage, sessionStorage))")


def test_checking_line_while_the_check_runs(page, laptop_url):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    seen = []
    page.route("**/api/setup/key", lambda r: (seen.append(card(page, "gemini").locator(".sk-status").inner_text()),
                                              r.fulfill(status=400, json={"error": "Gemini did not accept this key."})))
    c = card(page, "gemini")
    c.locator("input").fill("AIzaXYZ")
    c.locator("input").press("Enter")
    c.locator('[role="alert"]').wait_for(state="visible")
    assert seen == ["Checking the key…"]
    assert c.locator('[role="alert"]').inner_text() == "Gemini did not accept this key."
    assert c.locator(".sk-status").inner_text() == ""


def test_empty_key_asks_for_one_without_a_call(page, laptop_url, checks):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    c = card(page, "openai")
    c.locator("button[type=submit]").click()
    assert c.locator('[role="alert"]').inner_text() == "Paste your key first."
    assert checks.seen == []


def test_good_key_goes_to_first_page_and_clears_input(page, laptop_url, checks, lap):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    posted = []
    page.on("request", lambda r: posted.append(r.url) if r.method == "POST" else None)
    c = card(page, "anthropic")
    c.locator("input").fill(SECRET)
    c.locator("button[type=submit]").click()
    page.wait_for_url(re.compile(r"/new\?first=1$"))
    page.wait_for_selector("html[data-dk-ready=new]")
    assert checks.seen == [("anthropic", SECRET)]
    assert lap["app"].state.cfg.models.backend == "anthropic"
    assert posted == [laptop_url + "/api/setup/key"]
    no_key_in_browser(page)
    page.goto(laptop_url + "/documents")                   # no redirect any more
    page.wait_for_selector("html[data-dk-ready=documents]")
    assert page.url.endswith("/documents")


def test_input_cleared_after_a_save(page, laptop_url):
    """The box is emptied the moment the save answers, before the page moves on."""
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    page.evaluate("() => { window.__go = DK.go; DK.go = function () { window.__went = [].slice.call(arguments); }; }")
    c = card(page, "anthropic")
    c.locator("input").fill(SECRET)
    c.locator("button[type=submit]").click()
    page.wait_for_function("() => window.__went")
    assert c.locator("input").input_value() == ""
    assert page.evaluate("() => window.__went[0]") == "/new?first=1"
    no_key_in_browser(page)


def test_setup_page_once_a_model_is_set(page, laptop_url):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    card(page, "openai").locator("input").fill("sk-proj-abc")
    card(page, "openai").locator("button[type=submit]").click()
    page.wait_for_url(re.compile(r"/new\?first=1$"))
    page.goto(laptop_url + "/setup")
    page.wait_for_selector("#main [data-setup-drawn]")
    assert page.locator("#main .sk-card").count() == 0
    assert "Settings" in page.locator("#main .sk-done").inner_text()


def test_claude_code_card_only_when_installed(page, laptop_url, checks, lap):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    assert card(page, "claude-code").count() == 0
    checks.code = True
    page.reload()
    setup_screen(page)
    c = card(page, "claude-code")
    assert c.locator("h2").inner_text() == "Use Claude Code (your Claude subscription)"
    assert c.locator("p.sk-how").inner_text() == "This uses your Claude plan, not API credit."
    assert c.locator("input").count() == 0
    c.get_by_role("button", name="Use Claude Code").click()
    page.wait_for_url(re.compile(r"/new\?first=1$"))
    assert checks.seen == [("claude-code", None)]
    assert lap["app"].state.cfg.models.backend == "claude-cli"


def test_claude_code_signed_out_says_so(page, laptop_url, checks, monkeypatch):
    checks.code = True

    def signed_out(**_):
        raise providers.ClaudeCodeSignedOut(providers.SIGNED_OUT)
    monkeypatch.setattr(providers, "check_claude_code", signed_out)
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    c = card(page, "claude-code")
    c.get_by_role("button", name="Use Claude Code").click()
    c.locator('[role="alert"]').wait_for(state="visible")
    assert c.locator('[role="alert"]').inner_text() == providers.SIGNED_OUT
    assert page.url.endswith("/setup")


# ---------- Settings

def test_settings_change_model(page, laptop_url, checks, lap):
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    card(page, "anthropic").locator("input").fill(SECRET)
    card(page, "anthropic").locator("button[type=submit]").click()
    page.wait_for_url(re.compile(r"/new\?first=1$"))
    page.goto(laptop_url + "/settings")
    page.wait_for_selector("#main .sk-model")
    assert page.locator("#main .sk-model .sk-now").inner_text() == "AI model: Anthropic"
    posted = []
    page.on("request", lambda r: posted.append(r.url) if r.method == "POST" else None)
    page.locator("#main .sk-model").get_by_role("button", name="Change").click()
    c = card(page, "openai")
    c.wait_for()
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        for w in (390, 1440):
            page.set_viewport_size({"width": w, "height": 900})
            page.screenshot(path=str(SHOTS / f"settings-{w}.png"), full_page=False)
    c.locator("input").fill("sk-proj-NEWKEY")
    c.locator("button[type=submit]").click()
    page.wait_for_function("() => document.querySelector('#main .sk-model .sk-now')?.textContent === 'AI model: OpenAI'")
    assert posted == [laptop_url + "/api/settings/key"]
    assert lap["app"].state.cfg.models.backend == "litellm"
    assert checks.seen[-1] == ("openai", "sk-proj-NEWKEY")
    assert page.url.endswith("/settings")
    assert page.locator("#main .sk-model .sk-msg").inner_text().endswith("DocKitchen now writes with OpenAI.")
    assert page.evaluate("() => [...document.querySelectorAll('input')].some(i => i.value.includes('NEWKEY'))") is False
    assert "NEWKEY" not in page.content()


def test_settings_change_refused_keeps_model(page, laptop_url, checks, lap):
    laptop.apply_choice(lap["app"], "anthropic", SECRET)          # stubbed check: a model is set
    checks.refuse = True
    page.goto(laptop_url + "/settings")
    page.wait_for_selector("#main .sk-model")
    page.locator("#main .sk-model").get_by_role("button", name="Change").click()
    c = card(page, "gemini")
    c.wait_for()
    c.locator("input").fill("AIzaBAD")
    c.locator("button[type=submit]").click()
    c.locator('[role="alert"]').wait_for(state="visible")
    assert c.locator('[role="alert"]').inner_text() == "Gemini did not accept this key: invalid x-api-key"
    assert page.locator("#main .sk-model .sk-now").inner_text() == "AI model: Anthropic"
    assert lap["app"].state.cfg.models.backend == "anthropic"


def test_settings_has_no_model_card_off_laptop(page, proc):
    from .browser import open_app
    open_app(page, proc, "/settings")
    page.wait_for_selector("#main .panel")
    assert page.locator("#main .sk-model").count() == 0
    assert page.locator('meta[name="dk-laptop"]').count() == 0


# ---------- layout: 390 and 1440, light and dark

CONTRAST = """() => {
  const rgb = s => { const m = s.match(/[\\d.]+/g).map(Number); return {r: m[0], g: m[1], b: m[2], a: m.length > 3 ? m[3] : 1}; };
  const lum = c => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
                     return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
  const bgOf = e => { for (let n = e; n; n = n.parentElement) { const c = rgb(getComputedStyle(n).backgroundColor); if (c.a > 0.5) return c; }
                      return rgb(getComputedStyle(document.documentElement).backgroundColor || 'rgb(255,255,255)'); };
  const bad = [];
  for (const e of document.querySelectorAll('#main *')) {
    if (!e.offsetParent && getComputedStyle(e).position !== 'fixed') continue;
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (!own && e.tagName !== 'INPUT') continue;
    const fg = rgb(getComputedStyle(e).color), bg = bgOf(e);
    const a = lum(fg), b = lum(bg), ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    if (ratio < 4.5) bad.push(e.tagName + '.' + e.className + ' ' + ratio.toFixed(2) + ' "' + (e.textContent || '').trim().slice(0, 30) + '"');
  }
  return bad;
}"""
TARGETS = """() => [...document.querySelectorAll('#main a, #main button, #main input')].filter(e => e.offsetParent)
  .map(e => { const r = e.getBoundingClientRect(); return [e.textContent.trim() || e.tagName, r.width, r.height]; })
  .filter(([, w, h]) => w < 24 || h < 24)"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [390, 1440])
def test_setup_page_390_and_1440_light_dark(page, laptop_url, checks, width, scheme):
    checks.code = True
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=scheme)
    page.goto(laptop_url + "/setup")
    setup_screen(page)
    card(page, "gemini").locator("button[type=submit]").click()         # an error line is on screen too
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    assert page.evaluate(CONTRAST) == []
    assert page.evaluate(TARGETS) == []
    if width == 1440:       # the cards sit side by side; at 390 they stack
        tops = page.locator("#main .sk-card").evaluate_all("cs => cs.map(c => Math.round(c.getBoundingClientRect().top))")
        assert tops[0] == tops[1]
    else:
        xs = page.locator("#main .sk-card").evaluate_all("cs => cs.map(c => Math.round(c.getBoundingClientRect().left))")
        assert len(set(xs)) == 1
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"setup-{width}-{scheme}.png"), full_page=True)
