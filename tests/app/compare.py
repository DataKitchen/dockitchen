"""Compare the app with the design mockup (Design call 14): tokens, chrome geometry, styles and the screenshot pairs.
No pixel diff: the mockup's sample content differs from any real workspace. The mockup is loaded from the pinned copy
in tests/app/mockup/, from a file:// URL, with its timers stopped so its sample job does not move the Jobs button."""
from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
MOCKUP = HERE / "mockup" / "app-mockup.html"
SHOTS = HERE / "_shots"
WIDTHS = (1440, 1100, 960, 760, 390)
HEIGHT = 800
TOLERANCE = 2.0         # pixels, Design call 14


def _root_block(text: str) -> str:
    return re.search(r"^:root \{(.*?)^\}", text, re.S | re.M).group(1)


def _tokens(text: str) -> list[str]:
    return re.findall(r"(--[a-z0-9-]+):", _root_block(text))


# the custom properties the mockup declares on :root (its lines 11-32), by name; values are read from the page
TOKENS: list[str] = _tokens(MOCKUP.read_text(encoding="utf-8"))

READ_TOKENS = """(names) => { const cs = getComputedStyle(document.documentElement), out = {};
  for (const n of names) out[n] = cs.getPropertyValue(n).trim(); return out; }"""


def set_viewport(page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": HEIGHT})


def resized(page, width: int) -> None:
    """set_viewport, then wait for the window's resize event itself, not a fixed pause: innerWidth changes before the
    event fires, and on a slow machine a short pause was not always enough for the page's own resize listener
    (registered first, so run first) to fold the top bar."""
    changes = page.evaluate("(w) => { window.__resized = false; if (window.innerWidth === w) return false;"
                            " window.addEventListener('resize', () => { window.__resized = true; }, {once: true});"
                            " return true; }", width)
    set_viewport(page, width)
    page.wait_for_function("([w, c]) => window.innerWidth === w && (!c || window.__resized)", arg=[width, changes])
    page.wait_for_timeout(30)


def mockup_page(page, hash: str = "documents", width: int = 1440):
    """The mockup in a second page of `page`'s context, at `width`, on view `hash` (`documents`, `templates`...)."""
    mock = page.context.new_page()
    set_viewport(mock, width)
    mock.add_init_script("window.setInterval = () => 0;")
    mock.goto(MOCKUP.as_uri() + "#" + hash)
    mock.wait_for_selector(".top .brand")
    return mock


def tokens(page, theme: str = "light") -> dict:
    """The mockup's token names with their computed values on `page`, under theme `light` or `dark`."""
    page.evaluate("(t) => { document.documentElement.dataset.theme = t; }", theme)
    return page.evaluate(READ_TOKENS, TOKENS)


def box(page, selector: str) -> tuple[float, float, float, float]:
    b = page.locator(selector).first.bounding_box()
    assert b is not None, f"{selector} is not visible"
    return (b["x"], b["y"], b["width"], b["height"])


def styles(page, selector: str, props: list[str] | tuple[str, ...]) -> dict:
    return page.evaluate("""([sel, props]) => { const cs = getComputedStyle(document.querySelector(sel)), o = {};
      for (const p of props) o[p] = cs.getPropertyValue(p); return o; }""", [selector, list(props)])


def visible(page, selector: str) -> bool:
    return page.locator(selector).first.is_visible()


def _close(a, b, what: str, tol: float = TOLERANCE) -> None:
    assert all(abs(x - y) <= tol for x, y in zip(a, b)), f"{what}: app {a} vs mockup {b} (more than {tol}px apart)"


def align_samples(app, mock) -> None:
    """Give both pages the same workspace label and Jobs count, so box widths compare. The app's own values go into
    the mockup, never the other way: the app draws these again whenever it likes (its Jobs fetch, a `docs` or `site`
    event, a live redraw), always to the same values, and would overwrite a copy; the mockup's timers are stopped."""
    app.wait_for_function("() => document.querySelector('#ws-name').textContent !== ''")     # the app's own label has arrived
    label = app.evaluate("() => [document.querySelector('#ws-name').textContent, document.querySelector('#ws-state').textContent,"
                         " document.querySelector('#jobcount').textContent, document.querySelector('#jobcount-s').textContent]")
    mock.evaluate("""([n, s, c, cs]) => { document.querySelector('.ws b').textContent = n;
      document.querySelector('.ws small').textContent = s; document.querySelector('#jobcount').textContent = c;
      document.querySelector('#jobcount-s').textContent = cs; }""", label)
    # the signed-in name (0.6.2) and the tabs past the mockup's four (an admin's Admin): the mockup draws a user
    # called Pat, and on a crowded bar a wider name or one more tab takes room from the workspace label
    extra = app.evaluate("""() => { const b = document.querySelector('#acctbtn');
      return [b && !document.querySelector('#acct').hidden ? b.textContent : null,
              [...document.querySelectorAll('#navtabs a')].slice(4).map((a) => [a.textContent, a.dataset.tab])]; }""")
    mock.evaluate("""([name, tabs]) => { const box = document.querySelector('#acct');
      if (name === null) box.hidden = true; else document.querySelector('#acctbtn').textContent = name;
      const nav = document.querySelector('#navtabs');
      nav.querySelectorAll('a[data-extra]').forEach((a) => a.remove());
      tabs.forEach(([t, k]) => { const a = document.createElement('a'); a.textContent = t; a.href = '#' + k;
        a.dataset.tab = k; a.dataset.extra = '1'; nav.append(a); }); }""", extra)


def assert_chrome_like_mockup(app, mock, width: int) -> None:
    """The top bar, brand, tabs (or Menu), Jobs and theme buttons are within 2 px of the mockup's at `width`."""
    align_samples(app, mock)
    set_viewport(app, width)
    set_viewport(mock, width)
    for p in (app, mock):      # the resize event and the fold run after the viewport changes: wait for both, loaded or not
        p.wait_for_function("(w) => window.innerWidth === w", arg=width)
        p.wait_for_function("(w) => document.querySelector('.top').classList.contains('folded') === (w <= 960)", arg=width)
        p.wait_for_timeout(50)
    parts = [(".top", "top bar"), (".brand", "brand"), (".ws", "workspace label"), ("#jobsbtn", "Jobs button"),
             ("#c-theme", "theme button")]
    folded = app.evaluate("() => document.querySelector('.top').classList.contains('folded')")
    assert folded == mock.evaluate("() => document.querySelector('.top').classList.contains('folded')"), "fold differs"
    if folded:
        parts.append(("#menubtn", "Menu button"))
    else:
        parts += [(f"#navtabs a:nth-child({i})", f"tab {i}") for i in range(1, 5)]
    for sel, what in parts:
        if visible(app, sel) != visible(mock, sel):
            raise AssertionError(f"{what}: visible in only one of app and mockup")
        if not visible(app, sel):
            continue
        _close(box(app, sel), box(mock, sel), what)
    assert abs(box(app, ".top .in")[3] - 52) <= 0.5, "the top bar row is 52px high"


def shot_pair(name: str, app, mock, width: int) -> tuple[Path, Path]:
    """Screenshot the app and the mockup at `width` into tests/app/_shots/ (git-ignored), for the reviewer's eye."""
    SHOTS.mkdir(exist_ok=True)
    out = []
    for kind, p in (("app", app), ("mockup", mock)):
        set_viewport(p, width)
        p.wait_for_timeout(50)
        f = SHOTS / f"{name}-{width}-{kind}.png"
        p.screenshot(path=str(f))
        out.append(f)
    return out[0], out[1]
