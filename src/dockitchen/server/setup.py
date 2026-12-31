"""`dockitchen serve setup`: a team server's files, in one command, on a Linux or macOS host (0.8).

It asks for the web address, the first admin, the documents' Git repo, the AI provider and Google sign-in, checks each
answer, and then makes one folder:

    config.yaml     the server's configuration (config.py), no secret in it
    server.env      the secrets, 0600: `serve --env-file` and the service unit read it
    deploy_key      the server's own SSH key for the documents' repo (with `deploy_key.pub`), and `known_hosts`
    nginx.conf      the proxy in front of the server, filled in
    workspace/      the documents: a clone of the repo, or the starter kit
    state/          the database and the signing keys

It ends with the commands left to run. It starts no service and never becomes root: it runs as the account the server
will run as. `config.yaml` is written last, once the admin exists, so a setup that stopped half way runs again and
picks up what is there; with a `config.yaml` in the folder it refuses, and changes nothing.

No secret is ever an argument (`ps` shows those): keys and passwords come from a hidden prompt, the environment or
stdin. None is printed.
"""
from __future__ import annotations

import argparse
import atexit
import contextlib
import datetime as dt
import getpass
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from dockitchen.server import config as config_mod

CONFIG, ENV, KEY, KNOWN_HOSTS, NGINX = "config.yaml", "server.env", "deploy_key", "known_hosts", "nginx.conf"
WORKSPACE_FILE = "dockitchen.workspace.yaml"
FIRST_COMMIT = "Start a DocKitchen workspace"
CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 (an env var name)
PROVIDERS = ("anthropic", "openai", "gemini", "claude-code")
PORTS = range(8080, 8100)
GIT_TIMEOUT_S = 300
_SSH_URL = re.compile(r"ssh://(?:[\w.-]+@)?\w[\w.-]*(?::\d+)?/[^\s]+|[\w.]+@\w[\w.-]*:[^\s]+")
_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


class SetupError(Exception):
    """A refusal, in plain words."""


@dataclass
class Answers:
    root: Path
    instance: str
    port: int
    url: str
    email: str
    name: str
    password: str = field(repr=False)
    repo: str | None
    git_email: str
    provider: str
    google_domain: str | None
    secrets: dict[str, str] = field(repr=False)


# --- checks: each returns the tidied value, or raises ValueError in words that can be shown as they are ---------------

def clean_url(raw: str) -> str:
    """`https://<host>`, from an address with or without the scheme."""
    s = raw.strip().rstrip("/")
    if "://" not in s:
        s = f"https://{s}"
    scheme, host = s.split("://", 1)
    if scheme.lower() != "https":
        raise ValueError("the address must start with https://")
    host = host.lower()
    if not _HOST.fullmatch(host) or len(host) > 253:
        raise ValueError("give a host name alone, such as https://dockitchen.example.com (no port, no path)")
    return f"https://{host}"


def clean_repo(raw: str) -> str:
    """An SSH address, an https address with no login in it, or a folder on this host."""
    s = raw.strip()
    if _SSH_URL.fullmatch(s):
        return s
    if re.fullmatch(r"https://[^\s@]+/[^\s@]+", s):
        return s
    if s.startswith("/") and not re.search(r"\s", s):
        return s
    if s.startswith("https://") and "@" in s:
        raise ValueError("leave the login out of the address; an SSH address (git@...) uses a deploy key instead")
    raise ValueError("give the repo's SSH address, such as git@github.com:acme/content.git")


def clean_email(raw: str) -> str:
    s = raw.strip().lower()
    if not re.fullmatch(r"[^\s@,\"'\\]+@[^\s@,\"'\\]+", s) or not s.isprintable():
        raise ValueError("that is not an email address")
    return s


def clean_name(raw: str) -> str:
    s = raw.strip()
    if not s.isprintable():
        raise ValueError("the name must not contain control characters")
    return s


def clean_instance(raw: str) -> str:
    s = raw.strip()
    if not re.fullmatch(config_mod.INSTANCE_RE, s) or s.endswith("\n"):
        raise ValueError("lowercase letters, digits and -, up to 32, starting with a letter")
    return s


def clean_domain(raw: str) -> str:
    s = raw.strip().lower()
    if s and not config_mod._DOMAIN_RE.fullmatch(s):
        raise ValueError("that is not a domain name, like example.com")
    return s


def clean_secret(raw: str) -> str:
    """A secret as the env file can hold it: one word, with nothing systemd's EnvironmentFile= would read as quoting."""
    s = raw.strip()
    if not s:
        raise ValueError("it is empty")
    if not all("!" <= c <= "~" for c in s) or any(c in s for c in "\"'\\"):
        raise ValueError("it has a character a key cannot have; copy it again")
    return s


def clean_provider(raw: str) -> str:
    s = raw.strip().lower()
    if s.isdigit() and 1 <= int(s) <= len(PROVIDERS):
        return PROVIDERS[int(s) - 1]
    if s not in PROVIDERS:
        raise ValueError(f"one of: {', '.join(PROVIDERS)}")
    return s


def clean_root(raw: str) -> Path:
    s = raw.strip()
    if not s:
        raise ValueError("name a folder")
    root = Path(s).expanduser().absolute()
    if re.search(r"\s", str(root)):
        raise ValueError("a service unit cannot use a path with a space; use another folder")
    if (root / CONFIG).exists():
        raise ValueError(f"{root / CONFIG} exists. Setup never changes a server that is set up: edit that file, or use "
                         "another folder")
    return root


# --- asking ------------------------------------------------------------------------------------------------------------

class Asker:
    """The questions. With `interactive` False nothing is asked: a missing answer is a SetupError naming its flag."""

    def __init__(self, interactive: bool, ask: Callable[[str], str] = input,
                 ask_secret: Callable[[str], str] = getpass.getpass, environ=os.environ):
        self.interactive, self._ask, self._ask_secret, self.environ = interactive, ask, ask_secret, environ

    def value(self, given: str | None, flag: str, question: str, clean: Callable, default: str | None = None):
        if given is not None or not self.interactive:
            raw = given if given is not None else default
            if raw is None:
                raise SetupError(f"{flag} is needed")
            try:
                return clean(raw)
            except ValueError as e:
                raise SetupError(f"{flag}: {e}") from None
        shown = f"{question} [{default}]: " if default else f"{question}: "
        while True:
            try:
                return clean(self._ask(shown).strip() or default or "")
            except ValueError as e:
                print(f"  {e}")

    def yes(self, question: str) -> bool:
        return self._ask(f"{question} [Y/n]: ").strip().lower() in ("", "y", "yes")

    def secret(self, var: str, label: str, check: Callable[[str], str]) -> str:
        """The secret the server will know as `var`: from the environment when it is there (asked about first), else
        from a hidden prompt. `check` returns it tidied, or raises ValueError."""
        given = self.environ.get(var, "").strip()
        if not self.interactive:
            if not given:
                raise SetupError(f"{var} is needed in the environment")
            try:
                return check(given)
            except ValueError as e:
                raise SetupError(f"{var}: {e}") from None
        if given and self.yes(f"{var} is set in this terminal. Use it?"):
            try:
                return check(given)
            except ValueError as e:
                print(f"  {e}")
        while True:
            try:
                return check(self._ask_secret(f"{label} (hidden): "))
            except ValueError as e:
                print(f"  {e}")

    def password(self, email: str, from_stdin: bool) -> str:
        from dockitchen.server import passwords
        if from_stdin:
            pw = sys.stdin.readline().rstrip("\r\n")
            reason = passwords.problem(pw, email)
            if reason:
                raise SetupError(reason)
            return pw
        if not self.interactive:
            raise SetupError("--password-stdin is needed")
        while True:
            pw = self._ask_secret("Admin password (hidden, at least 8 characters): ")
            reason = passwords.problem(pw, email)
            if reason is None and self._ask_secret("Again: ") != pw:
                reason = "the two passwords differ"
            if reason is None:
                return pw
            print(f"  {reason}")


def _need_extra(provider: str) -> None:
    from dockitchen import providers
    extra = {"anthropic": "anthropic", "litellm": "litellm"}.get(providers.PROVIDERS[provider].backend)
    if extra and importlib.util.find_spec(extra) is None:
        raise ValueError(f'{provider} needs a package that is not installed here. Run: uv tool install --force '
                         '"dockitchen[anthropic,litellm]", then run setup again')
    if provider == "claude-code" and not providers.claude_code_available():
        raise ValueError("Claude Code is not on this account's PATH, or is too old. Install it for this account, or "
                         "pick a provider with a key")


def _ai_secret(asker: Asker, provider: str, checked: bool) -> tuple[str, str]:
    """(variable, value) of the provider's credential, tried once with the provider unless `checked` is False."""
    from dockitchen import providers
    from dockitchen.backends import env as backend_env
    p = providers.PROVIDERS[provider]
    var = p.key_name or CLAUDE_TOKEN

    def check(raw: str) -> str:
        value = clean_secret(raw if p.key_name is None else providers.clean_key(raw))
        if not checked:
            return value
        print(f"  Checking it with {p.label}.")
        try:
            if p.key_name is None:
                providers.check_claude_code(env=backend_env.backend_env(p.backend, {**os.environ, var: value}))
            else:
                providers.check_key(provider, value)
        except providers.KeyUnreachable as e:       # a ConnectionError, not a ValueError
            raise SetupError(f"{e} (--no-key-check saves the key unchecked)") from None
        except providers.ClaudeCodeSignedOut:
            raise ValueError("Claude Code did not accept this token. Make a new one with: claude setup-token") from None
        return value

    if asker.interactive:
        print("  Make a token on a computer signed in to the subscription: claude setup-token" if p.key_name is None
              else f"  Get a key: {p.key_page}")
    return var, asker.secret(var, f"{p.label} {'token' if p.key_name is None else 'key'}", check)


def _free_port() -> int:
    from dockitchen.server import service
    from dockitchen.start_cmd import port_free
    taken = service.installed()
    for port in PORTS:
        if port not in taken and port_free(port):
            return port
    raise SetupError(f"no free port from {PORTS[0]} to {PORTS[-1]}: pass --port")


def _port(raw: str) -> int:
    if not raw.strip().isdecimal() or not 1024 <= int(raw) <= 65535:
        raise ValueError("a number from 1024 to 65535")
    return int(raw)


def collect(args, asker: Asker) -> Answers:
    """Every answer, checked. Nothing is written."""
    instance = asker.value(args.instance, "--instance", "", clean_instance, "team") if (
        args.instance or not asker.interactive) else "team"
    root = asker.value(args.dir, "--dir", "Folder for the server's files", clean_root,
                       f"~/dockitchen-server/{instance}")

    def provider_ok(raw: str) -> str:
        got = clean_provider(raw)
        _need_extra(got)
        return got
    provider = asker.value(args.provider, "--provider",
                           "AI provider: 1 Anthropic, 2 OpenAI, 3 Gemini, 4 Claude Code (a Claude subscription)",
                           provider_ok)
    port = asker.value(args.port, "--port", "", _port) if args.port else _free_port()
    url = asker.value(args.url, "--url", "Web address people will open, such as https://dockitchen.example.com",
                      clean_url)
    email = asker.value(args.admin_email, "--admin-email", "First admin's email", clean_email)
    name = asker.value(args.admin_name, "--admin-name", "First admin's name", clean_name, email.split("@")[0])
    password = asker.password(email, args.password_stdin)
    if asker.interactive and args.repo is None:
        print("The documents live in a Git repo. Give one that is empty, or one that is a DocKitchen workspace.")
        repo = asker.value(None, "--repo", "Its SSH address (Enter to start without one)",
                           lambda s: clean_repo(s) if s.strip() else None)
    else:
        repo = asker.value(args.repo, "--repo", "", clean_repo) if args.repo else None
    git_email = asker.value(args.git_email or email, "--git-email", "", clean_email)

    secrets = dict([_ai_secret(asker, provider, not args.no_key_check)])
    domain = asker.value(args.google_domain, "--google-domain",
                         "Google Workspace domain whose people sign in with Google (Enter for passwords only)",
                         clean_domain, "") or None
    if domain:
        if asker.interactive:
            print(f"  In the OAuth client, add this redirect URI: {url}/signin/google/callback")
        for var, label in ((config_mod.GOOGLE_ID_ENV, "Google client ID"),
                           (config_mod.GOOGLE_SECRET_ENV, "Google client secret")):
            secrets[var] = asker.secret(var, label, clean_secret)
    return Answers(root=root, instance=instance, port=port, url=url, email=email, name=name, password=password,
                   repo=repo, git_email=git_email, provider=provider, google_domain=domain, secrets=secrets)


# --- the files ---------------------------------------------------------------------------------------------------------

def config_text(a: Answers, today: dt.date | None = None) -> str:
    import yaml

    from dockitchen import providers
    p = providers.PROVIDERS[a.provider]
    models: dict = {"backend": p.backend, "roles": dict(p.models)}
    if a.provider == "claude-code":
        models["subscription"] = {"owner": a.email, "made": (today or dt.date.today()).isoformat()}
    data: dict = {
        "instance": a.instance, "state_dir": str(a.root / "state"), "workspace": str(a.root / "workspace"),
        "bind": "127.0.0.1", "port": a.port, "public_url": a.url, "trusted_proxies": ["127.0.0.1"],
        "admins": [a.email], "models": models,
        "budgets": {"daily_calls": config_mod.Budgets.daily_calls,
                    "api_monthly_usd": config_mod.Budgets.api_monthly_usd}}
    if a.google_domain:
        data["signin"] = {"google_domain": a.google_domain}
    return ("# Written by `dockitchen serve setup`. Edit it, then restart the server. Every key:\n"
            "# https://datakitchen.github.io/dockitchen/server/install/#write-the-configuration\n"
            f"# No secret goes here: they are in {ENV}, beside this file.\n"
            + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def env_text(a: Answers) -> str:
    return ("# The server's secrets, one KEY=value per line. Keep this file private; restart the server after a change.\n"
            + "".join(f"{k}={v}\n" for k, v in a.secrets.items()))


def nginx_text(a: Answers) -> str:
    """docs/server/install.md's nginx example, filled in. The variable and the log format carry the instance's name:
    nginx refuses a second one of the same name, and a host can run two instances."""
    host, tag = a.url.split("://", 1)[1], a.instance.replace("-", "_")
    return f"""\
# DocKitchen {a.instance}, written by `dockitchen serve setup`. It goes in nginx's http block (conf.d does).
# The log has no query string and no preview address: both can hold a secret.
map $uri $dk_uri_{tag} {{ ~^/preview/c/[^/]+(?<rest>/.*)?$ /preview/c/***$rest; default $uri; }}
log_format dockitchen_{tag} '$remote_addr [$time_local] "$request_method $dk_uri_{tag} $server_protocol" $status $body_bytes_sent';

server {{
    listen 443 ssl;
    access_log /var/log/nginx/dockitchen-{a.instance}.access.log dockitchen_{tag};
    server_name {host};
    ssl_certificate     /etc/letsencrypt/live/{host}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/{host}/privkey.pem;

    client_max_body_size 14m;          # an image upload: up to 10 MB, sent as base64

    location / {{
        proxy_pass http://127.0.0.1:{a.port};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
    }}
}}

server {{
    listen 80;
    server_name {host};
    access_log /var/log/nginx/dockitchen-{a.instance}.access.log dockitchen_{tag};
    return 301 https://$host$request_uri;
}}
"""


# --- the documents -----------------------------------------------------------------------------------------------------

def _is_ssh(repo: str) -> bool:
    return bool(_SSH_URL.fullmatch(repo))


def ssh_command(root: Path, first: bool = False) -> str:
    """git's ssh for the workspace: the server's own key and its own known_hosts. `first`: setup's own calls, which
    take the git host's key the first time they see it; the server never takes a new or changed one."""
    opts = ["-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={root / KNOWN_HOSTS}",
            "-o", "HashKnownHosts=no"]
    if first:
        opts += ["-o", "StrictHostKeyChecking=accept-new"]
    return shlex.join(["ssh", "-i", str(root / KEY), *opts])


def _git(a: Answers, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    from dockitchen import portable
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if a.repo and _is_ssh(a.repo):
        env["GIT_SSH_COMMAND"] = ssh_command(a.root, first=True)
    try:
        return subprocess.run([portable.exe("git"), *args], cwd=str(cwd or a.root), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT_S, env=env)
    except subprocess.TimeoutExpired:
        raise SetupError(f"git {args[0]} did not finish within {GIT_TIMEOUT_S} seconds") from None


def _said(p: subprocess.CompletedProcess) -> str:
    lines = [s.strip() for s in (p.stderr or p.stdout or "").splitlines() if s.strip()]
    return " ".join(lines[-3:])[:400] or f"exit {p.returncode}"


def _git_ok(a: Answers, *args: str) -> str:
    p = _git(a, *args, cwd=a.root / "workspace")
    if p.returncode != 0:
        raise SetupError(f"git {args[0]} did not work in {a.root / 'workspace'}: {_said(p)}")
    return p.stdout.strip()


def _deploy_key(a: Answers) -> tuple[str, bool]:
    """(the public half, was it made now). A key from a setup that stopped is used again."""
    key, new = a.root / KEY, False
    if not key.exists():
        if shutil.which("ssh-keygen") is None or shutil.which("ssh") is None:
            raise SetupError("ssh and ssh-keygen are needed for an SSH address (on Linux, the openssh-client package)")
        p = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"dockitchen-{a.instance}", "-f",
                            str(key)], capture_output=True, text=True)
        if p.returncode != 0:
            raise SetupError(f"ssh-keygen did not work: {_said(p)}")
        new = True
    return key.with_name(KEY + ".pub").read_text(encoding="utf-8").strip(), new


def _key_help(public: str) -> str:
    return ("Add this deploy key to the repo, with write access (GitHub: Settings, Deploy keys, Add deploy key, "
            f"Allow write access):\n\n{public}\n")


def _reach(a: Answers, asker: Asker) -> None:
    """Until the server's account can read the repo. With no one to ask, one try."""
    public, new = _deploy_key(a) if _is_ssh(a.repo) else ("", False)
    if new and not asker.interactive:
        raise SetupError(f"{_key_help(public)}\nThen run the same command again.")
    shown = False
    if new:
        print(_key_help(public))
        asker._ask("Press Enter when it is added: ")
        shown = True
    while True:
        p = _git(a, "ls-remote", a.repo)
        if p.returncode == 0:
            break
        why = f"cannot read {a.repo}: {_said(p)}"
        if not public or not asker.interactive:
            raise SetupError(why + (f"\n{_key_help(public)}" if public else ""))
        print(f"  {why}")
        if not shown:
            print(_key_help(public))
            shown = True
        if not asker.yes("Try again?"):
            raise SetupError("stopped. Run setup again when the key is added; it uses the same key")
    known = a.root / KNOWN_HOSTS
    if public and known.exists():
        p = subprocess.run(["ssh-keygen", "-l", "-f", str(known)], capture_output=True, text=True)
        if p.returncode == 0:
            print("The git host's key, to compare with the one it publishes:")
            for line in p.stdout.splitlines():
                print(f"  {line}")


def _identify(a: Answers) -> None:
    _git_ok(a, "config", "user.name", "DocKitchen")
    _git_ok(a, "config", "user.email", a.git_email)
    if a.repo and _is_ssh(a.repo):
        _git_ok(a, "config", "core.sshCommand", ssh_command(a.root))


def _first_commit(a: Answers) -> None:
    from dockitchen import start_cmd
    ws = a.root / "workspace"
    try:
        start_cmd._fill_in_starter(ws)      # only what is missing: a copy that was cut short is finished
    except OSError as e:
        raise SetupError(f"could not write the starter kit into {ws}: {e}") from None
    _git_ok(a, "add", "-A")
    _git_ok(a, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", FIRST_COMMIT)


def _has_commit(a: Answers) -> bool:
    return _git(a, "rev-parse", "--verify", "-q", "HEAD", cwd=a.root / "workspace").returncode == 0


def make_workspace(a: Answers) -> None:
    """The workspace folder: the repo's clone (the starter kit is pushed to an empty one), or the starter kit alone."""
    ws = a.root / "workspace"
    if a.repo is None:
        if not (ws / ".git").exists():
            if ws.exists() and any(ws.iterdir()):
                raise SetupError(f"{ws} is not empty and is not a Git repo: move it aside, then run setup again")
            ws.mkdir(exist_ok=True)
            _git_ok(a, "init", "-q", "-b", "main")
        if _git(a, "remote", "get-url", "origin", cwd=ws).returncode == 0:
            raise SetupError(f"{ws} is a clone from an earlier setup: pass the same --repo, or move it aside")
        _identify(a)
        if not _has_commit(a):
            _first_commit(a)
    else:
        if ws.exists() and any(ws.iterdir()):
            origin = _git(a, "remote", "get-url", "origin", cwd=ws)
            if not (ws / ".git").exists() or origin.stdout.strip() != a.repo:
                raise SetupError(f"{ws} is not a clone of {a.repo}: move it aside, then run setup again")
            _identify(a)
            if _has_commit(a) and _git(a, "ls-remote", "--heads", "origin", cwd=ws).stdout.strip():
                _git_ok(a, "pull", "-q", "--ff-only")
        else:
            p = _git(a, "clone", "-q", "--", a.repo, str(ws))
            if p.returncode != 0:
                raise SetupError(f"could not clone {a.repo}: {_said(p)}")
            _identify(a)
        if not _has_commit(a):
            _git_ok(a, "symbolic-ref", "HEAD", "refs/heads/main")
            _first_commit(a)
        elif not (ws / WORKSPACE_FILE).is_file():
            raise SetupError(f"{a.repo} is not empty and has no {WORKSPACE_FILE}, so it is not a DocKitchen workspace. "
                             f"Use an empty repo, or add one to it with `dockitchen init`. Its clone is in {ws}: move "
                             "it aside before you run setup again")
        # asks the git host for the right to push, and says so now rather than at the first draft
        p = _git(a, "push", "-q", "-u", "origin", "HEAD", cwd=ws)
        if p.returncode != 0:
            raise SetupError(f"cannot push to {a.repo}: {_said(p)}\nGive the key write access, then run setup again")
    from dockitchen import workspace
    try:
        found = workspace.settings(ws)
    except workspace.WorkspaceError as e:
        raise SetupError(f"{ws}: {e}") from None
    if a.repo and found.git["sync"] != "auto":
        print(f"Note: {WORKSPACE_FILE} does not say `git: {{sync: auto}}`, so the server will commit and not push.")


# --- putting it together -----------------------------------------------------------------------------------------------

@contextlib.contextmanager
def _environ(extra: dict[str, str]):
    """`extra` in the environment while the config is checked (Google sign-in needs its client there)."""
    old = {k: os.environ.get(k) for k in extra}
    os.environ.update(extra)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _own_runtime_dir() -> dict[str, str]:
    """{XDG_RUNTIME_DIR: a private folder} when the account has none (`sudo -u`, `su`), else {}. pixeltable-pgserver
    picks its lock's folder when it is imported, and would otherwise lock /tmp/.lockfile, which fails when another
    account on this host made it first. The folder goes at exit, after that package's own exit handler ran (atexit
    runs the last registered first)."""
    if os.path.isdir(os.environ.get("XDG_RUNTIME_DIR", "")):
        return {}
    d = tempfile.mkdtemp(prefix="dk-")
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    os.mkdir(os.path.join(d, "python_PostgresServer"))      # the package does not make it
    return {"XDG_RUNTIME_DIR": d}


def _create_admin(cfg, a: Answers) -> None:
    from dockitchen.server import cli
    try:
        with _environ(_own_runtime_dir()):
            cli.create_admin(cfg, a.email, a.name, a.password)
    except ValueError as e:
        if str(e) != f"an account for {a.email} exists":
            raise
        print(f"The admin {a.email} is there from an earlier setup, with the password given then.")


def build(a: Answers, asker: Asker) -> None:
    from dockitchen.start_cmd import _write_private
    a.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(a.root, 0o700)         # the secrets, the deploy key and the database are in it
    draft = a.root / f"{CONFIG}.new"
    _write_private(draft, config_text(a))
    try:
        with _environ(a.secrets):
            cfg = config_mod.load(argparse.Namespace(config=str(draft)), environ={})
            config_mod.validate(cfg)            # before anything slow: a bad answer stops here
            if a.repo:
                _reach(a, asker)
            print("Making the workspace.")
            make_workspace(a)
            _write_private(a.root / ENV, env_text(a))
            _write_private(a.root / NGINX, nginx_text(a))
            print("Making the database and the first admin.")
            _create_admin(cfg, a)
        os.replace(draft, a.root / CONFIG)
    finally:
        draft.unlink(missing_ok=True)


def next_steps(a: Answers) -> str:
    from dockitchen.server import service
    host = a.url.split("://", 1)[1]
    exe, config, env = Path(sys.prefix).resolve() / "bin" / "dockitchen", a.root / CONFIG, a.root / ENV
    install = f"{exe} serve service install --config {config} --env-file {env}"
    unit = service.unit_name(a.instance)
    out = [f"The server's files are in {a.root}. Nothing is running yet. What is left:", ""]
    if service._kind() == "systemd":
        out += ["1. Start it, as a user who can sudo:",
                # Python run as root would leave root's .pyc files in this account's install, and its next upgrade
                # could not remove them
                f"     sudo env PYTHONDONTWRITEBYTECODE=1 {install} --system --user {getpass.getuser()}",
                "     sudo systemctl daemon-reload",
                f"     sudo systemctl enable --now {unit}",
                "2. Put nginx with a certificate in front (certbot is one way to get it):",
                f"     sudo certbot certonly --nginx -d {host}",
                f"     sudo cp {a.root / NGINX} /etc/nginx/conf.d/dockitchen-{a.instance}.conf",
                "     sudo nginx -t && sudo systemctl reload nginx"]
    else:
        out += ["1. Start it, as this account:",
                f"     {install}",
                f"     launchctl bootstrap gui/$(id -u) {service.unit_dir() / unit}",
                f"2. Put nginx with a certificate for {host} in front. {a.root / NGINX} is its configuration;",
                "   set the two ssl_certificate paths in it."]
    out += [f"3. Open {a.url} and sign in as {a.email}. It asks you to set up an authenticator app.", ""]
    if a.repo is None:
        out += [f"The documents are only on this host, in {a.root / 'workspace'}. To keep them on GitHub or GitLab too:",
                "https://datakitchen.github.io/dockitchen/how-to/connect-a-repo/"]
    out += ["Set up backups before people rely on it: https://datakitchen.github.io/dockitchen/server/backup/"]
    return "\n".join(out)


def _refuse_host() -> None:
    if sys.platform == "win32":
        raise SetupError("a team server runs on Linux or macOS. On this computer, use dockitchen start")
    if os.geteuid() == 0:
        raise SetupError("run setup as the account the server will run as, not as root (its database refuses root). To "
                         "make one on Linux:\n"
                         "  useradd --system --create-home --home-dir /opt/dockitchen/home --shell /usr/sbin/nologin "
                         "dockitchen\n"
                         "https://datakitchen.github.io/dockitchen/server/install/ has the commands")
    from dockitchen import start_cmd
    problem = start_cmd.git_problem()
    if problem:
        raise SetupError(problem.replace("dockitchen start", "dockitchen serve setup"))


def add_parser(sub) -> None:
    p = sub.add_parser("setup", help="set up a team server: ask for what it needs, then write its files",
                       description="Set up a team server on this host, as the account it will run as. Asks for what "
                                   "the flags leave out. Never changes a server that is set up.",
                       epilog="Secrets are never flags. Without a terminal they come from the environment: "
                              "ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY or CLAUDE_CODE_OAUTH_TOKEN for the "
                              "provider, DOCKITCHEN_GOOGLE_CLIENT_ID and DOCKITCHEN_GOOGLE_CLIENT_SECRET for Google.")
    p.add_argument("--dir", metavar="DIR", help="the folder for the server's files (~/dockitchen-server/<instance>)")
    p.add_argument("--instance", metavar="NAME", help="the server's name (team)")
    p.add_argument("--port", metavar="PORT", help="the port it listens on, on 127.0.0.1 (the first free one from 8080)")
    p.add_argument("--url", metavar="URL", help="the address people open: https://<host>")
    p.add_argument("--admin-email", metavar="EMAIL", help="the first admin")
    p.add_argument("--admin-name", metavar="NAME", help="the first admin's name")
    p.add_argument("--password-stdin", action="store_true", help="read the admin's password as one line from stdin")
    p.add_argument("--repo", metavar="ADDRESS", help="the documents' Git repo: an empty one, or a DocKitchen workspace")
    p.add_argument("--git-email", metavar="EMAIL", help="the email the server commits with (the admin's)")
    p.add_argument("--provider", metavar="NAME", help=f"the AI provider: {', '.join(PROVIDERS)}")
    p.add_argument("--no-key-check", action="store_true", help="save the provider's key without trying it")
    p.add_argument("--google-domain", metavar="DOMAIN", help="the Google Workspace domain that signs in with Google")
    p.add_argument("--non-interactive", action="store_true", help="ask nothing; a missing answer stops the setup")


def main(args) -> int:
    asker = Asker(interactive=not args.non_interactive and not args.password_stdin and sys.stdin.isatty())
    try:
        if args.config:
            raise SetupError(f"setup writes its own {CONFIG}: use --dir to say where, not --config")
        _refuse_host()
        a = collect(args, asker)
        build(a, asker)
    except (SetupError, ValueError, OSError) as e:
        print(f"dockitchen serve setup: {e}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\ndockitchen serve setup: stopped. Run it again to go on.", file=sys.stderr)
        return 130
    print()
    print(next_steps(a))
    return 0
