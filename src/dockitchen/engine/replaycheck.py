"""`dockitchen check-replay`: replay a document's recorded history with no model (0.0.9, design call 1).

Each step's recorded output is fed back through the `fake` backend, and the prompts, documents and input hashes the
replay makes must be the ones recorded. A product change that changes a prompt makes this fail; the fix is to record
the document again. So an example repo's history can be checked in CI with no model key and no `claude` on PATH.

How `check` works on one document:
1. The workspace's tracked files (`git ls-files`; a plain copy without `.git`, `.env` and the state folder when it is
   not a repo) are copied to a temp folder. The real workspace is never written.
2. In the copy, each replayed step's latest run and every run after it (`ids.run_order_key`, never mtimes: a fresh
   clone resets them) are removed, and `latest` names the newest run left that finished, or is deleted. Each step then
   sees the history it saw when it was recorded (a second draft sees the first).
3. `dockitchen replay <doc> seed --yes` runs in the copy as a subprocess, on the fake backend only
   (WRITER_BACKEND=fake whatever the caller's environment says; no Sapling key), with a timeout. A model call beyond
   the recorded answers stops the step: a difference, never a real call.
4. `document.md` and `prompt.md` of every step are compared, with both workspace roots written `<WS>`, and
   `inputs.yaml` as data.

Ported from the first workspace's test harness (tests/test_replay_fixtures.py::replay_problems), which ordered runs by
call.md mtime.
"""
from __future__ import annotations

import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Optional

import yaml

from dockitchen.engine import ids

OK, DIFFERS, BAD = 0, 1, 2
TIMEOUT = 300           # seconds for one document's replay
DIFF_CHARS = 4000
ROOT_MARK = "<WS>"


class CheckError(Exception):
    """Bad input: the message is one sentence with the next step."""


@dataclass
class Result:
    doc: str
    status: Literal["ok", "brief-only", "differs"]
    steps: int = 0
    answers: int = 0
    problems: list[str] = field(default_factory=list)


# -- recorded runs --------------------------------------------------------------------------------------------------

def _latest(doc_root: Path, sid: str) -> Optional[Path]:
    f = doc_root / "build" / sid / "latest"
    if not f.is_file():
        return None
    run = doc_root / "build" / sid / "runs" / f.read_text().strip()
    return run if run.is_dir() else None


def _review_outputs(run: Path, names: list[str]) -> list[str]:
    """One answer per reviewer, as the model gave it: the review in <text>, then that reviewer's notes. A review file
    that is missing gives no answer (the replay then runs out of answers and says so)."""
    notes = (run / "notes.md").read_text() if (run / "notes.md").exists() else ""
    per = dict(re.findall(r"^## (\S+)\n\n(.*?)(?=^## \S+\n|\Z)", notes, flags=re.M | re.S))
    out = []
    for n in names:
        f = run / "reviews" / f"{n}.md"
        if not f.is_file():
            continue
        text = f.read_text().strip()
        out.append(f"<text>\n{text}\n</text>" + (f"\n\n{per[n].strip()}" if per.get(n, "").strip() else ""))
    return out


def _judge_outputs(text: str) -> list[str]:
    """A judge's output.md holds both replies, each under `## Order: <order>`."""
    parts = re.split(r"^## Order: \S+\n\n", text, flags=re.M)
    return [p[:-1] if p.endswith("\n") else p for p in parts[1:]]


def recorded_answers(doc_root: Path, plan_steps: list[str], steps: dict) -> list[str]:
    """For each step that makes model calls, in plan order, the recorded output of its latest run: one per reviewer
    for a review (an engine reviewer such as Sapling makes no call), both replies for a judge, else output.md."""
    from dockitchen.engine import replay as rp
    from dockitchen.engine.personas import engine_of
    from dockitchen.engine.runner import _persona_refs
    out: list[str] = []
    for sid in plan_steps:
        st = steps[sid]
        if rp.model_calls(st) == 0:
            continue
        run = _latest(Path(doc_root), sid)
        if run is None:
            continue
        if st.action == "review":
            names = [r.split("/", 1)[1] for r in _persona_refs(st)]
            out += _review_outputs(run, [n for n in names if not engine_of(n)])
        elif (run / "output.md").is_file():
            text = (run / "output.md").read_text()
            out += _judge_outputs(text) if st.action == "judge" else [text]
    return out


# -- the copy -------------------------------------------------------------------------------------------------------

def _tracked(ws_root: Path) -> Optional[list[str]]:
    """The files git tracks under ws_root (relative to it), or None when ws_root is not in a git work tree."""
    try:
        r = subprocess.run(["git", "-C", str(ws_root), "ls-files", "-z"], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return [p for p in r.stdout.decode().split("\0") if p]


def copy_workspace(ws_root: Path, dest: Path, state: Optional[Path] = None) -> None:
    """The workspace's tracked files into dest (a plain copy without .git, .env and the state folder off git)."""
    ws_root = Path(ws_root)
    files = _tracked(ws_root)
    if files is None:
        skip = {".git", ".env"}
        if state is not None:
            with contextlib.suppress(ValueError):
                skip.add(Path(state).resolve().relative_to(ws_root.resolve()).parts[0])
        shutil.copytree(ws_root, dest, symlinks=True, ignore=lambda d, names: [
            n for n in names if Path(d) == ws_root and n in skip])
        return
    dest.mkdir(parents=True, exist_ok=True)
    for rel in files:
        src = ws_root / rel
        if not (src.is_file() or src.is_symlink()):
            continue        # deleted in the work tree
        to = dest / rel
        to.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            to.symlink_to(os.readlink(src))
        else:
            shutil.copy2(src, to)


def trim_runs(doc_root: Path) -> None:
    """For every step folder in build/ (publish steps and deleted steps too: their documents hold ids the replay must
    not see as used), remove the latest run and every run `ids.run_order_key` puts after it; `latest` names the newest
    run left that finished (it has inputs.yaml), or is deleted. Never by mtime."""
    build = Path(doc_root) / "build"
    for sd in sorted(p for p in build.iterdir() if p.is_dir()) if build.is_dir() else []:
        latest = sd / "latest"
        if not latest.is_file() or not (sd / "runs").is_dir():
            continue
        cut = ids.run_order_key(latest.read_text().strip())
        keep = []
        for run in sorted((p for p in (sd / "runs").iterdir() if p.is_dir()), key=ids.run_order_key):
            if ids.run_order_key(run) >= cut:
                shutil.rmtree(run)
            elif (run / "inputs.yaml").is_file():
                keep.append(run.name)
        if keep:
            latest.write_text(keep[-1])
        else:
            latest.unlink()


# -- comparing ------------------------------------------------------------------------------------------------------

def _norm(text: str, roots: list[Path]) -> str:
    variants = set()
    for r in roots:
        variants |= {str(r), str(Path(r).resolve())}
    for v in sorted(variants, key=len, reverse=True):
        text = text.replace(v, ROOT_MARK)
    return text


def _diff(a: str, b: str, name: str) -> str:
    return "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True),
                                        f"recorded/{name}", f"replayed/{name}"))[:DIFF_CHARS]


def _snapshot(doc_root: Path, plan_steps: list[str]) -> dict[str, Optional[dict]]:
    """{step: {"document.md", "prompt.md", "inputs.yaml": text or None} of its latest run, or None}."""
    out: dict[str, Optional[dict]] = {}
    for sid in plan_steps:
        run = _latest(doc_root, sid)
        out[sid] = None if run is None else {
            n: (run / n).read_text() if (run / n).is_file() else None
            for n in ("document.md", "prompt.md", "inputs.yaml")}
    return out


def _compare(recorded: dict, replayed: dict, roots: list[Path]) -> list[str]:
    problems = []
    for sid, old in recorded.items():
        new = replayed.get(sid)
        if old is None:
            problems.append(f"{sid} has no recorded run to compare with")
            continue
        if new is None:
            problems.append(f"{sid} did not run in the replay")
            continue
        for name in ("document.md", "prompt.md"):
            a, b = _norm(old[name] or "", roots), _norm(new[name] or "", roots)
            if a != b:
                problems.append(f"{sid} {name} differs:\n{_diff(a, b, sid + '/' + name)}")
        if old["inputs.yaml"] is not None:
            ia = yaml.safe_load(old["inputs.yaml"]) or {}
            ib = yaml.safe_load(new["inputs.yaml"] or "") or {}
            if ia != ib:
                keys = sorted(k for k in set(ia) | set(ib) if ia.get(k) != ib.get(k))
                problems.append(f"{sid} inputs.yaml differs on: {', '.join(keys)}")
    return problems


# -- one document ---------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def _in_workspace(root: Path):
    """Point this process at the workspace `root` (no $WRITER_DOCS) for the block, then restore."""
    from dockitchen import workspace
    keep = {k: os.environ.get(k) for k in (workspace.ENV, "WRITER_DOCS")}
    os.environ[workspace.ENV] = str(root)
    os.environ.pop("WRITER_DOCS", None)
    try:
        yield
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _run_user(doc_root: Path, plan_steps: list[str]) -> Optional[str]:
    """The user of the first recorded run named `<n>-<user>-<stamp>` (old `001` runs name nobody)."""
    for sid in plan_steps:
        run = _latest(doc_root, sid)
        m = re.fullmatch(r"\d+-([a-z0-9]{1,16})-\d{12}", run.name) if run else None
        if m:
            return m.group(1)
    return None


def _replay_env(copy: Path, answers: Path, user: Optional[str]) -> dict:
    env = dict(os.environ)
    for k in ("WRITER_DOCS", "SAPLING_API_KEY"):
        env.pop(k, None)
    env.update({"DOCKITCHEN_WORKSPACE": str(copy), "WRITER_BACKEND": "fake", "WRITER_FAKE_RESPONSES": str(answers),
                "WRITER_TEMPLATE_STEPS": "0"})
    if user:
        env["DOCKITCHEN_USER"] = user
    return env


def _docs_rel(ws_root: Path) -> Path:
    from dockitchen import workspace
    s = workspace.settings(ws_root)
    try:
        return Path(s.docs).resolve().relative_to(Path(s.root).resolve())
    except ValueError:
        raise CheckError(f"the documents folder {s.docs} is outside the workspace {s.root}, so it can't be copied; "
                         "set `docs:` to a folder inside the workspace") from None


def check(ws_root: Path, doc: str) -> Result:
    """Replay `doc` of the workspace at ws_root on its recorded answers, in a temp copy; what differs."""
    from dockitchen import workspace
    from dockitchen.engine import replay as rp
    from dockitchen.engine.config import is_doc
    from dockitchen.engine.graph import SEED
    from dockitchen.engine.steps import list_steps
    ws_root = Path(ws_root).resolve()
    rel = _docs_rel(ws_root)
    if not is_doc(ws_root / rel / doc):
        raise CheckError(f"no document {doc} in {ws_root / rel}; run `dockitchen check-replay` with no name to check "
                         "every document")
    with tempfile.TemporaryDirectory(prefix="dockitchen-check-replay-") as tmp:
        copy = Path(tmp) / "ws"
        copy_workspace(ws_root, copy, workspace.settings(ws_root).state)
        doc_root = copy / rel / doc
        if not doc_root.is_dir():
            raise CheckError(f"{doc} is not tracked in git; commit it, then run check-replay again")
        workspace._load.cache_clear()
        with _in_workspace(copy):
            plan = rp.plan_replay(doc, SEED)
            if not plan.steps:
                return Result(doc, "brief-only")
            steps = {s.id: s for s in list_steps(doc)}
            answers = recorded_answers(doc_root, plan.steps, steps)
        recorded = _snapshot(doc_root, plan.steps)
        user = _run_user(doc_root, plan.steps)
        trim_runs(doc_root)
        af = Path(tmp) / "answers.json"
        af.write_text(json.dumps(answers))
        problems = []
        try:
            r = subprocess.run([sys.executable, "-m", "dockitchen", "replay", doc, SEED, "--yes"], cwd=copy,
                               env=_replay_env(copy, af, user), capture_output=True, text=True, timeout=TIMEOUT,
                               stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                tail = "\n".join((r.stdout + r.stderr).strip().splitlines()[-12:])
                problems.append(f"replay exited {r.returncode}:\n{_norm(tail, [copy, ws_root])}")
        except subprocess.TimeoutExpired:
            problems.append(f"replay did not finish in {TIMEOUT} s")
        problems += _compare(recorded, _snapshot(doc_root, plan.steps), [copy, ws_root])
        workspace._load.cache_clear()
    return Result(doc, "differs" if problems else "ok", len(plan.steps), len(answers), problems)


def documents(ws_root: Path) -> list[str]:
    """Every document in the workspace, by name."""
    from dockitchen import workspace
    from dockitchen.engine.config import is_doc
    docs = Path(workspace.settings(ws_root).docs)
    return sorted(p.name for p in docs.iterdir() if p.is_dir() and is_doc(p)) if docs.is_dir() else []


# -- the command ----------------------------------------------------------------------------------------------------

def _print(res: Result) -> None:
    if res.status == "ok":
        print(f"{res.doc}: ok ({res.steps} steps, {res.answers} recorded answers)")
    elif res.status == "brief-only":
        print(f"{res.doc}: brief only, nothing to replay")
    else:
        print(f"{res.doc}: {len(res.problems)} differences")
        for p in res.problems:
            head, _, rest = p.partition("\n")
            print(f"  {res.doc} {head}")
            for line in rest.splitlines():
                print(f"    {line}")


def cmd_check_replay(args) -> int:
    from dockitchen import workspace
    from dockitchen.engine.cli import BadInput
    try:
        root = workspace.settings().root
        names = list(args.docs) or documents(root)
        results = []
        for doc in names:
            res = check(root, doc)
            results.append(res)
            if not args.json:
                _print(res)
    except CheckError as e:
        raise BadInput(str(e))
    differ = sum(1 for r in results if r.status == "differs")
    if args.json:
        print(json.dumps({"documents": [asdict(r) for r in results], "differ": differ}, indent=1))
    else:
        print(f"{len(results)} documents, {differ} differ")
        if differ:
            print("if a product change moved the prompts on purpose, record the documents again (record.sh)",
                  file=sys.stderr)
    return DIFFERS if differ else OK


def add_parser(sub) -> None:
    p = sub.add_parser("check-replay", help="replay every recorded step with no model; prompts, documents and "
                                            "input hashes must match")
    p.add_argument("docs", nargs="*", metavar="doc", help="documents to check (default: all)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_check_replay)
