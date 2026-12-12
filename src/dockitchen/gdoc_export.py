"""Export a Writer document's shared version (`main`) as a .docx (images embedded) for the "Google Doc" publish target.

    dockitchen gdoc-export <doc>      # -> writing/<doc>/out/<doc>.docx, prints its path + sha256

Claude then uploads it with the Google Drive connector (create_file, contentMimeType
application/vnd.openxmlformats-officedocument.wordprocessingml.document, base64Content as a file reference), which
converts it to a Google Doc. Every publish is recorded in writing/<doc>/published.json (see record()).
Needs pandoc on PATH (brew install pandoc).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from dockitchen import portable  # noqa: E402
from dockitchen.engine.config import doc_paths  # noqa: E402


def clean_markdown(md: str) -> str:
    """Drop Writer's <!-- id --> markers and turn '*Caption: x*' lines into plain italic captions."""
    md = re.sub(r"^<!--.*?-->\s*$\n?", "", md, flags=re.M)
    md = re.sub(r"^\*Caption:\s*(.*)\*$", r"*\1*", md, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", md).strip() + "\n"


def export(doc: str) -> Path:
    if not shutil.which("pandoc"):
        raise SystemExit("pandoc not found: brew install pandoc")
    from dockitchen.engine import heads
    root = doc_paths(doc).root
    if heads.main_source(doc) is None:
        raise SystemExit(f"{doc} has no draft on main yet: run a Writer step first")
    out = root / "out" / f"{doc}.docx"
    out.parent.mkdir(exist_ok=True)
    src = out.with_suffix(".md")
    src.write_text(clean_markdown(heads.main_text(doc)))      # the shared version, never a person's current.md
    subprocess.run([portable.exe("pandoc"), str(src), "-f", "markdown", "-t", "docx", "-o", str(out), f"--resource-path={root}"],
                   check=True, cwd=root)
    return out


def record(doc: str, target: str, **fields) -> dict:
    """Remember where this document was published (one entry per target; a republish replaces it)."""
    f = doc_paths(doc).root / "published.json"
    data = json.loads(f.read_text()) if f.exists() else {}
    data[target] = {**fields, "at": dt.datetime.now().astimezone().isoformat(timespec="minutes")}
    f.write_text(json.dumps(data, indent=1) + "\n")
    return data


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Export a document's latest draft as writing/<doc>/out/<doc>.docx "
                                             "(prints its path and sha256). Needs pandoc on PATH.")
    ap.add_argument("doc")
    p = export(ap.parse_args(argv).doc)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    print(p)
    print("sha256:" + sha)
    from dockitchen import jsonout
    jsonout.put(path=str(p), sha256=sha)
    return 0


if __name__ == "__main__":
    sys.exit(main())
