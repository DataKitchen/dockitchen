from dockitchen import backends
import yaml

from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import get_current, set_current
import pytest
from engine_helpers import fake, run, use

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

D = "demo"


def state(doc):
    return yaml.safe_load(doc_paths(doc).state_file.read_text())


def test_plan_without_yes_runs_nothing(doc, capsys, monkeypatch):
    use(monkeypatch, None)  # would blow up if a backend were built
    code, out = run(capsys, "improve", D, "s001")
    assert code == 0
    assert "rounds: 3" in out and "ceiling: 36 model calls" in out
    assert "no locks.yaml: facts are not protected" in out and "dockitchen locks seed" in out
    assert "nothing run; rerun with --yes" in out
    assert len(list(doc_paths(D).steps_dir.glob("*.md"))) == 1
    print(out)


def test_plan_shows_models_and_hands_off_line(doc, capsys):
    code, out = run(capsys, "improve", D, "s001")
    assert code == 0
    assert "writing model: claude-sonnet-5-5" in out and "judge model: claude-opus-5-5" in out
    assert "same model" not in out
    assert ("This loop applies reviewer feedback without you picking points; "
            "you pick the final version.") in out


def test_plan_warns_when_judge_and_writer_share_a_model(doc, capsys):
    st = state(D)
    st["judge_model"] = st["default_model"]
    doc_paths(D).state_file.write_text(yaml.safe_dump(st))
    code, out = run(capsys, "improve", D, "s001")
    assert code == 0
    assert ("WARNING: judge and writer use the same model; independence is reduced") in out


def test_interrupt_exits_1_and_names_the_report(doc, capsys, monkeypatch):
    from dockitchen.backends.fake import FakeBackend
    base = fake(winners=("FixA",))

    def answer(system, user, model):
        if system.startswith("# Judge"):
            raise KeyboardInterrupt
        return base._responses(system, user, model)

    use(monkeypatch, FakeBackend(answer))
    code, out = run(capsys, "improve", D, "s001", "--yes")
    assert code == 1 and "stopped: interrupted" in out
    assert str(doc_paths(D).root / "loops" / "l001.md") in out
    rec = yaml.safe_load((doc_paths(D).recipe / "loops" / "l001.yaml").read_text())
    assert rec["stopped"] == "interrupted"


def test_plan_shows_effective_ceiling(doc, capsys):
    code, out = run(capsys, "improve", D, "s001", "--ceiling", "9")
    assert code == 0 and "ceiling: 9 model calls" in out


def test_yes_converges(doc, capsys, monkeypatch):
    use(monkeypatch, fake(reviews={}))
    code, out = run(capsys, "improve", D, "s001", "--yes")
    assert code == 0, out
    assert "converged" in out and "round 1" in out
    # ruling (final review): no self-diff when a shortlisted step is the from-step
    assert "dockitchen diff demo s001 s001" not in out
    assert "incumbent: s001, unchanged from s001" in out
    assert "runner-up: s001, unchanged from s001" in out
    assert str(doc_paths(D).root / "loops" / "l001.md") in out
    assert (doc_paths(D).recipe / "loops" / "l001.yaml").exists()


def test_yes_shortlist_and_ceiling_stop(doc, capsys, monkeypatch):
    use(monkeypatch, fake(winners=("FixA",)))
    code, out = run(capsys, "improve", D, "s001", "--yes", "--rounds", "1")
    assert code == 0, out
    assert "incumbent" in out and "runner-up" in out and "words changed" in out
    assert "dockitchen diff demo s001 s0" in out
    print(out)
    code, out = run(capsys, "improve", D, "s001", "--yes", "--ceiling", "5")
    assert code == 0 and "stopped: ceiling" in out


def test_current_pinned_when_absent(doc, capsys, monkeypatch):
    """With no `main` (it reads as the latest step), improve pins it first: the loop's steps never move it."""
    from dockitchen.engine import heads
    heads.path(D).write_text("")
    use(monkeypatch, fake(winners=("FixA",)))
    assert run(capsys, "improve", D, "s001", "--yes", "--rounds", "1")[0] == 0
    assert heads.read(D)["main"] == "s001" and get_current(D) == "s001"


def test_explicit_current_untouched(doc, capsys, monkeypatch):
    from dockitchen.engine import heads
    set_current(D, "seed")
    use(monkeypatch, fake(reviews={}))
    assert run(capsys, "improve", D, "s001", "--yes")[0] == 0
    assert heads.read(D)["main"] == "seed"


def test_loop_keeps_main_and_current(doc, capsys, monkeypatch):
    """Task 8 (plan review I9): improve run by someone who checked out another step leaves both `main` and their
    checkout where they were; someone on main still sees main."""
    from dockitchen.engine import heads
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    heads.set_user_current(D, "seed")
    use(monkeypatch, fake(winners=("FixA",)))
    assert run(capsys, "improve", D, "s001", "--yes", "--rounds", "1")[0] == 0
    assert heads.read(D)["main"] == "s001" and get_current(D) == "seed"
    monkeypatch.setenv("DOCKITCHEN_USER", "gil")
    assert get_current(D) == "s001"


def test_error_stop_exits_1(doc, capsys, monkeypatch):
    be = fake(reviews={})
    orig = be._responses

    def bad(system, user, model):
        if system.startswith("# Reviewer:"):
            raise backends.BackendError("boom")
        return orig(system, user, model)

    from dockitchen.backends.fake import FakeBackend
    use(monkeypatch, FakeBackend(bad))
    code, out = run(capsys, "improve", D, "s001", "--yes")
    assert code == 1 and "error" in out.lower()


def test_exception_exits_2(doc, capsys, monkeypatch):
    from dockitchen.backends.fake import FakeBackend

    def boom(system, user, model):
        raise ValueError("kaput")

    use(monkeypatch, FakeBackend(boom))
    code, out = run(capsys, "improve", D, "s001", "--yes")
    assert code == 2 and "kaput" in out and "error:" in out


def test_bad_args_exit_2(doc, capsys):
    assert run(capsys, "improve", D, "s001", "--candidates", "9")[0] == 2
    assert run(capsys, "improve", D, "s099")[0] == 2


def test_locks_seed_writes_and_refuses_overwrite(doc, capsys):
    code, out = run(capsys, "locks", "seed", D)
    assert code == 0, out
    p = doc_paths(D).recipe / "locks.yaml"
    data = yaml.safe_load(p.read_text())
    assert data["thesis"] == "Profile a table in ten minutes"
    assert data["no_new_numbers"] is True and data["must_keep"]
    lo, hi = data["words"]
    assert lo % 50 == 0 and hi % 50 == 0 and lo < hi
    assert "no_new_numbers" in out
    before = p.read_text()
    p.write_text(before + "# pruned\n")
    code, out = run(capsys, "locks", "seed", D)
    assert code == 2 and "--force" in out
    assert p.read_text().endswith("# pruned\n")
    assert run(capsys, "locks", "seed", D, "--force")[0] == 0
    assert "# pruned" not in p.read_text()
    assert run(capsys, "locks", "seed", D, "--from", "s099")[0] == 2


def test_stale_loop_notice(doc, capsys, monkeypatch):
    from dockitchen.engine.runner import step_inputs
    from dockitchen.engine.store import commit_run, latest_run, new_run
    run_ = new_run(D, "s001")  # the fixture committed s001 with no inputs; make it current
    (run_ / "document.md").write_text((latest_run(D, "s001") / "document.md").read_text())
    commit_run(D, "s001", run_, step_inputs(D, "s001"))
    use(monkeypatch, fake(reviews={}))
    assert run(capsys, "improve", D, "s001", "--yes")[0] == 0
    assert "NOTICE loop" not in run(capsys, "status", D)[1]
    step = doc_paths(D).steps_dir / next(p.name for p in doc_paths(D).steps_dir.glob("s001*"))
    step.write_text(step.read_text() + "\nChanged body.\n")
    code, out = run(capsys, "status", D)
    assert "NOTICE loop l001 record is stale" in out
    code, out = run(capsys, "replay", D, "s001")
    assert "NOTICE loop l001 record is stale" in out
