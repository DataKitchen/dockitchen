# Use it from Claude Code

Claude Code reaches your team's DocKitchen server through its MCP: you ask in chat ("new blog post about our pricing
change", "have the reviewers look at it", "apply engineer 2"), and Claude calls the server's tools. Each call is a step
with your name on it, on the same documents the [web app](use-the-app.md) shows, so a document you start from chat, a
teammate can review in the browser.

You need the server's address, for example `https://dockitchen.example.com`, and an account on it (see
[Sign in](use-the-app.md#sign-in)). You do not install DocKitchen itself.

## From Claude Code (MCP): add the server

Two ways. The plugin also gives Claude the DocKitchen skill: what to call for each request, and the rules it keeps
(it asks before spending model calls, and never picks review points for you).

**With the plugin.** In Claude Code, add the marketplace (this repository) and install the plugin:

```
/plugin marketplace add DataKitchen/dockitchen
/plugin install dockitchen@dockitchen
```

The install asks for one thing, the **DocKitchen server address**: the address you open the web app at, such as
`https://dockitchen.example.com`, with no `/mcp` and no slash at the end. Restart Claude Code (or run
`/reload-plugins`). The first time Claude calls a DocKitchen tool, your browser opens to [sign in](#sign-in).

The plugin is a thin wrapper: the skill, the `/dockitchen:new`, `/dockitchen:review` and `/dockitchen:open` prompts, and
one MCP entry,

```
"dockitchen": {"type": "http", "url": "${user_config.server_url}/mcp"}
```

that reaches the server at the address you gave. It runs nothing on your computer and holds no key: you sign in to
the server. To change the address later, run `/plugin configure dockitchen@dockitchen` and restart. From your shell,
`claude plugin install` does not ask, so give the address with it:

```
claude plugin marketplace add DataKitchen/dockitchen
claude plugin install dockitchen@dockitchen --config server_url=https://dockitchen.example.com
```

To update the plugin later: `claude plugin marketplace update dockitchen`, then
`claude plugin update dockitchen@dockitchen`, and restart.

**Without the plugin:**

```
claude mcp add --transport http dockitchen https://dockitchen.example.com/mcp
```

For a single-user server on your own computer (see [Running without a server](run-without-a-server.md)) the address
is `http://127.0.0.1:8765`: `claude mcp add --transport http dockitchen http://127.0.0.1:8765/mcp`.

Add `--scope project` to write the entry to `.mcp.json` in a project, for everyone who uses it. The server sends its
skill to Claude when it connects, so the rules hold this way too.

Use one way, not both: if you added the server by hand before installing the plugin, remove that entry
(`claude mcp remove dockitchen`) so its tools are not listed twice.

## Sign in

The first time Claude calls a DocKitchen tool, Claude Code opens your browser on the server's sign-in page. Sign in as
you do in the web app (Google, or your password and code), and allow Claude Code on the page that follows. Claude Code
keeps the token and renews it. In Claude Code, `/mcp` shows whether DocKitchen is connected and signs you in again
when it asks.

What you can do is what your account can do: an admin also gets four admin tools. When an admin disables your account
or revokes your tokens, the tools stop at once.

## After the server is upgraded

An upgrade restarts the server, which ends every MCP session. Claude Code starts a new one on its next call, but a
session that was open keeps the tool list and skill text it loaded before, so a tool the new release added is not
there. Every result names the server's tool set (`tool_set`, which the server's instructions name too) and `workspace`
lists the tools the server offers you; when they do not match what Claude has, Claude tells you to reconnect. In
Claude Code, run `/mcp`, pick the DocKitchen server and choose **Reconnect**, or restart Claude Code. In other clients,
restart the client or its connection to the server. With the plugin, also update it
(`claude plugin marketplace update dockitchen`, then `claude plugin update dockitchen@dockitchen`) and restart, so its
copy of the skill matches the server's version.

## What Claude can do

The server has 43 tools, listed with every argument in the [MCP tools reference](../reference/mcp-tools.md). In short:

| You ask | Claude calls |
| --- | --- |
| what is there, what state a document is in | `list_documents`, `status`, `list_templates`, `show_template`, `workspace` |
| start a document | `new_document`, then `draft` once you say go |
| run a step, review, apply review points | `run_step`, `review`, `review_points`, `apply_points` |
| change a paragraph (or several in one step) yourself, or have comments made into changes | `edit`, `edit_many`, `rebuild` |
| what changed, paragraph by paragraph and why; take a change back | `diff` (`paragraphs: true`), `revert` |
| try versions, loop until a target, rerun from a step, pick a version | `branch`, `loop`, `replay`, `pick_version` |
| pictures | `image_upload`, `add_image`, `make_image`, `remove_image` |
| publish, take a post off the site again | `request_publish`, `unpublish` |
| ask for a pack to be added, updated or removed (a person approves it in the app) | `request_pack` |
| ask a person to review a post before it goes live; what waits for you; cancel or move your request (a person accepts in the app) | `request_review`, `reviews_waiting`, `review_cancel`, `review_move` |
| comments and claims | `comment_add`, `comment_list`, `comment_reply`, `comment_resolve`, `comment_reopen`, `claim`, `unclaim`, `claims` |
| follow a job | `job_status`, `job_result`, `job_cancel` |
| see the document | `open_document` |

Claude may publish live (`request_publish`) and take a live post down (`unpublish`); the skill tells it to say so
before it does. Each one is recorded as the agent's, for you: in the document's `published.json`, in the Publish box's
history ("by <you> via agent") and in the server's audit log. To keep Claude to drafts, set `publish: agents_live:
false` in the server config or the workspace file: `request_publish` then makes a draft (a website page is written
with `draft: true`, so the site leaves it out) that you publish live from the **Publish…** box, and a request for a live
publish, for a destination that cannot hold a draft, or to change a live post is refused and written to the audit log,
as is `unpublish` of a live post. See [Agents can publish live](../server/publishing.md#agents-can-publish-live).

Claude never adds, updates or removes a pack: `request_pack` only asks. The request waits on the web app's
**Packs** page (Settings, Packs), where you read its preview and approve it with one click; packs.lock records Claude
as the one who asked and you as the one who approved. See [Add and update packs](add-and-update-packs.md).

Some things are done in the web app: the **New document** page's suggestions and helpers, editing voices, reviewers
and image styles (**Settings**), changing a document's title and notes, **Redraft from these notes**, and moving it to
another template (**Switch**, or **Attach a template**) on the document's **Notes** view, deleting a document, and
approving code a workspace runs. Template files are edited in neither: they are changed in the workspace's content
repo, in git, and checked with `dockitchen test`. Two web-app buttons add to templates: **Make this a rule** on a
comment adds a must/never line to the document's template, and **Save as template…** makes a new one.

## Long steps run as jobs

A draft or a review takes a while. The tools `draft`, `run_step`, `review`, `apply_points`, `edit`, `rebuild`,
`make_image`, `request_publish` and `unpublish` start a background job on the server and answer at once with its id. Claude then:

1. calls `job_status` with the id until `status` is `done`, `failed`, `cancelled` or `lost` (not `queued` or
   `running`);
2. calls `job_result` for the step that was made (`step`, `path`).

`branch`, `loop` and `replay` answer their plan first (`yes: false`); they start a job only with `yes: true`, so Claude
asks you before it spends model calls. One job runs on a document at a time; the server queues the rest and runs them
within its limits. A queued job's status says why it waits (the server is busy, your daily budget is reached, or the
server is being upgraded). The jobs are the same ones the web app's **Jobs** panel lists, and you can cancel one in
either place.

## See the whole document

Ask Claude to show you a document. It calls `open_document` and gives you a link to the document's **Read** view in
the web app: the whole text with its images, as of now (or as of a step). Open it in a browser where you are signed in.
Results about a document carry a `url` too.

## Images

`add_image` puts in an image you have (PNG, JPEG, WebP or GIF, up to 10 MB), with its `alt` text, at the `target` (a
paragraph such as `p3`, or an image or placeholder such as `img:hero`), at once. For a picture on your machine,
Claude first calls `image_upload`: it answers a link that lasts 10 minutes and sends one file, and the curl command
that sends it. Claude runs that command, so the picture goes straight to the server, never through the model, then
calls `add_image` with `upload`. The link works only for you and that document. A picture on the web goes in by its
https `url`. Base64 `data` is for very small images only (a request to the MCP is at most 1 MB). A chat-only client,
which cannot run a command, uses a URL or **Image** in the web app. `make_image` has the document's image maker draw one from a
`description`: a job, like a draft, of up to the maker's `max_calls` model calls, so Claude asks first. `remove_image`
takes an image or a placeholder out (no model call; its file stays under `images/`).

## Two instances

Each instance is its own server with its own address, tools and sign-in. The plugin reaches one of them, the one
whose address you gave it. Add the second by hand under its own name, so its tools are told apart from the first's:

```
claude mcp add --transport http dockitchen-mine https://lab.dockitchen.example.com/mcp
```

## A personal access token

For a client that cannot open a browser (a script, CI), make a token on the web app's **Tokens** page
(`/settings/tokens`) and send it as the header `Authorization: Bearer <token>`. In Claude Code:
`claude mcp add --transport http dockitchen https://dockitchen.example.com/mcp --header "Authorization: Bearer <token>"`.
A token lasts 30 days unless you choose otherwise (at most 90), and works only on the server that made it.

## Other MCP clients

Any client that speaks MCP over streamable HTTP works the same way: the address is `<server>/mcp`, and the client
signs in with OAuth the first time (Codex CLI, Cursor, VS Code and Gemini CLI do this for a URL with no token). Check
that the server answers (no sign-in needed for this one):

```sh
curl -s https://dockitchen.example.com/api/version
```

**Claude Desktop** starts its MCP servers as commands, so it reaches an HTTP server through the `mcp-remote` bridge
(it needs Node.js). Edit `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`;
Windows: `%APPDATA%\Claude\claude_desktop_config.json`), then restart Claude Desktop. If it fails to start, read the
log, `~/Library/Logs/Claude/mcp-server-dockitchen.log` on macOS.

```json
{
  "mcpServers": {
    "dockitchen": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://dockitchen.example.com/mcp"]
    }
  }
}
```

**Codex CLI**, in `~/.codex/config.toml` (a project's `.codex/config.toml` loads only for a trusted project):

```toml
[mcp_servers.dockitchen]
url = "https://dockitchen.example.com/mcp"
```

**Cursor**, in `.cursor/mcp.json` in the project (or `~/.cursor/mcp.json` for every project):

```json
{
  "mcpServers": {
    "dockitchen": {
      "url": "https://dockitchen.example.com/mcp"
    }
  }
}
```

**VS Code**, in `.vscode/mcp.json` in the workspace (VS Code names the list `servers`, not `mcpServers`):

```json
{
  "servers": {
    "dockitchen": {
      "type": "http",
      "url": "https://dockitchen.example.com/mcp"
    }
  }
}
```

**Gemini CLI**, in `~/.gemini/settings.json` (or `.gemini/settings.json` in the project; Gemini CLI calls a streamable
HTTP server's address `httpUrl`):

```json
{
  "mcpServers": {
    "dockitchen": {
      "httpUrl": "https://dockitchen.example.com/mcp"
    }
  }
}
```

## Safety

- Arguments are data. A name cannot start with `-`, and free text goes through a file, so a document called `--yes`
  or an instruction with `$(...)` in it does nothing special.
- The server never prints a model key or a notification URL.
- Every call needs a signed-in account, and every write on an existing document names the document's version, so
  two people's writes never silently overwrite each other ([Document versions](../reference/mcp-tools.md#document-versions)).
- Several people and agents on one document should [claim and comment](comment-and-claim.md) so they do not edit it
  at once. A claim warns; it does not refuse.

To drive DocKitchen with the `dockitchen` command and `--json` instead, without a server, see
[Running without a server](run-without-a-server.md).
