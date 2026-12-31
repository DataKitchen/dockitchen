"""Service units, one per instance: `dockitchen serve service install --config FILE`.

Three kinds of unit, all running `<venv>/bin/dockitchen serve --config <abs file>`:
- macOS, per user: `~/Library/LaunchAgents/io.dockitchen.dockitchen-<instance>.plist` (launchd);
- Linux, per user: `~/.config/systemd/user/dockitchen-<instance>.service`;
- Linux, system-wide (`--system --user <account>`): `/etc/systemd/system/dockitchen-<instance>.service`, run as that
  account, hardened, with the instance's secrets in `/etc/dockitchen/<instance>.env` (root:<account> 0640). The
  secrets are never written into a unit, a config or a repo; the installer does not create or read that file.

Nothing here starts a unit: `install` writes the file and prints the commands that load it.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import re
import shlex
import sys
from pathlib import Path

from dockitchen.server import config as config_mod

UNIT_DIR_ENV = "DOCKITCHEN_UNIT_DIR"
SYSTEM_UNIT_DIR = Path("/etc/systemd/system")
ENV_DIR = Path("/etc/dockitchen")
LABEL_PREFIX = "io.dockitchen.dockitchen-"
# How long systemd (TimeoutStopSec) lets a stop take before it SIGKILLs what is left: above serve's own bound
# (server.STOP_LIMIT_S, 120 s), which covers the wait for running jobs (0.7.1).
TIMEOUT_STOP_S = 150


_SPAN = re.compile(r"(\d+(?:\.\d+)?)\s*(us|ms|s|min|h|d)")
_SPAN_S = {"us": 1e-6, "ms": 1e-3, "s": 1.0, "min": 60.0, "h": 3600.0, "d": 86400.0}


def parse_timespan(text: str) -> float | None:
    """Seconds in a systemd time span as `systemctl show` prints it ("2min 30s", "500ms", "infinity"), with or
    without its `Name=` prefix; None when it is not one."""
    value = text.strip().split("=", 1)[-1].strip()
    if value == "infinity":
        return float("inf")
    parts = value.split()
    if not parts:
        return None
    total = 0.0
    for part in parts:
        m = _SPAN.fullmatch(part)
        if m is None:
            return None
        total += float(m.group(1)) * _SPAN_S[m.group(2)]
    return total


def unit_of_cgroup(text: str) -> tuple[str, bool] | None:
    """The systemd service this process runs in, from /proc/self/cgroup's text: (unit, whether it is a user unit);
    None outside a service."""
    for line in text.splitlines():
        path = line.split(":", 2)[-1]
        name = path.rstrip("/").rsplit("/", 1)[-1]
        if name.endswith(".service") and "@" not in name:
            return name, "/user@" in path
    return None


def unit_stop_timeout() -> float | None:
    """This process's systemd unit's TimeoutStopSec in seconds (0.7.1 server review, S2): read from the unit systemd
    has now (`systemctl show`, at most 3 s), so a unit reinstalled and reloaded since the start counts. None when
    it cannot be read (not under systemd, no systemctl, a refusal)."""
    import subprocess
    try:
        found = unit_of_cgroup(Path("/proc/self/cgroup").read_text())
    except OSError:
        return None
    if found is None:
        return None
    unit, user = found
    try:
        p = subprocess.run(["systemctl", *(["--user"] if user else []), "show", "-p", "TimeoutStopUSec", unit],
                           capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_timespan(p.stdout) if p.returncode == 0 else None
EXIT_REFUSED = 2                    # run()'s exit for a refusal, which a restart cannot fix (no owner, port taken, ...)


# `/` and the top-level system folders: never a publish.site_repo to open in a unit's ReadWritePaths (0.7.2 review)
SYSTEM_DIRS = frozenset(("/", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/boot", "/dev", "/proc",
                         # S108: a list of folders to refuse, not a temp file
                         "/sys", "/var", "/opt", "/run", "/srv", "/home", "/root", "/tmp"))  # noqa: S108


class ServiceError(Exception):
    """A refusal, in one line."""


def _kind() -> str:
    return "launchd" if sys.platform == "darwin" else "systemd"


def user_unit_dir() -> Path:
    if _kind() == "launchd":
        return Path.home() / "Library" / "LaunchAgents"
    return Path.home() / ".config" / "systemd" / "user"


def unit_dir(system: bool = False) -> Path:
    """Where units are written: $DOCKITCHEN_UNIT_DIR (tests), else the platform's per-user directory, or
    /etc/systemd/system for `--system`."""
    override = os.environ.get(UNIT_DIR_ENV)
    if override:
        return Path(override)
    return SYSTEM_UNIT_DIR if system else user_unit_dir()


def unit_name(instance: str, kind: str | None = None) -> str:
    return f"{LABEL_PREFIX}{instance}.plist" if (kind or _kind()) == "launchd" else f"dockitchen-{instance}.service"


def env_file(instance: str) -> Path:
    return ENV_DIR / f"{instance}.env"


def _exec_args(venv: Path, config: Path, env: Path | None = None) -> list[str]:
    return [str(venv / "bin" / "dockitchen"), "serve", *(["--env-file", str(env)] if env else []),
            "--config", str(config)]


def _under_home(*paths: Path) -> bool:
    return any(str(p).startswith(("/home/", "/root/", "/run/user/")) or str(p) in ("/home", "/root") for p in paths)


def render_systemd(cfg: config_mod.ServerConfig, venv: Path, config: Path, *, account: str | None = None,
                   home: Path | None = None, env: Path | None = None) -> str:
    """The unit's text. `env` is the secrets file (`--env-file`), else a system unit reads `env_file(instance)`. `account` makes it a system unit run as that user (hardened, secrets from the env file);
    without it, a per-user unit. `home` is the account's home (its passwd entry): it is writable, whole, because the
    workers write ~/.claude, ~/.config, ~/.cache, ~/.local and ~/.claude.json (which Claude Code replaces by rename,
    so a bind of the file alone would not do)."""
    if account and home is None:
        import pwd          # POSIX only; a service is installed on Linux
        home = Path(pwd.getpwnam(account).pw_dir)
    for p in (venv, config, cfg.state_dir, cfg.workspace, *([env] if env else []), *([cfg.publish.site_repo] if cfg.publish.site_repo else [])):
        if re.search(r"\s", str(p)):
            raise ServiceError(f"{p}: a path with a space cannot go in a systemd unit; use another path")
    lines = ["[Unit]", f"Description=DocKitchen server ({cfg.instance})",
             "After=network-online.target", "Wants=network-online.target", "", "[Service]", "Type=simple"]
    if account:
        lines += [f"User={account}", f"EnvironmentFile={env or env_file(cfg.instance)}"]
    elif env:
        lines += [f"EnvironmentFile={env}"]
    lines += [f"ExecStart={shlex.join(_exec_args(venv, config))}",
              "Restart=on-failure", "RestartSec=5",
              # SIGTERM to serve alone: it stops its executor, waits for its running jobs (then stops them), and
              # stops Postgres, itself; what is left after it exits gets SIGKILL. The default (control-group) stopped
              # Postgres first, under a running executor (0.6.2), and killed the jobs mid-write.
              "KillMode=mixed",
              f"TimeoutStopSec={TIMEOUT_STOP_S}",     # 0.7.1: the default 90 s would SIGKILL a stop waiting for jobs
              f"RestartPreventExitStatus={EXIT_REFUSED}"]       # a refusal (no owner yet, port taken) is not retried
    if account:
        protect = "read-only" if _under_home(venv, config, cfg.state_dir, cfg.workspace, home) else "yes"
        writable = list(dict.fromkeys(str(p) for p in (cfg.state_dir, cfg.workspace, home)))
        site = cfg.publish.site_repo.expanduser() if cfg.publish.site_repo else None
        if site is not None and os.path.normpath(site) in SYSTEM_DIRS:
            raise ServiceError(f"publish.site_repo {site} is a system folder: it would be writable by the server "
                               "(ReadWritePaths); clone the website repo into a folder of its own")
        if site is not None and str(site) not in writable:     # 0.7.2: a website publish commits into the clone
            writable.append(str(site) if site.exists() else f"-{site}")     # "-": a missing one does not fail the unit
        lines += ["NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=strict", f"ProtectHome={protect}",
                  f"ReadWritePaths={' '.join(writable)}",
                  f"ReadOnlyPaths=-{home}/.ssh"]       # the deploy key and authorized_keys stay read-only
    lines += ["", "[Install]", f"WantedBy={'multi-user.target' if account else 'default.target'}", ""]
    return "\n".join(lines)


def render_launchd(cfg: config_mod.ServerConfig, venv: Path, config: Path, env: Path | None = None) -> bytes:
    """The plist. launchd reads no env file, so serve reads `env` itself (`--env-file`): no secret goes in the plist."""
    plist = {"Label": f"{LABEL_PREFIX}{cfg.instance}", "ProgramArguments": _exec_args(venv, config, env),
             "RunAtLoad": True,
             "KeepAlive": {"SuccessfulExit": False},            # restart after a crash, not after a clean stop
             "ThrottleInterval": 5,
             "StandardOutPath": str(cfg.state_dir / "serve.log"), "StandardErrorPath": str(cfg.state_dir / "serve.log")}
    return plistlib.dumps(plist)


def _config_of(path: Path) -> Path | None:
    """The `--config` a unit file runs, or None when it does not look like one of ours."""
    try:
        if path.suffix == ".plist":
            args = plistlib.loads(path.read_bytes()).get("ProgramArguments") or []
        else:
            m = re.search(r"^ExecStart=(.+)$", path.read_text(), re.M)
            args = shlex.split(m.group(1)) if m else []
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    return Path(args[args.index("--config") + 1]) if "--config" in args[:-1] else None


def _load(config: Path) -> config_mod.ServerConfig:
    return config_mod.load(argparse.Namespace(config=str(config)), environ={})


def _dirs() -> list[Path]:
    """Every directory that can hold our units: the override alone, else the per-user one and the system one."""
    override = os.environ.get(UNIT_DIR_ENV)
    return [Path(override)] if override else [user_unit_dir(), SYSTEM_UNIT_DIR]


def installed() -> dict[int, tuple[str, Path]]:
    """Every installed `dockitchen-*` unit: its config's port -> (instance, config path). A unit whose config cannot
    be read is skipped (it cannot be holding a port we can know)."""
    out: dict[int, tuple[str, Path]] = {}
    for d in _dirs():
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            if not (f.name.startswith(("dockitchen-", LABEL_PREFIX)) and f.suffix in (".service", ".plist")):
                continue
            config = _config_of(f)
            if config is None:
                continue
            try:
                cfg = _load(config)
            except (OSError, ValueError):
                continue
            out[cfg.port] = (cfg.instance, config)
    return out


def _unit_of(instance: str) -> Path | None:
    for d in _dirs():
        for name in (unit_name(instance, "systemd"), unit_name(instance, "launchd")):
            if (d / name).is_file():
                return d / name
    return None


def _make_owned(path: Path, roots: tuple[Path, ...], uid: int, gid: int, created: list[Path]) -> None:
    """Create `path` and any missing ancestor, top down. A directory made at or under one of `roots` (the account's
    home, the state dir, the workspace) belongs to the account; a missing ancestor above them stays root's. Existing
    directories are never touched."""
    missing = [path, *(a for a in path.parents)]
    for d in reversed([m for m in missing if not m.exists()]):
        mine = any(d == r or r in d.parents for r in roots)
        d.mkdir(mode=0o750 if mine else 0o755)
        if mine:
            os.chown(d, uid, gid)
            created.append(d)


def _owner_uid(path: Path) -> int:
    return path.stat().st_uid


def _site_repo_owner_note(cfg: config_mod.ServerConfig, account: str, uid: int) -> list[str]:
    """0.7.2: the server runs git in publish.site_repo as `account`; a clone that belongs to someone else trips git's
    safe.directory check there ("dubious ownership") at the first publish. Say so, and what to run, at install."""
    site = cfg.publish.site_repo.expanduser() if cfg.publish.site_repo else None
    try:
        owner = _owner_uid(site) if site is not None else uid
    except OSError:
        return []
    if owner == uid:
        return []
    try:
        import pwd
        name = pwd.getpwuid(owner).pw_name
    except (ImportError, KeyError):
        name = f"uid {owner}"
    return [f"# warning: publish.site_repo {site} belongs to {name}, not to {account}, which the server runs as: "
            f"git would refuse it there. Fix: chown -R {account}: {site}"]


def _refuse_home(home: str, account: str) -> None:
    if (not home or not os.path.isabs(home) or os.path.normpath(home) != home or home in ("/", "/nonexistent")
            or Path(home).parent == Path("/")):
        raise ServiceError(f"account {account!r} has home {home or '(none)'!r}, which is not a directory to create "
                           "and write; give it a real home (usermod -d) or use another account")


def install(config: Path, venv: Path | None = None, *, system: bool = False, account: str | None = None,
            kind: str | None = None, env: Path | None = None) -> tuple[Path, list[str]]:
    """Write the instance's unit. Returns (the unit file, the commands to run next). ServiceError on a refusal;
    nothing is written then."""
    kind = kind or _kind()
    entry = None
    if system and kind != "systemd":
        raise ServiceError("--system is for systemd (Linux)")
    if system and not account:
        raise ServiceError("--system needs --user <account>: the account the server runs as")
    if account and not system:
        raise ServiceError("--user <account> goes with --system; a per-user unit runs as you")
    if system and os.geteuid() != 0:
        raise ServiceError("--system writes /etc/systemd/system: run it as root (sudo)")
    if account:
        import pwd
        try:
            entry = pwd.getpwnam(account)
        except KeyError:
            raise ServiceError(f"no account {account!r} on this host") from None
        _refuse_home(entry.pw_dir, account)
    config = Path(config).expanduser().resolve()
    if not config.is_file():
        raise ServiceError(f"{config}: no such configuration file")
    env = Path(env).expanduser().resolve() if env else None
    if env is not None and not env.is_file():
        raise ServiceError(f"{env}: no such file (--env-file)")
    venv = Path(venv).expanduser().resolve() if venv else Path(sys.prefix).resolve()
    if not (venv / "bin" / "dockitchen").exists():
        raise ServiceError(f"{venv / 'bin' / 'dockitchen'} does not exist: pass --venv <the virtualenv dockitchen is in>")
    try:
        cfg = _load(config)
        config_mod.validate(cfg)
    except (OSError, ValueError) as e:
        raise ServiceError(f"{config}: {e}") from e
    for port, (other, other_config) in installed().items():
        if other == cfg.instance and other_config.resolve() != config:
            raise ServiceError(f"instance {cfg.instance!r} is already installed with {other_config}; "
                               "remove that unit first, or give this configuration another `instance`")
        if port == cfg.port and other != cfg.instance:
            raise ServiceError(f"port {cfg.port} is already used by instance {other!r} ({other_config}); "
                               "give this instance another `port`")
    d = unit_dir(system)
    path = d / unit_name(cfg.instance, kind)
    if kind == "launchd":
        body: bytes = render_launchd(cfg, venv, config, env)
    else:
        body = render_systemd(cfg, venv, config, account=account, home=Path(entry.pw_dir) if entry else None,
                              env=env).encode()
    d.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    if system:      # ReadWritePaths fails the unit (226/NAMESPACE) on a missing path: make them, owned by the account
        roots = (Path(entry.pw_dir), cfg.state_dir, cfg.workspace)
        for p in dict.fromkeys(roots):          # the home first, so a state dir inside it never makes it root-owned
            _make_owned(p, roots, entry.pw_uid, entry.pw_gid, created)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(body)
    tmp.replace(path)
    name = unit_name(cfg.instance, kind)
    if kind == "launchd":
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        nxt = [f"launchctl bootstrap gui/$(id -u) {path}"]
    elif system:
        nxt = [f"# created, owned by {account}: {p}" for p in created]
        nxt += _site_repo_owner_note(cfg, account, entry.pw_uid)
        if env is None and not env_file(cfg.instance).exists():
            nxt += [f"install -d -m 0750 -o root -g {account} {ENV_DIR}",
                    f"install -m 0640 -o root -g {account} /dev/null {env_file(cfg.instance)}   "
                    "# then put this instance's secrets in it, one KEY=value per line"]
        nxt += ["systemctl daemon-reload", f"systemctl enable --now {name}"]
    else:
        nxt = ["systemctl --user daemon-reload", f"systemctl --user enable --now {name}"]
    return path, nxt


def add_parser(sub) -> None:
    svc = sub.add_parser("service", help="install a service unit for this instance")
    inst = svc.add_subparsers(dest="service_command", required=True, metavar="install").add_parser(
        "install", help="write the instance's service unit (launchd, systemd --user, or --system)")
    inst.add_argument("--config", metavar="FILE", required=True, help="the instance's YAML configuration")
    inst.add_argument("--env-file", metavar="FILE", dest="unit_env_file",
                      help="the instance's secrets file (default, with --system: /etc/dockitchen/<instance>.env)")
    inst.add_argument("--venv", metavar="DIR", help="the virtualenv dockitchen is installed in (default: this one)")
    inst.add_argument("--system", action="store_true", help="a system unit in /etc/systemd/system (needs root)")
    inst.add_argument("--user", metavar="ACCOUNT", dest="account", help="with --system: the account it runs as")


def main(args) -> int:
    env = Path(args.unit_env_file) if args.unit_env_file else None
    try:
        if env is not None:         # the configuration is checked with the secrets the server will have
            os.environ.update(config_mod.read_env_file(env))
        path, nxt = install(Path(args.config), Path(args.venv) if args.venv else None, system=args.system,
                            account=args.account, env=env)
    except (ServiceError, OSError, ValueError) as e:
        print(f"dockitchen serve: {e}", file=sys.stderr)
        return 2
    print(f"wrote {path}")
    if nxt:
        print("next:")
        for c in nxt:
            print(f"  {c}")
    return 0
