"""THROWAWAY SPIKE: Q5. ~500 commits, then time log / status / commit: Dulwich (in process) vs real git (subprocess).

Run: uv run python spike/bench.py <tmpdir>
"""
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gitshim  # noqa: E402

GIT = shutil.which("git")
base = Path(sys.argv[1]).resolve()
shutil.rmtree(base, ignore_errors=True)
ws = base / "ws"
(ws / "writing").mkdir(parents=True)
env_id = ["-c", "user.name=B", "-c", "user.email=b@x"]


def sh(*a):
    return gitshim.git(list(a), ws)


import os  # noqa: E402
os.environ.update(GIT_AUTHOR_NAME="B", GIT_AUTHOR_EMAIL="b@x", GIT_COMMITTER_NAME="B", GIT_COMMITTER_EMAIL="b@x")
sh("init", "-q", "-b", "main")
# a realistic-ish workspace: 40 docs, each with a seed and many run folders; one commit per step
t0 = time.perf_counter()
N = 500
for i in range(N):
    d = ws / "writing" / f"doc{i % 40:02d}"
    run = d / "build" / "draft" / "runs" / f"r{i:04d}"
    run.mkdir(parents=True)
    (run / "out.md").write_text(("paragraph text " * 40 + "\n") * 30)
    (run / "record.yaml").write_text(f"step: s{i}\nmodel: fake\n")
    (d / "current.md").write_text(f"current {i}\n" * 50)
    rel = f"writing/doc{i % 40:02d}"
    sh("add", "-A", "--", rel)
    sh("commit", "-m", f"step {i}", "--", rel)
build = time.perf_counter() - t0
files = len(gitshim.git(["ls-files"], ws)[1].split())
print(f"built {N} commits via dulwich in {build:.1f}s ({build / N * 1000:.0f} ms/commit), {files} tracked files")


def t(fn, n=5):
    xs = []
    for _ in range(n):
        s = time.perf_counter()
        fn()
        xs.append(time.perf_counter() - s)
    return statistics.median(xs) * 1000


def real(*a):
    return subprocess.run([GIT, "-C", str(ws), *env_id, *a], capture_output=True, text=True)


rows = []
rows.append(("log --format=@%ct --name-only -- writing (Library)",
             t(lambda: sh("log", "--format=@%ct", "--name-only", "--", "writing"), 3),
             t(lambda: real("log", "--format=@%ct", "--name-only", "--", "writing"), 3)))
rows.append(("log --format=%H%x00%an%x00%at%x00%B (all)",
             t(lambda: sh("log", "--format=%H%x00%an%x00%at%x00%B")),
             t(lambda: real("log", "--format=%H%x00%an%x00%at%x00%B"))))
rows.append(("log -- writing/doc07 (one doc's history)",
             t(lambda: sh("log", "--format=%H", "--", "writing/doc07")),
             t(lambda: real("log", "--format=%H", "--", "writing/doc07"))))
rows.append(("status --porcelain --untracked-files=all (clean)",
             t(lambda: sh("status", "--porcelain", "--untracked-files=all")),
             t(lambda: real("status", "--porcelain", "--untracked-files=all"))))
(ws / "writing" / "doc03" / "current.md").write_text("dirty\n")
(ws / "writing" / "doc04" / "new.md").write_text("new\n")
rows.append(("status --porcelain (dirty)",
             t(lambda: sh("status", "--porcelain", "--untracked-files=all")),
             t(lambda: real("status", "--porcelain", "--untracked-files=all"))))
rows.append(("status -- writing/doc03 (one doc)",
             t(lambda: sh("status", "--porcelain", "-z", "--untracked-files=all", "--", "writing/doc03")),
             t(lambda: real("status", "--porcelain", "-z", "--untracked-files=all", "--", "writing/doc03"))))
k = [0]


def one_commit(fn):
    k[0] += 1
    d = ws / "writing" / "doc05" / "build" / "draft" / "runs" / f"bench{k[0]}"
    d.mkdir(parents=True)
    (d / "out.md").write_text("x\n" * 100)
    fn("add", "-A", "--", "writing/doc05")
    fn("commit", "-q", "-m", "bench", "--", "writing/doc05")


rows.append(("add + path commit (one doc)", t(lambda: one_commit(sh)), t(lambda: one_commit(real))))
real("gc", "-q")
rows.append(("log all after git gc (packed)",
             t(lambda: sh("log", "--format=%H%x00%an%x00%at%x00%B")),
             t(lambda: real("log", "--format=%H%x00%an%x00%at%x00%B"))))
rows.append(("status after git gc", t(lambda: sh("status", "--porcelain", "--untracked-files=all")),
             t(lambda: real("status", "--porcelain", "--untracked-files=all"))))
print("| operation | Dulwich (ms, median) | real git (ms, median) | ratio |")
print("|---|---:|---:|---:|")
for name, d, g in rows:
    print(f"| {name} | {d:.0f} | {g:.0f} | {d / g:.1f}x |")
fs = real("fsck", "--strict")
print("git fsck after bench rc", fs.returncode, fs.stderr.strip()[:200])
print("statuses agree:", sh("status", "--porcelain", "--untracked-files=all")[1] ==
      real("status", "--porcelain", "--untracked-files=all").stdout)
print("library logs agree:", sh("log", "--format=@%ct", "--name-only", "--", "writing")[1] ==
      real("log", "--format=@%ct", "--name-only", "--", "writing").stdout)
