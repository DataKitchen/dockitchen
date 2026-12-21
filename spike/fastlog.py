"""THROWAWAY SPIKE: the Library's `git log --format=@%ct --name-only -- writing` done the Dulwich way: walker
entries' own tree diffs (which skip unchanged subtrees) instead of flattening two whole trees per commit."""
import sys
import time
from dulwich.repo import Repo

r = Repo(sys.argv[1])
prefix = sys.argv[2].encode()
t = time.perf_counter()
out = []
for e in r.get_walker(paths=[prefix]):
    out.append(f"@{e.commit.commit_time}\n")
    names = sorted({(c.new.path or c.old.path).decode() for c in e.changes() if c is not None
                    and ((c.new.path or c.old.path) + b"/").startswith(prefix + b"/")})
    out.append("\n" + "".join(n + "\n" for n in names))
dt = time.perf_counter() - t
import subprocess
g = subprocess.run(["git", "-C", sys.argv[1], "log", "--format=@%ct", "--name-only", "--", sys.argv[2]],
                   capture_output=True, text=True).stdout
print(f"walker+changes: {dt*1000:.0f} ms; agrees with git: {''.join(out) == g}")
