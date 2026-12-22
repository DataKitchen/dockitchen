"""The web app's site preview (`/preview/`, built by `app/site.py`) is never missing or half-written while it is
rebuilt: a rebuild builds into a fresh folder beside the served one and swaps it in under a lock (as `local-site`'s
`rebuild_site` does), and the rebuilds a publish asks for close together coalesce into one more build."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from dockitchen.app import site


def _site(root: Path, words: str) -> None:
    (root / "site" / "posts").mkdir(parents=True, exist_ok=True)
    (root / "site" / "index.md").write_text(f"---\ntitle: Home\n---\n{words}\n")
    (root / "site" / "style.css").write_text("body { color: black; }\n")
    for i in range(20):
        (root / "site" / "posts" / f"p{i}.md").write_text(f"---\ntitle: Post {i}\n---\n\nText {i}.\n")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = tmp_path / "w"
    _site(root, "The first words.")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    out_root = site.make_root()
    yield root, out_root / "site"
    site.stop(out_root / "site", out_root)
    site._built.pop(root.resolve(), None)


def test_preview_is_never_missing_while_it_is_rebuilt(ws):
    from dockitchen.server.web import _site_file
    root, out = ws
    assert site.build(root, out)
    errors, misses, stop = [], [], threading.Event()

    def builder():
        try:
            for _ in range(4):
                if not site.build(root, out):
                    errors.append("build failed")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def reader():
        while not stop.is_set():
            for rel in ("", "style.css", "posts/p7/"):
                if _site_file(out, rel) is None:
                    misses.append(rel)

    readers = [threading.Thread(target=reader) for _ in range(2)]
    builders = [threading.Thread(target=builder) for _ in range(2)]
    for t in readers + builders:
        t.start()
    for t in builders:
        t.join()
    stop.set()
    for t in readers:
        t.join()
    assert errors == []
    assert misses == []
    assert "The first words." in (out / "index.html").read_text()
    assert sorted(p.name for p in out.parent.iterdir() if p.name.startswith(".site.")) == [".site.lock"]


def test_a_failed_build_leaves_the_preview_as_it_was(ws):
    root, out = ws
    assert site.build(root, out)
    before = (out / "index.html").read_text()
    (root / "site" / "posts" / "p1").mkdir()    # posts/p1.md and posts/p1/index.md both make posts/p1/index.html
    (root / "site" / "posts" / "p1" / "index.md").write_text("---\ntitle: Clash\n---\nx\n")
    assert not site.build(root, out)
    assert (out / "index.html").read_text() == before
    assert sorted(p.name for p in out.parent.iterdir() if p.name.startswith(".site.")) == [".site.lock"]


def test_rebuilds_asked_for_together_coalesce_and_the_last_content_wins(ws, monkeypatch):
    from dockitchen.app import bridge
    from dockitchen.app.api import live
    root, out = ws
    assert site.build(root, out)
    site.preview(out)
    monkeypatch.setattr(bridge, "_root", root.resolve(), raising=False)
    monkeypatch.setattr(bridge, "root", lambda: root.resolve())
    real, calls, started = site.build, [], threading.Event()

    def counted(r, o):
        calls.append(time.monotonic())
        started.set()
        time.sleep(0.3)                         # a build long enough for the next asks to arrive while it runs
        return real(r, o)

    monkeypatch.setattr(site, "build", counted)
    live.rebuild_site()                         # the job finishing
    assert started.wait(10)
    _site(root, "The latest words.")
    for _ in range(5):                          # the watcher seeing site/ change, and more asks after it
        live.rebuild_site()
    end = time.monotonic() + 60
    while live._site_thread is not None and time.monotonic() < end:
        time.sleep(0.05)
    assert live._site_thread is None
    assert len(calls) == 2, calls               # one running, then exactly one more for everything asked meanwhile
    assert "The latest words." in (out / "index.html").read_text()
