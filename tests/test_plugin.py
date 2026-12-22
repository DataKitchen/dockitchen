"""The repo is a Claude Code plugin (`dockitchen`) and its own marketplace: install id `dockitchen@dockitchen`."""
import argparse
import json
import re
from pathlib import Path

import dockitchen
from dockitchen.cli import FORWARDING, TAGLINE, _parser

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / ".claude-plugin" / "plugin.json"
MARKET = ROOT / ".claude-plugin" / "marketplace.json"
SKILL = ROOT / "skills" / "dockitchen" / "SKILL.md"
COMMANDS = sorted((ROOT / "commands").glob("*.md"))


def frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text()
    assert text.startswith("---\n"), f"{path.name} has no frontmatter"
    head = text.split("---\n", 2)[1]
    out = {}
    for line in head.splitlines():
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip()
    return out


def test_manifest():
    m = json.loads(PLUGIN.read_text())
    assert m["name"] == "dockitchen"
    assert m["version"] == dockitchen.__version__
    assert m["description"] == TAGLINE
    assert m["license"] == "Apache-2.0"


def test_marketplace():
    m = json.loads(MARKET.read_text())
    assert m["name"] == "dockitchen"
    assert [{k: p[k] for k in ("name", "source")} for p in m["plugins"]] == [{"name": "dockitchen", "source": "./"}]
    assert m["plugins"][0]["version"] == dockitchen.__version__


def test_skill_frontmatter():
    fm = frontmatter(SKILL)
    assert fm["name"] == "dockitchen"
    d = fm["description"]
    assert "dockitchen" in d
    for word in ("Chris", "DataKitchen", "pharma"):
        assert word.lower() not in d.lower(), f"the skill description names {word!r}"


def test_skill_has_no_old_prefix():
    for p in [SKILL, *COMMANDS]:
        text = p.read_text()
        assert "writer/.venv" not in text, p.name
        assert "writer.py" not in text, p.name


def test_skill_says_how_to_connect():
    """Task 49: the skill drives a server's MCP tools; with no tools it says how to add the server and sign in.
    Installing the command is on the advanced page."""
    text = SKILL.read_text()
    before = text.split("## Before anything", 1)[1].split("\n## ", 1)[0]
    assert "/plugin configure dockitchen@dockitchen" in before and "claude mcp add --transport http dockitchen" in before
    assert "DOCKITCHEN_URL" not in text
    assert "sign in" in before
    assert "uv tool install" not in text


def test_skill_checks_its_version_against_the_cli():
    """The `workspace` tool carries the server's version; the skill names its own and says how to update the plugin
    (the server's version is its admin's to change)."""
    text = SKILL.read_text()
    assert f"This skill is version {dockitchen.__version__}" in text
    before = text.split("## Before anything", 1)[1].split("\n## ", 1)[0]
    assert "`version`" in before and "`workspace`" in before
    assert "claude plugin update dockitchen@dockitchen" in before


def test_skill_says_what_to_do_when_agent_rules_is_missing():
    before = SKILL.read_text().split("## Before anything", 1)[1].split("\n## ", 1)[0]
    assert "does not exist" in before and "ask" in before


def test_open_prints_the_open_document_link():
    text = (ROOT / "commands" / "open.md").read_text()
    assert "`open_document`" in text and "`url`" in text


def _code(text: str) -> list[str]:
    """The fenced blocks and inline code spans of a markdown file."""
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", text, re.S | re.M)
    rest = re.sub(r"^```[^\n]*\n.*?^```", "", text, flags=re.S | re.M)
    return blocks + re.findall(r"`([^`\n]+)`", rest)


def test_skill_commands_exist():
    """Any `dockitchen` command still named is a real one; since Task 49 the skill and the slash commands drive MCP
    tools, so every tool they name is one the server serves, and the slash commands name no command."""
    from dockitchen.mcp_tools import TOOLS
    sub = next(a for a in _parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
    known = set(sub) | set(FORWARDING)
    for p in [SKILL, *COMMANDS]:
        for code in _code(p.read_text()):
            for name in re.findall(r"(?:^|[\s;(])dockitchen ([a-z][a-z-]*)(?![a-z:-])", code, re.M):
                assert name in known, f"{p.name}: `dockitchen {name}` is not a dockitchen subcommand"
    for p in COMMANDS:
        codes = _code(p.read_text())
        assert not [c for c in codes if c.startswith("dockitchen ")], p.name
        tools = [c for c in codes if re.fullmatch(r"[a-z]+(?:_[a-z]+)+|workspace|status|diff|draft|review|edit", c)]
        assert tools, f"{p.name} names no MCP tool"
        assert set(tools) <= set(TOOLS), (p.name, set(tools) - set(TOOLS))


def test_commands_reference_skill():
    assert {p.stem for p in COMMANDS} == {"new", "review", "open"}
    for p in COMMANDS:
        assert frontmatter(p).get("description"), f"{p.name} has no description"
        text = p.read_text()
        assert "$ARGUMENTS" in text, p.name
        assert "dockitchen" in text.split("---\n", 2)[2], p.name


def test_open_publishes_nothing():
    """/dockitchen:open only prints the web app's link (Task 49: there is no canvas to publish any more)."""
    text = (ROOT / "commands" / "open.md").read_text().split("---\n", 2)[2]
    assert "publishes\nnothing" in text or "publishes nothing" in text


def test_plugin_mcp_is_http():
    """B6: the plugin is a thin wrapper. Its one MCP entry reaches a running server over streamable HTTP, at the address
    the user gives when installing (`userConfig` `server_url`, required, no default). No local command runs, no key or
    header is configured (the user signs in), and no host is written in: the repository is public."""
    m = json.loads(PLUGIN.read_text())
    assert m["mcpServers"] == {"dockitchen": {"type": "http", "url": "${user_config.server_url}/mcp"}}
    assert set(m["userConfig"]) == {"server_url"}
    opt = m["userConfig"]["server_url"]
    assert opt["type"] == "string" and opt["required"] is True and "default" not in opt
    assert not opt.get("sensitive") and opt["title"] and "/mcp" in opt["description"]
    assert "mcp" not in FORWARDING
    text = PLUGIN.read_text()
    assert "datakitchen.io" not in text and "DOCKITCHEN_URL" not in text
    for word in ("command", "args", "headers", "env", "hooks"):
        assert f'"{word}"' not in text, word
    assert not (ROOT / ".mcp.json").exists() and not (ROOT / "hooks").exists()
