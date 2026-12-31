# Upgrade a server

An upgrade can change the job worker's code and the database schema, so it starts with an empty queue and a backup.
The whole run takes a few minutes plus however long the running jobs need to finish. Do it for one instance at a
time. The examples use the instance `team`; see [Install](install.md) for the layout.

Read the release's CHANGELOG first. It says when a release needs a configuration change or a newer workspace
`requires:`.

In the commands below, `dockitchen` runs as the service account. If that account's `~/.local/bin` is not on
`sudo`'s `PATH`, write the whole path, `/opt/dockitchen/home/.local/bin/dockitchen`.

## Upgrading from 0.6.x to 0.7

The steps are the usual ones below. 0.7 changes a few things a running server relies on, so check these before step 1.

**Installed plugins need `plugins: allow:`.** A team server now runs an installed plugin (a pip package such as
`dockitchen-ghost`) only when its config names it. With no `plugins:` key it runs none, and a destination or notifier
from a plugin stops working. List every plugin you use before you upgrade:

```yaml
plugins:
  allow:
    - ghost
```

The list takes plugin names, not package names. See [Which plugins the server runs](install.md#which-plugins-the-server-runs).
Workspace plugins (a `plugin.yaml` in the workspace or org pack) are not affected: they follow `code_approval` as before.

**No proxy for destinations.** A server no longer sends publishes through `HTTPS_PROXY` or `HTTP_PROXY`. It connects
straight to the address it checked. If your server reaches the internet only through a proxy, publishing from it stops.
Each publish then fails at once, or after the destination's timeout (30 seconds) when your firewall drops direct
traffic. Since 0.7.1 its error says that the proxy variable is set and not used. Let the server reach your destinations
directly, or publish from your own computer: `dockitchen publish` there still uses the proxy.

**Private hosts need `publish.allow_private_hosts`.** On a server, a destination now reaches only public addresses. A
webhook (or a plugin destination) that posts to a host on your network (a LAN address, `10.x`, an internal name) is refused
until you list that host, its address or its network:

```yaml
publish:
  allow_private_hosts: [hooks.internal.example.com, 10.20.0.0/16]
```

To tie a destination's secret to one host, add `publish.secrets` too. See
[Where a destination may send](publishing.md#where-a-destination-may-send).

**`wordpress` is a built-in name.** A workspace or pack `publishers: {wordpress: ...}` entry, or a plugin called
`wordpress`, is now refused, with a warning, and the built-in WordPress destination is used. The same goes for any name
a built-in holds (`file`, `command`, `webhook`, `website`, `local-site`). Rename yours: the map key, its function and
the destination file's `how:`. `dockitchen plugins` lists a clash under `refused:`.

**Packs by URL.** A team server adds a pack only from the public index, the workspace's `indexes:`, or a repo listed
in `packs: allow_urls:`. `packs: public_index:` in the config replaces `DOCKITCHEN_PUBLIC_INDEX` on a server. See
[Add and update packs](../how-to/add-and-update-packs.md).

**Step plugins.** `dockitchen plugin check` now fails a step that crashes. A step that refuses on purpose should
`raise step_api.Refused("...")`; a plain `ValueError` counts as a crash. See [the plugin API](../reference/plugin-api.md).

After step 3 (the install) and before step 4 (the restart), check the config with the new release, as the
service account:

```sh
dockitchen plugins --config /opt/dockitchen/team/config.yaml
dockitchen --workspace /opt/dockitchen/team/workspace doctor
```

`dockitchen plugins --config` lists each plugin you use as allowed, and exits 2 when the config is bad: a bad
`plugins:` list, or a `notify:` rule whose notifier plugin the list leaves out. Either also stops the server at start.
`doctor` names a workspace `notify:` rule whose notifier is unknown or blocked. If
something is wrong, fix the config before you restart; the old server is still running.

At the restart the database gets upgrade 0013 (each account's Slack member ID, for review requests), and the log
has a `plugin <name> blocked: <reason>` line, and the audit log a `plugin_blocked` row, for each installed plugin the
list leaves out.

What else is new for a server in 0.7:

- [Human review before publishing](../how-to/ask-for-a-human-review.md). Nothing changes until someone asks for a
  review or a destination file sets `requires_acceptance: true`. For Slack messages that tag the reviewer, people set
  their Slack member ID in **Settings** (an admin can set it on the Admin page).
- Every line of the server's log starts with a time, and `kill -USR1 <serve pid>` writes every thread's stack to the
  log without stopping the server. See [Logs and a stuck server](README.md#logs-and-a-stuck-server).
- A person at a terminal is asked again before `dockitchen publish` or `dockitchen unpublish` goes live
  (`--yes` answers for a script). Agents and the server's jobs publish as 0.6.5 allows.

Coming from 0.6.1 or earlier, reinstall the service unit (`dockitchen serve service install`) to get 0.6.2's
`KillMode=mixed`. The start runs upgrade 0012 (each person's favorite voice) as well.

## Upgrading to 0.7.1

Reinstall the service unit after the install (step 3) and before the restart (step 4), with the same command you
installed it with, then reload systemd:

```sh
sudo env PYTHONDONTWRITEBYTECODE=1 /opt/dockitchen/home/.local/bin/dockitchen serve service install \
    --config /opt/dockitchen/team/config.yaml --system --user dockitchen
sudo systemctl daemon-reload
```

0.7.1's unit has `TimeoutStopSec=150`. Under systemd a 0.7.1 server's stop waits up to 60 seconds for its running jobs,
then stops those still running cleanly, and the old unit's 90 seconds may not cover it. With the old unit, systemd can
SIGKILL the server and its jobs in the middle of that. Nothing changes on macOS: under launchd a running job goes on in
its own process through a restart, as before.

## Upgrading to 0.7.2

A server that publishes to a website clone (`publish.site_repo`) now checks at start that the clone belongs to the
account the server runs as, and refuses to start otherwise, naming the owner and the `chown -R <account>: <clone>`
that fixes it. Before, it started and the first website publish failed. Run `dockitchen serve check --config ...` as
the server's account before the restart (step 4) to see it first.

Under systemd, reinstall the service unit as for 0.7.1 (the same `serve service install` command, then
`sudo systemctl daemon-reload`): 0.7.2's unit lists the clone in `ReadWritePaths`, so a website publish can commit into
it, and `service install` run as root no longer calls a clone owned by the service account "not a git clone". A
server that ran 0.7.1 with a drop-in instead of the reinstalled unit can drop it after this reinstall.

## From 0.4.0

0.4.0 has no `serve drain`, `serve backup` or `serve restore`. They come with 0.5.0. For the upgrade from 0.4.0 to
0.5.0, do these steps instead of steps 1 to 4 below:

1. On the Jobs page, wait until no job is running. A job still running when the server stops is not lost: it runs in
   its own process, and the new server picks it up.
2. Stop the server: `sudo systemctl stop dockitchen-team.service`. Stop it before you install: installing over a
   running 0.4.0 server makes its job workers run 0.5.0 code against the old database.
3. Install 0.5.0 as in step 3.
4. Back up with 0.5.0 while the server is stopped:
   `sudo -u dockitchen -H /opt/dockitchen/home/.local/bin/dockitchen serve backup --config /opt/dockitchen/team/config.yaml --s3 s3://example-bucket/team/`.
   It starts the embedded PostgreSQL for the dump, stops it after, and does not change the database.
5. Start the server: `sudo systemctl start dockitchen-team.service`. The start runs database upgrades 0010 (the drain
   mark) and 0011 (the Welcome setting on each account), then ends with `ready team 8080`.
6. Check it as in step 5. Everyone who already has an account sees the Welcome screen once.

To go back to 0.4.0, see [Roll back](#roll-back). From 0.5.0 on, use the steps below.

## 1. Drain

```sh
sudo -u dockitchen -H dockitchen serve drain --config /opt/dockitchen/team/config.yaml
```

`serve drain` tells the running server to start no new job. People can still start jobs: they wait in the queue, and
the Jobs page and the MCP `job_status` tell them the server is being upgraded. The command waits until no job is
running, printing each running job (id, tool, document, who asked, minutes) every 30 seconds, and ends with
`drained team: 0 running, <n> queued`.

- `--wait SECONDS` (default 1800) is how long it waits. If jobs are still running then, it exits 1 and lists them;
  the server stays drained. Wait longer, or cancel those jobs on the Jobs page. A review with a `web: true` reviewer
  can run longer than 30 minutes on its own (its one call may take 30): give such a server `--wait 3600`.
- `--off` lets the server start jobs again, if you decide not to upgrade now.
- A server that is not running is already drained: it says so and exits 0.

`GET /api/version` shows `"draining": true` while the mark is set.

## 2. Back up

```sh
sudo -u dockitchen -H dockitchen serve backup --config /opt/dockitchen/team/config.yaml --s3 s3://example-bucket/team/
```

Note the archive's name it prints: it is your way back. See [Back up and restore](backup.md).

## 3. Install the new release

Note the version you have now (`dockitchen --version`), then install the new one over it:

```sh
sudo -u dockitchen -H uv tool install --force git+https://github.com/DataKitchen/dockitchen@v0.8.0
sudo -u dockitchen -H /opt/dockitchen/home/.local/bin/dockitchen --version
```

If the install stops with `Permission denied`, an earlier `sudo ... serve service install` left root's files in the
account's install. Give them back, then run the install again:

```sh
sudo chown -R dockitchen: /opt/dockitchen/home/.local
```

With a virtualenv per instance, install into that one
(`uv pip install --python /opt/dockitchen/venvs/team <package>`); from a wheel file, name the file. Keep the extras you
had (`"dockitchen[anthropic] @ ..."`).

Keep the plugins too. `uv tool install --force` installs only what it names, so a server with installed plugins
needs a `--with` for each one, as when you added it:
`uv tool install --force "dockitchen @ git+https://github.com/DataKitchen/dockitchen@v0.8.0" --with <plugin>`.
A virtualenv keeps its plugins when you upgrade DocKitchen in it. After the install, `dockitchen plugins --config
/opt/dockitchen/team/config.yaml` should list each one as allowed. See
[Install a plugin](../how-to/install-a-plugin.md#on-a-server).

## 4. Restart

```sh
sudo systemctl restart dockitchen-team.service
sudo journalctl -u dockitchen-team.service -n 20
```

The start runs the database upgrades the release brings (0.5.0: 0010, the drain mark, and 0011, the Welcome setting
on each account; 0.6.2: 0012, each person's favorite voice; 0.7.0: 0013, each person's Slack member ID), clears the drain mark left from step 1 (and logs that it did), and ends with
`ready team 8080`. The queued jobs then start. After a drain no job is running. If one is (you skipped the drain, or
it ended with jobs still running), a systemd stop waits up to 60 seconds for it, then stops it. A job stopped that way
runs again from the start after the restart. One that had already committed a step is marked lost instead, with its
commit kept. Before 0.7.1, systemd killed a running job mid-write at the stop. On macOS (launchd) a running job goes
on in its own process and the new server picks it up. After an upgrade to 0.5.0, everyone with an account sees the
Welcome screen once.

## 5. Check it

- `curl -s https://dockitchen.example.com/api/version` names the new version and `"draining": false`.
- Sign in to the web app and open a document.
- From Claude Code, call any DocKitchen tool, for example ask "list my DocKitchen documents" (the `list_documents`
  tool). If Claude Code was open during the restart, it reconnects on the next call.

**Tell people to reconnect their AI tools.** A restart ends every MCP session. A Claude Code session that was open
starts a new one on its next call, but until then it shows the tools and skill text it loaded before the upgrade, so
a tool the release added (0.7.0's `edit_many`) is missing. From 0.7.1 every tool result carries `tool_set` and
`workspace` lists the server's tools, so the agent notices and asks the person to reconnect. After an upgrade that adds
or changes tools, tell people: in Claude Code, `/mcp`, pick the DocKitchen server, **Reconnect** (or restart Claude
Code); in other clients, restart the client. With the plugin, also run `claude plugin marketplace update dockitchen`
and `claude plugin update dockitchen@dockitchen`, then restart, to bring its copy of the skill up to date.

## Roll back

If the new release does not work:

1. Stop the server: `sudo systemctl stop dockitchen-team.service`.
2. Reinstall the release you had:
   `sudo -u dockitchen -H uv tool install --force git+https://github.com/DataKitchen/dockitchen@v<the version you noted>`.
3. If the new release upgraded the database schema, the old release may not read it. If the release you go back to
   is 0.5.0 or later, restore the backup from step 2 with
   `dockitchen serve restore <archive> --config /opt/dockitchen/team/config.yaml`, check what it says, then run it
   again with `--yes`. A restore of a schema newer than the installed release knows is refused, so you cannot
   restore the wrong way round by accident.
4. Start the server and check it as in step 5.

Rolling back from 0.5.0 to 0.4.0: skip step 3. 0.4.0 runs on the database 0.5.0 left, because 0.5.0's two upgrades
only add a table and a column, and 0.4.0 has no `serve restore`. Restore only to throw away what was done on 0.5.0,
and then do it with 0.5.0 still installed: after step 1, before step 2.

Rolling back from 0.7.0 to 0.6.x works the same way: 0.7.0's upgrade 0013 only adds a column, which 0.6.x does
not read. This is tested: 0.6.5 starts, signs in and adds accounts on a database 0.7 upgraded, and 0.7 runs on it
again after. Put back the `HTTPS_PROXY` and plugin settings you changed, if you need them on 0.6.x.

Anything done on the new release after the backup (new accounts, jobs, tokens) is lost by a restore. The documents are
in git and are not touched.
