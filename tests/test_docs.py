"""The reference docs match the code: every key the workspace file reads has its own section, and no section names a
key the code does not read."""
import re
from pathlib import Path

from dockitchen.workspace import KEYS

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
