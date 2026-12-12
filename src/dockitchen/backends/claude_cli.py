from __future__ import annotations

import json
import subprocess
import tempfile

from . import BackendError, Completion

TIMEOUT_S = 600
SETTING_SOURCES = ""


class ClaudeCLI:
    name = "claude-cli"

    def complete(self, system: str, user: str, model: str,
                 read_dirs: list[str] | None = None) -> Completion:
        # No tools by default. A design review gets Read only, scoped to the image
        # folders it was handed, so it can look at the pictures and nothing else.
        tools = ["--tools", "Read", "--allowedTools", "Read"] if read_dirs else ["--tools", ""]
        cmd = ["claude", "-p", "--model", model, "--system-prompt", system,
               "--output-format", "json", "--no-session-persistence", *tools,
               "--strict-mcp-config", "--disable-slash-commands",
               "--setting-sources", SETTING_SOURCES]
        for d in read_dirs or []:
            cmd += ["--add-dir", d]
        try:
            # Fresh empty cwd: no CLAUDE.md, project memory or skills get loaded.
            with tempfile.TemporaryDirectory(prefix="writer-claude-") as cwd:
                proc = subprocess.run(cmd, input=user, capture_output=True, text=True,
                                      timeout=TIMEOUT_S, cwd=cwd)
        except subprocess.TimeoutExpired as e:
            raise BackendError(f"claude -p timed out after {TIMEOUT_S}s") from e
        except OSError as e:
            raise BackendError(f"could not run claude: {e}", stderr=str(e)) from e
        if proc.returncode != 0:
            text = proc.stderr or proc.stdout
            raise BackendError(f"claude -p failed (exit {proc.returncode}): {text.strip()}",
                               stderr=text)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise BackendError(f"claude -p returned non-JSON output: {proc.stdout[:200]!r}",
                               stderr=proc.stderr) from e
        if data.get("is_error"):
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
        )
