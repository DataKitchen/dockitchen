"""Run store: every run of a step is kept in build/<step>/runs/<run>/ (`001` before 0.0.6, `<n>-<user>-<stamp>` after); `latest` names the one that counts."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Optional

import yaml

from dockitchen.engine import ids
from dockitchen.engine.config import doc_paths
from dockitchen.engine.document import Document
from dockitchen.engine.graph import Graph, SEED
from dockitchen.engine.steps import Step
from dockitchen.engine import memo

_SKIP = {"call.md", "inputs.yaml"}


def sha(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()[:12]


def _step_dir(doc: str, step_id: str) -> Path:
    return doc_paths(doc).build / step_id


def new_run(doc: str, step_id: str) -> Path:
    runs = _step_dir(doc, step_id) / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run = runs / ids.new_run_id(doc, step_id)      # <n>-<user>-<yymmddHHMMSS> (engine/ids.py)
    run.mkdir()
    return run


def _files(run_dir: Path) -> dict[str, str]:
    return {p.relative_to(run_dir).as_posix(): sha(p.read_bytes())
            for p in sorted(run_dir.rglob("*")) if p.is_file() and p != run_dir / "call.md"}


def _split_call(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not m:
        return {}, text
    return memo.safe_load(m.group(1)) or {}, m.group(2)


def commit_run(doc: str, step_id: str, run_dir: Path, inputs: dict[str, str]) -> None:
    run_dir = Path(run_dir)
    (run_dir / "inputs.yaml").write_text(yaml.safe_dump(dict(inputs), sort_keys=True))
    call = run_dir / "call.md"
    meta, body = _split_call(call.read_text()) if call.exists() else ({}, "")
    meta["files"] = _files(run_dir)
    front = yaml.safe_dump(meta, sort_keys=False).rstrip("\n")
    call.write_text(f"---\n{front}\n---\n{body}")
    (_step_dir(doc, step_id) / "latest").write_text(run_dir.name)


def latest_run(doc: str, step_id: str) -> Optional[Path]:
    f = _step_dir(doc, step_id) / "latest"
    if not f.exists():
        return None
    run = _step_dir(doc, step_id) / "runs" / f.read_text().strip()
    return run if run.is_dir() else None


def latest_document(doc: str, step_id: str) -> Optional[Document]:
    if step_id == SEED:
        return Document.parse("")
    run = latest_run(doc, step_id)
    if run is None or not (run / "document.md").exists():
        return None
    return Document.parse((run / "document.md").read_text())


def input_hashes(doc: str, step: Step, parent_doc_text: str, persona_hashes: dict[str, str],
                 template_hash: str, code_hash: Optional[str]) -> dict[str, str]:
    step_text = Path(step.path).read_text() if step.path and Path(step.path).exists() else step.body
    out = {"step": sha(step_text), "parent": sha(parent_doc_text)}
    for ref in sorted(persona_hashes):
        out[f"persona:{ref}"] = persona_hashes[ref]
    out["template"] = template_hash
    if code_hash is not None:
        out["code"] = code_hash
    out["model"] = sha(step.model or "")
    return out


def tampered(doc: str, step_id: str) -> list[Path]:
    run = latest_run(doc, step_id)
    if run is None or not (run / "call.md").exists():
        return []
    recorded = _split_call((run / "call.md").read_text())[0].get("files") or {}
    bad = []
    for rel, h in recorded.items():
        if rel in _SKIP:
            continue
        p = run / rel
        if not p.is_file() or sha(p.read_bytes()) != h:
            bad.append(p)
    return bad


def _inputs_of(doc: str, step_id: str) -> Optional[dict]:
    run = latest_run(doc, step_id)
    if run is None or not (run / "inputs.yaml").exists():
        return None
    return memo.safe_load((run / "inputs.yaml").read_text()) or {}


def stale_steps(doc: str, graph: Graph, current_inputs: dict[str, dict]) -> set[str]:
    stale: set[str] = set()
    for sid in graph.order():  # parents come before children
        own = (sid not in current_inputs or _inputs_of(doc, sid) is None
               or _inputs_of(doc, sid) != dict(current_inputs[sid]) or bool(tampered(doc, sid)))
        if own or graph.parent(sid) in stale:
            stale.add(sid)
    return stale
