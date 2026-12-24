"""Model backends, picked per call from the model string. Tests use the `fake` backend.

A model string is `provider:model` (`anthropic:claude-sonnet-5-5`) or a bare model id (`claude-sonnet-5-5`). The provider
is a backend's registered name. `backend_for(model)` picks the backend, first wins: $WRITER_BACKEND (tests and
`dockitchen check-replay` force `fake` this way), the model's provider prefix, the user config's `backend:`,
`claude-cli`. `claude_cli` is still accepted for `claude-cli` (old environments; recorded call.md files keep whatever
name they printed).

Each call has a role (ROLES). `resolve_model(role, explicit)` gives its model string, first wins: the explicit value (a
step's or template's `model:`, a reviewer persona's `model:` line), the user config's `models.<role>`, the workspace's
or org pack's `defaults.models.<role>`, the built-in default. A document's state (`default_model`, `judge_model`,
written at `dockitchen new` from the writer and meta-review roles) sits above the user and workspace levels for that
document: the runner reads it before calling resolve_model, so a recorded document resolves the same forever.

Backends are registered in the plugin registry (plugins/registry.py) as kind `backend`. The registered object is a
zero-argument callable returning a Backend: a class with a no-argument constructor (what an entry point's `BACKEND`
is) or a factory function (`fake` uses one to read $WRITER_FAKE_RESPONSES). A backend has:

    name: str                                   # its registered name, printed in call.md as `backend <name>`
    complete(system, user, model, read_dirs=None) -> Completion
                                                # model: the id with the provider prefix removed
    web = True                                  # optional: complete() also takes `web=True` (a reviewer with a
                                                # `web: true` line): the model may search and read the public web
    check() -> tuple[str, str]                  # optional: ("ok" | "skipped" | "failed", reason); no network call
    price(model) -> tuple[float, float, float] | None
                                                # optional: USD per million input, output, cache-read tokens

A backend that knows the call's cost sets Completion.cost_usd; call.md then records `cost: $X.XXXX`.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Protocol

ROLES = ("writer", "reviewer", "meta-review", "design", "template")
DEFAULT_BACKEND = "claude-cli"
ALIASES = {"claude_cli": "claude-cli"}
_PREFIX = re.compile(r"\A([a-z][a-z0-9_-]*):(.+)\Z", re.S)


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    duration_s: float
    command: list[str] = field(default_factory=list)
    cost_usd: float | None = None
    turns: int | None = None        # model turns in the call, when the backend says (claude -p: num_turns); 1 = no tool used


class BackendError(Exception):
    def __init__(self, message: str, stderr: str = ""):
        super().__init__(message)
        self.stderr = stderr


class Backend(Protocol):
    name: str

    # read_dirs: directories the model may open files in with a read-only Read tool
    # (a design review looking at the document's images). None means no tools at all.
    def complete(self, system: str, user: str, model: str,
                 read_dirs: list[str] | None = None) -> Completion: ...


_contract_mode = False


@contextlib.contextmanager
def contract_mode():
    """Inside this block the bundled backends (and `fake`) answer with a canned Completion and touch no network or
    CLI. Only dockitchen.testing.contract enters it; it is an in-process flag, not an environment variable, so a
    user's environment can never fake a real run."""
    global _contract_mode
    old, _contract_mode = _contract_mode, True
    try:
        yield
    finally:
        _contract_mode = old


def contract_completion(model: str) -> Completion | None:
    """A canned Completion inside `contract_mode()`, else None. The bundled backends call this first in `complete()`."""
    if not _contract_mode:
        return None
    return Completion(text="contract check", model=model, input_tokens=0, output_tokens=0, duration_s=0,
                      command=["contract"])


def parse_model(s: str) -> tuple[str | None, str]:
    """("anthropic", "claude-sonnet-5-5") for "anthropic:claude-sonnet-5-5"; (None, s) for a bare id. Only a lowercase
    name with no dots counts as a provider, so an id carrying its own colon (`vendor.model-v1:0`) stays bare."""
    m = _PREFIX.match(s)
    return (m.group(1), m.group(2)) if m else (None, s)


def _canon(name: str) -> str:
    return ALIASES.get(name, name)


def _user_config() -> dict:
    """The user's `models:` and `backend:`; nothing under `dockitchen check-replay`, which uses only what the
    workspace and the document record. Under a server (DOCKITCHEN_SERVER) only the file `DOCKITCHEN_USER_CONFIG` names:
    the server's own, which `server/executor.py` hands every worker; a person's `~/.config` file is ignored."""
    if os.environ.get("DOCKITCHEN_CHECK_REPLAY"):
        return {}
    if os.environ.get("DOCKITCHEN_SERVER") and not os.environ.get("DOCKITCHEN_USER_CONFIG"):
        return {}       # a server runs on its own models (server/settings_models.py): never a person's config file
    from dockitchen import userconfig
    return userconfig.load()


def configured_model(role: str) -> str | None:
    """The role's model from the user config, then the workspace (or org pack) `defaults.models`; None if neither
    sets it. For meta-review the workspace's older `defaults.meta_review.model` counts too."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}; one of {', '.join(ROLES)}")
    value = (_user_config().get("models") or {}).get(role)
    if value:
        return str(value)
    from dockitchen.workspace import current
    s = current()
    defaults = s.defaults if s is not None else {}
    models = defaults.get("models")
    if isinstance(models, dict) and models.get(role):
        return str(models[role])
    meta = defaults.get("meta_review")
    if role == "meta-review" and isinstance(meta, dict) and meta.get("model"):
        return str(meta["model"])
    return None


def resolve_model(role: str, explicit: str | None = None) -> str:
    """The role's model string: explicit, then user config, then workspace/pack defaults, then the built-in."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}; one of {', '.join(ROLES)}")
    return str(explicit) if explicit else (configured_model(role) or builtin_model(role))


def builtin_model(role: str) -> str:
    """The engine's default: the writer model for writer, reviewer and design; the judge model for meta-review and
    template (engine/runner.py DEFAULT_MODEL, JUDGE_MODEL)."""
    from dockitchen.engine.runner import DEFAULT_MODEL, JUDGE_MODEL
    return JUDGE_MODEL if role in ("meta-review", "template") else DEFAULT_MODEL


def default_backend_name() -> str:
    """$WRITER_BACKEND, else the user config's `backend:`, else claude-cli."""
    env = os.environ.get("WRITER_BACKEND")
    if env:
        return _canon(env)
    return _canon(str(_user_config().get("backend") or DEFAULT_BACKEND))


def backend_name_for(model: str) -> tuple[str, str]:
    """(backend name, model id without its prefix). $WRITER_BACKEND wins over the prefix."""
    provider, model_id = parse_model(model)
    if os.environ.get("WRITER_BACKEND"):
        return _canon(os.environ["WRITER_BACKEND"]), model_id
    return (_canon(provider) if provider else default_backend_name()), model_id


def get_backend(name: str | None = None) -> Backend:
    """A new instance of the named backend (default: default_backend_name()). ValueError when there is none."""
    from dockitchen.plugins import registry
    _register()
    name = _canon(name) if name else default_backend_name()
    try:
        plugin = registry.find("backend", name)
    except registry.PluginError as e:
        raise ValueError(f"unknown backend: {name!r} ({e.reason})") from None
    return plugin.obj()


def backend_for(model: str) -> tuple[Backend, str]:
    """The backend for a model string and the model id to hand it."""
    name, model_id = backend_name_for(model)
    return get_backend(name), model_id


def check_backend(plugin) -> tuple[str, str]:
    """(status, reason) for a registered backend: its check(), without a network call. A backend with no check is ok;
    one that cannot be built (a missing extra, a bad config) is failed with the reason."""
    import inspect
    obj = plugin.obj
    try:
        fn = obj.check if inspect.isfunction(obj) and hasattr(obj, "check") else getattr(obj(), "check", None)
    except Exception as e:
        return "failed", f"{type(e).__name__}: {e}"
    if fn is None:
        return "ok", "no check"
    try:
        status, reason = fn()
    except Exception as e:
        return "failed", f"{type(e).__name__}: {e}"
    return status, reason


def backend_names() -> list[str]:
    """The registered backend names, sorted; runs no check."""
    from dockitchen.plugins import registry
    _register()
    return [p.name for p in registry.all_plugins("backend")]


def check_all(only: str | None = None) -> list[tuple[str, str, str]]:
    """(name, status, reason) for every registered backend, by name; just `only` when given."""
    from dockitchen.plugins import registry
    _register()
    return [(p.name, *check_backend(p)) for p in registry.all_plugins("backend") if only in (None, p.name)]


def format_check(name: str, status: str, reason: str) -> str:
    """`claude-cli ok (2.1.346)`, `litellm skipped: install dockitchen[litellm]`, `claude-cli failed: ...`."""
    return f"{name} ok ({reason})" if status == "ok" else f"{name} {status}: {reason}"


def _claude_cli():
    from .claude_cli import ClaudeCLI
    return ClaudeCLI()


def _fake():
    from .fake import FakeBackend
    path = os.environ.get("WRITER_FAKE_RESPONSES")
    if not path and _contract_mode:
        return FakeBackend(lambda system, user, model: "contract check")
    if not path:
        raise ValueError("fake backend needs WRITER_FAKE_RESPONSES (a JSON list file)")
    with open(path, encoding="utf-8") as f:
        return FakeBackend(json.load(f))


_fake.check = lambda: ("ok", "test backend")        # doctor asks without building one (that needs the env var)


def _anthropic():
    from .anthropic_api import AnthropicBackend
    return AnthropicBackend()


def _litellm():
    from .litellm_backend import LiteLLMBackend
    return LiteLLMBackend()


def _codex_cli():
    from .codex_cli import CodexCLI
    return CodexCLI()


def _register() -> None:
    """Register the bundled backends (idempotent; a test may clear the registry)."""
    from dockitchen.plugins import registry
    for name, factory in (("claude-cli", _claude_cli), ("anthropic", _anthropic),
                          ("litellm", _litellm), ("codex-cli", _codex_cli), ("fake", _fake)):
        if ("backend", name) not in registry._bundled:
            registry.register_bundled("backend", name, factory)


_register()
