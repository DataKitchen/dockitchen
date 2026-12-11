"""The reference docs match the code: every key the workspace file reads has its own section, and no section names a
key the code does not read."""
import re
from pathlib import Path

from dockitchen.workspace import KEYS
from dockitchen import cli

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_FILE = ROOT / "docs" / "reference" / "workspace-file.md"
SECTION = re.compile(r"^### `([a-z_]+)`", re.M)


def test_every_workspace_key_documented():
    documented = SECTION.findall(WORKSPACE_FILE.read_text())
    missing = [k for k in KEYS if k not in documented]
    assert not missing, f"keys with no '### `<key>`' section in {WORKSPACE_FILE.name}: {missing}"
    unknown = [k for k in documented if k not in KEYS]
    assert not unknown, f"sections for keys the workspace file does not read: {unknown}"
    assert len(documented) == len(set(documented)), "a key is documented twice"


COMMANDS = ROOT / "docs" / "reference" / "commands.md"
COMMAND = re.compile(r"^### `dockitchen ([a-z-]+(?: [a-z-]+)?)`", re.M)
# The commands each Step 2.1 task adds; the list grows with the tasks.
STEP_2_1_COMMANDS = ["workspace list", "workspace add", "workspace use", "workspace remove"]


def test_commands_documented():
    documented = COMMAND.findall(COMMANDS.read_text())
    missing = [c for c in STEP_2_1_COMMANDS if c not in documented]
    assert not missing, f"commands with no '### `dockitchen <cmd>`' heading in {COMMANDS.name}: {missing}"
    assert len(documented) == len(set(documented)), "a command is documented twice"
    top = {c.split()[0] for c in documented}
    known = set(cli.FORWARDING) | {"workspace"} | set(_engine_commands())
    assert top <= known, f"headings for commands that do not exist: {sorted(top - known)}"


def _engine_commands():
    import argparse
    from dockitchen.engine import cli as engine_cli
    sub = next(a for a in engine_cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    return list(sub.choices)
