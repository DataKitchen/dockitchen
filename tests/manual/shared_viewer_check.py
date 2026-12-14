"""Shared viewer check (spec: "One application, documents as data"). Run by hand; pytest does not collect it.

    python tests/manual/shared_viewer_check.py --workspace PATH

One shared claude.ai viewer would hold every document's `data.json` (and the images its drafts show) as files of one
artifact. This builds every document's data in memory (`flow_canvas.build`, nothing is written), and prints the
largest file and the total in MiB against the per-file limit (32 MiB) and the per-call limit (64 MiB), and how many
`publish_files` patch calls a full republish needs (at most 64 MiB and 256 files a call). Exit 0 when every file fits
the per-file limit and every document fits one call; 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

MIB = 1024 * 1024
FILE_LIMIT, CALL_LIMIT, CALL_FILES = 32 * MIB, 64 * MIB, 256


def batches(sizes: list[int]) -> int:
    """Calls a full republish needs when files are packed in order, each call at most 64 MiB and 256 files."""
    calls, used, n = 0, 0, 0
    for s in sizes:
        if n and (used + s > CALL_LIMIT or n >= CALL_FILES):
            calls, used, n = calls + 1, 0, 0
        used, n = used + s, n + 1
    return calls + (1 if n else 0)


def document_files(name: str, root: Path, data: dict) -> dict[str, int]:
    """The bytes each file of one document's canvas is published with: data.json and the images its drafts show."""
    files = {"data.json": len(json.dumps(data, ensure_ascii=False).encode())}
    for m in set(re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", json.dumps(data))):
        f = (root / m).resolve()
        if root in f.parents and f.is_file() and not re.match(r"[a-z]+:", m):
            files[m] = f.stat().st_size
    return files


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--workspace", required=True, help="the workspace folder (holds dockitchen.yaml)")
    ws = Path(ap.parse_args(argv).workspace).resolve()
    os.environ["DOCKITCHEN_WORKSPACE"] = str(ws)
    from dockitchen import flow_canvas, library
    from dockitchen.engine.config import doc_paths

    viewer = len(library.page_html(flow_canvas.HERE / "flow_canvas.html").encode())
    rows, skipped = [], []
    for d in sorted(library._doc_dirs()):
        if d.name in library.SKIP or not (d / "recipe" / "seed.md").exists():
            continue
        try:
            data = flow_canvas.build(d.name)
        except Exception as e:      # noqa: BLE001  a document that cannot build is reported, not hidden
            skipped.append((d.name, f"{type(e).__name__}: {e}"))
            continue
        rows.append((d.name, document_files(d.name, doc_paths(d.name).root, data)))

    per_doc = {n: sum(f.values()) + viewer for n, f in rows}                 # today: each canvas its own page
    every = [("viewer", viewer)] + [(f"{n}/{a}", s) for n, f in rows for a, s in f.items()]
    largest = max(every, key=lambda x: x[1]) if every else ("-", 0)
    total = sum(s for _, s in every)
    biggest_doc = max(per_doc.items(), key=lambda x: x[1]) if per_doc else ("-", 0)
    calls = batches([s for _, s in every])
    ok_file = largest[1] <= FILE_LIMIT
    ok_call = biggest_doc[1] <= CALL_LIMIT
    print(f"workspace {ws}: {len(rows)} documents ({len(skipped)} could not be built), viewer page {viewer / MIB:.3f} MiB")
    print(f"largest file: {largest[1] / MIB:.3f} MiB ({largest[0]}) of {FILE_LIMIT // MIB} MiB per file: "
          f"{'PASS' if ok_file else 'FAIL'}")
    print(f"total of all files: {total / MIB:.3f} MiB; largest single document call: {biggest_doc[1] / MIB:.3f} MiB "
          f"({biggest_doc[0]}) of {CALL_LIMIT // MIB} MiB per call: {'PASS' if ok_call else 'FAIL'}")
    print(f"full republish into one shared viewer: {calls} patch call(s) (max {CALL_LIMIT // MIB} MiB, {CALL_FILES} files each)")
    for n, why in skipped:
        print(f"could not build {n}: {why}")
    return 0 if ok_file and ok_call and not skipped else 1


if __name__ == "__main__":
    sys.exit(main())
