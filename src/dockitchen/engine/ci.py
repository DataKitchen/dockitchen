"""`dockitchen ci`: regenerate the documents made from repo files that changed (Step 2.3, Design call 5).

A template input of `type: file` names a workspace file; the document's seed holds that file's text (templates_lib).
`ci --since REF` finds the documents whose file inputs changed between REF and HEAD, rebuilds each seed from the
document's own snapshot (the template it was made with, never the template today) and the files now, and runs
`dockitchen replay <doc> seed --stale-only --yes`. Without `--yes` it only lists what it would do. With `--pr` it puts
one commit per document on a new branch `dockitchen-ci/<YYYYmmdd-HHMMSS>`, pushes that branch and opens one pull
request with `gh`; the base branch is never pushed. Any model backend works: the replay uses the workspace's.

`--pr --worktree DIR` (the server's way, `run_pr`) does the whole branch phase in a separate git worktree at DIR, made
from HEAD and removed at the end, so the checkout it is run from keeps its branch, HEAD and files while other commands
work in it. There the pull request is opened only when $GH_TOKEN is set (the server hands it over from its own
DOCKITCHEN_CI_GH_TOKEN); without it the branch is pushed and the run says so.
"""
from __future__ import annotations

import contextlib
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

from dockitchen import gitsync, jsonout, portable
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths, docs_root, is_doc
from dockitchen.engine.graph import SEED

BRANCH_PREFIX = "dockitchen-ci/"
INTERRUPTED = 130       # Ctrl-C: the shell's code for SIGINT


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
    if not os.path.lexists(_root() / norm):
        return f"{path} no longer exists (deleted or moved); update recipe/inputs.yaml or make the document again"
    try:
        tl.read_input_file(path)
    except tl.TemplateError as e:
        return str(e)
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
    process (its output goes to this one's; $DOCKITCHEN_SYNC=manual, so it never commits); its exit code."""
    doc_paths(doc).seed.write_text(new_seed(doc))
    sys.stdout.flush()
    from dockitchen.gitsync import ENV_SYNC
    env = portable.dockitchen_env({**os.environ, ENV_SYNC: "manual"})   # the replay never commits: `ci` commits
    return subprocess.run(_replay_argv(doc), cwd=_root(), stdin=subprocess.DEVNULL, env=env).returncode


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
    """`git status --porcelain` lines: the whole tree, or only under `paths`. Untracked files always count, whatever
    the user's status.showUntrackedFiles says (the cleanup after a run deletes untracked files)."""
    return [ln for ln in _git("status", "--porcelain", "--untracked-files=all", *(("--", *paths) if paths else ())).stdout.splitlines()
            if ln.strip()]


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


def _changed_here() -> list[str]:
    """Every file changed, added or deleted under the workspace root, relative to it (ignored files excluded)."""
    out = _git("ls-files", "--modified", "--deleted", "--others", "--exclude-standard", "-z").stdout
    return sorted({n for n in out.split("\0") if n})


def _go_back(start: str, detached: bool, branch: str, pushed: bool) -> None:
    """Put the checkout back as it was before `ci --pr`: drop whatever the run left uncommitted (the tree was clean at
    the start, so all of it is the run's) and check the starting branch (or detached sha) out. The ci branch is
    deleted only when it holds no commit; regenerated commits that were not pushed (a failed push, Ctrl-C) are model
    calls already paid for, so the branch is kept and named. Never raises: a failure here must not hide the one that
    brought us here."""
    try:
        if _dirty():
            _git("reset", "-q", "--hard")
            _git("clean", "-fdq")
        _git("checkout", "-q", *(("--detach", start) if detached else (start,)))
        ahead = int(_git("rev-list", "--count", f"{start}..{branch}").stdout.strip() or 0)
        if not ahead:
            _git("branch", "-q", "-D", branch)
        elif not pushed:
            print(f"your regenerated documents are on branch {branch} (not pushed)")
    except Exception as e:  # noqa: BLE001 - reported, the original error stays the one raised
        print(f"warning: could not return to {start} ({e}); the run left you on {branch} (git status)")


@dataclass
class _PrRun:
    """What the branch phase of `ci --pr` has done so far: (item, replay exit code, commit sha) per document, and
    whether the branch is on origin."""
    results: list = field(default_factory=list)
    pushed: bool = False


def _open_pr(items: list[CiItem], since: str, base: Optional[str]) -> int:
    if _dirty():
        raise CiError("the working tree has uncommitted changes; commit or stash them first (ci --pr commits only "
                      "what it regenerates)")
    name = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    detached = name == "HEAD"
    if detached and not base:
        raise CiError("HEAD is detached: name the pull request's base branch with --base")
    start = _git("rev-parse", "HEAD").stdout.strip() if detached else name
    branch = BRANCH_PREFIX + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    _git("checkout", "-q", "-b", branch)
    run = _PrRun()
    try:
        return _regenerate_and_open(items, since, base or name, branch, run)
    except KeyboardInterrupt:
        print(f"stopped; back on {start}")
        return INTERRUPTED
    finally:      # every way out, Ctrl-C and crashes included, ends on the starting branch (or sha)
        _go_back(start, detached, branch, run.pushed)


def _regenerate_and_open(items: list[CiItem], since: str, base: str, branch: str, run: _PrRun,
                         token: Optional[str] = None, worktree: bool = False) -> int:
    """On the ci branch: regenerate and commit each document, push the branch, open the pull request. In a worktree
    (`worktree`) the pull request needs `token` ($GH_TOKEN); without one the branch stays pushed and no pull request is
    opened."""
    worst = 0
    for it in items:
        if it.skipped:
            run.results.append((it, None, None))
            continue
        code = regenerate(it.doc)
        worst = max(worst, code)
        sha = None
        changed = _changed_here()
        if changed:      # the document's folder, plus anything else the replay changed in the workspace
            try:
                sha = gitsync.commit(_root(), sorted({_doc_rel(it.doc), *changed}),
                                     f"Regenerate {it.doc} after a change to {', '.join(it.files)}")
            except gitsync.SyncError as e:
                raise CiError(str(e))
        run.results.append((it, code, sha))
    n = sum(1 for _, _, sha in run.results if sha)
    if not n:
        print("nothing to commit: the regenerated documents are unchanged; no branch, no pull request")
        return worst
    _git("push", "-q", "-u", "origin", branch)
    run.pushed = True
    if worktree and not token:
        jsonout.put(branch=branch, commits=n, pr=None, pr_note=NO_TOKEN)
        print(f"pushed branch {branch} ({n} document{'' if n == 1 else 's'}); {NO_TOKEN}")
        return worst
    fd, body = tempfile.mkstemp(prefix="dockitchen-ci-", suffix=".md")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(_report(run.results, since))
        p = subprocess.run([portable.exe("gh"), "pr", "create", "--base", base, "--head", branch,
                            "--title", f"DocKitchen: regenerate {n} document(s)", "--body-file", body],
                           cwd=_root(), capture_output=True, text=True)
    finally:
        os.unlink(body)
    if p.returncode != 0:
        msg = " ".join((p.stderr or p.stdout).split())[-300:]
        raise CiError(f"gh pr create failed: {msg}; the branch {branch} is pushed")
    url = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else None
    jsonout.put(pr=url, branch=branch, commits=n)
    print(f"pull request: {url or '(gh printed no URL)'}")
    return worst


# -- the same, in a worktree (the server's `ci` action) ----------------------------------------------------------------

NO_TOKEN = "no pull request opened: set DOCKITCHEN_CI_GH_TOKEN"  # noqa: S105 (a marker, not a token)


@contextlib.contextmanager
def _in_worktree(main_root: Path, wt_root: Path):
    """Point this process (and the commands it starts) at the workspace `wt_root`, a worktree of the one at `main_root`:
    $DOCKITCHEN_WORKSPACE, and $WRITER_DOCS moved from the main checkout to the same folder in the worktree. Restored
    at the end."""
    from dockitchen import workspace
    keep = {k: os.environ.get(k) for k in (workspace.ENV, "WRITER_DOCS")}
    os.environ[workspace.ENV] = str(wt_root)
    docs = keep["WRITER_DOCS"]
    if docs:
        try:
            os.environ["WRITER_DOCS"] = str(wt_root / Path(docs).resolve().relative_to(main_root))
        except ValueError:      # a folder outside the workspace is a sandbox of its own: left as it is
            pass
    try:
        yield
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def run_pr(since: str, worktree: Path, base: Optional[str] = None) -> int:
    """`ci --since X --yes --pr --worktree DIR`: `git worktree add --detach DIR HEAD`, regenerate and commit there on
    `dockitchen-ci/<stamp>`, push only that branch, open the pull request with `gh` when $GH_TOKEN is set, then
    `git worktree remove`. The main checkout's branch, HEAD and files never change. `base` is the pull request's base
    (default: the main checkout's branch). The exit code of the worst replay."""
    main_root = _root()
    top = Path(_git("rev-parse", "--show-toplevel").stdout.strip()).resolve()
    name = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    base = base or (name if name != "HEAD" else None)
    if not base:
        raise CiError("HEAD is detached: name the pull request's base branch with --base")
    worktree = Path(worktree).resolve()
    if worktree.exists() and any(worktree.iterdir()):
        raise CiError(f"{worktree} is not empty; name a folder that does not exist yet")
    worktree.parent.mkdir(parents=True, exist_ok=True)
    wt_root = worktree / main_root.relative_to(top)
    with gitsync.lock(main_root):
        _git("worktree", "add", "-q", "--detach", str(worktree), "HEAD")
    branch = BRANCH_PREFIX + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run = _PrRun()
    try:
        with _in_worktree(main_root, wt_root):
            _git("checkout", "-q", "-b", branch)
            items = plan(since)
            if not [it for it in items if not it.skipped]:
                for it in items:
                    print(f"skip {it.doc}: {it.skipped}")
                print("nothing to regenerate")
                return 0
            return _regenerate_and_open(items, since, base, branch, run, token=os.environ.get("GH_TOKEN"),
                                        worktree=True)
    except KeyboardInterrupt:
        print("stopped")
        return INTERRUPTED
    finally:
        _drop_worktree(main_root, worktree, branch, run.pushed)


def _drop_worktree(main_root: Path, worktree: Path, branch: str, pushed: bool) -> None:
    """Remove the worktree and, once its branch is on origin (or holds nothing), the local branch. Never raises."""
    try:
        with gitsync.lock(main_root):
            gitsync._run(main_root, "worktree", "remove", "--force", str(worktree))
            gitsync._run(main_root, "worktree", "prune")
        if worktree.exists():
            import shutil
            shutil.rmtree(worktree, ignore_errors=True)
        head = gitsync._run(main_root, "rev-parse", "HEAD").stdout.strip()
        ahead = gitsync._run(main_root, "rev-list", "--count", f"{head}..{branch}").stdout.strip()
        if pushed or ahead in ("", "0"):
            gitsync._run(main_root, "branch", "-q", "-D", branch)
        elif ahead:
            print(f"your regenerated documents are on branch {branch} (not pushed)")
    except Exception as e:  # noqa: BLE001 - reported; the run's own result stays the one raised or returned
        print(f"warning: could not remove the worktree {worktree} ({e})")


def cmd_ci(args) -> int:
    from dockitchen.engine.cli import BadInput, OK
    if args.pr and not args.yes:
        raise BadInput("--pr needs --yes (it regenerates, commits and pushes a branch)")
    if args.worktree and not args.pr:
        raise BadInput("--worktree goes with --pr")
    try:
        items = plan(args.since)
        jsonout.put(items=[{"doc": it.doc, "files": list(it.files), "skipped": it.skipped} for it in items], pr=None)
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
            if args.worktree:
                return run_pr(args.since, Path(args.worktree), args.base)
            return _open_pr(items, args.since, args.base)
        worst = 0
        for it in todo:
            print(f"regenerate {it.doc}: {', '.join(it.files)} changed")
            worst = max(worst, regenerate(it.doc))
        return worst
    except KeyboardInterrupt:
        print("stopped")
        return INTERRUPTED
    except (CiError, tl.TemplateError) as e:
        raise BadInput(str(e))


def add_parser(sub) -> None:
    p = sub.add_parser("ci", help="regenerate the documents made from files that changed (template inputs of "
                                  "type: file); --pr opens one pull request")
    p.add_argument("--since", default="HEAD~1", metavar="REF", help="compare REF with HEAD (default HEAD~1)")
    p.add_argument("--yes", action="store_true", help="regenerate (model calls); without it, only list the plan")
    p.add_argument("--pr", action="store_true", help="with --yes: commit each document on a new dockitchen-ci/<stamp> "
                                                     "branch, push it and open a pull request with gh")
    p.add_argument("--worktree", metavar="DIR", help="with --pr: do it all in a new git worktree at DIR (made from HEAD, "
                                                      "removed at the end), so this checkout never changes; the pull "
                                                      "request is opened only when $GH_TOKEN is set")
    p.add_argument("--base", metavar="BRANCH", help="the pull request's base (default: the current branch)")
    p.set_defaults(fn=cmd_ci)
