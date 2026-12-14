"""`dockitchen add-image` (images from the app, Task 3, 2026-12-14): store a file's or a URL's image and put it into the
draft with an edit step. No model is called."""
import functools
import json
import socket
import threading
import http.server

import pytest

from dockitchen import images_store
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import Step, get_current, list_steps, new_step_path, save_step, set_current
from dockitchen.engine.store import commit_run, latest_document, new_run
from engine_helpers import DOC

pytestmark = pytest.mark.usefixtures("engine_env")

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
DRAFT = """<!-- t -->
# Acme sales

<!-- p:p2 -->
Sales rose in March.

<!-- p:p3 -->
![Old](images/out/old.png)

<!-- img:hero placeholder -->
![A hero](pending)
"""


@pytest.fixture
def drafted(cli):
    assert cli("new", DOC)[0] == 0
    save_step(Step(id="s001", after="seed", action="draft", path=new_step_path(DOC, "s001", "draft")))
    run = new_run(DOC, "s001")
    (run / "document.md").write_text(DRAFT)
    commit_run(DOC, "s001", run, {})
    set_current(DOC, "s001")
    return cli


@pytest.fixture
def png(tmp_path):
    f = tmp_path / "chart.png"
    f.write_bytes(PNG)
    return f


def stored():
    d = doc_paths(DOC).root / "images" / "out"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def current_doc():
    return latest_document(DOC, get_current(DOC))


def test_add_image_after_paragraph(drafted, png):
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", png, "--alt", "Chart")
    assert code == 0, out
    assert stored() == [f"{DOC}-chart.png"] and (doc_paths(DOC).root / f"images/out/{DOC}-chart.png").read_bytes() == PNG
    assert get_current(DOC) == "s002" and [s.id for s in list_steps(DOC)] == ["s001", "s002"]
    d = current_doc()
    i = d.ids().index("p2")
    assert d.get("p2").text == "Sales rose in March."
    img = d.elements[i + 1]
    assert img.kind == "image" and img.image.path == f"images/out/{DOC}-chart.png" and img.image.alt == "Chart"
    assert any(ln.startswith("step s002: ") for ln in out.splitlines())
    code, out = drafted("status", DOC)
    assert code == 0 and "s002" in out


def test_add_image_caption(drafted, png):
    assert drafted("add-image", DOC, "--target", "p2", "--file", png, "--alt", "Chart", "--caption", "Sales by month")[0] == 0
    d = current_doc()
    assert d.elements[d.ids().index("p2") + 1].image.caption == "Sales by month"


def test_add_image_alt_and_caption_from_files(drafted, png, tmp_path):
    """The app passes free text in files, never in argv (2026-12-14)."""
    (tmp_path / "alt.txt").write_text("Sales\nby [month]\n")
    (tmp_path / "cap.txt").write_text("Up in March\n")
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", png, "--alt-file", tmp_path / "alt.txt",
                        "--caption-file", tmp_path / "cap.txt")
    assert code == 0, out
    img = current_doc().elements[current_doc().ids().index("p2") + 1].image
    assert img.alt == "Sales by (month)" and img.caption == "Up in March"
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", png, "--alt", "A", "--alt-file", tmp_path / "alt.txt")
    assert code == 2 and "--alt or --alt-file" in out


def test_add_image_replaces_placeholder(drafted, png):
    code, out = drafted("status", DOC)
    assert "open placeholders: img:hero" in out
    code, out = drafted("add-image", DOC, "--target", "img:hero", "--file", png, "--alt", "A hero")
    assert code == 0, out
    d = current_doc()
    img = d.get("img:hero") if "img:hero" in d.ids() else next(e for e in d.elements if e.kind == "image" and e.image.alt == "A hero")
    assert img.image.path == f"images/out/{DOC}-a-hero.png" and not img.image.placeholder
    code, out = drafted("status", DOC)
    assert "open placeholders: (none)" in out
    assert "pending" not in current_doc().render()


def test_add_image_replaces_image_with_paragraph_id_by_default(drafted, png):
    code, out = drafted("add-image", DOC, "--target", "p3", "--file", png, "--alt", "New chart")
    assert code == 0, out
    el = current_doc().get("p3")
    assert el.kind == "image" and el.image.path == f"images/out/{DOC}-new-chart.png"
    assert "images/out/old.png" not in current_doc().render()


def test_add_image_after_an_image(drafted, png):
    code, out = drafted("add-image", DOC, "--target", "p3", "--where", "after", "--file", png, "--alt", "Next")
    assert code == 0, out
    r = current_doc().render()
    assert r.index("images/out/old.png") < r.index(f"images/out/{DOC}-next.png")


def test_add_image_refuses_when_target_missing(drafted, png):
    code, out = drafted("add-image", DOC, "--target", "p99", "--file", png, "--alt", "Chart")
    assert code == 2 and "target p99 is not in the current draft" in out      # 2 is bad input, as every refusal
    assert stored() == [] and get_current(DOC) == "s001"


def test_add_image_rejects_svg(drafted, tmp_path):
    svg = tmp_path / "x.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", svg, "--alt", "Logo")
    assert code == 2 and "not a PNG, JPEG, WebP or GIF" in out
    assert stored() == [] and get_current(DOC) == "s001" and len(list_steps(DOC)) == 1


def test_add_image_unknown_document(cli, png):
    code, out = cli("add-image", "nope", "--target", "p2", "--file", png, "--alt", "Chart")
    assert code == 2 and "nope" in out


def test_add_image_needs_one_source(drafted, png):
    code, out = drafted("add-image", DOC, "--target", "p2", "--alt", "Chart")
    assert code == 2 and "--file or --url" in out
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", png, "--url", "http://x/y.png", "--alt", "Chart")
    assert code == 2 and "--file or --url" in out


def test_add_image_failure_after_store_removes_the_file(drafted, png, monkeypatch):
    from dockitchen.engine import cli as cli_mod
    real = cli_mod.main

    def failing(argv):
        if argv[0] == "run":
            return 2
        return real(argv)
    monkeypatch.setattr(cli_mod, "main", failing)
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", png, "--alt", "Chart")
    assert code == 2 and "taken out again" in out
    assert stored() == []


def test_add_image_url_fetch(drafted, monkeypatch):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(PNG)))
            self.end_headers()
            self.wfile.write(PNG)

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    real = images_store._create_connection
    monkeypatch.setattr(images_store, "_create_connection", lambda addr, *a, **k: real(("127.0.0.1", port), *a, **k))
    public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]
    monkeypatch.setattr(images_store, "fetch_url",
                        functools.partial(images_store.fetch_url, resolve=lambda *a, **k: public))
    try:
        code, out = drafted("add-image", DOC, "--target", "p2", "--url", "http://images.example.test/a.png", "--alt", "From the web")
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert code == 0, out
    assert stored() == [f"{DOC}-from-the-web.png"]
    assert current_doc().elements[current_doc().ids().index("p2") + 1].image.path == f"images/out/{DOC}-from-the-web.png"


def test_add_image_url_not_public_leaves_nothing(drafted):
    code, out = drafted("add-image", DOC, "--target", "p2", "--url", "http://127.0.0.1:9/a.png", "--alt", "Local")
    assert code == 2 and out.strip()
    assert stored() == [] and get_current(DOC) == "s001" and len(list_steps(DOC)) == 1


def test_add_image_after_a_placeholder_keeps_it(drafted, png):
    code, out = drafted("add-image", DOC, "--target", "img:hero", "--where", "after", "--file", png, "--alt", "Chart")
    assert code == 0, out
    d = current_doc()
    i = d.ids().index("img:hero")
    assert d.get("img:hero").image.placeholder and d.get("img:hero").image.path == "pending"
    nxt = d.elements[i + 1]
    assert nxt.kind == "image" and nxt.image.path == f"images/out/{DOC}-chart.png" and not nxt.image.placeholder


def test_add_image_run_failure_drops_the_step(drafted, png, monkeypatch):
    from dockitchen.engine import cli as cli_mod
    real = cli_mod.main
    monkeypatch.setattr(cli_mod, "main", lambda argv: 2 if argv[0] == "run" else real(argv))
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", png, "--alt", "Chart")
    assert code == 2 and "taken out again" in out
    assert stored() == [] and [s.id for s in list_steps(DOC)] == ["s001"] and get_current(DOC) == "s001"


def test_add_image_drop_failure_is_said(drafted, png, monkeypatch):
    from dockitchen.engine import cli as cli_mod
    real = cli_mod.main
    monkeypatch.setattr(cli_mod, "main", lambda argv: 2 if argv[0] in ("run", "drop") else real(argv))
    code, out = drafted("add-image", DOC, "--target", "p2", "--file", png, "--alt", "Chart")
    assert code == 2 and "step s002 could not be taken back" in out and stored() == []


def test_add_image_json_has_image_and_step(tmp_path):
    import json_cases
    f = json_cases.build(tmp_path)
    argv = json_cases.CASES["add-image"](f)
    code, out, err = json_cases.run_json(argv, f.env, f.root)
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["image"] == "images/out/alpha-a-chart.png" and obj["step"] not in ("", "s001", "seed") and obj["code"] == 0
    assert (f.docs / json_cases.DOC / "images/out/alpha-a-chart.png").is_file()
    assert obj["lines"][-1].startswith(f"step {obj['step']}: ")


def test_add_image_after_names_the_shown_draft(drafted, png):
    """--after: the draft the caller showed; any other than the current one is refused before anything is stored."""
    code, out = drafted("add-image", DOC, "--target", "p2", "--after", "s000", "--file", png, "--alt", "Chart")
    assert code != 0 and "the draft changed: s000 is not the current version (s001)" in out
    assert stored() == [] and [s.id for s in list_steps(DOC)] == ["s001"]
    code, out = drafted("add-image", DOC, "--target", "p2", "--after", "s001", "--file", png, "--alt", "Chart")
    assert code == 0, out
    assert get_current(DOC) == "s002" and list_steps(DOC)[-1].after == "s001"
