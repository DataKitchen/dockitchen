"""`--json` on every command (Step 2.4, Design calls 1 and 2): with the flag, stdout carries exactly one JSON object.

A command whose `--json` output was there before 2.4 (NATIVE) prints its own shape, byte for byte as before. Every
other command prints the envelope `{"code", "lines", "warnings", ...its own keys}`: `lines` is the text it would
have printed, one string per line; `warnings` what it passed to warn(); its keys what it passed to put(). A command
that ends with exit code 2 (bad input, outside a workspace, a usage error, a crash) prints the error object
`{"error": "<one sentence>", "code": 2}` instead. While the command runs, Python's `sys.stdout` is captured and file
descriptor 1 points at stderr, so whatever a child process (git, a step, a plugin) writes goes to stderr. Each
shape's JSON Schema is `schemas/json/<command>.json` (spaces as dashes), the error object's `schemas/json/error.json`.
On exit 2 the whole error text (`error: <text>`, every line of it) also goes to stderr, after what the command printed:
the object keeps one sentence, a caller that records the cause reads stderr.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import traceback
from typing import Callable

# The commands that printed JSON before 2.4: their shapes stay byte-compatible. `publish` only with `--pending`;
# `publish-queue process` always prints JSON, so the flag is dropped and nothing is captured.
NATIVE = frozenset({"workspace", "workspace list", "plugins", "org status", "template list", "template show",
                    "check-replay", "test", "example suggest", "publish", "publish-queue process"})
# Never wrapped: `hook` must stay silent for Claude Code, `job run` is the internal worker of a background job (its
# output goes to the job's files). `app` and `mcp` are retired (Task 25): they print their replacement and exit 2,
# with or without --json.
# serve and start (0.5.3): a long-running server (start runs serve as its child), no JSON result
EXCLUDED = frozenset({"hook", "mcp", "job run", "app", "serve", "start"})
# Commands whose name has two words: `<group> <subcommand>`.
GROUPS = {"template", "example", "workspace", "org", "site", "publish-queue", "plugin", "connect", "locks", "comment",
          "job", "trust", "pack"}
FLAG = "--json"
HELP = ("-h", "--help")
MAX_ERROR = 300

_state: dict | None = None      # {"fields": {...}, "warnings": [...]} while a command runs under --json


class UsageError(Exception):
    """argparse's error() under --json: a usage error becomes the error object instead of exiting."""


def _before_dashdash(argv: list[str]) -> list[str]:
    return argv[:argv.index("--")] if "--" in argv else argv


def command_name(argv: list[str]) -> str:
    """The command `argv` runs (the global flags already taken out): `status`, `template show`; "" for none."""
    head = _before_dashdash(argv)
    if not head or head[0].startswith("-"):
        return ""
    if head[0] in GROUPS and len(head) > 1 and not head[1].startswith("-"):
        return f"{head[0]} {head[1]}"
    return head[0]


def _native(argv: list[str]) -> bool:
    """Does `argv` (its --json kept or taken out) print a shape that was there before 2.4?"""
    head = _before_dashdash(argv)
    name = command_name(argv)
    if name not in NATIVE or any(h in head for h in HELP):     # help is text: it goes into the envelope
        return False
    return name != "publish" or "--pending" in head


def take_json_flag(argv: list[str]) -> tuple[bool, list[str]]:
    """Take `--json` out of argv wherever it stands before `--`. A native command gets it back (at the end, before
    `--`) to print its own shape; `publish-queue process` prints JSON anyway and gets nothing. An excluded command
    keeps argv as it is."""
    head = _before_dashdash(argv)
    if FLAG not in head:
        return False, argv
    rest = argv[len(head):]
    out = [a for a in head if a != FLAG]
    name = command_name(out)
    if name in EXCLUDED:
        return False, argv
    if _native(out) and name != "publish-queue process":
        out.append(FLAG)
    return True, out + rest


def active() -> bool:
    """Is a command running under --json?"""
    return _state is not None


def put(**fields) -> None:
    """Add keys to the command's JSON object (nothing when not under --json)."""
    if _state is not None:
        _state["fields"].update(fields)


def warn(text: str) -> None:
    """`warning: <text>` on stderr, and under --json into the object's `warnings`."""
    print(f"warning: {text}", file=sys.stderr)
    if _state is not None:
        _state["warnings"].append(text)


_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.I)


def scrub(text: str) -> str:
    """Every URL in `text` as messages show one (publishers/webhook.shown): no user part, query or fragment, where
    a token can sit."""
    from dockitchen.publishers.webhook import shown
    return _URL.sub(lambda m: shown(m.group(0)) or m.group(0).split("://", 1)[0] + "://", text)


def error_message(text: str, command: str) -> str:
    """The error object's sentence: the first line of `text`, whitespace collapsed, URLs scrubbed, at most MAX_ERROR
    characters; `<command> failed` when there is no text."""
    first = next((ln for ln in str(text).splitlines() if ln.strip()), "")
    msg = scrub(re.sub(r"\s+", " ", first).strip())
    if not msg:
        return f"{command or 'dockitchen'} failed"
    return msg if len(msg) <= MAX_ERROR else msg[:MAX_ERROR - 1].rstrip() + "…"


class _Capture(io.StringIO):
    """sys.stdout while a command runs: Python-level prints land here. A child handed sys.stdout gets descriptor 1,
    which points at stderr for the command's duration."""

    def fileno(self) -> int:
        return 1

    def isatty(self) -> bool:
        return False


def _usage_error(self: argparse.ArgumentParser, message: str):
    self.print_usage(sys.stderr)
    raise UsageError(message)


class _Tee:
    """sys.stderr while a command runs: what Python code writes still goes to stderr, and is kept, so a command that
    says why it failed on stderr and returns 2 gives that reason to the error object."""

    def __init__(self, real):
        self._real, self.text = real, []

    def write(self, s: str) -> int:
        self.text.append(s)
        return self._real.write(s)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _last_error_line(text: str) -> str:
    """The last `error: ...` line a command printed (the engine prints its bad-input line that way), else the last
    `<word> error: ...` line (status's `graph error: ...`), whole."""
    lines = text.splitlines()
    for ln in reversed(lines):
        if ln.startswith("error: "):
            return ln[len("error: "):]
    for ln in reversed(lines):
        if re.match(r"\w+ error: ", ln):
            return ln
    return ""


def _returned_2_reason(err: str, out: str) -> str:
    """Why a command that returned 2 without raising failed: the last line it wrote to stderr (not a warning), its
    `error:` prefix taken off; else its stdout's error line; else its last stdout line; "" for none."""
    for ln in reversed(err.splitlines()):
        if ln.strip() and not ln.startswith("warning: "):
            return ln[len("error: "):] if ln.startswith("error: ") else ln
    return _last_error_line(out) or next((ln for ln in reversed(out.splitlines()) if ln.strip()), "")


def _refusal(e: Exception) -> bool:
    """Bad input, no workspace, a git sync that failed: said in one line, no traceback. Imported here, after the
    command ran: importing the engine up front registers the bundled backends, which `plugins` would then list."""
    from dockitchen import gitsync
    from dockitchen.engine.cli import BadInput
    from dockitchen.workspace import WorkspaceError
    return isinstance(e, (BadInput, WorkspaceError, gitsync.SyncError))


def _point_fd1_at_stderr():
    """Point descriptor 1 at stderr; the saved descriptor to put back, or None when that cannot be done (no
    descriptor 1 or 2, a sandbox that refuses dup): then the command runs without the redirect."""
    saved_fd = None
    try:
        saved_fd = os.dup(1)
        os.dup2(2, 1)
        return saved_fd
    except OSError:
        if saved_fd is not None:
            try:
                os.close(saved_fd)
            except OSError:
                pass
        return None


def run(argv: list[str], fn: Callable[[list[str]], int]) -> int:
    """Run `fn(argv)` under --json and print its one JSON object; return its exit code. It swaps the process's
    sys.stdout, sys.stderr, argparse's error hook and descriptor 1 for the command's duration: call it from the main
    thread only, never from threads (two at once would capture each other's output)."""
    global _state
    name, native = command_name(argv), _native(argv)
    out = sys.stdout
    out.flush()
    sys.stderr.flush()
    saved_fd = _point_fd1_at_stderr()
    buf = _Capture()
    sys.stdout = buf
    err_out = sys.stderr
    tee = sys.stderr = _Tee(err_out)
    saved_error = argparse.ArgumentParser.error
    argparse.ArgumentParser.error = _usage_error
    outer = _state                          # a command that runs another in process under --json (github-action)
    _state = state = {"fields": {}, "warnings": []}
    code, error, limit = 0, None, None
    try:
        try:
            code = fn(argv)
            code = 0 if code is None else int(code)
        except UsageError as e:
            error = str(e)
        except SystemExit as e:             # --help and --version exit 0; a text is a refusal
            if e.code is None or isinstance(e.code, int):
                code = e.code or 0
            else:
                error = str(e.code)
        except KeyboardInterrupt:
            error = "interrupted"
        except Exception as e:  # noqa: BLE001 - a refusal is one line; a crash adds its traceback on stderr
            if getattr(e, "exit_code", None) == 75 and hasattr(e, "as_object"):    # backends.limits.UsageLimitError
                limit = e.as_object()
            else:
                try:
                    refused = _refusal(e)
                except Exception:  # noqa: BLE001 - deciding failed (an import that breaks): a crash, object still printed
                    refused = False
                if refused:
                    error = str(e)
                else:
                    traceback.print_exc()
                    error = f"{type(e).__name__}: {e}"
    finally:
        argparse.ArgumentParser.error = saved_error
        _state = outer
        sys.stdout = out
        sys.stderr = err_out
        sys.stderr.flush()
        if saved_fd is not None:
            os.dup2(saved_fd, 1)
            os.close(saved_fd)
    text = buf.getvalue()
    if limit is not None:                   # a usage limit: exit 75, its own object, never turned into 2
        if text:
            sys.stderr.write(text if text.endswith("\n") else text + "\n")
        sys.stderr.write(f"error: {limit['error']}\n")
        sys.stderr.flush()
        out.write(json.dumps(limit) + "\n")
        out.flush()
        return limit["code"]
    if error is not None:
        code = 2
    if native and error is None:            # its own shape, as it printed it
        out.write(text)
        out.flush()
        return code
    if code == 2:
        if text:                            # the human text is not lost: it goes to stderr
            sys.stderr.write(text if text.endswith("\n") else text + "\n")
        if error:                           # so is the whole error, which the object shortens to one sentence
            sys.stderr.write(f"error: {error}" if str(error).endswith("\n") else f"error: {error}\n")
        sys.stderr.flush()
        obj = {"error": error_message(error if error else _returned_2_reason("".join(tee.text), text), name),
               "code": 2}
    else:
        obj = {"code": code, "lines": text.splitlines(), "warnings": list(state["warnings"]),
               **{k: v for k, v in state["fields"].items() if k not in ("code", "lines", "warnings")}}
    out.write(json.dumps(obj) + "\n")
    out.flush()
    return code
