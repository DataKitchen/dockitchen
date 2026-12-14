"""Step 2.3, Task 10: the composite GitHub Action (action.yml) and `dockitchen github-action <mode>`. No workflow runs
here: the logic is in github_action.py and is tested with fake GITHUB_* variables and the real commands on a fixture."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import cli, github_action
from test_publish_pending import D, git, repo, status  # noqa: F401  (Task 6's git fixture)

ROOT = Path(__file__).resolve().parent.parent
ZERO = "0" * 40


@pytest.fixture
def recorded(monkeypatch):
    """Replace cli.main with a recorder; the recorded WRITER_BACKEND is the one the command would see."""
    calls = []

    def fake(argv):
        import os
        calls.append((list(argv), os.environ.get("WRITER_BACKEND")))
        return 0
    monkeypatch.setattr(cli, "main", fake)
    return calls


def test_action_yml_is_composite_bash_from_action_path():
    doc = yaml.safe_load((ROOT / "action.yml").read_text())
    assert doc["name"] == "DocKitchen" and doc["runs"]["using"] == "composite"
    ins = doc["inputs"]
    assert ins["mode"]["required"] is True
    assert ins["args"]["default"] == "" and ins["git-name"]["default"] == "DocKitchen"
    assert ins["git-email"]["default"] == "dockitchen@users.noreply.github.com" and ins["backend"]["default"] == ""
    steps = doc["runs"]["steps"]
    assert steps[0]["uses"] == "astral-sh/setup-uv@v6"
    runs = [s for s in steps if "run" in s]
    assert all(s["shell"] == "bash" for s in runs)
    assert any("GITHUB_ACTION_PATH" in s["run"] and "uv tool install --force" in s["run"] for s in runs)
    call = runs[-1]
    assert call["run"].strip().splitlines() == ["set -f", 'dockitchen github-action "$DOCKITCHEN_MODE" $DOCKITCHEN_ARGS']
    assert all("${{" not in s["run"] for s in runs), "an input is interpolated into a script (injection)"
    assert call["env"] == {"DOCKITCHEN_MODE": "${{ inputs.mode }}", "DOCKITCHEN_ARGS": "${{ inputs.args }}","DOCKITCHEN_GIT_NAME": "${{ inputs.git-name }}",
                           "DOCKITCHEN_GIT_EMAIL": "${{ inputs.git-email }}",
                           "DOCKITCHEN_CI_BACKEND": "${{ inputs.backend }}",
                           "DOCKITCHEN_TRUST": "${{ inputs.trust }}"}
    assert ins["trust"]["default"] == "all"


def test_action_trust_defaults_to_all():
    """SECURITY.md: the Action runs the repository's own code without asking unless its `trust` input says refuse."""
    doc = yaml.safe_load((ROOT / "action.yml").read_text())
    trust_in = doc["inputs"]["trust"]
    assert trust_in["default"] == "all" and "refuse" in trust_in["description"]
    [call] = [s for s in doc["runs"]["steps"] if "dockitchen github-action" in s.get("run", "")]
    assert call["env"]["DOCKITCHEN_TRUST"] == "${{ inputs.trust }}"


def test_action_yml_in_leak_scan():
    import test_leaks
    assert "action.yml" in test_leaks.SHIPPED
    assert test_leaks.shipped_hits(ROOT, ["action.yml"]) == []


def test_github_action_is_a_forwarding_command():
    assert cli.FORWARDING["github-action"][0] == "github_action"


def test_mode_test_argv(recorded, tmp_path):
    summary = tmp_path / "summary.md"
    assert github_action.main(["test"], {"GITHUB_STEP_SUMMARY": str(summary)}) == 0
    assert recorded == [(["test", "--all", "--report", str(summary)], None)]


def test_mode_test_without_summary(recorded):
    github_action.main(["test", "post"], {})
    assert recorded[0][0] == ["test", "--all", "post"]


def test_mode_ci_since_from_event(recorded, tmp_path, monkeypatch):
    monkeypatch.setattr(github_action, "_has_commit", lambda ref: True)
    ev = tmp_path / "event.json"
    ev.write_text(json.dumps({"before": "a" * 40}))
    env = {"GITHUB_EVENT_PATH": str(ev), "DOCKITCHEN_CI_BACKEND": "fake"}
    assert github_action.main(["ci", "--base", "main"], env) == 0
    assert recorded == [(["ci", "--since", "a" * 40, "--yes", "--pr", "--base", "main"], "fake")]


def test_mode_ci_zero_sha_falls_back(recorded, tmp_path, monkeypatch):
    monkeypatch.setattr(github_action, "_has_commit", lambda ref: True)     # not the product repo's history
    ev = tmp_path / "event.json"
    ev.write_text(json.dumps({"before": ZERO}))
    github_action.main(["ci"], {"GITHUB_EVENT_PATH": str(ev)})
    github_action.main(["ci"], {})                                       # no event at all
    ev.write_text("not json")
    github_action.main(["ci"], {"GITHUB_EVENT_PATH": str(ev)})
    assert [c[0] for c in recorded] == [["ci", "--since", "HEAD~1", "--yes", "--pr"]] * 3
    assert all(c[1] is None for c in recorded)


def test_backend_env_is_restored(recorded, monkeypatch):
    monkeypatch.setattr(github_action, "_has_commit", lambda ref: True)
    monkeypatch.delenv("WRITER_BACKEND", raising=False)
    import os
    github_action.main(["ci"], {"DOCKITCHEN_CI_BACKEND": "fake"})
    assert "WRITER_BACKEND" not in os.environ


def test_unknown_mode_exits_2(recorded, capsys):
    assert github_action.main(["deploy"], {}) == 2
    assert github_action.main([], {}) == 2
    assert recorded == []
    assert "unknown mode" in capsys.readouterr().err


def test_help_exits_zero(recorded, capsys):
    assert github_action.main(["--help"], {}) == 0
    assert "usage:" in capsys.readouterr().out and recorded == []


def test_exit_code_is_the_commands(monkeypatch):
    monkeypatch.setattr(cli, "main", lambda argv: 1)
    assert github_action.main(["test"], {}) == 1


def test_mode_publish_end_to_end(repo, monkeypatch, capsys, tmp_path):   # noqa: F811
    summary = tmp_path / "summary.md"
    summary.write_text("earlier\n")
    monkeypatch.chdir(repo.top)
    code = github_action.main(["publish"], {"GITHUB_STEP_SUMMARY": str(summary),
                                            "DOCKITCHEN_GIT_NAME": "Action Bot",
                                            "DOCKITCHEN_GIT_EMAIL": "bot@example.com"})
    out = capsys.readouterr().out
    assert code == 0, out
    assert status(repo.req) == "done"
    assert f"done {D} -> out: out/{D}.md" in out
    assert out.count("\n") == 1                       # one line per result, not the JSON
    assert f"out/{D}.md" in git(repo.origin, "show", "--name-only", "--format=", "HEAD")
    text = summary.read_text()
    assert text.startswith("earlier\n") and "| document |" in text and f"| {D} |" in text and "done" in text
    rel = repo.req.relative_to(repo.root).as_posix()
    assert f"| {rel} |" in text and str(repo.tmp) not in text          # request paths relative to the workspace


def test_publish_summary_failure_exit_code(monkeypatch, tmp_path, capsys):
    rows = [{"file": "r.yaml", "doc": "a|b", "target": "out", "status": "failed", "path": "x"}]

    def fake(argv):
        print(json.dumps(rows))
        return 1
    monkeypatch.setattr(cli, "main", fake)
    summary = tmp_path / "s.md"
    assert github_action.main(["publish"], {"GITHUB_STEP_SUMMARY": str(summary)}) == 1
    assert "a\\|b" in summary.read_text() and "failed" in summary.read_text()
    assert "failed" in capsys.readouterr().out


def test_git_identity_is_repo_local(recorded, tmp_path, monkeypatch):
    import os
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Global Person\n\temail = global@example.com\n")
    before = (home / ".gitconfig").read_text()
    proj = tmp_path / "proj"
    proj.mkdir()
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    monkeypatch.chdir(proj)
    github_action.main(["test"], {"DOCKITCHEN_GIT_NAME": "Action Bot", "DOCKITCHEN_GIT_EMAIL": "bot@example.com"})
    local = subprocess.run(["git", "config", "--local", "-l"], cwd=proj, capture_output=True, text=True).stdout
    assert "user.name=Action Bot" in local and "user.email=bot@example.com" in local
    assert (home / ".gitconfig").read_text() == before


def test_no_identity_outside_a_repo(recorded, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert github_action.main(["test"], {"DOCKITCHEN_GIT_NAME": "x", "DOCKITCHEN_GIT_EMAIL": "y"}) == 0


def test_secrets_never_printed(recorded, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    summary = tmp_path / "s.md"
    env = {"ANTHROPIC_API_KEY": "canary-anthropic-1", "GITHUB_TOKEN": "canary-token-2",
           "GITHUB_STEP_SUMMARY": str(summary), "DOCKITCHEN_GIT_NAME": "n", "DOCKITCHEN_GIT_EMAIL": "e"}
    for mode in ("test", "publish", "ci", "bogus"):
        github_action.main([mode], env)
    out = capsys.readouterr()
    assert "canary" not in out.out + out.err + (summary.read_text() if summary.exists() else "")
    assert "canary" not in json.dumps(recorded)


def _repo(tmp_path, monkeypatch, detach: bool):
    proj = tmp_path / "p"
    proj.mkdir()
    for cmd in (["init", "-q", "-b", "main"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q",
                                                "--allow-empty", "-m", "one"],
                ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "two"]):
        subprocess.run(["git", *cmd], cwd=proj, check=True)
    if detach:
        subprocess.run(["git", "checkout", "-q", "--detach"], cwd=proj, check=True)
    monkeypatch.chdir(proj)


def test_ci_never_takes_a_base_from_github_base_ref(recorded, tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch, detach=True)
    github_action.main(["ci"], {"GITHUB_BASE_REF": "main"})
    assert "--base" not in recorded[0][0]


@pytest.mark.parametrize("event", ["pull_request", "pull_request_target", "release", "issue_comment"])
def test_ci_refuses_events_other_than_push_schedule_dispatch(recorded, tmp_path, monkeypatch, capsys, event):
    """On a pull_request the checkout is the merge commit: a ci branch cut from it would carry the pull request's
    unreviewed changes. ci runs on push, schedule and workflow_dispatch only."""
    _repo(tmp_path, monkeypatch, detach=False)
    assert github_action.main(["ci"], {"GITHUB_EVENT_NAME": event}) == 2
    err = capsys.readouterr().err
    assert f"not on {event}" in err and len(err.strip().splitlines()) == 1 and recorded == []


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch", None])
def test_ci_runs_on_push_schedule_dispatch_and_locally(recorded, tmp_path, monkeypatch, event):
    _repo(tmp_path, monkeypatch, detach=False)
    assert github_action.main(["ci"], {"GITHUB_EVENT_NAME": event} if event else {}) == 0
    assert recorded and recorded[0][0][0] == "ci"


def test_ci_shallow_history_is_a_clear_error(recorded, tmp_path, monkeypatch, capsys):
    _repo(tmp_path, monkeypatch, detach=False)
    ev = tmp_path / "e.json"
    ev.write_text(json.dumps({"before": "b" * 40}))
    assert github_action.main(["ci"], {"GITHUB_EVENT_PATH": str(ev)}) == 2
    err = capsys.readouterr().err
    assert "the push's previous commit is not in this checkout (force-push or shallow clone)" in err
    assert "fetch-depth: 0" in err and recorded == []


def test_publish_summary_has_the_error_column(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "main", lambda argv: print(json.dumps(
        [{"doc": "d", "status": "failed", "error": "boom"}])) or 1)
    summary = tmp_path / "s.md"
    github_action.main(["publish"], {"GITHUB_STEP_SUMMARY": str(summary)})
    assert "| error |" in summary.read_text() and "boom" in summary.read_text()


def test_ci_single_commit_checkout_gives_the_fetch_depth_message(recorded, tmp_path, monkeypatch, capsys):
    proj = tmp_path / "one"
    proj.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=proj, check=True)
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "x"],
                   cwd=proj, check=True)
    monkeypatch.chdir(proj)
    assert github_action.main(["ci"], {}) == 2            # HEAD~1 does not exist
    assert "HEAD~1" in capsys.readouterr().err and recorded == []
