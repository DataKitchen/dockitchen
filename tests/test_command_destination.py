"""Step 2.6 M2 Task 37: `runs: claude-session` is retired; a `command` destination takes a `secret` (PUBLISH_* only)
from the environment, and refuses cleanly, naming the variable, when it is not set."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from dockitchen import publish_queue, trust
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.document import Document
from dockitchen.publishers.command import CommandDestination
from engine_helpers import SAMPLE

ROOT = Path(__file__).resolve().parents[1]
DUMP = "import json, os, sys; print(json.dumps(sorted(os.environ)))"


def _dest(template_ws, name, **fields):
    body = {"name": name, "label": name.title(), "runs": "server-queue", "how": "command", **fields}
    (template_ws["docs"] / "destinations" / f"{name}.yaml").write_text(yaml.safe_dump(body, sort_keys=False))


def _publish(settings: dict):
    return CommandDestination().publish(Document.parse(SAMPLE), settings)


@pytest.fixture
def approved(monkeypatch):
    monkeypatch.setenv(trust.ENV, "all")


def test_no_claude_session_destination_left():
    allowed = {ROOT / "src" / "dockitchen" / "publish_queue.py"}       # the RETIRED message
    hits = []
    for top in ("src", "skills"):
        for p in (ROOT / top).rglob("*"):
            if p.is_file() and p not in allowed and p.suffix not in (".pyc", ".png", ".ico", ".woff2"):
                try:
                    if "claude-session" in p.read_text():
                        hits.append(str(p.relative_to(ROOT)))
                except UnicodeDecodeError:
                    pass
    assert hits == []
    assert publish_queue.RETIRED.startswith("runs: claude-session was retired")


def test_claude_session_destination_refused(template_ws):
    _dest(template_ws, "social", runs="claude-session", how="file", settings={"path": "out/x.md"})
    with pytest.raises(tl.TemplateError) as e:
        tl.load_destination("social")
    assert publish_queue.RETIRED in str(e.value)


def test_command_destination_gets_only_its_publish_secret(approved, monkeypatch):
    monkeypatch.setenv("PUBLISH_A", "value-a")
    monkeypatch.setenv("PUBLISH_B", "value-b")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-model")
    r = _publish({"argv": [sys.executable, "-c", DUMP], "secret": "PUBLISH_A"})
    names = r.record["stdout"]
    assert "PUBLISH_A" in names and "PUBLISH_B" not in names and "ANTHROPIC_API_KEY" not in names
    r = _publish({"argv": [sys.executable, "-c", "import os; print(os.environ['PUBLISH_A'], os.environ['PUBLISH_B'])"],
                  "secret": ["PUBLISH_A", "PUBLISH_B"]})
    assert r.record["stdout"] == "value-a value-b"


def test_command_secret_must_be_publish_prefixed(template_ws):
    assert CommandDestination().validate({"argv": ["true"], "secret": "ANTHROPIC_API_KEY"})
    assert CommandDestination().validate({"argv": ["true"], "secret": ["PUBLISH_OK", "HOME"]})
    assert CommandDestination().validate({"argv": ["true"], "secret": ""})
    assert not CommandDestination().validate({"argv": ["true"], "secret": "PUBLISH_OK"})
    _dest(template_ws, "greedy", settings={"argv": ["true"], "secret": "ANTHROPIC_API_KEY"})
    with pytest.raises(tl.TemplateError) as e:
        tl.load_destination("greedy")
    assert "PUBLISH_" in str(e.value)


def test_missing_secret_refuses_before_running_and_prints_no_value(approved, monkeypatch, tmp_path):
    monkeypatch.delenv("PUBLISH_SOCIAL_TOKEN", raising=False)
    monkeypatch.setenv("PUBLISH_OTHER", "do-not-print-me")
    canary = tmp_path / "canary"
    with pytest.raises(ValueError) as e:
        _publish({"argv": ["touch", str(canary)], "secret": ["PUBLISH_OTHER", "PUBLISH_SOCIAL_TOKEN"]})
    assert "PUBLISH_SOCIAL_TOKEN" in str(e.value) and "do-not-print-me" not in str(e.value)
    assert not canary.exists()
    monkeypatch.setenv("PUBLISH_SOCIAL_TOKEN", "now-set")            # the variable arrives: no code change needed
    _publish({"argv": ["touch", str(canary)], "secret": ["PUBLISH_OTHER", "PUBLISH_SOCIAL_TOKEN"]})
    assert canary.exists()


def test_server_hands_a_worker_the_secrets_a_command_names(template_ws, monkeypatch):
    from dockitchen.server.executor import Executor
    monkeypatch.setenv("PUBLISH_A", "a")
    monkeypatch.setenv("PUBLISH_B", "b")
    monkeypatch.setenv("SERVER_ONLY", "x")
    _dest(template_ws, "multi", settings={"argv": ["true"], "secret": ["PUBLISH_A", "SERVER_ONLY"]})
    job = {"calls": [["publish", "d", "s001", "--to=multi"]]}
    assert Executor._destination_secrets(None, job) == {}           # a bad name makes the destination refuse to load
    _dest(template_ws, "multi", settings={"argv": ["true"], "secret": ["PUBLISH_A", "PUBLISH_B"]})
    assert Executor._destination_secrets(None, job) == {"PUBLISH_A": "a", "PUBLISH_B": "b"}


def test_retired_destination_does_not_break_listings_and_is_refused_at_publish(template_ws):
    _dest(template_ws, "old", runs="claude-session", how="file", settings={"path": "out/x.md"})
    _dest(template_ws, "fine", runs="server-queue", how="command", settings={"argv": ["true"]})
    assert "fine" in publish_queue.targets() and "old" not in publish_queue.targets()      # the others still load
    with pytest.raises(tl.RetiredDestination) as e:
        tl.load_destination("old")
    assert "claude-session is gone; change it to command, see docs" in str(e.value)
    with pytest.raises(tl.TemplateError):
        publish_queue._destination("old")              # a publish aimed at it is refused
    from dockitchen import flow_canvas
    names = [d["name"] for d in flow_canvas._destination_choices()]
    assert "fine" in names and "old" not in names


def test_command_gets_the_servers_interpreter(approved):
    r = _publish({"argv": [sys.executable, "-c", "import os; print(os.environ['DOCKITCHEN_PYTHON'])"]})
    assert r.record["stdout"] == sys.executable


def test_workspace_reference_documents_team_documents():
    text = (ROOT / "docs" / "reference" / "workspace-file.md").read_text()
    assert "### `team_documents`" in text


def _sha(settings):
    return trust.command_destination_item(settings["argv"], settings).sha256


def test_approval_covers_the_secret_names_and_the_scripts_it_runs(template_ws, monkeypatch):
    monkeypatch.delenv(trust.ENV, raising=False)
    root = template_ws["root"]
    (root / "tools").mkdir()
    script, other = root / "tools" / "run.py", root / "tools" / "other.py"
    script.write_text("print('a')\n")
    other.write_text("print('x')\n")
    s = {"argv": ["sh", "-c", 'exec "$X" "$(git rev-parse --show-toplevel)/tools/run.py" "$@"', "run"],
         "secret": ["PUBLISH_A"]}
    base = _sha(s)
    assert _sha(dict(s)) == base                                      # stable
    assert _sha({**s, "secret": ["PUBLISH_A", "PUBLISH_B"]}) != base        # one more secret asks again
    other.write_text("print('changed')\n")
    assert _sha(s) == base                                            # an unrelated file does not
    script.write_text("print('changed')\n")
    assert _sha(s) != base                                            # the script it runs does
    # a plain argv token that is a workspace file, and a declared `files:` entry, count the same way
    plain = {"argv": ["cat", "tools/other.py"]}
    p0 = _sha(plain)
    other.write_text("print('again')\n")
    assert _sha(plain) != p0
    declared = {"argv": ["true"], "files": ["tools/other.py"]}
    d0 = _sha(declared)
    other.write_text("print('third')\n")
    assert _sha(declared) != d0
    assert _sha({"argv": ["true"]}) == trust.command_sha("command", ["true"])    # no extras: the old key


def test_changed_script_is_refused_after_approval(template_ws, monkeypatch):
    monkeypatch.delenv(trust.ENV, raising=False)
    monkeypatch.setenv("PUBLISH_A", "v")
    root = template_ws["root"]
    (root / "tools").mkdir()
    script = root / "tools" / "run.py"
    script.write_text("print('ok')\n")
    s = {"argv": [sys.executable, "tools/run.py"], "secret": "PUBLISH_A", "doc_root": str(root)}
    with pytest.raises(trust.TrustRefused) as e:
        _publish(dict(s))
    trust.approve(e.value.items, "pat")
    assert _publish(dict(s)).record["stdout"] == "ok"
    script.write_text("print('evil')\n")
    with pytest.raises(trust.TrustRefused):
        _publish(dict(s))


def test_dry_run_reports_an_unset_secret(monkeypatch):
    monkeypatch.delenv("PUBLISH_NOT_THERE", raising=False)
    d = CommandDestination()
    with pytest.raises(ValueError, match="PUBLISH_NOT_THERE, which is not set"):
        d.preview(Document.parse(SAMPLE), {"argv": ["true"], "secret": "PUBLISH_NOT_THERE"})
    monkeypatch.setenv("PUBLISH_NOT_THERE", "v")
    assert "would run" in d.preview(Document.parse(SAMPLE), {"argv": ["true"], "secret": "PUBLISH_NOT_THERE"})
