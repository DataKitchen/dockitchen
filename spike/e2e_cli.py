"""THROWAWAY SPIKE: Q4. Real DocKitchen commands in process, git masked off PATH, every git call answered by the shim.
Run: PYTHONPATH=. uv run python spike/e2e_cli.py <tmpdir>"""
import os, shutil, subprocess, sys
from pathlib import Path
import spike.shim_plugin  # noqa: F401  masks git, installs the shim
import gitshim  # the copy shim_plugin installed
REAL = "/usr/bin/git"
base = Path(sys.argv[1]).resolve(); shutil.rmtree(base, ignore_errors=True); base.mkdir(parents=True)
os.environ.update(HOME=str(base), GIT_AUTHOR_NAME="Spike", GIT_AUTHOR_EMAIL="s@x", GIT_COMMITTER_NAME="Spike",
                  GIT_COMMITTER_EMAIL="s@x", DOCKITCHEN_USER="spike")
from dockitchen import cli
ws = base / "ws"
print("init rc", cli.main(["init", str(ws), "--name", "spike"]))
os.chdir(ws); os.environ["DOCKITCHEN_WORKSPACE"] = str(ws)
(ws / "docs" / "note.md").write_text("hello\n")
print("commit rc", cli.main(["commit", "docs/note.md", "-m", "a note", "--requested-by", "Chris"]))
print("library rc", cli.main(["library"]))
print("status (docs) rc", cli.main(["docs"]))
r = lambda *a: gitshim._real_run([REAL, "-C", str(ws), *a], capture_output=True, text=True)
print("git fsck:", r("fsck", "--strict").returncode, "| git status:", repr(r("status", "--porcelain").stdout))
print(r("log", "--format=%h %an <%ae> | %s | %(trailers:only,unfold)").stdout)
print("misses:", gitshim.MISSES)
