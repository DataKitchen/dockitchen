# Install a plugin

A plugin adds something DocKitchen does not have built in. There are two kinds, and you add them in different ways.

- **A Python plugin** is a pip package. It adds a destination, a step, an image maker, a notifier or a model backend.
  You install it into the same Python environment as DocKitchen. [Ghost](publish-to-ghost.md) is the first one,
  the `dockitchen-ghost` package.
- **A pack** is reviewers, voices and templates, written in Markdown and YAML. Nothing in it runs. You add it with
  `dockitchen pack add`. See [Packs](#packs) below.

WordPress is built in, so there is nothing to install for it. See [Publish to WordPress](publish-to-wordpress.md).

## Install a Python plugin

DocKitchen finds a plugin only in its own Python environment. Use the command for the way you installed DocKitchen.

The examples install `dockitchen-ghost`. It is not on PyPI yet, so you install it from the DocKitchen repo:

```text
git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost
```

Once it is on PyPI, its name will be `dockitchen-ghost`, and you can write that instead. For another plugin, use the
name its README gives.

### With the install line, or `uv tool install`

The install line (`install.sh` on a Mac or Linux, `install.ps1` on Windows) installs DocKitchen with
`uv tool install "dockitchen[anthropic,litellm]"`. uv has no command to add one package to a tool. Instead, you install
DocKitchen again with the plugin added by `--with`:

```sh
uv tool install --python 3.12 "dockitchen[anthropic,litellm]" \
  --with "git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost"
```

The same line works in PowerShell on Windows, on one line without the `\`.

- Keep `[anthropic,litellm]`. uv installs exactly what the command names, so leaving the extras out removes them.
- This keeps the DocKitchen version you have. Add `--upgrade` to move to the newest one at the same time.
- uv replaces the plugin list each time. To have two plugins, name both, with one `--with` each.
- If you installed DocKitchen yourself with other extras, or from a git URL, name it the same way here.

### With pipx

```sh
pipx inject dockitchen "git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost"
```

### With pip, in a virtualenv

Activate the virtualenv DocKitchen is in, then:

```sh
pip install "git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost"
```

## Check that it is there

```sh
dockitchen plugins
```

The list shows each plugin, where it came from and why it may run. An installed plugin shows its package:

```text
destination ghost entry-point:dockitchen-ghost  (allowed: installed; no server allowlist here, so every installed plugin runs)
```

A line that starts with `?` means the package is installed but did not load, and says why. For example,
`dockitchen-ghost` needs DocKitchen 0.7 or later.

## Remove a plugin

- **uv:** run the install command again, without that plugin's `--with`. Keep the extras and the other plugins.
- **pipx:** `pipx uninject --leave-deps dockitchen dockitchen-ghost`. Keep `--leave-deps`: without it, pipx also
  removes the packages the plugin needs, and that includes DocKitchen itself.
- **pip:** `pip uninstall dockitchen-ghost`.

These take the package name (`dockitchen-ghost`), not the plugin's name (`ghost`).

## Upgrade DocKitchen and keep its plugins

- **uv:** once you have added a plugin with the command above, `uv tool upgrade dockitchen` upgrades DocKitchen and
  keeps its plugins. You can also run the install command again with `--upgrade`, and every `--with` you use.
  Running the install line again, or `uv tool install --force dockitchen`, installs DocKitchen without your plugins.
  If you do that, run the plugin command again after it.
- **pipx:** `pipx upgrade dockitchen` keeps injected plugins. Add `--include-injected` to upgrade them too.
- **pip:** `pip install --upgrade dockitchen` in the same virtualenv. Plugins stay installed.

Run `dockitchen plugins` after an upgrade to check that each plugin still loads.

## On a server

A team server runs an installed plugin only when its config allows it. Installing the package is not enough.

1. Install the plugin into the server's environment, as the service account, the same way as above. For the usual
   `uv tool install` server, name DocKitchen as you installed it and add `--with`:

   ```sh
   sudo -u dockitchen -H uv tool install --force \
     "dockitchen @ git+https://github.com/DataKitchen/dockitchen@v<version>" \
     --with "git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost"
   ```

   With a virtualenv per instance, use `uv pip install --python <venv> <plugin>`.

2. Name it in the server config, under `plugins: allow:`. Write the plugin's name (`ghost`), not the package name:

   ```yaml
   plugins:
     allow: [ghost]
   ```

3. Check what the server would run, as the service account:

   ```sh
   dockitchen plugins --config <path to config.yaml>
   ```

4. Restart the server. Drain it first if jobs are running (see [Upgrade a server](../server/upgrade.md)).

   - Linux (systemd): `sudo systemctl restart dockitchen-<instance>.service`
   - macOS (launchd), as the service account: `launchctl kickstart -k gui/$(id -u)/io.dockitchen.dockitchen-<instance>`

**0.7 blocks any installed plugin the list leaves out.** A team server with no `plugins:` key runs no installed
plugin at all. A blocked plugin is never imported. To see which ones are blocked:

- `dockitchen plugins --config <path to config.yaml>` lists them under `blocked:`, each with the reason.
- The server logs `plugin <name> blocked: <reason>` when it starts.
- The Admin page's **Audit log** has a `plugin_blocked` row for each one, at each start.

When you upgrade the server, keep the `--with` for each plugin in the install command. A plain
`uv tool install --force` drops them. [Install a server](../server/install.md#which-plugins-the-server-runs) has the
details of the list, including version ranges.

On your own computer (`dockitchen start`), every installed plugin runs. There is no list to edit.

## Packs

A pack needs no install command. Add it by its name in an index, or by its git URL:

```sh
dockitchen pack add <name>
```

DocKitchen shows what the pack holds and adds it after you say yes. In the web app it is **Settings**, then
**Packs**.

On a team server, only an admin adds packs, and only from a trusted index: the public index, or one the workspace
lists under `indexes:`. A pack from a plain git URL needs the admin to list it under `packs: allow_urls:` in the server
config. See [Add and update packs](add-and-update-packs.md).
