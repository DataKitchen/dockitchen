"""End to end, as a new user does it: `dockitchen start`, the one-time sign-in link, the first page's prompt, Write it
(the draft, the two reviewers, the meta-reviewer and its applied picks), a comment on the draft, Rebuild, Publish to
My site, and the page is live.

Everything runs in the processes a person gets: `dockitchen start --no-browser` as a child (its server, the bundled
Postgres, the job workers) with HOME and DOCKITCHEN_HOME in a fresh folder, and Chromium through Playwright. Then the
test checks that the publish really happened (the page on the server's /site/, the Markdown file in the workspace's
site/posts/, the document's state, its step history) and that SIGTERM stops `start` and leaves no process behind.

Two variants, both marked `e2e` (`pytest -m e2e`):
- `fake`: the fake model, on every CI run. It answers by who asks (the writer, each reviewer, the meta-reviewer) from a
  rules file, through the `sitecustomize.py` hook tests/app/test_done_when.py also uses: a job runs its reviewers side by
  side and every `dockitchen` process reads $WRITER_FAKE_RESPONSES from the top, so an ordered list cannot serve this
  flow. The writer's answer changes before Rebuild, so the published page must carry the rebuilt text; the rebuilt
  draft leaves a `[story needed: ...]` slot, as a real one may, so the slot path below runs on every CI run too.
- `real-model`: a local pre-release check, never in CI and never with a key in a file: run only with
  DOCKITCHEN_E2E_REAL=1, on a machine where Claude Code is installed and signed in. The setup screen's "Use Claude Code"
  picks it, as a person does; HOME stays the real one so the `claude` the jobs run finds its sign-in. A real draft may
  leave a `[story needed: ...]` slot, which Publish refuses: the test then deletes the slot by hand in the canvas,
  rebuilds and publishes, and says so in its output. CONTRIBUTING.md (How releases are cut) has the command.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from dockitchen import portable

from .test_actions_page import confirm, settled, start_job
from .test_doc_page import canvas

pytestmark = [pytest.mark.e2e,
              pytest.mark.skipif(portable.WINDOWS, reason="POSIX signals; the Windows preview runs start's own tests")]

REAL_ENV = "DOCKITCHEN_E2E_REAL"
PROMPT = ("Why every small team should keep a decision log that anyone can read. "
          "Say what goes in an entry and how to start one this week.")
COMMENT = "Say who owns each decision."
LINK = re.compile(r"Open this link to sign in \(it works once\): (http://127\.0\.0\.1:(\d+)/signin/launch\?t=\S+)")
SLOT = re.compile(r"\[(?:story needed|stories needed|need(?:ed)?\b|tk\b|todo\b|tbd\b|placeholder\b)[^\]]*\]", re.I)

# ---- the fake model ----

FIRST = ("<text># Keep a decision log\n\n"
         "Small teams forget why they chose what they chose. A decision log fixes that in a few minutes a week.\n\n"
         "Each entry says what was decided, who decided it, and why the other options lost.\n\n"
         "Keep the log in one shared file that anyone can search.\n\n"
         "Start with the next decision your team makes this week.\n</text>")
FAKE_SLOT = "[story needed: a team that found an old decision in its log]"   # as a real draft may leave one
REBUILT_SENTENCE = "The rebuilt log names the owner of every decision in its first line."
REBUILT = ("<text># Keep a decision log\n\n"
           "Small teams forget why they chose what they chose. A decision log fixes that in a few minutes a week.\n\n"
           f"Each entry says what was decided, who decided it, and why the other options lost. {REBUILT_SENTENCE}\n\n"
           f"Keep the log in one shared file that anyone can search, next to the code it is about. {FAKE_SLOT}\n\n"
           "Start with the next decision your team makes this week.\n</text>")
REVIEW_EDITOR = "<text>1. [high] \"fixes that\" is vague: say what the log fixes.\n2. [low] Cut \"a few minutes\".</text>"
REVIEW_READER = "<text>1. [medium] Say who owns each decision.\n2. [low] Give one example entry.</text>"
META = ("## Apply\n1. [editor 1] Say what the log fixes.\n## Rejected\n- [reader 1]: the brief does not ask for it.\n"
        "- [reader 2]: too long for a short post.\n- [editor 2]: a matter of taste.\n")
HOOK = """import json, os
_f = os.environ.get("WRITER_E2E_MODEL")
if _f:
    from dockitchen.backends import Completion, fake
    from dockitchen.backends import env as _benv     # the server hands its jobs this hook (the worker env is scrubbed)
    _real = _benv.tuning
    _benv.tuning = lambda environ=os.environ: {**_real(environ), **{
        k: os.environ[k] for k in ("PYTHONPATH",) if k in os.environ}}
    def complete(self, system, user, model, read_dirs=None):
        rules = json.load(open(_f, encoding="utf-8"))
        text = next((t for where, needle, t in rules if needle in (system if where == "system" else user)), rules[-1][2])
        self.calls.append((system, user, model))
        return Completion(text=text, model=model, input_tokens=0, output_tokens=0, duration_s=0, command=["fake"])
    fake.FakeBackend.complete = complete
"""


def _rules(writer: str) -> list:
    return [["system", "# Reviewer: the editor", REVIEW_EDITOR], ["system", "# Reviewer: the reader", REVIEW_READER],
            ["system", "# Meta-reviewer", META], ["user", "", writer]]


# ---- dockitchen start ----

class Started:
    """`dockitchen start --no-browser` running: its process, the sign-in link, the port, everything it printed."""

    def __init__(self, base: Path, env: dict):
        self.home = base / "DocKitchen"
        self.ws = self.home / "workspace"
        self.out: list[str] = []
        self.proc = subprocess.Popen([sys.executable, "-m", "dockitchen", "start", "--no-browser"], cwd=base, env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, encoding="utf-8", start_new_session=True)
        self.link, self.port = "", 0
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                raise AssertionError(f"dockitchen start exited {self.proc.wait()}:\n{''.join(self.out)}")
            self.out.append(line)
            m = LINK.search(line)
            if m:
                self.link, self.port = m.group(1), int(m.group(2))
            if line.strip() == "Press Ctrl-C to stop it.":
                break
        else:
            self.kill()
            raise AssertionError("dockitchen start printed no sign-in link:\n" + "".join(self.out))
        assert self.link, self.out
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=lambda: self.out.extend(iter(self.proc.stdout.readline, "")), daemon=True).start()

    def kill(self) -> None:
        if self.proc.poll() is None:
            portable.kill_group(self.proc)
            self.proc.wait(timeout=30)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _real_path() -> str:
    """PATH without conftest's fake `claude` and `codex` (its "fakebin" folders), so the real-model run reaches the
    real Claude Code."""
    return os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep) if "fakebin" not in Path(d).name)


def _real_home() -> str:
    import pwd
    return pwd.getpwuid(os.getuid()).pw_dir


def _start(tmp_path: Path, model: str) -> Started:
    """A fresh DOCKITCHEN_HOME with its server.yaml written ahead, only to give it a free port (start's own range is
    shared with tests/test_start_cmd.py) and, for the fake model, the `models:` block (the setup screen offers only real
    ones). Then `dockitchen start --no-browser`, in an environment without the knobs this test run set for itself."""
    from dockitchen import start_cmd
    home = tmp_path / "DocKitchen"
    state = start_cmd.state_dir_for(home)
    home.mkdir()
    state.mkdir(mode=0o700)
    config = start_cmd.config_text(home, state, _free_port())
    env = dict(os.environ)
    for k in list(env):         # conftest's WRITER_AUTO_REVIEW=0 and friends, its trust pass, a shell's workspace
        if k.startswith(("WRITER_", "DOCKITCHEN_")) or k in ("ANTHROPIC_API_KEY", "PYTHONPATH"):
            env.pop(k)
    env.update({"DOCKITCHEN_HOME": str(home), "PYTHONUNBUFFERED": "1", "DOCKITCHEN_PORTS_DIR": str(tmp_path / "ports"),
                "XDG_CONFIG_HOME": str(tmp_path / "config"), "DOCKITCHEN_CACHE": str(tmp_path / "cache")})
    if model == "fake":
        (tmp_path / "home").mkdir()
        env.update({"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home")})
        config += "models: {backend: fake}\n"
        hook = tmp_path / "hook"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(HOOK, encoding="utf-8")
        (tmp_path / "responses.json").write_text("[]")
        (tmp_path / "model.json").write_text(json.dumps(_rules(FIRST)))
        env.update({"WRITER_FAKE_RESPONSES": str(tmp_path / "responses.json"),
                    "WRITER_E2E_MODEL": str(tmp_path / "model.json"), "PYTHONPATH": str(hook)})
    else:
        env.update({"HOME": _real_home(),       # Claude Code's own sign-in; DocKitchen's files stay in tmp_path
                    "PATH": _real_path()})      # and the real `claude`, not conftest's fake one
    (home / "server.yaml").write_text(config)
    (home / "server.yaml").chmod(0o600)
    return Started(tmp_path, env)


def _stop(srv: Started) -> tuple[int, list]:
    """SIGTERM to `start`, as `kill` does; it must exit within 30 s. Returns its exit code and what is still running
    of the processes it had (the server, its Postgres, any worker)."""
    import psutil
    try:
        tree = psutil.Process(srv.proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        tree = []
    assert tree, "start had no child processes"
    srv.proc.send_signal(signal.SIGTERM)
    try:
        code = srv.proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        srv.kill()
        raise AssertionError("dockitchen start did not stop within 30 s of SIGTERM:\n" + "".join(srv.out[-40:]))
    _, alive = psutil.wait_procs(tree, timeout=10)
    left = [(p.pid, p.name()) for p in alive if p.is_running()]
    for p in alive:
        p.kill()
    return code, left


# ---- the browser ----

def _jobs(page) -> list[dict]:
    return page.evaluate("() => DK.api('/api/jobs').then((r) => r.jobs)")


def _wait_job(page, doc: str, job: str, timeout: float) -> dict:
    """Job `job` on `doc` has finished, done, and the page knows it."""
    deadline = time.monotonic() + timeout
    while True:
        row = next((r for r in _jobs(page) if r["job"] == job), None)
        if row and row["status"] not in ("running", "queued"):
            assert row["status"] == "done", row
            break
        assert time.monotonic() < deadline, f"job {job} on {doc} did not finish: {row}"
        time.sleep(0.5)
    page.wait_for_function("(d) => !(DK.jobs && DK.jobs.running && DK.jobs.running(d))", arg=doc, timeout=60000)
    page.wait_for_timeout(1500)            # the watcher polls each second: let its refreshes start, then land
    settled(page)
    return row


def _state(page, doc: str, what: str = "") -> dict:
    return page.evaluate("(p) => DK.api(p)", f"/api/docs/{doc}{what}")


def _sign_in(page, srv: Started, model: str) -> None:
    page.dk_allowed.add(srv.url)
    page.goto(srv.link)
    page.wait_for_selector("html[data-dk-ready]")
    if model == "real-model":               # the setup screen: the user picks Claude Code
        assert page.url.endswith("/setup"), page.url
        page.locator('#main .sk-card[data-provider="claude-code"]').get_by_role("button", name="Use Claude Code").click()
        page.wait_for_url("**/new?first=1", timeout=120000)
        page.wait_for_selector("html[data-dk-ready]")
    assert page.url == f"{srv.url}/new?first=1", page.url


def _write_it(page, srv: Started, timeout: float) -> str:
    """The first page: type the prompt, press Write it; wait for the job (draft, reviews, meta-review, its apply)."""
    page.wait_for_selector("#main[data-new-drawn]")
    assert page.locator("h1").inner_text() == "What do you want to write about?"
    page.locator("#nd-first-box").fill(PROMPT)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/templates/short-post/start"),
                              timeout=60000) as resp:
        page.get_by_role("button", name="Write it").click()
    started = resp.value.json()
    assert resp.value.status == 200 and started.get("job"), started
    doc = started["doc"]
    page.wait_for_url(f"{srv.url}/docs/{doc}")
    canvas(page)
    _wait_job(page, doc, started["job"], timeout)
    return doc


def _rebuild(page, doc: str, timeout: float) -> dict:
    before = _state(page, doc)["last_step"]["id"]
    f = canvas(page)
    page.click("#c-rb")
    c = confirm(f)
    assert c["title"] == "Rebuild with these changes?" and c["go"] == "Rebuild now", c
    _wait_job(page, doc, start_job(page, f, "#c-cfgo"), timeout)
    st = _state(page, doc)
    assert st["last_step"]["id"] != before, st
    return st


def _open_latest(page, doc: str):
    f = canvas(page)
    last = _state(page, doc)["last_step"]["id"]
    assert f.evaluate("(s) => DKCanvas.open(s)", last), last
    f.wait_for_function("(s) => DKCanvas.current().step === s", arg=last, timeout=30000)
    f.wait_for_selector("#insp.open p.blk[data-pid]")
    settled(page)
    return f


def _comment(page, doc: str, text: str) -> None:
    """A comment on the latest draft's second paragraph, from the text panel's Comment button."""
    f = _open_latest(page, doc)
    para = f.locator("#insp p.blk[data-pid]").nth(1)
    para.hover()
    f.locator("button.pcm:not([hidden])").first.click()      # the one Comment button, beside the hovered paragraph
    f.fill(".cform textarea", text)
    f.click(".cform button[type=submit]")
    f.wait_for_selector(f"#insp .cm p:has-text({json.dumps(text)})")
    page.wait_for_function("() => /^Rebuild \\(1 change\\)/.test(document.querySelector('#c-rb').textContent)")
    settled(page)


def _open_publish(page):
    page.wait_for_selector("#c-pub:not([hidden])")
    page.click("#c-pub")
    page.wait_for_selector(".pubpanel .pubopt")
    box = page.locator(".pubpanel")
    my = box.locator(".pubopt", has=page.locator('input[value="local-site"]'))
    assert my.locator("b").inner_text().startswith("My site")
    my.locator("input").check()
    return box


def _slot_problem(page, doc: str) -> list[str]:
    """The failed checks of My site that are about an open slot."""
    info = _state(page, doc, "/publish")
    mine = next(d for d in info["destinations"] if d["name"] == "local-site")
    return [c["text"] for c in mine["checks"] if not c["ok"] and re.search(r"slot|story needed", c["text"], re.I)]


def _delete_slots_by_hand(page, doc: str, timeout: float) -> int:
    """What a person does when Publish says a slot is open: in the latest draft's text panel, take each `[...]` slot out
    of its paragraph by hand, then Rebuild (a hand edit is no model call). Returns how many paragraphs changed."""
    f = _open_latest(page, doc)
    n = 0
    for p in f.locator("#insp p.blk.ed").all():
        text = p.inner_text()
        if not SLOT.search(text):
            continue
        n += 1
        p.click()
        page.keyboard.press("ControlOrMeta+A")
        page.keyboard.type(re.sub(r"\s{2,}", " ", SLOT.sub("", text)).strip())
        page.keyboard.press("Escape")
    assert n, "Publish reported an open slot, but no paragraph of the latest draft shows one"
    page.wait_for_function("() => /^Rebuild \\(\\d+ changes?\\)/.test(document.querySelector('#c-rb').textContent)")
    _rebuild(page, doc, timeout)
    return n


def _publish(page, srv: Started, doc: str, log: list[str], timeout: float) -> str:
    """Publish, My site, Publish, Yes, publish: the page opens in a new tab once the publish job is done."""
    box = _open_publish(page)
    slots = _slot_problem(page, doc)
    if slots:
        page.keyboard.press("Escape")
        if page.locator(".pubpanel").count() and page.locator(".pubpanel").is_visible():
            page.locator(".pubpanel").get_by_role("button", name="Close").click()
        n = _delete_slots_by_hand(page, doc, timeout)
        log.append(f"Publish refused an open slot ({'; '.join(slots)}): deleted it by hand in {n} paragraph(s), "
                   "rebuilt, then published")
        box = _open_publish(page)
        assert not _slot_problem(page, doc)
    box.locator(".pubgo").click()
    with page.expect_popup(timeout=60000) as popped:
        box.get_by_role("button", name="Yes, publish").click()
    tab = popped.value
    tab.wait_for_url("**/site/posts/*/", timeout=timeout * 1000)
    url = tab.url
    tab.close()
    page.wait_for_selector(".pubconfirm .pubopen", timeout=60000)
    assert all(r["status"] not in ("running", "queued") for r in _jobs(page) if r.get("doc") == doc)
    return url


def _steps(ws: Path, doc: str) -> list[dict]:
    import yaml
    out = []
    for f in sorted((ws / "docs" / doc / "recipe" / "steps").glob("*.md")):
        text = f.read_text(encoding="utf-8")
        if text.startswith("---\n"):
            out.append(yaml.safe_load(text.split("---\n", 2)[1]) or {})
    return out


def _plain(html: str) -> str:
    import html as h
    return " ".join(h.unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _a_sentence(markdown: str) -> str:
    """A plain sentence of the body (no heading, marker, link, emphasis or code), to look for on the page."""
    body = re.sub(r"^#.*$", "", re.sub(r"<!--.*?-->", "", markdown, flags=re.S), flags=re.M)   # re.S here ate the rest
    for s in re.split(r"(?<=[.!?])\s+", " ".join(body.split())):
        if len(s) > 40 and not re.search(r"[\[\]*_`<>|]", s):
            return s
    raise AssertionError(f"no plain sentence in the final text:\n{markdown}")


# ---- the tests ----

@pytest.fixture
def model(request):
    if request.param == "real-model":
        if os.environ.get(REAL_ENV) != "1":
            pytest.skip(f"the real-model run is a local pre-release check: {REAL_ENV}=1 runs it "
                        "(Claude Code installed and signed in; CONTRIBUTING.md)")
        if not shutil.which("claude", path=_real_path()):
            pytest.skip("the real-model run needs Claude Code (`claude`) on PATH, signed in")
    return request.param


@pytest.mark.timeout(1800)
@pytest.mark.parametrize("model", ["fake", pytest.param("real-model", marks=pytest.mark.real_model)], indirect=True)
def test_new_user_writes_reviews_rebuilds_and_publishes(page, tmp_path, model):
    t0 = time.monotonic()
    timeout = 120 if model == "fake" else 900          # one job: a real model writes, reviews and applies
    log: list[str] = []
    srv = _start(tmp_path, model)
    stopped = False
    try:
        # 1. the one-time sign-in link that `start` printed; on a real model, the setup screen first
        _sign_in(page, srv, model)

        # 2. the first page: a prompt, Write it; the draft, two reviewers, the meta-reviewer and its picks applied
        doc = _write_it(page, srv, timeout)
        st = _state(page, doc)
        assert st["key"] == "draft" and st["last_step"]["label"].endswith("Apply review points"), st
        log.append(f"Write it made {doc}: {st['last_step']['label']}")

        # 3. a comment on the draft, then Rebuild (a model call; the fake writer now answers with the rebuilt text)
        if model == "fake":
            (tmp_path / "model.json").write_text(json.dumps(_rules(REBUILT)))
        _comment(page, doc, COMMENT)
        st = _rebuild(page, doc, timeout)
        log.append(f"Rebuild made {st['last_step']['label']}")

        # 4. Publish to My site (on a real model, an open slot is first deleted by hand)
        url = _publish(page, srv, doc, log, timeout)
        assert url == f"{srv.url}/site/posts/{doc}/"

        # 5. it really published: the page, the file on disk, the state, the history
        final = (srv.ws / "docs" / doc / "current.md").read_text(encoding="utf-8")
        sentence = REBUILT_SENTENCE if model == "fake" else _a_sentence(final)
        assert sentence in final
        r = page.request.get(url)
        assert r.status == 200, r.status
        assert sentence in _plain(r.text()), (sentence, r.text()[:2000])
        assert not SLOT.search(_plain(r.text())), "an open slot reached the live page"
        if model == "fake":
            assert any(line.startswith("Publish refused an open slot") for line in log), log
        md = sorted((srv.ws / "site" / "posts").rglob("*.md"))
        assert [p for p in md if sentence in " ".join(p.read_text(encoding="utf-8").split())], md
        state = _state(page, doc, "/state")
        assert state["key"] == "published" and state["published"]["target"] == "local-site", state
        actions = [s.get("action") for s in _steps(srv.ws, doc)]
        assert {"draft", "review", "apply-review", "publish"} <= set(actions), actions

        # 6. SIGTERM: start stops the server, the server its Postgres; nothing is left running
        code, left = _stop(srv)
        stopped = True
        assert code == 0, "".join(srv.out[-40:])
        assert not left, f"left running after SIGTERM: {left}"
    finally:
        if not stopped:
            srv.kill()
        print(f"\nend-to-end ({model}) took {time.monotonic() - t0:.0f} s")
        for line in log:
            print("  " + line)


def test_a_skipped_point_can_be_switched_on_after_write_it(page, tmp_path):
    srv = _start(tmp_path, "fake")
    try:
        _sign_in(page, srv, "fake")
        doc = _write_it(page, srv, 120)
        f = canvas(page)
        # the review is folded into the history once its picks are applied: unfold it, open the meta-reviewer's picks
        f.evaluate("() => { const b = document.getElementById('histbtn');"
                   " if (!b.hidden && b.getAttribute('aria-pressed') === 'true') b.click(); }")
        card = f.locator('.card[data-id$="-pick"]').last
        card.focus()
        page.keyboard.press("Enter")
        f.wait_for_selector("#insp.open input[type=checkbox]", state="attached")
        on = f.locator('#insp input[type=checkbox][aria-label$="reader point 1"]').first     # skipped by the meta
        on.wait_for(state="attached", timeout=10000)
        assert not on.is_checked()
        assert on.is_enabled(), f.locator("#insp").inner_text()[:600]
        on.check()
        page.wait_for_function("() => /^Rebuild \\(2 picks\\)/.test(document.querySelector('#c-rb').textContent)")
        # Rebuild: one more apply step, from the review, with exactly the person's list, recorded as theirs
        auto = _state(page, doc)["last_step"]["id"]
        st = _rebuild(page, doc, 120)
        steps = {s["id"]: s for s in _steps(srv.ws, doc)}
        mine, meta = steps[st["last_step"]["id"]], steps[auto]
        assert mine["action"] == "apply-review" and mine["after"] == meta["after"] == mine["from_review"], (mine, meta)
        assert sorted(mine["picks"]) == ["editor 1", "reader 1"] and "meta_review" not in mine, mine
    finally:
        _stop(srv)
