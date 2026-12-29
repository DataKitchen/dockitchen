"""MCP tool arguments: whatever a client sends, `mcp_tools.check` either refuses it with ArgError or lets through only
what the tool's published schema allows; the commands built from accepted arguments are lists of plain strings, with
no NUL and no value read as an option."""
from __future__ import annotations

import re

import jsonschema
import pytest
from hypothesis import given
from hypothesis import strategies as st

from dockitchen import mcp_tools

from .strategies import json_values, texts

TOOLS = sorted(mcp_tools.TOOLS)


def _from_schema(sch: dict, depth: int = 0) -> st.SearchStrategy:
    """Values that mostly fit `sch`, now and then not (so both the accept and the refuse paths run)."""
    if depth > 4:
        return json_values
    fit = _fit(sch, depth)
    return st.one_of(fit, fit, fit, json_values) if depth else fit


def _fit(sch: dict, depth: int) -> st.SearchStrategy:
    if "enum" in sch:
        return st.sampled_from(sch["enum"])
    t = sch.get("type")
    if t == "string":
        if "pattern" in sch:
            pat = sch["pattern"].replace("$", r"\Z")
            return st.one_of(st.from_regex(pat, fullmatch=True).map(lambda s: s[:sch.get("maxLength", 10**6)]),
                             st.from_regex(pat, fullmatch=True).map(lambda s: s + "\n"), texts)
        return st.text(min_size=sch.get("minLength", 0), max_size=min(sch.get("maxLength", 60), 60)) | texts
    if t == "integer":
        lo, hi = sch.get("minimum", -10**6), sch.get("maximum", 10**6)
        return st.integers(lo - 1, hi + 1)
    if t == "boolean":
        return st.booleans()
    if t == "array":
        return st.lists(_from_schema(sch.get("items", {}), depth + 1), max_size=6)
    if t == "object":
        props = sch.get("properties", {})
        required = sch.get("required", [])
        if not props:
            return st.dictionaries(texts, json_values, max_size=4)
        return st.fixed_dictionaries(
            {k: _from_schema(props[k], depth + 1) for k in required if k in props},
            optional={k: _from_schema(v, depth + 1) for k, v in props.items() if k not in required},
        )
    return json_values


def _calls(tool, args):
    try:
        return tool.calls(args)
    except mcp_tools.ArgError:
        return None


@pytest.mark.parametrize("name", TOOLS)
@given(data=st.data())
def test_check_refuses_with_arg_error_or_fits_the_schema(name, data):
    tool = mcp_tools.TOOLS[name]
    versioned = data.draw(st.booleans())
    schema = mcp_tools.schema_of(tool, versioned)
    args = data.draw(st.one_of(_from_schema(schema), json_values), label="arguments")
    try:
        mcp_tools.check(tool, args, versioned)
    except mcp_tools.ArgError:
        return
    # what check accepts, a standard JSON Schema validator accepts too (check is stricter: `$` is the end of the text)
    jsonschema.validate(args, schema)
    if tool.plan is not None:
        return                  # these build their calls from the workspace (tests/test_mcp_*.py cover them)
    calls = _calls(tool, args)
    if calls is None:
        return
    assert isinstance(calls, list)       # [] for a tool the server answers itself (image_upload)
    for argv in calls:
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv), argv
        assert not any("\x00" in a for a in argv)
        for a in argv[1:]:
            # every value from the arguments is either inside a --name=value or one that its pattern keeps from
            # starting with a dash: no argument the command would read as an option it did not mean
            if a.startswith("-") and a != "--":      # `--`: the end of the options (what follows is a value)
                assert re.match(r"--[a-z][a-z-]*(=|$)", a), (a, argv)


SETTING_TEXT = st.text(st.characters(blacklist_characters="\x00{", blacklist_categories=["Cs"]), max_size=5)


@given(settings=st.dictionaries(st.sampled_from(["note", "..", "x"]), st.none() | st.integers() | SETTING_TEXT))
def test_publish_settings_values_are_texts(settings):
    """`settings` values are texts (the schema's additionalProperties), checked before any call is built; a number
    becomes its text first, and only a value that is neither (null here) is refused."""
    tool = mcp_tools.TOOLS["request_publish"]
    args = {"doc": "my-doc", "settings": settings}
    try:
        mcp_tools.check(tool, args)
    except mcp_tools.ArgError:
        assert any(v is None for v in settings.values())
        return
    assert all(isinstance(v, str) for v in args["settings"].values())


@pytest.mark.parametrize("name", TOOLS)
@given(args=json_values)
def test_check_never_crashes_on_any_json(name, args):
    try:
        mcp_tools.check(mcp_tools.TOOLS[name], args)
    except mcp_tools.ArgError:
        pass


@given(args=st.dictionaries(st.sampled_from(["doc", "step", "target", "body", "text", "name"]),
                            st.sampled_from(["a\x00b", "{step}", "{file:/etc/passwd}", "\ud800", "x"]), min_size=1))
def test_check_refuses_nul_and_placeholders(args):
    """No argument that ends up on a command line carries a NUL, a lone surrogate, or a placeholder the runner would
    replace with a file path."""
    for name in TOOLS:
        tool = mcp_tools.TOOLS[name]
        try:
            mcp_tools.check(tool, args)
        except mcp_tools.ArgError:
            continue
        for key, value in args.items():
            assert "\ud800" not in value
            if key not in tool.in_files:
                assert "\x00" not in value and "{step}" not in value and "{file:" not in value
