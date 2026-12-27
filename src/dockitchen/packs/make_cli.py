"""`dockitchen pack new` and `dockitchen pack share`: make a pack from this workspace's own items, and share it.

    dockitchen pack new my-voice --from voices/house reviewers/editor [--summary TEXT] [--licence ID]
                                 [--maintainer HANDLE] [--tags a,b] [--force] [--dry-run] [--words-file F]
    dockitchen pack share my-voice [--repo URL] [--tag vX.Y.Z] [--branch B] [--list [--pr]] [--contact C]
                                   [--index OWNER/REPO]

`new` exits 0 when the pack is saved (or, with --dry-run, would be), 1 when a leak hit or a pack check problem stops
it (nothing is saved), 2 for bad input. `share` exits 0 when it is pushed and tagged, 1 when a problem stops it before
anything is pushed. `--list` prepares the pack's entry for the public index and, on a terminal, asks whether to open
the pull request with gh; `--pr` opens it without asking. See make.py and share.py.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dockitchen import jsonout

ACTIONS = ("new", "share")


def add_parsers(sp) -> None:
    n = sp.add_parser("new", help="make a pack folder (packs/<name>/) from this workspace's voices, reviewers and "
                                  "templates")
    n.add_argument("name", help="the pack's name: its items are named <name>:<path>")
    n.add_argument("--from", dest="items", nargs="+", required=True, metavar="ITEM",
                   help="voices/<name>, reviewers/<name>, judges/<name>, rubrics/<name>, illustrators/<name>, "
                        "templates/<name>")
    n.add_argument("--summary", default="", help="one line: what the pack is for (default: what it holds)")
    n.add_argument("--summary-file", help="read the summary from this file")
    n.add_argument("--licence", "--license", dest="licence", default="", help="an SPDX id (default: CC-BY-4.0)")
    n.add_argument("--maintainer", default="", help="your git handle (default: git's github.user, else your user name)")
    n.add_argument("--tags", default="", help="comma-separated words search finds the pack by")
    n.add_argument("--force", action="store_true", help="make it again over an existing pack folder (its README.md "
                                                        "and LICENSE are kept)")
    n.add_argument("--dry-run", action="store_true", help="show what would be saved and any problem; save nothing")
    n.add_argument("--words-file", help="leak words, one regex per line (default: $DOCKITCHEN_LEAK_WORDS)")
    s = sp.add_parser("share", help="push a pack this workspace made to a git repo you own, and tag it")
    s.add_argument("name", help="the pack (a folder under packs/)")
    s.add_argument("--repo", help="the git URL of a repo you own (an empty one is fine); remembered for next time")
    s.add_argument("--tag", help="the release tag (default: the next minor vX.Y.0 after the repo's newest)")
    s.add_argument("--branch", help="the branch to push (default: the repo's default branch, or main)")
    s.add_argument("--list", action="store_true", help="prepare the pack's entry for the public index")
    s.add_argument("--pr", action="store_true", help="with --list: open the index pull request with gh, no question")
    s.add_argument("--contact", default="", help="with --list: how people reach you, an email address or an https URL (default: the repo's issues "
                        "page; needed, or asked on a terminal, when the repo has no https address)")
    s.add_argument("--index", default=None, help="with --list: the index repo as owner/repo (default: "
                                                 "DataKitchen/dockitchen-index)")
    s.add_argument("--words-file", help="leak words, one regex per line (default: $DOCKITCHEN_LEAK_WORDS)")


def run(a: argparse.Namespace) -> int:
    from . import PackError
    try:
        return _new(a) if a.action == "new" else _share(a)
    except PackError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _by() -> str:
    from dockitchen import identity
    return identity.user()


def _new(a) -> int:
    from . import PackError, make
    summary = a.summary
    if a.summary_file:
        try:
            summary = Path(a.summary_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise PackError(f"--summary-file: {e}") from None
    tags = [t.strip() for t in a.tags.split(",") if t.strip()]
    m = make.new(a.name, a.items, summary=summary, licence=a.licence, maintainer=a.maintainer, tags=tags,
                 force=a.force, dry_run=a.dry_run, by=_by(), words_file=a.words_file)
    print(f"pack {m.name}: {len(m.files)} files")
    for f in m.files:
        print(f"  {f}")
    for t in m.took_out:
        print(f"took out: {t}")
    for n in m.notes:
        print(f"note: {n}")
    for h in m.leaks:
        print(f"leak: {h}")
    for p in m.problems:
        print(f"problem: {p}")
    if not m.ok:
        print(f"not saved: fix the {'leak hits' if m.leaks else 'problems'} above in the workspace's items, then "
              "run it again")
    elif a.dry_run:
        print(f"would save to {m.folder} (--dry-run: nothing saved)")
    else:
        print(f"saved to {m.folder}" + (f" (commit {m.commit[:12]})" if m.commit else ""))
        print(f"next: dockitchen pack share {m.name} --repo <the git URL of a repo you own>")
    jsonout.put(**m.as_json())
    return 0 if m.ok else 1


def _share(a) -> int:
    from . import PackError, make, share
    if a.pr and not a.list:
        raise PackError("--pr opens the index pull request: use it with --list")
    root = make.workspace_root()
    folder, data, problems = share.preflight(a.name, root, a.words_file)
    if a.pr:                    # the index lists packs by an https address: say so before anything is pushed
        repo = a.repo or str(share.record(folder).get("repo") or "")
        if repo and not share.https_url(repo).startswith("https://"):
            raise PackError(f"the index lists packs by their https address, and {repo} has none: share the pack to "
                            "a repo on a git host to list it")
    if a.list:                  # the index requires a contact: settle it before anything is pushed
        repo = a.repo or str(share.record(folder).get("repo") or "")
        a.contact = (a.contact or "").strip() or share.default_contact(repo) or _ask_text(
            "How do people reach you about this pack (an email address or an https URL)? ")
        problem = share.contact_problem(a.contact)
        if problem:
            raise PackError(problem + "; nothing was pushed")
    if problems:
        for p in problems:
            print(f"problem: {p}")
        print("not shared: nothing was pushed")
        jsonout.put(name=a.name, repo=a.repo or "", branch="", tag="", commit="", changed=False, record_commit="",
                    entry="", entry_path="", pr="", notes=[], problems=problems)
        return 1
    out = share.share(a.name, a.repo, a.tag, branch=a.branch, by=_by(), root=root, words_file=a.words_file)
    print(f"shared {out.name} {out.tag} to {out.repo} ({out.branch}, commit {out.commit[:12]})"
          + ("" if out.changed else ": the files were unchanged, so only the tag is new"))
    if a.list:
        entry = share.index_entry(data, out.repo, a.contact)
        out.entry = share.entry_yaml(entry)
        out.entry_path = str(share.write_entry(folder, entry))
        index = a.index or share.INDEX
        print(f"index entry ({share.ENTRIES}/{out.name}.yaml), kept in {out.entry_path}:")
        for ln in out.entry.splitlines():
            print(f"  {ln}")
        go = a.pr or _ask(f"open the pull request on {index} with gh? [y/N] ")
        if go:
            out.pr = share.open_index_pr(entry, index, out.tag)
            print(f"index pull request: {out.pr or '(gh printed no URL)'}")
        else:
            out.notes.append(f"to list it, run dockitchen pack share {out.name} --list --pr, or add the entry as "
                             f"{share.ENTRIES}/{out.name}.yaml in a pull request to {index}")
    for n in out.notes:
        print(f"note: {n}")
    jsonout.put(**out.as_json(), problems=[])
    return 0


def _ask_text(question: str) -> str:
    """An answer typed on a terminal; "" without one."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return ""
    try:
        return input(question).strip()
    except EOFError:
        return ""


def _ask(question: str) -> bool:
    """A yes on a terminal; never without one (under --json stdout is captured, so never there either)."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return False
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False
