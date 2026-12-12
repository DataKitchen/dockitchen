"""The `command` destination: run a program with the document on its standard input.

Settings: `argv`, a list of strings (run without a shell), and `slug`. The program gets a minimal environment (PATH,
HOME, LANG, TMPDIR, SYSTEMROOT) plus DOCKITCHEN_DOC and DOCKITCHEN_SLUG, and 300 seconds; it runs in its own process
group, and on a timeout the whole group is killed, so nothing it started (a `git push`, a `curl`) finishes later. Exit 0 is success and the
record is `{exit: 0, stdout: <the last 20 lines>}`; anything else fails with the tail of stderr."""
from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

from .base import PublishResult, doc_name, markdown_of, slug_of

TIMEOUT = 300
REAP_TIMEOUT = 5      # seconds to read what is left after a kill; a child that escaped the group may hold the pipes
ENV_KEEP = ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT")


def _tail(text: str, n: int) -> str:
    return "\n".join((text or "").rstrip().splitlines()[-n:])


def _kill(proc: subprocess.Popen, group: bool) -> None:
    """Kill the program and, where there are process groups, every child it started; then reap it."""
    try:
        if group:
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        proc.kill()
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


class CommandDestination:
    name = "command"
    CONTRACT_SETTINGS = {"argv": ["true"]}

    def validate(self, settings: dict) -> list[str]:
        argv = settings.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            return ["command needs argv: a non-empty list of strings (the program and its arguments)"]
        return []

    def preview(self, doc, settings: dict) -> str:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        return f"would run {settings['argv']!r} with the document on stdin (DOCKITCHEN_SLUG={slug_of(doc, settings)})"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        env = {k: os.environ[k] for k in ENV_KEEP if os.environ.get(k)}
        env["DOCKITCHEN_DOC"] = doc_name(settings)
        env["DOCKITCHEN_SLUG"] = slug_of(doc, settings)
        root = settings.get("doc_root")
        cwd = str(root) if root and Path(str(root)).is_dir() else None
        argv = settings["argv"]
        group = hasattr(os, "killpg")
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, env=env, cwd=cwd, start_new_session=group)
        except OSError as e:
            raise ValueError(f"cannot run {argv[0]}: {e}") from None
        try:
            stdout, stderr = proc.communicate(markdown_of(doc), timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill(proc, group)
            raise ValueError(f"{argv[0]} did not finish in {TIMEOUT} s and was stopped") from None
        except BaseException:     # an interrupt or any other error: nothing the program started outlives the publish
            _kill(proc, group)
            raise
        proc = subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
        if proc.returncode != 0:
            raise ValueError(f"{argv[0]} exited {proc.returncode}: {_tail(proc.stderr, 20) or '(no stderr)'}")
        return PublishResult(target="command", record={"exit": 0, "stdout": _tail(proc.stdout, 20)})


DESTINATION = CommandDestination
