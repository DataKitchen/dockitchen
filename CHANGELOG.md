# Changelog

The release commit (`release: <version>`) carries each release's notes; this file collects them until then.

## Unreleased

- `dockitchen serve --single-user` is the only way to run DocKitchen as a server. `dockitchen app` and the stdio
  `dockitchen mcp` are retired: each says so and exits 2. The Claude Code plugin reaches the MCP of a running server
  over HTTP, at `$DOCKITCHEN_URL` (default `http://127.0.0.1:8765`).
- MCP clients can no longer make claims refuse a document: the stdio server's `--respect-claims` /
  `DOCKITCHEN_RESPECT_CLAIMS=1` went with it, and on the server a claim only warns. To have claims refuse, run the
  commands themselves with `dockitchen --respect-claims <command>` (or `DOCKITCHEN_RESPECT_CLAIMS=1`); through MCP,
  have the agent call `claims` before it changes a document.
- A single-user server listens on 127.0.0.1, ::1 or localhost only: `--single-user` with any other host (in the config
  or `--bind`) exits 2. For network access run the server in team mode.
- On a server, the trust store no longer follows `DOCKITCHEN_USER_CONFIG`: it is `trust.yaml` in
  `$XDG_CONFIG_HOME/dockitchen` (else `~/.config/dockitchen`). A server that ran with a custom user config asks again
  for code approvals (fail-safe: nothing unapproved runs).
