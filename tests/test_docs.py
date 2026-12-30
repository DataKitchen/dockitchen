"""The reference docs match the code: every key the workspace file reads has its own section, and no section names a
key the code does not read."""
import re
import sys
from pathlib import Path

import pytest

import dockitchen
from dockitchen import cli, portable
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
    known = set(cli.FORWARDING) | set(cli.SETUP) | {"workspace", "hook", "plugins", "plugin"} | set(_engine_commands())
    assert top <= known, f"headings for commands that do not exist: {sorted(top - known)}"


def _engine_commands():
    import argparse
    from dockitchen.engine import cli as engine_cli
    sub = next(a for a in engine_cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    return list(sub.choices)


HOWTO = ROOT / "docs" / "how-to"
EXAMPLE_HOST = "https://git.example.com/"


def _console_blocks(text: str) -> list[list[tuple[str, list[str]]]]:
    """Each ```console block as [(command, [expected output lines])]. A line `[exit N]` is not output: it says the
    command exits N (default 0). A command line ending in ` \\` goes on on the next line (`> ` before it), as in a
    shell, so long commands stay within the page's width."""
    blocks = []
    for body in re.findall(r"^```console\n(.*?)^```", text, re.S | re.M):
        steps = []
        for line in body.splitlines():
            if steps and steps[-1][0].endswith(" \\") and not steps[-1][1] and line.startswith("> "):
                steps[-1] = (steps[-1][0][:-1] + line[2:], [])
            elif line.startswith("$ "):
                steps.append((line[2:], []))
            elif line.strip():
                steps[-1][1].append(line)
        blocks.append(steps)
    return blocks


def _exit_marker(expected: list[str]) -> tuple[int, list[str]]:
    """The exit code a console example expects (its `[exit N]` line, else 0) and the other expected lines."""
    code = 0
    rest = []
    for line in expected:
        m = re.fullmatch(r"\[exit (\d+)\]", line)
        if m:
            code = int(m.group(1))
        else:
            rest.append(line)
    return code, rest


@pytest.mark.skipif(sys.platform == "win32", reason="the examples print POSIX paths; they run on Linux and macOS")
def test_howto_examples_run(tmp_path):
    """Every ```console block in docs/how-to/ runs, in order, in a tmp HOME of its page's own: each command exits 0
    and prints each line shown under it (`...` matches any text). The example host's URLs go to bare repos in tmp (git's insteadOf)."""
    import os
    import subprocess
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
                p = subprocess.run([portable.exe("bash"), "-c", cmd], cwd=cwd, env=env, capture_output=True, text=True)
                want_exit, expected = _exit_marker(expected)
                assert p.returncode == want_exit, f"{page.name}: `{cmd}` exited {p.returncode}, not {want_exit}: {p.stdout}{p.stderr}"
                got = (p.stdout + p.stderr).splitlines()
                for want in expected:
                    rx = re.compile(".*".join(re.escape(part) for part in want.split("...")) + r"\Z")
                    assert any(rx.match(g) for g in got), f"{page.name}: `{cmd}` did not print {want!r}: {got}"


# -- Step 2.2b Task 12: plugin how-tos, the API reference, published schemas, SECURITY.md --------------------------------

DOCS = ROOT / "docs"
PLUGIN_PAGES = ["how-to/write-a-reviewer.md", "how-to/write-a-step.md", "how-to/write-a-destination.md",
                "how-to/connect-a-model.md", "reference/plugin-api.md"]
STEP_2_2B_COMMANDS = ["plugins", "plugin check", "connect model", "site build", "site workflow", "publish --dry-run"]


def test_plugin_pages_exist():
    missing = [p for p in PLUGIN_PAGES if not (DOCS / p).is_file()]
    assert not missing, f"missing pages: {missing}"
    assert (ROOT / "SECURITY.md").is_file()


def test_plugin_commands_documented_and_real():
    documented = COMMAND.findall(COMMANDS.read_text())
    missing = [c for c in STEP_2_2B_COMMANDS if c not in documented]
    assert not missing, f"commands with no heading in {COMMANDS.name}: {missing}"
    import pytest
    from dockitchen.site_cli import main as site_main
    for sub in ("build", "workflow"):          # --help exits 0 only for a real subcommand
        with pytest.raises(SystemExit) as e:
            site_main([sub, "--help"])
        assert e.value.code == 0
    assert "plugins" in cli._parser().format_help() and "plugin" in cli._parser().format_help()


def test_published_schemas_equal_the_packaged_files():
    import dockitchen
    pkg = Path(dockitchen.__file__).resolve().parent
    pairs = {f"{n}.schema.json": pkg / "plugins" / "schemas" / f"{n}.schema.json"
             for n in ("manifest", "step-message", "findings")}
    pairs["template.schema.json"] = pkg / "engine" / "template_schema.json"
    pairs["pack.schema.json"] = pkg / "packs" / "pack.schema.json"
    for name, packaged in pairs.items():
        published = DOCS / "reference" / "schemas" / name
        assert published.is_file(), f"{name} is not published under docs/reference/schemas/"
        assert published.read_bytes() == packaged.read_bytes(), f"{name} differs from {packaged}"


def test_security_policy_names_the_private_report_route():
    text = (ROOT / "SECURITY.md").read_text()
    assert "Report a vulnerability" in text and "DataKitchen/dockitchen" in text
    assert "sandbox" in text and "full privileges" in text
    # The one address it may give is the project's own contact (README, SUPPORT.md, pyproject.toml): never invent one
    import re
    assert {a.rstrip(".") for a in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)} == {"dockitchen@datakitchen.io"}
    assert "within 14 days" in text


def _titled_blocks(text: str) -> dict[str, str]:
    return {m.group(2): m.group(3) for m in re.finditer(r'^```(\w+) title="([^"]+)"\n(.*?)^```', text, re.S | re.M)}


def test_write_a_step_example_passes_the_contract_check(tmp_path, monkeypatch):
    """The two files shown in the how-to are written into a temp workspace as they are and pass check_step; the step
    also does what the page says (trims trailing spaces, logs the count) when run through the step host."""
    import yaml
    from dockitchen import workspace
    from dockitchen.engine import step_host
    from dockitchen.plugins import registry
    from dockitchen.testing import contract
    files = _titled_blocks((HOWTO / "write-a-step.md").read_text())
    assert set(files) == {"plugin.yaml", "trim_space.py"}, sorted(files)
    plugin = tmp_path / "ws" / "plugins" / "trim-space"
    plugin.mkdir(parents=True)
    for name, body in files.items():
        (plugin / name).write_text(body)
    manifest = yaml.safe_load(files["plugin.yaml"])
    (tmp_path / "ws" / workspace.FILE).write_text(yaml.safe_dump({"plugins": {manifest["name"]: "plugins/trim-space/plugin.yaml"}}))
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(tmp_path / "ws"))
    workspace._load.cache_clear()
    registry._reset()
    try:
        assert contract.check_step("trim-space") == []
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        res = step_host.run_plugin_step(
            registry.find("step", "trim-space").obj,
            {"document": "# T  \n\nbody \n", "target": None, "note": "", "params": {}, "sources": {},
             "run_dir": str(run_dir), "doc_root": str(tmp_path)},
            model_cb=lambda *a: "unused")
        assert res.ok, res.error
        assert res.document == "# T\n\nbody\n" and res.logs == ["trimmed 2 line(s)"]
    finally:
        workspace._load.cache_clear()
        registry._reset()


# -- Step 2.3 Task 11: test a template, run DocKitchen in CI, the new commands ------------------------------------------

TWO_THREE_PAGES = ["how-to/test-a-template.md", "how-to/run-dockitchen-in-ci.md"]
STEP_2_3_COMMANDS = ["test", "ci", "publish", "publish --pending", "site check", "github-action", "add <doc> plugin"]


def test_two_three_pages_exist():
    missing = [p for p in TWO_THREE_PAGES if not (DOCS / p).is_file()]
    assert not missing, f"missing pages: {missing}"


def test_two_three_commands_documented():
    headings = re.findall(r"^### `dockitchen ([^`]+)`", COMMANDS.read_text(), re.M)
    missing = [c for c in STEP_2_3_COMMANDS if c not in headings]
    assert not missing, f"commands with no heading in {COMMANDS.name}: {missing}"
    for name in ("test", "ci", "github-action"):
        assert name in cli.FORWARDING or name in _engine_commands(), name


def test_exit_marker_in_console_examples():
    steps = _console_blocks("```console\n$ false\n[exit 1]\n$ echo hi\nhi\n```\n")[0]
    assert steps == [("false", ["[exit 1]"]), ("echo hi", ["hi"])]
    assert _exit_marker(["[exit 1]"]) == (1, []) and _exit_marker(["hi"]) == (0, ["hi"])
    import subprocess
    assert subprocess.run(["bash", "-c", "exit 1"]).returncode == _exit_marker(["[exit 1]"])[0]


def test_file_input_type_documented():
    assert "type: file" in COMMANDS.read_text(), f"{COMMANDS.name} does not name the `type: file` input"


# -- Step 2.4 Task 12: AI tools, comment and claim, the MCP and --json references ---------------------------------------

TWO_FOUR_PAGES = ["how-to/use-it-from-ai-tools.md", "how-to/comment-and-claim.md", "reference/mcp-tools.md",
                  "reference/json-output.md"]
STEP_2_4_COMMANDS = ["docs", "branch", "comment add", "comment list", "comment reply", "comment resolve", "claim",
                     "unclaim", "claims", "job list", "job status", "job result", "serve", "add <doc> review"]


def test_two_four_pages_exist():
    missing = [p for p in TWO_FOUR_PAGES if not (DOCS / p).is_file()]
    assert not missing, f"missing pages: {missing}"


def test_two_four_commands_documented():
    headings = re.findall(r"^### `dockitchen ([^`]+)`", COMMANDS.read_text(), re.M)
    missing = [c for c in STEP_2_4_COMMANDS if c not in headings]
    assert not missing, f"commands with no heading in {COMMANDS.name}: {missing}"
    text = COMMANDS.read_text()
    for word in ("--respect-claims", "step <id>: <folder>", "--versions-file", "--agent-files", "nothing to commit"):
        assert word in text, f"{COMMANDS.name} does not mention {word}"


def test_mcp_reference_lists_every_tool():
    """Every tool has a row naming each of its arguments: the 36 and, in their own section, the four admin tools
    (Task 31)."""
    from dockitchen import mcp_tools
    from dockitchen.server import mcp_admin
    text = (DOCS / "reference" / "mcp-tools.md").read_text()
    rows = {m.group(1) for m in re.finditer(r"^\| `([a-z_]+)` \|", text, re.M)}
    every = set(mcp_tools.TOOLS) | set(mcp_admin.TOOLS)
    assert rows == every, f"missing {sorted(every - rows)}, unknown {sorted(rows - every)}"
    schemas = {t.name: t.input_schema for t in mcp_tools.TOOLS.values()}
    schemas.update({name: t["inputSchema"] for name, t in mcp_admin.TOOLS.items()})
    for name, schema in schemas.items():
        row = next(line for line in text.splitlines() if line.startswith(f"| `{name}` |"))
        for arg in schema["properties"]:
            assert f"`{arg}`" in row, f"{name}: the argument {arg} is not in its row"
    admin = text[text.index("## Admin tools"):]
    assert "admin-only" in admin and "needs the admin role" in admin and "confirm_token" in admin


def _build_mcp_docs():
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_mcp_docs", ROOT / "scripts" / "build_mcp_docs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mcp_docs_match_listing():
    """docs/reference/mcp-tools.md's tool table is what `scripts/build_mcp_docs.py` makes from the server's own
    `tools/list` (Task 25): regenerate it with `uv run python scripts/build_mcp_docs.py` after changing a tool."""
    from dockitchen import mcp_tools
    build = _build_mcp_docs()
    page = (DOCS / "reference" / "mcp-tools.md").read_text(encoding="utf-8")
    assert build.generated_block(page) == build.render(mcp_tools.listing(versioned=True))
    assert f"It has {len(mcp_tools.TOOLS)} tools" in page and len(mcp_tools.TOOLS) == 43
    assert build.admin_block(page) == build.admin_rendered()
    assert "an admin sees 47 tools" in page
    assert build.updated(page) == page
    assert "dockitchen mcp`" not in page and "stdin and stdout" not in page


def test_json_reference_lists_every_schema():
    import dockitchen
    schemas = sorted(p.name for p in (Path(dockitchen.__file__).resolve().parent / "schemas" / "json").glob("*.json"))
    text = (DOCS / "reference" / "json-output.md").read_text()
    missing = [n for n in schemas if f"`{n}`" not in text]
    assert not missing, f"schema files not listed in json-output.md: {missing}"


def test_ai_tool_snippets_parse():
    """Task 25: every client reaches the server's MCP over HTTP, at a URL ending in /mcp; none starts a stdio
    `dockitchen mcp` (retired). Claude Desktop reaches it through the mcp-remote bridge."""
    import json
    import tomllib
    text = (HOWTO / "use-it-from-ai-tools.md").read_text()
    url = "https://dockitchen.example.com/mcp"          # Task 49: the page leads with a team server's address
    blocks = re.findall(r"^```(json|toml)\n(.*?)^```", text, re.S | re.M)
    assert [k for k, _ in blocks].count("json") == 4, "Claude Desktop, Cursor, VS Code and Gemini CLI have a JSON snippet"
    toml = [tomllib.loads(b)["mcp_servers"]["dockitchen"] for k, b in blocks if k == "toml"]
    assert toml == [{"url": url}]
    # each client's own key (Review M1): VS Code reads `servers` with a `type`, the others `mcpServers`
    desktop, cursor, vscode, gemini = (json.loads(b) for k, b in blocks if k == "json")
    for client in (desktop, cursor, gemini):
        assert set(client) == {"mcpServers"}, client
    assert set(vscode) == {"servers"}
    assert vscode["servers"]["dockitchen"] == {"type": "http", "url": url}
    assert cursor["mcpServers"]["dockitchen"] == {"url": url}
    assert gemini["mcpServers"]["dockitchen"] == {"httpUrl": url}
    assert desktop["mcpServers"]["dockitchen"]["args"][-1] == url
    assert ".vscode/mcp.json" in text
    assert f"claude mcp add --transport http dockitchen {url}" in text
    assert "claude mcp add --transport http dockitchen http://127.0.0.1:8765/mcp" in text   # a single-user server
    assert "--transport stdio" not in text and '"args": ["mcp"]' not in text


def test_ai_tools_page_counts_the_tools_and_says_how_to_add_a_second_instance():
    """Review P37: the tool count on the page is the server's. B6: the plugin reaches the server whose address the
    install asked for (`userConfig` `server_url`), and the page says to add a second instance by hand under its own name. (The stdio server's
    `--respect-claims` entry went with it: the HTTP server has no per-client flags.)"""
    from dockitchen import mcp_tools
    text = (HOWTO / "use-it-from-ai-tools.md").read_text()
    assert f"{len(mcp_tools.TOOLS)} tools" in text and len(mcp_tools.TOOLS) == 43
    assert "${user_config.server_url}/mcp" in text and "DOCKITCHEN_URL" not in text
    for line in ("/plugin marketplace add DataKitchen/dockitchen", "/plugin install dockitchen@dockitchen",
                 "/plugin configure dockitchen@dockitchen", "--config server_url="):
        assert line in text, line
    second = text.split("## Two instances", 1)[1].split("\n## ", 1)[0]
    assert "under its own name" in second and "claude mcp add --transport http dockitchen-mine" in second
    # Task 49: installing the command moved to the advanced page; the release pin is checked there
    assert f"@v{dockitchen.__version__}" in (HOWTO / "run-without-a-server.md").read_text()


def test_packaged_skill_is_the_plugin_skill_and_drives_the_mcp_tools():
    """Task 49: the skill drives the server's MCP tools only. It names every tool, and no `dockitchen` command."""
    import dockitchen
    from dockitchen import mcp_tools
    skill = ROOT / "skills" / "dockitchen" / "SKILL.md"
    packaged = Path(dockitchen.__file__).resolve().parent / "data" / "agents" / "SKILL.md"
    assert skill.read_bytes() == packaged.read_bytes()
    text = skill.read_text()
    missing = [t for t in mcp_tools.TOOLS if f"`{t}`" not in text]
    assert not missing, f"the skill does not name {missing}"
    body = text.split("\n---", 1)[1]
    # the one command named is `dockitchen test`, where a template is checked in the content repo (not run by the agent)
    named = re.findall(r"`dockitchen ([a-z][a-z-]*)", body)
    assert set(named) <= {"test"}, f"the skill tells the agent to run a dockitchen command: {named}"
    assert "--json" not in body and "dockitchen app" not in body


# -- Step 2.5 Task 15: the app docs ---------------------------------------------------------------------------------------

STEP_2_5_COMMANDS = ["serve", "trust list", "trust approve", "trust forget", "audit", "sync", "job cancel"]
APP_PAGE = HOWTO / "use-the-app.md"


def test_two_five_pages_exist():
    assert APP_PAGE.is_file()
    assert "use-the-app.md" in (HOWTO / "start-from-the-example.md").read_text()
    assert "docs/how-to/use-the-app.md" in (ROOT / "SECURITY.md").read_text()


def test_two_five_commands_documented():
    documented = COMMAND.findall(COMMANDS.read_text())
    missing = [c for c in STEP_2_5_COMMANDS if c not in documented]
    assert not missing, f"commands with no heading in {COMMANDS.name}: {missing}"
    text = COMMANDS.read_text()
    for word in ("open: <link>", "next start", "DOCKITCHEN_TRUST=all"):
        assert word in text, f"commands.md does not say {word!r}"
    assert "DOCKITCHEN_TRUST=all" in (HOWTO / "run-dockitchen-in-ci.md").read_text()
    assert "preview" in WORKSPACE_FILE.read_text()


def test_how_to_app_mentions_each_tab():
    text = APP_PAGE.read_text()
    for word in ("Documents", "Templates", "Settings", "Instructions", "Jobs", "Publish…", "how: command",
                 "../server/publishing.md#approval-covers-the-listed-files"):
        assert word in text, f"the app page does not mention {word}"
    # The audit is the admin's (Task 50): the user page sends no one to a local command, and the page it points at
    # names it.
    assert "dockitchen audit" not in text
    assert "dockitchen audit" in (DOCS / "server" / "publishing.md").read_text()


def test_advanced_page_names_the_app_commands():
    """Task 49: the single-user server and its commands moved from the skill to the advanced page."""
    text = (HOWTO / "run-without-a-server.md").read_text()
    for word in ("dockitchen serve", "--single-user", "dockitchen trust", "dockitchen audit", "open: <link>"):
        assert word in text


LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")


def _anchors(md: str) -> set[str]:
    """GitHub's heading anchors: lowercase, punctuation dropped, spaces to dashes; a repeat gets -1, -2..."""
    md = re.sub(r"(?ms)^```.*?^```", "", md)
    seen: dict[str, int] = {}
    out = set()
    for h in re.findall(r"(?m)^#{1,6} +(.+?) *#*$", md):
        a = re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-")
        n = seen.get(a, 0)
        out.add(a if n == 0 else f"{a}-{n}")
        seen[a] = n + 1
    return out


def test_every_relative_link_in_the_docs_resolves():
    """Every relative link in docs/ (and the top-level docs) names a file that exists, and an anchor the target's
    headings make."""
    pages = list((ROOT / "docs").rglob("*.md"))
    pages += [ROOT / "SECURITY.md", ROOT / "CHANGELOG.md", ROOT / "skills" / "dockitchen" / "SKILL.md"]
    broken = []
    for page in pages:
        text = re.sub(r"(?ms)^```.*?^```", "", page.read_text(encoding="utf-8"))
        text = re.sub(r"`[^`\n]*`", "", text)
        for target in LINK.findall(text):
            if re.match(r"[a-z]+:", target) or target.startswith("//"):
                continue
            path, _, anchor = target.partition("#")
            dest = (page.parent / path).resolve() if path else page
            if not dest.exists():
                broken.append(f"{page.relative_to(ROOT)}: {target} (no such file)")
            elif anchor and dest.suffix == ".md" and anchor not in _anchors(dest.read_text(encoding="utf-8")):
                broken.append(f"{page.relative_to(ROOT)}: {target} (no such heading)")
    assert not broken, "\n".join(broken)


def test_docs_index_links_every_user_page():
    index = (ROOT / "docs" / "README.md").read_text()
    for page in [*(ROOT / "docs" / "how-to").glob("*.md"), ROOT / "docs" / "server" / "README.md"]:
        assert page.relative_to(ROOT / "docs").as_posix() in index, page.name
    server = (ROOT / "docs" / "server" / "README.md").read_text()
    for page in (ROOT / "docs" / "server").glob("*.md"):
        if page.name != "README.md":
            assert f"({page.name}" in server, page.name
    assert "750 KB" in server


# -- 0.5.3 Task 21: set it up for a team, connect a repo --------------------------------------------------------------

TEAM_PAGES = ["how-to/set-it-up-for-a-team.md", "how-to/connect-a-repo.md"]


def test_team_and_connect_pages_linked_from_docs_index():
    index = (DOCS / "README.md").read_text()
    for page in TEAM_PAGES:
        assert (DOCS / page).is_file(), page
        assert f"]({page})" in index, f"docs/README.md does not link {page}"
    assert "set-it-up-for-a-team.md" in (DOCS / "server" / "README.md").read_text()
    assert "set-it-up-for-a-team.md" in (ROOT / "src" / "dockitchen" / "app" / "static" / "pages" / "instructions.js").read_text()


def test_team_and_connect_pages_links_resolve_and_are_clean():
    assert "## Git sync" in COMMANDS.read_text()
    for page in TEAM_PAGES:
        path = DOCS / page
        text = path.read_text()
        for target in re.findall(r"\]\(([^)#:]+\.md)(?:#[^)]*)?\)", text):
            assert (path.parent / target).resolve().is_file(), f"{page} links {target}, which does not exist"
        assert max(len(line) for line in text.splitlines()) <= 120, f"{page} has a line longer than 120 characters"
        assert not re.search(r"datakitchen", text, re.I), f"{page} names a company"
        assert "TBD" not in text


def test_every_docs_page_is_in_the_site_nav():
    """The docs site (mkdocs.yml) lists every page in docs/, and nothing that is not there."""
    import yaml

    def pages(node):
        if isinstance(node, str):
            yield node
        elif isinstance(node, list):
            for n in node:
                yield from pages(n)
        elif isinstance(node, dict):
            for v in node.values():
                yield from pages(v)

    # BaseLoader: skips the !!python tag  (S506: BaseLoader builds no objects)
    cfg = yaml.load((ROOT / "mkdocs.yml").read_text(), Loader=yaml.BaseLoader)  # noqa: S506
    listed = sorted(pages(cfg["nav"]))
    on_disk = sorted(p.relative_to(ROOT / "docs").as_posix() for p in (ROOT / "docs").rglob("*.md"))
    assert listed == on_disk


def test_plugins_section_matches_the_manifest_schema():
    """0.7 review: the `plugins` section says what a manifest needs now: only `kind` by schema, and `api` (a range) or
    `api_version` for the plugin API."""
    import json
    schema = json.loads((ROOT / "src" / "dockitchen" / "plugins" / "schemas" / "manifest.schema.json").read_text())
    text = WORKSPACE_FILE.read_text()
    section = text.split("### `plugins`", 1)[1].split("\n## ", 1)[0]
    assert schema["required"] == ["kind"]
    assert "Only `kind` is required" in section
    assert "`api`, a range" in section and "`api_version`" in section
