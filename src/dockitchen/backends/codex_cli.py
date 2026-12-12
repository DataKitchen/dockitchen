"""The `codex-cli` backend: `codex exec` in a fresh temp dir. Flags are from the Codex CLI docs."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import BackendError, Completion

TIMEOUT_S = 600


class CodexCLI:
    name = "codex-cli"

    def check(self) -> tuple[str, str]:
        if shutil.which("codex") is None:
            return "skipped", "codex not on PATH"
        try:
            proc = subprocess.run(["codex", "--version"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            return "failed", f"codex --version: {e}"
        if proc.returncode != 0:
            return "failed", f"codex --version exited {proc.returncode}"
        return "ok", proc.stdout.strip() or "codex found"

    def complete(self, system: str, user: str, model: str,
                 read_dirs: list[str] | None = None) -> Completion:
        if read_dirs:
            raise BackendError("codex-cli backend can't read files; use claude-cli or anthropic "
                               "for reviewers that see images")
        start = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="writer-codex-") as cwd:
            last = Path(cwd) / "last.md"
            cmd = ["codex", "exec", "--model", model, "--sandbox", "read-only", "--skip-git-repo-check",
                   "--output-last-message", str(last), "-"]
            try:
                proc = subprocess.run(cmd, input=f"{system}\n\n---\n\n{user}", capture_output=True,
                                      text=True, timeout=TIMEOUT_S, cwd=cwd)
            except subprocess.TimeoutExpired as e:
                raise BackendError(f"codex exec timed out after {TIMEOUT_S}s") from e
            except OSError as e:
                raise BackendError(f"could not run codex: {e}", stderr=str(e)) from e
            if proc.returncode != 0:
                text = proc.stderr or proc.stdout
                raise BackendError(f"codex exec failed (exit {proc.returncode}): {text.strip()[-2000:]}",
                                   stderr=text)
            if not last.is_file():
                raise BackendError("codex exec wrote no last message", stderr=proc.stderr)
            text = last.read_text(encoding="utf-8")
        return Completion(text=text, model=model, input_tokens=0, output_tokens=0,
                          duration_s=time.monotonic() - start, command=cmd)
