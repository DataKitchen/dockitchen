"""Task 5: the package's tests run with no sales-and-marketing on disk. An audit hook logs every file any test
process opens; none of them may be under sales-and-marketing.

The check runs a representative sample of the suite in a child process, not the whole suite (which doubled the run
time). The sample covers the ways code finds files: the CLI and `--json` commands, workspace and named-workspace
discovery, config and first run, git setup, the fake-model end to end session, the Library, examples, org packs and
the MCP server. A new way to reach outside the workspace shows up in one of them."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

SAMPLE = ["test_cli.py", "test_workspace.py", "test_e2e_fake.py", "test_fresh_workspace.py", "test_named_workspaces.py", "test_config.py",
          "test_first_run.py", "test_git_setup.py", "test_library.py", "test_examples.py", "test_orgpack.py",
          "test_retired_commands.py", "test_json_output.py"]

SITECUSTOMIZE = r'''
import os, sys
_log = os.environ.get("DK_AUDIT_LOG")
if _log:
    _fd = os.open(_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)

    def _hook(event, args, _fd=_fd, _write=os.write, _fspath=os.fspath):
        if event == "open" and args and not isinstance(args[0], int):
            try:
                p = _fspath(args[0])
                if isinstance(p, bytes):
                    p = p.decode(errors="replace")
                _write(_fd, (p + "\n").encode(errors="replace"))
            except Exception:
                pass

    sys.addaudithook(_hook)
'''


# The sample suite runs about three times slower on Windows, past the per-test timeout (--timeout=300), and what it
# checks (the paths the code opens) does not depend on the OS: Linux and macOS run it.
@pytest.mark.skipif(sys.platform == "win32", reason="the sample suite outlasts the per-test timeout on Windows")
def test_suite_never_reads_sales_and_marketing(tmp_path, tmp_workspace):
    ws = tmp_workspace()
    home = tmp_path / "home"
    home.mkdir()
    hook_dir = tmp_path / "hook"
    hook_dir.mkdir()
    (hook_dir / "sitecustomize.py").write_text(SITECUSTOMIZE)
    log = tmp_path / "opened.txt"
    env = {k: v for k, v in os.environ.items() if k not in ("WRITER_DOCS", "PYTHONPATH")
           and not k.startswith("PYTEST_XDIST")}
    env.update(HOME=str(home), DOCKITCHEN_WORKSPACE=str(ws), PYTHONPATH=str(hook_dir), DK_AUDIT_LOG=str(log),
               PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
                        *(f"tests/{f}" for f in SAMPLE)],
                       cwd=REPO, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    opened = log.read_text().splitlines()
    assert any(p.endswith("conftest.py") for p in opened), "the audit hook logged nothing"
    bad = sorted({p for p in opened if "sales-and-marketing" in p})
    assert not bad, "\n".join(bad[:50])
