"""The first-run model screen and Settings' key change (0.5.3 Task 8). Laptop mode only (`laptop: true`): any other server
does not mount these routes (`laptop=True`), so it answers them as in 0.5.2.

    GET  /api/setup             {needed, providers: [{id, label, kind: key|claude-code, key_page, help_page, how}]}:
                                `needed` until a model is chosen; Claude Code is listed only when it is installed
    POST /api/setup/key         {provider, key?} -> {ok, provider, backend}: check the key with the provider, save it in
                                `<state dir>/secrets.env` and apply the choice without a restart (laptop.apply_choice).
                                409 once a model is set (Settings changes it)
    POST /api/settings/key      the same, for an admin, when a model is already set

Both POSTs also need the request to come from this computer's own page: a loopback `Host` with this server's port,
an `Origin` that is this server's own, and `Sec-Fetch-Site: same-origin` when the browser sends it. The key is never
in a response, a log line or an audit row: errors are the providers' plain-words messages, which never quote it.
"""
from __future__ import annotations

from dockitchen.app import events
from dockitchen.app.routes import ApiError, Request, route

ALREADY_SET = "A model is already set. Change it in Settings."
NOT_LOCAL = "This can only be done from DocKitchen on this computer."


def current_provider(cfg) -> dict | None:
    """{id, label} of the provider this laptop's model setting belongs to (Settings' "AI model" card); None when no
    model is chosen yet. A backend no provider has (a hand-written config) is shown by its own name."""
    from dockitchen import providers
    models = getattr(cfg, "models", None)
    backend = getattr(models, "backend", None)
    if not backend:
        return None
    writer = str((getattr(models, "roles", None) or {}).get("writer") or "")
    family = writer.split("/", 1)[0] if "/" in writer else ""
    hits = [p for p in providers.PROVIDERS.values() if p.backend == backend]
    if len(hits) > 1:           # litellm carries several providers: the writer model's `<provider>/` names it
        hits = [p for p in hits if p.models["writer"].split("/", 1)[0] == family]
    return {"id": hits[0].id, "label": hits[0].label} if hits else {"id": None, "label": backend}


def _cfg(req: Request):
    return getattr(req.server, "cfg", None)


def _laptop_only(req: Request):
    cfg = _cfg(req)
    if not getattr(cfg, "laptop", False):
        raise ApiError(404, f"nothing at {req.path}")
    return cfg


def _local_page(req: Request, cfg) -> None:
    """403 unless the request comes from this server's own page on this computer."""
    from dockitchen.server import gate
    headers = req.headers or {}
    host = (headers.get("host") or "").strip().lower()
    port = cfg.port
    if host not in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
        raise ApiError(403, NOT_LOCAL)
    if (headers.get("origin") or "") not in gate.allowed_origins(cfg):
        raise ApiError(403, NOT_LOCAL)
    site = headers.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        raise ApiError(403, NOT_LOCAL)


def _body(req: Request) -> tuple[str, str | None]:
    body = req.body if isinstance(req.body, dict) else {}
    unknown = sorted(set(body) - {"provider", "key"})
    if unknown:
        raise ApiError(400, f"unknown field {unknown[0]!r}; send provider and key")
    provider, key = body.get("provider"), body.get("key")
    if not isinstance(provider, str):
        raise ApiError(400, "Pick a provider.")
    if key is not None and not isinstance(key, str):
        raise ApiError(400, "The key must be text.")
    return provider, key


def _apply(req: Request, provider: str, key: str | None, *, first: bool) -> dict:
    from dockitchen import providers
    from dockitchen.server import audit, db, laptop
    app = getattr(req.server, "app", None)
    if app is None:
        raise ApiError(503, "the server is not ready: try again in a moment")
    with laptop.CHOICE_LOCK:
        if first and laptop.credential_set(app.state.cfg):
            raise ApiError(409, ALREADY_SET)
        try:
            models = laptop.apply_choice(app, provider, key)
        except (ValueError, providers.KeyUnreachable) as e:    # KeyRefused, ClaudeCodeSignedOut, clean_key's
            raise ApiError(400, str(e)) from None
    with db.session() as s:
        audit.record(s, "settings_changed", req.account, what="model", provider=provider, backend=models.backend)
    events.publish("settings")
    return {"ok": True, "provider": provider, "backend": models.backend}


@route("GET", "/api/setup", laptop=True)
def get_setup(req: Request) -> dict:
    from dockitchen import providers
    from dockitchen.server import laptop
    cfg = _laptop_only(req)
    code = providers.claude_code_available()
    out = []
    for p in providers.PROVIDERS.values():
        kind = "key" if p.key_name else "claude-code"
        if kind == "claude-code" and not code:
            continue
        out.append({"id": p.id, "label": p.label, "kind": kind, "key_page": p.key_page, "help_page": p.help_page,
                    "how": providers.HOW})
    return {"needed": not laptop.credential_set(cfg), "providers": out}


@route("POST", "/api/setup/key", laptop=True)
def post_setup_key(req: Request) -> dict:
    cfg = _laptop_only(req)
    _local_page(req, cfg)
    provider, key = _body(req)
    return _apply(req, provider, key, first=True)


@route("POST", "/api/settings/key", role="admin", laptop=True)
def post_settings_key(req: Request) -> dict:
    cfg = _laptop_only(req)
    _local_page(req, cfg)
    provider, key = _body(req)
    return _apply(req, provider, key, first=False)
