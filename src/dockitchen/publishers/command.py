"""The `command` destination: run a program with the document on its standard input.

Settings: `argv`, a list of strings (run without a shell), and `slug`. The program gets a minimal environment (PATH,
HOME, LANG, TMPDIR, SYSTEMROOT) plus DOCKITCHEN_DOC, DOCKITCHEN_SLUG and DOCKITCHEN_PYTHON (the server's own interpreter, which has dockitchen), and 300 seconds; it runs in its own process
group, and on a timeout the whole group is killed, so nothing it started (a `git push`, a `curl`) finishes later. Exit 0 is success and the
record is `{exit: 0, stdout: <the last 20 lines>}`; anything else fails with the tail of stderr.

`secret` (Step 2.6 Task 37): the name, or a list of names, of environment variables the program needs, each starting with
`PUBLISH_`. Their values come from the environment only (on a server, the env file; only a publish job's worker has
them) and go to the program under the same names. A name that is not set refuses the publish before anything runs, and
the message names the variable, never a value.

`files` (required with `secret`): the workspace-relative paths of the code the command runs. The trust approval hashes
exactly the argv, the secret names and these files (links followed; a file that is missing or whose real path is outside
the workspace and org pack is refused). Anything the command imports that is not listed is not covered: list everything.

`unpublish` (0.5.2, optional): an argv like `argv`, run the same way (the same environment, secrets, timeout and
approval rules) with the document's published.json entry as JSON on its standard input, to take the document off
again. Without it the destination cannot unpublish (`can_unpublish` is false)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from dockitchen import portable

from .base import PublishResult, doc_name, markdown_of, slug_of

TIMEOUT = 300
REAP_TIMEOUT = 5      # seconds to read what is left after a kill; a child that escaped the group may hold the pipes
ENV_KEEP = ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT")
# the only variables a destination file may ask for: it is workspace content  (S105: an env var name prefix)
SECRET_PREFIX = "PUBLISH_"  # noqa: S105


def secret_names(settings: dict) -> list[str]:
    """The `secret` setting as a list of names (empty when there is none)."""
    s = settings.get("secret")
    return [] if s is None else [s] if isinstance(s, str) else list(s) if isinstance(s, list) else [s]


def server_secrets(target: str | None) -> dict[str, str]:
    """The values, from this process's environment, of the variables destination `target`'s `secret` setting names:
    only names it lists, only those starting with SECRET_PREFIX (a destination file is workspace content and must not
    reach the session key or a model's API key), only those that are set. The server hands these to a publish job's
    worker and to the Publish box's dry-run check; nothing prints the values."""
    if not target:
        return {}
    try:
        from dockitchen.engine import templates_lib as tl
        names = secret_names(tl.load_destination(target).get("settings") or {})
    except Exception:       # noqa: BLE001 - the publish itself says what is wrong with the destination
        return {}
    return {n: os.environ[n] for n in names if isinstance(n, str) and n.startswith(SECRET_PREFIX) and os.environ.get(n)}


def secret_problems(settings: dict) -> list[str]:
    """Why a `secret` or `files` setting is refused, whether the destination loads or publishes. A destination that names
    a secret must list `files:`, the code it runs: the approval hashes exactly those files."""
    files = settings.get("files")
    if files is not None and (not isinstance(files, list) or not all(isinstance(f, str) and f for f in files)):
        return ["command files must be a list of paths"]
    if settings.get("secret") is None:
        return []
    names = secret_names(settings)
    if not names or not all(isinstance(n, str) and n for n in names):
        return ["command secret must be a variable name, or a list of them"]
    bad = [n for n in names if not n.startswith(SECRET_PREFIX)]
    if bad:
        return [f"command secret {', '.join(bad)} is refused: name an environment variable that starts with {SECRET_PREFIX}"]
    from .net import Refused, bound_host
    try:
        bound = [f"{n} (bound to {bound_host(n)})" for n in names if bound_host(n)]
    except Refused as e:
        return [f"command: {e}"]
    if bound:
        # 0.7 P0: the program sends the value wherever it likes, so nothing can hold it to the bound host
        return [f"command secret {', '.join(bound)} is refused: the server config binds it to one host "
                f"(publish.secrets), and a command runs its own program, which DocKitchen cannot hold to that host; "
                f"use a destination that sends through dockitchen.publishers.net, or remove the binding"]
    if not files:
        return ["command that names a secret must list files: the code it runs (workspace paths; imports not listed "
                "there are not covered by the approval, so list everything the command runs)"]
    return []


def _tail(text: str, n: int) -> str:
    return "\n".join((text or "").rstrip().splitlines()[-n:])


def _kill(proc: subprocess.Popen) -> None:
    """Kill the program and every child it started; then reap it."""
    portable.kill_group(proc)
    try:
        proc.communicate(timeout=REAP_TIMEOUT)
    except subprocess.TimeoutExpired:      # an escaped child (setsid) still holds stdout: stop reading, close the pipes
        for s in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if s:
                    s.close()
            except (OSError, ValueError):
                pass
        try:
            proc.wait(timeout=REAP_TIMEOUT)
        except subprocess.TimeoutExpired:
            pass


RESULT_PREFIX = "DOCKITCHEN_RESULT "


def _https(value) -> bool:
    return isinstance(value, str) and value.startswith("https://") and len(value) > 8 and not any(c.isspace()
                                                                                                 for c in value)


def command_result(stdout: str) -> dict:
    """What a command says it published, from its standard output: a line `DOCKITCHEN_RESULT {"url": ..., "path":
    ...}` (JSON with only those keys; the last such line counts; `url` must be https), else a last line that is
    exactly an https URL. {} when it says neither, or says it wrongly (anything else is ignored)."""
    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if not ln.startswith(RESULT_PREFIX):
            continue
        try:
            data = json.loads(ln[len(RESULT_PREFIX):])
        except ValueError:
            return {}
        if not isinstance(data, dict) or not data or set(data) - {"url", "path"}:
            return {}
        if "url" in data and not _https(data["url"]):
            return {}
        if "path" in data and not (isinstance(data["path"], str) and data["path"].strip()):
            return {}
        return {k: str(v) for k, v in data.items()}
    return {"url": lines[-1]} if lines and _https(lines[-1]) else {}


class CommandDestination:
    name = "command"
    CONTRACT_SETTINGS = {"argv": ["true"]}

    def validate(self, settings: dict) -> list[str]:
        argv = settings.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            return ["command needs argv: a non-empty list of strings (the program and its arguments)"]
        if "unpublish" in settings and not _argv_ok(settings["unpublish"]):
            return ["command unpublish must be a non-empty list of strings (the program and its arguments)"]
        return secret_problems(settings)

    def can_unpublish(self, settings: dict) -> bool:
        return _argv_ok(settings.get("unpublish"))

    def preview(self, doc, settings: dict) -> str:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        unset = [n for n in secret_names(settings) if not os.environ.get(n)]
        if unset:       # shown in the Publish box's check instead of "Ready"; names only
            raise ValueError(f"the destination needs {', '.join(unset)}, which is not set: add it to the environment "
                             f"(on a server, the env file) and publish again")
        return f"would run {settings['argv']!r} with the document on stdin (DOCKITCHEN_SLUG={slug_of(doc, settings)})"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        stdout = _run(settings["argv"], markdown_of(doc), settings, slug_of(doc, settings))
        return PublishResult(target="command", record={"exit": 0, "stdout": _tail(stdout, 20),
                                                       **command_result(stdout)})

    def unpublish(self, doc, settings: dict, record: dict) -> PublishResult:
        """Run the `unpublish` argv with the published.json entry `record` as JSON on stdin."""
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if not self.can_unpublish(settings):
            raise ValueError("this command destination has no unpublish argv, so it cannot unpublish")
        slug = str(record.get("slug") or (slug_of(doc, settings) if doc is not None else settings.get("slug") or ""))
        stdout = _run(settings["unpublish"], json.dumps(record, default=str), settings, slug)
        return PublishResult(target="command", record={"exit": 0, "stdout": _tail(stdout, 20),
                                                       **({"path": record["path"]} if record.get("path") else {})})


def _argv_ok(argv) -> bool:
    return isinstance(argv, list) and bool(argv) and all(isinstance(a, str) and a for a in argv)


def _run(argv: list[str], stdin: str, settings: dict, slug: str) -> str:
    """Run `argv` as a publish runs it (module docstring): the secrets, the approval, the minimal environment, its own
    process group and the timeout. Its stdout; ValueError when it fails."""
    secrets = {n: os.environ.get(n) for n in secret_names(settings)}
    unset = [n for n, v in secrets.items() if not v]
    if unset:       # before the approval and before anything runs; the names, never a value
        raise ValueError(f"the destination needs {', '.join(unset)}, which is not set: add it to the environment "
                         f"(on a server, the env file) and publish again")
    from dockitchen import trust    # Step 2.5 Task 8: an argv runs once approved (a dry run runs nothing)
    for f in trust.unlisted_argv_files(argv, settings):
        print(f"warning: the command runs {f}, which files: does not list, so its approval does not cover it",
              file=sys.stderr)
    trust.require(trust.command_destination_item(argv, settings))
    env = {k: os.environ[k] for k in ENV_KEEP if os.environ.get(k)}
    env.update(secrets)
    env["DOCKITCHEN_PYTHON"] = sys.executable       # the interpreter that has dockitchen: never the PATH's python3
    env["DOCKITCHEN_DOC"] = doc_name(settings)
    env["DOCKITCHEN_SLUG"] = slug
    root = settings.get("doc_root")
    cwd = str(root) if root and Path(str(root)).is_dir() else None
    try:
        proc = portable.popen_group(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, env=env, cwd=cwd)
    except OSError as e:
        raise ValueError(f"cannot run {argv[0]}: {e}") from None
    try:
        stdout, stderr = proc.communicate(stdin, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill(proc)
        raise ValueError(f"{argv[0]} did not finish in {TIMEOUT} s and was stopped") from None
    except BaseException:     # an interrupt or any other error: nothing the program started outlives the publish
        _kill(proc)
        raise
    proc = subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
    if proc.returncode != 0:
        raise ValueError(f"{argv[0]} exited {proc.returncode}: {_tail(proc.stderr, 20) or '(no stderr)'}")
    return proc.stdout or ""


DESTINATION = CommandDestination
