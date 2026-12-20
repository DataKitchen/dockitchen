# Back up and restore

`dockitchen serve backup` saves one instance's database and its two signing keys in one archive.
`dockitchen serve restore` puts an archive back. Both run on the host, as the service account, and take the instance's
configuration (`--config FILE`) or its name (`--instance NAME`, which means the state folder `~/.dockitchen/<NAME>`).

The documents themselves are not in the archive: they are in the content repo, which git already keeps.

Run the commands below as the service account (`sudo -u dockitchen -H ...`) so the files they write belong to it.

## What is in an archive

`<instance>-<YYYY-MM-DDTHHMMSSZ>.tar.gz`, mode 0600, holds:

| File | What |
| --- | --- |
| `db.dump` | the whole database, from `pg_dump` in its custom format: accounts, sessions, tokens, jobs, the audit log |
| `session.key` | the key that signs web sessions |
| `token.key` | the key that signs OAuth tokens |
| `manifest.json` | the instance's name, the dockitchen version, the database schema revision, when it was made, and the sha256 of each other file |

The keys are in it so that people stay signed in and their tokens keep working after a restore. Treat the archive as a
secret: anyone with it can make sessions and tokens for that instance. The command never prints the keys.

## Make a backup

```text
$ dockitchen serve backup --config /opt/dockitchen/team/config.yaml
backup team 2026-12-20T020000Z 1843200 bytes /opt/dockitchen/team/state/backups/team-2026-12-20T020000Z.tar.gz
```

It works while the server runs. When the server is stopped, it starts the embedded PostgreSQL for the dump and stops it
after. `--to DIR` writes the archive somewhere else; `--json` prints the same fields as one JSON object (`instance`,
`stamp`, `bytes`, `location`). It uses the `pg_dump` that comes with the embedded PostgreSQL.

It refuses an instance on your own database (`database_url`): back that up with the database's own tools, and copy
the two key files from the state folder yourself.

## Copy it to S3

`--s3 s3://example-bucket/team/` copies the archive with `aws s3 cp --sse AES256`. The AWS CLI must be installed and
signed in for the service account (on EC2, an instance profile that can write to the bucket is enough; it does not
need to delete). The local copy is kept only when `--to` is given too.

```text
$ dockitchen serve backup --config /opt/dockitchen/team/config.yaml --s3 s3://example-bucket/team/
backup team 2026-12-20T020000Z 1843200 bytes s3://example-bucket/team/team-2026-12-20T020000Z.tar.gz
```

## Every night, kept 30 days

A systemd timer runs the backup; the bucket deletes old archives. The service:

```ini
# /etc/systemd/system/dockitchen-team-backup.service
[Unit]
Description=Back up DocKitchen (team)

[Service]
Type=oneshot
User=dockitchen
ExecStart=/opt/dockitchen/home/.local/bin/dockitchen serve backup --config /opt/dockitchen/team/config.yaml --s3 s3://example-bucket/team/
```

The timer:

```ini
# /etc/systemd/system/dockitchen-team-backup.timer
[Unit]
Description=Back up DocKitchen (team) every night

[Timer]
OnCalendar=*-*-* 02:00:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now dockitchen-team-backup.timer
systemctl list-timers dockitchen-team-backup.timer
```

A lifecycle rule on the bucket deletes archives after 30 days:

```json
{
  "Rules": [
    {"ID": "expire-dockitchen-backups", "Status": "Enabled",
     "Filter": {"Prefix": "team/"}, "Expiration": {"Days": 30}}
  ]
}
```

```sh
aws s3api put-bucket-lifecycle-configuration --bucket example-bucket --lifecycle-configuration file://lifecycle.json
```

Without S3, keep the archives in a folder and delete old ones yourself, for example with a daily
`find /opt/dockitchen/team/state/backups -name 'team-*.tar.gz' -mtime +30 -delete`.

A failed backup exits 2 with one line saying why. Check the timer's runs with
`journalctl -u dockitchen-team-backup.service`.

## Restore

Stop the server first: a restore refuses while it runs.

```sh
sudo systemctl stop dockitchen-team.service
```

Without `--yes`, a restore checks the archive and says what it would do, and changes nothing:

```text
$ dockitchen serve restore s3://example-bucket/team/team-2026-12-20T020000Z.tar.gz --config /opt/dockitchen/team/config.yaml
would restore instance 'team' in /opt/dockitchen/team/state from the backup of 2026-12-20T020000Z (dockitchen 0.5.0, schema revision 11): its pgdata, session.key and token.key would be moved aside to /opt/dockitchen/team/state/pre-restore-<now>/ and replaced. Nothing changed; run again with --yes to restore.
```

The archive is a local path or an `s3://` URL (fetched with `aws s3 cp`). With `--yes` it restores:

1. moves the current `pgdata`, `session.key` and `token.key` to `<state folder>/pre-restore-<stamp>/` (it never
   deletes that folder; remove it yourself once you are sure);
2. makes a fresh embedded PostgreSQL and loads the dump into it;
3. puts both keys back (mode 0600);
4. runs the usual database upgrades, so a backup from an older release comes up to this release's schema.

Then start the server again. Sessions and tokens made before the backup work again; anything made after it (accounts,
jobs, audit rows, tokens) is gone. A restore that fails puts the previous state back and says where the failed attempt
went.

On a new host, install the same or a newer release, write the configuration, and restore before the first start; the
state folder is made if it does not exist.

## When a restore refuses

It checks all of this before it changes anything, and exits 2 with one line:

| It says | Why |
| --- | --- |
| the server is running (naming its `serve.lock`) | stop the service, then restore |
| the embedded Postgres ... is still running | something else holds the database folder; stop it |
| the archive is instance 'x''s, not 'y''s | an archive restores only into the instance that made it; pass that instance's configuration |
| the archive's schema revision N is newer than this dockitchen knows | it was made by a newer release: install that release (or newer), then restore |
| sha256 does not match the manifest | the archive is damaged |
| not a dockitchen backup | a member is missing or unexpected |
| uses an external database | restore your own PostgreSQL with its own tools |

The restore always makes a new PostgreSQL 16 data folder and loads the dump with that version's `pg_restore`. A dump
from a newer PostgreSQL major than that fails to load, and the previous state is put back.
