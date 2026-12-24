from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from dockitchen import portable
from dockitchen.backends import env as _env

from . import BackendError, Completion, contract_completion, limits

TIMEOUT_S = 600
WEB_TIMEOUT_S = 1800         # a reviewer looking claims up makes many searches in one call
WEB_TOOLS = "WebSearch,WebFetch"
SETTING_SOURCES = ""
MIN_CLAUDE = (2, 1, 0)
NOT_FOUND = "claude not on PATH; install Claude Code or pick another backend (dockitchen connect model)"


def _limit(name: str, *texts: str) -> None:
    """Raise UsageLimitError when what claude printed (a limit comes on stdout as the JSON result, or on stderr)
    says its plan limit is reached."""
    now = datetime.now().astimezone()
    for t in texts:
        found = limits.detect(name, _plain(t), now)
        if found:
            raise found


def _plain(t: str) -> str:
    """A JSON result's `result` text when `t` is one, else `t`."""
    try:
        obj = json.loads(t)
    except ValueError:
        return t
    return str(obj.get("result", t)) if isinstance(obj, dict) else t


class ClaudeCLI:
    name = "claude-cli"
    web = True

    def check(self) -> tuple[str, str]:
        """`claude --version` prints `2.1.346 (Claude Code)`. Skipped when claude is not on PATH (Ruling T9a: doctor
        then exits 0); failed when it is broken or older than MIN_CLAUDE."""
        need = ".".join(map(str, MIN_CLAUDE))
        if shutil.which("claude") is None:
            return "skipped", NOT_FOUND
        try:
            proc = subprocess.run([portable.exe("claude"), "--version"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            return "failed", f"claude --version: {e}"
        m = re.match(r"\s*(\d+(?:\.\d+)*)", proc.stdout)
        if proc.returncode != 0 or not m:
            return "failed", f"claude --version gave {proc.stdout.strip()[:80] or proc.stderr.strip()[:80]!r}"
        version = m.group(1)
        parts = tuple(int(x) for x in version.split("."))
        if parts + (0,) * (len(MIN_CLAUDE) - len(parts)) < MIN_CLAUDE:
            return "failed", f"claude {version} is older than {need}; update Claude Code"
        return "ok", version

    def complete(self, system: str, user: str, model: str,
                 read_dirs: list[str] | None = None, web: bool = False) -> Completion:
        canned = contract_completion(model)
        if canned is not None:
            return canned
        # No tools by default. A design review gets Read only, scoped to the image
        # folders it was handed, so it can look at the pictures and nothing else. A reviewer
        # with a `web: true` line gets web search and page reading, and no files or shell.
        names = ",".join((["Read"] if read_dirs else []) + ([WEB_TOOLS] if web else []))
        tools = ["--tools", names, "--allowedTools", names] if names else ["--tools", ""]
        timeout = WEB_TIMEOUT_S if web else TIMEOUT_S
        cmd = ["claude", "-p", "--model", model, "--system-prompt", system,
               "--output-format", "json", "--no-session-persistence", *tools,
               "--strict-mcp-config", "--disable-slash-commands",
               "--setting-sources", SETTING_SOURCES]
        for d in read_dirs or []:
            cmd += ["--add-dir", d]
        try:
            # Fresh empty cwd: no CLAUDE.md, project memory or skills get loaded.
            with tempfile.TemporaryDirectory(prefix="writer-claude-") as cwd:
                proc = subprocess.run(_argv(cmd, cwd), input=user, capture_output=True, text=True,
                                      timeout=timeout, cwd=cwd, env=_env.backend_env(self.name))
        except subprocess.TimeoutExpired as e:
            raise BackendError(f"claude -p timed out after {timeout}s") from e
        except OSError as e:
            raise BackendError(f"could not run claude: {e}; install Claude Code or pick another backend "
                               "(dockitchen connect model)", stderr=str(e)) from e
        if proc.returncode != 0:
            text = proc.stderr or proc.stdout
            _limit(self.name, proc.stderr, proc.stdout)
            raise BackendError(f"claude -p failed (exit {proc.returncode}): {_why(proc.stdout, proc.stderr)}",
                               stderr=text)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise BackendError(f"claude -p returned non-JSON output: {proc.stdout[:200]!r}",
                               stderr=proc.stderr) from e
        if data.get("is_error"):
            _limit(self.name, str(data.get("result", "")))
            raise BackendError(f"claude -p error: {data.get('result', '')}",
                               stderr=str(data.get("result", "")))
        usage = data.get("usage") or {}
        input_tokens = (usage.get("input_tokens", 0)
                        + usage.get("cache_creation_input_tokens", 0)
                        + usage.get("cache_read_input_tokens", 0))
        used = data.get("modelUsage") or {}
        return Completion(
            text=data.get("result", ""),
            model=next(iter(used), model),
            input_tokens=input_tokens,
            output_tokens=usage.get("output_tokens", 0),
            duration_s=data.get("duration_ms", 0) / 1000,
            command=cmd,
            turns=data.get("num_turns") if isinstance(data.get("num_turns"), int) else None,
        )


def _argv(cmd: list[str], cwd: str) -> list[str]:
    """`cmd` to run, its program by full path. On Windows an npm install's `claude` is `claude.cmd`, which cmd.exe
    runs: it cuts an argument at its first line break and reads `%`, `^` and quotes in it, so a system prompt (many
    lines) goes in a file in `cwd` (`--system-prompt-file`) instead."""
    prog = portable.exe(cmd[0])
    args = list(cmd[1:])
    if portable.WINDOWS and prog.lower().endswith((".cmd", ".bat")) and "--system-prompt" in args:
        i = args.index("--system-prompt")
        f = Path(cwd) / "system-prompt.md"
        f.write_text(args[i + 1], encoding="utf-8")
        args[i:i + 2] = ["--system-prompt-file", str(f)]
    return [prog, *args]


def _why(stdout: str, stderr: str) -> str:
    """A failed `claude -p`'s reason, short (D1a): with --output-format json it prints a result object whose `result`
    and `api_error_status` say what went wrong (a refused token: 401 and "Invalid API key"), where the whole object is
    kilobytes of usage counters. Anything that is not such an object is passed on as it was."""
    for text in (stdout, stderr):
        try:
            data = json.loads((text or "").strip())
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        parts = [str(data.get("result") or "").strip(), str(data.get("error") or "").strip()]
        msg = " ".join(p for p in parts if p) or str(data.get("terminal_reason") or "").strip()
        status = data.get("api_error_status")
        if msg or status:
            return (msg or "the API answered with an error") + (f" (HTTP {status})" if status else "")
    return (stderr or stdout or "").strip()
