import argparse
from pathlib import Path

import pytest

from dockitchen.server import config


def ns(path=None):
    return argparse.Namespace(config=str(path) if path else None)


def write(tmp_path, text):
    p = tmp_path / "dk.yaml"
    p.write_text(text)
    return p


def test_defaults_match_settled(tmp_path):
    cfg = config.load(ns(), {"HOME": str(tmp_path)})
    assert (cfg.caps.server, cfg.caps.subscription, cfg.caps.api) == (4, 2, 4)
    assert (cfg.budgets.daily_calls, cfg.budgets.api_monthly_usd) == (200, 500.0)
    assert cfg.port == 8765 and cfg.host == "127.0.0.1" and cfg.pause_retry_s == 900
    assert cfg.instance == "default" and cfg.registration_per_hour == 10
    assert cfg.trusted_proxies == () and cfg.admins == ()
    assert cfg.state_dir == Path.home() / ".dockitchen" / "default"


def test_config_file_names_instance(tmp_path):
    p = write(tmp_path, f"instance: team\nport: 8766\nstate_dir: {tmp_path}/s\npublic_url: https://dk.example\n")
    cfg = config.load(ns(p), {})
    assert cfg.session_cookie == "dk_team_session" and cfg.csrf_cookie == "dk_team_csrf"
    assert cfg.port == 8766


def test_bad_instance_name_refused(tmp_path):
    p = write(tmp_path, "instance: 'Team!'\n")
    with pytest.raises(ValueError):
        config.validate(config.load(ns(p), {}))


def test_env_beats_file_beats_default(tmp_path):
    p = write(tmp_path, "port: 8766\n")
    assert config.load(ns(p), {}).port == 8766
    assert config.load(ns(p), {"DOCKITCHEN_SERVER_PORT": "8999"}).port == 8999
    assert config.load(ns(), {}).port == 8765


def test_state_dir_inside_workspace_refused(tmp_path):
    p = write(tmp_path, f"workspace: {tmp_path}/ws\nstate_dir: {tmp_path}/ws/state\nsingle_user: true\n")
    with pytest.raises(ValueError, match="workspace"):
        config.validate(config.load(ns(p), {}))


def test_public_url_rules(tmp_path):
    cfg = config.load(ns(write(tmp_path, f"single_user: true\nstate_dir: {tmp_path}/s\n")), {})
    config.validate(cfg)
    assert cfg.public_url == "http://127.0.0.1:8765" and cfg.mcp_url == "http://127.0.0.1:8765/mcp"
    base = f"state_dir: {tmp_path}/s\n"
    tls = f"tls_cert: {tmp_path}/c.pem\ntls_key: {tmp_path}/k.pem\n"
    with pytest.raises(ValueError, match="public_url"):
        config.validate(config.load(ns(write(tmp_path, base + "host: 0.0.0.0\n" + tls)), {}))
    with pytest.raises(ValueError, match="https"):
        config.validate(config.load(ns(write(tmp_path, base + "trusted_proxy: nginx\npublic_url: http://dk.example\n")), {}))
    cfg = config.load(ns(write(tmp_path, base + "host: 0.0.0.0\npublic_url: https://dk.example\n" + tls)), {})
    config.validate(cfg)
    assert cfg.mcp_url == "https://dk.example/mcp"


def test_non_loopback_needs_tls_or_proxy(tmp_path):
    p = write(tmp_path, f"state_dir: {tmp_path}/s\nhost: 0.0.0.0\npublic_url: https://dk.example\n")
    with pytest.raises(ValueError, match="tls_cert"):
        config.validate(config.load(ns(p), {}))


def test_port_zero_refused(tmp_path):
    p = write(tmp_path, f"port: 0\nsingle_user: true\nstate_dir: {tmp_path}/s\n")
    with pytest.raises(ValueError, match="port"):
        config.validate(config.load(ns(p), {}))


def test_models_block_parsed(tmp_path):
    p = write(tmp_path, "models: {backend: anthropic, secret: DK_TEAM_KEY}\n")
    cfg = config.load(ns(p), {})
    assert cfg.models.backend == "anthropic" and cfg.models.secret == "DK_TEAM_KEY"


NGINX = "instance: dk\nport: 8080\nbind: 127.0.0.1\npublic_url: https://docs.example.com\n"


def test_nginx_deployment_trusted_proxies(tmp_path):
    p = write(tmp_path, NGINX + f"state_dir: {tmp_path}/s\ntrusted_proxies: [127.0.0.1]\n")
    cfg = config.load(ns(p), {})
    config.validate(cfg)
    assert cfg.host == "127.0.0.1" and cfg.port == 8080 and cfg.trusted_proxies == ("127.0.0.1",)
    env = {"DOCKITCHEN_SERVER_TRUSTED_PROXIES": "10.0.0.1, 10.0.0.2", "DOCKITCHEN_SERVER_BIND": "0.0.0.0"}
    cfg = config.load(ns(p), env)
    assert cfg.trusted_proxies == ("10.0.0.1", "10.0.0.2") and cfg.host == "0.0.0.0"


def test_trusted_proxies_require_https_and_valid_ips(tmp_path):
    bad_url = write(tmp_path, f"state_dir: {tmp_path}/s\npublic_url: http://x.example\ntrusted_proxies: [127.0.0.1]\n")
    with pytest.raises(ValueError, match="https"):
        config.validate(config.load(ns(bad_url), {}))
    bad_ip = write(tmp_path, f"state_dir: {tmp_path}/s\npublic_url: https://x.example\ntrusted_proxies: [nope]\n")
    with pytest.raises(ValueError, match="trusted_proxies"):
        config.validate(config.load(ns(bad_ip), {}))
    assert config.load(ns(), {"HOME": str(tmp_path)}).trusted_proxies == ()


def test_host_and_bind_conflict(tmp_path):
    with pytest.raises(ValueError, match="host.*bind"):
        config.load(ns(write(tmp_path, "host: 0.0.0.0\nbind: 127.0.0.1\n")), {})
    assert config.load(ns(write(tmp_path, "host: 127.0.0.1\nbind: 127.0.0.1\n")), {}).host == "127.0.0.1"


def _validated(tmp_path, models):
    cfg = config.load(ns(write(tmp_path, f"single_user: true\nmodels:\n{models}")), {"HOME": str(tmp_path)})
    config.validate(cfg)


def test_api_model_without_a_price_refuses_startup(tmp_path):
    with pytest.raises(ValueError) as e:
        _validated(tmp_path, "  backend: anthropic\n  default: claude-new-9\n")
    assert "claude-new-9" in str(e.value) and "prices.py" in str(e.value)
    with pytest.raises(ValueError, match="claude-new-9"):
        _validated(tmp_path, "  steps:\n    s1: anthropic:claude-new-9\n")


def test_priced_and_subscription_models_pass(tmp_path):
    _validated(tmp_path, "  backend: anthropic\n  default: claude-sonnet-5-5\n")
    _validated(tmp_path, "  backend: claude-cli\n  default: claude-new-9\n")
    _validated(tmp_path, "  backend: codex-cli\n  roles:\n    writer: codex-cli:gpt-new\n")


def test_unnamed_roles_on_the_api_backend_are_checked(tmp_path, monkeypatch):
    from dockitchen.backends import prices
    monkeypatch.setattr(prices, "PRICES", {k: v for k, v in prices.PRICES.items() if k != "claude-opus-5-5"})
    with pytest.raises(ValueError, match="claude-opus-5-5"):        # the built-in judge model, named nowhere
        _validated(tmp_path, "  backend: anthropic\n  roles:\n    writer: claude-sonnet-5-5\n")


def test_models_naming_two_backends_is_a_config_error(tmp_path):
    with pytest.raises(ValueError, match="more than one backend"):
        _validated(tmp_path, "  backend: anthropic\n  roles:\n    x: codex-cli:gpt-new\n  default: claude-sonnet-5-5\n")


def test_server_backend_ignores_writer_backend_and_user_config(tmp_path, monkeypatch):
    monkeypatch.setenv("WRITER_BACKEND", "anthropic")
    cfg = config.load(ns(write(tmp_path, "single_user: true\nmodels:\n  default: claude-cli:claude-new-9\n")),
                      {"HOME": str(tmp_path)})
    assert config.resolved_backend(cfg) == "claude-cli"
    config.validate(cfg)        # unpriced, but not the API backend: no refusal
    bare = config.load(ns(write(tmp_path, "single_user: true\n")), {"HOME": str(tmp_path)})
    assert config.resolved_backend(bare) == "claude-cli"


# --- fix round 4: which backends a server may run, and litellm bills dollars ---

def test_plugin_backend_refused_on_a_server(tmp_path, monkeypatch):
    monkeypatch.delenv("WRITER_FAKE_RESPONSES", raising=False)
    with pytest.raises(ValueError) as e:
        _validated(tmp_path, "  backend: acme-llm\n  default: acme-1\n")
    assert "acme-llm" in str(e.value) and "claude-cli" in str(e.value)
    with pytest.raises(ValueError, match="acme-llm"):
        _validated(tmp_path, "  default: acme-llm:acme-1\n")
    with pytest.raises(ValueError, match="fake"):       # the test backend, outside its test mechanism
        _validated(tmp_path, "  backend: fake\n")


def test_fake_backend_allowed_only_under_its_test_mechanism(tmp_path, monkeypatch):
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(tmp_path / "responses.json"))
    _validated(tmp_path, "  backend: fake\n")


def test_litellm_with_an_unpriced_model_refuses_startup(tmp_path):
    with pytest.raises(ValueError) as e:
        _validated(tmp_path, "  backend: litellm\n  default: openai/gpt-new\n")
    assert "openai/gpt-new" in str(e.value) and "prices.py" in str(e.value)
    with pytest.raises(ValueError, match="openai/gpt-new"):
        _validated(tmp_path, "  roles:\n    writer: litellm:openai/gpt-new\n")


def test_litellm_with_priced_models_passes(tmp_path):
    _validated(tmp_path, "  backend: litellm\n  default: anthropic/claude-sonnet-5-5\n")
    _validated(tmp_path, "  backend: litellm\n")        # the built-in roles, bare Anthropic ids


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "10.0.0.2", "dk.example.com", "127.0.0.2"])
def test_single_user_refuses_a_non_loopback_host(tmp_path, host):
    """SECURITY.md server-local-only (fix round 1): single-user mode listens on loopback only, even with TLS and an
    https public_url set; network access is team mode."""
    tls = f"tls_cert: {tmp_path}/c.pem\ntls_key: {tmp_path}/k.pem\n"
    p = write(tmp_path, f"state_dir: {tmp_path}/s\nsingle_user: true\nhost: '{host}'\npublic_url: https://dk.example\n"
                        + tls)
    with pytest.raises(ValueError, match="single-user mode listens on 127.0.0.1, ::1 or localhost only") as e:
        config.validate(config.load(ns(p), {}))
    assert "team mode" in str(e.value)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_single_user_accepts_loopback_hosts(tmp_path, host):
    config.validate(config.load(ns(write(tmp_path, f"state_dir: {tmp_path}/s\nsingle_user: true\nhost: '{host}'\n")),
                                {}))


def test_notify_bare_on_loads(tmp_path):
    """0.5.1: `on:` unquoted, as docs/server/notifications.md writes it, is a rule (YAML 1.1 reads the key as true)."""
    from dockitchen import notify
    p = write(tmp_path, f"state_dir: {tmp_path}/s\nnotify:\n  - on: [job_failed, job_waiting]\n    kind: slack\n"
                        "    secret: SLACK_HOOK\n")
    cfg = config.load(ns(p), {})
    assert notify.rules_from(list(cfg.notify)) == \
        (notify.Rule(on=("job_failed", "job_waiting"), kind="slack", secret="SLACK_HOOK"),)


@pytest.mark.parametrize("rules, msg", [
    ("  - on: [job_failed]\n    kind: email\n    secret: X\n", "kind 'email' is not a notifier this server runs"),
    ("  - on: [job_failed]\n    kind: e mail\n    secret: X\n", "kind must be a notifier's name"),
    ("  - on: [deploy]\n    kind: slack\n    secret: X\n", "unknown event 'deploy'"),
    ("  - slack\n", "must be a mapping"),
    ("  - on: [job_failed]\n    kind: slack\n    url: https://hooks.example.test/x\n", "put the URL in a secret"),
])
def test_bad_notify_rule_fails_load_naming_the_config(tmp_path, rules, msg):
    p = write(tmp_path, f"state_dir: {tmp_path}/s\nnotify:\n{rules}")
    with pytest.raises(ValueError, match=msg) as e:
        config.load(ns(p), {})
    assert str(e.value).startswith(f"{p}: notify") or f"never in {p}" in str(e.value)
    assert "workspace" not in str(e.value) and "hooks.example.test" not in str(e.value)


# ---- code_approval: ask (the default) or off (DOCKITCHEN_TRUST=all for the server and its workers)

@pytest.mark.parametrize("text, want", [("", "ask"), ("code_approval: ask\n", "ask"), ("code_approval: off\n", "off"),
                                        ("code_approval: 'off'\n", "off"), ("code_approval: OFF\n", "off"),
                                        ("code_approval: \"Ask\"\n", "ask"), ("code_approval: no\n", "off"),
                                        ("code_approval: false\n", "off")])
def test_code_approval_loads(tmp_path, text, want):
    cfg = config.load(ns(write(tmp_path, f"single_user: true\nstate_dir: {tmp_path}/s\n{text}")), {})
    config.validate(cfg)
    assert cfg.code_approval == want


def test_code_approval_from_the_environment(tmp_path):
    p = write(tmp_path, "code_approval: ask\n")
    assert config.load(ns(p), {"DOCKITCHEN_SERVER_CODE_APPROVAL": "off"}).code_approval == "off"
    assert config.load(ns(p), {"DOCKITCHEN_SERVER_CODE_APPROVAL": "'OFF'"}).code_approval == "off"
    assert config.load(ns(p), {"DOCKITCHEN_SERVER_CODE_APPROVAL": "false"}).code_approval == "false"   # refused


@pytest.mark.parametrize("value", ["on", "yes", "true", "True"])
def test_a_yaml_true_is_refused_not_taken_as_ask(tmp_path, value):
    cfg = config.load(ns(write(tmp_path, f"single_user: true\nstate_dir: {tmp_path}/s\ncode_approval: {value}\n")), {})
    with pytest.raises(ValueError, match="code_approval 'true' must be one of: ask, off"):
        config.validate(cfg)


@pytest.mark.parametrize("value", ["never", "all", "''"])
def test_unknown_code_approval_refused(tmp_path, value):
    cfg = config.load(ns(write(tmp_path, f"single_user: true\nstate_dir: {tmp_path}/s\ncode_approval: {value}\n")), {})
    with pytest.raises(ValueError, match="code_approval .* must be one of: ask, off"):
        config.validate(cfg)


def test_trust_env_off_sets_trust_all_and_honors_the_variable(tmp_path):
    off = config.load(ns(write(tmp_path, "code_approval: off\n")), {})
    ask = config.load(ns(), {})
    assert config.trust_env(off, {}) == {"DOCKITCHEN_TRUST": "all"}
    assert config.trust_env(ask, {}) == {}
    assert config.trust_env(off, {"DOCKITCHEN_TRUST": "refuse"}) == {}      # the variable, when set, wins


def test_publish_defaults_to_no_push(tmp_path):
    """0.5.2: `publish:` is off unless set, so an install without it publishes as before."""
    cfg = config.load(ns(), {"HOME": str(tmp_path)})
    assert cfg.publish == config.PublishSetting(site_repo=None, push="off")
    assert config.publish_env(cfg) == {"DOCKITCHEN_SITE_PUSH": "off", "DOCKITCHEN_AGENTS_LIVE": "1"}


def test_publish_push_needs_a_git_clone(tmp_path):
    import subprocess
    base = f"state_dir: {tmp_path}/s\nsingle_user: true\n"
    with pytest.raises(ValueError, match="set publish.site_repo"):
        config.validate(config.load(ns(write(tmp_path, base + "publish: {push: main}\n")), {}))
    with pytest.raises(ValueError, match="is not a git clone"):
        config.validate(config.load(ns(write(tmp_path, base + f"publish: {{push: main, site_repo: {tmp_path}/nope}}\n")),
                                    {}))
    site = tmp_path / "site"
    subprocess.run(["git", "init", "-q", str(site)], check=True)
    cfg = config.load(ns(write(tmp_path, base + f"publish:\n  site_repo: {site}\n  push: main\n")), {})
    config.validate(cfg)
    assert cfg.publish.push == "main" and cfg.publish.site_repo == site
    assert config.publish_env(cfg) == {"DOCKITCHEN_SITE_PUSH": "main", "DOCKITCHEN_SITE_REPO": str(site),
                                       "DOCKITCHEN_AGENTS_LIVE": "1"}


@pytest.mark.parametrize("raw, msg", [
    ("publish: {push: 'main; rm -rf'}\n", "publish.push must be off or a branch name"),
    ("publish: {site_repo: /x, branch: main}\n", "publish: unknown keys"),
    ("publish: main\n", "publish: must be a mapping"),
    ("publish: {push: true}\n", "publish.push must be off or a branch name"),
    ("publish: {push: 3}\n", "publish.push must be off or a branch name"),
    ("publish: {push: HEAD}\n", "publish.push must be off or a branch name"),
    ("publish: {push: 'a..b'}\n", "publish.push must be off or a branch name"),
    ("publish: {push: x.lock}\n", "publish.push must be off or a branch name"),
])
def test_bad_publish_setting_refused(tmp_path, raw, msg):
    with pytest.raises(ValueError, match=msg):
        config.load(ns(write(tmp_path, f"state_dir: {tmp_path}/s\n{raw}")), {})


def test_publish_secrets_and_private_hosts(tmp_path):
    """0.7 P0: `publish.secrets` binds a PUBLISH_* secret to one host; `publish.allow_private_hosts` lists the
    exceptions to the public-address rule. Both reach the server and its workers as JSON variables."""
    import json

    from dockitchen.backends import env as backend_env
    raw = ("publish:\n  secrets: {PUBLISH_GHOST_KEY: Ghost.Example.com, PUBLISH_HOOK: '10.0.0.5'}\n"
           "  allow_private_hosts: [wiki.internal, 10.20.0.0/16, '::1', 192.168.1.9]\n")
    cfg = config.load(ns(write(tmp_path, f"state_dir: {tmp_path}/s\n{raw}")), {})
    assert cfg.publish.secrets == {"PUBLISH_GHOST_KEY": "ghost.example.com", "PUBLISH_HOOK": "10.0.0.5"}
    assert cfg.publish.allow_private_hosts == ("wiki.internal", "10.20.0.0/16", "::1", "192.168.1.9")
    env = config.publish_env(cfg)
    assert json.loads(env["DOCKITCHEN_PUBLISH_SECRET_HOSTS"]) == cfg.publish.secrets
    assert json.loads(env["DOCKITCHEN_PUBLISH_ALLOW_PRIVATE"]) == list(cfg.publish.allow_private_hosts)
    assert set(backend_env.tuning(env)) >= {"DOCKITCHEN_PUBLISH_SECRET_HOSTS", "DOCKITCHEN_PUBLISH_ALLOW_PRIVATE"}


@pytest.mark.parametrize("raw, msg", [
    ("publish: {secrets: [PUBLISH_X]}\n", "publish.secrets must map"),
    ("publish: {secrets: {ANTHROPIC_API_KEY: api.example.com}}\n", "not a variable that starts with PUBLISH_"),
    ("publish: {secrets: {publish_x: a.example.com}}\n", "not a variable that starts with PUBLISH_"),
    ("publish: {secrets: {PUBLISH_X: 'https://a.example.com'}}\n", "must be a host such as"),
    ("publish: {secrets: {PUBLISH_X: 'a.example.com:443'}}\n", "must be a host such as"),
    ("publish: {secrets: {PUBLISH_X: 3}}\n", "must be a host such as"),
    ("publish: {allow_private_hosts: wiki.internal}\n", "must be a list"),
    ("publish: {allow_private_hosts: ['http://wiki.internal/']}\n", "must be a host name, an address or a network"),
    ("publish: {allow_private_hosts: [10.0.0.0/99]}\n", "is not a network"),
    ("publish: {allow_private_hosts: [169.254.169.254]}\n", "cloud metadata address"),
    ("publish: {allow_private_hosts: ['fd00:ec2::254']}\n", "cloud metadata address"),
    ("publish: {allow_private_hosts: [169.254.0.0/16]}\n", "holds a cloud metadata address"),
])
def test_bad_publish_network_setting_refused(tmp_path, raw, msg):
    with pytest.raises(ValueError, match=msg):
        config.load(ns(write(tmp_path, f"state_dir: {tmp_path}/s\n{raw}")), {})


def test_publish_site_repo_must_be_a_clone_of_its_own(tmp_path):
    """A folder inside another repo (the workspace, say) is refused: the server would push that repo."""
    import subprocess
    repo = tmp_path / "ws"
    (repo / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    base = f"state_dir: {tmp_path}/s\nsingle_user: true\n"
    with pytest.raises(ValueError, match="folder inside the git repo"):
        config.validate(config.load(ns(write(tmp_path, base + f"publish: {{push: main, site_repo: {repo}/sub}}\n")),
                                    {}))


def test_site_repo_setting_reaches_workers_and_the_workspace(tmp_path, monkeypatch):
    """The server's clone replaces the workspace file's `site_repo` (the server and its workers: TUNING)."""
    from dockitchen import workspace
    from dockitchen.backends import env as backend_env
    (tmp_path / "dockitchen.workspace.yaml").write_text("site_repo: ../laptop-site\n")
    monkeypatch.delenv("DOCKITCHEN_SITE_REPO", raising=False)
    assert workspace.settings(tmp_path).site_repo.name == "laptop-site"
    monkeypatch.setenv("DOCKITCHEN_SITE_REPO", str(tmp_path / "server-site"))
    monkeypatch.setenv("DOCKITCHEN_SITE_PUSH", "main")
    assert workspace.settings(tmp_path).site_repo == tmp_path / "server-site"
    assert backend_env.tuning()["DOCKITCHEN_SITE_REPO"] == str(tmp_path / "server-site")
    assert backend_env.tuning()["DOCKITCHEN_SITE_PUSH"] == "main"


def test_packs_allow_urls_is_checked_when_the_config_loads(tmp_path):
    """0.7 (decision C): `packs: allow_urls:` lists pack repos a team server takes from outside a trusted index."""
    import argparse

    import pytest
    import yaml

    from dockitchen.server import config as server_config

    def load(packs):
        p = tmp_path / "c.yaml"
        p.write_text(yaml.safe_dump({"instance": "team", "packs": packs}))
        return server_config.load(argparse.Namespace(config=str(p)))
    cfg = load({"allow_urls": ["https://git.example.com/team/seo-pack", "git@git.example.com:team/legal.git"]})
    assert cfg.pack_urls == ("https://git.example.com/team/seo-pack", "git@git.example.com:team/legal.git")
    assert "DOCKITCHEN_PACKS_ALLOW_URLS" in server_config.packs_env(cfg)
    for bad, msg in ((["http://git.example.com/x"], "https"), (["https://me:tok@git.example.com/x"], "token"),
                     (["/srv/packs/x"], "not a folder"), ("https://x", "list"), ([""], "not a git URL")):
        with pytest.raises(ValueError, match=msg):
            load({"allow_urls": bad})
    with pytest.raises(ValueError, match="unknown keys"):
        load({"allow": []})


def test_site_repo_owned_by_another_account_still_counts_as_a_clone_for_root(tmp_path, monkeypatch):
    """0.7.2: `sudo dockitchen serve service install` checks a site_repo that belongs to the service account. git's
    safe.directory check ("dubious ownership") made it look like no clone at all; run as root, the read-only check
    trusts it."""
    import os
    import subprocess
    repo = tmp_path / "site"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")     # git's own knob: act as if another user owns it
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    base = f"state_dir: {tmp_path}/s\nsingle_user: true\n"
    config.validate(config.load(ns(write(tmp_path, base + f"publish: {{push: main, site_repo: {repo}}}\n")), {}))


def test_serve_refuses_a_site_repo_owned_by_another_account(tmp_path, monkeypatch):
    """0.7.2 server/CLI review: serve (and `serve check`) as the service account is not trusted past git's ownership
    check: a clone that belongs to another account would fail the first publish with "dubious ownership", so the
    config is refused now, naming the owner and the chown that fixes it."""
    import os
    import subprocess
    if not hasattr(os, "geteuid"):
        pytest.skip("no POSIX owners here")
    repo = tmp_path / "site"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setattr(config, "_owner_uid", lambda p: os.geteuid() + 12345)
    base = f"state_dir: {tmp_path}/s\nsingle_user: true\n"
    with pytest.raises(ValueError, match=rf"(?s)publish.site_repo {repo} belongs to uid {os.geteuid() + 12345}.*"
                                         rf"chown -R \S+: {repo}"):
        config.validate(config.load(ns(write(tmp_path, base + f"publish: {{push: main, site_repo: {repo}}}\n")), {}))


def test_serve_does_not_trust_a_clone_git_calls_dubious(tmp_path, monkeypatch):
    """Not root: no safe.directory trust is added, so git's own refusal shows (as the first publish would meet it)."""
    import os
    import subprocess
    repo = tmp_path / "site"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    # A machine-wide `safe.directory = *` (GitHub's runners have one) would trust every clone: read no git config
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setattr(os, "geteuid", lambda: 4242, raising=False)
    monkeypatch.setattr(config, "_owner_uid", lambda p: 4242)
    base = f"state_dir: {tmp_path}/s\nsingle_user: true\n"
    with pytest.raises(ValueError, match="dubious ownership"):
        config.validate(config.load(ns(write(tmp_path, base + f"publish: {{push: main, site_repo: {repo}}}\n")), {}))


def test_site_repo_refusal_says_what_git_said(tmp_path):
    """When the check fails, the message carries git's own reason, not just "not a git clone"."""
    plain = tmp_path / "plain"
    plain.mkdir()
    base = f"state_dir: {tmp_path}/s\nsingle_user: true\n"
    with pytest.raises(ValueError, match=r"(?s)is not a git clone.*git says: .*not a git repository"):
        config.validate(config.load(ns(write(tmp_path, base + f"publish: {{push: main, site_repo: {plain}}}\n")), {}))
