# The user config: `~/.config/dockitchen/config.yaml`

The user config names your workspaces and says which one `dockitchen` uses when you are not inside one. It lives at
`$XDG_CONFIG_HOME/dockitchen/config.yaml`, else `~/.config/dockitchen/config.yaml`. It belongs to you, not to a
workspace, and it holds no secrets. API keys come from the environment (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
`GEMINI_API_KEY`, `OPENROUTER_API_KEY`), then from the OS keychain (service `dockitchen`, user name the variable's
name) when `dockitchen[keyring]` is installed; `dockitchen connect model <backend> --key` stores one there. A key
never goes in a workspace, a template or a document.

```yaml
current: docs-team
workspaces:
  docs-team: {path: /Users/me/docs-repo, remote: git@example.com:team/docs.git, branch: main}
orgs:
  acme: {path: /Users/me/acme-pack}
```

`dockitchen workspace add`, `use` and `remove` write it; you rarely edit it by hand. DocKitchen writes it atomically.
Removing a name never deletes the workspace's files.

## Which workspace a command uses

In this order, the first that applies wins:

1. `--workspace <name|path>` on the command line.
2. `$DOCKITCHEN_WORKSPACE`, as a name or a path.
3. The nearest folder at or above the current folder that holds `dockitchen.workspace.yaml`.
4. The `current` workspace in this file.
5. Otherwise the command stops with `no dockitchen.workspace.yaml in <folder> or any folder above it`.

A value with a `/` or a `~`, or a folder holding `dockitchen.workspace.yaml`, is a path. Anything else is a name. An
unknown name prints `unknown workspace '<x>'; known: <names> (dockitchen workspace list)` and exits 2.

## Keys

### `current`

The name used when steps 1 to 3 find nothing. `null` or missing: none.

### `workspaces`

A map from a name to `path` (the workspace folder, absolute), `remote` (its git origin URL) and `branch`. `remote` and
`branch` are informational. Names are letters, digits, `-`, `_` and `.`.

### `orgs`

A map from an org pack's name to `path`: a local clone used in place of the commit a workspace's `org:` pins, for
working on the pack itself. The clone is used as it is; `dockitchen org status` and `dockitchen doctor` warn `using
local pack at <path> (<sha>), workspace pins <rev>` when its commit is not the pin.
