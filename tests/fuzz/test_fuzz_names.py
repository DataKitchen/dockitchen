"""Names that reach the file system from a request, an MCP call or the command line never leave their folder.

A name either fails its check with the module's own error, or is one plain path part (or, for `path`, a relative path
that stays under its root): no `..`, no absolute path, no NUL or backslash, no trailing newline, ASCII only.
"""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from dockitchen import claims, comments, mcp_tools, plugin_kit, uploads
from dockitchen.app import bridge
from dockitchen.app.routes import ApiError
from dockitchen.engine.cli import BadInput
from dockitchen.packs import names

from .strategies import TRICKS, texts

SAFE_PART = re.compile(r"[A-Za-z0-9._:+-]+")      # what a name that becomes one file or folder name may hold


def _one_part(value: str) -> None:
    assert SAFE_PART.fullmatch(value), value
    assert value not in (".", "..")
    assert not value.startswith("-"), value       # never read as an option by the command it is passed to
    assert len(PurePosixPath(value).parts) == 1


@pytest.mark.parametrize("kind", ["doc", "step", "job", "comment", "version", "target", "new_template",
                                  "token_id", "account"])
@given(value=texts)
@example(value="abc\n")
def test_route_ids_are_one_plain_part(kind, value):
    try:
        got = bridge.check(kind, value)
    except ApiError as e:
        assert e.status == 400
        return
    _one_part(got)


PATH_PARTS = st.lists(st.sampled_from(["a", "..", ".", "", "b.md", "x\x00"]), max_size=5).map("/".join)


@given(value=st.one_of(texts, PATH_PARTS))
@example(value="a/../../b")
@example(value="./..")
def test_route_path_stays_under_its_root(value):
    try:
        got = bridge.check("path", value)
    except ApiError:
        return
    assert not got.startswith("/") and "\\" not in got and "\x00" not in got
    assert ".." not in PurePosixPath(got).parts
    root = Path("/srv/root")
    assert Path(os.path.normpath(root / got)).is_relative_to(root)


@pytest.mark.parametrize("pattern", ["DOC", "STEP", "VERSION", "COMMENT", "JOB", "UPLOAD", "ELEMENT", "KEY"])
@given(value=texts)
def test_mcp_patterns_match_whole_strings(pattern, value):
    """The MCP schema patterns end in `$`; the checker reads them with `\\Z`, so `doc\\n` is refused."""
    sch = {"type": "string", "pattern": getattr(mcp_tools, pattern)}
    ok = not mcp_tools.check_schema(value, sch)
    assert ok == bool(re.fullmatch(getattr(mcp_tools, pattern).removeprefix("^").removesuffix("$"), value))
    if ok:
        _one_part(value)


@given(value=st.one_of(texts, st.sampled_from([t + "\n" for t in ("abc", "my-doc", "wiki")])))
@example(value="my-doc\n")
def test_claims_doc_name_is_one_plain_part(value):
    try:
        claims._check_doc(value)
    except BadInput:
        return
    _one_part(value)
    assert re.fullmatch(mcp_tools.DOC.removesuffix("$"), value)


@given(value=st.one_of(texts, st.sampled_from(["wiki\n", "team-chat\n"])))
@example(value="wiki\n")
def test_plugin_kit_name_is_one_plain_part(value):
    try:
        plugin_kit.check_name(value)
    except plugin_kit.KitError:
        return
    _one_part(value)


@given(value=st.one_of(texts, st.sampled_from(["c20261229-101500-chris\n", "c20261229-101500-chris-2\n"])))
@example(value="c20261229-101500-chris\n")
def test_comment_id_is_one_plain_part(value):
    try:
        comments._check_id(value)
    except BadInput:
        return
    _one_part(value)


@given(value=texts)
def test_upload_ids_are_one_plain_part(value):
    if uploads.ID_RE.fullmatch(value):
        _one_part(value)


@given(value=st.one_of(texts, st.sampled_from(TRICKS).map(lambda t: "seo:" + t)))
def test_pack_names(value):
    """A pack name is a plain part; a pack-qualified name stores under `@<pack>/`, which no workspace name starts with,
    and the store path reads back as the name."""
    if names.problem(value) is None:
        _one_part(value)
    stored = names.to_path(value)
    pack, rest = names.split(value)
    if pack is not None:
        assert stored == f"@{pack}/{rest}"
        assert names.from_path(stored) == value
    else:
        assert stored == value
