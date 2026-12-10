"""Model backends. Every model call goes through `claude -p`; tests use FakeBackend."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    duration_s: float
    command: list[str] = field(default_factory=list)


class BackendError(Exception):
    def __init__(self, message: str, stderr: str = ""):
        super().__init__(message)
        self.stderr = stderr


class Backend(Protocol):
    # read_dirs: directories the model may open files in with a read-only Read tool
    # (a design review looking at the document's images). None means no tools at all.
    def complete(self, system: str, user: str, model: str,
                 read_dirs: list[str] | None = None) -> Completion: ...


def get_backend(name: str | None = None) -> Backend:
    if name is None:
        name = os.environ.get("WRITER_BACKEND", "claude_cli")
    if name == "claude_cli":
        from .claude_cli import ClaudeCLI
        return ClaudeCLI()
    if name == "fake":
        from .fake import FakeBackend
        path = os.environ.get("WRITER_FAKE_RESPONSES")
        if not path:
            raise ValueError("fake backend needs WRITER_FAKE_RESPONSES (a JSON list file)")
        with open(path, encoding="utf-8") as f:
            return FakeBackend(json.load(f))
    raise ValueError(f"unknown backend: {name!r}")
