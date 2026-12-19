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


def test_command_destination_gets_only_its_publish_secret(approved, monkeypatch, template_ws):
    _tree(template_ws)
    monkeypatch.setenv("PUBLISH_A", "value-a")
    monkeypatch.setenv("PUBLISH_B", "value-b")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-model")
    r = _publish({"argv": [sys.executable, "-c", DUMP], "secret": "PUBLISH_A", "files": ["tools/run.py"]})
    names = r.record["stdout"]
    assert "PUBLISH_A" in names and "PUBLISH_B" not in names and "ANTHROPIC_API_KEY" not in names
    r = _publish({"argv": [sys.executable, "-c", "import os; print(os.environ['PUBLISH_A'], os.environ['PUBLISH_B'])"],
                  "secret": ["PUBLISH_A", "PUBLISH_B"], "files": ["tools/run.py"]})
    assert r.record["stdout"] == "value-a value-b"


def test_command_secret_must_be_publish_prefixed(template_ws):
    assert CommandDestination().validate({"argv": ["true"], "secret": "ANTHROPIC_API_KEY"})
    assert CommandDestination().validate({"argv": ["true"], "secret": ["PUBLISH_OK", "HOME"]})
    assert CommandDestination().validate({"argv": ["true"], "secret": ""})
    assert not CommandDestination().validate({"argv": ["true"], "secret": "PUBLISH_OK", "files": ["x.py"]})
    _dest(template_ws, "greedy", settings={"argv": ["true"], "secret": "ANTHROPIC_API_KEY"})
    with pytest.raises(tl.TemplateError) as e:
        tl.load_destination("greedy")
    assert "PUBLISH_" in str(e.value)


def test_missing_secret_refuses_before_running_and_prints_no_value(approved, monkeypatch, tmp_path, template_ws):
    _tree(template_ws)
    monkeypatch.delenv("PUBLISH_SOCIAL_TOKEN", raising=False)
    monkeypatch.setenv("PUBLISH_OTHER", "do-not-print-me")
    canary = tmp_path / "canary"
    with pytest.raises(ValueError) as e:
        _publish({"argv": ["touch", str(canary)], "secret": ["PUBLISH_OTHER", "PUBLISH_SOCIAL_TOKEN"],
                  "files": ["tools/run.py"]})
    assert "PUBLISH_SOCIAL_TOKEN" in str(e.value) and "do-not-print-me" not in str(e.value)
    assert not canary.exists()
    monkeypatch.setenv("PUBLISH_SOCIAL_TOKEN", "now-set")            # the variable arrives: no code change needed
    _publish({"argv": ["touch", str(canary)], "secret": ["PUBLISH_OTHER", "PUBLISH_SOCIAL_TOKEN"],
                  "files": ["tools/run.py"]})
    assert canary.exists()


def test_server_hands_a_worker_the_secrets_a_command_names(template_ws, monkeypatch):
    from dockitchen.server.executor import Executor
    monkeypatch.setenv("PUBLISH_A", "a")
    monkeypatch.setenv("PUBLISH_B", "b")
    monkeypatch.setenv("SERVER_ONLY", "x")
    _dest(template_ws, "multi", settings={"argv": ["true"], "secret": ["PUBLISH_A", "SERVER_ONLY"], "files": ["x.py"]})
    job = {"calls": [["publish", "d", "s001", "--to=multi"]]}
    assert Executor._destination_secrets(None, job) == {}           # a bad name makes the destination refuse to load
    _dest(template_ws, "multi", settings={"argv": ["true"], "secret": ["PUBLISH_A", "PUBLISH_B"], "files": ["x.py"]})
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


def _tree(template_ws):
    root = template_ws["root"]
    (root / "tools").mkdir(exist_ok=True)
    (root / "lib").mkdir(exist_ok=True)
    files = {n: root / p for n, p in (("run", "tools/run.py"), ("mod", "lib/social_calendar.py"),
                                      ("sched", "lib/schedule.py"), ("other", "tools/other.py"))}
    for n, f in files.items():
        f.write_text(f"print({n!r})\n")
    return root, files


def test_secret_destination_without_files_is_refused(template_ws):
    assert any("files" in p for p in CommandDestination().validate({"argv": ["true"], "secret": "PUBLISH_A"}))
    _dest(template_ws, "nofiles", settings={"argv": ["true"], "secret": "PUBLISH_A"})
    with pytest.raises(tl.TemplateError, match="files"):
        tl.load_destination("nofiles")
    with pytest.raises(ValueError, match="files"):
        _sha({"argv": ["true"], "secret": ["PUBLISH_A"]})               # and no approval key is made for it
    _dest(template_ws, "withfiles", settings={"argv": ["true"], "secret": "PUBLISH_A", "files": ["tools/run.py"]})
    assert tl.load_destination("withfiles")["settings"]["files"] == ["tools/run.py"]


def test_approval_key_hashes_exactly_files_argv_and_secret_names(template_ws, monkeypatch):
    monkeypatch.delenv(trust.ENV, raising=False)
    root, f = _tree(template_ws)
    s = {"argv": ["sh", "-c", 'exec "$X" "$(git rev-parse --show-toplevel)/tools/run.py"', "run"],
         "secret": ["PUBLISH_A"], "files": ["tools/run.py", "lib/social_calendar.py", "lib/schedule.py"]}
    base = _sha(s)
    assert _sha(dict(s)) == base
    assert _sha({**s, "secret": ["PUBLISH_A", "PUBLISH_B"]}) != base           # one more secret asks again
    assert _sha({**s, "argv": [*s["argv"], "--x"]}) != base                    # a changed argv asks again
    f["other"].write_text("changed\n")
    assert _sha(s) == base                                                   # a file not listed does not
    for name in ("run", "mod", "sched"):                                     # each listed file does
        before = _sha(s)
        f[name].write_text(f"print('changed {name}')\n")
        assert _sha(s) != before, name


def test_files_listed_must_exist_and_stay_inside(template_ws, tmp_path):
    root, f = _tree(template_ws)
    outside = tmp_path / "outside.py"
    outside.write_text("print('x')\n")
    (root / "tools" / "link.py").symlink_to(outside)
    (root / "tools" / "inlink.py").symlink_to(f["run"])
    base = {"argv": ["true"], "secret": "PUBLISH_A"}
    with pytest.raises(ValueError, match="outside"):
        _sha({**base, "files": ["tools/link.py"]})                 # a symlink pointing out is refused, not dropped
    with pytest.raises(ValueError, match="outside"):
        _sha({**base, "files": [str(outside)]})
    with pytest.raises(ValueError, match="does not exist"):
        _sha({**base, "files": ["tools/nope.py"]})
    with pytest.raises(ValueError, match="does not exist"):
        _sha({**base, "files": ["tools/dangling.py"]})
    (root / "tools" / "dangling.py").symlink_to(root / "gone.py")
    with pytest.raises(ValueError, match="does not exist"):
        _sha({**base, "files": ["tools/dangling.py"]})
    before = _sha({**base, "files": ["tools/inlink.py"]})          # a link that stays inside hashes its target
    f["run"].write_text("print('changed')\n")
    assert _sha({**base, "files": ["tools/inlink.py"]}) != before


def test_argv_scan_only_warns_about_unlisted_files(template_ws, capsys):
    root, f = _tree(template_ws)
    s = {"argv": ["cat", "tools/other.py"], "secret": "PUBLISH_A", "files": ["tools/run.py"]}
    assert trust.unlisted_argv_files(s["argv"], s) == [str(f["other"].resolve())]
    assert _sha(s) == _sha({**s, "argv": ["cat", "tools/other.py"]})
    f["other"].write_text("changed\n")
    assert _sha(s) == _sha(dict(s))                  # it decides nothing: the unlisted file is not in the key
    assert trust.unlisted_argv_files(["cat", "tools/run.py"], {"files": ["tools/run.py"]}) == []


def test_changed_script_is_refused_after_approval(template_ws, monkeypatch):
    monkeypatch.delenv(trust.ENV, raising=False)
    monkeypatch.setenv("PUBLISH_A", "v")
    root, f = _tree(template_ws)
    f["run"].write_text("print('ok')\n")
    s = {"argv": [sys.executable, "tools/run.py"], "secret": "PUBLISH_A", "files": ["tools/run.py"],
         "doc_root": str(root)}
    with pytest.raises(trust.TrustRefused) as e:
        _publish(dict(s))
    trust.approve(e.value.items, "pat")
    assert _publish(dict(s)).record["stdout"] == "ok"
    f["run"].write_text("print('evil')\n")
    with pytest.raises(trust.TrustRefused):
        _publish(dict(s))


def test_dry_run_reports_an_unset_secret(monkeypatch):
    monkeypatch.delenv("PUBLISH_NOT_THERE", raising=False)
    d = CommandDestination()
    s = {"argv": ["true"], "secret": "PUBLISH_NOT_THERE", "files": ["x.py"]}
    with pytest.raises(ValueError, match="PUBLISH_NOT_THERE, which is not set"):
        d.preview(Document.parse(SAMPLE), s)
    monkeypatch.setenv("PUBLISH_NOT_THERE", "v")
    assert "would run" in d.preview(Document.parse(SAMPLE), s)
