# Commands

`dockitchen [--workspace <name|path>] <command> ...`. `--workspace` works with every command and may stand anywhere
on the line; see [the user config](user-config.md) for how a workspace is chosen.

## Workspaces

### `dockitchen workspace`

Show the workspace this command sees and every path it resolves. `--json` prints it as JSON, with the package
`version` and a `requires` check.

### `dockitchen workspace list`

List the named workspaces; `*` marks the current one. `--json` prints `{config, current, workspaces: [{name,
current, path, remote, branch, exists}]}`.

### `dockitchen workspace add`

`dockitchen workspace add <name> [<path>]` names a workspace and records its git origin and branch. Without
`<path>`, it names the workspace around the current folder. The folder must hold `dockitchen.workspace.yaml`. The
first workspace added becomes current.

### `dockitchen workspace use`

`dockitchen workspace use <name>` makes a workspace current: the one used outside every workspace.

### `dockitchen workspace remove`

`dockitchen workspace remove <name>` forgets a name. It never deletes files.
