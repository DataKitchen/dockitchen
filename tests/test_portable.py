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

    def fake_run(argv, env=None, **kw):
        seen["argv"], seen["env"] = argv, env
        return subprocess.CompletedProcess(argv, 7)
    monkeypatch.setattr(portable.subprocess, "run", fake_run)
    assert portable.utf8_rerun(["doctor", "--x"]) == 7
    assert seen["argv"] == [sys.executable, "-m", "dockitchen", "doctor", "--x"]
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


def test_claude_cli_resolves_its_executable(monkeypatch):
    from dockitchen.backends import claude_cli
    seen = []
    monkeypatch.setattr(portable.shutil, "which", lambda name: "C:/bin/claude.cmd")

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"result": "hi", "usage": {}}', stderr="")
    monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)
    try:
        claude_cli.ClaudeCLI().complete("sys", "user", "sonnet")
    except Exception:
        pass            # the shape of the reply is not under test, only the program that was run
    assert seen and seen[0][0] == "C:/bin/claude.cmd"
