# Using it from AI tools

An AI agent can drive DocKitchen four ways. Pick the one your tool supports:

| Your tool | Use | What you set up |
| --- | --- | --- |
| Claude Code | the plugin: a skill and an MCP server | `claude plugin install` (below) |
| Any agent that runs shell commands | the `dockitchen` command with `--json` | nothing: `dockitchen init` writes `AGENTS.md` and the skill |
| Claude Desktop, Codex CLI, Cursor, VS Code, Gemini CLI | the MCP server, `dockitchen mcp` | one config entry (below) |
| Several tools at once | the same workspace, each tool its own way | nothing more |

Every way works on the same workspace, so a document one tool starts, another can review.

Every `console` block on this page runs in the package's tests, so the commands and the lines they print are the real
ones (`...` stands for a path or a version that differs on your machine). None of them makes a model call.

## Install the command first

All four ways run the `dockitchen` command, so it must be on your `PATH`:

```
gh auth setup-git
uv tool install git+https://github.com/DataKitchen/dockitchen@v0.2.12
```

`gh auth setup-git` lets git fetch the repo while it is private. The package is not on PyPI yet, so `pip install
dockitchen` does not work. Check it with `dockitchen --version`.

## The Claude Code plugin

The plugin gives Claude Code the DocKitchen skill (what to run for each request) and starts the MCP server for you.

```
claude plugin marketplace add DataKitchen/dockitchen
claude plugin install dockitchen@dockitchen
```

Restart Claude Code. The plugin declares its server as `dockitchen mcp`, so `dockitchen` must be on the `PATH` that
Claude Code sees. Without it, the server does not start; the skill still works if the shell finds the command.

## Any agent: the command and `--json`

An agent that can run commands needs nothing else. Put `--json` on a command and stdout is one JSON object. On
failure it is `{"error": "...", "code": 2}` and the command exits 2. Read [`--json` output](../reference/json-output.md)
for each command's keys.

```console
$ dockitchen init notes
created workspace .../notes
added workspace 'notes': .../notes
$ cd notes
$ dockitchen docs --json
{"code": 0, "lines": ["no documents yet: dockitchen new <doc> --template <name>"], "warnings": [], "documents": []}
```

A command that makes a step ends with one line, `step <id>: <folder>`. The agent reads the step's files in that
folder. `dockitchen docs` lists the documents, with each one's template, main step and current step.

## `AGENTS.md` and the skill

`dockitchen init` writes two files for agents into a new workspace: `AGENTS.md`, a short guide that most coding
agents read on their own, and `.agents/skills/dockitchen/SKILL.md`, the full skill (the same text as the plugin's).
For a workspace made before they existed, run `dockitchen init --agent-files` in it. It writes the two files when they
are missing, never overwrites one, and does not commit; it prints the `git add` line.

```console
$ dockitchen init --agent-files
...AGENTS.md exists; left as it is
....agents/skills/dockitchen/SKILL.md exists; left as it is
```

DocKitchen never reads `AGENTS.md` into a prompt. It is for the agent that drives the workspace.

## The MCP server

`dockitchen mcp` speaks the Model Context Protocol on stdin and stdout. A client starts it as a child process. Its
32 tools are in the [MCP tools reference](../reference/mcp-tools.md). The server finds the workspace as every command
does: from the folder it starts in, `$DOCKITCHEN_WORKSPACE`, or `--workspace <name|path>` before `mcp`. A client with
no working folder needs `--workspace`.

Check it by hand. This sends the first message of the protocol and prints the server's name:

```console
$ printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"hand","version":"1"}}}\n' | dockitchen --workspace notes mcp | grep -o '"serverInfo": {[^}]*}'
"serverInfo": {"name": "dockitchen", "version": "..."}
```

Pick your client. In each snippet, `<name>` is the workspace's name (`dockitchen workspace list`). A client that
starts the server in your project folder does not need `--workspace`; if the project is not the workspace, add
`"--workspace", "<name>"` before `"mcp"`.

### Claude Desktop

Claude Desktop has no working folder, so it needs `--workspace`. Edit `claude_desktop_config.json`
(macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`; Windows:
`%APPDATA%\Claude\claude_desktop_config.json`), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "dockitchen": {
      "command": "dockitchen",
      "args": ["--workspace", "<name>", "mcp"]
    }
  }
}
```

If the server fails to start, give the full path of the command as `command` (run `which dockitchen`; for example
`/Users/you/.local/bin/dockitchen`, written out in full) and read the log,
`~/Library/Logs/Claude/mcp-server-dockitchen.log` on macOS.

### Claude Code without the plugin

The plugin starts the server itself. Without the plugin:

```
claude mcp add --transport stdio dockitchen -- dockitchen mcp
```

Add `--scope project` to write the entry to `.mcp.json` in the project, for everyone who uses it.

### Codex CLI

In `~/.codex/config.toml` (a project's `.codex/config.toml` loads only for a trusted project):

```toml
[mcp_servers.dockitchen]
command = "dockitchen"
args = ["mcp"]
```

### Cursor

In `.cursor/mcp.json` in the project (or `~/.cursor/mcp.json` for every project). Check Cursor's MCP documentation if
this has moved.

```json
{
  "mcpServers": {
    "dockitchen": {
      "command": "dockitchen",
      "args": ["mcp"]
    }
  }
}
```

### VS Code

In `.vscode/mcp.json` in the workspace (VS Code names the list `servers`, not `mcpServers`):

```json
{
  "servers": {
    "dockitchen": {
      "type": "stdio",
      "command": "dockitchen",
      "args": ["mcp"]
    }
  }
}
```

### Gemini CLI

In `~/.gemini/settings.json` (or `.gemini/settings.json` in the project):

```json
{
  "mcpServers": {
    "dockitchen": {
      "command": "dockitchen",
      "args": ["mcp"]
    }
  }
}
```

## Long steps run as jobs

A draft or a review takes a while. The tools `draft`, `run_step`, `review`, `apply_points` and `make_image` start
a background job and answer at once with its id. The agent then:

1. calls `job_status` with the id until `status` is `done`, `failed` or `lost` (not `running`);
2. calls `job_result` for the step that was made (`step`, `path`).

`branch`, `loop` and `replay` answer their plan first (`yes: false`); they start a job only with `yes: true`, so an
agent asks the person before it spends model calls. One job runs on a document at a time. Jobs live in
`.dockitchen/jobs/`, which ignores itself, and they need the workspace on a local disk: a network or synced folder
can break a job's lock. The same commands are in the CLI as `dockitchen job list|status|result`.

## Images

An agent with only the MCP tools puts images in as the app's buttons do. `add_image` takes an image you have, as
base64 `data` (PNG, JPEG, WebP or GIF, up to 10 MB) or an https `url`, with its `alt` text, and adds it at the
`target` (a paragraph such as `p3`, or an image or placeholder such as `img:hero`) at once. `make_image` has the
document's image maker draw one from a `description`: a job, like a draft. The maker is the template's
`image_maker`, else the company-wide `defaults.image_maker`; `status` names it, and a document with none is refused.
One run may make up to the maker's `max_calls` model calls, so ask first. Pass `step`, the draft you looked at, to
either tool: if the document moved on, it is refused and nothing changes. `remove_image` takes an image or a
placeholder out (no model call; its file stays under `images/`).

## Safety

- Arguments are data. A name cannot start with `-`, and free text goes through a file, so a document called `--yes`
  or an instruction with `$(...)` in it does nothing special.
- The server never prints a model key or a notification URL.
- Several agents on one workspace should [claim and comment](comment-and-claim.md) so they do not edit the same
  document at once. A claim only warns by default. To make the agent's step tools refuse a document someone else
  claimed, start the server with claims respected: add `"env": {"DOCKITCHEN_RESPECT_CLAIMS": "1"}` to its entry, or
  put `--respect-claims` before `mcp` in its `args` (`["--respect-claims", "mcp"]`).
