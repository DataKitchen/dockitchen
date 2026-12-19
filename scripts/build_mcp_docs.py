"""Write the tool table of docs/reference/mcp-tools.md from the MCP server's own listing.

Usage:
    uv run python scripts/build_mcp_docs.py [--output PATH] [--check]

Modeled on TestGen's `deploy/build_mcp_docs.py`: the page's table is made from what the server answers to
`tools/list` (`mcp_tools.listing(versioned=True)`, exactly what `server/mcp_http.py` lists), so it cannot drift from the
tools. Each row carries the tool's name, the opening sentence of its description (the client gets the whole
description), its arguments as the schema states them (required, or "(optional)"), and how it answers: at once, or by
starting a background job.

A second block, between its own markers, is the admin tools' table (`server/mcp_admin.listing()`): a team server
lists those four to an admin only, after the others.

Only the parts between the markers are written; the prose around it (argument details, document versions, jobs) is
kept as it is. `--check` writes nothing and exits 1 when the page is not what this script would write
(tests/test_docs.py::test_mcp_docs_match_listing checks the same).
"""
from __future__ import annotations

import argparse
import re
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "docs" / "reference" / "mcp-tools.md"
BEGIN = "<!-- BEGIN tools: written by scripts/build_mcp_docs.py from the server's tools/list; do not edit by hand -->"
END = "<!-- END tools -->"
ADMIN_BEGIN = ("<!-- BEGIN admin tools: written by scripts/build_mcp_docs.py from server/mcp_admin.py; "
               "do not edit by hand -->")
ADMIN_END = "<!-- END admin tools -->"

_SENTENCE_END_RE = re.compile(r"\.(?=\s|$)")
# Periods closing an abbreviation rather than a sentence: the summary runs on past them.
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "approx.")


def short_description(text: str) -> str:
    """The opening sentence of a description: the row's summary. Bounded by the first paragraph, so a description
    whose opening sentence has no closing period yields that paragraph."""
    if not text:
        return ""
    first = textwrap.dedent(text).strip().split("\n\n", 1)[0]
    summary = " ".join(line.strip() for line in first.splitlines())
    for end in _SENTENCE_END_RE.finditer(summary):
        sentence = summary[: end.end()]
        if not sentence.endswith(_ABBREVIATIONS):
            return sentence
    return summary


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _arguments(schema: dict) -> str:
    props = schema.get("properties") or {}
    if not props:
        return "none"
    required = set(schema.get("required") or [])
    return ", ".join(f"`{name}`" + ("" if name in required else " (optional)") for name in props)


def _answers(name: str, schema: dict) -> str:
    from dockitchen import mcp_tools
    tool = mcp_tools.TOOLS.get(name)
    if tool is None:            # an admin tool: none starts a job
        return "at once"
    if tool.job and "yes" in (schema.get("properties") or {}):
        return "job with `yes: true`"
    if tool.job or name in mcp_tools.SERVER_JOBS:
        return "starts a job"
    return "at once"


def _rows(listing: list[dict]) -> list[str]:
    return [f"| `{t['name']}` | {_cell(short_description(t['description']))} | {_arguments(t['inputSchema'])} | "
            f"{'yes' if (t.get('annotations') or {}).get('readOnlyHint') else 'no'} | "
            f"{_answers(t['name'], t['inputSchema'])} |" for t in listing]


def render(listing: list[dict]) -> str:
    """The generated block, markers included, for the entries of `tools/list`."""
    return "\n".join([
        BEGIN,
        f"It has {len(listing)} tools. An argument with no \"(optional)\" is required. \"Reads only\" is the tool's "
        "`readOnlyHint`. The last column says how the tool answers: at once, or by starting a "
        "[background job](#background-jobs).",
        "",
        "| Tool | What it does | Arguments | Reads only | Answers |",
        "| --- | --- | --- | --- | --- |",
        *_rows(listing),
        END,
    ])


def render_admin(listing: list[dict], total: int) -> str:
    """The admin tools' generated block, markers included, for `mcp_admin.listing()`; `total` is what an admin's
    `tools/list` holds."""
    return "\n".join([
        ADMIN_BEGIN,
        f"An admin's `tools/list` adds these {len(listing)}, so an admin sees {total} tools."
        " Everyone else sees none of them, and calling one is refused and audited as `denied`.",
        "",
        "| Tool | What it does | Arguments | Reads only | Answers |",
        "| --- | --- | --- | --- | --- |",
        *_rows(listing),
        ADMIN_END,
    ])


def _block(page: str, begin: str, end_marker: str) -> str:
    start, end = page.find(begin), page.find(end_marker)
    if start < 0 or end < start:
        raise ValueError(f"the page has no generated block (its {begin[:22]}... and {end_marker} markers)")
    return page[start:end + len(end_marker)]


def generated_block(page: str) -> str:
    """The block between the markers of `page`, markers included. ValueError when the page has none."""
    return _block(page, BEGIN, END)


def admin_block(page: str) -> str:
    """The admin tools' block of `page`, markers included. ValueError when the page has none."""
    return _block(page, ADMIN_BEGIN, ADMIN_END)


def admin_rendered() -> str:
    """The admin block as the server's listings make it now."""
    from dockitchen import mcp_tools
    from dockitchen.server import mcp_admin
    admin = mcp_admin.listing()
    return render_admin(admin, len(mcp_tools.listing(versioned=True)) + len(admin))


def updated(page: str) -> str:
    """`page` with its generated blocks made again from the server's listings."""
    from dockitchen import mcp_tools
    page = page.replace(generated_block(page), render(mcp_tools.listing(versioned=True)), 1)
    return page.replace(admin_block(page), admin_rendered(), 1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write the tool table of the MCP reference from the server's listing.")
    ap.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help=f"the page (default: {DEFAULT_OUTPUT})")
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 when the page is out of date")
    args = ap.parse_args(argv)
    page = args.output.read_text(encoding="utf-8")
    new = updated(page)
    if args.check:
        if new != page:
            print(f"{args.output} is out of date: run scripts/build_mcp_docs.py", file=sys.stderr)
            return 1
        return 0
    args.output.write_text(new, encoding="utf-8")
    print(f"wrote the tool table of {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
