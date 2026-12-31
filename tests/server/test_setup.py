"""`dockitchen serve setup` (0.8): the answers it takes, the files it writes, and what it does with the documents' repo.
Real git on local folders and, once, the real embedded Postgres; no network and no model call."""
from __future__ import annotations

import argparse
import datetime as dt
import io
import os
import subprocess
import sys

import pytest
import yaml

from dockitchen import providers
from dockitchen.server import cli as server_cli
from dockitchen.server import config as config_mod
from dockitchen.server import service, setup

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a team server runs on Linux or macOS")
PASSWORD = "correct horse battery"
KEY = "sk-ant-test-0123456789"


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def host(tmp_path, monkeypatch):
    """An ordinary account with a key in its environment; admins are recorded, not made. Returns the admins."""
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv(service.UNIT_DIR_ENV, str(tmp_path / "units"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    for k in (config_mod.GOOGLE_ID_ENV, config_mod.GOOGLE_SECRET_ENV):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(setup, "_need_extra", lambda provider: None)
    monkeypatch.setattr(providers, "check_key", lambda provider, key: None)
    made = []
    monkeypatch.setattr(server_cli, "create_admin", lambda cfg, email, name, pw, user_id=None: made.append(
        (email, name, pw)))
    return made


def run(monkeypatch, root, *extra, password=PASSWORD):
    monkeypatch.setattr(sys, "stdin", io.StringIO(password + "\n"))
    return server_cli.main(["setup", "--dir", str(root), "--url", "dk.example.com", "--admin-email", "Ana@Example.com",
                            "--provider", "anthropic", "--password-stdin", *extra])


def bare(tmp_path, name="content.git"):
    git("init", "-q", "--bare", "-b", "main", name, cwd=tmp_path)
    return tmp_path / name


def test_it_writes_a_config_the_server_takes(host, tmp_path, monkeypatch, capsys):
    root = tmp_path / "team"
    assert run(monkeypatch, root, "--port", "8123") == 0
    cfg = config_mod.load(argparse.Namespace(config=str(root / "config.yaml")), environ={})
    config_mod.validate(cfg)
    assert (cfg.instance, cfg.port, cfg.host) == ("team", 8123, "127.0.0.1")
    assert cfg.public_url == "https://dk.example.com" and cfg.trusted_proxies == ("127.0.0.1",)
    assert cfg.admins == ("ana@example.com",) and cfg.models.backend == "anthropic"
    assert cfg.budgets == config_mod.Budgets()
    assert host == [("ana@example.com", "ana", PASSWORD)]
    assert (root / "workspace" / "dockitchen.workspace.yaml").is_file()
    assert git("log", "--format=%s", cwd=root / "workspace") == setup.FIRST_COMMIT
    assert not list(root.glob("*.new"))


def test_secrets_are_only_in_the_private_env_file(host, tmp_path, monkeypatch, capsys):
    root = tmp_path / "team"
    assert run(monkeypatch, root) == 0
    out = capsys.readouterr()
    assert config_mod.read_env_file(root / "server.env") == {"ANTHROPIC_API_KEY": KEY}
    assert (root / "server.env").stat().st_mode & 0o777 == 0o600 and root.stat().st_mode & 0o777 == 0o700
    for text in (out.out, out.err, (root / "config.yaml").read_text(), (root / "nginx.conf").read_text()):
        assert KEY not in text and PASSWORD not in text


def test_a_server_that_is_set_up_is_never_changed(host, tmp_path, monkeypatch, capsys):
    root = tmp_path / "team"
    root.mkdir()
    (root / "config.yaml").write_text("mine\n")
    assert run(monkeypatch, root) == 2
    assert "never changes" in capsys.readouterr().err
    assert (root / "config.yaml").read_text() == "mine\n" and [p.name for p in root.iterdir()] == ["config.yaml"]


def test_a_failure_leaves_no_config_and_the_next_run_goes_on(host, tmp_path, monkeypatch, capsys):
    root = tmp_path / "team"

    def broken(*a, **k):
        raise OSError("no database")
    with monkeypatch.context() as m:
        m.setattr(server_cli, "create_admin", broken)
        assert run(m, root) == 2
    assert not (root / "config.yaml").exists() and not list(root.glob("*.new"))
    head = git("rev-parse", "HEAD", cwd=root / "workspace")

    def exists(cfg, email, name, pw, user_id=None):
        raise ValueError(f"an account for {email} exists")
    monkeypatch.setattr(server_cli, "create_admin", exists)
    assert run(monkeypatch, root) == 0
    assert "password given then" in capsys.readouterr().out
    assert git("rev-parse", "HEAD", cwd=root / "workspace") == head


def test_root_is_refused_with_what_to_do(host, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert run(monkeypatch, tmp_path / "team") == 2
    assert "useradd" in capsys.readouterr().err and not (tmp_path / "team").exists()


@pytest.mark.parametrize("args, said", [
    (["--url", "http://dk.example.com"], "https://"),
    (["--url", "https://dk.example.com:8443"], "no port"),
    (["--url", "https://a.example.com;evil"], "host name"),
    (["--admin-email", "ana"], "not an email"),
    (["--instance", "Team"], "lowercase"),
    (["--port", "80"], "1024"),
    (["--repo", "https://me:token@git.example.com/a/b.git"], "leave the login out"),
    (["--repo", "--upload-pack=x"], "expected one argument"),
    (["--repo", "ext::sh -c x"], "SSH address"),
    (["--google-domain", "not a domain"], "domain name"),
    (["--google-domain", "example.com"], "DOCKITCHEN_GOOGLE_CLIENT_ID is needed"),
    (["--provider", "acme"], "one of"),
])
def test_bad_answers_write_nothing(host, tmp_path, monkeypatch, capsys, args, said):
    try:
        code = run(monkeypatch, tmp_path / "team", *args)
    except SystemExit as e:         # argparse's own refusal
        code = e.code
    assert code == 2 and said in capsys.readouterr().err
    assert not (tmp_path / "team").exists() and host == []


def test_a_missing_answer_names_its_flag(host, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert server_cli.main(["setup", "--dir", str(tmp_path / "t"), "--provider", "anthropic"]) == 2
    assert "--url is needed" in capsys.readouterr().err


def test_weak_password_and_refused_key(host, tmp_path, monkeypatch, capsys):
    assert run(monkeypatch, tmp_path / "team", password="password") == 2
    assert "commonly used" in capsys.readouterr().err

    def refuse(provider, key):
        raise providers.KeyRefused("Anthropic did not accept this key")
    monkeypatch.setattr(providers, "check_key", refuse)
    assert run(monkeypatch, tmp_path / "team") == 2
    err = capsys.readouterr().err
    assert "did not accept" in err and KEY not in err and not (tmp_path / "team").exists()
    assert run(monkeypatch, tmp_path / "team", "--no-key-check") == 0


def test_an_unreachable_provider_is_not_a_bad_key(host, tmp_path, monkeypatch, capsys):
    def offline(provider, key):
        raise providers.KeyUnreachable("Could not reach Anthropic.")
    monkeypatch.setattr(providers, "check_key", offline)
    assert run(monkeypatch, tmp_path / "team") == 2
    assert "--no-key-check" in capsys.readouterr().err


def test_the_missing_package_is_named(monkeypatch):
    monkeypatch.setattr(setup.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(ValueError, match=r"dockitchen\[anthropic,litellm\]"):
        setup._need_extra("openai")


def test_claude_code_gets_the_token_and_its_end(host, tmp_path, monkeypatch):
    monkeypatch.setenv(setup.CLAUDE_TOKEN, "oat-token")
    seen = []
    monkeypatch.setattr(providers, "check_claude_code", lambda env: seen.append(env))
    root = tmp_path / "team"
    assert run(monkeypatch, root, "--provider", "claude-code") == 0
    assert seen[0][setup.CLAUDE_TOKEN] == "oat-token" and "ANTHROPIC_API_KEY" not in seen[0]
    models = yaml.safe_load((root / "config.yaml").read_text())["models"]
    assert models["backend"] == "claude-cli"
    assert models["subscription"] == {"owner": "ana@example.com", "made": dt.date.today().isoformat()}


def test_google_sign_in(host, tmp_path, monkeypatch):
    monkeypatch.setenv(config_mod.GOOGLE_ID_ENV, "123.apps.example.com")
    monkeypatch.setenv(config_mod.GOOGLE_SECRET_ENV, "s3cret")
    root = tmp_path / "team"
    assert run(monkeypatch, root, "--google-domain", "example.com") == 0
    assert yaml.safe_load((root / "config.yaml").read_text())["signin"] == {"google_domain": "example.com"}
    assert config_mod.read_env_file(root / "server.env")[config_mod.GOOGLE_SECRET_ENV] == "s3cret"


def test_setup_takes_no_config_flag(host, tmp_path, capsys):
    assert server_cli.main(["--config", str(tmp_path / "c.yaml"), "setup"]) == 2
    assert "--dir" in capsys.readouterr().err


# ---- the documents' repo

def test_an_empty_repo_gets_the_starter_kit(host, tmp_path, monkeypatch):
    repo, root = bare(tmp_path), tmp_path / "team"
    assert run(monkeypatch, root, "--repo", str(repo), "--git-email", "bot@example.com") == 0
    assert git("log", "--format=%s|%ae", "main", cwd=repo) == f"{setup.FIRST_COMMIT}|bot@example.com"
    assert git("rev-parse", "--abbrev-ref", "main@{upstream}", cwd=root / "workspace") == "origin/main"


def test_a_workspace_repo_is_cloned_as_it_is(host, tmp_path, monkeypatch, capsys):
    repo = bare(tmp_path)
    assert run(monkeypatch, tmp_path / "one", "--repo", str(repo)) == 0
    before = git("rev-parse", "main", cwd=repo)
    assert run(monkeypatch, tmp_path / "two", "--repo", str(repo), "--instance", "two") == 0
    assert git("rev-parse", "main", cwd=repo) == before == git("rev-parse", "HEAD", cwd=tmp_path / "two" / "workspace")
    assert "not push" not in capsys.readouterr().out


def test_a_repo_that_is_not_a_workspace_is_left_alone(host, tmp_path, monkeypatch, capsys):
    repo, work = bare(tmp_path), tmp_path / "w"
    git("clone", "-q", str(repo), str(work), cwd=tmp_path)
    (work / "README.md").write_text("mine\n")
    git("add", "-A", cwd=work)
    git("-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-qm", "mine", cwd=work)
    git("push", "-q", "origin", "HEAD:main", cwd=work)
    assert run(monkeypatch, tmp_path / "team", "--repo", str(repo)) == 2
    assert "not a DocKitchen workspace" in capsys.readouterr().err
    assert git("log", "--format=%s", "main", cwd=repo) == "mine" and host == []


def test_no_right_to_push_stops_the_setup(host, tmp_path, monkeypatch, capsys):
    repo = bare(tmp_path)
    hook = repo / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho read only >&2\nexit 1\n")
    hook.chmod(0o755)
    assert run(monkeypatch, tmp_path / "team", "--repo", str(repo)) == 2
    assert "cannot push" in capsys.readouterr().err and not (tmp_path / "team" / "config.yaml").exists()
    hook.unlink()
    assert run(monkeypatch, tmp_path / "team", "--repo", str(repo)) == 0


def test_another_folder_in_the_way_is_not_touched(host, tmp_path, monkeypatch, capsys):
    ws = tmp_path / "team" / "workspace"
    ws.mkdir(parents=True)
    (ws / "notes.txt").write_text("mine\n")
    assert run(monkeypatch, tmp_path / "team") == 2
    assert run(monkeypatch, tmp_path / "team", "--repo", str(bare(tmp_path))) == 2
    assert [p.name for p in ws.iterdir()] == ["notes.txt"]


@pytest.mark.skipif(not (setup.shutil.which("ssh-keygen") and setup.shutil.which("ssh")), reason="needs openssh")
def test_an_ssh_repo_gets_a_deploy_key_of_its_own(host, tmp_path, monkeypatch, capsys):
    """With no one to ask, the first run makes the key and stops with its public half; the next uses the same key."""
    root, repo = tmp_path / "team", "git@git.example.com:acme/content.git"
    assert run(monkeypatch, root, "--repo", repo) == 2
    err = capsys.readouterr().err
    public = (root / "deploy_key.pub").read_text().strip()
    assert public in err and "write access" in err and "PRIVATE KEY" not in err
    assert (root / "deploy_key").stat().st_mode & 0o777 == 0o600
    real, target = setup._git, bare(tmp_path)

    def over_ssh(a, *args, cwd=None):
        return real(a, *("-c", f"url.{target}.insteadOf={repo}"), *args, cwd=cwd)
    monkeypatch.setattr(setup, "_git", over_ssh)
    monkeypatch.setattr(setup, "_said", lambda p: p.stderr)
    assert run(monkeypatch, root, "--repo", repo) == 0
    assert (root / "deploy_key.pub").read_text().strip() == public
    ssh = git("config", "core.sshCommand", cwd=root / "workspace")
    assert str(root / "deploy_key") in ssh and "accept-new" not in ssh


def test_addresses():
    for ok in ("git@github.com:acme/content.git", "ssh://git@git.example.com:2222/acme/content.git",
               "https://git.example.com/acme/content.git", "/srv/git/content.git"):
        assert setup.clean_repo(ok) == ok
    for bad in ("-oProxyCommand=x", "git@-oProxyCommand=x:a", "ssh://-oProxyCommand=x/a", "http://git.example.com/a",
                "file:///srv/x", "content"):
        with pytest.raises(ValueError):
            setup.clean_repo(bad)


# ---- asking at a terminal

def test_the_questions_are_asked_again_until_they_are_right(host, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    typed = iter([str(tmp_path / "team"), "9", "1", "http://x.example.com", "x.example.com", "ana@example.com",
                  "Ana Ruiz", "", ""])
    hidden = iter(["password", PASSWORD, "other", PASSWORD, PASSWORD, "has a space", KEY])
    asker = setup.Asker(True, ask=lambda q: next(typed), ask_secret=lambda q: next(hidden), environ={})
    a = setup.collect(server_cli._parser().parse_args(["setup"]), asker)
    assert (a.url, a.email, a.name, a.password) == ("https://x.example.com", "ana@example.com", "Ana Ruiz", PASSWORD)
    assert a.repo is None and a.google_domain is None and a.secrets == {"ANTHROPIC_API_KEY": KEY}
    assert KEY not in repr(a) and PASSWORD not in repr(a) and KEY not in capsys.readouterr().out
    assert next(typed, None) is None and next(hidden, None) is None


# ---- nginx, the env file, the service

def _answers(tmp_path, instance="team"):
    return setup.Answers(root=tmp_path / instance, instance=instance, port=8080, url="https://dockitchen.example.com",
                         email="ana@example.com", name="Ana", password=PASSWORD, repo=None,
                         git_email="ana@example.com", provider="anthropic", google_domain=None, secrets={})


def test_nginx_is_the_docs_example_filled_in(tmp_path):
    """What the install page shows and what setup writes stay the same server blocks."""
    page = (setup.Path(__file__).parents[2] / "docs" / "server" / "install.md").read_text(encoding="utf-8")
    shown = page.split("```nginx\n", 1)[1].split("```", 1)[0]
    ours = setup.nginx_text(_answers(tmp_path)).replace("dk_uri_team", "dk_uri").replace(
        "dockitchen_team", "dockitchen").replace("dockitchen-team.access", "dockitchen.access")

    def lines(text):
        return [s for s in (line.strip() for line in text.splitlines()) if s and not s.startswith("#")]
    assert lines(ours) == lines(shown)


def test_the_sudo_command_leaves_no_files_of_roots_in_the_install(tmp_path, monkeypatch):
    """Root's .pyc files in the account's install stopped its next upgrade with "Permission denied" (0.7.2, 0.8)."""
    a = setup.Answers(root=tmp_path / "team", instance="team", port=8080, url="https://dk.example.com",
                      email="ana@example.com", name="Ana", password=PASSWORD, repo=None, git_email="ana@example.com",
                      provider="anthropic", google_domain=None, secrets={})
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    line = next(s for s in setup.next_steps(a).splitlines() if "service install" in s)
    assert line.strip().startswith("sudo env PYTHONDONTWRITEBYTECODE=1 /") and " --system --user " in line
    monkeypatch.setattr(service, "_kind", lambda: "launchd")
    assert "sudo env" not in setup.next_steps(a)


def test_two_instances_share_no_nginx_name(tmp_path):
    a, b = (setup.nginx_text(_answers(tmp_path, n)) for n in ("team", "lab-2"))
    assert "log_format dockitchen_team " in a and "log_format dockitchen_lab_2 " in b
    assert "dk_uri_team" in a and "dk_uri_lab_2" in b


def test_env_file_reading(tmp_path):
    f = tmp_path / "server.env"
    f.write_text("# a comment\n\nA=1\nB = 'two words'\nC=x=y#z\n")
    assert config_mod.read_env_file(f) == {"A": "1", "B": "two words", "C": "x=y#z"}
    f.write_text("A=1\nsk-ant-pasted-alone\n")
    with pytest.raises(ValueError, match="line 2") as e:
        config_mod.read_env_file(f)
    assert "sk-ant" not in str(e.value)


@pytest.mark.parametrize("kind", ["systemd", "launchd"])
def test_the_service_reads_the_env_file(host, tmp_path, monkeypatch, capsys, kind):
    """The unit names the file and holds no secret. Google's client comes from the file too, so the check passes."""
    monkeypatch.setattr(service, "_kind", lambda: kind)
    monkeypatch.setenv(config_mod.GOOGLE_ID_ENV, "123.apps.example.com")
    monkeypatch.setenv(config_mod.GOOGLE_SECRET_ENV, "s3cret")
    root, venv = tmp_path / "team", tmp_path / "venv"
    assert run(monkeypatch, root, "--google-domain", "example.com") == 0
    monkeypatch.setenv(config_mod.GOOGLE_ID_ENV, "")
    monkeypatch.setenv(config_mod.GOOGLE_SECRET_ENV, "")
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "dockitchen").write_text("")
    args = ["service", "install", "--config", str(root / "config.yaml"), "--venv", str(venv)]
    assert server_cli.main(args) == 2       # without the file: Google's client is missing
    assert server_cli.main([*args, "--env-file", str(root / "server.env")]) == 0
    text = (tmp_path / "units" / service.unit_name("team", kind)).read_text()
    assert str(root.resolve() / "server.env") in text and "s3cret" not in text and KEY not in text
    assert ("EnvironmentFile=" in text) == (kind == "systemd")
    assert service.installed()[yaml.safe_load((root / "config.yaml").read_text())["port"]][0] == "team"


def test_serve_env_file_wins_over_the_shell(host, tmp_path, monkeypatch):
    from dockitchen import server
    env, cfg = tmp_path / "server.env", tmp_path / "config.yaml"
    env.write_text("ANTHROPIC_API_KEY=from-the-file\nDOCKITCHEN_SERVER_PORT=8199\n")
    cfg.write_text("instance: team\n")
    monkeypatch.setenv("DOCKITCHEN_SERVER_PORT", "8198")
    seen = {}
    monkeypatch.setattr(server, "run", lambda c: seen.update(port=c.port, key=os.environ["ANTHROPIC_API_KEY"]) or 0)
    assert server_cli.main(["--env-file", str(env), "--config", str(cfg)]) == 0
    assert seen == {"port": 8199, "key": "from-the-file"}
    assert server_cli.main(["--env-file", str(tmp_path / "none"), "--config", str(cfg)]) == 2


def test_the_real_database_gets_the_admin(tmp_path, monkeypatch, host):
    """Once with nothing stubbed but the key check: the admin is in the instance's own Postgres."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from dockitchen.server import db, passwords, pg
    from dockitchen.server.models import Account
    monkeypatch.undo()
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv(service.UNIT_DIR_ENV, str(tmp_path / "units"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(setup, "_refuse_host", lambda: None)
    monkeypatch.setattr(setup, "_need_extra", lambda provider: None)
    root = tmp_path / "team"
    assert run(monkeypatch, root, "--no-key-check") == 0
    pgdata = root / "state" / "pgdata"
    engine = db.init_engine(pg.start(pgdata))
    try:
        with Session(engine) as s:
            acct = s.scalars(select(Account)).one()
            assert (acct.email, acct.role, acct.state) == ("ana@example.com", "admin", "active")
            assert passwords.verify(PASSWORD, acct.password_hash)
    finally:
        engine.dispose()
        pg.stop(pgdata)
