"""Step 2.4, Task 1: the `--json` shapes that were there before 2.4 print the same bytes (global constraint
"byte-compatible output"). The goldens in tests/fixtures/json_golden/ were recorded on 0.0.11 (81c6413) with
`python tests/json_golden.py record`; each command runs here on the same case workspace (json_cases.build)."""
from __future__ import annotations

import pytest

import json_cases
from json_golden import golden_file


@pytest.fixture(scope="module")
def case_ws(tmp_path_factory):
    return json_cases.build(tmp_path_factory.mktemp("json-compat"))


@pytest.mark.parametrize("name", json_cases.NATIVE_CASES)
def test_natives_byte_identical(case_ws, name):
    code, out, err = json_cases.run_json(json_cases.CASES[name](case_ws), case_ws.env, case_ws.root)
    assert code == 0, out + err
    assert json_cases.neutral(out, case_ws) == golden_file(name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", json_cases.FLAG_DROPPED)
def test_flag_dropped_natives_without_the_flag(case_ws, name):
    argv = [a for a in json_cases.CASES[name](case_ws) if a != "--json"]
    code, out, err = json_cases.run_json(argv, case_ws.env, case_ws.root)
    assert code == 0, out + err
    assert json_cases.neutral(out, case_ws) == golden_file(name).read_text(encoding="utf-8")
