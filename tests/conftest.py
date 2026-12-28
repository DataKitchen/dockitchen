import os
from pathlib import Path

import pytest
import yaml

# A command with no terminal counts as an agent (dockitchen/live_gate.py): its publish records the agent, and with
# `publish: agents_live: false` it makes drafts only. The suite's publishes stand for a person's (the app's button
# sets this for its jobs); the tests of the agent's path take it away (tests/test_agent_live_publish.py). Set at import, so session fixtures that publish see it too.
os.environ.setdefault("DOCKITCHEN_PERSON_ASKED", "1")
# Under systemd a server's stop waits up to 60 s for its running jobs (0.7.1). Should a CI runner look like systemd,
# the suite's servers, stopped with jobs still running, wait 3 s. tests/server/test_shutdown.py sets its own.
os.environ.setdefault("DOCKITCHEN_STOP_JOBS_S", "3")

# The Welcome screen (Task 48d) opens over the first page a new account loads, which would cover every browser test's
# page, so the test servers are configured `welcome: false` (tests/server/harness.py, tests/app/browser.py,
# tests/serve_proc.py); the welcome's own tests start theirs with `welcome=True`.


# CI on Windows sets PYTEST_HANG_DUMPS to a folder: a test still running after HANG_DUMP_AFTER_S has every thread's
# stack written to <folder>/<xdist worker>.txt, before pytest-timeout ends the worker (its own dump is lost there).
HANG_DUMP_AFTER_S = 240


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    folder = os.environ.get("PYTEST_HANG_DUMPS")
    if not folder:
        yield
        return
    import faulthandler
    Path(folder).mkdir(parents=True, exist_ok=True)
    with (Path(folder) / f"{os.environ.get('PYTEST_XDIST_WORKER', 'main')}.txt").open("a", encoding="utf-8") as fh:
        fh.write(f"=== {item.nodeid}\n")
        fh.flush()
        faulthandler.dump_traceback_later(HANG_DUMP_AFTER_S, file=fh)
        try:
            yield
        finally:
            faulthandler.cancel_dump_traceback_later()


@pytest.fixture(autouse=True)
def _no_outside_workspace(monkeypatch):
    """A test never picks up a workspace or a documents folder from the shell that runs pytest."""
    monkeypatch.delenv("DOCKITCHEN_WORKSPACE", raising=False)
    monkeypatch.delenv("WRITER_DOCS", raising=False)


@pytest.fixture(autouse=True)
def _no_real_user_config(monkeypatch, tmp_path_factory):
    """A test never reads or writes the real ~/.config/dockitchen/config.yaml."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))         # Path.home() and ~ on Windows
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("DOCKITCHEN_CACHE", str(home / ".cache" / "dockitchen"))   # org packs: never the real cache
    monkeypatch.setenv("DOCKITCHEN_PUBLIC_INDEX", "off")      # 0.7 (P12): search never reaches the real index
    monkeypatch.delenv("DOCKITCHEN_PACKS_STATE", raising=False)   # a server a fixture started leaves its own there


@pytest.fixture(autouse=True)
def _server_flag_does_not_leak():
    """`server.prepare()` sets DOCKITCHEN_SERVER=1 for the process; under it the backends ignore a person's user config,
    so a test that called it must not change the next test's backend resolution on the same worker."""
    names = ("DOCKITCHEN_SERVER", "DOCKITCHEN_SINGLE_USER")     # 0.7: a single-user server's mark (human_review.py)
    before = {k: os.environ.get(k) for k in names}
    yield
    for k, v in before.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(autouse=True)
def _no_plugin_allowlist(monkeypatch):
    """`server.prepare()` puts the server's plugin allowlist in the process environment (DOCKITCHEN_PLUGINS_ALLOW); a
    server a module or session fixture started leaves it there, and it would block every later test's installed
    plugins. Each test starts without it (a test that wants one sets it), and gets the old value back after."""
    monkeypatch.delenv("DOCKITCHEN_PLUGINS_ALLOW", raising=False)


@pytest.fixture
def tmp_workspace(monkeypatch, tmp_path):
    """make(**keys) writes dockitchen.workspace.yaml with these keys in a fresh folder, points
    DOCKITCHEN_WORKSPACE at it and returns the folder."""
    from dockitchen.workspace import FILE
    n = 0

    def make(**keys):
        nonlocal n
        n += 1
        root = tmp_path / f"ws{n}"
        root.mkdir()
        (root / FILE).write_text(yaml.safe_dump(keys) if keys else "")
        monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
        return root
    return make


@pytest.fixture
def tmp_doc(monkeypatch, tmp_path):
    from dockitchen.engine.config import doc_paths
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    name = "demo"
    p = doc_paths(name)
    p.steps_dir.mkdir(parents=True)
    p.code_dir.mkdir(parents=True)
    p.seed.write_text("# Seed\n")
    return name


@pytest.fixture(autouse=True)
def _no_auto_review(monkeypatch):
    """Tests drive each step themselves; the review round after a draft (cli._review_after_draft) is tested on its own."""
    monkeypatch.setenv("WRITER_AUTO_REVIEW", "0")


@pytest.fixture(autouse=True)
def _templates_optional(monkeypatch):
    """Most engine tests build documents without a template; test_templates.py turns the requirement back on."""
    monkeypatch.setenv("WRITER_REQUIRE_TEMPLATE", "0")


@pytest.fixture(autouse=True)
def _no_template_steps(monkeypatch):
    """The template's steps after a draft (images in the Playwright venv, design review, GEO) are tested on their own."""
    monkeypatch.setenv("WRITER_TEMPLATE_STEPS", "0")


@pytest.fixture
def template_ws(monkeypatch, tmp_path):
    """A git workspace in tmp for the template commands (Step 2.1, Task 11): docs/ with personas, a destination, the
    `post` template (title and audience inputs, one revise step, panel [editor]) and the `notes` template (a `sources`
    input), the fake backend, DOCKITCHEN_USER chris. Returns {"root", "docs", "responses"}: write a JSON list to
    `responses` for the model calls."""
    import json
    import os
    import subprocess
    from pathlib import Path
    from dockitchen.workspace import FILE
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("DOCKITCHEN_REQUESTED_BY", raising=False)
    monkeypatch.delenv("GIT_DIR", raising=False)
    root = tmp_path / "ws"
    docs = root / "docs"
    (docs / "personas" / "writers" / "house").mkdir(parents=True)
    (docs / "personas" / "writers" / "house" / "SKILL.md").write_text("house voice\n")
    (docs / "personas" / "reviewers").mkdir(parents=True)
    (docs / "personas" / "reviewers" / "editor.md").write_text("an editor\n")
    (docs / "destinations").mkdir()
    (docs / "destinations" / "site.yaml").write_text(yaml.safe_dump(
        {"name": "site", "label": "Site", "runs": "site_draft", "how": "a file", "requires": ["section:faq"]}))
    t = docs / "templates"
    (t / "post").mkdir(parents=True)
    (t / "schema.json").write_text(json.dumps({"type": "object", "$defs": {"destination": {"type": "object"}}}))
    (t / "post" / "template.yaml").write_text(yaml.safe_dump({
        "name": "post", "label": "Post", "description": "a post", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Title", "required": True}, {"key": "audience", "label": "Reader"}],
        "brief": "brief.md", "shape": {"required": ["section:faq"]},
        "steps": [{"id": "tidy", "label": "Tidy", "action": "revise", "body": "tidy.md", "calls": 1}],
        "review": {"panel": ["editor"]}, "destinations": ["site"]}, sort_keys=False))
    (t / "post" / "brief.md").write_text("# {title}\n\nA post for {audience}.\n")
    (t / "post" / "tidy.md").write_text("Tidy the post.\n")
    (t / "notes").mkdir()
    (t / "notes" / "template.yaml").write_text(yaml.safe_dump({
        "name": "notes", "label": "Notes", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "sources", "label": "Sources", "type": "text", "required": True}],
        "brief": "brief.md"}, sort_keys=False))
    (t / "notes" / "brief.md").write_text("Notes from the sources.\n")
    (root / FILE).write_text("")
    (root / ".gitignore").write_text(".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "start")):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    responses = tmp_path / "responses.json"
    responses.write_text("[]")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("WRITER_DOCS", str(docs))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    return {"root": root, "docs": docs, "responses": responses}


# -- the engine tests (moved from the first workspace, Step 2.2a Task 10): a neutral workspace and shared fixtures ---

ENGINE_WORKSPACE = {
    "defaults": {"voice": "writers/acme-writer", "meta_review": {"persona": "judges/meta-reviewer",
                                                                 "model": "claude-opus-5-5"}},
    "publish_labels": {"site_draft": "Acme blog", "site_draft:main": "Acme blog", "site_draft:health": "Health blog",
                       "site_answer": "Acme answer", "site_answer:data-teams": "Acme answer",
                       "site_answer:health": "Health answer", "gdoc": "Google Doc"},
    "reviewer_labels": {"skeptical-data-engineer": "engineer", "data-leader-buyer": "buyer", "writing-editor": "editor",
                        "commercial-health-reviewer": "health", "design-reviewer": "design"},
    "title_words": {"dq": "DQ", "ai": "AI", "cli": "CLI", "dbt": "dbt", "vs": "vs", "acme": "Acme"},
    "audiences": {"health": {"seed": r"audience:\s*`?health|\bfor health\.acme\.io|health\.acme\.io only",
                             "match": {"site": "health", "audience": "health"}, "name_prefix": "health-",
                             "reviewers": ["commercial-health-reviewer"]}},
    "legacy_kinds": {
        "published": [{"when": {"site": "health", "kind": "blog"}, "target": "health-blog"},
                      {"when": {"site": "health", "kind": "answer"}, "target": "health-answer"},
                      {"when": {"kind": "blog"}, "target": "acme-blog"},
                      {"when": {"kind": "answer"}, "target": "acme-answer"}],
        "flags": {"answer": r"/answers/|\banswer page\b"},
        "rows": [{"when": ["health", "answer"], "label": "Health answer", "target": "health-answer"},
                 {"when": ["health"], "label": "Health blog", "target": "health-blog"},
                 {"when": ["answer"], "label": "Answer", "target": "acme-answer"},
                 {"when": [], "label": "Blog", "target": "acme-blog"}]},
    "include_labels": {"acme": "Acme house rules", "health": "Health rules", "health-meta": "Health priorities"},
    "kind_accent": "^Health",
    "publisher_kinds": {"site_draft": "blog", "site_answer": "answer"},
    "voice_references": ["references/true-stories.md"],
    # website publishers by name (a stub: the tests that need these names only ask whether a step is a site publish)
    "publishers": {n: str(Path(__file__).resolve().parent / "fixtures" / "orgpack" / "publishers" / "site_draft.py")
                   for n in ("site_draft", "site_answer")},
}


def pytest_configure(config):
    config.addinivalue_line("markers", "new_ids: run with the real step and run ids (no old-style ids pin)")
    config.addinivalue_line("markers", "slow: builds a wheel and virtualenvs and runs real servers (runs by default; "
                                       "deselect with -m 'not slow')")
    config.addinivalue_line("markers", "trust_gate: run with the trust gate on (no DOCKITCHEN_TRUST=all)")
    config.addinivalue_line("markers", "e2e: a new user's whole path against a real `dockitchen start` "
                                       "(tests/app/test_e2e_publish.py); select with -m e2e")
    config.addinivalue_line("markers", "real_model: calls a real model (needs DOCKITCHEN_E2E_ANTHROPIC_KEY, else skipped)")
    config.addinivalue_line("markers", "docker_services: runs a service in Docker, such as a local WordPress "
                                       "(needs DOCKITCHEN_E2E_DOCKER=1 and Docker, else skipped)")
    config.addinivalue_line("markers", "old_release: installs an earlier DocKitchen release from PyPI into a temporary "
                                       "virtualenv (needs DOCKITCHEN_E2E_OLD_RELEASE=1, uv and the network, else skipped)")
    config.addinivalue_line("markers", "perf: times a real `dockitchen serve` against thresholds (tests/perf); not "
                                       "collected unless asked for: -m perf, a path in tests/perf, or DOCKITCHEN_PERF=1")


# ---- 0.7.1: the perf tests (tests/perf) run only when asked for, before a release; never in the default run ----

PERF_DIR = Path(__file__).resolve().parent / "perf"


def pytest_addoption(parser):
    parser.addoption("--perf-report", default=os.environ.get("DOCKITCHEN_PERF_REPORT") or None, metavar="PATH",
                     help="the perf tests write their numbers to this JSON file (also $DOCKITCHEN_PERF_REPORT)")


def _perf_asked(config) -> bool:
    if os.environ.get("DOCKITCHEN_PERF") == "1" or "perf" in (config.getoption("markexpr", "") or ""):
        return True
    for arg in config.args:
        p = Path(str(arg).split("::", 1)[0])
        p = (p if p.is_absolute() else Path(config.invocation_params.dir) / p).resolve()
        if p == PERF_DIR or PERF_DIR in p.parents:
            return True
    return False


def pytest_ignore_collect(collection_path, config):
    p = Path(collection_path)
    if (p == PERF_DIR or PERF_DIR in p.parents) and not _perf_asked(config):
        return True
    return None


@pytest.fixture(autouse=True)
def _trust_all(request, monkeypatch):
    """Tests run workspace code without asking (DOCKITCHEN_TRUST=all, as CI does), unless marked `trust_gate`; no
    test reads a trust file from the shell. The approvals store is under the test's own HOME."""
    from dockitchen import trust
    monkeypatch.delenv(trust.ENV_FILE, raising=False)
    if request.node.get_closest_marker("trust_gate"):
        monkeypatch.delenv(trust.ENV, raising=False)
    else:
        monkeypatch.setenv(trust.ENV, "all")
    monkeypatch.setattr(trust, "_warned", False)
    monkeypatch.setattr(trust, "_checked", {})


@pytest.fixture
def engine_env(request, monkeypatch, tmp_path_factory):
    """For the engine tests: a neutral workspace (ENGINE_WORKSPACE: the `acme` writer as the default voice, a `health`
    audience with its reviewer, labels) as $DOCKITCHEN_WORKSPACE, and, unless the test is marked `new_ids`, the old
    `s001` / `001` ids. Step 2.1 gave steps `s<yymmddHHMMSS>-<user>` and runs `<n>-<user>-<stamp>`; these tests were
    written against the old sequence and check other behaviour, so new steps are numbered after the document's
    highest old id and new runs after the step's highest run (the new ids are tested in test_ids.py)."""
    from dockitchen import workspace
    from dockitchen.workspace import FILE
    root = tmp_path_factory.mktemp("engine-ws")
    (root / FILE).write_text(yaml.safe_dump(ENGINE_WORKSPACE, sort_keys=False))
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    workspace._load.cache_clear()
    if not request.node.get_closest_marker("new_ids"):
        from dockitchen.engine import ids

        def step_id(doc, user=None, now=None):
            nums = [k[1] for k in map(ids.order_key, ids._taken(doc)) if k[0] == 0]
            return f"s{max(nums, default=0) + 1:03d}"

        def run_id(doc, step_id, user=None, now=None):
            from dockitchen.engine.config import doc_paths
            runs = doc_paths(doc).build / step_id / "runs"
            nums = [ids.run_number(p.name) for p in runs.iterdir() if p.is_dir()] if runs.is_dir() else []
            return f"{max(nums, default=0) + 1:03d}"

        monkeypatch.setattr(ids, "new_step_id", step_id)
        monkeypatch.setattr(ids, "new_run_id", run_id)
    yield root
    workspace._load.cache_clear()


@pytest.fixture
def doc(tmp_doc, tmp_path):
    """`demo` with the neutral personas in its sandbox and one committed draft run (s001) of SAMPLE."""
    import shutil
    from engine_helpers import PERSONAS, SAMPLE, add
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import set_current
    from dockitchen.engine.store import commit_run, new_run
    shutil.copytree(PERSONAS, tmp_path / "personas")
    doc_paths(tmp_doc).state_file.write_text(
        "default_model: claude-sonnet-5-5\njudge_model: claude-opus-5-5\n")
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(SAMPLE)
    commit_run(tmp_doc, "s001", run, {})
    set_current(tmp_doc, "s001")
    return tmp_doc


@pytest.fixture
def cli(monkeypatch, tmp_path, capsys):
    """call(*args, responses_list=None) runs the CLI in a $WRITER_DOCS sandbox with the neutral personas and the fake
    backend answering from responses_list; returns (exit code, output)."""
    import json
    import shutil
    from engine_helpers import PERSONAS
    from dockitchen.engine.cli import main
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    shutil.copytree(PERSONAS, tmp_path / "personas")
    responses = tmp_path / "responses.json"

    def call(*args, responses_list=None):
        responses.write_text(json.dumps(responses_list or []))
        monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
        capsys.readouterr()
        code = main([str(a) for a in args])
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


@pytest.fixture
def sap(monkeypatch, tmp_path):
    """A fake Sapling sender: the overall score falls by `step` for every fake apply in the text.
    `calls` holds the texts it was sent. Short sample text is allowed (min_chars 10)."""
    import re
    from engine_helpers import FIX
    from dockitchen.engine import sapling
    f = tmp_path / "personas" / "reviewers" / "sapling.md"
    f.write_text(re.sub(r"min_chars: \d+", "min_chars: 10", f.read_text()))
    monkeypatch.setenv("SAPLING_API_KEY", "test-key")
    state = {"start": 0.9, "step": 0.2, "scores": None, "calls": []}

    def post(text, key, url, timeout=60):
        state["calls"].append(text)
        n = text.count(FIX)
        score = state["scores"][n] if state["scores"] else round(state["start"] - state["step"] * n, 4)
        return {"score": score, "ai_fraction": 0.5, "verdict": "mixed", "low_confidence": False,
                "sentence_scores": [{"sentence": "Your partner's CSV arrived broken", "score": 0.95,
                                     "start": 0, "end": 30}]}

    monkeypatch.setattr(sapling, "_post", post)
    return state


@pytest.fixture
def picks(monkeypatch):
    """meta_review.pick stand-in: picks PICK unless state["empty"] is set."""
    from engine_helpers import PICK
    from dockitchen import meta_review
    state = {"empty": False, "n": 0}

    def pick(d, s, backend=None):
        state["n"] += 1
        return ([] if state["empty"] else list(PICK)), "decision.md"

    monkeypatch.setattr(meta_review, "pick", pick)
    return state


@pytest.fixture(autouse=True)
def _no_real_keychain(monkeypatch):
    """A test never reads or writes the real OS keychain: `import keyring` fails unless a test injects a fake."""
    import sys
    monkeypatch.setitem(sys.modules, "keyring", None)


@pytest.fixture(autouse=True)
def _fake_cli_tools(monkeypatch, tmp_path_factory):
    """A test never runs a real `claude` or `codex`: fake ones are first on PATH (git, uv and the rest still resolve).
    They answer --version and fail loudly for anything else. A test needing them missing or old sets PATH itself."""
    import os
    from fakecli import make_cli
    bindir = tmp_path_factory.mktemp("fakebin")
    for name, version in (("claude", "2.1.346 (Claude Code)"), ("codex", "codex-cli 9.9.9")):
        make_cli(bindir, name, "import sys\n"
                 f"if sys.argv[1:] == ['--version']:\n    print({version!r})\n    sys.exit(0)\n"
                 f"sys.stderr.write('real {name} must not run in tests: ' + ' '.join(sys.argv[1:]))\n"
                 "sys.exit(99)\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")


TEST_HOOK_PREFIXES = ("JOB_TEST_", "JOBS_TEST_", "SYNC_TEST_", "JOBS_PANEL_", "FAKE_")


@pytest.fixture(autouse=True)
def _workers_see_test_hooks(monkeypatch):
    """Job workers get an allowlisted environment (Task 8). Tests that plant a sitecustomize hook on PYTHONPATH
    and steer it with their own variables pass those through too; production passes none of them."""
    from dockitchen.backends import env as backend_env
    real = backend_env.tuning
    monkeypatch.setattr(backend_env, "tuning", lambda environ=None: {
        **real(*([environ] if environ is not None else [])),
        **{k: v for k, v in os.environ.items() if k == "PYTHONPATH" or k.startswith(TEST_HOOK_PREFIXES)}})


@pytest.fixture(autouse=True)
def _no_model_credential_check(monkeypatch):
    """D1a: housekeeping checks the server's model credential with one real call (claude -p); never in a test. The
    check's own tests call settings_models.credential_problem with fakes."""
    from dockitchen.server import settings_models
    monkeypatch.setattr(settings_models, "check_model_credential", lambda *a, **k: None)


# ---- 0.6.2: no test server outlives the run (tests/reaper.py) ----

def pytest_sessionstart(session):
    if os.name == "nt" or hasattr(session.config, "workerinput"):     # once per run, on the controller
        return
    import reaper
    for line in reaper.reap_orphans():
        print(f"\nstopped a server an earlier test run left: {line}")


def pytest_sessionfinish(session, exitstatus):
    if os.name == "nt":
        return
    import reaper
    factory = getattr(session.config, "_tmp_path_factory", None)
    base = getattr(factory, "_basetemp", None) if factory is not None else None
    left = reaper.reap_session(base)
    if left:
        print("\nstopped what the tests left running:\n  " + "\n  ".join(left))
