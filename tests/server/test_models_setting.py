"""Step 2.6 M1, Task 23: models as a server setting (config file plus an admin's page), never a user's; the worker gets
the server's config; the subscription's end is announced through `notify:`."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
from pathlib import Path

import pytest
import yaml

from app.http import Live, get, post, request, sign_in_raw, write_headers  # noqa: F401
from dockitchen import backends, notify, portable
from dockitchen.server import accounts, settings_models
from dockitchen.server import config as config_mod
from dockitchen.server.config import ModelSetting, ServerConfig

from .test_executor import (  # noqa: F401 - fixtures
    clock, engines, hook, hooked, mk, quick, status_of, until, ws,
)

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

UTC = dt.UTC


def cfg_for(tmp_path, **models) -> ServerConfig:
    return ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws", single_user=True,
                        public_url="http://127.0.0.1:8765", models=ModelSetting(**models))


# ---- the backend is the server's, not a user's

def test_backend_is_server_setting_not_user(tmp_path, monkeypatch):
    mine = tmp_path / "mine.yaml"
    mine.write_text(yaml.safe_dump({"backend": "litellm", "models": {"writer": "openai:gpt-9"}}))
    monkeypatch.delenv("WRITER_BACKEND", raising=False)
    monkeypatch.delenv("DOCKITCHEN_USER_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    (tmp_path / "xdg" / "dockitchen").mkdir(parents=True)
    (tmp_path / "xdg" / "dockitchen" / "config.yaml").write_text(mine.read_text())
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    assert backends.default_backend_name() == "litellm"                 # an ordinary CLI honors the user's file
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    assert backends.default_backend_name() == "claude-cli"              # a server does not
    assert backends.configured_model("writer") is None
    # the server's own file, handed to a worker by DOCKITCHEN_USER_CONFIG, is what counts
    cfg = cfg_for(tmp_path, backend="claude-cli", default="claude-sonnet-5-5")
    monkeypatch.setenv("DOCKITCHEN_USER_CONFIG", str(settings_models.worker_config(cfg)))
    assert backends.default_backend_name() == "claude-cli"
    assert backends.configured_model("writer") == "claude-sonnet-5-5"


def test_secret_name_stored_never_value(tmp_path, monkeypatch):
    monkeypatch.setenv("DK_CLAUDE", "sk-ant-oat01-REALLYSECRETVALUE")
    cfg = cfg_for(tmp_path, backend="claude-cli", secret="DK_CLAUDE")
    config_mod.validate(cfg)
    text = settings_models.worker_config(cfg).read_text()
    settings_models.set_roles(cfg, {"writer": "claude-sonnet-5-5"})
    everything = text + "".join(p.read_text() for p in (tmp_path / "state").iterdir() if p.is_file())
    assert "REALLYSECRETVALUE" not in everything and "DK_CLAUDE" not in everything
    for pasted in ("sk-ant-oat01-REALLYSECRETVALUE", "has spaces", "ghp_abcdef", {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-x"}):
        with pytest.raises(ValueError) as e:
            config_mod.validate(cfg_for(tmp_path, backend="claude-cli", secret=pasted))
        assert "REALLYSECRET" not in str(e.value) and "sk-ant" not in str(e.value)
    config_mod.validate(cfg_for(tmp_path, backend="claude-cli", secret={"CLAUDE_CODE_OAUTH_TOKEN": "DK_CLAUDE"}))


# ---- a page-set model goes through the startup checks (B2)

def test_page_set_model_cannot_be_unpriced_or_another_backend(tmp_path):
    api = cfg_for(tmp_path, backend="anthropic")
    with pytest.raises(ValueError, match="no price"):
        settings_models.set_roles(api, {"writer": "claude-bogus-9"})
    with pytest.raises(ValueError, match="move the server|more than one backend"):
        settings_models.set_roles(api, {"writer": "litellm:openai/gpt-9"})
    with pytest.raises(ValueError, match="not allowed|more than one backend"):
        settings_models.set_roles(cfg_for(tmp_path, backend="claude-cli"), {"writer": "someplugin:m"})
    sub = cfg_for(tmp_path, backend="claude-cli")
    with pytest.raises(ValueError, match="more than one backend"):
        settings_models.set_roles(sub, {"writer": "codex-cli:gpt-5"})
    with pytest.raises(ValueError, match="move the server from claude-cli to codex-cli"):       # no `backend:` in the file
        settings_models.set_roles(cfg_for(tmp_path), {"writer": "codex-cli:gpt-5"})
    with pytest.raises(ValueError, match="unknown role"):
        settings_models.set_roles(sub, {"bogus": "claude-sonnet-5-5"})
    assert not (tmp_path / "state" / "models.json").exists()            # nothing was written
    assert settings_models.set_roles(api, {"writer": "claude-haiku-5-5"}).roles["writer"] == "claude-haiku-5-5"
    assert settings_models.effective(api).roles["writer"] == "claude-haiku-5-5"


def test_subscription_backend_still_works(tmp_path):
    cfg = cfg_for(tmp_path, backend="claude-cli", subscription={"owner": "ops", "plan": "max", "made": "2026-12-01"})
    config_mod.validate(cfg)
    settings_models.set_roles(cfg, {"writer": "claude-sonnet-5-5", "meta-review": "claude-fable-5-2"})
    data = yaml.safe_load(settings_models.worker_config(cfg).read_text())
    assert data == {"backend": "claude-cli", "models": {"writer": "claude-sonnet-5-5", "meta-review": "claude-fable-5-2"}}


# ---- the page: admin only, server side

@pytest.fixture
def live(served):
    s = served()
    cookies, csrf = sign_in_raw(s["port"])
    return s, Live(s["port"], cookies, csrf, Path("."), None, s)


def make_user(s, email="user@example.com", password="another long passphrase", role="user"):
    with s["app"].state.sessionmaker() as db:
        accounts.create(db, email, "U", "password", role, password=password, approved_by="owner")
        db.commit()
    return Live(s["port"], *sign_in_raw(s["port"], email, password), Path("."), None, s)


def test_admin_sets_models_and_the_user_cannot(live):
    s, admin = live
    user = make_user(s)
    r = get(admin, "/api/settings").json()["models"]
    assert r["server"] is True and r["editable"] is True
    assert get(user, "/api/settings").json()["models"]["editable"] is False
    denied = post(user, "/api/settings/models", {"writer": "claude-haiku-5-5"})
    assert denied.status == 403
    assert settings_models.effective(s["cfg"]).roles == {}              # nothing changed
    ok = post(admin, "/api/settings/models", {"writer": "claude-haiku-5-5", "judge": "claude-fable-5-2"})
    assert ok.status == 200, ok.text
    assert ok.json()["models"]["writer"] == "claude-haiku-5-5"
    assert settings_models.effective(s["cfg"]).roles == {"writer": "claude-haiku-5-5", "meta-review": "claude-fable-5-2"}
    assert get(user, "/api/settings").json()["models"]["writer"] == "claude-haiku-5-5"      # one setting for everyone


def test_page_refuses_an_unpriced_model_and_a_disallowed_backend(live):
    s, admin = live
    web = s["app"].state.web
    web.cfg = dataclasses.replace(s["cfg"], models=ModelSetting(backend="anthropic"))    # a dollar-billed server
    bad = post(admin, "/api/settings/models", {"writer": "claude-bogus-9"})
    assert bad.status == 400 and "no price" in bad.json()["error"]
    moved = post(admin, "/api/settings/models", {"writer": "someplugin:model-1"})
    assert moved.status == 400
    assert settings_models.effective(web.cfg).roles == {}


def test_page_posts_with_the_csrf_header_only(live):
    s, admin = live
    r = request(admin.port, "POST", "/api/settings/models", {**write_headers(admin), "X-DocKitchen-CSRF": "nope"},
                json.dumps({"writer": "claude-haiku-5-5"}))
    assert r.status == 403
    html = get(admin, "/settings").text
    assert "<script" not in html or "nonce=" in html


# ---- the worker gets the server's models (C8)

def test_worker_gets_server_model_config(mk, hook, monkeypatch, tmp_path):  # noqa: F811
    dump = tmp_path / "dump"
    monkeypatch.setenv("JOB_TEST_DUMP", str(dump))
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.setenv("DOCKITCHEN_USER_CONFIG", str(tmp_path / "somebody-elses.yaml"))
    ex = mk(models=ModelSetting(backend="claude-cli", default="claude-sonnet-5-5"))
    settings_models.set_roles(ex.cfg, {"writer": "claude-haiku-5-5"})
    j = ex.submit(quick("alpha"))["job"]
    until(ex, lambda: status_of(ex, j) == "done")
    env = json.loads(Path(f"{dump}.{j}").read_text())
    assert env["DOCKITCHEN_USER_CONFIG"] == str(settings_models.worker_config(ex.cfg))
    assert env["DOCKITCHEN_SERVER"] == "1"
    data = yaml.safe_load(Path(env["DOCKITCHEN_USER_CONFIG"]).read_text())
    assert data["models"]["writer"] == "claude-haiku-5-5" and data["models"]["reviewer"] == "claude-sonnet-5-5"


# ---- the subscription's end (C: notify)

def test_subscription_expiry_alert_via_notify(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "_post", lambda url, body: sent.append((url, body)))
    monkeypatch.setenv("OPS_HOOK", "https://hooks.example.com/T0/B0/xyz")
    monkeypatch.delenv("DOCKITCHEN_NOTIFY", raising=False)
    cfg = cfg_for(tmp_path, backend="claude-cli", subscription={"owner": "ops", "plan": "max", "made": "2026-01-10"})
    cfg = dataclasses.replace(cfg, notify=({"on": ["subscription_expiring"], "kind": "slack", "secret": "OPS_HOOK"},))
    assert settings_models.subscription_expiry(cfg) == dt.date(2027, 1, 10)
    early = dt.datetime(2026, 11, 1, tzinfo=UTC)                         # 70 days left: quiet
    settings_models.warn_expiring_subscription(None, early, cfg)
    assert sent == []
    soon = dt.datetime(2026, 12, 18, tzinfo=UTC)                         # 23 days left
    settings_models.warn_expiring_subscription(None, soon, cfg)
    assert len(sent) == 1
    url, body = sent[0]
    assert url == "https://hooks.example.com/T0/B0/xyz" and "ends 2027-01-10, in 23 days" in body["text"]
    assert "ops, max" in body["text"] and "hooks.example.com" not in body["text"]
    settings_models.warn_expiring_subscription(None, dt.datetime(2027, 1, 12, tzinfo=UTC), cfg)
    assert "ended 2027-01-10" in sent[-1][1]["text"]
    no_sub = dataclasses.replace(cfg, models=ModelSetting(backend="claude-cli"))
    settings_models.warn_expiring_subscription(None, soon, no_sub)
    assert len(sent) == 2


def test_daily_jobs_are_registered():
    """In `housekeeping.JOBS` itself, not added as a side effect of importing the executor."""
    import inspect

    from dockitchen.server import audit, executor, housekeeping
    assert audit.delete_old_audit in housekeeping.JOBS
    assert settings_models.warn_expiring_subscription in housekeeping.JOBS
    assert "JOBS.append" not in inspect.getsource(executor) and "JOBS.extend" not in inspect.getsource(executor)


# ---- a stale admin overlay is not trusted (B2)

def test_stale_overlay_is_ignored_and_never_reaches_the_worker(tmp_path, monkeypatch, caplog):
    state = tmp_path / "state"
    state.mkdir()
    cfg = cfg_for(tmp_path, backend="claude-cli")
    # a role of another backend, as left behind by a hand edit
    (state / "models.json").write_text(json.dumps({"roles": {"writer": "codex-cli:gpt-5"}}))
    with caplog.at_level("WARNING"):
        assert settings_models.effective(cfg).roles == {}
    assert any("models.json" in r.getMessage() for r in caplog.records)
    data = yaml.safe_load(settings_models.worker_config(cfg).read_text())
    assert "codex" not in json.dumps(data) and data["backend"] == "claude-cli"
    # a model fine under claude-cli, then the operator moves the file to a dollar backend that cannot price it
    (state / "models.json").write_text(json.dumps({"roles": {"writer": "claude-bogus-9"}}))
    assert settings_models.effective(cfg).roles == {"writer": "claude-bogus-9"}
    api = cfg_for(tmp_path, backend="anthropic")
    assert settings_models.effective(api).roles == {}
    assert "claude-bogus-9" not in settings_models.worker_config(api).read_text()


def test_executor_gives_the_worker_no_foreign_credentials_from_a_stale_overlay(mk, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CODEX_HOME", "/somewhere/codex")
    ex = mk(models=ModelSetting(backend="claude-cli"))
    ex.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (ex.cfg.state_dir / "models.json").write_text(json.dumps({"roles": {"writer": "codex-cli:gpt-5"}}))
    env = ex._worker_env("claude-cli", None)
    assert "CODEX_HOME" not in env
    assert "codex" not in Path(env["DOCKITCHEN_USER_CONFIG"]).read_text()


def test_startup_warns_about_a_stale_overlay(tmp_path, caplog):
    from dockitchen.server import settings_models as sm
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "models.json").write_text(json.dumps({"roles": {"writer": "codex-cli:gpt-5"}}))
    with caplog.at_level("WARNING"):
        assert sm.check_overlay(cfg_for(tmp_path, backend="claude-cli")) is not None
    assert any("ignored" in r.getMessage() for r in caplog.records)
