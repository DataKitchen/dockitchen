"""THROWAWAY SPIKE: pytest plugin. `uv run pytest -p spike.shim_plugin ...` runs tests with no git on PATH and every
in-process `git` subprocess answered by spike/gitshim.py (Dulwich). Child processes get no shim: they fail."""
import atexit
import collections
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gitshim  # noqa: E402

import tempfile  # noqa: E402

_nogit = Path(tempfile.mkdtemp(prefix="nogit-"))


def _mirror(d: str) -> str:
    """A PATH entry that holds git (on macOS that is /usr/bin, with `true`, `sh` and the rest) becomes a folder of
    links to everything in it except git."""
    if not (Path(d) / "git").exists():
        return d
    m = _nogit / str(abs(hash(d)))
    m.mkdir()
    for f in Path(d).iterdir():
        if f.name not in ("git", "git.exe"):
            (m / f.name).symlink_to(f)
    return str(m)


os.environ["PATH"] = os.pathsep.join(_mirror(p) for p in os.environ["PATH"].split(os.pathsep))
assert __import__("shutil").which("git") is None
gitshim.install()


@atexit.register
def _report():
    c = collections.Counter(a[0] if a[0] not in ("-C", "--no-optional-locks") else
                            next((x for x in a if not x.startswith("-") and not os.path.isabs(x)), "?")
                            for a in gitshim.CALLS)
    out = Path(os.environ.get("SHIM_REPORT", "/dev/stderr"))
    with open(out, "a") as f:
        f.write(f"git calls via shim: {len(gitshim.CALLS)} {dict(c)}\n")
        seen = set()
        for m in gitshim.MISSES:
            k = " ".join(m)[:160]
            if k not in seen:
                seen.add(k)
                f.write(f"MISS: {k}\n")
