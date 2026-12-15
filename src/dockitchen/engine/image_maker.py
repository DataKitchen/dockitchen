"""The `image_maker` setting's two forms (0.2.11): a template's top-level `image_maker`, or `defaults.image_maker` in
the workspace file or the org pack.

- short: `image_maker: acme-figure` (a step plugin's name)
- long:  `image_maker: {plugin: acme-figure, params: {image_style: sketch}}`

`params` maps a lowercase word to a scalar (text, number, true/false). Make image passes each as `--set key=value` on
the plugin step it adds, before `where`, so the maker reads them in `ctx.params` and the recorded step replays the
same. `where` is Make image's own and never a param. Whichever setting wins (the template's over the defaults) is
used whole: params are never merged."""
from __future__ import annotations

import re
from typing import Optional

PARAM_KEY = re.compile(r"^[a-z][a-z0-9_]*$")
RESERVED = ("where",)        # Make image's own param: `--where`, or its default from the target


def errors(value, key: str = "image_maker") -> list[str]:
    """What is wrong with a setting's shape ([] for a good one, and for an empty one: unset). The plugin's existence is
    the caller's check (registry.find), as before."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return []
    if not isinstance(value, dict):
        return [f"{key} must be a step plugin's name or a mapping with plugin: and params:, got {value!r}"]
    errs = []
    extra = sorted(str(k) for k in value if k not in ("plugin", "params"))
    if extra:
        errs.append(f"{key}: unknown key {extra[0]!r} (only plugin and params)")
    plugin = value.get("plugin")
    if not isinstance(plugin, str) or not plugin.strip():
        errs.append(f"{key}.plugin must be a step plugin's name")
    params = value.get("params")
    if params is None:
        return errs
    if not isinstance(params, dict):
        return errs + [f"{key}.params must be a mapping of a word to a text, number or true/false, got {params!r}"]
    for k, v in params.items():
        if not isinstance(k, str) or not PARAM_KEY.match(k):
            errs.append(f"{key}.params: {k!r} is not a param name (lowercase letters, digits and _)")
        elif k in RESERVED:
            errs.append(f"{key}.params: {k!r} is Make image's own (--where); a maker setting cannot set it")
        elif v is None or not isinstance(v, (str, int, float, bool)):
            errs.append(f"{key}.params.{k} must be a text, number or true/false, got {v!r}")
        elif (back := _recorded(k, v)) is not _SAME:
            errs.append(f"{key}.params.{k}: {v!r} is ambiguous: it could read back as {back!r} (Make image passes it as "
                        f"--set {k}=...); give a value that reads back as itself")
    return errs


_SAME = object()
LIST_KEYS = ("tags",)        # cli.SETTINGS_LISTS: `--set tags=a,b` is a list


def _recorded(k: str, v):
    """_SAME when `--set k=<set_value(v)>` records v itself on a plugin step (cli._settings + cli._plugin_params, then
    the step file's YAML); else what it would record. A text that JSON or YAML reads as another value ("3", "true",
    "null", "2024-01-01", "[a]") would change type; so would a `tags` param and a number that is not finite."""
    import json
    import math

    import yaml
    if k in LIST_KEYS:
        return [t.strip() for t in set_value(v).split(",") if t.strip()]
    if isinstance(v, float) and not math.isfinite(v):
        return set_value(v)
    if not isinstance(v, str) or v == "":        # "" stays "" (`--set k=`)
        return _SAME
    for read in (json.loads, yaml.safe_load):
        try:
            got = read(v)
        except (ValueError, yaml.YAMLError):
            continue
        if not isinstance(got, str):
            return got
    return _SAME


def split(value) -> Optional[tuple[str, dict]]:
    """(plugin name, params) of a setting, or None when it is unset or malformed (a malformed one reads as no maker;
    `validate` and the settings loader say what is wrong)."""
    if not value or errors(value):
        return None
    if isinstance(value, str):
        return value, {}
    return value["plugin"], dict(value.get("params") or {})


def name_of(value) -> Optional[str]:
    """The plugin name a setting names, whatever its form (None when unset or malformed)."""
    s = split(value)
    return s[0] if s else None


def set_value(v) -> str:
    """A param as the text after `--set key=`: true/false and numbers as JSON (a plugin step's `--set` reads them back
    as those values), a text as it is."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    return str(v)


def describe(name: str, params: dict) -> str:
    """`acme-figure` or `acme-figure (image_style=sketch)` for status lines."""
    if not params:
        return name
    return f"{name} ({', '.join(f'{k}={set_value(v)}' for k, v in params.items())})"
