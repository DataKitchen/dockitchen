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


def test_skill_says_how_to_install():
    text = SKILL.read_text()
    assert f"uv tool install git+https://github.com/DataKitchen/dockitchen@v{dockitchen.__version__}" in text
    assert "gh auth setup-git" in text          # the repo is private: git needs credentials


def test_skill_checks_its_version_against_the_cli():
    """`dockitchen workspace --json` carries the CLI's version; the skill names its own and says how to upgrade."""
    text = SKILL.read_text()
    assert f"This skill is version {dockitchen.__version__}" in text
    before = text.split("## Before anything", 1)[1].split("\n## ", 1)[0]
    assert "`version`" in before and "uv tool install --force" in before
    assert "claude plugin update dockitchen@dockitchen" in before


def test_skill_says_what_to_do_when_agent_rules_is_missing():
    before = SKILL.read_text().split("## Before anything", 1)[1].split("\n## ", 1)[0]
    assert "does not exist" in before and "ask" in before


def test_open_reads_either_link_shape():
    text = (ROOT / "commands" / "open.md").read_text()
    assert "`url`" in text and "string" in text


def _code(text: str) -> list[str]:
    """The fenced blocks and inline code spans of a markdown file."""
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", text, re.S | re.M)
    rest = re.sub(r"^```[^\n]*\n.*?^```", "", text, flags=re.S | re.M)
    return blocks + re.findall(r"`([^`\n]+)`", rest)


def test_skill_commands_exist():
    sub = next(a for a in _parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
    known = set(sub) | set(FORWARDING)
    seen = set()
    for p in [SKILL, *COMMANDS]:
        for code in _code(p.read_text()):
            for name in re.findall(r"(?:^|[\s;(])dockitchen ([a-z][a-z-]*)", code, re.M):
                seen.add(name)
                assert name in known, f"{p.name}: `dockitchen {name}` is not a dockitchen subcommand"
    assert {"workspace", "new", "add", "run", "canvas", "publish-queue", "canvases"} <= seen, seen


def test_commands_reference_skill():
    assert {p.stem for p in COMMANDS} == {"new", "review", "open"}
    for p in COMMANDS:
        assert frontmatter(p).get("description"), f"{p.name} has no description"
        text = p.read_text()
        assert "$ARGUMENTS" in text, p.name
        assert "dockitchen" in text.split("---\n", 2)[2], p.name


def test_open_asks_before_publishing():
    """/dockitchen:open prints a link; with no link yet it says so and publishes only after the user says go."""
    text = (ROOT / "commands" / "open.md").read_text().split("---\n", 2)[2]
    steps = [s for s in re.split(r"\n(?=\d+\. )", text) if re.match(r"\d+\. ", s) and "publish" in s.lower()]
    assert steps, "open.md never says what happens when there is no link"
    assert "publishes\nnothing" in text or "publishes nothing" in text
    for s in steps:
        assert "no link" in s.lower() and "ask" in s.lower() and "go" in s.lower(), s


def test_plugin_mcp_is_http():
    """The plugin reaches the MCP of a running `dockitchen serve` over streamable HTTP (Task 25): one tool set, the
    server's, at the URL the user configures in $DOCKITCHEN_URL (default: a single-user server on this computer). No
    host is written in: the repository is public."""
    m = json.loads(PLUGIN.read_text())
    assert m["mcpServers"] == {"dockitchen": {"type": "http", "url": "${DOCKITCHEN_URL:-http://127.0.0.1:8765}/mcp"}}
    assert "mcp" not in FORWARDING
    assert "datakitchen.io" not in PLUGIN.read_text()
