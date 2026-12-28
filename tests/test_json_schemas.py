"""Step 2.4, Tasks 1 and 3: every command's `--json` output validates its shipped JSON Schema
(src/dockitchen/schemas/json/<command>.json, spaces as dashes), and every command has a schema and a case."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import jsonschema
import pytest

import json_cases
from dockitchen import jsonout

SCHEMAS = Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "schemas" / "json"


def schema_of(name: str) -> dict:
    return json.loads((SCHEMAS / f"{name.replace(' ', '-')}.json").read_text())


@pytest.fixture
def case_ws(tmp_path):
    return json_cases.build(tmp_path)


@pytest.mark.parametrize("name", sorted(json_cases.CASES))
def test_case_validates(case_ws, name):
    code, out, err = json_cases.run_json(json_cases.CASES[name](case_ws), case_ws.env, case_ws.root)
    assert code in (0, 1), out + err
    jsonschema.validate(json.loads(out), schema_of(name))


def test_schemas_are_valid_schemas():
    for f in sorted(SCHEMAS.glob("*.json")):
        jsonschema.Draft202012Validator.check_schema(json.loads(f.read_text()))


class _Parser(Exception):
    """Raised by parse_args to hand back the parser a command's main() built."""


def _choices(call, argv: list[str]) -> set[str]:
    """The subcommands of the parser `call(argv)` builds: its subparsers, else its first positional's choices."""
    def grab(self, *a, **k):
        raise _Parser(self)
    saved = argparse.ArgumentParser.parse_args
    argparse.ArgumentParser.parse_args = grab
    try:
        call(argv)
    except _Parser as e:
        parser = e.args[0]
    else:
        raise AssertionError(f"{call} built no parser")
    finally:
        argparse.ArgumentParser.parse_args = saved
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            return set(a.choices)
    return next(set(a.choices) for a in parser._actions if not a.option_strings and a.choices)


def _commands() -> set[str]:
    """Every command: cli._parser()'s, the GROUPS' subcommands as `<group> <sub>`, minus jsonout.EXCLUDED."""
    from dockitchen import cli, jobs, publish_queue, setup_cli, site_cli, trust
    from dockitchen.engine import cli as engine_cli
    from dockitchen.packs import cli as pack_cli
    top = next(a for a in cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    engine = next(a for a in engine_cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    subs = {"workspace": lambda: _choices(setup_cli.main, ["list"]),
            "org": lambda: _choices(setup_cli.org_cmd, []),
            "site": lambda: _choices(site_cli.main, []),
            "publish-queue": lambda: _choices(publish_queue.main, []),
            "plugin": lambda: _choices(cli._plugin, []),
            "job": lambda: _choices(jobs.main, []),
            "trust": lambda: _choices(trust.main, []),
            "pack": lambda: _choices(pack_cli.main, []),
            "connect": lambda: _choices(setup_cli.connect, []) | {"model"}}
    out = set()
    for name in top.choices:
        if name not in jsonout.GROUPS:
            out.add(name)
            continue
        if name in engine.choices:
            found = _choices(lambda argv, p=engine.choices[name]: p.parse_args(argv), [])
        else:
            found = subs[name]()
        out |= {f"{name} {s}" for s in found}
    out.add("workspace")                    # `dockitchen workspace` is a command, and a group
    return out - jsonout.EXCLUDED


def test_every_command_has_a_schema_and_a_case():
    schemas = {f.stem for f in SCHEMAS.glob("*.json")} - {"error"}
    commands = _commands()
    assert {c.replace(" ", "-") for c in commands} == schemas
    assert set(json_cases.CASES) == commands
