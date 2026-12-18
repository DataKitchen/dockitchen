"""Step 2.6 M0, Task 9: usage-limit detection. A backend's limit message becomes a UsageLimitError, a command that meets
one exits 75, and a job that meets one ends `paused` (no step, exit 75 kept)."""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import json_cases
from dockitchen import jobs
from dockitchen.backends import BackendError, limits
from dockitchen.engine.steps import list_steps

FIX = Path(__file__).parent / "fixtures" / "usage_limits"
TZ = timezone(timedelta(hours=-5))


def text(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def test_detect_claude_reset_time():
    morning = datetime(2026, 12, 18, 9, 0, tzinfo=TZ)
    e = limits.detect("claude-cli", text("claude_cli_5h.txt"), morning)
    assert isinstance(e, limits.UsageLimitError) and isinstance(e, BackendError)
    assert (e.backend, e.resets_at) == ("claude-cli", datetime(2026, 12, 18, 15, 0, tzinfo=TZ))
    evening = datetime(2026, 12, 18, 20, 0, tzinfo=TZ)
    assert limits.detect("claude-cli", text("claude_cli_5h.txt"), evening).resets_at == \
        datetime(2026, 12, 19, 15, 0, tzinfo=TZ)


def test_detect_claude_epoch():
    e = limits.detect("claude-cli", text("claude_cli_epoch.txt"), datetime(2026, 12, 18, 9, 0, tzinfo=TZ))
    assert e.resets_at == datetime.fromtimestamp(1766102400, tz=TZ)


def test_detect_codex():
    e = limits.detect("codex-cli", text("codex.txt"), datetime(2026, 12, 18, 9, 0, tzinfo=TZ))
    assert (e.backend, e.resets_at) == ("codex-cli", datetime(2026, 12, 20, 15, 12, tzinfo=TZ))


def test_detect_anthropic_429_retry_after():
    now = datetime(2026, 12, 18, 9, 0, tzinfo=TZ)
    e = limits.detect("anthropic", text("anthropic_429.json"), now)
    assert (e.backend, e.resets_at) == ("anthropic", now + timedelta(seconds=120))
    assert e.as_object()["usage_limit"] == {"backend": "anthropic", "resets_at": e.resets_at.isoformat()}
    assert e.as_object()["code"] == limits.USAGE_LIMIT_EXIT == 75


def test_detect_none_for_other_errors():
    now = datetime(2026, 12, 18, 9, 0, tzinfo=TZ)
    for backend, msg in [("claude-cli", "claude -p failed (exit 1): auth expired"),
                         ("codex-cli", "codex exec wrote no last message"),
                         ("anthropic", json.dumps({"status": 500, "headers": {}, "body": {}})),
                         ("litellm", "AuthenticationError: bad key"), ("fake", "5-hour limit reached")]:
        assert limits.detect(backend, msg, now) is None


CLAUDE_SHIM = '''#!%s
import json, sys
sys.stdin.read()
print(json.dumps({"type": "result", "is_error": True, "result": "5-hour limit reached \u2219 resets 3pm"}))
sys.exit(1)
''' % sys.executable


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


def test_job_exit_75_kept(ws, tmp_path, monkeypatch):
    assert jobs.USAGE_LIMIT_EXIT == limits.USAGE_LIMIT_EXIT
    b = tmp_path / "bin"
    b.mkdir()
    (b / "claude").write_text(CLAUDE_SHIM)
    (b / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("WRITER_BACKEND", "claude-cli")
    before = [s.id for s in list_steps("alpha")]
    st = jobs.start(ws.root, "rerun", "alpha", [["run", "alpha", "s001", "--fresh"]])
    end = time.monotonic() + 120
    while jobs.status(st["job"], ws.root)["status"] == "running" and time.monotonic() < end:
        time.sleep(0.1)
    res = jobs.status(st["job"], ws.root)
    assert (res["status"], res["code"]) == ("paused", 75), (res, jobs.result(st["job"], ws.root))
    rec = json.loads((ws.root / jobs.DIR / st["job"] / "result.json").read_text())
    assert rec["usage_limit"]["backend"] == "claude-cli" and rec["code"] == 75
    assert res["usage_limit"] == rec["usage_limit"] and rec["usage_limit"]["resets_at"]
    assert [s.id for s in list_steps("alpha")] == before
    assert len(list((ws.root / "docs" / "alpha" / "build" / "s001" / "runs").iterdir())) == 1   # no half-made run


def test_codex_backend_raises_usage_limit(tmp_path, monkeypatch):
    from dockitchen.backends import get_backend
    b = tmp_path / "bin"
    b.mkdir()
    (b / "codex").write_text("#!%s\nimport sys\nsys.stdin.read()\nsys.stderr.write(%r)\nsys.exit(1)\n"
                             % (sys.executable, text("codex.txt")))
    (b / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(limits.UsageLimitError) as e:
        get_backend("codex-cli").complete("s", "u", "m")
    assert e.value.backend == "codex-cli" and e.value.resets_at.year == 2026


# --- fix round 1 ---

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=TZ)


def test_codex_prompt_text_is_not_a_limit(tmp_path, monkeypatch):
    from dockitchen.backends import get_backend
    noise = "our usage limit policy and rate limit notes\nERROR: auth failed: token expired\n"
    assert limits.detect("codex-cli", noise, NOW) is None
    b = tmp_path / "bin"
    b.mkdir()
    (b / "codex").write_text("#!%s\nimport sys\nsys.stdin.read()\nsys.stderr.write(%r)\nsys.exit(1)\n"
                             % (sys.executable, noise))
    (b / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(BackendError) as e:
        get_backend("codex-cli").complete("s", "u", "m")
    assert not isinstance(e.value, limits.UsageLimitError)


def test_litellm_quoted_content_is_not_a_limit():
    msg = json.dumps({"status": 400, "type": "BadRequestError", "headers": {},
                      "body": {"message": "request says: rate limit, 429 tokens too long"}})
    assert limits.detect("litellm", msg, NOW) is None
    assert limits.detect("litellm", "BadRequestError: rate limit mentioned, 429 tokens", NOW) is None


def test_litellm_rate_limit_by_type_or_status():
    by_type = json.dumps({"status": None, "type": "RateLimitError", "headers": {"Retry-After": "30"}, "body": {}})
    e = limits.detect("litellm", by_type, NOW)
    assert e and e.resets_at == NOW + timedelta(seconds=30)
    assert limits.detect("litellm", json.dumps({"status": 429, "headers": {}, "body": {}}), NOW).resets_at is None


def test_litellm_backend_exception_envelope():
    class RateLimitError(Exception):
        status_code = 429

    e = limits.detect("litellm", limits.http_error_text(RateLimitError("slow down")), NOW)
    assert e and e.backend == "litellm"
    assert limits.detect("litellm", limits.http_error_text(ValueError("rate limit 429")), NOW) is None


def test_detect_never_raises_on_a_bad_time():
    leap = datetime(2026, 12, 18, 9, 0, tzinfo=TZ)
    e = limits.detect("claude-cli", "5-hour limit reached ∙ resets Feb 29, 3pm", leap)
    assert e is not None and e.resets_at is None
    e = limits.detect("claude-cli", "usage limit reached, resets Foo 5, 3pm", leap)
    assert e is not None and e.resets_at is None
    e = limits.detect("codex-cli", "You've hit your usage limit. try again at Feb 31st, 2026 3:12 PM", leap)
    assert e is not None and e.resets_at is None


def test_exit_75_object_and_cli_line(tmp_path, monkeypatch, capsys):
    from dockitchen import cli, jsonout
    err = limits.UsageLimitError("claude-cli usage limit reached", "claude-cli", NOW)
    obj = err.as_object()
    assert obj == {"error": "claude-cli usage limit reached",
                   "usage_limit": {"backend": "claude-cli", "resets_at": NOW.isoformat()}, "code": 75}

    def boom(argv):
        raise err
    assert jsonout.run(["status"], boom) == 75
    out = capsys.readouterr()
    assert json.loads(out.out) == obj
    monkeypatch.setattr(cli, "_main", boom)
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(tmp_path))
    assert cli.main(["status"]) == 75
    assert "usage limit reached" in capsys.readouterr().err


def test_successful_claude_result_with_limit_words_is_not_a_limit(tmp_path, monkeypatch):
    from dockitchen.backends import get_backend
    b = tmp_path / "bin"
    b.mkdir()
    ok = json.dumps({"result": "The 5-hour limit reached message says resets 3pm; usage limit reached.",
                     "is_error": False, "usage": {}})
    (b / "claude").write_text("#!%s\nimport sys\nsys.stdin.read()\nprint(%r)\n" % (sys.executable, ok))
    (b / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    c = get_backend("claude-cli").complete("s", "u", "m")
    assert "5-hour limit reached" in c.text
