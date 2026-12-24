"""Step 2.5's "done when", in a browser (Task 16): in the example workspace a person starts a document from a template,
runs a review, switches a pick and rebuilds, branches and picks a version, and publishes, all from the app with no
terminal after `dockitchen serve --single-user`; then a step run from the CLI shows in the open canvas without a reload.

The workspace is a clone of the example site (`$DOCKITCHEN_EXAMPLE_SITE`, else `../example-site` beside this repo;
skipped when there is none), changed in two ways before the app starts, both committed in the clone:
- `answer-page`'s meta-reviewer does not apply its picks on its own (`review.meta.auto: false`, as the example's
  release-notes template has it), so the review stops at the picks for the person to switch;
- the `labs-site` destination runs here (`runs: local`) instead of on the publish server (`server-queue`, the
  example's GitHub Action), so the app publishes it itself and the page shows on the app's site port.
The model is the fake backend, answering by who asks (a reviewer, the meta-reviewer, the writer, the short version):
a `sitecustomize.py` on PYTHONPATH makes every dockitchen process the app starts answer from one file. The code the
example runs (its writing voice's check.py) is approved in the app's own dialog, as a person would."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from .browser import app_server, open_app
from .http import preview_get
from .test_actions_page import confirm, settled, start_job, wait_done
from .test_doc_page import canvas

pytestmark = pytest.mark.trust_gate      # no DOCKITCHEN_TRUST=all: the example's code asks first, in the app

ROOT = Path(__file__).resolve().parents[2]
QUESTION = "What does Larder check in a runbook?"
SLUG = "what-larder-checks-from-the-app"
SHORT = "Cut it to half the length."
TIGHTEN = "Tighten the Answer."                 # the CLI's step on the published version (its text, so its markers)
MODEL = """import json, os
_f = os.environ.get("DONE_WHEN_MODEL")
if _f:
    from dockitchen.backends import Completion, fake
    from dockitchen.backends import env as _benv     # the app hands its jobs this hook and its file (Task 8 scrub)
    _real = _benv.tuning
    _benv.tuning = lambda environ=os.environ: {**_real(environ), **{
        k: os.environ[k] for k in ("PYTHONPATH", "DONE_WHEN_MODEL") if k in os.environ}}
    def complete(self, system, user, model, read_dirs=None):
        rules = json.load(open(_f, encoding="utf-8"))
        text = next((t for where, needle, t in rules if needle in (system if where == "system" else user)), rules[-1][2])
        self.calls.append((system, user, model))
        return Completion(text=text, model=model, input_tokens=0, output_tokens=0, duration_s=0, command=["fake"])
    fake.FakeBackend.complete = complete
"""


def _example() -> Path | None:
    p = Path(os.environ.get("DOCKITCHEN_EXAMPLE_SITE") or ROOT.parent / "example-site")
    return p if (p / "dockitchen.workspace.yaml").is_file() and (p / "templates" / "answer-page").is_dir() else None


def _git(cwd: Path, *args: str, env: dict | None = None) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


@pytest.fixture(scope="module")
def example(tmp_path_factory):
    src = _example()
    if src is None:
        pytest.skip("no example site: set DOCKITCHEN_EXAMPLE_SITE or clone DataKitchen/example-site beside this repo")
    base = tmp_path_factory.mktemp("donewhen")
    home = base / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = Pat Example\n\temail = pat@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    ws = base / "ws"
    subprocess.run(["git", "clone", "-q", str(src), str(ws)], check=True, capture_output=True)
    # the two changes above, committed in the clone with the example repos' identity
    t = ws / "templates" / "answer-page" / "template.yaml"
    t.write_text(re.sub(r"meta: \{auto: true", "meta: {auto: false", t.read_text(encoding="utf-8")), encoding="utf-8")
    d = ws / "org" / "dockitchen-labs" / "destinations" / "labs-site.yaml"
    dest = yaml.safe_load(d.read_text(encoding="utf-8"))
    assert dest["runs"] == "server-queue", dest
    d.write_text(d.read_text(encoding="utf-8").replace("runs: server-queue", "runs: local"), encoding="utf-8")
    labs = ["-c", "user.name=DocKitchen Labs", "-c", "user.email=labs@example.com"]
    _git(ws, *labs, "commit", "-qam", "test: picks wait for a person; the site publishes from this machine")
    # the fake model's answers: the recorded outputs of the example's own answer page
    build = ws / "docs" / "answer-what-larder-checks" / "build"
    # the first step (step ids sort by time): the draft. glob order is the disk's, and on Linux a review came first
    draft = sorted(build.glob("*/runs/*/output.md"))[0].read_text(encoding="utf-8")
    assert draft.startswith("<text>") and "## Answer" in draft, draft[:200]
    head, faq = draft.split("## FAQ", 1)
    short = head.split("## Answer", 1)[0] + "## Answer" + head.split("## Answer", 1)[1].split("\n## ", 1)[0] + "\n## FAQ" + faq
    reviews = sorted(build.glob("*/runs/*/reviews"))[0]
    rules = [["system", f"# Reviewer: {who.replace('-', ' ')}", f"<text>{(reviews / f'{who}.md').read_text(encoding='utf-8')}</text>"]
             for who in ("business-reader", "technical-reader", "editor")]
    rules += [["system", "# Meta-reviewer", "## Apply\n1. [editor 1] Fix the nested fence.\n2. [technical 1] Name the version.\n## Rejected\n"],
              ["user", SHORT, short], ["user", TIGHTEN, short], ["user", "", draft]]
    model = base / "model.json"
    model.write_text(json.dumps(rules), encoding="utf-8")
    hook = base / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(MODEL, encoding="utf-8")
    (base / "responses.json").write_text("[]")
    env = {"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
           "DOCKITCHEN_CACHE": str(home / ".cache" / "dockitchen"), "WRITER_BACKEND": "fake",
           "WRITER_FAKE_RESPONSES": str(base / "responses.json"), "DONE_WHEN_MODEL": str(model),
           "DOCKITCHEN_USER": "pat", "WRITER_AUTO_REVIEW": "0",
           "PYTHONPATH": os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")]))}
    return ws, env, short


def _cli(ws: Path, env: dict, *argv: str) -> dict:
    full = {**os.environ, **env, "DOCKITCHEN_WORKSPACE": str(ws)}
    full.pop("DOCKITCHEN_TRUST", None)
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv, "--json"], cwd=ws, env=full, capture_output=True,
                       text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    assert p.returncode == 0, (argv, p.stdout[:3000], p.stderr)
    return json.loads(p.stdout.strip().splitlines()[-1])


def quiet(page) -> None:
    """The watcher's events for the last change have come (it polls each second) and the refreshes they started have
    landed: nothing redraws the open panel under the next click."""
    page.wait_for_timeout(1500)
    settled(page)


def _trusted_run(page, doc: str, job: str) -> str:
    """The job stopped on code nobody approved: the app's dialog shows it; Run it approves it and starts the job
    again. Returns the job that ran to the end."""
    page.wait_for_selector("dialog.trustdlg[open]", timeout=60000)
    assert page.inner_text("#trust-h").startswith("This document runs code from ")
    assert "check.py" in page.inner_text("dialog.trustdlg")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/trust/approve"),
                              timeout=30000) as approved:
        page.click("#trust-go")
    answer = (approved.value.status, approved.value.text())         # in the failure message below
    end = time.time() + 90
    while True:                         # the job started again: the newest job on the document
        rows = [r for r in page.evaluate("() => DK.api('/api/jobs').then((r) => r.jobs)") if r.get("doc") == doc]
        newer = [r for r in rows if r["job"] != job]
        if newer:
            return newer[0]["job"]
        assert time.time() < end, (answer, rows)
        time.sleep(0.3)


def _jobs(ws: Path) -> list:
    """Each job's tool, status and the end of its log, for a failure message."""
    out = []
    for d in sorted((ws / ".dockitchen" / "jobs").glob("j*")):
        j = json.loads((d / "job.json").read_text())
        out.append((j.get("tool"), j.get("status"), (d / "log.txt").read_text()[-800:]))
    return out


def test_done_when(page, _chromium, example):
    ws, env, short = example
    proc = app_server(ws, env)
    try:
        assert proc.site_url, proc.lines                   # the example has site/: the app serves its build
        _flow(page, proc, ws, env, short)
    finally:
        proc.stop()


def _flow(page, proc, ws: Path, env: dict, short: str) -> None:
    # 1. Templates -> answer-page -> fill -> Start document (its first draft starts as a job)
    open_app(page, proc, "/templates")
    page.wait_for_selector("#main[data-templates-drawn]")
    page.locator(".titem", has_text="Larder answer page").first.click()
    page.wait_for_selector("form.form [name=question]")
    page.fill("[name=question]", QUESTION)
    page.fill("[name=brief]", "What Larder runs, where it runs it, and what a failing step reports.")
    page.fill("[name=reader]", "An on-call engineer who keeps runbooks in Markdown.")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/start"), timeout=60000) as resp:
        page.get_by_role("button", name="Start document").click()
    started = resp.value.json()
    assert resp.value.status == 200 and started.get("job"), started
    doc = started["doc"]
    page.wait_for_url(f"**/docs/{doc}")
    canvas(page)
    # the draft runs the house voice's check.py, which nobody approved here: the app asks, Run it starts it again
    job = _trusted_run(page, doc, started["job"])
    s = wait_done(page, doc, job)
    assert s["key"] == "draft", (s, _jobs(ws))

    # 2. Review: the reviewers, then the meta-reviewer picks the points; the review stops at the picks
    f = canvas(page)
    quiet(page)
    f.wait_for_selector(".revbar button.btn.pri")
    f.click(".revbar button.btn.pri")
    s = wait_done(page, doc, start_job(page, f, "text=Yes, run reviews"))
    assert s["key"] == "picks" and s["action"]["label"] == "Rebuild (2 picks)", s

    # 3. Switch a pick off, then Rebuild with the one left
    f = canvas(page)
    quiet(page)
    if not f.is_visible("#insp .swrow"):            # the panel still shows the draft: open the picks
        f.focus(f'.card[data-id="{s["open_on"]["step"]}-pick"]')
        page.keyboard.press("Enter")
    f.wait_for_selector("#insp .swrow input[type=checkbox]")
    on = f.locator("#insp .swrow input[type=checkbox]:checked").first.get_attribute("id")
    f.locator(f"#{on}").uncheck()
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 pick)'")
    page.click("#c-rb")
    assert confirm(f)["title"] == "Rebuild with these changes?"
    s = wait_done(page, doc, start_job(page, f, "#c-cfgo"))
    assert s["key"] == "draft", s
    applied = s["last_step"]["id"]

    # 4. Branch "Shorter cut" from the new draft, with the canvas's own dialog; then pick it
    f = canvas(page)
    quiet(page)
    f.locator("#insp button", has_text="Close").click()
    dots = f.locator(f'.card[data-id="{applied}-step"] .dots, .card[data-id="{applied}-call"] .dots').first
    dots.click(force=True)
    f.locator("button[role=menuitem]", has_text="Branch from here").click()
    vers = f.locator(".ver")
    vers.nth(0).locator("input[aria-label='Version label']").fill("Full length")
    vers.nth(0).locator("textarea[aria-label='Instruction']").fill("Keep the length; tighten the wording.")
    vers.nth(1).locator("input[aria-label='Version label']").fill("Shorter cut")
    vers.nth(1).locator("textarea[aria-label='Instruction']").fill(SHORT)
    f.check("input[name=bthen][value=none]")
    f.check("input[name=bpick][value=human]")
    f.locator("button", has_text="Run the branch").first.click()
    c = confirm(f)
    assert c["title"] == "Write these versions?" and c["items"][1] == f"Shorter cut: {SHORT}", c
    s = wait_done(page, doc, start_job(page, f, "#c-cfgo"))
    assert s["key"] == "versions", s
    short_cut = next(v for v in s["versions"] if v["label"] == "Shorter cut")
    assert not short_cut["picked"], s["versions"]         # the first version is the current one until a pick
    f = canvas(page)
    quiet(page)
    if f.is_visible("#insp.open"):                   # the open box sits over the lanes' buttons
        f.locator("#insp button", has_text="Close").click()
    f.click(f'.lanebtn[data-lane="{short_cut["name"]}"]')
    c = confirm(f)
    assert c["title"] == "Pick the Shorter cut version?", c
    f.click("#c-cfgo")
    page.wait_for_function("(n) => DK.api('/api/docs/' + %s).then((s) => s.versions.some((v) => v.picked && v.name === n))"
                           % json.dumps(doc), arg=short_cut["name"], timeout=30000)
    canvas(page).wait_for_selector(f'.lanebtn[data-lane="{short_cut["name"]}"]:has-text("Picked")', state="attached")

    # 5. Publish to the website from the Publish box; the page shows on the app's site port
    settled(page)
    f = canvas(page)                             # the picked version's own Publish box, at the end of its lane
    f.dispatch_event(f'.card[data-id="publish-{short_cut["name"]}"]', "click")
    assert "Publishes the Shorter cut version" in f.inner_text("#insp .pub")
    f.locator("#insp .pub button", has_text="Publish…").click()
    box = page.locator(".pubpanel")
    box.locator(".pubopt").first.wait_for()
    box.locator(".pubopt", has_text="DocKitchen Labs website").locator("input").check()
    box.locator("textarea").fill(f"slug: {SLUG}")
    box.locator(".pubgo").click()
    assert "Shorter cut version as DocKitchen Labs website?" in box.locator(".pubconfirm").inner_text()
    box.get_by_role("button", name="Yes, publish").click()
    page.wait_for_function("() => document.querySelector('#c-status').textContent === 'Published'", timeout=90000)
    page.wait_for_selector(".pubpanel .pubrow.done")
    md = ws / "site" / "answers" / f"{SLUG}.md"
    assert md.is_file()
    url = f"{proc.site_url}/answers/{SLUG}/"
    end = time.time() + 60
    while True:                                  # the app rebuilds its site after the publish job
        try:                                     # the preview needs the session, as every page does
            r = preview_get(proc, f"/preview/answers/{SLUG}/", timeout=5)
            if r.status == 200 and QUESTION.replace("?", "") in r.text:
                break
        except OSError:
            pass
        assert time.time() < end, f"{url} did not show the page"
        time.sleep(0.5)
    # in the browser too (the preview is on the app's origin). The publish starts two rebuilds (the job's end and the
    # watcher's site/ change), and a build replaces its folder, so the page can be missing for a moment after the
    # first one showed it: load it until it shows, as a person would
    end = time.time() + 60
    while True:
        page.goto(url)
        if QUESTION in page.inner_text("body"):
            break
        assert time.time() < end, f"{url} did not show the page in the browser: {page.inner_text('body')[:300]}"
        page.wait_for_timeout(500)
    assert "What Larder runs" not in page.inner_text("body")       # the Shorter cut version went out

    # 6. A step run from the CLI shows in the open canvas without a reload
    open_app(page, proc, f"/docs/{doc}")
    f = canvas(page)
    quiet(page)
    page.evaluate("() => { window.__same_page = true; }")
    before = set(f.eval_on_selector_all(".card", "(c) => c.map((x) => x.dataset.id)"))
    added = _cli(ws, env, "add", doc, "revise", "--scope=document", "--body", TIGHTEN)["step"]
    _cli(ws, env, "run", doc, added, "--no-review", "--no-steps")
    page.wait_for_function("(s) => { const w = document.querySelector('iframe.cv').contentWindow;"
                           " return !!(w && w.document.querySelector('.card[data-id^=\"' + s + '\"]')); }",
                           arg=added, timeout=30000)
    assert page.evaluate("() => window.__same_page === true")       # no reload, no navigation
    after = set(canvas(page).eval_on_selector_all(".card", "(c) => c.map((x) => x.dataset.id)"))
    assert any(i.startswith(added) for i in after - before)
