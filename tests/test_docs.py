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
STEP_2_1_COMMANDS = ["workspace list", "workspace add", "workspace use", "workspace remove",
                     "init", "clone", "connect git", "commit", "migrate",
                     "batch", "save-template", "example add", "example remove", "example suggest", "hook library",
                     "check-replay"]


def test_commands_documented():
    documented = COMMAND.findall(COMMANDS.read_text())
    missing = [c for c in STEP_2_1_COMMANDS if c not in documented]
    assert not missing, f"commands with no '### `dockitchen <cmd>`' heading in {COMMANDS.name}: {missing}"
    assert len(documented) == len(set(documented)), "a command is documented twice"
    top = {c.split()[0] for c in documented}
    known = set(cli.FORWARDING) | set(cli.SETUP) | {"workspace", "hook"} | set(_engine_commands())
    assert top <= known, f"headings for commands that do not exist: {sorted(top - known)}"


def _engine_commands():
    import argparse
    from dockitchen.engine import cli as engine_cli
    sub = next(a for a in engine_cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    return list(sub.choices)


HOWTO = ROOT / "docs" / "how-to"
EXAMPLE_HOST = "https://git.example.com/"


def _console_blocks(text: str) -> list[list[tuple[str, list[str]]]]:
    """Each ```console block as [(command, [expected output lines])]."""
    blocks = []
    for body in re.findall(r"^```console\n(.*?)^```", text, re.S | re.M):
        steps = []
        for line in body.splitlines():
            if line.startswith("$ "):
                steps.append((line[2:], []))
            elif line.strip():
                steps[-1][1].append(line)
        blocks.append(steps)
    return blocks


def test_howto_examples_run(tmp_path):
    """Every ```console block in docs/how-to/ runs, in order, in a tmp HOME of its page's own: each command exits 0
    and prints each line shown under it (`...` matches any text). The example host's URLs go to bare repos in tmp (git's insteadOf)."""
    import os
    import subprocess
    import sys
    remotes = tmp_path / "remotes"
    pages = sorted(HOWTO.glob("*.md"))
    assert pages, f"no how-to pages in {HOWTO}"
    for page in pages:
        # each page starts in its own tmp HOME: its workspace names (and which one is current) are its own
        home = tmp_path / f"{page.stem}-home"
        home.mkdir()
        (home / ".gitconfig").write_text(f"[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                         f'[url "file://{remotes}/"]\n\tinsteadOf = {EXAMPLE_HOST}\n')
        env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
               "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"}
        env.pop("DOCKITCHEN_REQUESTED_BY", None)
        text = page.read_text()
        for url in sorted(set(re.findall(re.escape(EXAMPLE_HOST) + r"[\w./-]+\.git", text))):
            bare = remotes / url[len(EXAMPLE_HOST):]
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
        cwd = tmp_path / page.stem
        cwd.mkdir()
        for block in _console_blocks(text):
            for cmd, expected in block:
                if cmd.startswith("cd "):
                    cwd = (cwd / cmd[3:].strip()).resolve()
                    continue
                p = subprocess.run(["bash", "-c", cmd], cwd=cwd, env=env, capture_output=True, text=True)
                assert p.returncode == 0, f"{page.name}: `{cmd}` exited {p.returncode}: {p.stdout}{p.stderr}"
                got = (p.stdout + p.stderr).splitlines()
                for want in expected:
                    rx = re.compile(".*".join(re.escape(part) for part in want.split("...")) + r"\Z")
                    assert any(rx.match(g) for g in got), f"{page.name}: `{cmd}` did not print {want!r}: {got}"
