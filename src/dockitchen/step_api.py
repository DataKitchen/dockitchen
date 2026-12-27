"""Write a DocKitchen step as a program: `step_api.run(fn)`. Standard library only, so a plugin may copy this file.

A step is a subprocess that speaks JSON lines (one object per line) with the engine. The engine writes a `job` line to
the step's stdin; the step writes `log`, `model`, `asset`, `review` and `variant` lines to stdout, then exactly one
`result` or `error` line. A `model` line asks the engine for a model call; the engine answers `model_result` or
`model_error` on stdin. The messages are published as JSON Schema in dockitchen/plugins/schemas/step-message.schema.json
(the engine side is dockitchen/engine/step_host.py). No stability promise before 1.0: API_VERSION is 1.

    from dockitchen import step_api

    def shout(doc: str, ctx: step_api.StepContext) -> str:
        ctx.log("shouting")
        return doc.upper()

    if __name__ == "__main__":
        step_api.run(shout)

While `fn` runs, `print()` goes to stderr, so a stray print cannot break the protocol. The engine keeps the last 40
lines of stderr and shows them when the step fails.
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Callable, Optional, TextIO

API_VERSION = 1


class Refused(ValueError):
    """Raise it from a step to refuse the job on purpose (it needs a target, a param or a source the job lacks): the
    engine shows the message as the step's error. Any other exception, or returning anything but the text, is a crash:
    its error line says `crash: true`, so `dockitchen plugin check` fails it."""


class ModelCallError(RuntimeError):
    """The engine could not make a model call this step asked for (`model_error`)."""


class StepContext:
    """What a step gets besides the document's text."""

    def __init__(self, job: dict, out: TextIO, inp: TextIO):
        self.params: dict = dict(job.get("params") or {})
        self.sources: dict[str, str] = dict(job.get("sources") or {})    # name -> absolute path
        self.target: Optional[str] = job.get("target")
        self.note: str = job.get("note") or ""
        self.run_dir: str = job.get("run_dir") or os.getcwd()
        self.doc_root: Optional[str] = job.get("doc_root")
        self._secrets = set(job.get("secrets") or [])
        self._out, self._in = out, inp
        self._next_id = 0

    def _send(self, msg: dict) -> None:
        self._out.write(json.dumps(msg) + "\n")
        self._out.flush()

    def log(self, msg: str) -> None:
        self._send({"type": "log", "message": str(msg)})

    def secret(self, name: str) -> str:
        """A secret the step's manifest declares, from the environment the engine gave it. KeyError otherwise."""
        if name not in self._secrets:
            raise KeyError(f"{name} is not a declared secret of this step (add it to the manifest's secrets:)")
        value = os.environ.get(name)
        if not value:
            raise KeyError(f"{name} is declared but not set (set it in the environment or the OS keychain)")
        return value

    def model(self, system: str, user: str, role: str = "writer", model: Optional[str] = None) -> str:
        """A model call through the engine (it picks the backend, records the call, and owns the keys)."""
        self._next_id += 1
        msg = {"type": "model", "id": self._next_id, "role": role, "system": system, "user": user}
        if model:
            msg["model"] = model
        self._send(msg)
        line = self._in.readline()
        if not line:
            raise ModelCallError("the engine closed the connection")
        reply = json.loads(line)
        if reply.get("id") != self._next_id:
            raise ModelCallError(f"the engine answered call {reply.get('id')}, expected {self._next_id}")
        if reply.get("type") == "model_error":
            raise ModelCallError(str(reply.get("error")))
        return str(reply.get("text", ""))

    def add_asset(self, path: str) -> None:
        """Record a file the step made, as a path relative to run_dir."""
        self._send({"type": "asset", "path": str(path)})

    def review(self, findings: dict) -> None:
        """Findings in the findings contract: {reviewer, verdict, findings: [{target, severity, quote, issue,
        suggestion}]}."""
        self._send({"type": "review", "findings": findings})

    def variant(self, name: str, text: str) -> None:
        """Another version of the document, kept as variants/<name>.md in the run."""
        self._send({"type": "variant", "name": name, "document": text})


def run(fn: Callable[[str, StepContext], str]) -> None:
    """Read the job from stdin, call fn(document text, ctx), send the result (or the error) and exit."""
    out, inp = sys.stdout, sys.stdin
    line = inp.readline()
    try:
        job = json.loads(line)
    except ValueError:
        job = None
    if not isinstance(job, dict) or job.get("type") != "job":
        out.write(json.dumps({"type": "error", "message": "the first line on stdin was not a job"}) + "\n")
        out.flush()
        sys.exit(2)
    if job.get("api_version") != API_VERSION:
        out.write(json.dumps({"type": "error", "message": f"api_version {job.get('api_version')!r} is not "
                                                          f"supported; this step runs api_version {API_VERSION}"}) + "\n")
        out.flush()
        sys.exit(2)
    ctx = StepContext(job, out, inp)
    sys.stdout = sys.stderr          # a stray print() must not reach the protocol channel
    try:
        text = fn(job.get("document") or "", ctx)
    except Refused as e:            # the step's own refusal: its message, no traceback
        ctx._send({"type": "error", "message": str(e)})
        sys.exit(1)
    except Exception as e:  # noqa: BLE001 - every failure is reported to the engine, marked as a crash
        traceback.print_exc()
        ctx._send({"type": "error", "message": f"{type(e).__name__}: {e}", "crash": True})
        sys.exit(1)
    finally:
        sys.stdout = out
    if not isinstance(text, str):
        ctx._send({"type": "error", "message": f"the step returned {type(text).__name__}, not the document's text",
                   "crash": True})
        sys.exit(1)
    ctx._send({"type": "result", "document": text})
