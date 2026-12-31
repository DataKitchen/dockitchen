"""Instance configuration: one YAML file (`serve --config`), `DOCKITCHEN_SERVER_<NAME>` overrides, defaults."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping

import yaml

INSTANCE_RE = r"^[a-z][a-z0-9-]{0,31}$"
ENV_PREFIX = "DOCKITCHEN_SERVER_"
GOOGLE_ID_ENV = "DOCKITCHEN_GOOGLE_CLIENT_ID"
GOOGLE_SECRET_ENV = "DOCKITCHEN_GOOGLE_CLIENT_SECRET"  # noqa: S105 (an env var name)
CODE_APPROVAL = ("ask", "off")      # `code_approval:`; `off` runs workspace code nobody approved (DOCKITCHEN_TRUST=all)
_DOMAIN_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


@dataclass(frozen=True)
class Caps:
    server: int = 4
    subscription: int = 2
    api: int = 4


@dataclass(frozen=True)
class Budgets:
    daily_calls: int = 200
    api_monthly_usd: float = 500.0


@dataclass(frozen=True)
class ModelSetting:
    backend: str | None = None
    default: str | None = None
    roles: Mapping[str, str] = field(default_factory=dict)
    steps: Mapping[str, str] = field(default_factory=dict)
    secret: str | Mapping[str, str] | None = None
    subscription: Mapping[str, str] | None = None


@dataclass(frozen=True)
class CiSetting:
    """`ci:` in the config file. `schedule`: `off` (the default; an admin starts a run) or `daily` (housekeeping starts
    one each UTC day). The pull request's token is never here: it is DOCKITCHEN_CI_GH_TOKEN in the environment."""
    schedule: str = "off"


@dataclass(frozen=True)
class PublishSetting:
    """`publish:` in the config file. `site_repo`: the server's own clone of the website repo; it replaces the
    workspace file's `site_repo` for the server and its workers. `push`: `off` (the default: a website publish writes
    files into the clone and nothing more) or the branch a website publish commits and pushes to, such as `main`
    (sitepush.py). The push credential is never here: it is the service account's git setup. `agents_live`: may an
    agent (MCP, a job no person started) publish live and take a live post down (0.6.5, the default)? false brings back
    0.6.2's gate, drafts only (live_gate.py); the workspace file's `publish: agents_live: false` does too.
    `secrets` (0.7 P0): {`PUBLISH_*` name: the one host a destination may send it to}. `allow_private_hosts`: host
    names, addresses and CIDR networks a destination may reach although they are not public (publishers/net.py)."""
    site_repo: Path | None = None
    push: str = "off"
    agents_live: bool = True
    secrets: Mapping[str, str] = field(default_factory=dict)
    allow_private_hosts: tuple[str, ...] = ()


@dataclass(frozen=True)
class SignIn:
    """`signin:` in the config file. `google_domain`: the Google Workspace domain whose people may sign in with Google
    (the ID token's `hd` claim must equal it); None turns Google sign-in off. `join`: whether people may ask to join.
    The Google client id and secret are never here: they come from the environment (`google_client`)."""
    google_domain: str | None = None
    join: bool = True


@dataclass(frozen=True)
class ServerConfig:
    state_dir: Path
    workspace: Path
    instance: str = "default"
    host: str = "127.0.0.1"
    port: int = 8765
    single_user: bool = False
    public_url: str = ""
    database_url: str | None = None
    tls_cert: Path | None = None
    tls_key: Path | None = None
    trusted_proxy: str | None = None
    trusted_proxies: tuple[str, ...] = ()
    caps: Caps = Caps()
    budgets: Budgets = Budgets()
    pause_retry_s: int = 900
    admins: tuple[str, ...] = ()
    models: ModelSetting = ModelSetting()
    signin: SignIn = SignIn()
    ci: CiSetting = CiSetting()
    publish: PublishSetting = PublishSetting()
    notify: tuple[Mapping[str, Any], ...] = ()
    registration_per_hour: int = 10
    code_approval: str = "ask"
    laptop: bool = False                # `dockitchen start`'s server: one person on this computer (server/laptop.py)
    config_path: Path | None = None     # the config file this was loaded from (None: no file)
    welcome: bool = True        # `welcome: false` hides the Welcome screen for everyone
    plugins: tuple[str, ...] | None = None      # `plugins: allow:` as written; None: no `plugins:` key (plugins_allow)
    pack_urls: tuple[str, ...] = ()     # `packs: allow_urls:` (0.7): pack repos a team server takes from outside an index
    pack_public_index: str | None = None    # `packs: public_index:` (0.7): "off" or the public index's mirror; None: the default

    @property
    def session_cookie(self) -> str:
        return f"dk_{self.instance}_session"

    @property
    def csrf_cookie(self) -> str:
        return f"dk_{self.instance}_csrf"

    @property
    def google_state_cookie(self) -> str:
        return f"dk_{self.instance}_gstate"

    @property
    def totp_cookie(self) -> str:
        """The browser half of a TOTP sign-in ticket (Task 29): the ticket holds its hash."""
        return f"dk_{self.instance}_totp"

    @property
    def password_cookie(self) -> str:
        """The browser half of a forced password change's ticket (Task 30): the ticket holds its hash."""
        return f"dk_{self.instance}_pwchange"

    @property
    def mcp_url(self) -> str:
        return self.public_url.rstrip("/") + "/mcp"


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


SINGLE_USER_HOSTS = ("127.0.0.1", "::1", "localhost")


def _single_user_host(host: str) -> bool:
    """The only hosts a single-user server may listen on (SECURITY.md server-local-only)."""
    return host.strip("[]") in SINGLE_USER_HOSTS


def _behind_proxy(cfg: ServerConfig) -> bool:
    return bool(cfg.trusted_proxy or cfg.trusted_proxies)


def _as_list(v: Any, key: str = "") -> tuple[str, ...]:
    if v is None or v == "":
        return ()
    if isinstance(v, str):
        return tuple(s.strip() for s in v.split(",") if s.strip())
    if not isinstance(v, (list, tuple)):
        raise ValueError(f"{key or 'a list'}: expected a list or a comma-separated text, got {v!r}")
    return tuple(str(s) for s in v)


def _bool(v: Any) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def _path(v: Any, key: str = "") -> Path | None:
    if v is not None and "\x00" in str(v):       # no file system takes it: say which setting, as workspace._path does
        raise ValueError(f"{key or 'a path'}: may not hold a NUL character, got {v!r}")
    try:
        return Path(str(v)).expanduser() if v not in (None, "") else None
    except (RuntimeError, ValueError):        # `~name` for an account that does not exist
        raise ValueError(f"{v!r}: no home folder for {str(v).split('/')[0]!r}") from None


def _code_approval(v: Any) -> str:
    """`code_approval:` as written: `ask` or `off`, any case, quoted or not (the env variable's quotes too). YAML reads
    a bare `off` as the boolean false (as it does `no` and `false`), so false means `off`, for this key only; a bare
    `on`/`yes`/`true` reads as true and is refused by validate(), not taken as `ask`."""
    if v is None:
        return "ask"
    if isinstance(v, bool):
        return "off" if v is False else "true"
    return str(v).strip().strip("'\"").strip().lower()


def trust_env(cfg: ServerConfig, environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """What `code_approval: off` adds to the server's environment and every worker's: DOCKITCHEN_TRUST=all. A
    DOCKITCHEN_TRUST already in the environment is honored as it is, whatever the config says."""
    from dockitchen import trust
    if cfg.code_approval == "off" and not environ.get(trust.ENV):
        return {trust.ENV: "all"}
    return {}


def plugins_allow(cfg: ServerConfig) -> tuple[str, ...] | None:
    """The installed plugins this server runs (plugins/allow.py): its `plugins: allow:` list; with no `plugins:` key,
    none on a server, and every one in laptop mode (one person on their own computer, as `pip` already asked them).
    None means no allowlist."""
    if cfg.plugins is not None:
        return cfg.plugins
    return None if cfg.laptop else ()


def plugins_env(cfg: ServerConfig) -> dict[str, str]:
    """What the server puts in its own environment for itself and its workers: DOCKITCHEN_PLUGINS_ALLOW, or {} when
    there is no allowlist (the caller then takes the variable out, so a value left in the shell cannot loosen it)."""
    from dockitchen.plugins import allow
    value = allow.env_value(plugins_allow(cfg))
    return {} if value is None else {allow.ENV: value}


def _public_index(raw: Any) -> str | None:
    """`packs: {public_index: off | <git URL>}` (0.7): turn the public pack index off, or read a mirror of it. None
    (no key): the default public index."""
    if raw is None or not isinstance(raw, Mapping) or raw.get("public_index") is None:
        return None
    v = raw["public_index"]
    if v is False or (isinstance(v, str) and v.strip().lower() == "off"):
        return "off"
    if not isinstance(v, str) or not v.strip():
        raise ValueError("packs.public_index: off, or the git URL of a mirror of the public index")
    from dockitchen.packs import PackError, fetch
    try:
        fetch.protocol(v.strip())
    except PackError as e:
        raise ValueError(f"packs.public_index: {e}") from None
    return v.strip()


def _packs(raw: Any) -> tuple[str, ...]:
    """`packs: {allow_urls: [...]}` (0.7, decision C): the pack repos a team server may add although no trusted index
    lists them. Each an https:// or SSH git URL with no user name or token in it, checked when the config loads."""
    if raw is None:
        return ()
    if not isinstance(raw, Mapping):
        raise ValueError("packs: must be a mapping, such as packs: {allow_urls: [https://git.example.com/team/pack]}")
    unknown = set(raw) - {"allow_urls", "public_index"}
    if unknown:
        raise ValueError(f"packs: unknown keys {sorted(unknown, key=str)}")
    urls = raw.get("allow_urls") or []
    if isinstance(urls, str) or not isinstance(urls, (list, tuple)):
        raise ValueError("packs.allow_urls must be a list of git URLs")
    from dockitchen.packs.share import repo_problem
    out = []
    for u in urls:
        if not isinstance(u, str) or not u.strip():
            raise ValueError(f"packs.allow_urls: {u!r} is not a git URL")
        u = u.strip()
        low = u.lower()
        why = repo_problem(u)
        if why is None and not (low.startswith(("https://", "ssh://")) or re.match(r"\A[\w.-]+@[\w.-]+:", u)):
            why = f"{u}: a pack repo on a git host (https:// or SSH), not a folder"
        if why:
            raise ValueError(f"packs.allow_urls: {why}")
        out.append(u)
    return tuple(out)


PACKS_STATE = "packs"       # <state dir>/packs/: the instance's pack_fetched spool and the entries it audited


def packs_env(cfg: ServerConfig) -> dict[str, str]:
    """For the server and its workers: DOCKITCHEN_PACKS_ALLOW_URLS (packs/pull.py require_trusted), the config's
    DOCKITCHEN_PUBLIC_INDEX (packs/index.py) and DOCKITCHEN_PACKS_STATE, this instance's own packs folder (the
    `pack_fetched` spool, packs/__init__.py)."""
    from dockitchen import packs
    from dockitchen.packs import index, pull
    out = {pull.ALLOW_URLS_ENV: json.dumps(list(cfg.pack_urls))} if cfg.pack_urls else {}
    if cfg.pack_public_index is not None:
        out[index.PUBLIC_ENV] = cfg.pack_public_index
    out[packs.STATE_ENV] = str(Path(cfg.state_dir) / PACKS_STATE)
    return out


def _models(raw: Any) -> ModelSetting:
    raw = raw or {}
    if not isinstance(raw, Mapping):
        raise ValueError("models: must be a mapping")
    known = {f.name for f in fields(ModelSetting)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"models: unknown keys {sorted(unknown, key=str)}")
    return ModelSetting(
        backend=raw.get("backend"), default=raw.get("default"),
        roles=dict(raw.get("roles") or {}), steps=dict(raw.get("steps") or {}),
        secret=raw.get("secret"), subscription=raw.get("subscription"),
    )


def _signin(raw: Any) -> SignIn:
    raw = raw or {}
    if not isinstance(raw, Mapping):
        raise ValueError("signin: must be a mapping")
    unknown = set(raw) - {f.name for f in fields(SignIn)}
    if unknown:     # a client id or secret put here is refused, never kept (they belong in the environment)
        raise ValueError(f"signin: unknown keys {sorted(unknown, key=str)}")
    domain = str(raw.get("google_domain") or "").strip().lower() or None
    return SignIn(google_domain=domain, join=_bool(raw.get("join", True)))


def _ci(raw: Any) -> CiSetting:
    raw = raw or {}
    if not isinstance(raw, Mapping):
        raise ValueError("ci: must be a mapping")
    unknown = set(raw) - {f.name for f in fields(CiSetting)}
    if unknown:     # a token put here is refused, never kept (it belongs in the environment)
        raise ValueError(f"ci: unknown keys {sorted(unknown, key=str)}")
    schedule = str(raw.get("schedule", "off")).strip().lower()
    if schedule not in ("off", "daily"):
        raise ValueError(f"ci.schedule must be off or daily, not {schedule!r}")
    return CiSetting(schedule=schedule)


def _publish(raw: Any) -> PublishSetting:
    raw = raw or {}
    if not isinstance(raw, Mapping):
        raise ValueError("publish: must be a mapping")
    unknown = set(raw) - {f.name for f in fields(PublishSetting)}
    if unknown:
        raise ValueError(f"publish: unknown keys {sorted(unknown, key=str)}")
    push = raw.get("push", "off")
    if push is False or push is None:
        push = "off"
    if not isinstance(push, str):       # `push: true` (YAML) would otherwise become the branch "True"
        raise ValueError(f"publish.push must be off or a branch name such as main, not {push!r}")
    push = push.strip()
    if push != "off" and not _branch_ok(push):
        raise ValueError(f"publish.push must be off or a branch name such as main, not {push!r}")
    live = raw.get("agents_live", True)
    if not isinstance(live, bool):      # a typo must not turn the gate off or on by accident
        raise ValueError(f"publish.agents_live must be true or false, not {live!r}")
    return PublishSetting(site_repo=_path(raw.get("site_repo"), "publish.site_repo"), push=push, agents_live=live,
                          secrets=_publish_secrets(raw.get("secrets")),
                          allow_private_hosts=_allow_private(raw.get("allow_private_hosts")))


_SECRET_NAME_RE = re.compile(r"PUBLISH_[A-Z0-9_]+")
_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


def _host_name(v: Any) -> str | None:
    """`v` as a bare host (a name or an address, lowercased), or None when it is not one (a URL, a port, a path)."""
    if not isinstance(v, str):
        return None
    host = v.strip().lower().rstrip(".")
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return host if _HOST_RE.fullmatch(host) else None


def _publish_secrets(raw: Any) -> dict[str, str]:
    """`publish.secrets`: {PUBLISH_* name: host}, checked when the config loads."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("publish.secrets must map a PUBLISH_* variable to the one host it may be sent to, such as "
                         "PUBLISH_GHOST_KEY: ghost.example.com")
    out = {}
    for name, host in raw.items():
        if not isinstance(name, str) or not _SECRET_NAME_RE.fullmatch(name):
            raise ValueError(f"publish.secrets: {name!r} is not a variable that starts with PUBLISH_ (capitals, digits "
                             f"and _)")
        h = _host_name(host)
        if h is None:
            raise ValueError(f"publish.secrets.{name} must be a host such as ghost.example.com (no https://, port or "
                             f"path), not {host!r}")
        out[name] = h
    return out


def _allow_private(raw: Any) -> tuple[str, ...]:
    """`publish.allow_private_hosts`: host names, addresses or CIDR networks; never a cloud metadata address."""
    from dockitchen.publishers.net import METADATA
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ValueError("publish.allow_private_hosts must be a list of host names, addresses or networks, such as "
                         "[wiki.internal, 10.20.0.0/16]")
    out = []
    for entry in raw:
        text = str(entry).strip().lower() if isinstance(entry, str) else None
        net = None
        if text and "/" in text and "://" not in text:
            try:
                net = ipaddress.ip_network(text, strict=False)
            except ValueError:
                net = None
            if net is None:
                raise ValueError(f"publish.allow_private_hosts: {entry!r} is not a network such as 10.20.0.0/16")
            if any(ip in net for ip in METADATA):
                raise ValueError(f"publish.allow_private_hosts: {entry!r} holds a cloud metadata address, which a "
                                 f"server never publishes to: list a narrower network")
            out.append(str(net))
            continue
        h = _host_name(entry)
        if h is None:
            raise ValueError(f"publish.allow_private_hosts: {entry!r} must be a host name, an address or a network "
                             f"(no https://, port or path)")
        if h in {str(ip) for ip in METADATA}:
            raise ValueError(f"publish.allow_private_hosts: {h} is a cloud metadata address, which a server never "
                             f"publishes to")
        out.append(h)
    return tuple(out)


def _notify(raw: Any, src: str, allow_entries: tuple[str, ...] | None = None) -> tuple[Mapping[str, Any], ...]:
    """`notify:` checked when the config loads, so a bad rule stops the start instead of an alert never being sent.
    A rule's kind must be a bundled notifier or an installed plugin this config's allowlist (`allow_entries`, as
    plugins_allow gives it) lets run, judged by name from package metadata: nothing is imported while the config
    loads, before the allowlist is in force (0.7). The entries are kept as written; whoever sends reads them with
    `notify.rules_from`."""
    from dockitchen import notify
    from dockitchen.workspace import WorkspaceError
    try:
        notify.rules_from(raw, src=src, known=notify.kinds(allow_entries, use_env=False))
    except WorkspaceError as e:
        raise ValueError(str(e)) from None
    return tuple(dict(n) for n in (raw or ()))


def read_env_file(path: Path) -> dict[str, str]:
    """`serve --env-file`: one KEY=value per line, blank lines and `#` lines skipped, one pair of quotes around a value
    taken off, as systemd's EnvironmentFile= reads the same file. ValueError names a bad line by number, never its text."""
    path = Path(path).expanduser()
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        raise ValueError(f"{path}: not a text file") from None
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line[0] in "#;":
            continue
        key, eq, value = line.partition("=")
        value = value.strip()
        if not eq or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key.strip()) or "\x00" in value:
            raise ValueError(f"{path}, line {n}: expected KEY=value")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key.strip()] = value
    return out


def google_client(environ: Mapping[str, str] = os.environ) -> tuple[str, str] | None:
    """(client id, client secret) from DOCKITCHEN_GOOGLE_CLIENT_ID and DOCKITCHEN_GOOGLE_CLIENT_SECRET, or None when
    either is unset or empty. Never read from the config file."""
    cid, secret = environ.get(GOOGLE_ID_ENV, "").strip(), environ.get(GOOGLE_SECRET_ENV, "").strip()
    return (cid, secret) if cid and secret else None


def load(args: argparse.Namespace, environ: Mapping[str, str] = os.environ) -> ServerConfig:
    path = getattr(args, "config", None)
    data: dict[str, Any] = {}
    if path:
        try:
            loaded = yaml.safe_load(Path(path).expanduser().read_text()) or {}
        except yaml.YAMLError as e:     # the start reports a ValueError in one line, not a traceback
            raise ValueError(f"{path}: not valid YAML: {' '.join(str(e).split())}") from None
        if not isinstance(loaded, dict):
            raise ValueError(f"{path}: expected a mapping at the top level")
        data = loaded
    if "bind" in data:  # `bind` is the operator-facing name for `host`
        bind = data.pop("bind")
        if "host" in data and str(data["host"]) != str(bind):
            raise ValueError(f"both host ({data['host']!r}) and bind ({bind!r}) are set and differ; set one")
        data["host"] = bind
    for key in ("instance", "state_dir", "workspace", "host", "port", "single_user", "public_url",
                "database_url", "tls_cert", "tls_key", "trusted_proxy", "trusted_proxies", "pause_retry_s",
                "admins", "registration_per_hour", "code_approval", "laptop"):
        if key == "host" and {ENV_PREFIX + "BIND", ENV_PREFIX + "HOST"} <= set(environ) \
                and environ[ENV_PREFIX + "BIND"] != environ[ENV_PREFIX + "HOST"]:
            raise ValueError("DOCKITCHEN_SERVER_HOST and DOCKITCHEN_SERVER_BIND are both set and differ")
        for name in ((ENV_PREFIX + "BIND", ENV_PREFIX + "HOST") if key == "host" else (ENV_PREFIX + key.upper(),)):
            if name in environ:
                data[key] = environ[name]
                break
    try:
        port = int(data.get("port", 8765))
        pause = int(data.get("pause_retry_s", 900))
        reg = int(data.get("registration_per_hour", 10))
        caps_raw, bud_raw = data.get("caps") or {}, data.get("budgets") or {}
        caps = Caps(**{k: int(v) for k, v in caps_raw.items()})
        budgets = Budgets(**{k: (float(v) if k == "api_monthly_usd" else int(v)) for k, v in bud_raw.items()})
    except (TypeError, ValueError, AttributeError) as e:     # AttributeError: caps or budgets not a mapping
        raise ValueError(f"invalid configuration value: {e}") from e
    instance = str(data.get("instance", "default"))
    state_dir = _path(data.get("state_dir"), "state_dir") or Path.home() / ".dockitchen" / instance
    workspace = _path(data.get("workspace"), "workspace") or state_dir / "workspace"
    host = str(data.get("host", "127.0.0.1"))
    single_user = _bool(data.get("single_user", False))
    public_url = str(data.get("public_url") or "")
    proxies = _as_list(data.get("trusted_proxies"), "trusted_proxies")
    proxy = data.get("trusted_proxy") or None
    if not public_url and single_user and is_loopback(host) and not proxy and not proxies:
        public_url = f"http://127.0.0.1:{port}"
    from dockitchen.plugins import allow
    plugins = allow.from_config(data.get("plugins")) if "plugins" in data else None
    laptop = _bool(data.get("laptop", False))
    allow_entries = plugins if plugins is not None else (None if laptop else ())     # plugins_allow, before the cfg
    notify = _notify(data.get("notify"), str(path or "the server config"), allow_entries)
    return ServerConfig(
        instance=instance, state_dir=state_dir, workspace=workspace, host=host, port=port,
        single_user=single_user, public_url=public_url, database_url=data.get("database_url") or None,
        tls_cert=_path(data.get("tls_cert"), "tls_cert"), tls_key=_path(data.get("tls_key"), "tls_key"),
        trusted_proxy=str(proxy) if proxy else None, trusted_proxies=proxies,
        caps=caps, budgets=budgets, pause_retry_s=pause, admins=_as_list(data.get("admins"), "admins"),
        models=_models(data.get("models")), signin=_signin(data.get("signin")),
        ci=_ci(data.get("ci")), publish=_publish(data.get("publish")),
        notify=notify, registration_per_hour=reg, code_approval=_code_approval(data.get("code_approval")),
        laptop=laptop,
        config_path=Path(path).expanduser().resolve() if path else None,
        welcome=_bool(data.get("welcome", True)),
        plugins=plugins,
        pack_urls=_packs(data.get("packs")), pack_public_index=_public_index(data.get("packs")),
    )


def validate(cfg: ServerConfig) -> None:
    if not re.match(INSTANCE_RE, cfg.instance):
        raise ValueError(f"instance {cfg.instance!r} must match {INSTANCE_RE}")
    if cfg.code_approval not in CODE_APPROVAL:
        raise ValueError(f"code_approval {cfg.code_approval!r} must be one of: {', '.join(CODE_APPROVAL)}")
    if not 1 <= cfg.port <= 65535:
        raise ValueError(f"port {cfg.port} must be in 1..65535")
    if cfg.laptop:
        validate_laptop(cfg)
    state, ws = cfg.state_dir.expanduser().resolve(), cfg.workspace.expanduser().resolve()
    if state == ws or ws in state.parents:
        raise ValueError(f"state dir {state} must not be inside the workspace {ws}")
    for p in cfg.trusted_proxies:
        try:
            ipaddress.ip_address(p)
        except ValueError:
            raise ValueError(f"trusted_proxies entry {p!r} is not an IP address") from None
    if cfg.single_user and not _single_user_host(cfg.host):
        raise ValueError(f"host {cfg.host}: single-user mode listens on 127.0.0.1, ::1 or localhost only; for "
                         "network access run the server in team mode (without --single-user or single_user: true)")
    loop = is_loopback(cfg.host)
    proxy = _behind_proxy(cfg)
    if not loop and not (cfg.tls_cert and cfg.tls_key) and not proxy:
        raise ValueError(f"host {cfg.host} is not loopback: set tls_cert and tls_key, or trusted_proxies")
    local_single = cfg.single_user and loop and not proxy
    if not cfg.public_url and not local_single:
        raise ValueError("public_url is required (outside single-user loopback mode)")
    if cfg.public_url and (not loop or proxy) and not cfg.public_url.startswith("https://"):
        raise ValueError("public_url must be https:// when the host is not loopback or a trusted proxy is set")
    validate_signin(cfg)
    validate_publish(cfg)
    from dockitchen.server import settings_models
    settings_models.check_secret_name(cfg.models.secret)
    validate_backend(cfg)
    validate_prices(cfg)


LAPTOP = "laptop mode runs on this computer only: "


def validate_laptop(cfg: ServerConfig) -> None:
    """`laptop: true` is one person on this computer: single user, a loopback host, no proxy, no TLS, no Google."""
    if not cfg.single_user:
        raise ValueError(LAPTOP + "set single_user: true")
    if not _single_user_host(cfg.host):
        raise ValueError(LAPTOP + f"host must be 127.0.0.1, ::1 or localhost, not {cfg.host}")
    if _behind_proxy(cfg):
        raise ValueError(LAPTOP + "remove trusted_proxies (and trusted_proxy)")
    if cfg.tls_cert or cfg.tls_key:
        raise ValueError(LAPTOP + "remove tls_cert and tls_key")
    if cfg.signin.google_domain:
        raise ValueError(LAPTOP + "remove signin.google_domain")
    from dockitchen import start_cmd
    problem = start_cmd.git_problem()       # the same plain message `dockitchen start` gives, never a traceback later
    if problem:
        raise ValueError(problem)


def _branch_ok(name: str) -> bool:
    """A plain branch name git accepts (`git check-ref-format --branch`): not HEAD, `a..b`, `x.lock` and the like."""
    import subprocess
    from dockitchen import portable, sitepush
    if not sitepush.BRANCH_RE.fullmatch(name) or name == "HEAD" or name.startswith("-"):
        return False
    p = subprocess.run([portable.exe("git"), "check-ref-format", "--branch", name], capture_output=True, text=True)
    return p.returncode == 0 and p.stdout.strip() == name


def _owner_uid(path: Path) -> int:
    return path.stat().st_uid


def _account(uid: int, bare: bool = False) -> str:
    """The account name of `uid`; `uid N` (bare: N) when it has none."""
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError):
        return str(uid) if bare else f"uid {uid}"


def validate_publish(cfg: ServerConfig) -> None:
    """`publish.push` needs `publish.site_repo`, and that folder must be the top of a git clone (not a folder inside
    another repo, such as the workspace)."""
    pub = cfg.publish
    if pub.push == "off":
        return
    if pub.site_repo is None:
        raise ValueError(f"publish.push is {pub.push}: set publish.site_repo to the server's clone of the website repo")
    import subprocess
    from dockitchen import portable
    repo = pub.site_repo.expanduser()
    if not repo.is_dir():
        raise ValueError(f"publish.site_repo {repo} is not a git clone: there is no such folder; clone the website "
                         "repo there first")
    # 0.7.2: `sudo dockitchen serve service install` reads a clone that belongs to the service account, and git's
    # safe.directory check ("dubious ownership") then refuses even this read-only question. Root trusts the configured
    # folder for this one command only (a -c setting changes nothing on disk). Anyone else (serve, `serve check` as
    # the service account) is the account whose git publishes: a clone it does not own is refused here, not at the
    # first publish (0.7.2 server/CLI review).
    trust: list[str] = []
    euid = os.geteuid() if hasattr(os, "geteuid") else None     # Windows has no owners to check
    if euid == 0:
        trust = [a for d in dict.fromkeys((str(repo), str(repo.resolve()))) for a in ("-c", f"safe.directory={d}")]
    elif euid is not None:
        try:
            owner = _owner_uid(repo)
        except OSError:
            owner = euid
        if owner != euid:
            raise ValueError(f"publish.site_repo {repo} belongs to {_account(owner)}, not to {_account(euid)}, which "
                             f"runs the server: git would refuse it (\"dubious ownership\") at the first publish. "
                             f"Fix: chown -R {_account(euid, bare=True)}: {repo}")
    p = subprocess.run([portable.exe("git"), *trust, "-C", str(repo), "rev-parse", "--show-toplevel"],
                       capture_output=True, text=True)
    if p.returncode != 0 or not p.stdout.strip():
        said = " ".join(p.stderr.split())[:300] or f"exit {p.returncode}"
        raise ValueError(f"publish.site_repo {repo} is not a git clone (git says: {said}). Clone the website repo "
                         f"there, or check it as the account that owns it: "
                         f"sudo -u <that account> -H git -C {repo} rev-parse --show-toplevel")
    if Path(p.stdout.strip()).resolve() != repo.resolve():
        raise ValueError(f"publish.site_repo {repo} is a folder inside the git repo at {p.stdout.strip()}, not a clone "
                         f"of its own: clone the website repo there")


def publish_env(cfg: ServerConfig) -> dict[str, str]:
    """The variables the server sets for itself and its workers from `publish:` (sitepush.py, workspace.settings)."""
    from dockitchen import live_gate, sitepush
    from dockitchen.publishers import net
    pub = cfg.publish
    out = {sitepush.ENV_PUSH: pub.push, live_gate.ENV_LIVE: "1" if pub.agents_live else "0"}
    if pub.secrets:         # publishers/net.py
        out[net.ENV_SECRET_HOSTS] = json.dumps(dict(pub.secrets), sort_keys=True)
    if pub.allow_private_hosts:
        out[net.ENV_ALLOW_PRIVATE] = json.dumps(list(pub.allow_private_hosts))
    if pub.site_repo is not None:
        out[sitepush.ENV_REPO] = str(pub.site_repo.expanduser())
    return out


def apply_publish_env(cfg: ServerConfig, environ=os.environ) -> None:
    """Set `publish_env(cfg)` in the server's own environment (its workers inherit it), after clearing the outbound
    rules' variables: a $DOCKITCHEN_PUBLISH_ALLOW_PRIVATE or $DOCKITCHEN_PUBLISH_SECRET_HOSTS left in the environment
    that started the server never widens what its config's publish: section allows."""
    from dockitchen.publishers import net
    for k in (net.ENV_ALLOW_PRIVATE, net.ENV_SECRET_HOSTS):
        environ.pop(k, None)
    environ.update(publish_env(cfg))


def validate_signin(cfg: ServerConfig, environ: Mapping[str, str] = os.environ) -> None:
    domain = cfg.signin.google_domain
    if domain is None:
        return
    if cfg.single_user:
        raise ValueError("single-user mode has no Google sign-in: remove signin.google_domain, or run in team mode")
    if not _DOMAIN_RE.fullmatch(domain):
        raise ValueError("signin.google_domain must be a domain name, like example.com")
    if google_client(environ) is None:
        raise ValueError(f"Google sign-in (signin.google_domain) needs {GOOGLE_ID_ENV} and {GOOGLE_SECRET_ENV} set "
                         "in the environment")


def _named(models: ModelSetting) -> list[str]:
    return [m for m in (models.default, *models.roles.values(), *models.steps.values()) if m]


def resolved_backend(cfg: ServerConfig) -> str:
    """The one backend every job of this server runs on, from the server's configuration alone: `models.backend`, the
    provider prefix of the models it names, else claude-cli. Never $WRITER_BACKEND or the user config's `backend:` (the
    worker is handed this explicitly). ValueError when `models.backend` and the prefixes name different backends."""
    from dockitchen import backends
    models = cfg.models
    found: dict[str, str] = {}
    if models.backend:
        found[backends._canon(models.backend)] = "models.backend"
    for v in _named(models):
        provider, _ = backends.parse_model(v)
        if provider:
            found.setdefault(backends._canon(provider), v)
    if len(found) > 1:
        raise ValueError("the models configuration names more than one backend "
                         f"({', '.join(f'{b} from {src}' for b, src in found.items())}): a server runs every job on "
                         "one backend, so make `models.backend` and the model prefixes agree")
    return next(iter(found), backends.DEFAULT_BACKEND)


SUBSCRIPTION_BACKENDS = ("claude-cli", "codex-cli")     # bill no dollars
API_BACKENDS = ("anthropic", "litellm")                 # bill dollars: priced from backends/prices.py
SERVER_BACKENDS = SUBSCRIPTION_BACKENDS + API_BACKENDS


def _fake_enabled() -> bool:
    """The test-only `fake` backend, only where its own mechanism already builds one: $WRITER_FAKE_RESPONSES, or the
    in-process contract mode (backends._fake)."""
    from dockitchen import backends
    return bool(os.environ.get("WRITER_FAKE_RESPONSES")) or backends._contract_mode


def validate_backend(cfg: ServerConfig) -> None:
    """A server runs only the backends whose spend it can count: claude-cli, codex-cli, anthropic, litellm. A plugin
    backend could bill anything, so it is refused by name."""
    name = resolved_backend(cfg)
    if name in SERVER_BACKENDS or (name == "fake" and _fake_enabled()):
        return
    raise ValueError(f"backend {name!r} is not allowed on a server: use one of {', '.join(SERVER_BACKENDS)} "
                     "(a server counts only their calls against its budgets)")


def _unpriced(cfg: ServerConfig) -> list[str]:
    """The models a job can use that backends/prices.py has no price for, when the resolved backend bills dollars
    (anthropic, litellm): named ones and the roles left unnamed (the default, else the engine's built-in). Subscription
    backends (claude-cli, codex-cli) bill no dollars and are never listed."""
    from dockitchen import backends
    from dockitchen.backends import prices
    if resolved_backend(cfg) not in API_BACKENDS:
        return []
    models = cfg.models
    used = _named(models) + [models.roles.get(r) or models.default or backends.builtin_model(r) for r in backends.ROLES]
    out: list[str] = []
    for v in used:
        model = backends.parse_model(v)[1]
        if prices.price(model) is None and model not in out:
            out.append(model)
    return out


def validate_prices(cfg: ServerConfig) -> None:
    missing = _unpriced(cfg)
    if missing:
        raise ValueError(f"the {resolved_backend(cfg)} backend names {', '.join(missing)}, which has no price in "
                         "src/dockitchen/backends/prices.py: add a price line for it, or its spend would escape the "
                         "monthly API budget")
