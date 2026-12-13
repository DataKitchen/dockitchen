"""Step 2.4, Task 6: claims (Design calls 7 and 8): `dockitchen claim|unclaim|claims`, the warning a step-making
command gives on a document someone else claimed, and `--respect-claims` (DOCKITCHEN_RESPECT_CLAIMS=1) refusing.

A claim is `.claims/<doc>.yaml` at the workspace root (who, since, note, expires), committed alone in both sync modes,
pulled before and pushed after with `git.sync: auto`."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen import claims
from dockitchen.engine import stepcmd
from dockitchen.engine.cli import BadInput
from test_json_schemas import schema_of

DOC = json_cases.DOC
STEP = ["add", DOC, "revise", "--after", "s001", "--body", "Tighten it."]     # a step-making command, no model call


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """The case workspace (doc alpha, main at s001, all committed, sync manual, user pat), in this process."""
    f = json_cases.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(f.root)
    return f


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def cli(f, *argv: str, env: dict | None = None, root: Path | None = None) -> tuple[int, str, str]:
    """`dockitchen <argv>` in a child process; `env` is set after json_cases.UNSET is cleared, so it can set
    DOCKITCHEN_RESPECT_CLAIMS."""
    full = {**os.environ, **f.env}
    for k in json_cases.UNSET:
        full.pop(k, None)
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv], cwd=root or f.root, env={**full, **(env or {})},
                       capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout, p.stderr


def as_user(monkeypatch, who: str) -> None:
    monkeypatch.setenv("DOCKITCHEN_USER", who)


def claim_file(f, doc: str = DOC) -> Path:
    return f.root / ".claims" / f"{doc}.yaml"


def steps_of(f, doc: str = DOC) -> dict[str, bytes]:
    """Every file of the document (recipe, build, state, current.md ...) and its bytes."""
    return {str(p.relative_to(f.docs)): p.read_bytes() for p in sorted((f.docs / doc).rglob("*")) if p.is_file()}


def test_claim_writes_and_commits(ws):
    before = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    c = claims.claim(DOC, note="Rewriting  the\nintro.")
    data = yaml.safe_load(claim_file(ws).read_text())
    assert list(data) == ["who", "since", "note", "expires"]
    assert data["who"] == "pat" and data["note"] == "Rewriting the intro."
    since, expires = (dt.datetime.fromisoformat(data[k]) for k in ("since", "expires"))
    assert since >= before and expires - since == dt.timedelta(hours=24)
    assert claims.get(DOC) == c and not c.expired()
    assert claims.path(DOC) == ws.root / ".claims" / f"{DOC}.yaml"
    assert git(ws.root, "log", "-1", "--format=%s", "--name-only").split() == ["Claim", DOC, "(pat)",
                                                                               f".claims/{DOC}.yaml"]
    assert git(ws.root, "status", "--porcelain") == ""
    # the command line, under --json
    code, out, err = cli(ws, "claim", DOC, "--hours", "1.5", "--note", "More.", "--json")
    assert code == 0, err
    obj = json.loads(out)
    jsonschema.validate(obj, schema_of("claim"))
    assert obj["claim"]["who"] == "pat" and obj["claim"]["since"] == c.since and obj["claim"]["note"] == "More."
    assert obj["commit"] == git(ws.root, "rev-parse", "HEAD").strip()


def test_others_claim_refused_without_force(ws, monkeypatch):
    as_user(monkeypatch, "sam")
    sam = claims.claim(DOC, note="Mine for now.")
    as_user(monkeypatch, "pat")
    head = git(ws.root, "rev-parse", "HEAD")
    with pytest.raises(claims.ClaimError) as e:
        claims.claim(DOC)
    assert str(e.value) == f"{DOC} is claimed by sam until {sam.expires}: Mine for now."
    assert git(ws.root, "rev-parse", "HEAD") == head and claims.get(DOC).who == "sam"
    code, out, err = cli(ws, "claim", DOC, "--json")
    assert code == 2
    assert json.loads(out) == {"error": f"{DOC} is claimed by sam until {sam.expires}: Mine for now.; dockitchen "
                                        f"claim --force takes it over", "code": 2}
    code, out, err = cli(ws, "claim", DOC, "--force")
    assert code == 0, out + err
    assert "taken over from sam" in out
    assert claims.get(DOC).who == "pat"


def test_own_claim_refreshed(ws, monkeypatch):
    first = claims.claim(DOC, note="Draft two.", hours=1)
    later = claims._now() + dt.timedelta(minutes=30)
    monkeypatch.setattr(claims, "_now", lambda: later)
    again = claims.claim(DOC, hours=1)
    assert again.since == first.since and again.note == "Draft two."
    assert dt.datetime.fromisoformat(again.expires) == later + dt.timedelta(hours=1)
    assert claims.claim(DOC, note="Draft three.").note == "Draft three."
    assert git(ws.root, "log", "-3", "--format=%s").split("\n")[:3] == [f"Claim {DOC} (pat)"] * 3


def test_expired_claim_ignored_and_listed_expired(ws, monkeypatch):
    as_user(monkeypatch, "sam")
    claims.claim(DOC, note="Old work.", hours=1)
    as_user(monkeypatch, "pat")
    assert claims.check(DOC) is not None
    data = yaml.safe_load(claim_file(ws).read_text())
    data["expires"] = "2020-01-01T00:00:00+00:00"
    claim_file(ws).write_text(yaml.safe_dump(data, sort_keys=False))
    git(ws.root, "commit", "-qam", "expire it")
    assert claims.check(DOC) is None and claims.holder(DOC) is None
    code, out, err = cli(ws, "claims")
    assert code == 0
    assert out.strip() == f"{DOC}  sam  since {data['since']}  until 2020-01-01T00:00:00+00:00  expired  Old work."
    code, out, err = cli(ws, "claims", "--json")
    rows = json.loads(out)["claims"]
    assert [(r["doc"], r["who"], r["expired"]) for r in rows] == [(DOC, "sam", True)]
    jsonschema.validate(json.loads(out), schema_of("claims"))
    code, out, err = cli(ws, *STEP)               # an expired claim: no warning
    assert code == 0 and "warning" not in err, out + err
    assert claims.claim(DOC).who == "pat"           # taken without --force
    code, out, err = cli(ws, "docs", "--json")
    assert json.loads(out)["documents"][0]["claimed_by"] == "pat"


def test_no_claims_and_docs_unclaimed(ws):
    assert cli(ws, "claims")[1] == "no claims\n"
    assert json.loads(cli(ws, "docs", "--json")[1])["documents"][0]["claimed_by"] is None


def test_unclaim_others_refused(ws, monkeypatch):
    as_user(monkeypatch, "sam")
    claims.claim(DOC)
    as_user(monkeypatch, "pat")
    with pytest.raises(claims.ClaimError, match=f"^{DOC} is claimed by sam until "):
        claims.unclaim(DOC)
    assert claim_file(ws).is_file()
    code, out, err = cli(ws, "unclaim", DOC)
    assert code == 2 and "dockitchen unclaim --force removes it" in out
    code, out, err = cli(ws, "unclaim", DOC, "--force", "--json")
    assert code == 0, err
    jsonschema.validate(json.loads(out), schema_of("unclaim"))
    assert not claim_file(ws).exists()
    assert git(ws.root, "log", "-1", "--format=%s", "--name-only").split() == ["Unclaim", DOC, "(pat)",
                                                                               f".claims/{DOC}.yaml"]
    assert git(ws.root, "status", "--porcelain") == ""
    with pytest.raises(BadInput, match="has no claim"):
        claims.unclaim(DOC)


def test_own_unclaim(ws):
    claims.claim(DOC)
    claims.unclaim(DOC)
    assert claims.get(DOC) is None and claims.all_claims() == []


def test_claim_checks_its_input(ws):
    for bad in ("../x", "Alpha", "-x", ""):
        with pytest.raises(BadInput):
            claims.claim(bad)
    with pytest.raises(BadInput, match="no document"):
        claims.claim("nosuch")
    for hours in (0, -1, float("nan"), float("inf"), 24 * 366):
        with pytest.raises(BadInput, match="--hours"):
            claims.claim(DOC, hours=hours)
    with pytest.raises(BadInput, match="at most 500"):
        claims.claim(DOC, note="x" * 501)
    assert not (ws.root / ".claims").exists()
    assert claims.check("../x") is None and claims.check("nosuch") is None


def test_who_compares_normalized(ws, monkeypatch):
    """A hand-edited `who: ' Pat '` reads as pat (identity.normalize), as comment authors are; so does $DOCKITCHEN_USER."""
    claim_file(ws).parent.mkdir()
    claim_file(ws).write_text("who: ' Pat '\nsince: 2026-12-12T00:00:00+00:00\nnote:\nexpires: 2999-01-01T00:00:00Z\n")
    assert claims.get(DOC).who == "pat" and claims.check(DOC) is None
    as_user(monkeypatch, "PAT")
    assert claims.check(DOC) is None
    as_user(monkeypatch, "sam")
    assert claims.check(DOC) == f"{DOC} is claimed by pat until 2999-01-01T00:00:00+00:00"   # YAML read a time


def test_unreadable_claim_file_never_stops_a_command(ws):
    claim_file(ws).parent.mkdir()
    claim_file(ws).write_text("- not\n- a mapping\n")
    assert claims.check(DOC) is None
    code, out, err = cli(ws, *STEP, env={"DOCKITCHEN_RESPECT_CLAIMS": "1"})
    assert code == 0, out + err
    code, out, err = cli(ws, "claims", "--json")
    assert code == 0 and json.loads(out)["claims"] == []
    assert any("cannot read .claims/alpha.yaml" in w for w in json.loads(out)["warnings"])


def test_step_command_warns_on_others_claim(ws, monkeypatch):
    as_user(monkeypatch, "sam")
    sam = claims.claim(DOC, note="Rewriting.")
    msg = f"{DOC} is claimed by sam until {sam.expires}: Rewriting."
    code, out, err = cli(ws, *STEP)
    assert code == 0, out + err
    assert f"warning: {msg}\n" in err and out.splitlines()[-1].startswith("step ")
    code, out, err = cli(ws, *STEP, "--json")
    assert code == 0, err
    assert json.loads(out)["warnings"] == [msg]


def test_respect_claims_refuses_exit_2(ws, monkeypatch):
    as_user(monkeypatch, "sam")
    sam = claims.claim(DOC)
    steps = steps_of(ws)
    status = git(ws.root, "status", "--porcelain")
    want = f"{DOC} is claimed by sam until {sam.expires}; see dockitchen claims"
    for argv, env in (([*STEP, "--respect-claims", "--json"], None),
                      (["--respect-claims", *STEP, "--json"], None),
                      ([*STEP, "--json"], {"DOCKITCHEN_RESPECT_CLAIMS": "1"})):
        code, out, err = cli(ws, *argv, env=env)
        assert code == 2, out + err
        assert json.loads(out) == {"error": want, "code": 2}
        assert steps_of(ws) == steps and git(ws.root, "status", "--porcelain") == status
    code, out, err = cli(ws, "--respect-claims", *STEP)
    assert code == 2 and f"error: {want}" in out and "step " not in out
    code, out, err = cli(ws, *STEP, env={"DOCKITCHEN_RESPECT_CLAIMS": "0"})       # 0 is off: a warning
    assert code == 0 and "warning:" in err


def test_respect_claims_refusal_in_process_leaves_no_depth(ws, monkeypatch):
    from dockitchen import cli as top
    as_user(monkeypatch, "sam")
    claims.claim(DOC)
    as_user(monkeypatch, "pat")
    assert top.main(["--respect-claims", *STEP]) == 2
    assert stepcmd._depth == 0
    assert claims.ENV_RESPECT not in os.environ             # the flag's variable is put back after the command
    assert top.main(STEP) == 0


def test_own_claim_no_warning(ws):
    claims.claim(DOC)
    code, out, err = cli(ws, *STEP, "--respect-claims", "--json")
    assert code == 0, err
    assert json.loads(out)["warnings"] == []
    code, out, err = cli(ws, *STEP, env={"DOCKITCHEN_USER": "Pat"})       # the same user, written another way
    assert code == 0 and "warning" not in err


def _clone_pair(f, tmp_path) -> tuple[Path, Path, dict]:
    """A bare origin, the case workspace (A) tracking it with `git.sync: auto`, and a second clone B: (A, B, B's env)."""
    origin = tmp_path / "origin.git"
    a = f.root
    ws_file = a / "dockitchen.workspace.yaml"
    data = yaml.safe_load(ws_file.read_text())
    data["git"] = {"sync": "auto"}
    ws_file.write_text(yaml.safe_dump(data, sort_keys=False))
    git(a, "commit", "-q", "-am", "sync auto")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(a, "remote", "add", "origin", str(origin))
    git(a, "push", "-q", "-u", "origin", "main")
    b = tmp_path / "b"
    subprocess.run(["git", "clone", "-q", str(origin), str(b)], check=True, capture_output=True)
    env_b = {**json_cases.environment(b, f.home, f.responses), "DOCKITCHEN_USER": "sam"}
    return a, b, env_b


def test_claim_round_trip_two_clones(ws, tmp_path):
    a, b, env_b = _clone_pair(ws, tmp_path)
    code, out, err = cli(ws, "claim", DOC, "--note", "On it.", "--json")
    assert code == 0, err
    made = json.loads(out)
    assert f"pushed {made['commit'][:7]}" in made["lines"]
    assert git(a, "status", "--porcelain") == ""
    # B: a step-making command under sync auto pulls first (so it sees A's claim), then commits and pushes itself
    code, out, err = json_cases.run_json([*STEP, "--json"], env_b, b)
    assert code == 0, out + err
    assert json.loads(out)["warnings"] == [f"{DOC} is claimed by pat until {made['claim']['expires']}: On it."]
    assert json.loads(out)["pushed"] is True and git(b, "status", "--porcelain") == ""
    code, out, err = json_cases.run_json(["claims"], env_b, b)
    assert out.startswith(f"{DOC}  pat  since ")
    # A gives it up; B pulls and claims it without --force
    code, out, err = cli(ws, "unclaim", DOC)
    assert code == 0 and "pushed " in out, out + err
    code, out, err = json_cases.run_json(["claim", DOC, "--json"], env_b, b)
    assert code == 0, out + err
    assert json.loads(out)["claim"]["who"] == "sam" and any(ln.startswith("pushed ") for ln in json.loads(out)["lines"])
    git(a, "pull", "-q")
    assert claims.get(DOC).who == "sam"
    log = [ln for ln in git(a, "log", "-4", "--name-only", "--format=%s").splitlines() if ln]
    added = next(ln for ln in log if ln.startswith(f"DocKitchen: add {DOC} (step "))
    files = log[log.index(added) + 1:log.index(f"Claim {DOC} (pat)")]
    assert files and all(f.startswith(f"docs/{DOC}/") for f in files)
    assert [ln for ln in log if not ln.startswith("docs/")] == [
        f"Claim {DOC} (sam)", f".claims/{DOC}.yaml", f"Unclaim {DOC} (pat)", f".claims/{DOC}.yaml", added,
        f"Claim {DOC} (pat)", f".claims/{DOC}.yaml"]


def _lose_race(ws, tmp_path, monkeypatch, capfd, setup=None) -> tuple[Path, dict, str, str]:
    """A and B claim the same document before either pulls: B's pull finds nothing new, then A claims and pushes
    first, and B's push is rejected. `setup(b)` runs in B first. (B, B's env, B's HEAD before, B's stdout.)"""
    from dockitchen import cli as top
    from dockitchen import gitsync
    a, b, env_b = _clone_pair(ws, tmp_path)
    if setup is not None:
        setup(b)
    for k, v in env_b.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(b)
    pulled = gitsync.before_change

    def race(root, **kw):
        pulled(root, **kw)                                    # B is up to date ...
        code, out, err = cli(ws, "claim", DOC)          # ... then A claims and pushes first
        assert code == 0 and "pushed " in out, out + err
    monkeypatch.setattr(gitsync, "before_change", race)
    b_head = git(b, "rev-parse", "HEAD")
    capfd.readouterr()
    assert top.main(["claim", DOC, "--json"]) == 2
    return b, env_b, b_head, capfd.readouterr().out


LOST = {"error": f"claim not pushed: someone else changed .claims/{DOC}.yaml; git pull, then dockitchen claims",
        "code": 2}


def test_concurrent_claims_second_push_fails_cleanly(ws, tmp_path, monkeypatch, capfd):
    """B exits 2 with the message, no rebase is left in progress, and B's claim commit is taken back so `git pull`
    fast-forwards to A's claim."""
    b, env_b, b_head, out = _lose_race(ws, tmp_path, monkeypatch, capfd)
    assert json.loads(out) == LOST
    assert not (b / ".git" / "rebase-merge").exists() and not (b / ".git" / "rebase-apply").exists()
    assert git(b, "rev-parse", "HEAD") == b_head and git(b, "status", "--porcelain") == ""
    git(b, "pull", "-q", "--ff-only")
    code, out, err = json_cases.run_json(["claims", "--json"], env_b, b)
    assert [(r["doc"], r["who"]) for r in json.loads(out)["claims"]] == [(DOC, "pat")]


def test_lost_race_keeps_other_staged_work(ws, tmp_path, monkeypatch, capfd):
    """Taking B's claim commit back touches only the claim path: a staged new file, and a file with a staged version
    and a different working version (git add -p), stay byte for byte as they were, in the index and on disk."""
    def setup(b):
        (b / "staged.txt").write_text("staged only\n")
        git(b, "add", "staged.txt")
        (b / "part.txt").write_text("v1\n")
        git(b, "add", "part.txt")
        git(b, "commit", "-qm", "part")
        git(b, "push", "-q")
        (b / "part.txt").write_text("v2 staged\n")
        git(b, "add", "part.txt")
        (b / "part.txt").write_text("v3 working\n")
        setup.cached, setup.work = git(b, "diff", "--cached", "--binary"), git(b, "diff", "--binary")
        setup.status = git(b, "status", "--porcelain")
    b, env_b, b_head, out = _lose_race(ws, tmp_path, monkeypatch, capfd, setup)
    assert json.loads(out) == LOST
    assert git(b, "rev-parse", "HEAD") == b_head
    assert git(b, "diff", "--cached", "--binary") == setup.cached and git(b, "diff", "--binary") == setup.work
    assert git(b, "status", "--porcelain") == setup.status
    assert (b / "part.txt").read_text() == "v3 working\n" and not (b / ".claims" / f"{DOC}.yaml").exists()
    git(b, "pull", "-q", "--ff-only")
    assert (b / ".claims" / f"{DOC}.yaml").read_bytes() == claim_file(ws).read_bytes()      # the winner's claim
    assert git(b, "diff", "--cached", "--binary") == setup.cached and git(b, "diff", "--binary") == setup.work


def test_lost_race_commit_not_ours_left_and_said(ws, tmp_path, monkeypatch, capfd):
    """When the claim commit cannot be taken back (HEAD moved, git refused), it stays and the message says so."""
    monkeypatch.setattr(claims, "_take_back", lambda *a: False)
    b, env_b, b_head, out = _lose_race(ws, tmp_path, monkeypatch, capfd)
    err = json.loads(out)
    assert err["code"] == 2 and "is still local" in err["error"] and ".claims/alpha.yaml" in err["error"]
    assert git(b, "rev-parse", "HEAD~1").strip() == b_head.strip()


def test_failed_commit_puts_the_claim_file_back(ws, monkeypatch):
    """A commit that fails (a refusing pre-commit hook) leaves no claim file nobody else can see; a refresh that
    fails leaves the old file as it was."""
    hook = ws.root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(BadInput, match="git commit failed"):
        claims.claim(DOC)
    assert not claim_file(ws).exists()
    hook.unlink()
    claims.claim(DOC, note="First.")
    kept = claim_file(ws).read_bytes()
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(BadInput):
        claims.claim(DOC, note="Second.")
    assert claim_file(ws).read_bytes() == kept
    with pytest.raises(BadInput):
        claims.unclaim(DOC)
    assert claim_file(ws).read_bytes() == kept


@pytest.mark.parametrize("text, ok", [("2026-12-13T10:00:00+00:00", True), ("2026-12-13T10:00:00Z", True),
                                      ("2026-12-13T10:00:00.123456-05:00", True), ("2026-12-13T10:00:00", True),
                                      ("2026-12-13", False), ("20261213T100000", False), ("2026-12-13 10:00:00", False),
                                      ("2026-12-13T10:00+00:00", False), ("soon", False)])
def test_claim_times_read_the_same_on_every_python(text, ok):
    """Review P18: only YYYY-MM-DDTHH:MM:SS[.f](+HH:MM|Z) is a claim time (3.11's fromisoformat takes more)."""
    if ok:
        assert claims._time(text).tzinfo is not None
    else:
        with pytest.raises(ValueError):
            claims._time(text)
