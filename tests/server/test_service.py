"""Step 2.6 M1, Task 25: `dockitchen serve service install`: one unit per instance (launchd, systemd --user, and
systemd --system for a host), a port or an instance name claimed once, and the text of what it writes. No systemd runs."""
from __future__ import annotations

import dataclasses
import os
import plistlib
from pathlib import Path

import pytest
import yaml

from dockitchen.server import cli as server_cli
from dockitchen.server import service

pwd = pytest.importorskip("pwd", reason="service units are systemd and launchd: POSIX only")


def _venv(tmp_path: Path, name: str = "venv") -> Path:
    v = tmp_path / name
    (v / "bin").mkdir(parents=True, exist_ok=True)
    (v / "bin" / "dockitchen").write_text("#!/bin/sh\n")
    return v


def _config(tmp_path: Path, instance: str, port: int, **extra) -> Path:
    f = tmp_path / f"{instance}.yaml"
    f.write_text(yaml.safe_dump({"instance": instance, "port": port, "single_user": True,
                                 "state_dir": str(tmp_path / f"{instance}-state"),
                                 "workspace": str(tmp_path / f"{instance}-ws"), **extra}))
    return f


@pytest.fixture
def units(tmp_path, monkeypatch):
    d = tmp_path / "units"
    monkeypatch.setenv(service.UNIT_DIR_ENV, str(d))
    return d


def install(cfg: Path, venv: Path, *extra: str) -> int:
    return server_cli.main(["service", "install", "--config", str(cfg), "--venv", str(venv), *extra])


@pytest.fixture(params=["systemd", "launchd"])
def kind(request, monkeypatch):
    monkeypatch.setattr(service, "_kind", lambda: request.param)
    return request.param


def test_service_install_one_unit_per_instance(tmp_path, units, kind):
    """Units for `team` and `chris` have different names and point at their own config files and venvs."""
    cfgs = {n: _config(tmp_path, n, p) for n, p in (("team", 8766), ("chris", 8767))}
    venvs = {n: _venv(tmp_path, f"venv-{n}") for n in cfgs}
    for n in cfgs:
        assert install(cfgs[n], venvs[n]) == 0
    files = sorted(p.name for p in units.iterdir())
    assert files == sorted(service.unit_name(n, kind) for n in cfgs) and len(set(files)) == 2
    for n in cfgs:
        text = (units / service.unit_name(n, kind)).read_bytes()
        argv = (plistlib.loads(text)["ProgramArguments"] if kind == "launchd"
                else next(l for l in text.decode().splitlines() if l.startswith("ExecStart=")).split()[0:])
        flat = " ".join(argv) if kind == "systemd" else None
        if kind == "launchd":
            assert argv == [str(venvs[n].resolve() / "bin" / "dockitchen"), "serve", "--config",
                            str(cfgs[n].resolve())]
        else:
            assert flat == (f"ExecStart={venvs[n].resolve()}/bin/dockitchen serve --config {cfgs[n].resolve()}")
        other = next(m for m in cfgs if m != n)
        assert str(cfgs[other].resolve()) not in text.decode(errors="replace")


def test_installed_maps_port_to_instance_and_config(tmp_path, units, kind):
    cfg = _config(tmp_path, "team", 8766)
    assert install(cfg, _venv(tmp_path)) == 0
    assert service.installed() == {8766: ("team", cfg.resolve())}


def test_service_install_refuses_duplicate_port(tmp_path, units, capsys, kind):
    """C20: with no server running, a second instance on a claimed port is refused and the first is named."""
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path)) == 0
    capsys.readouterr()
    assert install(_config(tmp_path, "chris", 8766), _venv(tmp_path)) == 2
    err = capsys.readouterr().err
    assert "8766" in err and "team" in err
    assert [p.name for p in units.iterdir()] == [service.unit_name("team", kind)]


def test_service_install_refuses_instance_name_with_another_config(tmp_path, units, capsys, kind):
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path)) == 0
    other = tmp_path / "elsewhere"
    other.mkdir()
    capsys.readouterr()
    assert install(_config(other, "team", 8770), _venv(tmp_path)) == 2
    assert "team" in capsys.readouterr().err


def test_reinstalling_the_same_instance_and_config_is_fine(tmp_path, units, kind):
    cfg, venv = _config(tmp_path, "team", 8766), _venv(tmp_path)
    assert install(cfg, venv) == 0 and install(cfg, venv) == 0


def test_missing_venv_binary_and_config_refused(tmp_path, units, capsys):
    cfg = _config(tmp_path, "team", 8766)
    assert install(cfg, tmp_path / "nope") == 2
    assert install(tmp_path / "none.yaml", _venv(tmp_path)) == 2
    assert not units.exists() or not list(units.iterdir())


# ---- systemd --system

def _unit(tmp_path, units, monkeypatch, instance="team", port=8766, account=None, **cfg_extra) -> str:
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    account = account or pwd.getpwuid(os.getuid()).pw_name
    assert install(_config(tmp_path, instance, port, **cfg_extra), _venv(tmp_path), "--system", "--user", account) == 0
    return (units / f"dockitchen-{instance}.service").read_text()


def test_system_unit_text(tmp_path, units, monkeypatch):
    account = pwd.getpwuid(os.getuid()).pw_name
    text = _unit(tmp_path, units, monkeypatch, account=account)
    lines = text.splitlines()
    assert f"User={account}" in lines
    assert "EnvironmentFile=/etc/dockitchen/team.env" in lines
    assert "Restart=on-failure" in lines
    for hard in ("NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=strict"):
        assert hard in lines
    assert f"ReadWritePaths={tmp_path}/team-state {tmp_path}/team-ws {pwd.getpwnam(account).pw_dir}" in lines
    assert any(l.startswith("ProtectHome=") for l in lines)
    assert "WantedBy=multi-user.target" in lines


def test_unit_never_carries_secrets(tmp_path, units, monkeypatch):
    monkeypatch.setenv("DK_MODEL_SECRET", "sk-ant-should-not-appear")
    text = _unit(tmp_path, units, monkeypatch, models={"secret": "DK_MODEL_SECRET"})
    assert "sk-ant" not in text and "should-not-appear" not in text
    # a value pasted where the variable's name belongs is refused before any unit is written (Task 23)
    assert install(_config(tmp_path, "pasted", 8767, models={"secret": "sk-ant-should-not-appear"}),
                   _venv(tmp_path), "--system", "--user", pwd.getpwuid(os.getuid()).pw_name) != 0
    assert not (units / "dockitchen-pasted.service").exists()


def test_unit_does_not_restart_on_a_refusal(tmp_path, units, monkeypatch):
    """`serve` exits 2 when it is refused (no owner and no terminal, port taken); the unit must not loop on that."""
    text = _unit(tmp_path, units, monkeypatch)
    assert f"RestartPreventExitStatus={service.EXIT_REFUSED}" in text.splitlines() and service.EXIT_REFUSED == 2


def test_user_unit_is_not_hardened_and_runs_as_you(tmp_path, units, monkeypatch):
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path)) == 0
    text = (units / "dockitchen-team.service").read_text()
    assert "User=" not in text and "EnvironmentFile" not in text and "RestartPreventExitStatus=2" in text
    assert "WantedBy=default.target" in text


def test_home_paths_get_read_only_home(tmp_path, units, monkeypatch):
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    cfg = service._load(_config(tmp_path, "team", 8766, state_dir="/home/x/s", workspace="/home/x/w"))
    assert "ProtectHome=read-only" in service.render_systemd(cfg, tmp_path, tmp_path / "c.yaml", account="x",
                                                             home=Path("/opt/dockitchen"))
    cfg = service._load(_config(tmp_path, "team", 8766, state_dir="/opt/dockitchen/s", workspace="/opt/dockitchen/w"))
    assert "ProtectHome=yes" in service.render_systemd(cfg, Path("/opt/v"), Path("/etc/dk/c.yaml"), account="x",
                                                          home=Path("/opt/dockitchen"))


def test_system_refused_when_not_root(tmp_path, units, monkeypatch, capsys):
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    cfg = _config(tmp_path, "team", 8766)
    assert install(cfg, _venv(tmp_path), "--system", "--user", pwd.getpwuid(os.getuid()).pw_name) == 2
    assert "root" in capsys.readouterr().err and not units.exists()


def test_system_needs_an_account_that_exists(tmp_path, units, monkeypatch, capsys):
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    cfg, venv = _config(tmp_path, "team", 8766), _venv(tmp_path)
    assert install(cfg, venv, "--system") == 2
    assert install(cfg, venv, "--system", "--user", "no-such-account-xyz") == 2
    assert install(cfg, venv, "--user", pwd.getpwuid(os.getuid()).pw_name) == 2    # --user without --system
    assert not units.exists()


def test_two_system_instances_do_not_collide(tmp_path, units, monkeypatch):
    a = _unit(tmp_path, units, monkeypatch, "team", 8766)
    b = _unit(tmp_path, units, monkeypatch, "chris", 8767)
    assert {p.name for p in units.iterdir()} == {"dockitchen-team.service", "dockitchen-chris.service"}
    assert "team.env" in a and "chris.env" in b and "chris.env" not in a and "team.env" not in b


def test_next_commands_are_printed_not_run(tmp_path, units, monkeypatch, capsys):
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path), "--system", "--user",
                   pwd.getpwuid(os.getuid()).pw_name) == 0
    out = capsys.readouterr().out
    assert "systemctl daemon-reload" in out and "systemctl enable --now dockitchen-team.service" in out
    assert "/etc/dockitchen/team.env" in out


# ---- fix round 1: the account's home, ProtectHome from it, and the directories ReadWritePaths needs

class _Entry:
    def __init__(self, home: Path):
        self.pw_dir, self.pw_uid, self.pw_gid = str(home), os.getuid(), os.getgid()


def _as_account(monkeypatch, home: Path):
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(pwd, "getpwnam", lambda name: _Entry(home))


def _rw(text: str) -> list[str]:
    return next(l for l in text.splitlines() if l.startswith("ReadWritePaths=")).split("=", 1)[1].split()


def test_home_of_the_account_is_writable_and_protect_home_from_it(tmp_path, units, monkeypatch):
    """An /opt home: ProtectHome=yes is fine, and the home (so ~/.claude, ~/.config, ~/.cache, ~/.local and
    ~/.claude.json, which is replaced by rename) is in ReadWritePaths."""
    home = Path("/opt/dockitchen-fake-home")
    cfg = service._load(_config(tmp_path, "team", 8766, state_dir="/opt/dockitchen-fake/s", workspace="/opt/dockitchen-fake/w"))
    text = service.render_systemd(cfg, Path("/opt/v"), Path("/etc/dk/c.yaml"), account="x", home=home)
    assert str(home) in _rw(text) and "ProtectHome=yes" in text


def test_home_account_under_home_gets_read_only_never_yes(tmp_path, units, monkeypatch):
    """The state dir and workspace are elsewhere, but the account lives in /home: ProtectHome=yes would hide ~/.claude."""
    cfg = service._load(_config(tmp_path, "team", 8766, state_dir="/opt/dockitchen-fake/s", workspace="/opt/dockitchen-fake/w"))
    text = service.render_systemd(cfg, Path("/opt/v"), Path("/etc/dk/c.yaml"), account="x", home=Path("/home/ubuntu"))
    assert "ProtectHome=read-only" in text and "ProtectHome=yes" not in text and "/home/ubuntu" in _rw(text)


def test_system_install_uses_the_passwd_home(tmp_path, units, monkeypatch):
    home = tmp_path / "acct-home"
    _as_account(monkeypatch, home)
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path), "--system", "--user", "x") == 0
    assert str(home) in _rw((units / "dockitchen-team.service").read_text())


def test_system_install_creates_the_writable_dirs_owned_by_the_account(tmp_path, units, monkeypatch, capsys):
    home = tmp_path / "acct-home"
    _as_account(monkeypatch, home)
    chowned = []
    monkeypatch.setattr(os, "chown", lambda p, u, g: chowned.append(Path(p)))
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path), "--system", "--user", "x") == 0
    for p in (tmp_path / "team-state", tmp_path / "team-ws", home):
        assert p.is_dir() and p in chowned
    out = capsys.readouterr().out
    assert "created" in out and "x" in out


def test_unit_file_is_written_atomically(tmp_path, units, monkeypatch):
    monkeypatch.setattr(service, "_kind", lambda: "systemd")
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path)) == 0
    assert [p.name for p in units.iterdir()] == ["dockitchen-team.service"]


# ---- fix round 2

def test_missing_home_is_created_first_and_owned_when_state_is_nested_under_it(tmp_path, units, monkeypatch):
    """useradd --system --home-dir /opt/x (no -m), state_dir /opt/x/state: the home must end up owned by the account,
    not left root-owned by state_dir's parents=True. An ancestor above every root stays untouched."""
    home = tmp_path / "opt" / "x"
    _as_account(monkeypatch, home)
    chowned = []
    monkeypatch.setattr(os, "chown", lambda p, u, g: chowned.append(Path(p)))
    cfg = _config(tmp_path, "team", 8766, state_dir=str(home / "state"), workspace=str(home / "deep" / "ws"))
    assert install(cfg, _venv(tmp_path), "--system", "--user", "x") == 0
    assert set(chowned) == {home, home / "state", home / "deep", home / "deep" / "ws"}
    assert tmp_path / "opt" not in chowned


def test_existing_dirs_are_never_chowned(tmp_path, units, monkeypatch):
    home = tmp_path / "home-exists"
    home.mkdir()
    _as_account(monkeypatch, home)
    chowned = []
    monkeypatch.setattr(os, "chown", lambda p, u, g: chowned.append(Path(p)))
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path), "--system", "--user", "x") == 0
    assert home not in chowned


def test_system_unit_keeps_ssh_read_only(tmp_path, units, monkeypatch):
    home = tmp_path / "h"
    _as_account(monkeypatch, home)
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path), "--system", "--user", "x") == 0
    assert f"ReadOnlyPaths=-{home}/.ssh" in (units / "dockitchen-team.service").read_text().splitlines()


@pytest.mark.parametrize("bad", ["/nonexistent", "/", "", "relative/home", "/proc/x/../.."])
def test_refuses_a_home_it_should_not_create(tmp_path, units, monkeypatch, capsys, bad):
    _as_account(monkeypatch, Path(bad) if bad else Path(""))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: type("E", (), {"pw_dir": bad, "pw_uid": 1, "pw_gid": 1})())
    cfg = _config(tmp_path, "team", 8766)
    assert install(cfg, _venv(tmp_path), "--system", "--user", "x") == 2
    assert "home" in capsys.readouterr().err
    assert not units.exists() and not (tmp_path / "team-state").exists()


# ---- 0.7.2: a site_repo that belongs to the service account, installed by root

def _site(tmp_path: Path) -> Path:
    import subprocess
    repo = tmp_path / "datakitchen-website"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def test_system_install_accepts_a_site_repo_owned_by_the_service_account(tmp_path, units, monkeypatch, capsys):
    """Seen on a team server: root runs the install, the clone belongs to `dockitchen`, and git's safe.directory
    check made it look like no clone ("not a git clone"). Simulated with git's own different-owner knob."""
    repo = _site(tmp_path)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    _as_account(monkeypatch, tmp_path / "acct-home")
    cfg = _config(tmp_path, "team", 8766, publish={"push": "main", "site_repo": str(repo)})
    assert install(cfg, _venv(tmp_path), "--system", "--user", "x") == 0, capsys.readouterr().err
    text = (units / "dockitchen-team.service").read_text()
    assert str(repo) in _rw(text)       # a publish commits into the clone: ProtectSystem=strict must not hide it
    assert "KillMode=mixed" in text.splitlines() and f"TimeoutStopSec={service.TIMEOUT_STOP_S}" in text.splitlines()


def test_system_install_warns_when_the_site_repo_belongs_to_someone_else(tmp_path, units, monkeypatch, capsys):
    """A clone that is not the service account's: the server's own git would refuse it, so say so and how to fix."""
    repo = _site(tmp_path)
    _as_account(monkeypatch, tmp_path / "acct-home")
    monkeypatch.setattr(service, "_owner_uid", lambda p: os.getuid() + 12345)
    cfg = _config(tmp_path, "team", 8766, publish={"push": "main", "site_repo": str(repo)})
    assert install(cfg, _venv(tmp_path), "--system", "--user", "x") == 0
    out = capsys.readouterr().out
    assert f"publish.site_repo {repo}" in out and "not to x" in out and f"chown -R x: {repo}" in out


def test_site_repo_not_in_unit_when_unset(tmp_path, units, monkeypatch):
    home = tmp_path / "acct-home"
    _as_account(monkeypatch, home)
    assert install(_config(tmp_path, "team", 8766), _venv(tmp_path), "--system", "--user", "x") == 0
    assert _rw((units / "dockitchen-team.service").read_text()) == [f"{tmp_path}/team-state", f"{tmp_path}/team-ws",
                                                                    str(home)]


@pytest.mark.parametrize("site", ["/", "/etc", "/usr", "/bin", "/sbin", "/lib", "/boot", "/dev", "/proc", "/sys",
                                  "/var", "/opt", "/etc/", "/usr/../etc"])
def test_a_system_folder_as_site_repo_never_goes_in_read_write_paths(tmp_path, site):
    """0.7.2 server/CLI review: publish.site_repo goes in the unit's ReadWritePaths; `/` or a top-level system folder
    there would open it to the server under ProtectSystem=strict. Refused, with nothing written."""
    cfg = service._load(_config(tmp_path, "team", 8766))
    cfg = dataclasses.replace(cfg, publish=dataclasses.replace(cfg.publish, site_repo=Path(site)))
    with pytest.raises(service.ServiceError, match="publish.site_repo"):
        service.render_systemd(cfg, Path("/opt/v"), Path("/etc/dk/c.yaml"), account="x", home=Path("/home/x"))


def test_a_site_repo_under_opt_is_fine(tmp_path):
    cfg = service._load(_config(tmp_path, "team", 8766))
    cfg = dataclasses.replace(cfg, publish=dataclasses.replace(cfg.publish, site_repo=Path("/opt/site")))
    text = service.render_systemd(cfg, Path("/opt/v"), Path("/etc/dk/c.yaml"), account="x", home=Path("/home/x"))
    assert "-/opt/site" in _rw(text)
