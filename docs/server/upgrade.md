# Upgrade a server

An upgrade can change the job worker's code and the database schema, so it starts with an empty queue and a backup.
The whole run takes a few minutes plus however long the running jobs need to finish. Do it for one instance at a
time. The examples use the instance `team`; see [Install](install.md) for the layout.

Read the release's CHANGELOG first. It says when a release needs a configuration change or a newer workspace
`requires:`.

In the commands below, `dockitchen` runs as the service account. If that account's `~/.local/bin` is not on
`sudo`'s `PATH`, write the whole path, `/opt/dockitchen/home/.local/bin/dockitchen`.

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
sudo -u dockitchen -H uv tool install --force git+https://github.com/DataKitchen/dockitchen@v0.7.0
sudo -u dockitchen -H /opt/dockitchen/home/.local/bin/dockitchen --version
```

With a virtualenv per instance, install into that one
(`uv pip install --python /opt/dockitchen/venvs/team <package>`); from a wheel file, name the file. Keep the extras you
had (`"dockitchen[anthropic] @ ..."`).

Keep the plugins too. `uv tool install --force` installs only what it names, so a server with installed plugins
needs a `--with` for each one, as when you added it:
`uv tool install --force "dockitchen @ git+https://github.com/DataKitchen/dockitchen@v0.7.0" --with <plugin>`.
A virtualenv keeps its plugins when you upgrade DocKitchen in it. After the install, `dockitchen plugins --config
/opt/dockitchen/team/config.yaml` should list each one as allowed. See
[Install a plugin](../how-to/install-a-plugin.md#on-a-server).

## 4. Restart

```sh
sudo systemctl restart dockitchen-team.service
sudo journalctl -u dockitchen-team.service -n 20
```

The start runs the database upgrades the release brings (0.5.0: 0010, the drain mark, and 0011, the Welcome setting
on each account), clears the drain mark left from step 1 (and logs that it did), and ends with
`ready team 8080`. The queued jobs then start. A job that was still running when the server stopped is not lost: it
runs in its own process, and the new server picks it up. After an upgrade to 0.5.0, everyone with an account sees the
Welcome screen once.

## 5. Check it

- `curl -s https://dockitchen.example.com/api/version` names the new version and `"draining": false`.
- Sign in to the web app and open a document.
- From Claude Code, call any DocKitchen tool, for example ask "list my DocKitchen documents" (the `list_documents`
  tool). If Claude Code was open during the restart, it reconnects on the next call.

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

Anything done on the new release after the backup (new accounts, jobs, tokens) is lost by a restore. The documents are
in git and are not touched.
