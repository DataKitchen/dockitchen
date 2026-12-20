# Upgrade a server

An upgrade can change the job worker's code and the database schema, so it starts with an empty queue and a backup.
The whole run takes a few minutes plus however long the running jobs need to finish. Do it for one instance at a
time. The examples use the instance `team`; see [Install](install.md) for the layout.

Read the release's CHANGELOG first. It says when a release needs a configuration change or a newer workspace
`requires:`.

In the commands below, `dockitchen` runs as the service account. If that account's `~/.local/bin` is not on
`sudo`'s `PATH`, write the whole path, `/opt/dockitchen/home/.local/bin/dockitchen`.

## 1. Drain

```sh
sudo -u dockitchen -H dockitchen serve drain --config /opt/dockitchen/team/config.yaml
```

`serve drain` tells the running server to start no new job. People can still start jobs: they wait in the queue, and
the Jobs page and the MCP `job_status` tell them the server is being upgraded. The command waits until no job is
running, printing each running job (id, tool, document, who asked, minutes) every 30 seconds, and ends with
`drained team: 0 running, <n> queued`.

- `--wait SECONDS` (default 1800) is how long it waits. If jobs are still running then, it exits 1 and lists them;
  the server stays drained. Wait longer, or cancel those jobs on the Jobs page.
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
sudo -u dockitchen -H uv tool install --force git+https://github.com/DataKitchen/dockitchen@v0.5.0
sudo -u dockitchen -H /opt/dockitchen/home/.local/bin/dockitchen --version
```

With a virtualenv per instance, install into that one
(`uv pip install --python /opt/dockitchen/venvs/team <package>`); from a wheel file, name the file. Keep the extras you
had (`"dockitchen[anthropic] @ ..."`).

## 4. Restart

```sh
sudo systemctl restart dockitchen-team.service
sudo journalctl -u dockitchen-team.service -n 20
```

The start runs the database upgrades, clears the drain mark left from step 1 (and logs that it did), and ends with
`ready team 8080`. The queued jobs then start. A job that was still running when the server stopped is not lost: it
runs in its own process, and the new server picks it up.

## 5. Check it

- `curl -s https://dockitchen.example.com/api/version` names the new version and `"draining": false`.
- Sign in to the web app and open a document.
- From Claude Code, call any DocKitchen tool, for example ask "list my DocKitchen documents" (the `list_documents`
  tool). If Claude Code was open during the restart, it reconnects on the next call.

## Roll back

If the new release does not work:

1. Stop the server: `sudo systemctl stop dockitchen-team.service`.
2. Reinstall the release you had:
   `sudo -u dockitchen -H uv tool install --force git+https://github.com/DataKitchen/dockitchen@v0.4.0`.
3. If the new release upgraded the database schema, the old release may not read it: restore the backup from step 2
   with `dockitchen serve restore <archive> --config /opt/dockitchen/team/config.yaml`, check what it says, then run it
   again with `--yes`. A restore of a schema newer than the installed release knows is refused, so you cannot
   restore the wrong way round by accident.
4. Start the server and check it as in step 5.

Anything done on the new release after the backup (new accounts, jobs, tokens) is lost by a restore. The documents are
in git and are not touched.
