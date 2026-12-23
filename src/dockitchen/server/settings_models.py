"""The model setting of a server (Task 23): one backend and one set of models for every job, chosen by the operator's
config file (`models:`) and, for the two roles the Settings page shows, by an admin at runtime. Never by a user.

    models:
      backend: <name>                   # claude-cli, codex-cli, anthropic or litellm (config.validate_backend)
      default: <model>
      roles: {<role>: <model>}
      steps: {<step>: <model>}
      secret: <env var name>            # the NAME of a server variable; its value is passed under the backend's fixed
                                        # credential name by env.backend_env, and is never stored or written here
      subscription: {owner: <who>, plan: <plan>, made: <YYYY-MM-DD>[, expires: <YYYY-MM-DD>]}

What an admin sets on the page is kept in `<state dir>/models.json` (`{"roles": {role: model}}`), over the file's
`roles`. Every change goes through the same checks the file gets at startup (B2): the models must be allowed
(`config.validate_backend`) and priced where the backend bills dollars (`config.validate_prices`), and it must not
move the server to another backend: the executor, the budgets and the web app's jobs were built for the backend the
file names, so changing that is a config edit and a restart.

`worker_config(cfg)` writes the file a job worker's `DOCKITCHEN_USER_CONFIG` points at (C8): the server's models and
backend in the user config's own format. With `DOCKITCHEN_SERVER=1` a worker reads no other user config, so a person's
own `~/.config/dockitchen/config.yaml` cannot change what a job runs on.

`check_model_credential` (housekeeping: at start and daily, D1a) makes one tiny model call with the server's own
credential, and tells the same `notify:` rules (event `subscription_expiring`) when the provider refuses it, so an
admin hears before a writer's first draft fails.

`warn_expiring_subscription` (housekeeping, daily) tells the `notify:` rules when the subscription token is within
30 days of its end. A `claude setup-token` token lasts a year, so `expires` defaults to `made` + 365 days.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path

from dockitchen.server import config as config_mod
from dockitchen.server.config import ModelSetting, ServerConfig

LOG = logging.getLogger("dockitchen.server.models")

OVERLAY = "models.json"
WORKER_CONFIG = "worker-config.yaml"
SECRET_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
SECRET_TOKEN_PREFIXES = ("sk-", "sk_", "xox", "ghp_", "gho_", "github_pat_", "dkp_", "eyj")
SUBSCRIPTION_DAYS = 365
WARN_DAYS = 30


def check_secret_name(secret) -> None:
    """ValueError unless `models.secret` (a name, or a mapping of credential name to name) holds variable names: a
    value pasted here would sit in the config file and in every backup of it. Never echoes what it refused."""
    if secret is None:
        return
    if isinstance(secret, str):
        names = [secret]
    elif isinstance(secret, Mapping):
        names = [*secret.keys(), *secret.values()]
    else:
        raise ValueError("models.secret must be the name of an environment variable (or a mapping of names)")
    for name in names:
        if not isinstance(name, str) or not SECRET_NAME.match(name) or name.lower().startswith(SECRET_TOKEN_PREFIXES):
            raise ValueError("models.secret must be the NAME of an environment variable, not the secret itself")


# ---- the effective setting

def _overlay_path(cfg: ServerConfig) -> Path:
    return Path(cfg.state_dir) / OVERLAY


def load_overlay(cfg: ServerConfig) -> dict:
    try:
        data = json.loads(_overlay_path(cfg).read_text())
    except (OSError, ValueError):
        return {}
    roles = data.get("roles") if isinstance(data, dict) else None
    return {"roles": {str(k): str(v) for k, v in roles.items()}} if isinstance(roles, dict) else {}


_warned: set[str] = set()


def effective(cfg: ServerConfig) -> ModelSetting:
    """The file's `models:` with the admin's roles over its own. An overlay that no longer passes `validate` (the
    operator moved `models.backend`, or the file was edited by hand) is ignored whole, with a warning once: a model of
    another backend never reaches a worker, nor the credentials that go with it."""
    base = cfg.models
    overlay = load_overlay(cfg).get("roles", {})
    if not overlay:
        return base
    merged = dataclasses.replace(base, roles={**base.roles, **overlay})
    try:
        validate(cfg, merged)
    except ValueError as e:
        message = f"{_overlay_path(cfg)} is ignored: {e}"
        if message not in _warned:
            _warned.add(message)
            LOG.warning("%s", message)
        return base
    return merged


def check_overlay(cfg: ServerConfig) -> ModelSetting:
    """At `serve` start: the effective setting, logging (once) a warning when the admin's saved models are ignored."""
    return effective(cfg)


def model_for(setting: ModelSetting, role: str) -> str:
    """The model `role` gets under `setting`: its own, else the default, else the engine's built-in."""
    from dockitchen import backends
    return setting.roles.get(role) or setting.default or backends.builtin_model(role)


def validate(cfg: ServerConfig, setting: ModelSetting) -> None:
    """ValueError unless `setting` is one this server may run: allowed backend, priced models, and the same backend as
    the config file's. `cfg` is the server's own (file) configuration."""
    check_secret_name(setting.secret)
    wanted = dataclasses.replace(cfg, models=setting)
    config_mod.validate_backend(wanted)
    config_mod.validate_prices(wanted)
    now, was = config_mod.resolved_backend(wanted), config_mod.resolved_backend(cfg)
    if now != was:
        raise ValueError(f"this would move the server from {was} to {now}: change `models.backend` in the config "
                         "file and restart to do that")


def set_roles(cfg: ServerConfig, roles: Mapping[str, str]) -> ModelSetting:
    """Set `roles` (role -> model) as the admin's choice; the new effective setting. ValueError (nothing written) when
    a role is unknown or the result fails `validate`."""
    from dockitchen import backends
    unknown = sorted(set(roles) - set(backends.ROLES))
    if unknown:
        raise ValueError(f"unknown role {unknown[0]!r}; one of {', '.join(backends.ROLES)}")
    merged = {**load_overlay(cfg).get("roles", {}), **{k: str(v) for k, v in roles.items()}}
    setting = dataclasses.replace(cfg.models, roles={**cfg.models.roles, **merged})
    validate(cfg, setting)
    _write_atomic(_overlay_path(cfg), json.dumps({"roles": merged}, indent=1) + "\n")
    return setting


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---- the worker's user config

def worker_config(cfg: ServerConfig) -> Path:
    """Write (and return) the user config a job worker reads: `backend:` and, for each role, the model the server's
    setting gives it. No secret and no workspace list ever goes in it. Written atomically, so a worker never reads half."""
    import yaml

    from dockitchen import backends
    setting = effective(cfg)
    models = {role: setting.roles.get(role) or setting.default for role in backends.ROLES}
    data = {"backend": config_mod.resolved_backend(dataclasses.replace(cfg, models=setting)),
            "models": {r: m for r, m in models.items() if m}}
    path = Path(cfg.state_dir) / WORKER_CONFIG
    _write_atomic(path, yaml.safe_dump(data, sort_keys=True))
    return path


# ---- the subscription's end

def _date(value) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def subscription_expiry(cfg: ServerConfig) -> dt.date | None:
    """When the subscription token ends: `subscription.expires`, else `made` + a year; None when neither is given."""
    sub = cfg.models.subscription or {}
    expires = _date(sub.get("expires"))
    if expires is not None:
        return expires
    made = _date(sub.get("made"))
    return made + dt.timedelta(days=SUBSCRIPTION_DAYS) if made is not None else None


def expiry_text(cfg: ServerConfig, now: dt.datetime) -> str | None:
    """The alert's text when the subscription ends within `WARN_DAYS` (or has), else None."""
    end = subscription_expiry(cfg)
    if end is None:
        return None
    left = (end - now.astimezone(dt.UTC).date()).days
    if left > WARN_DAYS:
        return None
    sub = cfg.models.subscription or {}
    who = " (" + ", ".join(str(sub[k]) for k in ("owner", "plan") if sub.get(k)) + ")" if (
        sub.get("owner") or sub.get("plan")) else ""
    when = (f"ends {end.isoformat()}, in {left} days" if left > 0
            else "ends today" if left == 0 else f"ended {end.isoformat()}")
    return (f"DocKitchen {cfg.instance}: the model subscription{who} {when}. Renew it and update the token before "
            "model jobs start failing.")


def warn_expiring_subscription(session, now: dt.datetime, cfg: ServerConfig) -> None:      # noqa: ARG001
    """Housekeeping (daily): send the expiry alert to the config's `notify:` rules. The send never raises."""
    from dockitchen import notify
    text = expiry_text(cfg, now)
    if text is None:
        return
    try:
        rules = notify.rules_from(list(cfg.notify))
    except Exception as e:      # noqa: BLE001 - a bad rule must not stop the other housekeeping jobs
        LOG.warning("the subscription alert was not sent: %s", e)
        return
    for failure in notify.send_to(rules, "subscription_expiring", {"event": "subscription_expiring", "text": text}):
        LOG.warning("%s", failure)


def credential_problem(cfg: ServerConfig, *, run=None, opener=None) -> str | None:
    """Does the server's model credential work? One tiny call: `claude -p` for claude-cli, the provider's key check for
    anthropic. The refusal in words (never the credential), None when it works or the backend has no check here. A
    provider that cannot be reached is not a refusal: None (the next day tries again)."""
    from dockitchen import providers
    from dockitchen.backends import env as _env
    backend = cfg.models.backend
    env = _env.backend_env(backend or "", secret=cfg.models.secret)
    try:
        if backend == "claude-cli":
            providers.check_claude_code(env=env, **({"run": run} if run else {}))
        elif backend == "anthropic":
            key = env.get("ANTHROPIC_API_KEY") or ""
            if not key:
                return "no Anthropic API key is set on the server"
            providers.check_key("anthropic", key, **({"opener": opener} if opener else {}))
        else:
            return None
    except providers.KeyUnreachable:
        return None
    except (providers.ClaudeCodeSignedOut, providers.KeyRefused) as e:
        return str(e) or "the provider refused the credential"
    except ValueError as e:
        from dockitchen.server.busy import KEY_REFUSED, plain_reason
        return str(e) if plain_reason(str(e)) == KEY_REFUSED else None     # a timeout or a hiccup is not a refusal
    return None


def check_model_credential(session, now: dt.datetime, cfg: ServerConfig) -> None:      # noqa: ARG001
    """Housekeeping (at start, then daily): alert the config's `notify:` rules when the model credential is refused.
    The send never raises."""
    from dockitchen import notify
    from dockitchen.server.busy import KEY_REFUSED
    problem = credential_problem(cfg)
    if problem is None:
        return
    from dockitchen.providers import _KEYLIKE
    said = _KEYLIKE.sub("***", notify._one_line(notify.scrub_error(problem), 200))      # never a key, even a refused one
    text = (f"DocKitchen {cfg.instance}: {KEY_REFUSED}. Model jobs (Write it, Rebuild, reviews) fail until it is "
            f"renewed. The check said: {said}")
    LOG.warning("%s", text)
    try:
        rules = notify.rules_from(list(cfg.notify))
    except Exception as e:      # noqa: BLE001 - a bad rule must not stop the other housekeeping jobs
        LOG.warning("the model credential alert was not sent: %s", e)
        return
    for failure in notify.send_to(rules, "subscription_expiring", {"event": "subscription_expiring", "text": text}):
        LOG.warning("%s", failure)
