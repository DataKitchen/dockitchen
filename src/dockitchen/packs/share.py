"""`dockitchen pack share <name>`: push a pack this workspace made (make.py) to a git repo the person owns, and tag it.

    share("my-voice", repo="git@github.com:you/dockitchen-my-voice.git") -> Shared

It uses the git login the person already has (GitHub, GitLab or their company's server: an SSH key or git's
credential helper); DocKitchen holds no account of its own. Git never prompts (GIT_TERMINAL_PROMPT=0), so a missing
login is an error that says what to do, never a hang.

1. `pack check` and `leaks --path` run on the folder again (it may have been edited since `pack new`). A problem or a
   hit stops it: nothing is pushed.
2. The repo is cloned into a temporary folder. It must be empty, or hold this same pack: a repo with other files
   (the workspace's own repo, say) is refused, so sharing never overwrites something else.
3. The pack's files replace the clone's (its dot files, such as .github/, stay), then one commit and an annotated tag:
   `--tag`, else the next minor version after the repo's newest `vX.Y.Z` tag (v1.0.0 the first time). A tag the repo
   already has is refused. The branch and the tag are pushed together (`--atomic`).
4. `<workspace>/packs/<name>/.share.yaml` records the repo, branch, tag, commit, who and when, and is committed, so
   the next share needs no `--repo`. People who add the pack get the author's tags as updates; the index needs no
   change for an update.

`index_entry` writes the pack's entry for the public index (DataKitchen/dockitchen-index, one YAML file per entry,
P12) and `open_index_pr` opens the pull request that adds it, with `gh`: fork the index, push a branch to the fork,
`gh pr create`. That only runs when the person asks (`--list` then yes, or `--pr`).
"""
from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import PackError, check, make, manifest

INDEX = "DataKitchen/dockitchen-index"
INDEX_VERSION = 1
ENTRIES = "entries"
TIMEOUT = 300
_TAG = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._+-]{0,99}\Z")
_SEMVER = re.compile(r"\Av(\d+)\.(\d+)\.(\d+)\Z")
_SCP = re.compile(r"\A(?:[A-Za-z0-9._-]+@)?([A-Za-z0-9.-]+):(?!//)([^\s]+?)(?:\.git)?/?\Z")   # git@host:owner/repo
_REPO = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}\Z")              # owner/repo
_CONTACT = re.compile(r"\A(https://\S+|[^@\s]+@[^@\s]+\.[^@\s]+)\Z")     # the index entry schema's `contact`


@dataclass
class Shared:
    name: str
    repo: str
    branch: str = ""
    tag: str = ""
    commit: str = ""
    changed: bool = True                            # False: the repo already held these files; only a tag was added
    record_commit: str = ""                         # the workspace commit of .share.yaml
    entry: str = ""                                 # the index entry's YAML (with --list)
    entry_path: str = ""                            # where it was written
    pr: str = ""                                    # the index pull request's URL
    notes: list[str] = field(default_factory=list)

    def as_json(self) -> dict:
        return {"name": self.name, "repo": self.repo, "branch": self.branch, "tag": self.tag, "commit": self.commit,
                "changed": self.changed, "record_commit": self.record_commit, "entry": self.entry,
                "entry_path": self.entry_path, "pr": self.pr, "notes": self.notes}


# -- git --------------------------------------------------------------------------------------------------------------

def _env(cwd: Path | None, args: tuple) -> dict:
    from dockitchen import identity
    makes = args and args[0] in ("commit", "tag")       # a tag -a has a tagger: the same identity as a commit
    env = dict((identity.commit_env(cwd) if makes and cwd else None) or os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"        # a missing login fails with a message, never waits for a password
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    return env


def _git(cwd: Path | None, *args: str, check_: bool = True) -> subprocess.CompletedProcess:
    from dockitchen import portable
    argv = [portable.exe("git"), *(["-C", str(cwd)] if cwd else []), *args]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT, env=_env(cwd, args))
    except subprocess.TimeoutExpired:
        raise PackError(f"git {args[0]} took longer than {TIMEOUT} s; check the network and try again") from None
    except OSError as e:
        raise PackError(f"git could not run ({e}): install git and try again") from None
    if check_ and p.returncode != 0:
        raise PackError(f"git {args[0]} failed: {_tail(p)}")
    return p


def _tail(p: subprocess.CompletedProcess) -> str:
    from dockitchen import jsonout
    lines = [ln.strip() for ln in (p.stderr or p.stdout or "").splitlines() if ln.strip() and not ln.startswith("hint:")]
    return jsonout.scrub(" ".join(lines))[-300:] or f"exit {p.returncode}"


def repo_problem(repo: str) -> str | None:
    """Why `repo` can't be shared to, or None. https, ssh (`ssh://` or `git@host:owner/repo`) or a local folder."""
    r = str(repo).strip()
    if not r or any(c.isspace() for c in r) or re.search(r"[\x00-\x1f\x7f]", r):
        return "give the repo's git URL, such as git@github.com:you/dockitchen-my-pack.git"
    if r.startswith("-"):
        return "a repo URL can't start with a dash"
    low = r.lower()
    if low.startswith(("http://", "git://")):
        return f"{r}: use an https:// or SSH URL (http and git:// send without encryption)"
    if low.startswith(("https://", "ssh://")):
        if "@" in r.split("://", 1)[1].split("/", 1)[0] and low.startswith("https://"):
            return "leave the user name and token out of the URL: git's own login (credential helper) signs in"
        return None
    if "://" in r:
        return f"{r}: use an https:// or SSH URL"
    return None                     # git@host:owner/repo, or a local folder


def https_url(repo: str) -> str:
    """The repo's web address for the index (`git@github.com:o/r.git` -> `https://github.com/o/r`); a local folder
    stays as it is."""
    r = repo.strip()
    if r.lower().startswith("https://"):
        return re.sub(r"(?:\.git)?/?\Z", "", r)
    if r.lower().startswith("ssh://"):
        host_path = r.split("://", 1)[1]
        host, _, path = host_path.partition("/")
        host = host.rsplit("@", 1)[-1].split(":", 1)[0]
        return f"https://{host}/" + re.sub(r"(?:\.git)?/?\Z", "", path)
    m = _SCP.match(r)
    if m and not Path(r).exists():
        return f"https://{m.group(1)}/{m.group(2)}"
    return r


# -- the record -------------------------------------------------------------------------------------------------------

def record(folder: Path) -> dict:
    f = folder / make.SHARE_FILE
    if not f.is_file():
        return {}
    try:
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def next_tag(tags: list[str], version: str | None = None) -> str:
    """The next minor `vX.Y.0` after the newest `vX.Y.Z` in `tags`; `v<version>` or v1.0.0 the first time."""
    vers = sorted(tuple(int(x) for x in m.groups()) for t in tags if (m := _SEMVER.match(t)))
    if vers:
        major, minor, _ = vers[-1]
        return f"v{major}.{minor + 1}.0"
    if version and _TAG.match(f"v{version}"):
        return f"v{version}"
    return "v1.0.0"


def remote_tags(repo: str) -> list[str]:
    p = _git(None, "ls-remote", "--tags", "--refs", "--", repo, check_=False)
    if p.returncode != 0:
        raise PackError(f"git could not reach {repo}: {_tail(p)}. Make the repo first (an empty one is fine) and "
                        "check that git can sign in to it (git ls-remote " + repo + ")")
    return [ln.split("refs/tags/", 1)[1] for ln in p.stdout.splitlines() if "refs/tags/" in ln]


# -- share ------------------------------------------------------------------------------------------------------------

def shareable(folder: Path) -> dict[str, bytes]:
    """The pack's files as they are shared: every file that isn't under a dot path."""
    out = {}
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if check.ignored(rel) or p.is_symlink() or not p.is_file():
            continue
        out[rel] = p.read_bytes()
    return out


def preflight(name: str, root: Path, words_file: str | None = None) -> tuple[Path, dict, list[str]]:
    """(the folder, its pack file, every problem: pack check's and leaks --path's)."""
    from dockitchen import __version__
    folder = make.folder_of(name, root)
    if not (folder / manifest.FILE).is_file():
        made = make.made(root)
        raise PackError(f"no pack {name!r} made in this workspace (packs/{name}/): make it with dockitchen pack new"
                        + (f"; made here: {', '.join(made)}" if made else ""))
    problems = check.check_folder(folder, __version__)
    stage = Path(tempfile.mkdtemp(prefix="dockitchen-pack-share-"))
    try:
        make._write(stage, shareable(folder))
        problems += [f"leaks: {h}" for h in make.scan(stage, root, words_file)]
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    data = manifest.parse((folder / manifest.FILE).read_text(encoding="utf-8"))[0] or {}
    return folder, data, problems


def share(name: str, repo: str | None = None, tag: str | None = None, *, branch: str | None = None,
          by: str = "", root: Path | None = None, words_file: str | None = None, commit: bool = True) -> Shared:
    """Push the pack `name` to `repo` (the last one shared to when None) and tag it: see the module text."""
    root = root or make.workspace_root()
    folder, data, problems = preflight(name, root, words_file)
    if problems:
        raise PackError("the pack isn't shared until these are fixed:\n" + "\n".join(problems))
    rec = record(folder)
    repo = (repo or str(rec.get("repo") or "")).strip()
    if not repo:
        raise PackError("give --repo: the git URL of a repo you own (an empty one is fine), such as "
                        f"git@github.com:<you>/dockitchen-{name}.git; later shares remember it")
    if why := repo_problem(repo):
        raise PackError(why)
    if branch is not None and not _TAG.match(branch):
        raise PackError(f"branch {branch!r} is not a plain branch name")
    tags = remote_tags(repo)
    asked_tag = bool(tag)
    tag = tag or next_tag(tags, str(data.get("version") or "") or None)
    if not _TAG.match(tag):
        raise PackError(f"tag {tag!r}: letters, digits, dots, dashes and pluses, such as v1.2.0")
    if tag in tags:
        raise PackError(f"{repo} already has the tag {tag}: pick a new one with --tag")

    out = Shared(name=name, repo=repo, tag=tag)
    tmp = Path(tempfile.mkdtemp(prefix="dockitchen-pack-share-"))
    try:
        work = tmp / "repo"
        same = repo == str(rec.get("repo") or "")
        out.branch = branch or (str(rec.get("branch") or "") if same else "") or _default_branch(repo)
        heads = _remote_heads(repo)
        if heads and out.branch not in heads:          # a new branch in a repo with others: look at its default first
            look = tmp / "look"
            p = _git(None, "clone", "-q", "--depth", "1", "--", repo, str(look), check_=False)
            if p.returncode != 0:
                raise PackError(f"git could not clone {repo}: {_tail(p)}")
            _guard(look, name, repo)
        if out.branch in heads:
            p = _git(None, "clone", "-q", "--depth", "1", "--branch", out.branch, "--", repo, str(work), check_=False)
            if p.returncode != 0:
                raise PackError(f"git could not clone {repo}: {_tail(p)}")
            has_head = True
        else:                                # an empty repo, or a branch it doesn't have yet: a new branch
            _git(None, "init", "-q", str(work))
            _git(work, "remote", "add", "origin", repo)
            _git(work, "symbolic-ref", "HEAD", f"refs/heads/{out.branch}")
            has_head = False
        _guard(work, name, repo)
        for p_ in sorted(work.iterdir()):
            if p_.name.startswith("."):
                continue                     # .git, and the repo's own dot files (.github/) stay
            shutil.rmtree(p_) if p_.is_dir() and not p_.is_symlink() else p_.unlink()
        make._write(work, shareable(folder))
        _git(work, "add", "-A")
        if has_head and not _git(work, "status", "--porcelain").stdout.strip():
            if not asked_tag:
                last = f" ({rec.get('tag')})" if rec.get("tag") else ""
                raise PackError(f"nothing changed since the last share{last}: change the pack (dockitchen pack new "
                                f"{name} --force) and share again, or pass --tag to tag the same files again")
            out.changed = False
        else:
            _git(work, "commit", "-q", "-m", f"Share {name} {tag}")
        _git(work, "tag", "-a", tag, "-m", f"{name} {tag}")
        p = _git(work, "push", "-q", "--atomic", "origin", f"HEAD:refs/heads/{out.branch}", f"refs/tags/{tag}",
                 check_=False)
        if p.returncode != 0:
            raise PackError(f"git could not push to {repo}: {_tail(p)}. Check that the repo is yours and that git "
                            "can sign in to it (an SSH key, or gh auth setup-git)")
        out.commit = _git(work, "rev-parse", "HEAD").stdout.strip()
    finally:
        _rmtree(tmp)
    new = {"repo": repo, "branch": out.branch, "tag": tag, "commit": out.commit,
           "shared_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           **({"shared_by": by} if by else {})}
    (folder / make.SHARE_FILE).write_text(
        "# Where `dockitchen pack share` last pushed this pack. Not part of the pack: dot files are never shared.\n"
        + yaml.safe_dump(new, sort_keys=False), encoding="utf-8")
    if commit:
        out.record_commit = make._commit(root, folder, f"DocKitchen: pack share {name} {tag}", by)
    return out


def _default_branch(repo: str) -> str:
    """The branch the repo's HEAD names, when it has it; else main, or its only branch."""
    p = _git(None, "ls-remote", "--symref", "--", repo, "HEAD", check_=False)
    heads = _remote_heads(repo)
    m = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", p.stdout, re.M)
    if m and m.group(1) in heads:
        return m.group(1)
    if "main" in heads or not heads:
        return "main"
    return sorted(heads)[0]


def _remote_heads(repo: str) -> set[str]:
    p = _git(None, "ls-remote", "--heads", "--", repo, check_=False)
    return {ln.split("refs/heads/", 1)[1] for ln in p.stdout.splitlines() if "refs/heads/" in ln}


def _guard(work: Path, name: str, repo: str) -> None:
    """Refuse a repo that holds something other than this pack: sharing never overwrites another repo's files."""
    files = [p.name for p in work.iterdir() if not p.name.startswith(".")]
    if not files:
        return
    f = work / manifest.FILE
    if not f.is_file():
        raise PackError(f"{repo} holds files and no {manifest.FILE}: share a pack to an empty repo, or to the repo "
                        "that already holds it")
    other = (manifest.parse(f.read_text(encoding="utf-8", errors="replace"))[0] or {}).get("name")
    if other != name:
        raise PackError(f"{repo} holds the pack {other!r}, not {name!r}: share each pack to its own repo")


def _rmtree(d: Path) -> None:
    from .fetch import rmtree
    rmtree(d)


# -- the index --------------------------------------------------------------------------------------------------------

def default_contact(repo: str) -> str:
    """The repo's issues page when it has an https address, else "" (a local folder or a host with no web address)."""
    url = https_url(repo or "")
    return f"{url}/issues" if url.startswith("https://") else ""


def contact_problem(contact: str) -> str | None:
    """Why `contact` cannot go in an index entry (the index asks for one: an email address or an https URL), or None."""
    c = (contact or "").strip()
    if not c:
        return ("the index entry needs a contact: give --contact with an email address or an https URL (the repo has "
                "no https issues page to use)")
    if len(c) > 200 or not _CONTACT.match(c):
        return f"--contact must be an email address or an https URL, not {c!r}"
    return None


def index_entry(data: dict, repo: str, contact: str = "") -> dict:
    """The pack's entry for the public index: `entries/<name>.yaml` (index_version 1; the index's CI checks it).
    `contact` defaults to the repo's issues page; PackError when there is none, since the index requires one."""
    url = https_url(repo)
    entry = {"kind": "pack", "name": data["name"], "repo": url, "licence": data.get("licence", ""),
             "summary": data.get("summary", ""), "maintainer": data.get("maintainer", "")}
    if data.get("tags"):
        entry["tags"] = list(data["tags"])
    contact = (contact or "").strip() or default_contact(repo)
    problem = contact_problem(contact)
    if problem:
        raise PackError(problem)
    entry["contact"] = contact
    return entry


def entry_yaml(entry: dict) -> str:
    return (f"# {ENTRIES}/{entry['name']}.yaml: index_version {INDEX_VERSION}. People pull the pack's tagged "
            "releases; an update needs no change here.\n" + yaml.safe_dump(entry, sort_keys=False, allow_unicode=True))


def write_entry(folder: Path, entry: dict) -> Path:
    """Keep the prepared entry beside the pack as a dot file (never shared, never checked)."""
    f = folder / ".index-entry.yaml"
    f.write_text(entry_yaml(entry), encoding="utf-8")
    return f


def _gh(*args: str) -> str:
    from dockitchen import portable
    if not shutil.which("gh"):
        raise PackError("opening the index pull request needs gh (https://cli.github.com), signed in with "
                        "gh auth login; or open it by hand with the entry above")
    try:
        p = subprocess.run([portable.exe("gh"), *args], capture_output=True, text=True, timeout=TIMEOUT,
                           env={**os.environ, "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PackError(f"gh {args[0]} could not run: {e}") from None
    if p.returncode != 0:
        raise PackError(f"gh {' '.join(args[:2])} failed: {_tail(p)} (is gh signed in? gh auth status)")
    return p.stdout.strip()


def open_index_pr(entry: dict, index: str = INDEX, tag: str = "") -> str:
    """Fork the index with gh, push a branch adding `entries/<name>.yaml` to the fork, open the pull request; its
    URL. Only when the person asked for it."""
    if not _REPO.match(index):
        raise PackError(f"--index {index!r}: give it as owner/repo")
    if not str(entry.get("repo", "")).startswith("https://"):
        raise PackError(f"the index lists packs by their https address; {entry.get('repo')!r} isn't one: share the "
                        "pack to a repo on a git host first")
    name = entry["name"]
    login = _gh("api", "user", "--jq", ".login").splitlines()[-1].strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", login):
        raise PackError("gh did not say who is signed in: run gh auth login")
    _gh("repo", "fork", index, "--clone=false", "--remote=false")
    upstream = _gh("repo", "view", index, "--json", "url", "--jq", ".url").splitlines()[-1].strip()
    fork = _gh("repo", "view", f"{login}/{index.split('/', 1)[1]}", "--json", "url", "--jq", ".url").splitlines()[-1].strip()
    branch = f"pack-{name}" + (f"-{tag}" if tag else "")
    tmp = Path(tempfile.mkdtemp(prefix="dockitchen-index-pr-"))
    try:
        work = tmp / "index"
        _git(None, "clone", "-q", "--depth", "1", "--", upstream, str(work))
        base = _git(work, "symbolic-ref", "--short", "HEAD").stdout.strip() or "main"
        _git(work, "checkout", "-q", "-b", branch)
        f = work / ENTRIES / f"{name}.yaml"
        verb = "Update" if f.exists() else "Add"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(entry_yaml(entry), encoding="utf-8")
        _git(work, "add", "--", f"{ENTRIES}/{name}.yaml")
        if not _git(work, "status", "--porcelain").stdout.strip():
            raise PackError(f"the index already lists {name} as prepared; nothing to change")
        _git(work, "commit", "-q", "-m", f"{verb} pack {name}")
        p = _git(work, "push", "-q", "-f", "--", fork, f"HEAD:refs/heads/{branch}", check_=False)
        if p.returncode != 0:
            raise PackError(f"git could not push to your fork {fork}: {_tail(p)} (gh auth setup-git lets git use "
                            "gh's login)")
        body = tmp / "body.md"
        body.write_text(_pr_body(entry, tag), encoding="utf-8")
        out = _gh("pr", "create", "--repo", index, "--base", base, "--head", f"{login}:{branch}",
                  "--title", f"{verb} pack {name}", "--body-file", str(body))
    finally:
        _rmtree(tmp)
    return out.splitlines()[-1].strip() if out else ""


def _pr_body(entry: dict, tag: str) -> str:
    lines = [f"Lists the DocKitchen pack **{entry['name']}**: {entry.get('summary', '')}", "",
             f"- Repo: {entry['repo']}" + (f" (tagged {tag})" if tag else ""),
             f"- Licence: {entry.get('licence', '')}", f"- Maintainer: {entry.get('maintainer', '')}", "",
             "`dockitchen pack check` and `dockitchen leaks --path` passed on it before it was shared.",
             "", "Opened by `dockitchen pack share --list`.", ""]
    return "\n".join(lines)
