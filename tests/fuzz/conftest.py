"""Property-based tests (Hypothesis) for the code that untrusted input reaches: workspace, pack, plugin and server
config files, document and path names, MCP tool arguments, and the Markdown-to-HTML converter.

Each test's examples are bounded so the whole folder runs in well under a minute. `HYPOTHESIS_PROFILE=deep` runs ten
times as many examples, for a longer hunt on a developer's machine.
"""
import os

from hypothesis import HealthCheck, settings

_COMMON = {
    "deadline": None,           # CI runners are slow and uneven: a time limit per example would only make flakes
    "database": None,           # no .hypothesis folder in the checkout
    "suppress_health_check": [HealthCheck.function_scoped_fixture, HealthCheck.too_slow, HealthCheck.data_too_large],
    "print_blob": True,         # a failure prints the line that replays it (@reproduce_failure)
}
settings.register_profile("default", max_examples=120, **_COMMON)
settings.register_profile("deep", max_examples=1200, **_COMMON)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))
