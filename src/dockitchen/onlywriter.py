"""The only-writer rule (Step 2.6, Task 35): a team document is changed by the server and nobody else.

`team_documents:` in `dockitchen.workspace.yaml` names the documents the server owns (a list, or `all`; the default
in M2 is none, because the watcher still runs local commands on the organization's documents until the M3 cutover).
Two things follow:

* `stepcmd.before` refuses a local step-making command on a team document (`REFUSAL`, exit 2), unless the command runs
  in a server worker (`DOCKITCHEN_SERVER=1`, set by `env.worker_env`). There is no `--local` override.
* `dockitchen check-writer --base <rev> --head <rev> [--signers <file>] [--enforce]` looks at every commit in the
  range. A commit that changes a WATCHED path of a team document needs a good SSH signature from the signers file;
  each one without is a finding, printed as one warning line. Warn-only: it exits 0 and never blocks, reverts or
  changes a commit. `--enforce` (M3) exits 1 when there is any finding.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from dockitchen.engine import config

REFUSAL = ("{doc} is a team document: change it through the server (its web app, or Claude Code over the MCP). "
           "Local steps are refused so the server stays the only writer.")

# Paths under a team document's folder that only the server may change (the state file under both of its names; the
# names live in engine/config.py).
WATCHED = ("recipe/steps/", "recipe/seed.md", "heads.yaml", config.STATE, config.OLD_STATE, "published.json")

# git's %G? codes, said in words
_STATUS = {"N": "not signed", "B": "bad signature", "U": "good signature, signer not trusted", "X": "signature expired",
           "Y": "signing key expired", "R": "signing key revoked", "E": "signature cannot be checked",
           "G": "good signature", "": "not signed"}


@dataclass(frozen=True)
class Finding:
    commit: str
    path: str
    reason: str

    def line(self) -> str:
        return (f"warning: commit {self.commit[:12]} changed {self.path}, a team document's file that only the server "
                f"may change ({self.reason})")


def is_team(settings, doc: str) -> bool:
    """Is `doc` a team document in this workspace?"""
    team = getattr(settings, "team_documents", ())
    return team == "all" or doc in team


def refuse_local(doc: str) -> None:
    """Raise WorkspaceError(REFUSAL) when `doc` is a team document and this is not a server worker. With no
    workspace file there are no team documents, so the step is allowed; a workspace file that exists but cannot be
    read or parsed fails closed (it may name team documents)."""
    if not doc or os.environ.get("DOCKITCHEN_SERVER") == "1":
        return
    from dockitchen import workspace
    try:
        root = workspace.workspace_root()
    except workspace.WorkspaceError:
        return      # no workspace at all: there is no team_documents list, so no document is a team document
    if not (root / workspace.FILE).is_file():
        return      # a workspace folder with no workspace file names no team documents either
    try:
        s = workspace.settings(root)
    except workspace.WorkspaceError as e:       # fail closed: a workspace file we cannot read may name team documents
        raise workspace.WorkspaceError(
            f"cannot check whether {doc} is a team document, so the local step is refused: {e}") from None
    if is_team(s, doc):
        raise workspace.WorkspaceError(REFUSAL.format(doc=doc))


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    from dockitchen import portable
    return subprocess.run([portable.exe("git"), "-C", str(repo), *args], capture_output=True, text=True)


def _watched_doc(rel: str, docs_rel: PurePosixPath, settings) -> str | None:
    """The team document a repo-relative path belongs to when it is a watched path of it, else None."""
    parts = PurePosixPath(rel).parts
    n = len(docs_rel.parts)
    if len(parts) <= n + 1 or parts[:n] != docs_rel.parts:
        return None
    doc, inner = parts[n], "/".join(parts[n + 1:])
    if not is_team(settings, doc):
        return None
    for w in WATCHED:
        if inner == w or (w.endswith("/") and inner.startswith(w)):
            return doc
    return None


def check_range(repo: Path, base: str, head: str, *, signers: Path | None, settings=None) -> list[Finding]:
    """One Finding per commit in `base..head` that changes a watched path of a team document without a good SSH
    signature from `signers`. `settings` defaults to the workspace at `repo`."""
    repo = Path(repo)
    if settings is None:
        from dockitchen import workspace
        settings = workspace.settings(repo)
    team = getattr(settings, "team_documents", ())
    if not team:
        return []
    top = _git(repo, "rev-parse", "--show-toplevel").stdout.strip()
    if not top:
        return []
    top_p = Path(top).resolve()
    try:
        docs_rel = PurePosixPath(Path(settings.docs).resolve().relative_to(top_p).as_posix())
    except ValueError:
        return []       # the documents are outside this repo
    cfg = ["-c", f"gpg.ssh.allowedSignersFile={signers}"] if signers else []
    log = _git(repo, *cfg, "log", "--format=%H%x00%G?", f"{base}..{head}")
    if log.returncode != 0:
        raise ValueError((log.stderr or log.stdout).strip() or f"git log {base}..{head} failed")
    out: list[Finding] = []
    for row in log.stdout.splitlines():
        sha, _, status = row.partition("\0")
        if status == "G":
            continue
        files = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "-m", "--root", sha).stdout.split("\n")
        hit = next((f for f in files if f and _watched_doc(f, docs_rel, settings)), None)
        if hit:
            out.append(Finding(sha, hit, _STATUS.get(status, f"signature status {status}")))
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen check-writer", description=(
        "Warn about commits that changed a team document's server-only files without a good SSH signature. Warn-only: "
        "exits 0 whatever it finds, unless --enforce."))
    ap.add_argument("--base", required=True, help="the revision before the range")
    ap.add_argument("--head", required=True, help="the last revision of the range")
    ap.add_argument("--signers", type=Path, help="an allowed-signers file (ssh-keygen format) of the keys the server signs with")
    ap.add_argument("--enforce", action="store_true", help="exit 1 when there is any finding (M3)")
    a = ap.parse_args(argv)
    from dockitchen import workspace
    s = workspace.settings()
    try:
        findings = check_range(s.root, a.base, a.head, signers=a.signers, settings=s)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    from dockitchen import jsonout
    jsonout.put(findings=[{"commit": f.commit, "path": f.path, "reason": f.reason} for f in findings])
    for f in findings:
        print(f.line())
    if findings:
        print(f"{len(findings)} commit(s) changed a team document outside the server")
    return 1 if (findings and a.enforce) else 0
