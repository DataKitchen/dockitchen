"""Task 2: Writer's code lives under dockitchen.* and imports cleanly."""
import hashlib
import importlib
import pkgutil
import re
import subprocess
import sys
from pathlib import Path

import dockitchen
from dockitchen.cli import TAGLINE

PKG = Path(dockitchen.__file__).resolve().parent
SRC = PKG.parent

# sha256 of the assets as copied from sales-and-marketing@f3d05cc (writer/<name>). instructions.html changed on
# purpose in 0.0.3 (its Set up section names the plugin, the uv tool and `gh auth setup-git`); it is page text, not a
# recorded step input, so no recorded run depends on it. library.html and instructions.html also changed on purpose in
# 0.0.3 for the rename to "DocKitchen Library" (page text only). instructions.html named v0.0.4 in its install line
# in 0.0.4 (page text only). In 0.0.5 it became generic DocKitchen text (the workspace adds its own tab through
# `instructions:`) and its install line takes the version from dockitchen.__version__ at build time, so the pin no
# longer changes with each release (page text only). In 0.0.6 (Step 2.1, Task 2) flow_canvas.html's <title> became
# the neutral placeholder flow_canvas.TITLE_TAG (page text only). In Task 15 instructions.html's Set up tab says the
# workspace's `requires:` names the pinned version (page text only).
# In Task 7 the page's step-id parsing moved to the engine/ids.py twin (STEP_RE, D.labels) and the cost estimates
# read each destination's audience_reviewers from the data instead of a pharma rule.
# In Task 8 the "Pick this version" dialog and request say the pick becomes the shared version (main) (page text only).
# In Task 13 flow_canvas.html and template_viewer.html post the wake-up as "[dockitchen] …" instead of
# "[writer-canvas] …" (the dockitchen_watch minion reads both), and their comments name that minion.
# In Task 14 the canvas's request texts name the workspace's canvas procedure (D.procedures.canvas from data.json)
# instead of writer/docs/flow-canvas.md, and the three pages' comments and hints name no workspace folder (page text only).
# In 0.0.7 the three pages say DocKitchen instead of Writer ("DocKitchen canvas · <doc>", "New DocKitchen document",
# "DocKitchen template"), and the canvas is "the canvas", not "the flow canvas" (page text only).
# In Step 2.2a Task 7 the pages take destination names and descriptions, include labels and the kind accent from the
# page data (the workspace or its pack) instead of their own text (page text only).
# In Step 2.2a (2026-12-11, Chris) library.html is titled "DocKitchen Writing Library" (<title> and <h1>; page text only).
# In Step 2.2a Task 11b (2026-12-11) the pages name no person: the loop keyword is `human` (node kind and radio value),
# the CSS variable --chris became --amber, provenance comments lost the name, and the Library's request-failed text says
# "the workspace owner" (page text and class names only). The template viewer shows any `pick` other than `judge` as
# `human` and leaves an untouched pick as it is in the file.
# In the writer-app plan 2.5 "Look" change (2026-12-12) the canvas opens on the current version's text (an explicit
# step link wins; "Waiting for your picks" opens on the picks), loses its header Template button and starts with "What
# happened" closed (page behaviour only; the canvas is generated output, no recorded step input).
# In Step 2.5 Task 4 (2026-12-13) flow_canvas.html gets an app mode, used only when the app serves it with
# <html data-host="app">: a host bridge (window.__DK_HOST__ / window.DKCanvas), actions through HOST.act, slots, the
# meta and colour key in the bottom bar. Served as a file or on claude.ai it runs exactly as before (page behaviour only).
# Follow-up (2026-12-13): a draft box not written yet (a brief-only document's plan, from flow_canvas.build) is drawn
# light with the draft's colour; CVL has no inherited names (page behaviour only).
# Task 10 (2026-12-13): in app mode, DKCanvas.commentActions buttons show only on an open comment, never on a resolved
# one, as the built-in "Make this a rule" (page behaviour only).
# 2026-12-13 (Step 2.5 Task 12): a destination with `runs: local` is worded as published from this machine (flow_canvas.html's
# Publish box help and confirm line, template_viewer.html's destination help), not as the git publish queue (page text only).
# Task 10 follow-up (2026-12-13): in app mode, of overlapping comment lists only the newest answer is shown (page
# behaviour only).
# Task 16 (2026-12-13): in app mode, each inline comment note carries its comment's id (data-cid), so the app's thread
# shows the body and the comment actions of a comment the canvas draws nowhere in the open box (page behaviour only;
# claude mode unchanged).
# Task 16 follow-up (2026-12-13, both modes, by the controller's ruling): "Review this draft" counts its reviewers and
# calls in the singular or plural, and says what a review does when the meta-reviewer does not apply on its own
# (`auto_meta` in the canvas data); the Delete, Locked, Loop, Branch and Pick dialogs lose their eyebrow line.
# Final review fix (2026-12-13, Minor 13): with no reviewers listed and no meta-review call (claude mode, auto off)
# "Review this draft" says "one model call per reviewer", not "about 0 model calls" (page text only; every other case
# unchanged in both modes).
# 2026-12-14 (0.2.2): library.html gets a closed "Get the DocKitchen app" section above the filters: the three ways to
# work (the web Library, the installed app, Claude Code) and how to install, with the building package's version written
# into its install line by library.page_html from get_app.py (page text only; static, no script, no request).
# Same day: instructions.html's Set up tab gives the same commands as the app and that section (the get_app install
# line with --force, the two `claude plugin` lines, `dockitchen app`), and the Library's footer shows the newest
# change's date only when there is one and no longer names "Writer" (page text only).
# Same day: below 760px instructions.html's open panel hangs from the whole header, 10px from each side, so it stays on a
# phone's screen (it was right-aligned to its button and ran off the left edge at 390); 760px and up unchanged (CSS only).
# Same day (review polish): library.html's "Get the DocKitchen app" summary shows a link-coloured title and a Show / Hide
# word picked by CSS from [open] (no script), and install step 4 says the approve command shows each item and asks
# (page text only).
# 2026-12-14 (0.2.3): flow_canvas.html opens every canvas with its history collapsed (no longer kept per browser) and
# its text panel takes 60% of the window (was 52%, capped at 900px); library.html's "Get the DocKitchen app" box has a
# light warm background and an amber edge (CSS only).
# 2026-12-14 (0.2.6): flow_canvas.html shows a `<video ... src="videos/x.mp4">` line as a player (relative files only,
# like images; card previews show "Video: <name>"), and an HTML `<img src=... align="right" width="50%">` line as
# a figure floated right at that width.
# Same day: flow_canvas.html's Collapse history also folds each version lane: a lane's steps before its last two go
# into one "N steps hidden" card in the lane (never cutting a loop), and the Publish ovals move in after the folds.
# Same day (0.2.8): an edited brief's "Not run yet" row is left out of the history fold (it was hidden and its frame
# thrown 27,000px left, so Fit zoomed the canvas blank) and folds on its own: the edited seed, one card, the last two.
# 2026-12-14 (images from the app, Task 8): in the app, flow_canvas.html shows Add image and Make image beside the
# hovered draft paragraph's Comment (Make image only when the host's can() says so), their dialogs (file, paste or
# URL with alt text, caption and where; a description with "Up to N model calls"), and renders a `pending` image as a
# dashed Missing image box with the same two buttons (claude.ai mode: the box only, no buttons).
# Same day (Task 8 review): above a paragraph with no room to its right, the buttons' row starts a second row above
# instead of running off the panel's left edge (the column beside a paragraph and the resting layout are unchanged).
# Same day (final review): the Add image and Make image dialogs send the step of the draft on screen, so the server
# refuses (409) an image for a draft that is no longer the current one instead of placing it on another.
# 2026-12-14 (0.2.10): fewer buttons. The draft panel shows Comment and one Image button (same gating as Add image /
# Make image had); its dialog offers "Use my own picture" (image.add), "Make one" (image.make, only with a maker) and,
# on a picture or a placeholder, "Remove this image" (image.remove, confirmed by a second press inside the dialog, never
# a browser confirm). The Missing image box has one "Add image…" button opening the same dialog; no hover Remove button.
# Same day (re-review): a press on "Yes, remove it" within 400 ms of it appearing (a double click) is ignored and the
# focus goes to Cancel; the Missing image box's button reads "Image…" when "Use my own picture" is not offered.
# 2026-12-18 (0.2.12, Aarthy's feedback): the wake-up channel comes from the workspace (`defaults.wake_channel`, set
# from data.json) instead of a hardcoded channel, a failed wake says why and leaves the request for the server's sweep
# instead of the presser's own Claude, and the Publish box lists open slots (refusing them), heading warnings and where
# the document was published. Page behaviour only; nothing reaches a recorded step input.
# 2026-12-19 (Step 2.6 Task 25): instructions.html's Set up tab and library.html's install box start the app with
# `dockitchen serve --config <file> --single-user` instead of the retired `dockitchen app` (page text only).
# 2026-12-19 (Step 2.6 Task 37): flow_canvas.html's Publish box and template_viewer.html's destination help no longer
# word a `claude-session` destination (that `runs` value is retired), and a destination flow_canvas.html lists from the
# page defaults to `server-queue` (page behaviour only).
# 2026-12-20 (Step 2.6 Task 48e): flow_canvas.html's side panel keeps file paths behind a Details toggle (its meta line
# and comment hint say "this step's instruction" instead of the path); page text and behaviour only.
# Fix round 1: only real repo paths (a file extension or a known repo folder) go behind Details.
# 0.5.2 (2026-12-20): a comment that asks for a picture shows a note pointing at Make one, and the latest draft has
# Add hero image / Change hero image under its title (both open the existing Image dialog; page behaviour only).
# 0.5.2 fix round (review M2, M3, M7): the picture words match chart/graph/drawing and skip "figure out"; a comment on a
# heading aims Make one at that heading's section, and an aim other than the commented block defaults to after; the
# note is aria-live; B1: an 'ok' banner for a started job gives way to a short done note when the host's data shows no
# job left, other 'ok' banners hide after 12 s, and each has a dismiss (x) button (page behaviour only).
# 0.5.2 URL display: "Live: <host/path>" links beside the latest draft's title, from D.published_to's url (page
# behaviour only).
# 0.5.3 local-site (Task 11): the Live link also shows a laptop server's loopback http page address, and never a Google
# Doc (page behaviour only).
# 0.6 D1a: the canvas shows a job running on its document (waitChanged) and the reason a job stopped (jobEnded).
# 0.6 D1: a box the person opens cancels a waiting Rebuild confirm; a mostly rewritten paragraph shows old then new (display only).
# 0.6 D1c: after an applied review, Your picks start from the person's applied list (`applied`) and say so (page behaviour only).
# 0.6 D1a fix: the app's first load no longer draws the cards a second time when a refresh drew them first (page
# behaviour only).
# 0.6 D1a fix: an open "Run reviews?" question holds the panel's re-render until it is answered (page behaviour only).
# 0.6.1 Changes in this step: the draft's tab lists each change paragraph by paragraph with its cause, folds unchanged
# paragraphs, steps through them, and reverts one or the whole step (HOST.act 'revert', Undo); a settled point shows
# "you removed it" and stays off; a revert step's box says what it took back.
# 0.6.1: Changes in this step tab with paragraph diff and revert.
# 0.6.1 fix: the change row's marker is `.chgbar` (the app shell hides every `.bar`, which squeezed the text into 3px).
# 0.6.1: instructions panel: take a change back; plugin setup matches the 0.6.0 HTTP MCP plugin.
# 0.6.1: the repo is public: instructions.html and library.html no longer say to run `gh auth setup-git` first (page
# text only).
# 0.6.2: flow_canvas.html: a data refresh keeps the open tab instead of going back to the first.
# 2026-12-23 (0.6.2): flow_canvas.html: Changes in this step shows the paid matching (matched causes, "No point or
# comment asked for this", matching / failed · Retry / off).
ASSET_SHA256 = {
    # 0.7: a human review box (kind human) is dashed while it waits or is needed, with its own pill and label
    # 0.7.1: a job banner whose job ended within 3 s still clears; a live refresh keeps the text's scroll and the
    # Comment/Image buttons stay on their block until the pointer moves
    # 0.7.2: a live redraw keeps keyboard focus on the box that had it
    # after 0.7.3: the open box stays open until a job's new step has its box in the data
    # after 0.7.3: old markers in a code block are not shown; a paragraph that holds a code block takes comments only
    "flow_canvas.html": "1d2617b8bb4ce9b4f6f31b80c650fdfa1c0ca3c9303c8ff224ddf8fef7eaf697",
    # 2026-12-26 (0.6.5): "publish it" goes live, after Claude says so; agents_live: false makes it a draft
    "instructions.html": "689d089d9360dcae92ed85048a9562402f4498e079475cbb8239f04cccc6cff3",
    "library.html": "64ad62aa83c1f8e627c841b350c0be57a7f38d18132df814a0d49ab8475c0253",
    "template_viewer.html": "33a9e5b36e45f90daeba4ac7786818d4eba06bf806d25f4371b04947e7ecbe1c",   # 2026-12-13: runs: local wording (Task 12); 2026-12-11: pack source label
    "engine/templates/apply-review.md": "0fa53917ed899801dab35d268d4a2dd9f156070544eda4a32bde4789e0bbcafe",
    "engine/templates/draft.md": "da0056e0672613374e250c39cf94394fe24ad1ab432d6e57911fefaa7a038429",
    "engine/templates/judge.md": "4654ae0a2522b24aa060148913c7e85e2e5835051fbbbee29827c1ac74976eab",
    "engine/templates/review.md": "6cadb0af9c662371496dbf729d48c60088ae64b2f4c6c9fb4215d2597352ea71",
    "engine/templates/revise.md": "b2824071795d09b898a4f907508844015d6db973992ebc0ae327911f87ca5d9e",
    "engine/templates/rewrite.md": "664e090f1db032ea626629147e96e1e0c2527cf8fd56b20a9272bd6ba2b15444",
    "engine/templates/score.md": "86de4ccd2eec618228450e0f728ea6aff9896eed36f9893e041065d85cd25dab",
    "engine/templates/save-template.md": "f2b9aedb36fb5e4fa0cb785d70ba00083b599c4798426d4039788f13c8777193",
}

BARE = re.compile(
    r"^\s*(from|import)\s+(engine|backends|publishers|doc_kind|meta_review|flow_canvas|library|publish_queue|gdoc_export)\b")

ENGINE_COMMANDS = "new add run replay status template canvases".split()
FORWARDING = "canvas library publish-queue meta-review gdoc-export".split()


def _sources():
    return sorted(PKG.rglob("*.py"))


def test_every_module_imports():
    names = [m.name for m in pkgutil.walk_packages(dockitchen.__path__, "dockitchen.")]
    for name in names:
        if name == "dockitchen.__main__":
            continue   # running it is test_package.test_python_m; importing it would call sys.exit
        importlib.import_module(name)
    for name in ("dockitchen.engine.cli", "dockitchen.backends.claude_cli", "dockitchen.publishers",
                 "dockitchen.flow_canvas", "dockitchen.library", "dockitchen.publish_queue", "dockitchen.meta_review",
                 "dockitchen.gdoc_export", "dockitchen.doc_kind", "dockitchen.hooks.library_hook"):
        importlib.import_module(name)


def test_no_bare_imports():
    hits = []
    for f in _sources():
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if BARE.match(line):
                hits.append((f.relative_to(PKG).as_posix(), n))
    assert hits == [("engine/plugin_host.py", 19), ("engine/plugin_host.py", 20)]


def test_no_sys_path_hacks():
    hits = sorted({f.relative_to(PKG).as_posix() for f in _sources() if "sys.path.insert" in f.read_text()})
    assert hits == ["engine/plugin_host.py"]


def test_plugin_host_byte_identical():
    """plugin_deps_hash hashes engine/plugin_host.py into every image step's recorded inputs, so any change to this
    file marks every image step stale. It must stay byte-identical to sales-and-marketing's copy."""
    digest = hashlib.sha256((PKG / "engine" / "plugin_host.py").read_bytes()).hexdigest()
    assert digest == "39c1c86582d9faad4480fe283137e470f610cf59d223d1982b6c2b6609e1acc5"


def test_assets_identical_to_source():
    assert sorted(p.name for p in (PKG / "engine" / "templates").glob("*.md")) == sorted(
        k.split("/")[-1] for k in ASSET_SHA256 if k.startswith("engine/templates/"))
    for rel, want in ASSET_SHA256.items():
        assert hashlib.sha256((PKG / rel).read_bytes()).hexdigest() == want, rel


def test_step_api_alias():
    code = (
        "import sys\n"
        "assert 'engine' not in sys.modules\n"
        "import dockitchen.engine.document\n"
        "from dockitchen.engine.pyexec import install_step_api_alias\n"
        "install_step_api_alias()\n"
        "import engine.document\n"
        "assert engine.document.Document is dockitchen.engine.document.Document\n"
        "assert engine.document.Element is dockitchen.engine.document.Element\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd="/")
    assert r.returncode == 0, r.stderr


def test_load_py_step_installs_alias(tmp_path):
    step = tmp_path / "step.py"
    step.write_text("from engine.document import Document\n\n\ndef run(doc, target, note, ctx):\n"
                    "    return Document\n")
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from dockitchen.engine.pyexec import load_py_step\n"
        "import dockitchen.engine.document as d\n"
        f"fn = load_py_step(Path({str(step)!r}))\n"
        "assert fn(None, None, '', None) is d.Document\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd="/")
    assert r.returncode == 0, r.stderr


def test_plugin_host_runs_without_dockitchen(tmp_path):
    """The plugin host runs in another venv (no dockitchen installed): it imports `engine` from src/dockitchen."""
    import json
    step = tmp_path / "step.py"
    step.write_text("from engine.document import Document\n\n\ndef run(doc, target, note, ctx):\n"
                    "    assert isinstance(doc, Document)\n    ctx.log('ok')\n    return doc\n")
    job = tmp_path / "job.json"
    res = tmp_path / "res.json"
    job.write_text(json.dumps({"plugin": str(step), "doc_text": "# Title\n\nHello.\n", "run_dir": str(tmp_path)}))
    r = subprocess.run([sys.executable, "-S", "-I", str(PKG / "engine" / "plugin_host.py"), str(job), str(res)],
                       capture_output=True, text=True, cwd="/")
    out = json.loads(res.read_text())
    assert r.returncode == 0 and "error" not in out, (r.stderr, out)
    assert out["logs"] == ["ok"]


def test_cli_help_lists_commands():
    out = subprocess.run([sys.executable, "-m", "dockitchen", "--help"], capture_output=True, text=True,
                         check=True).stdout
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith("usage:") and not ln.startswith(" ")]
    assert lines[0] == TAGLINE
    for name in ENGINE_COMMANDS + FORWARDING:
        assert re.search(rf"^\s+{re.escape(name)}\b", out, re.M), name


def test_forwarding_calls_module_main(monkeypatch):
    from dockitchen import cli
    seen = {}
    for sub, mod in (("canvas", "flow_canvas"), ("library", "library"), ("publish-queue", "publish_queue"),
                     ("meta-review", "meta_review"), ("gdoc-export", "gdoc_export")):
        m = importlib.import_module(f"dockitchen.{mod}")

        def fake(argv=None, _s=sub):
            seen[_s] = argv
            return 0
        monkeypatch.setattr(m, "main", fake)
        assert cli.main([sub, "a", "--b"]) == 0
        assert seen[sub] == ["a", "--b"]


def test_engine_commands_delegate(monkeypatch):
    from dockitchen import cli
    from dockitchen.engine import cli as engine_cli
    got = []
    monkeypatch.setattr(engine_cli, "main", lambda argv=None: got.append(argv) or 7)
    assert cli.main(["status", "x"]) == 7
    assert got == [["status", "x"]]


def test_library_page_is_the_dockitchen_library():
    """Chris, 2026-12-10: the page is the DocKitchen Library (canvas titles change in Step 2.1)."""
    page = (PKG / "library.html").read_text()
    assert "<title>DocKitchen Writing Library</title>" in page and "<h1>DocKitchen Writing Library</h1>" in page
    for name in ("library.html", "instructions.html", "library.py", "hooks/library_hook.py", "engine/cli.py"):
        assert "Writer Library" not in (PKG / name).read_text(), name
