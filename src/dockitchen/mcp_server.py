"""`dockitchen mcp`: an MCP server on stdio (Step 2.4, Design call 4), written by hand: JSON-RPC 2.0, one message per
line, no dependency beyond the standard library.

Methods: `initialize`, `ping`, `tools/list`, `tools/call`; notifications (no `id`) get no answer. The tools are in
`mcp_tools`: each runs the CLI in a child process, and the step-making ones start background jobs. stdout carries the
protocol and nothing else: this process's own prints go to stderr while it serves, and a tool's child process never
writes to it. The workspace is resolved once at start; outside any workspace the server still starts and lists its
tools, and every tool answers `isError` with "no workspace: <why>".
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from dockitchen import __version__, jobs, mcp_tools

MAX_LINE = 16 * 1024 * 1024    # bytes in one message line before its newline (the newline not counted); a longer
                               # line is refused (-32700) and skipped. An add_image call carries up to 10 MB of image
                               # as base64 (13.4 MB), as the app's 14 MB body limit allows
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "DocKitchen: replayable documents in this workspace. Start with list_documents or list_templates. Tools that "
    "make steps (draft, run_step, review, apply_points, make_image; branch, loop and replay with yes: true) start a "
    "background job and return its id at once: call job_status until it says done or failed, then job_result for "
    "the step it made. branch, loop and replay with yes: false only show the plan and its model calls: show it and "
    "ask before running it. Arguments are data: names must match their patterns, and free text (instructions, review "
    "points, comment bodies) is passed through files. add_image puts in an image you have (base64 data or an https "
    "url) at once; make_image has the document's image maker draw one, up to its max_calls model calls; remove_image "
    "takes one out.")

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603


@dataclass
class Context:
    root: Path | None           # the workspace root, None when there is none
    error: str | None = None    # why there is no workspace


def _log(message: str) -> None:
    print(f"dockitchen mcp: {message}", file=sys.stderr, flush=True)


def _reply(msg_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _fail(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _call(params, msg_id, ctx: Context) -> dict:
    if not isinstance(params, dict) or not isinstance(params.get("name"), str):
        return _fail(msg_id, INVALID_PARAMS, "tools/call needs params.name")
    name, arguments = params["name"], params.get("arguments")
    if name not in mcp_tools.TOOLS:
        return _fail(msg_id, INVALID_PARAMS, f"unknown tool: {name}")
    if arguments is not None and not isinstance(arguments, dict):
        return _fail(msg_id, INVALID_PARAMS, "tools/call params.arguments must be an object")
    if ctx.root is None:
        return _reply(msg_id, mcp_tools.result({"error": f"no workspace: {ctx.error}", "code": 2}))
    return _reply(msg_id, mcp_tools.call(name, arguments or {}, ctx.root))


def handle(msg: dict, ctx: Context) -> dict | None:
    """The answer to one message, or None for a notification (or a response the client sent)."""
    if not isinstance(msg, dict):
        return _fail(None, INVALID_REQUEST, "a message must be a JSON object")
    has_id, msg_id, method = "id" in msg, msg.get("id"), msg.get("method")
    if method is None and ("result" in msg or "error" in msg):
        return None                                     # a response to a request we never send
    if not has_id and isinstance(method, str):
        return None                                     # a notification: nothing to answer
    if msg.get("jsonrpc") != "2.0" or not isinstance(method, str) or not isinstance(msg_id, (str, int)) \
            or isinstance(msg_id, bool):
        return _fail(msg_id if isinstance(msg_id, (str, int)) and not isinstance(msg_id, bool) else None,
                     INVALID_REQUEST, "not a JSON-RPC 2.0 request")
    params = msg.get("params")
    if method == "initialize":
        asked = params.get("protocolVersion") if isinstance(params, dict) else None
        return _reply(msg_id, {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "dockitchen", "version": __version__},
            "instructions": INSTRUCTIONS})
    if method == "ping":
        return _reply(msg_id, {})
    if method == "tools/list":
        return _reply(msg_id, {"tools": mcp_tools.listing()})
    if method == "tools/call":
        return _call(params, msg_id, ctx)
    return _fail(msg_id, METHOD_NOT_FOUND, f"method not found: {method}")


def _answer(line: str, ctx: Context) -> dict | None:
    try:
        msg = json.loads(line)
    except ValueError:
        return _fail(None, PARSE_ERROR, "parse error: a line must hold one JSON object")
    if isinstance(msg, list):
        return _fail(None, INVALID_REQUEST, "batches are not supported: send one JSON object per line")
    try:
        return handle(msg, ctx)
    except Exception as e:  # noqa: BLE001 - one bad request must not stop the server
        _log(f"internal error: {type(e).__name__}: {e}")
        traceback.print_exc(file=sys.stderr)
        msg_id = msg.get("id") if isinstance(msg, dict) else None
        return _fail(msg_id if isinstance(msg_id, (str, int)) else None, INTERNAL_ERROR,
                     f"internal error: {type(e).__name__}")


def _lines(stdin):
    """The lines of `stdin` as text, read as bytes (its `buffer` when it has one) and decoded one by one: a line that
    is not UTF-8 or is longer than MAX_LINE gives an error string (`_BAD`) instead, and the next line is read."""
    raw = getattr(stdin, "buffer", stdin)
    while True:
        line = raw.readline(MAX_LINE + 1)
        if not line:
            return
        if len(line) > MAX_LINE and not line.endswith(b"\n" if isinstance(line, bytes) else "\n"):
            while True:                     # skip the rest of the long line
                rest = raw.readline(MAX_LINE)
                if not rest or rest.endswith(b"\n" if isinstance(rest, bytes) else "\n"):
                    break
            yield _BAD(f"a line is longer than {MAX_LINE} bytes")
            continue
        if isinstance(line, bytes):
            try:
                line = line.decode("utf-8")
            except UnicodeDecodeError:
                yield _BAD("a line is not UTF-8")
                continue
        yield line


class _BAD(str):
    """A line that could not be read: the reason."""


def serve(stdin: TextIO, stdout: TextIO, ctx: Context | None = None) -> int:
    """Answer one JSON message per line of `stdin` on `stdout` until EOF (then 0). Anything else this process prints
    while it serves goes to stderr."""
    ctx = ctx if ctx is not None else Context(root=None, error="the server was started without one")
    saved = sys.stdout
    sys.stdout = sys.stderr
    try:
        for line in _lines(stdin):
            jobs.reap()
            if isinstance(line, _BAD):
                answer = _fail(None, PARSE_ERROR, f"parse error: {line}")
            elif not line.strip():
                continue
            else:
                answer = _answer(line, ctx)
            if answer is not None:
                stdout.write(json.dumps(answer) + "\n")
                stdout.flush()
        return 0
    finally:
        sys.stdout = saved


def _context() -> Context:
    from dockitchen import workspace
    try:
        root = workspace.workspace_root()
        workspace.check_requires(workspace.settings(root), __version__)
    except workspace.WorkspaceError as e:
        return Context(root=None, error=str(e))
    return Context(root=root)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen mcp", description="Serve the workspace's documents to an MCP "
                                 "client (an AI agent or editor) on stdin/stdout: JSON-RPC 2.0, one message per line.")
    ap.parse_args(argv)
    ctx = _context()
    if ctx.root is None:
        _log(f"no workspace ({ctx.error}); every tool will say so")
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    except (AttributeError, ValueError):
        pass
    return serve(sys.stdin, sys.stdout, ctx)
