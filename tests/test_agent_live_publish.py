"""Agents and live publishing on a laptop or in CI. A command with no terminal and no app button behind it is an agent.

0.6.5 (the default): an agent's publish goes up as its settings say, `draft: false` included, over a live post and to a
destination that cannot hold a draft; it may take a live post down; and the publish record names the agent, the person
it acted for and the step. An explicit `draft: true` still makes a draft.

With `publish: agents_live: false` (the workspace file, or a server's config through its workers' environment), 0.6.2's
gate, unchanged: a publish nobody confirmed makes a draft only; asking for a live one (`draft: false`), sending to a
destination that cannot hold a draft, or changing a post that is live is refused with a message that says a person
must do it from the app. Taking a live post down needs a person too. A person is the app's button (its jobs carry
`live_gate.ENV`) or a yes at the terminal's prompt. One test per path; the server's paths (MCP, the app) are in
tests/server/test_agent_live_publish.py."""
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

AGENT = {live_gate.ENV: "", live_gate.ENV_LIVE: "", live_gate.AGENT_ENV: "", live_gate.AGENT_FOR_ENV: "",
         "GIT_AUTHOR_NAME": ""}  # what an agent has: no person marker (and no terminal: stdin is a pipe)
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


def _workspace(tmp_path, agents_live: bool):
    f = jc.build(tmp_path / "w")
    if not agents_live:
        wf = f.root / "dockitchen.workspace.yaml"
        wf.write_text(yaml.safe_dump({**(yaml.safe_load(wf.read_text()) or {}), "publish": {"agents_live": False}}))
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


@pytest.fixture
def ws(tmp_path):
    """0.6.2's gate: jc's workspace with `publish: agents_live: false`, a `web` destination (the bundled website
    publisher, `draft: "false"` in its file as a queue destination's would be) and `page` (the bundled file publisher,
    which cannot hold a draft)."""
    return _workspace(tmp_path, agents_live=False)


@pytest.fixture
def on(tmp_path):
    """The same workspace with no `publish:` key: agents may publish live (0.6.5)."""
    return _workspace(tmp_path, agents_live=True)


def page(f) -> str:
    """The page the website publish wrote (its path from published.json)."""
    return (f.root / published(f)["website"]["path"]).read_text()


def published(f) -> dict:
    p = f.docs / jc.DOC / "published.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def front(text: str) -> dict:
    return yaml.safe_load(text.split("---\n", 2)[1])


# ======== `publish: agents_live: false`: 0.6.2's gate, exactly as it was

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


# ======== 0.6.5, the default: agents publish live, and the record says who

def test_cli_publish_by_an_agent_goes_live_and_records_it(on):
    code, obj, text = run(on, AGENT, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    assert "draft" not in front(page(on))                       # on the site
    rec = published(on)["website"]
    assert "draft" not in rec
    assert rec["agent"] == {"name": "cli-agent", "for": "pat", "step": rec["step"]}
    assert "draft" not in text and "Publish box" not in text


def test_cli_publish_by_an_agent_may_ask_for_draft_false(on):
    code, _, text = run(on, AGENT, "publish", jc.DOC, "--to", "web", "--set", "draft=false")
    assert code == 0, text
    assert "draft" not in front(page(on))


def test_cli_draft_true_by_an_agent_is_still_a_draft(on):
    code, obj, text = run(on, AGENT, "publish", jc.DOC, "--to", "web", "--set", "draft=true")
    assert code == 0, text
    assert front(page(on))["draft"] is True
    assert published(on)["website"]["draft"] is True
    assert "note" not in obj["record"]                          # its own settings asked: no "only a person" note


def test_cli_publish_by_an_agent_to_a_destination_without_drafts(on):
    code, _, text = run(on, AGENT, "publish", jc.DOC, "--to", "page")
    assert code == 0, text
    assert (on.root / "out" / f"{jc.DOC}.md").is_file()


def test_cli_publish_by_an_agent_may_change_a_live_post(on):
    assert run(on, PERSON, "publish", jc.DOC, "--to", "web")[0] == 0
    assert "agent" not in published(on)["website"]              # a person's publish names no agent
    code, _, text = run(on, AGENT, "publish", jc.DOC, "--to", "web", "--set", "description=Changed by the agent")
    assert code == 0, text
    assert "draft" not in front(page(on)) and front(page(on))["description"] == "Changed by the agent"
    assert published(on)["website"]["agent"]["name"] == "cli-agent"


def test_cli_publish_step_by_an_agent_goes_as_the_step_says(on):
    code, added, text = run(on, AGENT, "add", jc.DOC, "publish", "--publisher", "website", "--set", "draft=false",
                            "--set", "date=2026-12-20")
    assert code == 0, text
    code, _, text = run(on, AGENT, "publish", jc.DOC, added["step"])
    assert code == 0, text
    assert "draft" not in front(page(on))
    assert published(on)["website"]["agent"] == {"name": "cli-agent", "for": "pat", "step": added["step"]}


def test_cli_unpublish_of_a_live_post_by_an_agent_works_and_records_it(on):
    assert run(on, PERSON, "publish", jc.DOC, "--to", "web")[0] == 0
    code, _, text = run(on, AGENT, "unpublish", jc.DOC, "--from", "web")
    assert code == 0, text
    assert front(page(on))["draft"] is True                     # off the site
    rec = published(on)["website"]
    assert rec["unpublished"]["agent"] == {"name": "cli-agent", "for": "pat", "step": rec["step"]}


def test_cli_unpublish_by_a_person_records_no_agent(on):
    assert run(on, AGENT, "publish", jc.DOC, "--to", "web")[0] == 0
    code, _, text = run(on, PERSON, "unpublish", jc.DOC, "--from", "web")
    assert code == 0, text
    assert "agent" not in published(on)["website"]["unpublished"]


def test_queue_request_by_an_agent_publishes_live_and_names_the_agent(on):
    code, _, text = run(on, AGENT, "publish-queue", "request", jc.DOC, "webq", "--set", "draft=false")
    assert code == 0, text
    req = yaml.safe_load(next((on.docs / jc.DOC / "publish_requests").glob("*webq.yaml")).read_text())
    assert not req.get("asked_by_person")
    assert req["asked_by_agent"] == {"name": "cli-agent", "for": req["requested_by"] or "pat"}
    code, _, text = run(on, AGENT, "publish-queue", "process")          # a GitHub Action runs the queue
    assert code == 0, text
    assert "draft" not in front(page(on))
    rec = published(on)["website"]
    assert rec["agent"]["name"] == "cli-agent" and rec["agent"]["for"] == req["asked_by_agent"]["for"]


def test_queue_request_by_a_person_names_no_agent(on):
    code, _, text = run(on, PERSON, "publish-queue", "request", jc.DOC, "webq")
    assert code == 0, text
    req = yaml.safe_load(next((on.docs / jc.DOC / "publish_requests").glob("*webq.yaml")).read_text())
    assert req["asked_by_person"] is True and "asked_by_agent" not in req
    assert run(on, AGENT, "publish-queue", "process")[0] == 0
    assert "agent" not in published(on)["website"]


def test_the_history_says_by_whom_via_agent(on, monkeypatch):
    assert run(on, AGENT, "publish", jc.DOC, "--to", "web")[0] == 0
    assert run(on, AGENT, "unpublish", jc.DOC, "--from", "web")[0] == 0
    monkeypatch.chdir(on.root)
    for k, v in on.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    from dockitchen.app import bridge
    from dockitchen.app.api import publish as publish_api
    workspace._load.cache_clear()
    monkeypatch.setattr(bridge, "_root", on.root.resolve())
    rows = [r for r in publish_api._history(jc.DOC) if not r["pending"]]      # jc's fixture has a pending request
    assert [r.get("who") for r in rows] == ["by pat via agent", "by pat via agent"]
    assert rows[0]["unpublished"] is True


# ---- the off switch, in both places; the stricter wins

def test_the_server_switch_reaches_a_command(on):
    """A server hands `publish: agents_live: false` to its workers as live_gate.ENV_LIVE."""
    code, _, text = run(on, {**AGENT, live_gate.ENV_LIVE: "0"}, "publish", jc.DOC, "--to", "web", "--set",
                        "draft=false")
    assert code == 2 and live_gate.LIVE_REFUSED in text, text


def test_the_workspace_switch_wins_over_a_server_yes(ws):
    code, _, text = run(ws, {**AGENT, live_gate.ENV_LIVE: "1"}, "publish", jc.DOC, "--to", "web", "--set",
                        "draft=false")
    assert code == 2 and live_gate.LIVE_REFUSED in text, text


@pytest.mark.parametrize("env, file, want", [
    (None, None, True), ("1", None, True), ("0", None, False), (None, False, False), (None, True, True),
    ("1", False, False), ("0", True, False), ("1", True, True)])
def test_agents_live_the_stricter_wins(tmp_path, monkeypatch, env, file, want):
    f = jc.build(tmp_path / "w")
    if file is not None:
        wf = f.root / "dockitchen.workspace.yaml"
        wf.write_text(yaml.safe_dump({**(yaml.safe_load(wf.read_text()) or {}), "publish": {"agents_live": file}}))
    monkeypatch.chdir(f.root)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    if env is None:
        monkeypatch.delenv(live_gate.ENV_LIVE, raising=False)
    else:
        monkeypatch.setenv(live_gate.ENV_LIVE, env)
    from dockitchen import workspace
    workspace._load.cache_clear()
    assert live_gate.agents_live() is want


@pytest.mark.parametrize("value", ["no", 0, "false", None])
def test_the_workspace_switch_must_be_true_or_false(tmp_path, value):
    from dockitchen import workspace
    with pytest.raises(workspace.WorkspaceError, match="agents_live must be true or false"):
        workspace._from_mapping(tmp_path, {"publish": {"agents_live": value}})
    with pytest.raises(workspace.WorkspaceError, match="unknown keys"):
        workspace._from_mapping(tmp_path, {"publish": {"agents": False}})


def test_the_server_config_switch(tmp_path):
    from dockitchen.server import config
    assert config._publish(None).agents_live is True
    assert config._publish({"agents_live": False}).agents_live is False
    with pytest.raises(ValueError, match="agents_live must be true or false"):
        config._publish({"agents_live": "off"})
    cfg = config.ServerConfig(state_dir=tmp_path, workspace=tmp_path, publish=config.PublishSetting(agents_live=False))
    assert config.publish_env(cfg)[live_gate.ENV_LIVE] == "0"
    cfg = config.ServerConfig(state_dir=tmp_path, workspace=tmp_path)
    assert config.publish_env(cfg)[live_gate.ENV_LIVE] == "1"


def test_with_agents_live_a_terminal_is_asked_and_no_agent_is_recorded(monkeypatch):
    """A person at a terminal typed the command: 0.7 (decision A) asks them before a live publish; a yes publishes,
    and no agent is recorded."""
    monkeypatch.delenv(live_gate.ENV, raising=False)
    monkeypatch.delenv(live_gate.ENV_LIVE, raising=False)
    monkeypatch.delenv(live_gate.AGENT_ENV, raising=False)
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    monkeypatch.delenv("DOCKITCHEN_SERVER_JOB", raising=False)
    monkeypatch.setattr(live_gate, "agents_live", lambda: True)
    monkeypatch.delenv(live_gate.YES_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", _Tty("y\n"))
    monkeypatch.setattr(sys, "stderr", _Tty())
    assert live_gate.check("alpha", "web", "Web", "website", {"draft": "false"}, {"draft": "false"}, "Publish?")
    assert sys.stderr.getvalue() == "Publish? [y/N] "
    assert live_gate.agent() is None


# ---- 0.6.5 review fixes

@pytest.mark.parametrize("text", ['publish:\n  agents_live: "false"\n', "publish: [unclosed\n", "- a list\n"])
def test_a_workspace_file_that_does_not_load_turns_the_switch_off(tmp_path, monkeypatch, text):
    """workspace.current() swallows a WorkspaceError and answers None; the switch must not read that as on."""
    f = jc.build(tmp_path / "w")
    (f.root / "dockitchen.workspace.yaml").write_text(text)
    monkeypatch.chdir(f.root)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(live_gate.ENV_LIVE, raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    assert live_gate.agents_live() is False


def test_the_switch_reads_the_workspace_file_fresh(tmp_path, monkeypatch):
    f = jc.build(tmp_path / "w")
    monkeypatch.chdir(f.root)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(live_gate.ENV_LIVE, raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    assert live_gate.agents_live() is True
    wf = f.root / "dockitchen.workspace.yaml"
    wf.write_text(yaml.safe_dump({**(yaml.safe_load(wf.read_text()) or {}), "publish": {"agents_live": False}}))
    assert live_gate.agents_live() is False                     # no cache_clear: a long-running server sees it


def test_cli_draft_by_an_agent_over_a_live_post_is_refused(on):
    """A draft over a live post takes it off the site; an agent uses unpublish for that (recorded as a takedown)."""
    assert run(on, PERSON, "publish", jc.DOC, "--to", "web")[0] == 0
    code, _, text = run(on, AGENT, "publish", jc.DOC, "--to", "web", "--set", "draft=true")
    assert code == 2 and "use unpublish" in text, text
    assert "draft" not in front(page(on)) and "agent" not in published(on)["website"]
    assert run(on, PERSON, "publish", jc.DOC, "--to", "web", "--set", "draft=true")[0] == 0      # a person may


def test_cli_agent_may_replace_its_own_draft_with_the_switch_on(on):
    assert run(on, AGENT, "publish", jc.DOC, "--to", "web", "--set", "draft=true")[0] == 0
    code, _, text = run(on, AGENT, "publish", jc.DOC, "--to", "web", "--set", "draft=true")
    assert code == 0, text


# -- 0.7, decision A: a person at a terminal is asked again before a live publish or a live takedown ----------------

def test_a_person_at_a_terminal_is_asked_before_a_live_publish(monkeypatch):
    from dockitchen import live_gate
    for v in (live_gate.ENV, live_gate.AGENT_ENV, live_gate.YES_ENV, live_gate.ENV_LIVE):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(live_gate, "agents_live", lambda: True)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: True)
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: False)
    asked = []
    monkeypatch.setattr(live_gate, "ask", lambda q: asked.append(q) or False)
    with pytest.raises(live_gate.Refused, match="you answered no"):
        live_gate.check("alpha", "web", "Web", "website", None, {}, "Publish alpha live to Web?")
    assert asked == ["Publish alpha live to Web?"]
    monkeypatch.setattr(live_gate, "ask", lambda q: asked.append(q) or True)
    assert live_gate.check("alpha", "web", "Web", "website", None, {}, "Publish alpha live to Web?") is True
    asked.clear()           # a draft over nothing live: no question
    assert live_gate.check("alpha", "web", "Web", "website", None, {"draft": "true"}, "q") is True and asked == []
    monkeypatch.setattr(live_gate, "ask", lambda q: pytest.fail("--yes answers it"))
    monkeypatch.setenv(live_gate.YES_ENV, "1")
    assert live_gate.check("alpha", "web", "Web", "website", None, {}, "q") is True
    monkeypatch.delenv(live_gate.YES_ENV)
    monkeypatch.setenv(live_gate.AGENT_ENV, "mcp")         # an agent with a terminal is not a person: not asked
    assert live_gate.check("alpha", "web", "Web", "website", None, {}, "q") is True
    monkeypatch.delenv(live_gate.AGENT_ENV)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)     # no terminal: an agent, live as 0.6.5 allows
    assert live_gate.check("alpha", "web", "Web", "website", None, {}, "q") is True


def test_a_person_at_a_terminal_is_asked_before_a_live_takedown(monkeypatch):
    from dockitchen import live_gate, unpublish
    for v in (live_gate.ENV, live_gate.AGENT_ENV, live_gate.YES_ENV, live_gate.ENV_LIVE):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(live_gate, "agents_live", lambda: True)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: True)
    asked = []
    monkeypatch.setattr(live_gate, "ask", lambda q: asked.append(q) or False)
    with pytest.raises(unpublish.Refused, match="you answered no"):
        unpublish._person_for_a_live_post("alpha", "Web", [{"path": "p"}])
    assert asked == ["Take alpha off Web? It is live there."]
    unpublish._person_for_a_live_post("alpha", "Web", [{"draft": True}])        # a draft: never asked
    monkeypatch.setenv(live_gate.YES_ENV, "1")
    unpublish._person_for_a_live_post("alpha", "Web", [{"path": "p"}])
    monkeypatch.delenv(live_gate.YES_ENV)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)
    unpublish._person_for_a_live_post("alpha", "Web", [{"path": "p"}])           # an agent with no terminal: allowed
    assert len(asked) == 1


def test_publish_and_unpublish_take_yes():
    from dockitchen.engine import cli as ecli
    ap = ecli._parser()
    assert ap.parse_args(["publish", "alpha", "--to", "web", "--yes"]).yes is True
    assert ap.parse_args(["unpublish", "alpha", "--from", "web", "--yes"]).yes is True
