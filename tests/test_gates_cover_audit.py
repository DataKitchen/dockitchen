"""Every kind of code `dockitchen audit` lists as not trusted by install is behind the trust gate (Step 2.5 Task 16,
Design calls 10 and 11). One workspace holds one of each kind; the audit must list each of them; then each is run
the way a person would run it (a CLI command in a child process: no terminal, no DOCKITCHEN_TRUST) and must be
refused before any of its code runs: exit 2 and `unapproved code: <kind> <path>`, its canary file never written.

`backend-plugin` is the one kind with no `trust.require` call of its own: a `plugins:` map entry may name only a step
or a destination manifest (plugins/schemas/manifest.schema.json), so a `kind: backend` manifest is refused by the
registry before anything of it loads (entry-point and bundled backends are trusted by install). The test proves that
refusal the same way: the command fails and the backend's code never runs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import json_cases as jc
from dockitchen import audit

pytestmark = pytest.mark.trust_gate

CANARY = "from pathlib import Path\nPath({path!r}).write_text('ran')\n"


def _cli(f: jc.Fixture, *argv: str) -> tuple[int, str, str]:
    env = {**os.environ, **f.env}
    for k in (*jc.UNSET, "DOCKITCHEN_TRUST", "DOCKITCHEN_TRUST_FILE"):
        env.pop(k, None)
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv], cwd=f.root, env=env, capture_output=True,
                       text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout, p.stderr


def _ws_set(f: jc.Fixture, **keys) -> None:
    path = f.root / "dockitchen.workspace.yaml"
    data = yaml.safe_load(path.read_text()) or {}
    data.update(keys)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    """jc's workspace plus one of each kind of code, each writing its own canary when it runs."""
    base = tmp_path_factory.mktemp("gates")
    f = jc.build(base)
    canaries = base / "canaries"
    canaries.mkdir()
    c = {k: canaries / k for k in audit.KINDS}
    # python-step: a document's recipe code, run by a python step
    code = f.docs / jc.DOC / "recipe" / "code" / "step.py"
    code.parent.mkdir(parents=True, exist_ok=True)
    code.write_text(CANARY.format(path=str(c["python-step"])) + "def run(doc, target, note, ctx):\n    return doc\n")
    jc.add_step(f, "s002", after="s001", action="python", run="code/step.py")
    # venv: a template plugin that runs in a workspace venv (its plugin file is approved below, so the venv asks)
    plug = f.docs / jc.DOC / "recipe" / "template" / "files" / "post" / "plugins" / "img.py"
    plug.parent.mkdir(parents=True, exist_ok=True)
    plug.write_text("def run(doc, target, note, ctx):\n    return doc\n")
    venv = base / "venv" / "bin"
    venv.mkdir(parents=True)
    (base / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    py = venv / "python"
    py.write_text(f"#!/bin/sh\n{sys.executable} -c {json.dumps(CANARY.format(path=str(c['venv'])))}\n")
    py.chmod(0o755)
    jc.add_step(f, "s003", after="s001", action="python", run="template:post/plugins/img.py", extra={"venv": "img"})
    # step-plugin: a workspace plugins: entry, its command a script in its folder
    sp = f.root / "plugins" / "mine"
    sp.mkdir(parents=True)
    (sp / "plugin.yaml").write_text(yaml.safe_dump({"name": "mine", "api_version": 1, "kind": "step",
                                                    "command": ["{python}", "mine.py"], "files": ["mine.py"]}))
    (sp / "mine.py").write_text(CANARY.format(path=str(c["step-plugin"])))
    jc.add_step(f, "s004", after="s001", action="plugin", plugin="mine")
    # backend-plugin: a plugins: entry with kind: backend (the registry takes only step and destination manifests)
    bp = f.root / "plugins" / "brain"
    bp.mkdir()
    (bp / "plugin.yaml").write_text(yaml.safe_dump({"name": "brain", "api_version": 1, "kind": "backend"}))
    (bp / "brain.py").write_text(CANARY.format(path=str(c["backend-plugin"])) + "KIND = 'backend'\n")
    # destination-plugin: a publishers: entry and a destination that publishes with it
    pubs = f.root / "publishers"
    pubs.mkdir()
    (pubs / "drop.py").write_text(CANARY.format(path=str(c["destination-plugin"])) + "def drop(doc, settings):\n    return None\n")
    dests = f.root / "org" / "destinations"
    (dests / "dropbox.yaml").write_text(yaml.safe_dump({"name": "dropbox", "label": "Drop", "runs": "local", "how": "drop"}))
    # command-destination: a destination whose publish runs a program
    (dests / "pipe.yaml").write_text(yaml.safe_dump({
        "name": "pipe", "label": "Pipe", "runs": "local", "how": "command",
        "settings": {"argv": [sys.executable, "-c", CANARY.format(path=str(c["command-destination"]))]}}))
    _ws_set(f, venvs={"img": str(py)}, plugins={"mine": "plugins/mine/plugin.yaml", "brain": "plugins/brain/plugin.yaml"},
            publishers={"drop": "publishers/drop.py"})
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "one of each kind of code")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    f.canaries = c
    f.paths = {"python-step": code, "venv": py, "step-plugin": sp / "plugin.yaml", "backend-plugin": bp / "plugin.yaml",
               "destination-plugin": pubs / "drop.py", "command-destination": dests / "pipe.yaml"}
    f.plugin_file = plug
    return f


# how a person runs each kind: the command, and the kind the refusal names
RUNS = {
    "python-step": ["run", jc.DOC, "s002"],
    "venv": ["run", jc.DOC, "s003"],
    "step-plugin": ["run", jc.DOC, "s004"],
    "destination-plugin": ["publish", jc.DOC, "s001", "--to", "dropbox"],
    "command-destination": ["publish", jc.DOC, "s001", "--to", "pipe"],
    "backend-plugin": ["run", jc.DOC, "s001", "--model", "brain:any"],
}


def test_every_audit_kind_is_gated(ws):
    code, out, err = _cli(ws, "audit", "--json")
    assert code == 0, err
    asks = [i for i in json.loads(out)["runs_code"] if not i["trusted_by_install"]]
    kinds = {i["kind"] for i in asks}
    assert kinds == set(audit.KINDS), f"the workspace must hold one of each kind the audit lists: {kinds}"
    assert set(RUNS) == set(audit.KINDS)
    listed = {(i["kind"], str(Path(i["path"]).resolve())) for i in asks}
    for kind, path in ws.paths.items():
        assert (kind, str(path.resolve())) in listed, (kind, path)
    refused = {}
    for kind, argv in RUNS.items():
        if kind == "venv":      # the venv asks once the recipe's python files are approved (else they ask first)
            code, _, err = _cli(ws, "trust", "approve", str(ws.plugin_file), str(ws.paths["python-step"]), "--yes")
            assert code == 0, err
        code, out, err = _cli(ws, *argv)
        refused[kind] = (code, err)
        assert not ws.canaries[kind].exists(), f"{kind}: its code ran\n{out}{err}"
        assert code == 2, f"{kind}: exit {code}\n{out}{err}"
        if kind == "backend-plugin":         # refused by the registry, not the gate: it never loads
            assert "brain" in err, err
            continue
        assert f"unapproved code: {kind} " in err, f"{kind}: {err}"
    # each refusal left a pending record for the app's trust dialog and `trust list --pending` (but the backend's,
    # and the python step's, approved above so that the venv could ask)
    code, out, err = _cli(ws, "trust", "list", "--pending", "--json")
    assert code == 0, err
    obj = json.loads(out)
    pending = {i["kind"] for i in obj["items"]}
    assert pending == set(audit.KINDS) - {"backend-plugin", "python-step"}, obj
