"""The command destination's sample script: save the document from stdin as <folder>/<slug>.md, then say where."""
import os
import sys
from pathlib import Path

folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
target = folder / f"{os.environ['DOCKITCHEN_SLUG']}.md"
target.write_text(sys.stdin.read(), encoding="utf-8")
print(f"saved {target.as_posix()}")
