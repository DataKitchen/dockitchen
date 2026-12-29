"""Shared Hypothesis strategies: what a YAML file or a JSON request can hold, and names that try to leave a folder."""
from __future__ import annotations

from hypothesis import strategies as st

# Texts that try to escape a folder or confuse a name check: `..`, absolute paths, NUL, backslashes, a trailing newline
# (`$` in a Python pattern matches before one), Unicode look-alikes and digits, and dot-only names.
TRICKS = [
    "..", ".", "../x", "x/..", "/etc/passwd", "\\..\\x", "C:\\x", "C:x", "x\x00y", "x\n", "\nx", "x\r", " x", "x ",
    "~", "~root", "%2e%2e", "\u2024\u2024", "\uff0e\uff0e", "\u2215etc", "x\u2028", "\u0661\u0662\u0663",
    "s\u0661\u0662\u0663",
    "ＡＢＣ", "a\u0301", "-x", "--help", "x//y", "./x", "x/", "con", "nul", "x.", "x:y", "{step}", "{file:x}",
]

# A text of any characters, weighted towards the tricky ones above and short ASCII words.
texts = st.one_of(
    st.sampled_from(TRICKS),
    st.text(max_size=40),
    st.text(alphabet="abcz09-_./\\:~ \n\x00", max_size=20),
    st.from_regex(r"[a-z0-9][a-z0-9-]{0,12}", fullmatch=True),
)

# A YAML scalar as yaml.safe_load gives it.
scalars = st.one_of(
    st.none(), st.booleans(), st.integers(min_value=-10**12, max_value=10**12),
    st.floats(allow_nan=True, allow_infinity=True), texts,
)

# A YAML value: scalars, lists and mappings, nested a few levels. Mapping keys may be any scalar (YAML allows 1:, true:,
# null: and 1.5: as keys), which is where code that sorts or formats keys as text slips.
key_scalars = st.one_of(texts, st.integers(-5, 5), st.booleans(), st.none(), st.floats(allow_nan=False))
values = st.recursive(
    scalars,
    lambda inner: st.one_of(st.lists(inner, max_size=4), st.dictionaries(key_scalars, inner, max_size=4)),
    max_leaves=12,
)

# A JSON value, as an MCP client can send one.
json_values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False, allow_infinity=False), texts),
    lambda inner: st.one_of(st.lists(inner, max_size=4), st.dictionaries(texts, inner, max_size=4)),
    max_leaves=12,
)


def mapping_with(keys, value_strategy=values):
    """A mapping that sets some of `keys` (and now and then an unknown key) to arbitrary values."""
    return st.dictionaries(st.one_of(st.sampled_from(list(keys)), key_scalars), value_strategy, max_size=6)
