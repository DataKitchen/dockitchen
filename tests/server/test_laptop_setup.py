"""0.5.3 Task 8: the first screen's model choice on a laptop server. A key is checked with the provider (stubbed here:
nothing calls a provider), saved only in `<state dir>/secrets.env`, and applied to the running server without a
restart; jobs are refused until a model is chosen; every other server has none of these routes."""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

import httpx
import pytest
import yaml

from dockitchen import portable, providers
from dockitchen.server import laptop
from dockitchen.server.config import ModelSetting, ServerConfig
from dockitchen.server.executor import NO_MODEL
from dockitchen.server.gate import CSRF_HEADER

from .harness import free_port, start_uvicorn, stop_uvicorn

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX file modes and server")

KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY")
YAML_TEXT = "# written by dockitchen start\ninstance: laptop\nlaptop: true\nsingle_user: true\nport: {port}\n"


@pytest.fixture
def laptop_home(tmp_path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture
def laptop_server(request, laptop_home, tmp_path, monkeypatch):
    """A laptop-mode server in this process with no model chosen yet, its config file at `<home>/server.yaml`."""
    from dockitchen import server as server_mod
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setattr("getpass.getuser", lambda: "zoe")
    for name in KEY_NAMES:          # recorded, so whatever apply_choice puts in os.environ is undone after the test
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    monkeypatch.setattr(providers, "claude_code_available", lambda: False)
    responses = tmp_path / "responses.json"
    responses.write_text("[]")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    ws = request.getfixturevalue("_served_ws")
    root = laptop_home / "workspace"
    shutil.copytree(ws.root, root, symlinks=True)
    port = free_port()
    cfg_file = laptop_home / "server.yaml"
    cfg_file.write_text(YAML_TEXT.format(port=port))
    cfg_file.chmod(0o600)
    cfg = ServerConfig(state_dir=laptop_home / ".state", workspace=root, instance="laptop", port=port,
                       single_user=True, laptop=True, public_url=f"http://127.0.0.1:{port}", models=ModelSetting(),
                       config_path=cfg_file)
    prepared = server_mod.prepare(cfg)
    try:
        server_mod._owner_and_admins(cfg)
        app = server_mod.create_app(cfg, executor=prepared.executor, keys=prepared.keys)
        srv = start_uvicorn(cfg, app)
    except BaseException:
        prepared.close()
        raise
    yield {"cfg": cfg, "app": app, "url": cfg.public_url}
    try:
        stop_uvicorn(srv)
    finally:
        prepared.close()


def _client(info) -> httpx.Client:
    """A client signed in as the owner, with the server's own Origin and the session's CSRF token."""
    from dockitchen.server import sessions
    app = info["app"]
    with app.state.sessionmaker() as d:
        cookie, csrf = sessions.issue(d, laptop.owner(d), app.state.keys.session)
    c = httpx.Client(base_url=info["url"], follow_redirects=False, timeout=30)
    c.cookies.set(info["cfg"].session_cookie, cookie)
    c.headers.update({"Origin": info["url"], CSRF_HEADER: csrf})
    return c


@pytest.fixture
def laptop_client(laptop_server):
    with _client(laptop_server) as c:
        c.info = laptop_server
        yield c


@pytest.fixture
def ok_check(monkeypatch):
    calls = []
    monkeypatch.setattr(providers, "check_key", lambda provider, key, **_: calls.append((provider, key)))
    return calls


@pytest.fixture
def refused_check(monkeypatch):
    def refuse(provider, key, **_):
        raise providers.KeyRefused(f"{providers.PROVIDERS[provider].label} did not accept this key: invalid x-api-key")
    monkeypatch.setattr(providers, "check_key", refuse)


def post_key(c, provider, key=None, path="/api/setup/key", **headers) -> httpx.Response:
    body = {"provider": provider, **({"key": key} if key is not None else {})}
    return c.post(path, json=body, headers=headers)


def app_cfg(c) -> ServerConfig:
    return c.info["app"].state.cfg


def server_yaml(c) -> Path:
    return c.info["cfg"].config_path


def state_dir(c) -> Path:
    return Path(c.info["cfg"].state_dir)


def files_containing(root: Path, needle: str) -> list[Path]:
    found = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            try:
                if needle.encode() in p.read_bytes():
                    found.append(p)
            except OSError:
                pass
    return found


# ---- the first screen

def test_setup_needed_until_a_model_is_chosen(laptop_client):
    r = laptop_client.get("/api/setup")
    assert r.status_code == 200 and r.json()["needed"] is True
    assert [p["id"] for p in r.json()["providers"]] == ["anthropic", "openai", "gemini"]
    first = r.json()["providers"][0]
    assert first == {"id": "anthropic", "label": "Anthropic", "kind": "key",
                     "key_page": providers.PROVIDERS["anthropic"].key_page,
                     "help_page": providers.PROVIDERS["anthropic"].help_page, "how": providers.HOW}
    assert laptop_client.get("/api/workspace").json()["setup"] is True


def test_save_anthropic_key_applies_without_restart(laptop_client, ok_check):
    r = post_key(laptop_client, "anthropic", " sk-ant-test\n")
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "provider": "anthropic", "backend": "anthropic"}
    assert ok_check == [("anthropic", "sk-ant-test")]
    cfg = app_cfg(laptop_client)
    assert cfg.models.backend == "anthropic" and os.environ["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert laptop_client.info["app"].state.executor.cfg is cfg and laptop_client.info["app"].state.web.cfg is cfg
    data = yaml.safe_load(server_yaml(laptop_client).read_text())
    assert data["models"]["backend"] == "anthropic"
    assert data["models"]["roles"]["writer"] == "claude-sonnet-5-5"
    assert data["laptop"] is True and data["port"] == cfg.port         # the rest of the file is as it was
    assert server_yaml(laptop_client).read_text().startswith("# written by dockitchen start\n")
    assert (server_yaml(laptop_client).stat().st_mode & 0o777) == 0o600
    worker = yaml.safe_load((state_dir(laptop_client) / "worker-config.yaml").read_text())
    assert worker["backend"] == "anthropic" and worker["models"]["writer"] == "claude-sonnet-5-5"
    assert laptop_client.get("/api/setup").json()["needed"] is False
    assert laptop_client.get("/api/workspace").json()["setup"] is False


def test_key_saved_only_in_secrets_file(laptop_client, ok_check, laptop_home, caplog):
    caplog.set_level(logging.DEBUG)
    r = post_key(laptop_client, "openai", "sk-proj-SECRET123")
    assert r.status_code == 200 and "SECRET123" not in r.text
    hits = files_containing(laptop_home, "sk-proj-SECRET123")
    assert hits == [laptop_home / ".state" / "secrets.env"]
    assert (hits[0].stat().st_mode & 0o777) == 0o600
    assert "SECRET123" not in caplog.text
    assert "SECRET123" not in laptop_client.get("/api/settings").text + laptop_client.get("/api/workspace").text
    from sqlalchemy import select

    from dockitchen.server.models import AuditRecord
    with laptop_client.info["app"].state.sessionmaker() as d:
        rows = d.scalars(select(AuditRecord).where(AuditRecord.action == "settings_changed")).all()
    assert [(r.fields.get("what"), r.fields.get("provider")) for r in rows] == [("model", "openai")]
    assert all("SECRET123" not in str(r.fields) for r in rows)


def test_wrong_provider_key_saves_nothing(laptop_client, refused_check):
    r = post_key(laptop_client, "anthropic", "sk-proj-openai")
    assert r.status_code == 400 and "did not accept" in r.json()["error"] and "sk-proj" not in r.text
    assert not (state_dir(laptop_client) / "secrets.env").exists() and app_cfg(laptop_client).models.backend is None
    assert "models" not in (yaml.safe_load(server_yaml(laptop_client).read_text()) or {})
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_wrong_provider_key_shape_refused_before_any_call(laptop_client, monkeypatch):
    """The real check: an OpenAI-shaped key under Anthropic is refused in plain words, with no call made."""
    def never(*_a, **_k):
        raise AssertionError("called the provider")
    monkeypatch.setattr("urllib.request.urlopen", never)
    r = post_key(laptop_client, "anthropic", "sk-proj-openai")
    assert r.status_code == 400 and r.json()["error"] == "This looks like an OpenAI key. Pick OpenAI, or paste your " \
                                                         "Anthropic key."
    assert not (state_dir(laptop_client) / "secrets.env").exists()


def test_empty_key_and_unknown_provider_refused(laptop_client, ok_check):
    assert post_key(laptop_client, "anthropic", "  \n").json()["error"] == providers.EMPTY_KEY
    assert post_key(laptop_client, "anthropic").status_code == 400
    assert post_key(laptop_client, "nope", "k").status_code == 400
    assert laptop_client.post("/api/setup/key", json={"provider": "anthropic", "key": "k", "x": 1}).status_code == 400
    assert ok_check == [] and app_cfg(laptop_client).models.backend is None


def test_unreachable_provider_saves_nothing(laptop_client, monkeypatch):
    def offline(provider, key, **_):
        raise providers.KeyUnreachable("Could not reach Anthropic. Check your connection and try again.")
    monkeypatch.setattr(providers, "check_key", offline)
    r = post_key(laptop_client, "anthropic", "sk-ant-x")
    assert r.status_code == 400 and r.json()["error"].startswith("Could not reach Anthropic.")
    assert not (state_dir(laptop_client) / "secrets.env").exists()


def test_setup_key_refuses_foreign_host_and_origin(laptop_client, ok_check):
    port = app_cfg(laptop_client).port
    r = post_key(laptop_client, "anthropic", "sk-ant-x", Host="evil.example.com")
    assert r.status_code in (400, 403, 421)
    r = post_key(laptop_client, "anthropic", "sk-ant-x", Origin="http://evil.example.com")
    assert r.status_code == 403
    r = post_key(laptop_client, "anthropic", "sk-ant-x", **{"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = post_key(laptop_client, "anthropic", "sk-ant-x", **{"Sec-Fetch-Site": "same-site"})
    assert r.status_code == 403
    assert ok_check == [] and not (state_dir(laptop_client) / "secrets.env").exists()
    r = post_key(laptop_client, "anthropic", "sk-ant-x", Host=f"localhost:{port}",
                 **{"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200, r.text


def test_local_page_check_names_the_three_loopback_hosts(laptop_client):
    from dockitchen.app.api import setup
    from dockitchen.app.routes import ApiError, Request
    cfg = app_cfg(laptop_client)
    origin = f"http://127.0.0.1:{cfg.port}"

    def req(host, origin=origin, **more):
        return Request("POST", "/api/setup/key", {}, {}, {}, None, headers={"host": host, "origin": origin, **more})
    for host in (f"127.0.0.1:{cfg.port}", f"localhost:{cfg.port}", f"[::1]:{cfg.port}"):
        setup._local_page(req(host), cfg)
    for bad in (req("127.0.0.1:1"), req("dk.example.com"), req(f"127.0.0.1:{cfg.port}", origin="null"),
                req(f"127.0.0.1:{cfg.port}", origin=None), req(f"127.0.0.1:{cfg.port}", **{"sec-fetch-site": "none"})):
        with pytest.raises(ApiError) as e:
            setup._local_page(bad, cfg)
        assert e.value.status == 403


def test_setup_key_409_once_set(laptop_client, ok_check):
    assert post_key(laptop_client, "anthropic", "sk-ant-one").status_code == 200
    r = post_key(laptop_client, "openai", "sk-proj-two")
    assert r.status_code == 409 and r.json()["error"] == "A model is already set. Change it in Settings."
    assert app_cfg(laptop_client).models.backend == "anthropic" and "OPENAI_API_KEY" not in os.environ


def test_settings_key_changes_provider(laptop_client, ok_check):
    assert post_key(laptop_client, "anthropic", "sk-ant-one").status_code == 200
    choices = laptop_client.get("/api/settings").json()["models"]["choices"]
    assert "claude-sonnet-5-5" in choices and not any("/" in m for m in choices)
    r = post_key(laptop_client, "gemini", "AIza-test", path="/api/settings/key")
    assert r.status_code == 200 and r.json() == {"ok": True, "provider": "gemini", "backend": "litellm"}
    cfg = app_cfg(laptop_client)
    assert cfg.models.backend == "litellm" and cfg.models.roles["writer"] == "gemini/gemini-4-neon"
    assert os.environ["GEMINI_API_KEY"] == "AIza-test"
    assert laptop.read_secrets(state_dir(laptop_client) / "secrets.env") == {
        "ANTHROPIC_API_KEY": "sk-ant-one", "GEMINI_API_KEY": "AIza-test"}
    assert yaml.safe_load(server_yaml(laptop_client).read_text())["models"]["backend"] == "litellm"
    models = laptop_client.get("/api/settings").json()["models"]
    assert models["writer"] == "gemini/gemini-4-neon"
    assert "gemini/gemini-4-neon" in models["choices"] and not any(m.startswith("openai/") for m in models["choices"])


def test_settings_key_checks_the_page_too(laptop_client, ok_check):
    r = post_key(laptop_client, "anthropic", "sk-ant-x", path="/api/settings/key", Origin="http://evil.example.com")
    assert r.status_code == 403 and ok_check == []


def test_claude_code_choice_needs_no_key(laptop_client, monkeypatch):
    monkeypatch.setattr(providers, "claude_code_available", lambda: True)
    checked = []
    monkeypatch.setattr(providers, "check_claude_code", lambda **_: checked.append(1))
    listed = laptop_client.get("/api/setup").json()["providers"]
    assert listed[-1]["id"] == "claude-code" and listed[-1]["kind"] == "claude-code"
    r = post_key(laptop_client, "claude-code")
    assert r.status_code == 200 and r.json()["backend"] == "claude-cli" and checked == [1]
    cfg = app_cfg(laptop_client)
    assert cfg.models.backend == "claude-cli" and cfg.models.roles["writer"] == "claude-cli:claude-sonnet-5-5"
    assert not (state_dir(laptop_client) / "secrets.env").exists()
    assert yaml.safe_load(server_yaml(laptop_client).read_text())["models"]["roles"]["writer"] == \
        "claude-cli:claude-sonnet-5-5"


def test_claude_code_signed_out_saves_nothing(laptop_client, monkeypatch):
    def signed_out(**_):
        raise providers.ClaudeCodeSignedOut(providers.SIGNED_OUT)
    monkeypatch.setattr(providers, "check_claude_code", signed_out)
    r = post_key(laptop_client, "claude-code")
    assert r.status_code == 400 and r.json()["error"] == providers.SIGNED_OUT
    assert app_cfg(laptop_client).models.backend is None


def test_claude_code_hidden_when_not_installed(laptop_client, monkeypatch):
    monkeypatch.setattr(providers, "claude_code_available", lambda: False)
    ids = [p["id"] for p in laptop_client.get("/api/setup").json()["providers"]]
    assert "claude-code" not in ids and ids == ["anthropic", "openai", "gemini"]


def test_jobs_refused_until_model_chosen(laptop_client):
    ws = Path(app_cfg(laptop_client).workspace)
    before = sorted(p for p in ws.rglob("*") if ".git" not in p.parts)
    r = laptop_client.post("/api/templates/post/start", json={"inputs": {"title": "First"}, "draft": True})
    assert r.status_code == 409 and r.json()["error"] == NO_MODEL
    assert NO_MODEL == "Choose an AI model first: open DocKitchen and follow the first screen."
    assert sorted(p for p in ws.rglob("*") if ".git" not in p.parts) == before      # no document made for it


def test_executor_submit_refused_until_model_chosen(laptop_client):
    from dockitchen import jobs
    from dockitchen.server.busy import Busy
    ex = laptop_client.info["app"].state.executor
    with pytest.raises(Busy) as e:
        ex.submit(jobs.JobRequest(tool="draft", doc="first", calls=[["status", "first"]], files={}, requester=None,
                                  backend="claude-cli", estimate_calls=1))
    assert e.value.result["line"] == NO_MODEL


def test_setup_routes_404_off_laptop(served):
    s = served()
    with _client({"app": s["app"], "url": s["url"], "cfg": s["cfg"]}) as c:
        assert c.get("/api/setup").status_code == 404
        assert c.post("/api/setup/key", json={"provider": "anthropic", "key": "sk-ant-x"}).status_code == 404
        assert c.post("/api/settings/key", json={"provider": "anthropic", "key": "sk-ant-x"}).status_code == 404
        assert c.get("/api/workspace").json()["setup"] is False
        choices = c.get("/api/settings").json()["models"]["choices"]
        assert not any("/" in m for m in choices)        # the fake backend: the 0.5.2 list, no litellm-only models
