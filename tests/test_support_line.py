"""B7: a failed `dockitchen doctor` and an unexpected error say where to get help, in one line; --json is unchanged."""
import json

import pytest

from dockitchen import cli, setup_cli, support
from dockitchen.engine import stepcmd

LINE = ("Stuck? Ask at https://github.com/DataKitchen/dockitchen/discussions with the output of "
        "`dockitchen --version` and `dockitchen doctor`.")


def test_the_line_is_the_agreed_text():
    assert support.HELP_LINE == LINE


def _boom(*a, **k):
    raise RuntimeError("boom")


def test_an_unexpected_error_in_a_setup_command_ends_with_the_line(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "doctor_cmd", _boom)
    assert cli.main(["doctor"]) == 1                    # as an uncaught exception exits
    err = capsys.readouterr().err
    assert "RuntimeError: boom" in err                  # the traceback stays
    assert err.rstrip().splitlines()[-1] == LINE


def test_an_unexpected_error_in_an_engine_command_ends_with_the_line(monkeypatch, capsys, tmp_workspace):
    tmp_workspace()
    monkeypatch.setattr(stepcmd, "command_name", _boom)
    assert cli.main(["claims"]) == 2
    out, err = capsys.readouterr()
    assert "error: RuntimeError: boom" in out
    assert err.rstrip().splitlines()[-1] == LINE


@pytest.mark.parametrize("target", ["setup", "engine"])
def test_json_output_is_one_object_and_never_the_line(monkeypatch, capsys, tmp_workspace, target):
    tmp_workspace()
    if target == "setup":
        monkeypatch.setattr(setup_cli, "doctor_cmd", _boom)
        argv = ["doctor", "--json"]
    else:
        monkeypatch.setattr(stepcmd, "command_name", _boom)
        argv = ["claims", "--json"]
    assert cli.main(argv) == 2
    out, err = capsys.readouterr()
    assert json.loads(out) == {"error": "RuntimeError: boom", "code": 2}
    assert LINE not in out and LINE not in err


def test_doctor_outside_a_workspace_says_where_to_get_help(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOCKITCHEN_WORKSPACE", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert cli.main(["doctor"]) == 2
    assert capsys.readouterr().err.rstrip().splitlines()[-1] == LINE
