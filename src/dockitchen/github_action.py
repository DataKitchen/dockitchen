"""`dockitchen github-action <mode>`: the logic behind action.yml (Step 2.3, Task 10; Design calls 4 and 8).

The composite action installs dockitchen and calls this once. Modes: `test` (every template's tests, the result table
in the job summary), `publish` (process pending publish requests, one line each plus a summary table) and `ci`
(regenerate documents whose repo files changed and open a pull request). The exit code is the command's. Nothing here
prints an environment value: the model keys and GITHUB_TOKEN reach the commands only through the environment."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence

MODES = ("test", "publish", "ci")
ZERO_SHA = "0" * 40
COLUMNS = ("file", "doc", "target", "status", "step", "path", "error")


def _set_git_identity(env: Mapping[str, str]) -> None:
    """The repo-local git identity for the commits the commands make (never --global); quietly skipped outside a repo."""
    for key, var in (("user.name", "DOCKITCHEN_GIT_NAME"), ("user.email", "DOCKITCHEN_GIT_EMAIL")):
        if env.get(var):
            subprocess.run(["git", "config", "--local", key, env[var]], capture_output=True)


def _before(env: Mapping[str, str]) -> str:
    """The push event's `before` sha when it is a real commit, else HEAD~1 (a pull request, a first push, no event)."""
    try:
        with open(env["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            before = json.load(f).get("before")
    except (KeyError, OSError, ValueError, AttributeError):
        return "HEAD~1"
    return before if isinstance(before, str) and before.strip("0") else "HEAD~1"


def _has_commit(ref: str) -> bool:
    """False only when git is there, we are in a repo, and it does not know the ref (a shallow checkout)."""
    try:
        p = subprocess.run(["git", "rev-parse", "--verify", "-q", ref + "^{commit}"], capture_output=True)
    except OSError:
        return True
    return p.returncode == 0 or subprocess.run(["git", "rev-parse", "--git-dir"], capture_output=True).returncode != 0


def _detached() -> bool:
    return subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], capture_output=True).returncode != 0


def _summary(env: Mapping[str, str], text: str) -> None:
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)


def _cell(value) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def _table(results: list[dict]) -> str:
    head = ["document" if c == "doc" else c for c in COLUMNS]
    rows = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    rows += ["| " + " | ".join(_cell(r.get(c)) for c in COLUMNS) + " |" for r in results]
    return "### DocKitchen publish\n\n" + "\n".join(rows) + "\n"


def _publish(argv: list[str], env: Mapping[str, str]) -> int:
    from dockitchen import cli
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = cli.main(["publish", "--pending", "--json", *argv]) or 0
    except BaseException:
        sys.stdout.write(buf.getvalue())              # keep what the command printed before it failed
        raise
    lines = buf.getvalue().splitlines()
    results: list[dict] = []
    for i in range(len(lines) - 1, -1, -1):           # the JSON is the last line; anything else is shown as is
        try:
            parsed = json.loads(lines[i])
        except ValueError:
            continue
        if isinstance(parsed, list):
            results = [r for r in parsed if isinstance(r, dict)]
            del lines[i]
            break
    for ln in lines:
        print(ln)
    if results:
        from dockitchen.engine.cli import _publish_line
        for r in results:
            print(_publish_line(r))
        _summary(env, _table(results))
    return code


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    mode, extra = (argv[0] if argv else ""), argv[1:]
    if mode in ("-h", "--help"):
        print(f"usage: dockitchen github-action {{{'|'.join(MODES)}}} [args passed to the command]")
        return 0
    if mode not in MODES:
        print(f"error: unknown mode {mode!r}: use one of {', '.join(MODES)}", file=sys.stderr)
        return 2
    _set_git_identity(env)
    from dockitchen import cli
    if mode == "test":
        report = ["--report", env["GITHUB_STEP_SUMMARY"]] if env.get("GITHUB_STEP_SUMMARY") else []
        return cli.main(["test", "--all", *report, *extra]) or 0
    if mode == "publish":
        return _publish(extra, env)
    since = _before(env)
    if not _has_commit(since):
        print(f"error: {since} is not in this checkout's history; check out with fetch-depth: 0", file=sys.stderr)
        return 2
    if env.get("GITHUB_BASE_REF") and "--base" not in extra and _detached():
        extra = [*extra, "--base", env["GITHUB_BASE_REF"]]
    backend = env.get("DOCKITCHEN_CI_BACKEND")
    saved = os.environ.get("WRITER_BACKEND")
    if backend:
        os.environ["WRITER_BACKEND"] = backend
    try:
        return cli.main(["ci", "--since", since, "--yes", "--pr", *extra]) or 0
    finally:
        if backend:
            if saved is None:
                os.environ.pop("WRITER_BACKEND", None)
            else:
                os.environ["WRITER_BACKEND"] = saved
