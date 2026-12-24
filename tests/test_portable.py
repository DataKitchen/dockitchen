"""dockitchen.portable: process groups, locks and UTF-8 on every OS."""
import ast
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path


from dockitchen import portable

SRC = Path(__file__).resolve().parent.parent / "src" / "dockitchen"

_GRANDCHILD = textwrap.dedent("""
    import subprocess, sys, time
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print("started", flush=True)
    time.sleep(60)
""")


def test_kill_group_kills_the_tree():
    proc = portable.popen_group([sys.executable, "-c", _GRANDCHILD], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "started"
    portable.kill_group(proc)
    t = time.monotonic()
    proc.communicate(timeout=10)       # EOF only once the grandchild, which shares stdout, is dead too
    assert time.monotonic() - t < 10


def test_kill_group_on_windows_runs_taskkill(monkeypatch):
    calls = []
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable.subprocess, "run", lambda argv, **kw: calls.append(argv))
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        portable.kill_group(child)
        assert calls == [["taskkill", "/T", "/F", "/PID", str(child.pid)]]
        child.wait(timeout=10)         # the fallback proc.kill() stopped it
    finally:
        child.kill()


def test_kill_group_never_raises_on_a_dead_process():
    proc = portable.popen_group([sys.executable, "-c", "pass"])
    proc.wait()
    portable.kill_group(proc)
    portable.kill_group(proc)


def test_signal_group_is_a_no_op_on_windows(monkeypatch):
    calls = []
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable.os, "killpg", lambda *a: calls.append(a), raising=False)
    portable.signal_group(12345, 9)
    assert calls == []


def test_file_lock_waits_for_another_process(tmp_path):
    lock = tmp_path / ".lock"
    code = ("import sys, time\nfrom pathlib import Path\nfrom dockitchen import portable\n"
            "with portable.file_lock(Path(sys.argv[1])):\n    print('locked', flush=True)\n    time.sleep(1)\n")
    child = subprocess.Popen([sys.executable, "-c", code, str(lock)], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "locked"
        t = time.monotonic()
        with portable.file_lock(lock):
            waited = time.monotonic() - t
        assert waited >= 0.5
    finally:
        child.wait(timeout=10)


def test_utf8_rerun_only_on_windows_without_utf8_mode(monkeypatch):
    monkeypatch.setattr(portable, "WINDOWS", False)
    assert portable.utf8_rerun(["doctor"]) is None
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable, "_utf8_mode", lambda: True)
    assert portable.utf8_rerun(["doctor"]) is None
    monkeypatch.setattr(portable, "_utf8_mode", lambda: False)
    monkeypatch.setenv("PYTHONUTF8", "0")
    assert portable.utf8_rerun(["doctor"]) is None
    monkeypatch.delenv("PYTHONUTF8")
    seen = {}

    class FakePopen:
        def __init__(self, argv, env=None, **kw):
            seen["argv"], seen["env"] = argv, env

        def wait(self):
            return 7
    monkeypatch.setattr(portable.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(portable, "_job_for", lambda proc, **kw: None)
    assert portable.utf8_rerun(["doctor", "--x"]) == 7
    assert seen["argv"] == [sys.executable, "-c", portable.LAUNCHER, "doctor", "--x"]     # never -m: see LAUNCHER
    assert seen["env"]["PYTHONUTF8"] == "1"


def test_no_posix_only_imports_or_calls():
    bad_mods = {"fcntl", "pwd", "grp", "resource", "termios", "pty", "msvcrt"}
    found = []
    for f in SRC.rglob("*.py"):
        if f.name == "portable.py" and f.parent == SRC:
            continue
        text = f.read_text(encoding="utf-8")
        for node in ast.parse(text).body:      # top-level imports only; a guarded local import is fine
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            found += [f"{f.name}: import {n}" for n in names if n.split(".")[0] in bad_mods]
        for pat in (r"os\.killpg", r"start_new_session", r"[\"']python3[\"']"):
            found += [f"{f.name}: {pat}" for _ in re.finditer(pat, text)]
    assert not found, found


def test_run_check_uses_this_python(tmp_path):
    from dockitchen.engine.personas import Persona, run_check
    script = tmp_path / "check.py"
    script.write_text("import sys\nprint(sys.executable)\n")
    persona = Persona(ref="x", kind="reviewers", text="", hash="", check_script=script)
    ok, out = run_check(persona, "hello")
    assert ok and out.strip() == sys.executable


def test_claude_cli_runs_the_resolved_path_but_records_the_bare_name(monkeypatch):
    from dockitchen.backends import claude_cli
    seen = []
    monkeypatch.setattr(portable.shutil, "which", lambda name: "/Users/someone/bin/claude.cmd")

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"result": "hi", "usage": {}}', stderr="")
    monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)
    c = claude_cli.ClaudeCLI().complete("sys", "user", "sonnet")
    assert seen[0][0] == "/Users/someone/bin/claude.cmd"          # what ran
    assert c.command[0] == "claude"                               # what a committed call record keeps
    assert not any("/Users/someone" in a for a in c.command)


def test_codex_cli_records_the_bare_name(monkeypatch):
    from dockitchen.backends import codex_cli
    monkeypatch.setattr(portable.shutil, "which", lambda name: "/Users/someone/bin/codex")
    ran = []

    class FakeProc:
        pid, returncode = 1, 0

        def communicate(self, *a, **kw):
            Path(ran[0][ran[0].index("--output-last-message") + 1]).write_text("ok")
            return "", ""
    monkeypatch.setattr(codex_cli.portable, "popen_group", lambda cmd, **kw: ran.append(cmd) or FakeProc())
    c = codex_cli.CodexCLI().complete("sys", "user", "m")
    assert c.command[0] == "codex" and not any("/Users/someone" in a for a in c.command)


def test_windows_file_lock_polls_until_it_gets_the_lock(monkeypatch, tmp_path):
    import types
    calls = []

    def locking(fd, mode, n):
        calls.append(mode)
        if mode == 2 and len(calls) <= 2:       # LK_NBLCK fails twice, as with another holder
            raise OSError("locked")
    fake = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, LK_LOCK=1, locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(portable, "WINDOWS", True)
    with portable.file_lock(tmp_path / ".lock"):
        assert calls == [2, 2, 2]
    assert calls == [2, 2, 2, 0]
    assert 1 not in calls                       # never the 10-second LK_LOCK


_ORPHAN = textwrap.dedent("""
    import subprocess, sys
    g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(g.pid, flush=True)
""")


def test_kill_group_kills_children_after_the_program_exited():
    """A step that exits after starting a child: kill_group still stops the child (POSIX: the group outlives its
    leader; Windows: the job object holds the child)."""
    from fakecli import alive, kill
    proc = portable.popen_group([sys.executable, "-c", _ORPHAN], stdout=subprocess.PIPE, text=True)
    child = int(proc.stdout.readline())
    try:
        proc.wait(timeout=10)
        assert alive(child)
        portable.kill_group(proc)
        deadline = time.monotonic() + 5
        while alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not alive(child)
    finally:
        kill(child)
        proc.stdout.close()


def test_windows_ci_job_does_not_set_pythonutf8():
    """Ruling F1: the Windows job must run the real UTF-8 rerun, as a user's console does; PYTHONUTF8=1 would skip it."""
    import yaml
    wf = yaml.safe_load((SRC.parent.parent / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = wf["jobs"]["test"]
    assert any(m["os"].startswith("windows") for m in job["strategy"]["matrix"]["include"])
    assert "PYTHONUTF8" not in (job.get("env") or {})
    assert all("PYTHONUTF8" not in (s.get("env") or {}) for s in job["steps"])


def test_utf8_rerun_runs_the_real_command_when_the_console_is_not_utf8(monkeypatch, tmp_path, capfd):
    """Simulated Windows console without UTF-8 mode and PYTHONUTF8 unset: `dockitchen` runs itself again as
    `python -m dockitchen` with PYTHONUTF8=1 (a real child process), the child does the work (an em dash written and
    read back as UTF-8), and the parent returns the child's exit code."""
    import shutil
    import yaml
    from dockitchen import cli
    from dockitchen.workspace import FILE
    from engine_helpers import PERSONAS
    root = tmp_path / "ws"
    root.mkdir()
    (root / FILE).write_text(yaml.safe_dump({"defaults": {"voice": "writers/acme-writer"}}))
    shutil.copytree(PERSONAS, root / "personas")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("DOCKITCHEN_USER", "tester")
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("WRITER_DOCS", raising=False)
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable, "_utf8_mode", lambda: False)
    real_popen = subprocess.Popen
    envs = []

    def spy(argv, env=None, **kw):
        envs.append(env)
        return real_popen(argv, env=env, **kw)
    monkeypatch.setattr(portable.subprocess, "Popen", spy)
    monkeypatch.setattr(portable, "_job_for", lambda proc, **kw: None)      # no job objects off Windows
    monkeypatch.setattr(cli, "_main", lambda argv: (_ for _ in ()).throw(AssertionError("ran in the parent")))
    assert cli.main(["new", "notes"]) == 0
    assert cli.main(["add", "notes", "draft", "--body", "Say it — plainly."]) == 0
    assert cli.main(["status", "no-such-doc"]) == 2                     # the child's exit code comes back
    assert len(envs) == 3 and all(e["PYTHONUTF8"] == "1" for e in envs)
    [step] = (root / "docs" / "notes" / "recipe" / "steps").glob("s*.md")
    assert "Say it — plainly." in step.read_bytes().decode("utf-8")
    assert yaml.safe_load(step.read_bytes().decode("utf-8").split("---")[1]) is not None
