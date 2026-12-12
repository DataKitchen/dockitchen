"""`dockitchen ci`: regenerate the documents made from repo files that changed (Step 2.3, Design call 5).

A template input of `type: file` names a workspace file; the document's seed holds that file's text (templates_lib).
`ci --since REF` finds the documents whose file inputs changed between REF and HEAD, rebuilds each seed from the
document's own snapshot (the template it was made with, never the template today) and the files now, and runs
`dockitchen replay <doc> seed --stale-only --yes`. Without `--yes` it only lists what it would do. With `--pr` it puts
one commit per document on a new branch `dockitchen-ci/<YYYYmmdd-HHMMSS>`, pushes that branch and opens one pull
request with `gh`; the base branch is never pushed. Any model backend works: the replay uses the workspace's.
"""
from __future__ import annotations

import datetime as dt
import os
import posixpath
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

from dockitchen import gitsync, portable
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths, docs_root, is_doc
from dockitchen.engine.graph import SEED

BRANCH_PREFIX = "dockitchen-ci/"


class CiError(Exception):
    """git or gh failed, or the checkout can't take a ci run; the message says what to fix."""


def _root() -> Path:
    from dockitchen.workspace import settings
    return Path(settings().root).resolve()


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    p = gitsync._run(_root(), *args)
    if check and p.returncode != 0:
        raise CiError(f"git {args[0]} failed: {gitsync._err(p)}")
    return p


def changed_files(since: str) -> list[str]:
    """The files changed between `since` and HEAD (`git diff --name-only <since> HEAD`), as POSIX paths relative to the
    workspace root (a file outside it starts with `../`). Renames count as a deletion plus an addition, so a moved
    file shows under its old path."""
    top = Path(_git("rev-parse", "--show-toplevel").stdout.strip()).resolve()
    out = _git("diff", "--name-only", "--no-renames", "-z", since, "HEAD").stdout
    root = _root()
    return sorted(Path(os.path.relpath(top / name, root)).as_posix() for name in out.split("\0") if name)


def _docs() -> list[str]:
    root = docs_root()
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir() if d.is_dir() and d.name not in tl.RESERVED and is_doc(d)
                  and (d / "recipe" / "template" / "source.yaml").is_file())


def _given(doc: str) -> dict:
    f = doc_paths(doc).recipe / "inputs.yaml"
    data = yaml.safe_load(f.read_text()) if f.is_file() else None
    return data if isinstance(data, dict) else {}


def watched(doc: str) -> dict[str, str]:
    """The document's file inputs, key -> path: the snapshot's `type: file` inputs and their values in
    recipe/inputs.yaml."""
    snap = tl.read_snapshot(doc)
    if snap is None:
        return {}
    given = _given(doc)
    return {i["key"]: str(given[i["key"]]) for i in snap.template.get("inputs") or []
            if isinstance(i, dict) and i.get("type") == "file" and given.get(i.get("key"))}


@dataclass
class CiItem:
    doc: str
    files: list[str] = field(default_factory=list)
    skipped: Optional[str] = None


def _skip_reason(path: str) -> Optional[str]:
    norm = posixpath.normpath(path)
    if posixpath.isabs(norm) or norm == ".." or norm.startswith("../"):
        return f"{path} is outside the workspace"
    if tl._input_file(path) is None:
        return f"{path} no longer exists (deleted or moved); update recipe/inputs.yaml or make the document again"
    return None


def plan(since: str) -> list[CiItem]:
    """One item per document with a file input changed since `since`; `skipped` says why one can't be regenerated
    (a watched file deleted, moved or outside the workspace)."""
    changed = set(changed_files(since))
    items = []
    for doc in _docs():
        paths = watched(doc)
        hit = sorted({p for p in paths.values() if posixpath.normpath(p) in changed})
        if not hit:
            continue
        reasons = [r for r in (_skip_reason(p) for p in sorted(set(paths.values()))) if r]
        items.append(CiItem(doc=doc, files=hit, skipped="; ".join(reasons) or None))
    return items


def new_seed(doc: str) -> str:
    """The document's seed rebuilt from its snapshot's template and parts and the watched files' text today."""
    snap = tl.read_snapshot(doc)
    if snap is None:
        raise tl.TemplateError(f"{doc} has no template snapshot")
    return tl.assemble_seed(snap.template, _given(doc), files=snap.files)


def _replay_argv(doc: str) -> list[str]:
    from dockitchen.engine.replaycheck import LAUNCHER
    return [sys.executable, "-c", LAUNCHER, "replay", doc, SEED, "--stale-only", "--yes"]


def regenerate(doc: str) -> int:
    """Write the rebuilt seed to recipe/seed.md, then `dockitchen replay <doc> seed --stale-only --yes` in its own
    process (its output goes to this one's); its exit code."""
    doc_paths(doc).seed.write_text(new_seed(doc))
    sys.stdout.flush()
    return subprocess.run(_replay_argv(doc), cwd=_root(), stdin=subprocess.DEVNULL).returncode


# -- the command ----------------------------------------------------------------------------------------------------

def _print_plan(items: list[CiItem]) -> None:
    from dockitchen.engine import replay as rp
    for it in items:
        if it.skipped:
            print(f"skip {it.doc}: {it.skipped}")
            continue
        print(f"{it.doc}: {', '.join(it.files)} changed")
        try:
            same = new_seed(it.doc) == doc_paths(it.doc).seed.read_text()
        except (tl.TemplateError, OSError) as e:
            print(f"  the seed can't be rebuilt: {e}")
            continue
        if same:
            print("  the seed's text is the same; replay has nothing to run")
            continue
        p = rp.plan_replay(it.doc, SEED)
        print(f"  replay {it.doc} seed --stale-only: {', '.join(p.steps) or 'no steps'} "
              f"(at most {p.model_calls} model call{'' if p.model_calls == 1 else 's'})")


def _dirty(*paths: str) -> list[str]:
    """`git status --porcelain` lines: the whole tree, or only under `paths`."""
    return [ln for ln in _git("status", "--porcelain", *(("--", *paths) if paths else ())).stdout.splitlines()
            if ln.strip()]


def _current_branch() -> str:
    b = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if b == "HEAD":
        raise CiError("HEAD is detached: check a branch out or name the base with --base")
    return b


def _doc_rel(doc: str) -> str:
    return Path(os.path.relpath(doc_paths(doc).root.resolve(), _root())).as_posix()


def _report(results: list[tuple[CiItem, Optional[int], Optional[str]]], since: str) -> str:
    lines = [f"DocKitchen regenerated the documents made from files that changed since `{since}`.", ""]
    for it, code, sha in results:
        if it.skipped:
            lines.append(f"- `{it.doc}`: skipped, {it.skipped}")
        elif sha:
            lines.append(f"- `{it.doc}`: {', '.join(it.files)} changed; replay exit {code}; commit {sha[:12]}")
        else:
            lines.append(f"- `{it.doc}`: {', '.join(it.files)} changed; replay exit {code}; nothing to commit")
    return "\n".join(lines) + "\n"


def _open_pr(items: list[CiItem], since: str, base: Optional[str]) -> int:
    if _dirty():
        raise CiError("the working tree has uncommitted changes; commit or stash them first (ci --pr commits only "
                      "what it regenerates)")
    start = _current_branch()
    base = base or start
    branch = BRANCH_PREFIX + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    _git("checkout", "-q", "-b", branch)
    results, worst, keep_branch = [], 0, True
    try:
        for it in items:
            if it.skipped:
                results.append((it, None, None))
                continue
            code = regenerate(it.doc)
            worst = max(worst, code)
            rel = _doc_rel(it.doc)
            sha = None
            if _dirty(rel):
                try:
                    sha = gitsync.commit(_root(), [rel], f"Regenerate {it.doc} after a change to {', '.join(it.files)}")
                except gitsync.SyncError as e:
                    raise CiError(str(e))
            results.append((it, code, sha))
        if not any(sha for _, _, sha in results):
            print("nothing to commit: the regenerated documents are unchanged; no branch, no pull request")
            keep_branch = False
            return worst
        _git("push", "-q", "-u", "origin", branch)
        n = sum(1 for _, _, sha in results if sha)
        fd, body = tempfile.mkstemp(prefix="dockitchen-ci-", suffix=".md")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(_report(results, since))
            p = subprocess.run([portable.exe("gh"), "pr", "create", "--base", base, "--head", branch,
                                "--title", f"DocKitchen: regenerate {n} document(s)", "--body-file", body],
                               cwd=_root(), capture_output=True, text=True)
        finally:
            os.unlink(body)
        if p.returncode != 0:
            msg = " ".join((p.stderr or p.stdout).split())[-300:]
            raise CiError(f"gh pr create failed: {msg}; the branch {branch} is pushed")
        print(f"pull request: {p.stdout.strip().splitlines()[-1] if p.stdout.strip() else '(gh printed no URL)'}")
        return worst
    finally:
        todo = [_doc_rel(it.doc) for it in items if not it.skipped]
        if _dirty(*todo):     # a failure part-way left a document uncommitted: stay on the branch, not the base
            print(f"left on {branch}: it has uncommitted changes (git status)")
        else:
            gitsync._run(_root(), "checkout", "-q", start)
            if not keep_branch:
                gitsync._run(_root(), "branch", "-q", "-D", branch)


def cmd_ci(args) -> int:
    from dockitchen.engine.cli import BadInput, OK
    if args.pr and not args.yes:
        raise BadInput("--pr needs --yes (it regenerates, commits and pushes a branch)")
    try:
        items = plan(args.since)
        todo = [it for it in items if not it.skipped]
        if not args.yes:
            if not items:
                print("nothing to regenerate")
                return OK
            _print_plan(items)
            print("nothing written; rerun with --yes to regenerate (with --pr: on a new branch, in one pull request)")
            return OK
        for it in items:
            if it.skipped:
                print(f"skip {it.doc}: {it.skipped}")
        if not todo:
            print("nothing to regenerate")
            return OK
        if args.pr:
            return _open_pr(items, args.since, args.base)
        worst = 0
        for it in todo:
            print(f"regenerate {it.doc}: {', '.join(it.files)} changed")
            worst = max(worst, regenerate(it.doc))
        return worst
    except (CiError, tl.TemplateError) as e:
        raise BadInput(str(e))


def add_parser(sub) -> None:
    p = sub.add_parser("ci", help="regenerate the documents made from files that changed (template inputs of "
                                  "type: file); --pr opens one pull request")
    p.add_argument("--since", default="HEAD~1", metavar="REF", help="compare REF with HEAD (default HEAD~1)")
    p.add_argument("--yes", action="store_true", help="regenerate (model calls); without it, only list the plan")
    p.add_argument("--pr", action="store_true", help="with --yes: commit each document on a new dockitchen-ci/<stamp> "
                                                     "branch, push it and open a pull request with gh")
    p.add_argument("--base", metavar="BRANCH", help="the pull request's base (default: the current branch)")
    p.set_defaults(fn=cmd_ci)
