"""Step 2.4, Task 11: `init` writes AGENTS.md and the Agent Skills skill; `init --agent-files` adds them to an
existing workspace; AGENTS.md is generic, its commands are real, and it never reaches a prompt."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

import json_cases
from dockitchen import cli
from test_leaks import ORG_WORDS

ROOT = Path(__file__).resolve().parents[1]
PACKAGED = ROOT / "src" / "dockitchen" / "data" / "agents"
SKILL_REL = ".agents/skills/dockitchen/SKILL.md"
INIT_FILES = sorted([".agents/skills/dockitchen/SKILL.md", ".gitignore", "AGENTS.md", "destinations/.gitkeep",
                    "docs/.gitkeep", "dockitchen.workspace.yaml", "personas/.gitkeep", "templates/.gitkeep"])


def sh(cwd, *a):
    return subprocess.run(a, cwd=str(cwd), capture_output=True, text=True, check=True).stdout


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    (Path(os.environ["HOME"]) / ".gitconfig").write_text("[user]\n\tname = T\n\temail = t@example.com\n"
                                                         "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("GIT_DIR", raising=False)


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_init_writes_agent_files(tmp_path, capsys):
    folder = tmp_path / "team"
    assert run(capsys, "init", folder)[0] == 0
    assert sorted(sh(folder, "git", "ls-files").split()) == INIT_FILES
    assert sh(folder, "git", "status", "--porcelain") == ""             # committed with the first commit
    assert (folder / "AGENTS.md").read_bytes() == (PACKAGED / "AGENTS.md").read_bytes()
    assert (folder / SKILL_REL).read_bytes() == (PACKAGED / "SKILL.md").read_bytes()


def test_packaged_skill_equals_plugin_skill():
    assert (PACKAGED / "SKILL.md").read_bytes() == (ROOT / "skills" / "dockitchen" / "SKILL.md").read_bytes()


def test_agents_md_is_generic():
    for f in ("AGENTS.md", "SKILL.md"):
        text = (PACKAGED / f).read_text()
        hits = [m.group(0) for m in ORG_WORDS.finditer(text.replace("DataKitchen/example-site", "")
                                                       .replace("DataKitchen/dockitchen", ""))]
        assert not hits, f"{f}: {hits}"
    agents = (PACKAGED / "AGENTS.md").read_text()
    for need in ("dockitchen workspace --json", "--json", "dockitchen serve", "/mcp", SKILL_REL, "step <id>: <folder>",
                 "build/"):
        assert need in agents
    assert len(agents.splitlines()) <= 60


def test_agent_files_flag_writes_missing_never_overwrites(tmp_path, capsys, monkeypatch):
    folder = tmp_path / "team"
    assert run(capsys, "init", folder)[0] == 0
    (folder / "AGENTS.md").write_text("mine\n")
    (folder / SKILL_REL).unlink()
    monkeypatch.chdir(folder)
    code, out, err = run(capsys, "init", "--agent-files")
    assert code == 0, err
    assert f"{folder.resolve() / 'AGENTS.md'} exists; left as it is" in out
    assert (folder / "AGENTS.md").read_text() == "mine\n"
    assert (folder / SKILL_REL).read_bytes() == (PACKAGED / "SKILL.md").read_bytes()
    assert sh(folder, "git", "status", "--porcelain").splitlines() == [" M AGENTS.md"]      # not committed
    assert "git add .agents/skills/dockitchen/SKILL.md" in out
    code, out, err = run(capsys, "init", "--agent-files")                                   # nothing missing now
    assert code == 0 and out.count("exists; left as it is") == 2
    assert run(capsys, "init", "--agent-files", "other")[0] == 2


def test_agent_files_flag_json(tmp_path, capsys, monkeypatch):
    folder = tmp_path / "team"
    assert run(capsys, "init", folder)[0] == 0
    (folder / "AGENTS.md").unlink()
    monkeypatch.chdir(folder)
    code, out, err = run(capsys, "init", "--agent-files", "--json")
    obj = json.loads(out)
    assert code == 0 and obj["written"] == [str(folder.resolve() / "AGENTS.md")]


def test_agents_md_never_in_prompts(tmp_path):
    """A workspace whose AGENTS.md holds a canary: nothing under its documents holds the canary, and a draft's
    recorded inputs and prompt are the same bytes as in a workspace with no AGENTS.md."""
    canary = "CANARY-7f3a91-agents-md"
    a, b = json_cases.build(tmp_path / "a"), json_cases.build(tmp_path / "b")
    (a.root / "AGENTS.md").write_text(f"# Rules\n\n{canary}\n")
    (a.root / ".agents" / "skills" / "dockitchen").mkdir(parents=True)
    (a.root / ".agents" / "skills" / "dockitchen" / "SKILL.md").write_text(f"{canary}\n")
    for f in (a, b):
        f.responses.write_text(json.dumps([f"<text>{json_cases.DRAFT}</text>"]))
        json_cases._must(["new", "beta", "--template", "post", "--input", "title=Beta"], f.env, f.root)
        json_cases.add_step(f, "s001", doc="beta", after="seed", action="draft", persona="writers/house",
                            body="Draft it.\n")
        json_cases._must(["run", "beta", "s001", "--no-review", "--no-steps"], f.env, f.root)
    for p in (a.docs / "beta").rglob("*"):
        if p.is_file():
            assert canary not in p.read_text(errors="ignore"), p

    def recorded(f, name):
        runs = sorted((f.docs / "beta" / "build" / "s001" / "runs").iterdir())
        text = (runs[-1] / name).read_text()
        return text.replace(str(f.root), "<ws>").replace(str(f.home), "<home>")
    for name in ("inputs.yaml", "prompt.md"):
        assert recorded(a, name) == recorded(b, name), name


# ---- every command AGENTS.md shows is a real command

def _commands() -> list[str]:
    text = (PACKAGED / "AGENTS.md").read_text()
    return [c for c in re.findall(r"`(dockitchen [^`]+)`", text)]


def test_agents_md_commands_are_real(tmp_path):
    f = json_cases.build(tmp_path)
    body = tmp_path / "points.md"
    body.write_text("1. Cut the intro.\n")
    review = "<text>1. [high] Cut the intro.</text>"
    draft = f"<text>{json_cases.DRAFT}</text>"
    png = tmp_path / "chart.png"        # add-image's file: a 1x1 PNG, on the draft's first paragraph (2026-12-14)
    png.write_bytes(bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478"
                                  "9c6360000002000001e221bc330000000049454e44ae426082"))
    state = {"doc": "beta", "template": "post", "target": "blog", "version": "s001", "file": str(body),
             "id": "p1", "image": str(png)}
    ran = []

    def go(cmd, responses=None):
        argv = shlex.split(cmd)[1:]
        for k, v in state.items():
            argv = [x.replace(f"<{k}>", v) for x in argv]
        argv = [x.replace("<a>,<b>", "editor").replace("...", "x") for x in argv]
        f.responses.write_text(json.dumps(responses or []))
        code, out, err = json_cases.run_json([*argv, "--json"], f.env, f.root)
        assert code in (0, 1) and "usage:" not in err, f"{cmd}: exit {code}\n{out}{err}"
        ran.append(cmd)
        return json.loads(out)

    cmds = _commands()
    cmds.sort(key=lambda c: not c.startswith("dockitchen new "))      # a document first; the rest in the file's order
    for cmd in cmds:
        if cmd in ("dockitchen add", "dockitchen serve") or cmd.startswith("dockitchen workspace"):
            continue                                              # a name only; serve runs until stopped; workspace: below
        if "<step>" in cmd:                                       # run: the step the line before made
            state["step"] = state.get("made", state.get("step", "s001"))
            go(cmd, [draft] if "draft" in state.get("kind", "draft") else [review])
            continue
        if cmd.startswith("dockitchen remove-image"):              # an image to take out: <id> made one (0.2.10)
            go("dockitchen add-image <doc> --target <id> --where replace --alt x --file <image>")
        if cmd.startswith("dockitchen checkout"):
            state["version"] = state["made"]                      # a step of its own: no version names yet
        obj = go(cmd)
        if cmd.startswith("dockitchen add"):
            state["made"] = obj["step"]
            state["kind"] = "review" if " review " in cmd else "draft"
            if " apply-review " in cmd:
                state["from-review"] = state["review"]
            state["review"] = obj["step"] if " review " in cmd else state.get("review", "")
    assert len(ran) >= 10
    assert json.loads(json_cases.run_json(["workspace", "--json"], f.env, f.root)[1])["root"]
    assert json_cases.run_json(["serve", "--help"], f.env, f.root)[0] == 0


def test_agent_files_dangling_symlink_and_blocked_folder(tmp_path, capsys, monkeypatch):
    folder = tmp_path / "team"
    assert run(capsys, "init", folder)[0] == 0
    (folder / "AGENTS.md").unlink()
    outside = tmp_path / "outside.md"
    (folder / "AGENTS.md").symlink_to(outside)                       # dangling
    monkeypatch.chdir(folder)
    code, out, err = run(capsys, "init", "--agent-files")
    assert code == 0 and not outside.exists() and "AGENTS.md exists; left as it is" in out
    (folder / SKILL_REL).unlink()
    (folder / ".agents" / "skills" / "dockitchen").rmdir()
    (folder / ".agents" / "skills").rmdir()
    (folder / ".agents").rmdir()
    (folder / ".agents").write_text("a file\n")
    code, out, err = run(capsys, "init", "--agent-files")
    assert code == 2 and "can't be written" in err and "Traceback" not in err and len(err.strip().splitlines()) == 1


@pytest.mark.parametrize("link", [".agents", ".agents/skills"])
def test_agent_files_symlinked_parent_outside_the_workspace(tmp_path, capsys, monkeypatch, link):
    folder = tmp_path / "team"
    assert run(capsys, "init", folder)[0] == 0
    import shutil
    shutil.rmtree(folder / ".agents")
    outside = tmp_path / "outside"
    outside.mkdir()
    if link == ".agents/skills":
        (folder / ".agents").mkdir()
    (folder / link).symlink_to(outside)
    monkeypatch.chdir(folder)
    code, out, err = run(capsys, "init", "--agent-files")
    assert code == 0, err
    assert list(outside.rglob("*")) == [] and "is outside the workspace; left as it is" in out
    # a symlinked parent that stays inside the workspace is fine
    (folder / link).unlink()
    inside = folder / "elsewhere"
    inside.mkdir()
    (folder / link).symlink_to(inside)
    code, out, err = run(capsys, "init", "--agent-files")
    assert code == 0 and (folder / SKILL_REL).is_file()
