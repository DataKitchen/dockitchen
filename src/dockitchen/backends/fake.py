from __future__ import annotations

from typing import Callable

from . import BackendError, Completion, contract_completion


class FakeBackend:
    name = "fake"

    def __init__(self, responses: list[str] | Callable[[str, str, str], str]):
        self._responses = list(responses) if not callable(responses) else responses
        self.calls: list[tuple[str, str, str]] = []

    def check(self) -> tuple[str, str]:
        return "ok", "test backend"

    def complete(self, system: str, user: str, model: str, read_dirs=None) -> Completion:
        canned = contract_completion(model)
        if canned is not None:
            return canned
        self.calls.append((system, user, model))
        if callable(self._responses):
            text = self._responses(system, user, model)
        elif self._responses:
            text = self._responses.pop(0)
        else:
            raise BackendError("fake backend ran out of responses")
        return Completion(text=text, model=model, input_tokens=0, output_tokens=0,
                          duration_s=0, command=["fake"])
