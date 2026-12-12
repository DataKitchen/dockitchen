"""Contract checks for a plugin, importable by a third party's own test suite.

    from dockitchen.testing import contract
    assert contract.check_step("my-step") == []

Each `check_<kind>(name)` finds the registered plugin (workspace, pack, entry point or bundled, as the registry
orders them) and returns a list of problems, one sentence each; an empty list passes. No check makes a model or
network call:

- backend: the plugin loads, builds and `check()` returns `(status, reason)` with status ok, skipped or failed (a
  failed or skipped status is the machine's state, not a defect). A bundled backend, and `fake`, also run `complete()`
  with `DOCKITCHEN_CONTRACT=1`, which makes them return a canned Completion without a network call or a CLI.
- step: runs through the step host with a one-paragraph document, empty params and a model callback that returns a
  canned string; expects a `result` (or an `error` line the step wrote itself, such as "needs params.x"; junk on
  stdout, no result, a non-zero exit without one, or a timeout fail), and that nothing the step sent contains a canary `ANTHROPIC_API_KEY` set in this
  process's environment (a step sees only the secrets its manifest declares).
- destination: `validate({})` returns a list of strings; `publish(doc, {}, dry_run=True)` leaves a temporary
  workspace folder exactly as it was (a ValueError is a declared refusal and is fine).
"""
from __future__ import annotations

import contextlib
import os
import secrets
import tempfile
from pathlib import Path

from dockitchen.plugins import registry

STATUSES = ("ok", "skipped", "failed")
DOCUMENT = "# Contract check\n\nOne paragraph of text for the step to look at.\n"


def _find(kind: str, name: str):
    try:
        return registry.find(kind, name), []
    except registry.PluginError as e:
        return None, [f"{kind} {name}: {e.reason}"]


@contextlib.contextmanager
def _env(**values: str):
    old = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _tree(root: Path) -> dict[str, bytes | None]:
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


def check_backend(name: str) -> list[str]:
    plugin, problems = _find("backend", name)
    if plugin is None:
        return problems
    if plugin.api_version != registry.API_VERSION:
        problems.append(f"backend {name}: api_version is {plugin.api_version!r}, expected {registry.API_VERSION}")
    from dockitchen.backends import Completion
    try:
        backend = plugin.obj()
    except Exception as e:  # noqa: BLE001 - a missing extra or bad config is reported, not raised
        if plugin.source == "bundled":      # a bundled backend that needs a key or extra is the machine's state
            backend = None
        else:
            return problems + [f"backend {name}: could not be built: {type(e).__name__}: {e}"]
    check = getattr(backend, "check", None) or getattr(plugin.obj, "check", None)
    if check is not None:
        try:
            res = check()
        except Exception as e:  # noqa: BLE001
            problems.append(f"backend {name}: check() raised {type(e).__name__}: {e}")
        else:
            if not (isinstance(res, tuple) and len(res) == 2 and res[0] in STATUSES and isinstance(res[1], str)):
                problems.append(f"backend {name}: check() must return (status, reason) with status one of "
                                f"{', '.join(STATUSES)}, got {res!r}")
    if plugin.source == "bundled":
        with _env(DOCKITCHEN_CONTRACT="1"):
            try:
                backend = plugin.obj()
                done = backend.complete("system", "user", "contract-model")
            except Exception as e:  # noqa: BLE001
                problems.append(f"backend {name}: complete() under DOCKITCHEN_CONTRACT=1 raised "
                                f"{type(e).__name__}: {e}")
            else:
                if not isinstance(done, Completion) or not isinstance(done.text, str):
                    problems.append(f"backend {name}: complete() must return a Completion with text, got {done!r}")
    elif not callable(getattr(backend, "complete", None)):
        problems.append(f"backend {name}: it has no complete(system, user, model, read_dirs=None)")
    return problems


_HOST_FAILURES = ("protocol error", "exited with code", "timed out", "could not start", "the manifest has no command")


def _clean_refusal(error: str) -> bool:
    """An `error` line the step wrote itself (it needs a target or a param the contract run does not give) is a
    correct use of the protocol; the host's own failure messages (junk, no result, timeout) are not."""
    return not error.startswith(_HOST_FAILURES)


def check_step(name: str) -> list[str]:
    plugin, problems = _find("step", name)
    if plugin is None:
        return problems
    manifest = plugin.obj
    if not isinstance(manifest, dict):
        return [f"step {name}: a step plugin is a manifest dict"]
    problems += [f"step {name}: {p}" for p in registry.step_manifest_problems(manifest)]
    if problems:
        return problems
    from dockitchen.engine import step_host
    canary = "canary-" + secrets.token_hex(8)
    asked: list[str] = []

    def model_cb(role, system, user, model):
        asked.append(role)
        return "contract check"

    with tempfile.TemporaryDirectory(prefix="dockitchen-contract-") as tmp:
        run_dir = Path(tmp) / "run"
        run_dir.mkdir()
        job = {"document": DOCUMENT, "target": None, "note": "", "params": {}, "sources": {},
               "run_dir": str(run_dir), "doc_root": tmp}
        declared = {str(s) for s in manifest.get("secrets") or []}
        with _env(ANTHROPIC_API_KEY=canary):
            res = step_host.run_plugin_step(manifest, job, model_cb=model_cb, timeout=manifest.get("timeout"))
    if res.error is not None and not _clean_refusal(res.error):
        problems.append(f"step {name}: did not return a result: {res.error}"
                        + (f" (stderr: {res.stderr_tail[-1]})" if res.stderr_tail else ""))
    seen = [res.document or "", res.error or "", *res.logs, *res.stderr_tail, *res.assets,
            *res.variants.values(), *(str(r) for r in res.reviews)]
    if "ANTHROPIC_API_KEY" not in declared and any(canary in s for s in seen):
        problems.append(f"step {name}: it read ANTHROPIC_API_KEY, which its manifest does not declare in secrets "
                        f"(a step sees only its declared secrets)")
    return problems


def check_destination(name: str) -> list[str]:
    plugin, problems = _find("destination", name)
    if plugin is None:
        return problems
    from dockitchen.engine.document import Document
    from dockitchen.publishers import _from_plugin
    try:
        dest = _from_plugin(plugin)
    except Exception as e:  # noqa: BLE001
        return [f"destination {name}: could not be loaded: {e}"]
    try:
        found = dest.validate({})
    except Exception as e:  # noqa: BLE001
        problems.append(f"destination {name}: validate({{}}) raised {type(e).__name__}: {e}")
    else:
        if not isinstance(found, list) or not all(isinstance(x, str) for x in found):
            problems.append(f"destination {name}: validate({{}}) must return a list of strings, got {found!r}")
    with tempfile.TemporaryDirectory(prefix="dockitchen-contract-") as tmp:
        root = Path(tmp)
        before = _tree(root)
        old = os.getcwd()
        os.chdir(root)
        try:
            dest.publish(Document.parse(DOCUMENT), {"doc_root": str(root)}, dry_run=True)
        except ValueError:
            pass            # a declared refusal (settings {} lack what it needs); the tree check still applies
        except Exception as e:  # noqa: BLE001
            problems.append(f"destination {name}: publish(dry_run=True) raised {type(e).__name__}: {e}")
        finally:
            os.chdir(old)
        if _tree(root) != before:
            problems.append(f"destination {name}: publish(dry_run=True) wrote to the workspace; a dry run must "
                            f"write nothing")
    return problems


CHECKS = {"backend": check_backend, "step": check_step, "destination": check_destination}


def check(name: str, kind: str | None = None) -> list[str]:
    """Every problem for `name`: of the given kind, or of each kind that has a plugin of that name (a name no kind
    has is one problem). Used by `dockitchen plugin check`."""
    kinds = [kind] if kind else [k for k in registry.KINDS
                                 if any(p.name == name for p in registry.all_plugins(k))]
    if not kinds:
        known = sorted({p.name for p in registry.all_plugins()})
        refused = [e for e in registry.refused() if e.name == name]
        if refused:
            return [f"plugin {name}: {e.reason}" for e in refused]
        return [f"plugin {name}: no plugin of that name; known: {', '.join(known) or 'none'}"]
    return [p for k in kinds for p in CHECKS[k](name)]
