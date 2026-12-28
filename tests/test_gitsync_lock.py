"""gitsync.lock across threads of one process (0.7.1 R16): the lock is held by a thread, not by the process. Another
thread waits for it; only the holding thread goes straight back in, and only the processes that thread starts
(portable.dockitchen_env) are lent the hold. os.environ is never changed."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from dockitchen import gitsync, jobs, portable

PROBE = ("import sys; from pathlib import Path; from dockitchen import gitsync\n"
         "with gitsync.lock(Path(sys.argv[1])): print('in')\n")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def _child(root: Path, env: dict, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", PROBE, str(root)], capture_output=True, text=True, timeout=timeout,
                          env=env)


def _holder(root: Path):
    """A thread that takes the lock and holds it until `release` is set; `held` is set once it is in."""
    held, release = threading.Event(), threading.Event()

    def run():
        with gitsync.lock(root):
            held.set()
            release.wait(30)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert held.wait(10)
    return t, release


def test_another_thread_waits_for_the_lock(repo):
    t, release = _holder(repo)
    entered = threading.Event()

    def other():
        with gitsync.lock(repo):
            entered.set()

    b = threading.Thread(target=other, daemon=True)
    b.start()
    try:
        assert not entered.wait(1.0), "a second thread walked into a lock another thread holds"
    finally:
        release.set()
    t.join(10)
    assert entered.wait(10), "the second thread never got the lock once it was let go"
    b.join(10)


def test_overlapping_threads_leave_the_lock_working(repo):
    """Thread A holds; thread B tries; A lets go first. Afterwards another process must still wait for this one."""
    t, release = _holder(repo)
    inside, a_gone = threading.Event(), threading.Event()

    def other():
        with gitsync.lock(repo):
            inside.set()
            a_gone.wait(30)         # B leaves after A

    b = threading.Thread(target=other, daemon=True)
    b.start()
    inside.wait(0.5)            # B is in (the bug) or waiting for A (fixed)
    release.set()
    t.join(10)
    a_gone.set()
    assert inside.wait(10)
    b.join(10)
    with gitsync.lock(repo):
        env = {k: v for k, v in os.environ.items() if k != gitsync.ENV_LOCK}
        with pytest.raises(subprocess.TimeoutExpired):
            _child(repo, env, 3)


def test_reentrant_in_the_holding_thread(repo):
    with gitsync.lock(repo):
        with gitsync.lock(repo):
            pass
        with jobs._sync_lock(repo, wait=0) as got:
            assert got


def test_environ_is_never_changed_and_only_the_holders_children_are_lent_it(repo):
    t, release = _holder(repo)
    try:
        assert gitsync.ENV_LOCK not in os.environ, "holding the lock changed os.environ for every thread"
        with pytest.raises(subprocess.TimeoutExpired):      # a process this (other) thread starts is not lent it
            _child(repo, portable.dockitchen_env(), 3)
    finally:
        release.set()
    t.join(10)
    with gitsync.lock(repo):
        assert gitsync.ENV_LOCK not in os.environ
        child = _child(repo, portable.dockitchen_env(), 30)     # the holder's own child goes straight in
        assert child.stdout == "in\n", child.stderr


def test_cancel_lock_waits_for_another_thread(repo):
    t, release = _holder(repo)
    try:
        with jobs._sync_lock(repo, wait=0.5) as got:
            assert not got
    finally:
        release.set()
    t.join(10)
    with jobs._sync_lock(repo, wait=5) as got:
        assert got
