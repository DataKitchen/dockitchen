"""THROWAWAY SPIKE: Q3. Dulwich writes, real git checks; real git writes, Dulwich reads.

Run: uv run python spike/interop.py <tmpdir>
Phase 1 runs with git off PATH and subprocess.run refusing `git` unless it goes through the shim.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gitshim  # noqa: E402

REAL_GIT = shutil.which("git")
base = Path(sys.argv[1]).resolve()
shutil.rmtree(base, ignore_errors=True)
base.mkdir(parents=True)
ws = base / "ws"
ws.mkdir()

os.environ["PATH"] = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep)
                                     if not (Path(p) / "git").exists())
assert shutil.which("git") is None, "git still on PATH"
os.environ["GIT_AUTHOR_NAME"] = os.environ["GIT_COMMITTER_NAME"] = "Spike Writer"
os.environ["GIT_AUTHOR_EMAIL"] = os.environ["GIT_COMMITTER_EMAIL"] = "writer@example.com"
gitshim.install()


def g(*a, cwd=ws):
    p = subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True)
    return p


def ok(*a):
    p = g(*a)
    assert p.returncode == 0, (a, p.stderr)
    return p.stdout


print("== phase 1: dulwich only (git not on PATH)")
ok("init", "-q", "-b", "main")
(ws / ".gitignore").write_text("*.tmp\n.dockitchen/\nbuild/cache/\n")
(ws / "writing" / "doc1" / "recipe").mkdir(parents=True)
(ws / "writing" / "doc1" / "recipe" / "seed.md").write_text("# Seed\n\nfirst line\r\nwindows line\n")
(ws / "script.sh").write_text("#!/bin/sh\necho hi\n")
os.chmod(ws / "script.sh", 0o755)
ok("add", "-A")
ok("commit", "-q", "-m", "Start a DocKitchen workspace")
for i in range(1, 4):
    d = ws / "writing" / "doc1" / "build" / "draft" / "runs" / f"r{i}"
    d.mkdir(parents=True)
    (d / "out.md").write_text(f"draft {i}\n")
    ok("add", "-A", "--", "writing/doc1")
    ok("commit", "-m", f"draft step {i}\n\nRequested-by: tester", "--", "writing/doc1")
# path-limited commit with something else staged: the other file must stay staged, not committed
(ws / "other.txt").write_text("staged elsewhere\n")
ok("add", "-A", "--", "other.txt")
(ws / "writing" / "doc1" / "comments.yaml").write_text("- p1: too slow\n")
ok("add", "-A", "--", "writing/doc1/comments.yaml")
ok("commit", "-m", "comment p1", "--", "writing/doc1/comments.yaml")
print("status after path commit:", repr(ok("status", "--porcelain")))
# delete a tracked file and commit the deletion
(ws / "writing" / "doc1" / "build" / "draft" / "runs" / "r1" / "out.md").unlink()
ok("add", "-A", "--", "writing/doc1")
ok("commit", "-m", "prune r1", "--", "writing/doc1")
ok("reset", "-q", "--", "other.txt")      # unstage it again
log = ok("log", "--format=%H%x00%an%x00%ae%x00%at%x00%B%x1e")
print("dulwich log entries:", log.count("\x1e"))
lib = ok("log", "--format=@%ct", "--name-only", "--", "writing")
print("library log (first 200 chars):", repr(lib[:200]))
# dirty tree
(ws / "writing" / "doc1" / "recipe" / "seed.md").write_text("# Seed\n\nchanged\n")
(ws / "junk.tmp").write_text("ignored\n")
(ws / "new.md").write_text("untracked\n")
st_d = ok("status", "--porcelain", "--untracked-files=all")
print("dulwich status:\n" + st_d)
print("ls-files:", ok("ls-files").split())
print("check-ignore junk.tmp rc:", g("check-ignore", "-q", "--", "junk.tmp").returncode,
      "new.md rc:", g("check-ignore", "-q", "--", "new.md").returncode)
heads = ok("log", "--format=%H").split()
diff_d = ok("diff", heads[-1], heads[0])
print("dulwich diff first..last, bytes:", len(diff_d))
names_d = ok("diff", "--name-only", heads[-1], heads[0])
print("shim misses:", gitshim.MISSES)

print("\n== phase 2: real git on the dulwich repo")


def rg(*a):
    return gitshim._real_run([REAL_GIT, "-C", str(ws), *a], capture_output=True, text=True)


fs = rg("fsck", "--full", "--strict")
print("git fsck rc", fs.returncode, fs.stdout.strip(), fs.stderr.strip())
log_g = rg("log", "--format=%H%x00%an%x00%ae%x00%at%x00%B%x1e").stdout
print("log agrees:", log_g == log)
lib_g = rg("log", "--format=@%ct", "--name-only", "--", "writing").stdout
print("library log agrees:", lib_g == lib)
if lib_g != lib:
    print("  git:", repr(lib_g[:300]), "\n  shim:", repr(lib[:300]))
st_g = rg("status", "--porcelain", "--untracked-files=all").stdout
print("status agrees:", st_g == st_d)
if st_g != st_d:
    print("  git:\n" + st_g)
print("ls-files agrees:", rg("ls-files").stdout == ok("ls-files"))
print("diff --name-only agrees:", rg("diff", "--name-only", heads[-1], heads[0]).stdout == names_d)
dg = rg("diff", heads[-1], heads[0]).stdout
print("unified diff identical:", dg == diff_d)
if dg != diff_d:
    print("  git head:", repr(dg[:200]), "\n  shim head:", repr(diff_d[:200]))
print("crlf blob kept byte-exact:", "windows line\r" in rg("show", f"{heads[-1]}:writing/doc1/recipe/seed.md").stdout)
print("script mode in tree:", rg("ls-tree", "HEAD", "script.sh").stdout.split()[0])

print("\n== phase 3: real git writes, dulwich reads")
rg("checkout", "-q", "--", "writing/doc1/recipe/seed.md")
(ws / "writing" / "doc2").mkdir()
(ws / "writing" / "doc2" / "a.md").write_text("by real git\n")
rg("add", "-A", "--", "writing/doc2")
c = rg("-c", "user.name=Real Git", "-c", "user.email=rg@example.com", "commit", "-q", "-m", "by git\n\nbody")
print("real commit rc", c.returncode, c.stderr.strip())
rg("gc", "-q")      # packs everything: dulwich must read packs too
print("after gc, dulwich log agrees:", ok("log", "--format=%H%x00%an%x00%B%x1e") ==
      rg("log", "--format=%H%x00%an%x00%B%x1e").stdout)
print("after gc, dulwich status agrees:", ok("status", "--porcelain") == rg("status", "--porcelain").stdout)
(ws / "writing" / "doc2" / "a.md").write_text("then dulwich\n")
ok("add", "-A", "--", "writing/doc2")
ok("commit", "-m", "dulwich on top of packed history", "--", "writing/doc2")
fs = rg("fsck", "--full", "--strict")
print("final git fsck rc", fs.returncode, fs.stderr.strip())
print("final git status:", repr(rg("status", "--porcelain").stdout))
print("final shim status:", repr(ok("status", "--porcelain")))
print("shim misses:", gitshim.MISSES)
