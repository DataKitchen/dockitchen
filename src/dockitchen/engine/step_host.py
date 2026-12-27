"""Run a step plugin as a subprocess that speaks JSON lines (the engine side of dockitchen/step_api.py).

`run_plugin_step(manifest, job, model_cb=..., timeout=...)` is the one entry point: the runner's `plugin` action
(engine/runner.py `_plugin`) and the plugin contract checks both call it. It starts the manifest's `command`, writes the
job line, serves `model` lines through `model_cb`, collects log, asset, review and variant lines, and returns a
StepResult. It never raises for a misbehaving step: junk on stdout, a missing result, a non-zero exit or a timeout come
back as StepResult.error with the last 40 lines of stderr. Only an exception from model_cb other than ModelError
propagates (the runner's BackendError stop); the step's process group is killed first.

A step manifest (plugin.yaml, an entry point's STEP dict or a bundled dict):

    name: shout
    api_version: 1
    kind: step
    command: ["{python}", "shout.py"]   # "{python}" is this interpreter; an entry that names a file in the
                                        # manifest's folder resolves to it
    files: [shout.py]                   # hashed with the manifest into the step's `code` input
    secrets: [SHOUT_TOKEN]              # the only keys the step sees, as env vars (a step file may narrow them)
    venv: alt                           # a name in the workspace's `venvs:`; {python} becomes that interpreter
    max_calls: 2                        # the most model calls a run may make (enforced; the app shows 1 when unset)
    timeout: 600                        # seconds, model callbacks included; the process group is killed after it
    reproducible: true                  # false: a rerun reuses the prior run unless its inputs changed

A dict manifest (an entry point's STEP, a bundled step) has no folder unless it carries `_path` (the path of a file
whose folder relative entries resolve against): give its `command` and `files` entries as absolute paths or module
invocations (`["{python}", "-m", "pkg.step"]`).

The step runs in its run folder with a minimal environment (PATH, HOME, LANG, TMPDIR, SYSTEMROOT on Windows) plus its
declared secrets (keys.get), in its own session / process group. This is not a sandbox: a plugin runs with the user's
privileges, like any installed package.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from dockitchen import portable

DEFAULT_TIMEOUT = 600
STDERR_LINES = 40
ENV_KEEP = ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT")
SECRET_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STEP_TYPES = ("log", "model", "asset", "review", "variant", "result", "error")

ModelCallback = Callable[[str, str, str, Optional[str]], str]     # (role, system, user, model or None) -> text


class ModelError(Exception):
    """Raised by a model callback for a call the step should hear about (`model_error`); the step goes on."""


@dataclass
class StepResult:
    document: Optional[str] = None             # the result's document; None when the step failed
    error: Optional[str] = None                # why it failed (an `error` message, a protocol error, exit, timeout)
    crashed: bool = False                      # its `error` line said `crash: true` (step_api: not a refusal)
    logs: list[str] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)         # relative to run_dir
    reviews: list[dict] = field(default_factory=list)       # findings contract objects, in order
    variants: dict[str, str] = field(default_factory=dict)  # name -> document
    stderr_tail: list[str] = field(default_factory=list)
    returncode: Optional[int] = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.document is not None


def _schemas() -> dict:
    from dockitchen.plugins.registry import SCHEMAS
    return {"messages": json.loads((SCHEMAS / "step-message.schema.json").read_text()),
            "findings": json.loads((SCHEMAS / "findings.schema.json").read_text())}


def manifest_dir(manifest: dict) -> Optional[Path]:
    p = manifest.get("_path")
    return Path(p).resolve().parent if p else None


def command(manifest: dict, python: Optional[str] = None) -> list[str]:
    """The argv: "{python}" is `python` (a workspace venv's interpreter) or sys.executable; an entry naming a file in
    the manifest's folder becomes its path."""
    folder = manifest_dir(manifest)
    out = []
    for arg in manifest.get("command") or []:
        arg = str(arg).replace("{python}", python or sys.executable)
        if folder is not None and not Path(arg).is_absolute() and (folder / arg).is_file():
            arg = str(folder / arg)
        out.append(arg)
    return out


def code_hash(manifest: dict) -> str:
    """The step's `code` input: the manifest's bytes (a dict manifest: its canonical JSON) and each `files:` entry's
    bytes, by entry name, sorted. Only names go into the hash, so it does not depend on where the plugin lives."""
    from dockitchen.engine.store import sha
    path = manifest.get("_path")
    if path and Path(path).is_file():
        head = sha(Path(path).read_bytes())
    else:
        head = sha(json.dumps({k: v for k, v in manifest.items() if k != "_path"}, sort_keys=True))
    folder = manifest_dir(manifest)
    parts = []
    for entry in sorted(str(f) for f in manifest.get("files") or []):
        p = Path(entry) if Path(entry).is_absolute() or folder is None else folder / entry
        parts.append(f"{Path(entry).name if Path(entry).is_absolute() else entry}:"
                     f"{sha(p.read_bytes()) if p.is_file() else 'missing'};")
    return sha(f"manifest:{head};" + "".join(parts))


def minimal_env(secrets: list[str]) -> dict[str, str]:
    """PATH, HOME, LANG, TMPDIR (SYSTEMROOT on Windows) from this process, plus each declared secret that is set."""
    from dockitchen import keys
    env = {k: os.environ[k] for k in ENV_KEEP if os.environ.get(k)}
    for name in secrets:
        value = keys.get(name)
        if value:
            env[name] = value
    if portable.WINDOWS:
        env["PYTHONUTF8"] = "1"        # a Python step reads and writes UTF-8 whatever the console code page
    return env


def plugin_env(secrets: list[str], pythonpath: list[str]) -> dict[str, str]:
    """minimal_env plus PYTHONPATH, so a step run in another venv can import dockitchen.step_api (2026-12-14)."""
    env = minimal_env(secrets)
    if pythonpath:
        env["PYTHONPATH"] = os.pathsep.join(str(p) for p in pythonpath)
    return env


def _kill(proc: subprocess.Popen) -> None:
    """Kill the step and its children: its whole process group where there are process groups (also after the step
    itself has exited, so nothing it started outlives it), else the process."""
    portable.kill_group(proc)


def _drain(stream, sink) -> None:
    for line in iter(stream.readline, ""):
        sink(line)
    sink(None)


def _check_message(msg, schemas: dict) -> Optional[str]:
    """None if msg is a valid step -> engine message, else what is wrong with it."""
    from dockitchen.engine.templates_lib import check_schema
    if not isinstance(msg, dict):
        return "a message must be a JSON object"
    kind = msg.get("type")
    if kind not in _STEP_TYPES:
        return f"unknown message type {kind!r} (one of {', '.join(_STEP_TYPES)})"
    errs = check_schema(msg, schemas["messages"]["$defs"][kind], kind)
    if errs:
        return "; ".join(errs)
    if kind == "asset":
        p = Path(msg["path"])
        if p.is_absolute() or ".." in p.parts:
            return f"asset {msg['path']!r} must be a path inside the run folder"
    if kind == "review":
        errs = check_schema(msg["findings"], schemas["findings"], "findings")
        if errs:
            return "; ".join(errs)
    return None


def run_plugin_step(manifest: dict, job: dict, *, model_cb: ModelCallback,
                    timeout: Optional[float] = None, python: Optional[str] = None,
                    pythonpath: Optional[list[str]] = None) -> StepResult:
    """Run one step plugin. `job` holds the job line's fields except `type` and `api_version` (document, target, note,
    params, sources, run_dir, doc_root); `secrets` is filled from the manifest. `timeout` defaults to the manifest's
    `timeout:`, else 600 s; `python` replaces {python} in the command and `pythonpath` goes on PYTHONPATH. See the module docstring for what raises and what is returned."""
    from dockitchen.plugins.registry import API_VERSION
    secrets = [str(s) for s in manifest.get("secrets") or []]
    limit = float(timeout if timeout is not None else manifest.get("timeout") or DEFAULT_TIMEOUT)
    run_dir = Path(job["run_dir"])
    schemas = _schemas()
    res = StepResult()
    argv = command(manifest, python)
    if not argv:
        res.error = "the manifest has no command"
        return res
    job_line = json.dumps({"type": "job", "api_version": API_VERSION, **job, "secrets": secrets}) + "\n"
    try:
        proc = portable.popen_group(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", cwd=str(run_dir),
                                env=plugin_env(secrets, pythonpath or []))
    except OSError as e:
        res.error = f"could not start {argv[0]}: {e}"
        return res
    lines: queue.Queue = queue.Queue()
    tail: deque = deque(maxlen=STDERR_LINES)
    threading.Thread(target=_drain, args=(proc.stdout, lines.put), daemon=True).start()
    err_thread = threading.Thread(target=_drain, args=(proc.stderr, lambda s: s is not None and tail.append(
        s.rstrip("\n"))), daemon=True)
    err_thread.start()
    deadline = time.monotonic() + limit

    # Every stdin write (the job, each model answer) goes through one writer thread, so a step that stops reading
    # stdin can never block the loop below, which is the only place the timeout is enforced. None closes stdin.
    outbox: queue.Queue = queue.Queue()

    def writer() -> None:
        while True:
            item = outbox.get()
            try:
                if item is None:
                    proc.stdin.close()
                    return
                proc.stdin.write(item)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                return      # the step has gone (or closed stdin); its exit is reported by the loop

    def send(msg: dict) -> None:
        outbox.put(json.dumps(msg) + "\n")

    def close_stdin() -> None:
        outbox.put(None)

    def fail(why: str) -> None:
        res.error = why
        _kill(proc)

    try:
        threading.Thread(target=writer, daemon=True).start()
        outbox.put(job_line)
        n = 0
        done = False             # a result or error line arrived
        while True:
            left = deadline - time.monotonic()     # checked after every message, so a model callback counts too
            if left <= 0:
                fail(f"timed out after {limit:g} s")
                break
            try:
                line = lines.get(timeout=min(left, 0.2) if done else left)
            except queue.Empty:
                if not done:
                    fail(f"timed out after {limit:g} s")
                    break
                if proc.poll() is not None:        # it exited after its result; a child may still hold stdout
                    break
                continue
            if line is None:                       # stdout closed
                break
            n += 1
            if done:
                if line.strip():
                    fail("protocol error: wrote to stdout after its result or error line")
                    break
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                fail(f"protocol error: stdout line {n} is not a JSON message: {line.rstrip()[:200]!r}")
                break
            why = _check_message(msg, schemas)
            if why:
                fail(f"protocol error: stdout line {n}: {why}")
                break
            kind = msg["type"]
            if kind == "log":
                res.logs.append(msg["message"])
            elif kind == "asset":
                if msg["path"] not in res.assets:
                    res.assets.append(msg["path"])
            elif kind == "review":
                res.reviews.append(msg["findings"])
            elif kind == "variant":
                res.variants[msg["name"]] = msg["document"]
            elif kind == "model":
                try:
                    text = model_cb(msg["role"], msg["system"], msg["user"], msg.get("model"))
                except ModelError as e:
                    send({"type": "model_error", "id": msg["id"], "error": str(e)})
                else:
                    send({"type": "model_result", "id": msg["id"], "text": text})
            elif kind == "result":
                res.document, done = msg["document"], True
                close_stdin()
            elif kind == "error":
                res.error, done = msg["message"], True
                res.crashed = msg.get("crash") is True
                close_stdin()
        if res.error is None or done:
            try:
                res.returncode = proc.wait(timeout=max(deadline - time.monotonic(), 0.1))
            except subprocess.TimeoutExpired:
                fail(f"timed out after {limit:g} s")
        if res.error is None and not done:
            res.error = f"exited with code {proc.poll()} without a result"
        elif res.error is None and res.returncode:
            res.error = f"exited with code {res.returncode} after its result"
    except BaseException:
        _kill(proc)
        raise
    finally:
        outbox.put(None)         # the writer thread ends even when the step died before its result
        _kill(proc)              # the step's whole group, so nothing it started outlives it
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        err_thread.join(timeout=2)
        res.returncode = proc.returncode
        res.stderr_tail = list(tail)
        for s in (proc.stdin, proc.stdout, proc.stderr):
            try:
                s.close()
            except (OSError, ValueError):
                pass
    if res.error is not None:
        res.document = None
    return res
