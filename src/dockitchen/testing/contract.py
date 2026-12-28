"""Contract checks for a plugin, importable by a third party's own test suite.

    from dockitchen.testing import contract
    assert contract.check_step("my-step") == []

Each `check_<kind>(name)` finds the registered plugin (workspace, pack, entry point or bundled, as the registry
orders them) and returns a list of problems, one sentence each; an empty list passes. No check makes a model call.
The backend, destination, image_maker and notifier checks run in this process inside an empty recorded-HTTP replay
(`dockitchen.testing.recorded`, building the plugin included), so a request, a socket connection or a host name lookup
made through Python's socket module is a problem; see that module for the one way past it. A step runs as its own
subprocess, which the replay cannot reach: it is not sandboxed, and may use the network or the disk like any program
you run, so check only a step you trust:

- backend: the plugin loads, builds and `check()` returns `(status, reason)` with status ok, skipped or failed (a
  failed or skipped status is the machine's state, not a defect). A bundled backend, and `fake`, also run `complete()`
  inside `dockitchen.backends.contract_mode()` (an in-process flag only this module sets), which makes them return a
  canned Completion without a network call or a CLI.
- step: runs (its command, as a subprocess, not sandboxed) through the step host with a one-paragraph document, empty params and a model callback that returns a
  canned string; expects a `result` (or an `error` line the step wrote itself, such as "needs params.x", which
  step_api writes for `step_api.Refused`; a crash, which step_api marks `crash: true` (any other exception, or a
  return value that is not the text), junk on stdout, no result, a non-zero exit without one, or a timeout fail), and that nothing the step sent contains a canary `ANTHROPIC_API_KEY` set in this
  process's environment (a step sees only the secrets its manifest declares).
- destination: `validate({})` returns a list of strings. A destination that supplies contract settings (a
  `CONTRACT_SETTINGS` dict on its class or object, or a `contract_settings` key in its manifest) is also checked
  with them: `validate(settings)` must return no problems, and `publish(doc, settings, dry_run=True)`, run in a
  temporary workspace (with an empty `site/` folder) and a separate temporary working folder, must leave everything
  under their common temporary parent exactly as it was. A destination with no contract settings cannot have its
  dry run exercised (real settings make it refuse before it writes anything); `notes()` says so, and it is not a
  failure. The check cannot see writes outside that temporary parent. The validate and the dry run run inside an
  empty recorded-HTTP replay (`dockitchen.testing.recorded`), so a dry run that sends a request fails. A destination
  that also gives `CONTRACT_TAPE` (a tape: a path or a list) has one real publish of the contract document run
  against it, with no network: every request must match, the tape must be used up, and the record must be JSON with
  no secret in it (the canary key, an auth header value the tape's requests carried, or either in base64, such as
  Basic auth's `user:canary`). Loading the destination and `validate({})` run inside an empty replay too, and so does
  a backend's whole check: no check reaches the network.
- image_maker: offline, it builds and has `generate(prompt, start_image, out_path)` that takes those three arguments. A bundled
  maker is also run once, into a temporary folder: it must return an ImageResult whose file exists, or raise
  NoImageBackend. Any other maker may call a paid service, so its `generate` is not run; `notes()` says so.
- notifier: offline, it builds and `body(event, payload)` returns a JSON object for a sample payload of every event
  (a pure function: the check sends nothing, and a notifier that tries to is a problem).
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import inspect
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

from dockitchen.plugins import registry
from dockitchen.testing import recorded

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


def _offline(kind: str, name: str, fn) -> list[str]:
    """Run one contract check inside an empty recorded-HTTP replay: a check makes no network call, and a request (or a
    socket connection, or a host name lookup) the plugin made, even one it caught, is a problem."""
    try:
        with recorded.replay([]):
            return fn()
    except recorded.UnexpectedRequest as e:
        return [f"{kind} {name}: it tried to reach the network during the contract check ({e}); a check sends "
                f"nothing"]


def check_backend(name: str) -> list[str]:
    plugin, problems = _find("backend", name)
    if plugin is None:
        return problems
    found = _offline("backend", name, lambda: _check_backend(name, plugin, problems))
    return found if found is problems else problems + found        # a network attempt keeps what was found before


def _check_backend(name: str, plugin, problems: list[str]) -> list[str]:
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
        from dockitchen.backends import contract_mode
        try:
            with contract_mode():
                done = plugin.obj().complete("system", "user", "contract-model")
        except Exception as e:  # noqa: BLE001
            problems.append(f"backend {name}: complete() in contract mode raised {type(e).__name__}: {e}")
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
    from dockitchen import trust        # Step 2.5 Task 8: checking a step runs it, so it asks first like a run
    trust.require(trust.step_plugin_items(name, plugin.source, manifest))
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
    if res.error is not None and res.crashed:
        problems.append(f"step {name}: crashed: {res.error} (a step that refuses on purpose raises step_api.Refused)"
                        + (f" (stderr: {res.stderr_tail[-1]})" if res.stderr_tail else ""))
    elif res.error is not None and not _clean_refusal(res.error):
        problems.append(f"step {name}: did not return a result: {res.error}"
                        + (f" (stderr: {res.stderr_tail[-1]})" if res.stderr_tail else ""))
    seen = [res.document or "", res.error or "", *res.logs, *res.stderr_tail, *res.assets,
            *res.variants.values(), *(str(r) for r in res.reviews)]
    if "ANTHROPIC_API_KEY" not in declared and any(canary in s for s in seen):
        problems.append(f"step {name}: it read ANTHROPIC_API_KEY, which its manifest does not declare in secrets "
                        f"(a step sees only its declared secrets)")
    return problems


def _contract_settings(plugin, dest) -> dict | None:
    for holder in (dest, plugin.obj):
        found = holder.get("contract_settings") if isinstance(holder, dict) else getattr(holder, "CONTRACT_SETTINGS", None)
        if isinstance(found, dict):
            return found
    return None


def notes(name: str, kind: str | None = None) -> list[str]:
    """What the checks could not exercise (not failures): a destination with no contract settings, an image maker
    that is not bundled (its generate is not run)."""
    out = []
    for k in [kind] if kind else registry.KINDS:
        if k == "image_maker":
            plugin, _ = _find("image_maker", name)
            if plugin is not None and plugin.source != "bundled":
                out.append(f"image_maker {name}: generate() not run (it may call a paid service); only its shape "
                           f"was checked")
        if k == "destination":
            plugin, _ = _find("destination", name)
            if plugin is None:
                continue
            from dockitchen.publishers import _from_plugin
            try:
                dest = _from_plugin(plugin)
            except Exception:  # noqa: BLE001 - check_destination reports it
                continue
            if _contract_settings(plugin, dest) is None:
                out.append(f"destination {name}: no contract settings: dry-run not exercised (add CONTRACT_SETTINGS "
                           f"to the destination or contract_settings to its manifest)")
    return out


def check_destination(name: str) -> list[str]:
    plugin, problems = _find("destination", name)
    if plugin is None:
        return problems
    from dockitchen import workspace
    from dockitchen.engine.document import Document
    from dockitchen.publishers import _from_plugin
    loaded: list = []

    def load_and_validate() -> list[str]:
        try:
            loaded.append(_from_plugin(plugin))
        except Exception as e:  # noqa: BLE001
            return [f"destination {name}: could not be loaded: {e}"]
        try:
            found = loaded[0].validate({})
        except Exception as e:  # noqa: BLE001
            return [f"destination {name}: validate({{}}) raised {type(e).__name__}: {e}"]
        if not isinstance(found, list) or not all(isinstance(x, str) for x in found):
            return [f"destination {name}: validate({{}}) must return a list of strings, got {found!r}"]
        return []

    problems += _offline("destination", name, load_and_validate)       # 0.7 review: offline from the start
    if not loaded:
        return problems
    dest = loaded[0]
    given = _contract_settings(plugin, dest)
    if given is None:
        return problems
    with tempfile.TemporaryDirectory(prefix="dockitchen-contract-") as tmp:
        base = Path(tmp)
        ws, cwd = base / "ws", base / "cwd"
        for d in (ws, cwd, ws / "site"):
            d.mkdir(parents=True, exist_ok=True)
        (ws / workspace.FILE).write_text("")
        settings = {**given, "doc_root": str(ws)}
        old = os.getcwd()
        with _env(DOCKITCHEN_WORKSPACE=str(ws)):
            workspace._load.cache_clear()
            before = _tree(base)
            os.chdir(cwd)
            bad = None
            try:
                with recorded.replay([]):           # 0.7 P4: a dry run sends nothing (an empty tape answers no request)
                    try:
                        bad = dest.validate(settings)
                        if bad:
                            problems.append(f"destination {name}: validate(contract settings) reported: "
                                            f"{'; '.join(map(str, bad))}")
                        else:
                            dest.publish(Document.parse(DOCUMENT), settings, dry_run=True)
                    except Exception as e:  # noqa: BLE001
                        if not isinstance(e, recorded.UnexpectedRequest):
                            problems.append(f"destination {name}: publish(contract settings, dry_run=True) raised "
                                            f"{type(e).__name__}: {e}")
            except recorded.UnexpectedRequest as e:
                problems.append(f"destination {name}: validate or publish(dry_run=True) tried to send ({e}); a dry "
                                f"run must send nothing")
            finally:
                os.chdir(old)
            if _tree(base) != before:
                problems.append(f"destination {name}: publish(dry_run=True) wrote files; a dry run must write nothing")
            tape = getattr(dest, "CONTRACT_TAPE", None)
            if tape is not None and not bad:
                problems += _replayed_publish(name, dest, settings, tape, cwd)
        workspace._load.cache_clear()
    return problems


def _replayed_publish(name: str, dest, settings: dict, tape, cwd: Path) -> list[str]:
    """0.7 P4: a destination that gives CONTRACT_TAPE (a recorded-HTTP tape, a path or a list) has a real publish of
    the contract document run against it, with no network: every request must match the tape, the tape must be used
    up, and the PublishResult's record must be JSON with no secret in it. The key the `secret` setting names is set to
    a canary for the run (and its old value put back). A service whose keys have a shape (Ghost's `<id>:<secret>`)
    gives `CONTRACT_KEY(canary) -> str` to build a key of that shape around the canary (0.7 P6)."""
    from dockitchen.engine.document import Document
    from dockitchen.publishers import PublishResult
    canary = "canary-" + secrets.token_hex(8)
    make = getattr(dest, "CONTRACT_KEY", None)
    value = str(make(canary)) if callable(make) else canary
    key = settings.get("secret")
    env = {key: value} if isinstance(key, str) and key else {}
    old = os.getcwd()
    os.chdir(cwd)
    sent: list = []
    try:
        with _env(**env), recorded.replay(tape) as t:
            sent = t.requests
            res = dest.publish(Document.parse(DOCUMENT), settings)
    except recorded.UnexpectedRequest as e:
        return [f"destination {name}: publish against CONTRACT_TAPE: {e}"]
    except Exception as e:  # noqa: BLE001
        return [f"destination {name}: publish against CONTRACT_TAPE raised {type(e).__name__}: {e}"]
    finally:
        os.chdir(old)
    if not isinstance(res, PublishResult) or not isinstance(res.record, dict):
        return [f"destination {name}: publish must return a PublishResult with a dict record, got {res!r}"]
    try:
        shown = json.dumps(res.record) + str(res.target)
    except (TypeError, ValueError) as e:
        return [f"destination {name}: its publish record is not JSON: {e}"]
    if _holds_secret(shown, canary, value, sent):
        return [f"destination {name}: the secret's value is in its publish record or target; never record a secret"]
    return []


_B64ISH = re.compile(r"[A-Za-z0-9+/_-]{8,}={0,2}")


def _holds_secret(text: str, canary: str, value: str, sent: list) -> bool:
    """Does `text` (a publish record and target) hold the secret: the canary, the key built around it, an auth-like
    header value a request of the tape carried (whole, or its credential after the scheme), or any of those in base64
    (`user:canary` for Basic auth among them: every base64-looking run is decoded and searched)?"""
    needles = {canary, value}
    for req in sent:
        for k, v in req.headers.items():
            if recorded.secret_header(k) and (canary in v or value in v or _b64_holds(v, canary)):
                needles.add(v)
                needles.update(p for p in v.split()[1:] if len(p) >= 8)
    if any(n and n in text for n in needles):
        return True
    return _b64_holds(text, canary)


def _b64_holds(text: str, canary: str) -> bool:
    for run in _B64ISH.findall(text):
        for start in range(4):            # a run may start mid-group; try each alignment
            chunk = run[start:].rstrip("=")
            chunk += "=" * (-len(chunk) % 4)
            for decode in (base64.b64decode, base64.urlsafe_b64decode):
                try:
                    if canary.encode() in decode(chunk):
                        return True
                except (ValueError, binascii.Error):
                    pass
    return False


def _built(kind: str, name: str, plugin) -> tuple[object, list[str]]:
    try:
        return (plugin.obj() if isinstance(plugin.obj, type) else plugin.obj), []
    except Exception as e:  # noqa: BLE001
        return None, [f"{kind} {name}: could not be built: {type(e).__name__}: {e}"]


def _takes(fn, n: int) -> bool:
    """Can `fn` be called with `n` positional arguments?"""
    try:
        inspect.signature(fn).bind(*range(n))
    except TypeError:
        return False
    except ValueError:      # no signature to read (a builtin): give it the benefit of the doubt
        return True
    return True


def check_image_maker(name: str) -> list[str]:
    plugin, problems = _find("image_maker", name)
    if plugin is None:
        return problems
    return _offline("image_maker", name, lambda: _check_image_maker(name, plugin))     # building it too


def _check_image_maker(name: str, plugin) -> list[str]:
    maker, problems = _built("image_maker", name, plugin)
    if maker is None:
        return problems
    gen = getattr(maker, "generate", None)
    if not callable(gen) or not _takes(gen, 3):
        return [f"image_maker {name}: it has no generate(prompt, start_image, out_path)"]
    if plugin.source != "bundled":
        return problems
    from dockitchen.backends.images import ImageResult, NoImageBackend
    with tempfile.TemporaryDirectory(prefix="dockitchen-contract-") as tmp:
        out = Path(tmp) / "img-contract.png"
        try:
            res = gen("A contract check picture.", None, out)
        except NoImageBackend:
            return problems
        except Exception as e:  # noqa: BLE001
            return [f"image_maker {name}: generate() raised {type(e).__name__}: {e} (only NoImageBackend may say it "
                    f"cannot make one)"]
        if not isinstance(res, ImageResult) or not isinstance(res.record, dict) or not Path(res.path).is_file():
            problems.append(f"image_maker {name}: generate() must return an ImageResult(path, record) whose file "
                            f"exists, got {res!r}")
    return problems


def _sample_payload(event: str) -> dict:
    from dockitchen import notify
    comment = {"id": "c1", "kind": "request" if event == "request" else "comment", "body": "Please look at p2.",
               "assignees": ["reviewer"], "mentions": ["reviewer"]}
    if event in ("request", "mention"):
        return notify.payload(event, "contract-doc", "s002", "writer", comment=comment)
    if event in ("publish", "publish_failed"):
        return notify.payload(event, "contract-doc", "s002", "writer", publish={
            "target": "file", "path": "out/contract-doc.md", "error": "answered 500" if event == "publish_failed" else None})
    return {"event": event, "doc": None, "step": None, "by": None, "text": f"DocKitchen: a contract check {event}"}


def check_notifier(name: str) -> list[str]:
    plugin, problems = _find("notifier", name)
    if plugin is None:
        return problems
    return _offline("notifier", name, lambda: _check_notifier(name, plugin))     # building it and every body()


def _check_notifier(name: str, plugin) -> list[str]:
    obj, problems = _built("notifier", name, plugin)
    if obj is None:
        return problems
    body = getattr(obj, "body", None)
    if not callable(body) or not _takes(body, 2):
        return [f"notifier {name}: it has no body(event, payload)"]
    from dockitchen import notify
    for event in notify.EVENTS:
        try:
            out = body(event, _sample_payload(event))
            json.dumps(out)
        except Exception as e:  # noqa: BLE001
            problems.append(f"notifier {name}: body({event!r}, payload) failed or is not JSON: {type(e).__name__}: {e}")
            continue
        if not isinstance(out, dict):
            problems.append(f"notifier {name}: body({event!r}, payload) must return a JSON object, got {out!r}")
    return problems


CHECKS = {"backend": check_backend, "step": check_step, "destination": check_destination,
          "image_maker": check_image_maker, "notifier": check_notifier}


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
