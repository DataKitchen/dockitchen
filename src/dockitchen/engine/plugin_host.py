"""Run one Python step in another interpreter (a template plugin with `venv:`, Stage 2).

    <venv python> writer/engine/plugin_host.py <job.json> <result.json>

job.json: {plugin, doc_text, target, note, params, run_dir, doc_root}. The plugin's run(doc, target, note, ctx) gets
the parsed Document and a Ctx (params, doc_root, save_file, add_asset, log). result.json: {doc_text, logs, saved,
assets} or {error, traceback}. Only the standard library and writer/engine are imported here, so any venv with
Python 3.10+ can host a plugin (images need Playwright: context-observability/.venv).
"""
import json
import sys
import traceback
from pathlib import Path

WRITER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WRITER))
sys.path.insert(0, str(WRITER / "images"))

from engine.document import Document  # noqa: E402
from engine.pyexec import Ctx, load_py_step  # noqa: E402


def main(job_path: str, result_path: str) -> int:
    job = json.loads(Path(job_path).read_text())
    ctx = Ctx(job["run_dir"], params=job.get("params"), doc_root=job.get("doc_root"))
    try:
        d = Document.parse(job["doc_text"])
        out = load_py_step(Path(job["plugin"]))(d, job.get("target"), job.get("note", ""), ctx)
        d = out if isinstance(out, Document) else d
        res = {"doc_text": d.render(), "logs": ctx.logs, "saved": ctx.saved, "assets": ctx.assets}
    except Exception as e:  # noqa: BLE001
        res = {"error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc(), "logs": ctx.logs}
    Path(result_path).write_text(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
