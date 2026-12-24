"""0.6.2: agents never publish live. A publish nobody confirmed (an agent running the command line, with no terminal to
ask on and no app button behind it) makes a draft only; asking for a live one (`draft: false`), sending to a
destination that cannot hold a draft, or changing a post that is live is refused with a message that says a person
must do it from the app. Taking a live post down needs a person too. A person is the app's button (its jobs carry
`live_gate.ENV`) or a yes at the terminal's prompt. One test per path; the server's paths (MCP, the app) are in
tests/server/test_agents_never_publish_live.py."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest
import yaml

import json_cases as jc
from dockitchen import live_gate, portable

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX paths in the page checks")

AGENT = {live_gate.ENV: ""}             # what an agent has: no person marker (and no terminal: stdin is a pipe)
PERSON = {live_gate.ENV: "1"}           # what the app's button gives its job


def run(f, env: dict, *argv) -> tuple[int, dict, str]:
    full = {**os.environ, **f.env, **env}
    for k in (*jc.UNSET, *(k for k, v in env.items() if v == "")):
        full.pop(k, None)
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv, "--json"], cwd=f.root, env=full,
                       capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    lines = p.stdout.strip().splitlines()
    try:
        obj = json.loads(lines[-1]) if lines else {}
    except ValueError:
        obj = {}
    return p.returncode, obj, p.stdout + p.stderr


@pytest.fixture
def ws(tmp_path):
    """jc's workspace with a `web` destination (the bundled website publisher, `draft: "false"` in its file as a
    queue destination's would be) and `page` (the bundled file publisher, which cannot hold a draft)."""
    f = jc.build(tmp_path / "w")
    (f.root / "site").mkdir()
    dests = f.root / "org" / "destinations"
    (dests / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "local", "how": "website",
         "settings": {"date": "2026-12-20", "draft": "false"}}))
    (dests / "webq.yaml").write_text(yaml.safe_dump(
        {"name": "webq", "label": "Web queue", "runs": "server-queue", "how": "website",
         "settings": {"date": "2026-12-20"}}))
    jc.add_page_destination(f)
    return f


def page(f) -> str:
    """The page the website publish wrote (its path from published.json)."""
    return (f.root / published(f)["website"]["path"]).read_text()


def published(f) -> dict:
    p = f.docs / jc.DOC / "published.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def front(text: str) -> dict:
    return yaml.safe_load(text.split("---\n", 2)[1])


# ---- `dockitchen publish <doc> --to <destination>` (the CLI path an agent runs from the skill)

def test_cli_publish_by_an_agent_makes_a_draft(ws):
    code, obj, text = run(ws, AGENT, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    assert front(page(ws))["draft"] is True                      # on the site's disk, left out of the build
    rec = published(ws)["website"]
    assert rec["draft"] is True
    assert obj["record"]["draft"] is True and "person" in obj["record"]["note"]
    assert "draft" in text and "Publish box" in text


def test_cli_publish_live_by_an_agent_is_refused(ws):
    code, obj, text = run(ws, AGENT, "publish", jc.DOC, "--to", "web", "--set", "draft=false")
    assert code == 2, text
    assert live_gate.LIVE_REFUSED in text
    assert not (ws.root / "site" / "pages" / f"{jc.DOC}.md").exists()
    assert published(ws) == {}


def test_cli_publish_by_an_agent_to_a_destination_without_drafts_is_refused(ws):
    code, obj, text = run(ws, AGENT, "publish", jc.DOC, "--to", "page")
    assert code == 2, text
    assert "cannot hold a draft" in text and "Publish box" in text
    assert not (ws.root / "out" / f"{jc.DOC}.md").exists()


def test_cli_publish_by_an_agent_never_changes_a_live_post(ws):
    code, _, text = run(ws, PERSON, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    live = page(ws)
    assert "draft" not in front(live)
    code, _, text = run(ws, AGENT, "publish", jc.DOC, "--to", "web")
    assert code == 2, text
    assert "is live" in text and "Publish box" in text
    assert page(ws) == live                                         # the live post is as the person left it


def test_cli_publish_by_a_person_in_the_app_goes_live(ws):
    code, obj, text = run(ws, PERSON, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    assert "draft" not in front(page(ws))
    assert "draft" not in published(ws)["website"]


# ---- `dockitchen publish <doc> <step>`: a publish step added by hand (`add ... publish --set draft=false`)

def test_cli_publish_step_by_an_agent_is_a_draft_whatever_the_step_says(ws):
    code, added, text = run(ws, AGENT, "add", jc.DOC, "publish", "--publisher", "website", "--set", "draft=false",
                            "--set", "date=2026-12-20")
    assert code == 0, text
    code, _, text = run(ws, AGENT, "publish", jc.DOC, added["step"])
    assert code == 0, text
    assert front(page(ws))["draft"] is True
    assert published(ws)["website"]["draft"] is True


def test_cli_publish_step_by_an_agent_to_a_destination_without_drafts_is_refused(ws):
    code, added, text = run(ws, AGENT, "add", jc.DOC, "publish", "--publisher", "file", "--set", "path=out/{slug}.md")
    assert code == 0, text
    code, _, text = run(ws, AGENT, "publish", jc.DOC, added["step"])
    assert code == 2 and "cannot hold a draft" in text, text
    assert not (ws.root / "out" / f"{jc.DOC}.md").exists()


# ---- the git queue: `publish-queue request`, then `publish --pending` / `publish-queue process`

def test_queue_request_for_live_by_an_agent_is_refused(ws):
    code, _, text = run(ws, AGENT, "publish-queue", "request", jc.DOC, "webq", "--set", "draft=false")
    assert code != 0 and live_gate.LIVE_REFUSED in text, text
    assert not list((ws.docs / jc.DOC / "publish_requests").glob("*webq.yaml"))


def test_queue_request_by_an_agent_publishes_a_draft(ws):
    code, _, text = run(ws, AGENT, "publish-queue", "request", jc.DOC, "webq")
    assert code == 0, text
    req = yaml.safe_load(next((ws.docs / jc.DOC / "publish_requests").glob("*webq.yaml")).read_text())
    assert not req.get("asked_by_person")
    code, out, text = run(ws, PERSON, "publish-queue", "process")       # whoever runs the queue: the request decides
    assert code == 0, text
    assert front(page(ws))["draft"] is True


def test_queue_request_by_a_person_publishes_live_when_the_queue_runs(ws):
    code, _, text = run(ws, PERSON, "publish-queue", "request", jc.DOC, "webq")
    assert code == 0, text
    req = yaml.safe_load(next((ws.docs / jc.DOC / "publish_requests").glob("*webq.yaml")).read_text())
    assert req["asked_by_person"] is True
    code, _, text = run(ws, AGENT, "publish-queue", "process")           # a GitHub Action: no person, no terminal
    assert code == 0, text
    assert "draft" not in front(page(ws))


# ---- `dockitchen unpublish`

def test_cli_unpublish_of_a_live_post_by_an_agent_is_refused(ws):
    code, _, text = run(ws, PERSON, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    code, _, text = run(ws, AGENT, "unpublish", jc.DOC, "--from", "web")
    assert code == 2, text
    assert live_gate.UNPUBLISH_REFUSED in text
    assert "draft" not in front(page(ws))                           # still live
    assert "unpublished" not in published(ws)["website"]


def test_cli_unpublish_of_a_draft_by_an_agent_works(ws):
    code, _, text = run(ws, AGENT, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    code, _, text = run(ws, AGENT, "unpublish", jc.DOC, "--from", "web")
    assert code == 0, text
    assert published(ws)["website"]["unpublished"]


def test_cli_unpublish_of_a_live_post_by_a_person_works(ws):
    run(ws, PERSON, "publish", jc.DOC, "--to", "web")
    code, _, text = run(ws, PERSON, "unpublish", jc.DOC, "--from", "web")
    assert code == 0, text
    assert front(page(ws))["draft"] is True


# ---- the terminal prompt: a person at a terminal answers it; nothing else can

class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_a_person_at_a_terminal_says_yes(monkeypatch):
    monkeypatch.delenv(live_gate.ENV, raising=False)
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    monkeypatch.delenv("DOCKITCHEN_SERVER_JOB", raising=False)
    monkeypatch.setattr(sys, "stdin", _Tty("y\n"))
    monkeypatch.setattr(sys, "stderr", _Tty())
    assert live_gate.person("Publish alpha live to Web?") is True
    assert "Publish alpha live to Web?" in sys.stderr.getvalue()


def test_no_at_the_prompt_is_not_a_person(monkeypatch):
    monkeypatch.delenv(live_gate.ENV, raising=False)
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    monkeypatch.delenv("DOCKITCHEN_SERVER_JOB", raising=False)
    monkeypatch.setattr(sys, "stdin", _Tty("\n"))
    monkeypatch.setattr(sys, "stderr", _Tty())
    assert live_gate.person("Publish?") is False


def test_no_terminal_means_no_prompt(monkeypatch):
    monkeypatch.delenv(live_gate.ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))           # a pipe: an agent could write the yes
    monkeypatch.setattr(sys, "stderr", _Tty())
    assert live_gate.person("Publish?") is False


def test_a_server_never_prompts(monkeypatch):
    """`serve` in a terminal: a job it runs for MCP must not ask whoever watches the server's terminal."""
    monkeypatch.delenv(live_gate.ENV, raising=False)
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.setattr(sys, "stdin", _Tty("y\n"))
    monkeypatch.setattr(sys, "stderr", _Tty())
    assert live_gate.person("Publish?") is False


# ---- replay, loop and rebuild never run a publish step

def test_replay_never_runs_a_publish_step(ws):
    """A replay (and so a loop's and a branch's, which replay) plans and runs every step but a publish."""
    code, added, text = run(ws, AGENT, "add", jc.DOC, "publish", "--publisher", "website", "--set", "date=2026-12-20")
    assert code == 0, text
    code, plan, text = run(ws, AGENT, "replay", jc.DOC, "seed")
    assert code == 0 and added["step"] not in plan["steps"], text
    code, _, text = run(ws, AGENT, "replay", jc.DOC, added["step"], "--yes")
    assert code == 0 and "nothing to replay" in text, text
    assert not (ws.root / "site" / "pages" / f"{jc.DOC}.md").exists()


def test_running_a_publish_step_as_a_model_step_is_refused(ws):
    code, added, text = run(ws, AGENT, "add", jc.DOC, "publish", "--publisher", "website", "--set", "date=2026-12-20")
    assert code == 0, text
    code, _, text = run(ws, AGENT, "run", jc.DOC, added["step"])
    assert code == 2 and "publish step" in text, text
    assert not (ws.root / "site" / "pages" / f"{jc.DOC}.md").exists()


# ---- a version's live page (0.6.2 review): the main trail's draft never lands on it, whatever slug it names

def _live_version_page(f, slug: str) -> str:
    """A version `short` publishing as `slug`, live on the site (its page has no `draft`)."""
    hf = f.docs / jc.DOC / "heads.yaml"
    data = yaml.safe_load(hf.read_text()) if hf.is_file() else {}
    data.setdefault("heads", {})["short"] = {"step": "s009", "label": "Short", "slug": slug, "trail": ["s009"]}
    hf.write_text(yaml.safe_dump(data))
    p = f.root / "site" / "pages" / f"{slug}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    text = f"---\ntitle: Short\ndate: 2026-12-20\ndoc: {jc.DOC}\n---\n\nThe live short version.\n"
    p.write_text(text)
    return text


def test_main_trail_publish_under_a_versions_slug_is_refused(ws):
    live = _live_version_page(ws, "alpha-short")
    code, _, text = run(ws, AGENT, "publish", jc.DOC, "--to", "web", "--set", "slug=alpha-short")
    assert code != 0, text
    assert "the Short version's" in text
    assert (ws.root / "site" / "pages" / "alpha-short.md").read_text() == live


def test_agent_draft_over_a_live_page_is_refused_by_the_gate(ws):
    page_text = _live_version_page(ws, "alpha-short")
    hf = ws.docs / jc.DOC / "heads.yaml"
    data = yaml.safe_load(hf.read_text())
    data["heads"].pop("short")                      # no version claims the slug: only the page shows it is live
    hf.write_text(yaml.safe_dump(data))
    code, _, text = run(ws, AGENT, "publish", jc.DOC, "--to", "web", "--set", "slug=alpha-short")
    assert code == 2, text
    assert "is live" in text and "Publish box" in text
    assert (ws.root / "site" / "pages" / "alpha-short.md").read_text() == page_text


def test_agent_may_replace_its_own_draft_page(ws):
    assert run(ws, AGENT, "publish", jc.DOC, "--to", "web")[0] == 0
    code, _, text = run(ws, AGENT, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    assert front(page(ws))["draft"] is True


def test_the_gate_sees_a_live_page_before_queueing(ws, monkeypatch):
    _live_version_page(ws, "alpha-short")
    monkeypatch.chdir(ws.root)
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    resolved = {"slug": "alpha-short", "date": "2026-12-20"}
    assert live_gate.live_page("website", None, resolved) == "site/pages/alpha-short.md"
    assert live_gate.agent_problem(jc.DOC, "web", "Web", "website", {}, resolved) == live_gate.live_post("Web")
    assert live_gate.live_page("website", None, {"slug": "nothing-here"}) is None
