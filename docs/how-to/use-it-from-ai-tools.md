# Using it from AI tools

An AI agent can drive DocKitchen four ways. Pick the one your tool supports:

| Your tool | Use | What you set up |
| --- | --- | --- |
| Claude Code | the plugin: a skill and the server's MCP | `claude plugin install` (below) |
| Any agent that runs shell commands | the `dockitchen` command with `--json` | nothing: `dockitchen init` writes `AGENTS.md` and the skill |
| Claude Desktop, Codex CLI, Cursor, VS Code, Gemini CLI | the MCP of `dockitchen serve`, over HTTP | one config entry (below) |
| Several tools at once | the same workspace, each tool its own way | nothing more |

Every way works on the same workspace, so a document one tool starts, another can review.

Every `console` block on this page runs in the package's tests, so the commands and the lines they print are the real
ones (`...` stands for a path or a version that differs on your machine). None of them makes a model call.

## Install the command first

All four ways need the `dockitchen` command on your `PATH`:

```
gh auth setup-git
uv tool install git+https://github.com/DataKitchen/dockitchen@v0.2.12
```

`gh auth setup-git` lets git fetch the repo while it is private. The package is not on PyPI yet, so `pip install
dockitchen` does not work. Check it with `dockitchen --version`.

## The Claude Code plugin

The plugin gives Claude Code the DocKitchen skill (what to run for each request) and connects it to the MCP of a
running DocKitchen server.

```
claude plugin marketplace add DataKitchen/dockitchen
claude plugin install dockitchen@dockitchen
```

Restart Claude Code. The plugin's MCP entry is

```
"dockitchen": {"type": "http", "url": "${DOCKITCHEN_URL:-http://127.0.0.1:8765}/mcp"}
```

so it reaches a single-user server on this computer (`dockitchen serve --single-user` on port 8765; see
[Open the app](use-the-app.md#open-the-app)) unless `DOCKITCHEN_URL` names another server, such as your team's
(`export DOCKITCHEN_URL=https://dockitchen.example.com`). The first call opens your browser to sign in to that server.
With no server running, the MCP tools are missing; the skill still works if the shell finds the command.

The plugin gives you one tool set, the server's. If you added the same server by hand before (`claude mcp add ...`),
remove that entry (`claude mcp remove <name>`) so its tools are not listed twice.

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

`dockitchen serve` serves the MCP at `<public_url>/mcp` over streamable HTTP: `http://127.0.0.1:8765/mcp` for a
single-user server on this computer, `https://<host>/mcp` for a team's server. Its 32 tools are in the
[MCP tools reference](../reference/mcp-tools.md), and they work on the server's own workspace. The stdio
`dockitchen mcp` of earlier versions is retired: it says that `dockitchen serve --single-user` replaced it, and does
nothing else.

A client signs in one of two ways:

- **OAuth**: the client opens your browser on the server's sign-in page the first time, and keeps the token it gets.
  Claude Code, Codex CLI, Cursor, VS Code and Gemini CLI do this for a URL with no token.
- **A personal access token**: make one on the app's Tokens page and send it as the header
  `Authorization: Bearer <token>`, for a client that cannot open a browser (a script, CI).

Check that a server answers by hand (no sign-in needed for this one):

```sh
curl -s http://127.0.0.1:8765/api/version
```

In each snippet below, change the URL to your server's.

### Claude Desktop

Claude Desktop starts its MCP servers as commands, so it reaches an HTTP server through the `mcp-remote` bridge
(it needs Node.js). Edit `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`;
Windows: `%APPDATA%\Claude\claude_desktop_config.json`), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "dockitchen": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8765/mcp"]
    }
  }
}
```

If it fails to start, read the log, `~/Library/Logs/Claude/mcp-server-dockitchen.log` on macOS.

### Claude Code without the plugin

```
claude mcp add --transport http dockitchen http://127.0.0.1:8765/mcp
```

Add `--scope project` to write the entry to `.mcp.json` in the project, for everyone who uses it. With a personal
access token instead of OAuth, add `--header "Authorization: Bearer <token>"`.

### Codex CLI

In `~/.codex/config.toml` (a project's `.codex/config.toml` loads only for a trusted project):

```toml
[mcp_servers.dockitchen]
url = "http://127.0.0.1:8765/mcp"
```

### Cursor

In `.cursor/mcp.json` in the project (or `~/.cursor/mcp.json` for every project). Check Cursor's MCP documentation if
this has moved.

```json
{
  "mcpServers": {
    "dockitchen": {
      "url": "http://127.0.0.1:8765/mcp"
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
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

### Gemini CLI

In `~/.gemini/settings.json` (or `.gemini/settings.json` in the project; Gemini CLI calls a streamable HTTP server's
address `httpUrl`):

```json
{
  "mcpServers": {
    "dockitchen": {
      "httpUrl": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

### Two instances

Each instance is its own server with its own port, tools and sign-in (see
[Run two instances](use-the-app.md#run-two-instances)). The plugin reaches one of them, the one `DOCKITCHEN_URL` names.
Add the second by hand under its own name, so its tools are told apart from the first's:

```
claude mcp add --transport http dockitchen-mine http://127.0.0.1:8766/mcp
```

In the other clients, add a second entry the same way, with its own name and URL.

## Long steps run as jobs

A draft or a review takes a while. The tools `draft`, `run_step`, `review`, `apply_points` and `make_image` start
a background job and answer at once with its id. The agent then:

1. calls `job_status` with the id until `status` is `done`, `failed`, `cancelled` or `lost` (not `queued` or
   `running`);
2. calls `job_result` for the step that was made (`step`, `path`).

`branch`, `loop` and `replay` answer their plan first (`yes: false`); they start a job only with `yes: true`, so an
agent asks the person before it spends model calls. One job runs on a document at a time; the server queues the rest
and runs them within its limits. Jobs live in `.dockitchen/jobs/` in the server's workspace, which ignores itself,
and they need it on a local disk: a network or synced folder can break a job's lock. The same commands are in the CLI
as `dockitchen job list|status|result|cancel`.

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
- Every call needs a signed-in account, and every write on an existing document names the document's version, so
  two people's writes never silently overwrite each other ([Document versions](../reference/mcp-tools.md#document-versions)).
- Several agents on one workspace should [claim and comment](comment-and-claim.md) so they do not edit the same
  document at once. A claim warns; it does not refuse.
