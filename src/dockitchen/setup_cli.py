"""`dockitchen workspace list|add|use|remove`: the user's named workspaces (see userconfig.py); setting a workspace up;
`dockitchen org` and `dockitchen doctor`."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

from dockitchen import identity, jsonout, portable, userconfig
from dockitchen.workspace import FILE, WorkspaceError

SUBCOMMANDS = ("list", "add", "use", "remove")


def _git(root: Path, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen workspace", description="Your named workspaces")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="|".join(SUBCOMMANDS))
    p = sub.add_parser("list", help="the named workspaces and which is current")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("add", help="name a workspace (records its git origin and branch)")
    p.add_argument("name")
    p.add_argument("path", nargs="?", help="the workspace folder (default: the workspace around the current folder)")
    p = sub.add_parser("use", help="make a named workspace the one used outside every workspace")
    p.add_argument("name")
    p = sub.add_parser("remove", help="forget a name (never deletes files)")
    p.add_argument("name")
    a = ap.parse_args(argv)

    if a.cmd == "list":
        cfg = userconfig.load()
        rows = [{"name": n, "current": n == cfg["current"], "path": w.get("path"), "remote": w.get("remote"),
                 "branch": w.get("branch"), "exists": bool(w.get("path")) and (Path(w["path"]) / FILE).is_file()}
                for n, w in cfg["workspaces"].items()]
        if a.json:
            print(json.dumps({"config": str(userconfig.path()), "current": cfg["current"], "workspaces": rows}, indent=1))
            return 0
        if not rows:
            print(f"no named workspaces; add one: dockitchen workspace add <name> [<path>]  ({userconfig.path()})")
        for r in rows:
            gone = "" if r["exists"] else f"  (no {FILE} there)"
            print(f"{'*' if r['current'] else ' '} {r['name']}  {r['path']}{gone}")
        return 0
    if a.cmd == "add":
        if a.path:
            root = Path(a.path).expanduser().resolve()
        else:
            from dockitchen.workspace import workspace_root
            root = workspace_root()
        if not (root / FILE).is_file():
            raise WorkspaceError(f"{root} has no {FILE}; run `dockitchen init` there first")
        userconfig.add(a.name, root, remote=_git(root, "remote", "get-url", "origin"),
                       branch=_git(root, "branch", "--show-current"))
        print(f"added workspace '{a.name}': {root}")
        jsonout.put(name=a.name, path=str(root))
    elif a.cmd == "use":
        userconfig.use(a.name)
        print(f"current workspace: {a.name}")
        jsonout.put(name=a.name, path=userconfig.load()["workspaces"][a.name].get("path"))
    else:
        was = (userconfig.load()["workspaces"].get(a.name) or {}).get("path")
        userconfig.remove(a.name)
        print(f"removed '{a.name}' from {userconfig.path()}; no files were deleted")
        jsonout.put(name=a.name, path=was)
    return 0


# -- init, clone, connect git, commit ---------------------------------------------------------------------------------

EXAMPLE = "example-site"
EXAMPLE_URL = "https://github.com/DataKitchen/example-site.git"   # $DOCKITCHEN_EXAMPLE_URL overrides it
CONTENT_DIRS = ("templates", "personas", "destinations", "docs")
GITIGNORE = ".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n"


INSTALL_HINTS = {"git": "https://git-scm.com/downloads", "gh": "https://cli.github.com",
                 "glab": "https://gitlab.com/gitlab-org/cli"}


def example_url() -> str:
    """The URL `dockitchen clone example-site` clones: $DOCKITCHEN_EXAMPLE_URL, else EXAMPLE_URL."""
    return os.environ.get("DOCKITCHEN_EXAMPLE_URL") or EXAMPLE_URL


def _sh(cwd: Path | None, *args: str, timeout: int = 120, env: dict[str, str] | None = None
        ) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([portable.exe(args[0]), *args[1:]], cwd=None if cwd is None else str(cwd), capture_output=True, text=True,
                              timeout=timeout, env=env)
    except FileNotFoundError:
        where = f" ({INSTALL_HINTS[args[0]]})" if args[0] in INSTALL_HINTS else ""
        raise WorkspaceError(f"{args[0]} is not installed (not on PATH); install {args[0]}{where} and retry") from None
    except subprocess.TimeoutExpired:
        raise WorkspaceError(f"{' '.join(args[:3])} took longer than {timeout}s; nothing more was done") from None


def _tail(p: subprocess.CompletedProcess) -> str:
    from dockitchen.gitsync import _err
    return _err(p)


def _new_name(name: str | None, folder: Path) -> str:
    """The workspace's name: --name, else the folder's name. It must be free in the user's config."""
    name = name or folder.name
    if not userconfig.NAME.match(name):
        raise WorkspaceError(f"workspace name '{name}' must be letters, digits, '-', '_' or '.'; pass --name")
    if name in userconfig.load()["workspaces"]:
        raise WorkspaceError(f"a workspace named '{name}' already exists (dockitchen workspace list); pass --name")
    return name


def _empty_or_absent(folder: Path, what: str) -> None:
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise WorkspaceError(f"{folder} is not empty; {what} needs an empty or new folder")


def _register(name: str, root: Path) -> None:
    userconfig.add(name, root, remote=_git(root, "remote", "get-url", "origin"),
                   branch=_git(root, "branch", "--show-current"))
    print(f"added workspace '{name}': {root}")
    jsonout.put(root=str(root), name=name)


AGENT_FILES = {"AGENTS.md": "AGENTS.md", ".agents/skills/dockitchen/SKILL.md": "SKILL.md"}


def write_agent_files(root: Path, overwrite: bool = False, skipped: dict | None = None) -> list[Path]:
    """Write AGENTS.md and the Agent Skills skill (the packaged copies) under `root`; return the files written.
    An existing file stays as it is unless `overwrite`; a file whose path leaves the workspace through a symlink is
    never written. `skipped`, if given, gets path -> why for each file left alone."""
    from importlib import resources
    src = resources.files("dockitchen") / "data" / "agents"
    written, problems = [], []
    for rel, name in AGENT_FILES.items():
        target = root / rel
        if os.path.lexists(target) and not overwrite:         # a dangling symlink counts: never write through it
            if skipped is not None:
                skipped[target] = "exists; left as it is"
            continue
        if not (target.parent.resolve() / target.name).is_relative_to(root.resolve()):
            if skipped is not None:
                skipped[target] = "is outside the workspace; left as it is"
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((src / name).read_bytes())
        except OSError as e:
            problems.append(f"{target} can't be written: {e.strerror or e}")
            continue
        written.append(target)
    if problems:
        raise WorkspaceError("; ".join(problems))
    return written


def init(folder: str, name: str | None = None, remote: str | None = None, create: str | None = None) -> Path:
    """A new workspace: the file, the content folders, .gitignore, `git init -b main`, one commit, a name."""
    from dockitchen import __version__
    if remote and create:
        raise WorkspaceError("give --remote or --create, not both")
    root = Path(folder).expanduser().resolve()
    _empty_or_absent(root, "init")
    name = _new_name(name, root)
    root.mkdir(parents=True, exist_ok=True)
    (root / FILE).write_text("# A DocKitchen workspace: docs/reference/workspace-file.md lists every key.\n"
                             f"requires: dockitchen>={__version__}\n"
                             "git: {sync: manual}      # auto: pull before a change, push the change after it\n")
    for d in CONTENT_DIRS:
        (root / d).mkdir(exist_ok=True)
        (root / d / ".gitkeep").write_text("")
    (root / ".gitignore").write_text(GITIGNORE)
    write_agent_files(root, overwrite=True)
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "Start a DocKitchen workspace")):
        p = _sh(root, "git", *args, env=identity.git_env(root, args))     # no git identity: DocKitchen's own
        if p.returncode != 0:
            raise WorkspaceError(f"git {args[0]} failed in {root}: {_tail(p)}")
    print(f"created workspace {root}")
    if remote:
        _sh(root, "git", "remote", "add", "origin", remote)
        p = _sh(root, "git", "push", "-q", "-u", "origin", "main")
        print("push ok" if p.returncode == 0 else f"push failed: {_tail(p)}; push later: git push -u origin main")
    elif create == "github":
        p = _sh(root, "gh", "repo", "create", name, "--private", "--source", str(root), "--push")
        print(f"created github repo {name}" if p.returncode == 0 else f"gh repo create failed: {_tail(p)}")
    elif create == "gitlab":
        p = _sh(root, "glab", "repo", "create", name, "--private")
        if p.returncode == 0 and _git(root, "remote", "get-url", "origin"):
            p = _sh(root, "git", "push", "-q", "-u", "origin", "main")
        print(f"created gitlab repo {name}" if p.returncode == 0 else f"glab repo create failed: {_tail(p)}")
    _register(name, root)
    return root


def clone(url: str, folder: str | None = None, name: str | None = None) -> Path:
    """Clone a workspace repo and name it. A repo with no workspace file is cloned but not named (exit 2)."""
    example = url == EXAMPLE
    if example:
        url = example_url()
        folder, name = folder or f"~/{EXAMPLE}", name or EXAMPLE
    base = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    base = base[:-4] if base.endswith(".git") else base
    root = Path(folder or base or "workspace").expanduser().resolve()
    _empty_or_absent(root, "clone")
    name = _new_name(name, root)
    # the example never asks for a password: a failed clone says to start with dockitchen init instead
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"} if example else None
    p = _sh(None, "git", "clone", "-q", url, str(root), timeout=600, env=env)
    if p.returncode != 0 and example:
        raise WorkspaceError(f"could not clone the example workspace: {_tail(p)}. Start your own with "
                             "dockitchen init <folder>")
    if p.returncode != 0:
        raise WorkspaceError(f"git clone failed: {jsonout.scrub(_tail(p))}")
    if not (root / FILE).is_file():
        raise WorkspaceError(f"cloned, but {root} has no {FILE}; not added")
    print(f"cloned {jsonout.scrub(url)} into {root}")
    _register(name, root)
    return root


SERVE_PORT = 8765         # the port `dockitchen serve` uses when its config names none (server/config.py)


def serve_config(root: Path, instance: str = "default", port: int = SERVE_PORT) -> Path:
    """The single-user server config for the workspace at `root`, `<user config folder>/serve/<instance>.yaml`, made the
    first time (Task 25: the first run starts the app with it). A file that is already there is the user's: it is used
    as it is, never rewritten. The instance's state (database, keys) goes in `~/.dockitchen/<instance>`, the config's
    default."""
    path = userconfig.path().parent / "serve" / f"{instance}.yaml"
    if path.is_file():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"instance": instance, "workspace": str(Path(root).resolve()), "single_user": True, "port": port}
    text = ("# A single-user DocKitchen server for this computer, made by the first run:\n"
            f"#   dockitchen serve --config {path} --single-user\n" + yaml.safe_dump(data, sort_keys=False))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)      # only its owner reads it
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def config_port(config: Path) -> int:
    """The port a server config names (SERVE_PORT when it names none or cannot be read)."""
    try:
        data = yaml.safe_load(Path(config).read_text(encoding="utf-8")) or {}
        return int(data.get("port", SERVE_PORT)) if isinstance(data, dict) else SERVE_PORT
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return SERVE_PORT


def start_serve(config: Path) -> int:
    """`dockitchen serve --config <config> --single-user` in this process, until it stops (Ctrl-C)."""
    from dockitchen.server import cli as serve_cli
    return serve_cli.main(["--config", str(config), "--single-user"])


def _check_remote(root: Path) -> None:
    """Print `fetch ok|failed` and `push ok|failed|no remote` (a dry-run push)."""
    if not _git(root, "remote"):
        print("fetch no remote")
        print("push no remote")
        return
    f = _sh(root, "git", "fetch", "-q")
    print("fetch ok" if f.returncode == 0 else f"fetch failed: {_tail(f)}")
    remote = _git(root, "remote").split()[0]
    p = _sh(root, "git", "push", "--dry-run", "-q", remote, "HEAD")
    print("push ok" if p.returncode == 0 else f"push failed: {_tail(p)}")


CONNECT_FLAGS = ("  --here            name the workspace in this folder\n"
                 "  --path P          name the workspace in folder P\n"
                 "  --url U [--to F]  clone U (into F) and name it\n"
                 "  --new F           make a new workspace in folder F\n"
                 "  --name N          the name to give it (default: the folder's name)")


def _ask_connect() -> argparse.Namespace:
    print("Connect a workspace:\n  1) the workspace in this folder\n  2) a workspace in another folder\n"
          "  3) clone a git URL\n  4) a new workspace")
    choice = input("1-4: ").strip()
    a = argparse.Namespace(here=False, path=None, url=None, to=None, new=None, name=None)
    if choice == "1":
        a.here = True
    elif choice == "2":
        a.path = input("folder: ").strip()
    elif choice == "3":
        a.url = input("git URL: ").strip()
        a.to = input("into folder (empty: from the URL): ").strip() or None
    elif choice == "4":
        a.new = input("new folder: ").strip()
    else:
        raise WorkspaceError(f"no choice '{choice}'; run dockitchen connect git --help")
    a.name = input("name (empty: the folder's name): ").strip() or None
    return a


MODEL_FLAGS = ("dockitchen connect model [BACKEND] [--key [--key-name VAR]] [--test [--model ID]] "
               "[--set-role ROLE=MODEL]")
KEY_NAMES = {"anthropic": "ANTHROPIC_API_KEY", "litellm": "OPENAI_API_KEY"}   # litellm: --key-name picks another
TEST_MODELS = {"claude-cli": "claude-haiku-5-5", "anthropic": "claude-haiku-5-5", "fake": "fake"}


SET_ROLE_ALIASES = {"judge": "meta-review"}        # the judge model is the meta-review role's
MODEL_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}\Z")
BY_HAND = "edit defaults.models in dockitchen.workspace.yaml by hand"


def _code(line: str) -> str:
    """A YAML line without its trailing comment (a `#` that starts the line or follows a space), right-trimmed."""
    m = re.search(r"(?:^|\s)#", line)
    return (line[:m.start()] if m else line).rstrip()


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _block(lines: list[str], start: int) -> tuple[int, int, int] | None:
    """The block under the key on `lines[start]`: (first line, line after the last, its indent), the lines indented
    deeper than the key; None when it has none (the key holds a value, or nothing)."""
    base = _indent(lines[start])
    first = end = None
    for i in range(start + 1, len(lines)):
        body = lines[i].strip()
        if not body or body.startswith("#"):
            continue
        if _indent(lines[i]) <= base:
            break
        if first is None:
            first = i
        end = i + 1
    return None if first is None else (first, end, _indent(lines[first]))


def _find_key(lines: list[str], lo: int, hi: int, indent: int, key: str) -> int | None:
    pat = re.compile(r"\A" + " " * indent + r"""(?:"|')?""" + re.escape(key) + r"""(?:"|')?\s*:(?:\s|$)""")
    for i in range(lo, hi):
        if pat.match(lines[i]):
            return i
    return None


def set_role_text(text: str, role: str, model: str) -> str:
    """`text` (a dockitchen.workspace.yaml) with `defaults.models.<role>` set to `model`: only that line changes (or
    one line is added, or the three lines `defaults:`, `models:` and the role at the end when there is no
    `defaults`). WorkspaceError (BY_HAND) when `defaults` or `defaults.models` is not a plain block mapping."""
    import yaml
    try:
        before = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise WorkspaceError(f"{FILE}: {e}") from None
    if not isinstance(before, dict):
        raise WorkspaceError(f"{FILE}: expected a mapping of keys to values")
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    bare = [ln.rstrip("\r\n") for ln in lines]
    di = _find_key(bare, 0, len(bare), 0, "defaults")
    if di is None:
        if "defaults" in before:
            raise WorkspaceError(BY_HAND)
        tail = "" if not text or text.endswith("\n") else eol
        return f"{text}{tail}defaults:{eol}  models:{eol}    {role}: {model}{eol}"
    if _code(bare[di]).split(":", 1)[1].strip():                 # defaults: {...} or a scalar
        raise WorkspaceError(BY_HAND)
    dblock = _block(bare, di)
    if dblock is None:
        raise WorkspaceError(BY_HAND)
    first, end, dind = dblock
    mi = _find_key(bare, first, end, dind, "models")
    if mi is None:
        if isinstance(before.get("defaults"), dict) and "models" in before["defaults"]:
            raise WorkspaceError(BY_HAND)
        new = [f"{' ' * dind}models:{eol}", f"{' ' * (dind + 2)}{role}: {model}{eol}"]
        lines[end:end] = _ensure_eol(lines, end, eol) + new
    else:
        if _code(bare[mi]).split(":", 1)[1].strip():             # models: {...}
            raise WorkspaceError(BY_HAND)
        mblock = _block(bare, mi)
        if mblock is None or mblock[1] > end:
            raise WorkspaceError(BY_HAND)
        mfirst, mend, mind = mblock
        ri = _find_key(bare, mfirst, mend, mind, role)
        if ri is None:
            lines[mend:mend] = _ensure_eol(lines, mend, eol) + [f"{' ' * mind}{role}: {model}{eol}"]
        else:
            head, _, rest = bare[ri].partition(":")
            code = _code(rest)
            if code.strip()[:1] in ("|", ">", "&", "*", "[", "{", "!") or _block(bare, ri) is not None:
                raise WorkspaceError(BY_HAND)
            comment = rest[len(code):].strip()
            tail = lines[ri][len(bare[ri]):]
            lines[ri] = f"{head}: {model}{'  ' + comment if comment else ''}{tail}"
    out = "".join(lines)
    try:
        after = yaml.safe_load(out) or {}
        expect = {**before, "defaults": {**(before.get("defaults") or {}),
                                         "models": {**((before.get("defaults") or {}).get("models") or {}), role: model}}}
    except yaml.YAMLError:
        after = expect = None
    if after != expect:
        raise WorkspaceError(BY_HAND)
    return out


def _ensure_eol(lines: list[str], at: int, eol: str) -> list[str]:
    """When the line before `at` has no line ending (the last line of the file), give it one."""
    if at and not lines[at - 1].endswith(("\n", "\r")):
        lines[at - 1] += eol
    return []


def set_role(argv_value: str) -> str:
    """`connect model --set-role ROLE=MODEL`: write it to the workspace file; the line to print."""
    from dockitchen import workspace
    from dockitchen.backends import ROLES
    role, sep, model = argv_value.partition("=")
    role, model = role.strip(), model.strip()
    key = SET_ROLE_ALIASES.get(role, role)
    if not sep or key not in ROLES:
        raise WorkspaceError(f"--set-role takes ROLE=MODEL, ROLE one of {', '.join([*ROLES, *SET_ROLE_ALIASES])}")
    if not MODEL_ID.match(model):
        raise WorkspaceError(f"{model!r} is not a model id (letters, digits and . _ : / @ + - only)")
    from dockitchen import gitsync
    root = workspace.workspace_root()
    f = root / FILE
    mode = gitsync.sync_mode(root)
    top = _git(root, "rev-parse", "--show-toplevel")
    top = Path(top).resolve() if top else None
    rel = f.resolve().relative_to(top).as_posix() if top else None
    with gitsync.lock(top):      # from the pull to the push; never across a model run
        try:
            if mode == "auto" and top is not None:
                if gitsync._run(top, "status", "--porcelain", "--", rel).stdout.strip():
                    raise WorkspaceError(f"{FILE} has uncommitted changes; commit them first, then set the role")
                gitsync.before_change(top, mode=mode)
            try:
                text = f.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as e:
                raise WorkspaceError(f"{f}: {e}") from None
            new = set_role_text(text, key, model)
            sha = None
            if new != text:
                f.write_bytes(new.encode("utf-8"))
                if mode == "auto" and top is not None:
                    try:
                        sha = gitsync.commit(top, [rel], f"DocKitchen: set {key} model")
                    except gitsync.SyncError:
                        f.write_bytes(text.encode("utf-8"))      # as claims._put_back: no dirty file left behind
                        raise
        except gitsync.SyncError as e:
            raise WorkspaceError(str(e)) from None
        line = f"defaults.models.{key}: {model}"
        print(line)
        jsonout.put(commit=sha)
        if sha:
            print(f"committed {sha[:7]}")
            gitsync.after_commit(top, sha, mode=mode)
    return line


def connect_model(argv: list[str]) -> int:
    """`dockitchen connect model`: list the backends; with one, store its key (--key) or try it (--test)."""
    import getpass
    import sys
    from dockitchen import keys
    from dockitchen.backends import (BackendError, backend_name_for, backend_names, check_all, format_check,
                                     get_backend, resolve_model)
    ap = argparse.ArgumentParser(
        prog="dockitchen connect model",
        description="List the model backends and whether each is ready (no network call). With a BACKEND: --key "
                    "stores its API key in the OS keychain (needs dockitchen[keyring]); --test makes one real call "
                    "that costs a few tokens (max_tokens 1 for anthropic and litellm, a one-word prompt for the "
                    "CLIs) and prints the reply.")
    ap.add_argument("backend", nargs="?")
    ap.add_argument("--key", action="store_true", help="ask for the backend's API key and store it in the keychain")
    ap.add_argument("--key-name", help=f"which key --key stores, one of {', '.join(keys.KNOWN[:-1])} "
                                       "(litellm: default OPENAI_API_KEY)")
    ap.add_argument("--test", action="store_true", help="make one call to the backend; costs a few tokens")
    ap.add_argument("--model", help="the model id --test uses (default: a small one per backend)")
    ap.add_argument("--set-role", metavar="ROLE=MODEL", help="set defaults.models.ROLE in dockitchen.workspace.yaml "
                    "(a text edit of that one key); ROLE is writer, judge or a role defaults.models knows")
    a = ap.parse_args(argv)
    if a.set_role is not None:
        if a.backend or a.key or a.test or a.key_name or a.model:
            raise WorkspaceError("--set-role goes alone: dockitchen connect model --set-role ROLE=MODEL")
        set_role(a.set_role)
        return 0
    names = backend_names()
    if a.backend is None:
        if a.key or a.test:
            raise WorkspaceError("--key and --test need a backend: " + ", ".join(names))
        for row in check_all():
            print(format_check(*row))
        return 0
    if a.backend not in names:
        raise WorkspaceError(f"unknown backend {a.backend!r}; one of {', '.join(names)}")
    if a.key_name and not a.key:
        raise WorkspaceError("--key-name goes with --key")
    if not (a.key or a.test):
        print(format_check(*check_all(a.backend)[0]))
        return 0
    if a.key:
        secret_names = keys.KNOWN[:-1]                  # the last one is a URL, not a secret
        if a.backend not in KEY_NAMES:
            raise WorkspaceError(f"the {a.backend} backend takes no API key")
        var = a.key_name or KEY_NAMES[a.backend]
        if var not in secret_names or (a.backend == "anthropic" and var != KEY_NAMES["anthropic"]):
            raise WorkspaceError(f"the {a.backend} backend takes "
                                 + (KEY_NAMES["anthropic"] if a.backend == "anthropic" else f"one of {', '.join(secret_names)}"))
        value = getpass.getpass(f"{var}: ").strip()
        if not value:
            raise WorkspaceError("no key entered; nothing stored")
        try:
            keys.set(var, value)
        except keys.KeyStoreMissing as e:
            raise WorkspaceError(str(e)) from None
        except Exception as e:
            raise WorkspaceError(f"the keychain refused {var}: {type(e).__name__}") from None
        print(f"stored {var} in the OS keychain")
    if a.test:
        model = a.model
        if not model:
            writer = resolve_model("writer")
            if backend_name_for(writer)[0] == a.backend:
                model = backend_name_for(writer)[1]
            else:
                model = TEST_MODELS.get(a.backend)
        if not model:
            raise WorkspaceError(f"pass --model for the {a.backend} backend")
        backend = get_backend(a.backend)
        mod = sys.modules.get(type(backend).__module__)
        cap = getattr(mod, "MAX_TOKENS", None)
        if cap is not None:
            mod.MAX_TOKENS = 1
        try:
            c = backend.complete("Answer in one word.", "Say ok.", model)
        except Exception as e:            # BackendError, or a raw SDK error
            print(f"{a.backend} test failed: {e}" if isinstance(e, BackendError)
                  else f"{a.backend} test failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        finally:
            if cap is not None:
                mod.MAX_TOKENS = cap
        cost = f", ${c.cost_usd:.4f}" if c.cost_usd is not None else ""
        print(f"{a.backend} test ok: {c.text.strip()[:80]!r} ({c.model}, {c.input_tokens} in / "
              f"{c.output_tokens} out{cost})")
    return 0


def connect(argv: list[str]) -> int:
    import sys
    if argv[:1] == ["model"]:
        return connect_model(argv[1:])
    ap = argparse.ArgumentParser(prog="dockitchen connect", description="Connect a workspace git repo",
                                 epilog=CONNECT_FLAGS, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", choices=["git"])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--here", action="store_true")
    g.add_argument("--path")
    g.add_argument("--url")
    g.add_argument("--new")
    ap.add_argument("--to")
    ap.add_argument("--name")
    a = ap.parse_args(argv)
    if not (a.here or a.path or a.url or a.new):
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(f"dockitchen connect git needs one of:\n{CONNECT_FLAGS}", file=sys.stderr)
            return 2
        a = _ask_connect()
    if a.to and not a.url:
        raise WorkspaceError("--to goes with --url")
    if a.url:
        root = clone(a.url, a.to, a.name)
    elif a.new:
        root = init(a.new, a.name)
    else:
        root = Path(a.path).expanduser().resolve() if a.path else Path.cwd().resolve()
        if not (root / FILE).is_file():
            raise WorkspaceError(f"{root} has no {FILE}; use --new to make one there or --url to clone one")
        _register(_new_name(a.name, root), root)
    _check_remote(root)
    return 0


def commit_cmd(argv: list[str]) -> int:
    """`dockitchen commit -m <msg> [--requested-by <v>] [--push] <paths>...`. Nothing changed under the paths:
    `nothing to commit`, exit 0 (a step-making command under git.sync auto has committed them already)."""
    from dockitchen import gitsync
    from dockitchen.workspace import workspace_root
    ap = argparse.ArgumentParser(prog="dockitchen commit", description="Commit these paths in the workspace's repo")
    ap.add_argument("-m", "--message", required=True)
    ap.add_argument("--requested-by", help=f"adds 'Requested-by: <v>' (default: ${gitsync.ENV_REQUESTED_BY})")
    ap.add_argument("--push", action="store_true", help="push it, only if it is the one commit ahead of upstream")
    ap.add_argument("paths", nargs="+")
    a = ap.parse_args(argv)
    ws = workspace_root()
    top = _git(ws, "rev-parse", "--show-toplevel")
    if not top:
        raise WorkspaceError(f"{ws} is not in a git repo; run git init there or dockitchen connect git")
    paths = [Path(p).expanduser().resolve() for p in a.paths]
    for given, p in zip(a.paths, paths):
        if gitsync._run(top, "check-ignore", "-q", "--", str(p)).returncode == 0:
            raise WorkspaceError(f"{given} is ignored by git; not committed")
    try:
        known = all(p.exists() or gitsync._run(top, "ls-files", "--", str(p)).stdout.strip() for p in paths)
        if known and not gitsync.changed(Path(top), paths):   # e.g. a command under git.sync auto committed them
            print("nothing to commit")
            jsonout.put(sha=None, commit=None, pushed=False)
            return 0
        sha = gitsync.commit(Path(top), paths, a.message, requested_by=a.requested_by)
    except gitsync.SyncError as e:
        raise WorkspaceError(str(e)) from None
    print(f"committed {sha[:7]}")
    pushed = gitsync.after_commit(Path(top), sha, explicit=True) if a.push else False
    jsonout.put(sha=sha, commit=sha, pushed=pushed)       # `commit`: the key other commands use (sha kept)
    return 0


def init_cmd(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen init", description="Make a new workspace in an empty folder")
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--agent-files", action="store_true",
                    help="write AGENTS.md and .agents/skills/dockitchen/SKILL.md into the current workspace "
                         "(files that exist are left as they are; nothing is committed)")
    ap.add_argument("--name")
    ap.add_argument("--remote", metavar="URL", help="add it as origin and push")
    ap.add_argument("--create", choices=["github", "gitlab"], help="create a private repo with gh or glab")
    a = ap.parse_args(argv)
    if a.agent_files:
        if a.folder or a.name or a.remote or a.create:
            raise WorkspaceError("--agent-files works on the current workspace; give no folder or other option")
        return _agent_files_cmd()
    if not a.folder:
        ap.error("the folder is required")
    init(a.folder, a.name, a.remote, a.create)
    return 0


def _agent_files_cmd() -> int:
    from dockitchen.workspace import workspace_root
    root = workspace_root()
    skipped: dict = {}
    written = write_agent_files(root, skipped=skipped)
    for rel in AGENT_FILES:
        print(f"{root / rel}" if root / rel in written else f"{root / rel} {skipped.get(root / rel, 'exists; left as it is')}")
    if written:
        names = " ".join(p.relative_to(root).as_posix() for p in written)     # git takes forward slashes everywhere
        print(f"not committed; commit them when you are ready: git add {names} && git commit -m 'Add agent files'")
    jsonout.put(written=[str(p) for p in written])
    return 0


def clone_cmd(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen clone", description="Clone a workspace repo and name it")
    ap.add_argument("url")
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--name")
    a = ap.parse_args(argv)
    clone(a.url, a.folder, a.name)
    return 0


def org_cmd(argv: list[str]) -> int:
    """`dockitchen org status [--json] | fetch | update [--rev <sha>]`: the workspace's org pack (orgpack.py)."""
    from dockitchen import gitsync, orgpack, workspace
    ap = argparse.ArgumentParser(prog="dockitchen org", description="The workspace's org pack: a git repo pinned "
                                 "by commit")
    sub = ap.add_subparsers(dest="action", metavar="<action>", required=True)
    st = sub.add_parser("status", help="the pin, the pack's folder, a local override, shadowed files")
    st.add_argument("--json", action="store_true")
    sub.add_parser("fetch", help="check the pinned commit out into the cache")
    up = sub.add_parser("update", help="pin another commit (default: the pack repo's main) and commit the change")
    up.add_argument("--rev", metavar="SHA", help="the commit to pin")
    a = ap.parse_args(argv)
    root = workspace.workspace_root()
    spec = orgpack.workspace_spec(root)
    if spec is None:
        raise WorkspaceError(f"{root / FILE} has no org: key; add org: {{name, repo, rev}} to use an org pack")
    if spec.path is not None and a.action in ("fetch", "update"):
        print(f"nothing to fetch: the {spec.name} pack is part of this workspace")
        jsonout.put(rev=spec.rev)
        return 0
    if a.action == "status":
        try:
            s = workspace.settings(root)
        except WorkspaceError:
            s = None
        out = orgpack.status(spec, s)
        if a.json:
            print(json.dumps(out, indent=1))
        else:
            print(f"org {spec.name} @ {spec.rev}  ({spec.repo})" if spec.path is None
                  else f"org {spec.name}: pack in workspace at {spec.rel}")
            print(f"root: {out['root'] or '-'}")
            print(f"override: {out['override'] or 'none'}")
            for k in ("warning", "error"):
                if out[k]:
                    print(out[k])
            print(f"shadowed: {len(out['shadowed'])}")
            for f in out["shadowed"]:
                print(f"  {f}")
        return 1 if out["error"] else 0
    if a.action == "fetch":
        d = orgpack.fetch(spec)
        print(f"org {spec.name} @ {spec.rev[:7]} in {d}")
        jsonout.put(rev=spec.rev)
        return 0
    new = a.rev or orgpack.remote_main(spec)
    if not orgpack.REV.match(new):
        raise orgpack.OrgError(f"--rev must be a commit sha (7 to 40 hex digits), got {new!r}")
    orgpack.fetch(orgpack.OrgSpec(spec.name, spec.repo, new))       # an unknown rev stops here; the file is unchanged
    jsonout.put(rev=new)
    if new == spec.rev:
        print(f"org {spec.name} already pins {new[:7]}")
        return 0
    f = root / FILE
    top = _git(root, "rev-parse", "--show-toplevel")
    try:
        if top:
            gitsync.before_change(Path(top))
        f.write_text(orgpack.rewrite_rev(f.read_text(), spec.rev, new))
        workspace._load.cache_clear()
        print(f"org {spec.name}: {spec.rev[:7]} -> {new[:7]}")
        if not top:
            print(f"{root} is not in a git repo; not committed")
            return 0
        sha = gitsync.commit(Path(top), [f], f"dockitchen org update: {spec.name} @ {new[:7]}")
    except gitsync.SyncError as e:
        raise WorkspaceError(str(e)) from None
    print(f"committed {sha[:7]}")
    gitsync.after_commit(Path(top), sha)
    return 0


def doctor_cmd(argv: list[str]) -> int:
    """`dockitchen doctor`: one line per check (version, workspace, requires, org pack, backends); exit 1 when one fails.
    With --json, `checks: [{name, ok, detail}]` holds each check (a backend that is skipped is not a failure)."""
    from dockitchen import __version__, orgpack, workspace
    argparse.ArgumentParser(prog="dockitchen doctor", description="Check this install and the workspace").parse_args(argv)
    root = workspace.workspace_root()
    checks: list[dict] = []

    def say(name: str, ok: bool, line: str) -> None:
        print(line)
        checks.append({"name": name, "ok": ok, "detail": line})
    say("version", True, f"dockitchen {__version__}")
    say("workspace", True, f"workspace {root}")
    ok = True
    spec = orgpack.workspace_spec(root)
    try:
        s = workspace.settings(root)
    except orgpack.OrgError:
        s = None                                    # the org line below says why
    except WorkspaceError as e:
        say("workspace file", False, str(e))
        jsonout.put(checks=checks)
        _doctor_help()
        return 1
    if s is not None:
        rs = workspace.requires_status(s, __version__)
        say("requires", rs["ok"], f"requires {rs['spec']} ok" if rs["ok"] and rs["spec"] else "requires none"
            if rs["ok"] else rs["message"])
        ok = ok and rs["ok"]
        from dockitchen import notify
        for line in notify.rule_problems(s.notify):     # a workspace loads with any well-formed kind (0.7 review)
            say("notify", False, line)
            ok = False
        from dockitchen import human_review
        line = human_review.laptop_note()               # requires_acceptance is a team server's (0.7)
        if line:
            say("human review", True, line)
    if spec is None:
        say("org", True, "org none")
    else:
        out = orgpack.status(spec)
        if out["error"]:
            say("org", False, out["error"])
            ok = False
        else:
            overridden = spec.path is not None and out["override"]
            if not overridden:
                say("org", True, f"org {spec.name} in workspace ok" if spec.path is not None
                    else f"org {spec.name} @ {spec.rev[:7]} ok")
            if out["warning"]:
                say("org warning", True, out["warning"])
    ok = _doctor_backends(checks) and ok
    jsonout.put(checks=checks)
    if not ok:
        _doctor_help()
    return 0 if ok else 1


def _doctor_help() -> None:
    """A failed doctor says where to ask, on stdout after its checks; under --json the object says it all."""
    if not jsonout.active():
        from dockitchen import support
        support.say_where_to_get_help(sys.stdout)


def _doctor_backends(checks: list[dict]) -> bool:
    """Print the `backends` block (and add a `backend <name>` check per backend). False only when claude-cli failed
    (too old or broken; a missing claude is skipped) and the writer role uses it; another backend's failed or skipped
    never changes the exit code (no network call here)."""
    from dockitchen.backends import backend_name_for, check_all, format_check, resolve_model
    rows = check_all()
    print("backends")
    for row in rows:
        print(f"  {format_check(*row)}")
        checks.append({"name": f"backend {row[0]}", "ok": row[1] != "failed", "detail": format_check(*row)})
    try:
        writer = backend_name_for(resolve_model("writer"))[0]
    except Exception:
        writer = "claude-cli"
    return not any(name == "claude-cli" == writer and status == "failed" for name, status, _ in rows)
