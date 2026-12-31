# Install a server

This page sets up a DocKitchen server for a team on one Linux or macOS host: the package, the instance's files, its
configuration, a service unit and nginx with TLS in front. It ends with a second instance on the same host.

The short way, since 0.8, is one command that asks a few questions and writes every file: do
[What the host needs](#what-the-host-needs) and [Make the service account](#make-the-service-account), then
[Set it up with one command](#set-it-up-with-one-command). The sections after it do the same by hand, and list every
setting.

The examples use the instance name `team`, the host name `dockitchen.example.com`, the service account `dockitchen`
and the folder `/opt/dockitchen`. Use your own.

## What the host needs

- Linux with systemd, or macOS with launchd. The examples below are for Linux; the macOS differences are noted.
- [uv](https://docs.astral.sh/uv/). It installs Python 3.11 or newer for DocKitchen if the host has none.
- git, and read and write access to the content repo (the workspace) from the service account, usually a deploy key.
- nginx and a TLS certificate for the host name (for example from Let's Encrypt with certbot).
- The model's command line tool when the server uses a subscription backend: Claude Code 2.1.0 or newer on the service
  account's `PATH` for `claude-cli`. See [Models and budgets](models.md).
- The AWS CLI, signed in, if backups go to S3. See [Back up and restore](backup.md).

You do not install PostgreSQL. The package brings an embedded one (from `pixeltable-pgserver`) and keeps its data in
the instance's state folder. To use your own PostgreSQL instead, set `database_url` (below); then back it up with that
database's own tools.

## Make the service account

The server runs as an ordinary account with a real home folder. The service installer refuses an account whose home
is `/`, `/nonexistent` or a folder directly under `/`, because job workers write to `~/.claude`, `~/.config`, `~/.cache` and
`~/.local`.

```sh
sudo useradd --system --create-home --home-dir /opt/dockitchen/home --shell /usr/sbin/nologin dockitchen
sudo -u dockitchen -H git config --global user.name "DocKitchen"
sudo -u dockitchen -H git config --global user.email "dockitchen@example.com"
```

Give the account an SSH key and add its public half to the content repo as a deploy key with write access. The server
commits every step it makes and pushes it when the workspace file says `git: {sync: auto}`.

The commit identity (`git config user.email`) must be an email that the push credential's account has verified, when
the git host checks it. GitLab push rules do: with "Reject unverified users" or "Check whether the commit author is a
GitLab user" on, every push is refused with:

```text
You cannot push commits for '<email>'. You can only push commits if the committer email is one of your own verified emails.
```

Use the email of the account that owns the key (or the deploy key's bot user), or turn the rule off for this repo. A
refused push leaves the commit on the server; add `git_sync_failed` to a [notification](notifications.md) rule so an
admin hears about it. The server pushes the waiting commits again before its next change.

With `serve setup` (the next section) you need only the `useradd` line: it makes the key and sets the commit identity.

## Set it up with one command

Install DocKitchen as the service account, then run setup as that account, in a folder it owns:

```sh
sudo install -d -o dockitchen -g dockitchen -m 0700 /opt/dockitchen/team
sudo -u dockitchen -H uv tool install "dockitchen[anthropic,litellm]"
sudo -u dockitchen -H /opt/dockitchen/home/.local/bin/dockitchen serve setup --dir /opt/dockitchen/team
```

It asks for:

- the web address people will open;
- the first admin's email, name and password;
- the Git repo for the documents. For an SSH address it makes a deploy key, shows you the public half to add to the
  repo with write access, and checks that it can read and push. An empty repo gets the starter kit; a repo that already
  is a DocKitchen workspace is cloned as it is. Press Enter to start without one;
- the AI provider and its key, which it tries once before it keeps it. For a Claude subscription, make a token with
  `claude setup-token`;
- your Google Workspace domain, if people should sign in with Google (see [Sign-in](sign-in.md#google-sign-in)).

Then it writes these files in the folder and makes the admin:

| File | What it is |
| --- | --- |
| `config.yaml` | The configuration. [Write the configuration](#write-the-configuration) lists every key you can add. |
| `server.env` | The secrets, readable by the account alone. Where these pages say `/etc/dockitchen/team.env`, use this file. |
| `deploy_key`, `known_hosts` | The server's SSH key for the documents' repo, and the git host's key. |
| `nginx.conf` | The proxy, with your host name and port in it. |
| `workspace/`, `state/` | The documents, and the database with the signing keys. |

It starts nothing and never needs root. It ends with the commands that are left: install and start the service, get a
certificate, and copy `nginx.conf` into place. Run them, open the address and sign in.

If it stops half way, run it again: it goes on with what is there. Once `config.yaml` exists it refuses, so it never
changes a server that is set up.

To run it from a script, give every answer as a flag, the password on stdin and the key in the environment:

```sh
export ANTHROPIC_API_KEY=<the key>
dockitchen serve setup --dir /opt/dockitchen/team --url https://dockitchen.example.com \
  --admin-email ana@example.com --repo git@git.example.com:acme/content.git \
  --provider anthropic --password-stdin < password.txt
```

With an SSH repo the first run makes the deploy key, prints it and stops. Add it to the repo and run the same command
again. `dockitchen serve setup --help` lists the flags.

For other commands on the host, such as `admin add`, give both files:
`dockitchen serve --env-file /opt/dockitchen/team/server.env --config /opt/dockitchen/team/config.yaml admin add ...`.

## Install the package

Install one release, pinned, as the service account:

```sh
sudo -u dockitchen -H uv tool install git+https://github.com/DataKitchen/dockitchen@v0.8.1
sudo -u dockitchen -H /opt/dockitchen/home/.local/bin/dockitchen --version
```

If the host cannot reach GitHub or PyPI, download the wheel elsewhere (from PyPI or the GitHub release), copy it
over and install the file instead: `uv tool install ./dockitchen-0.5.3-py3-none-any.whl`. Add extras the same way when
the server uses an API backend: `uv tool install "dockitchen[anthropic] @ git+https://github.com/DataKitchen/dockitchen@v0.8.1"`.

On an Intel Mac host, uv builds `cryptography` from source (it ships no ready-built package for Intel Macs), so the
install takes a few minutes longer. If the build crashes, run the same command again; see
[Install on your laptop](../how-to/install-on-your-laptop.md#on-an-intel-mac).

`uv tool install` puts the package in one virtualenv per account. To run two instances on different releases, give
each its own virtualenv instead:

```sh
sudo -u dockitchen -H uv venv /opt/dockitchen/venvs/team
sudo -u dockitchen -H uv pip install --python /opt/dockitchen/venvs/team \
  git+https://github.com/DataKitchen/dockitchen@v0.8.1
```

## Lay out the instance

One instance is these things on disk:

| What | Where (example) | Owner and mode |
| --- | --- | --- |
| The secrets | `/etc/dockitchen/team.env` | `root:dockitchen 0640` |
| The configuration | `/opt/dockitchen/team/config.yaml` | `root:dockitchen 0640` |
| The state folder | `/opt/dockitchen/team/state` | `dockitchen`, `0750` |
| The workspace (a clone of the content repo) | `/opt/dockitchen/team/workspace` | `dockitchen` |

The state folder holds the database (`pgdata/`), the two signing keys (`session.key`, `token.key`), the lock
(`serve.lock`), backups (`backups/`), the models an admin picked (`models.json`) and the CI worktrees. The workspace
must not be inside the state folder, and the state folder must not be inside the workspace.

Clone the workspace as the service account:

```sh
sudo install -d -o dockitchen -g dockitchen -m 0750 /opt/dockitchen/team /opt/dockitchen/team/state
sudo -u dockitchen -H git clone git@git.example.com:acme/content.git /opt/dockitchen/team/workspace
```

The env file holds one `KEY=value` per line and nothing else. The server reads secrets only from its environment,
never from the configuration file: a client secret or a token put in the configuration is refused at start.

```sh
sudo install -d -m 0750 -o root -g dockitchen /etc/dockitchen
sudo install -m 0640 -o root -g dockitchen /dev/null /etc/dockitchen/team.env
sudoedit /etc/dockitchen/team.env
```

What goes in it is listed on the pages for each part: the model credential ([Models](models.md)), the Google client
([Sign-in](sign-in.md)), `PUBLISH_*` secrets ([Publishing](publishing.md)), webhook URLs
([Notifications](notifications.md)) and `DOCKITCHEN_CI_GH_TOKEN` ([Publishing](publishing.md#ci-on-the-server)).

## Write the configuration

[`serve setup`](#set-it-up-with-one-command) writes this file. By hand, this one runs behind nginx on the same host:

```yaml
instance: team
state_dir: /opt/dockitchen/team/state
workspace: /opt/dockitchen/team/workspace
bind: 127.0.0.1
port: 8080
public_url: https://dockitchen.example.com
trusted_proxies: [127.0.0.1]
admins: [ana@example.com]
signin:
  google_domain: example.com
models:
  backend: claude-cli
caps:
  server: 2
```

Every key, with its default:

| Key | Default | What it does |
| --- | --- | --- |
| `instance` | `default` | The instance's name: lowercase letters, digits and `-`, up to 32, starting with a letter. It names the cookies, the service unit and the default state folder. |
| `state_dir` | `~/.dockitchen/<instance>` | The state folder. |
| `workspace` | `<state_dir>/workspace` | The workspace the server serves. |
| `bind` (or `host`) | `127.0.0.1` | The address to listen on. Any address other than loopback needs `tls_cert` and `tls_key`, or `trusted_proxies`. |
| `port` | `8765` | The port. Two instances on one host need two ports. |
| `public_url` | none | The address people open, such as `https://dockitchen.example.com`. Required for a team server, and it must be `https://` behind a proxy or off loopback. A request for any other host name is refused. |
| `trusted_proxies` | none | The proxies whose `X-Forwarded-Proto` and `X-Forwarded-For` count: IP addresses. `trusted_proxy` takes one. |
| `tls_cert`, `tls_key` | none | Serve https directly, without a proxy. |
| `database_url` | none | Your own PostgreSQL instead of the embedded one. |
| `admins` | none | Emails that get the admin role. See [People and roles](people.md#roles). |
| `signin.google_domain` | none (off) | The Google Workspace domain whose people sign in with Google. See [Sign-in](sign-in.md). |
| `signin.join` | `true` | Whether people may ask to join with a password. |
| `models` | `claude-cli`, built-in models | The backend and models every job uses. See [Models and budgets](models.md). |
| `caps.server` | `4` | Jobs running at once, in all. |
| `caps.subscription` | `2` | Jobs running at once on a subscription backend (`claude-cli`, `codex-cli`). |
| `caps.api` | `4` | Jobs running at once on an API backend (`anthropic`, `litellm`). |
| `budgets.daily_calls` | `200` | Model calls per person per UTC day. |
| `budgets.api_monthly_usd` | `500` | API spend per UTC month for the whole server. |
| `pause_retry_s` | `900` | How long the queue waits after a usage limit when the backend does not say when it resets. |
| `notify` | none | Alert rules. See [Notifications](notifications.md). |
| `ci.schedule` | `off` | `daily` starts a CI run once a UTC day. See [Publishing](publishing.md#ci-on-the-server). |
| `publish.site_repo` | none | The server's own clone of the website repo. It replaces the workspace file's `site_repo` for the server and its jobs. |
| `publish.push` | `off` | The branch a website publish commits to and pushes, such as `main`. A Publish then deploys the live site with no review. See [Publishing](publishing.md#publish-to-the-website-from-the-server). |
| `publish.agents_live` | `true` | May an agent (Claude through MCP, a job no person started) publish live and take a live post down? Each one is recorded with the agent and the person it acted for. `false` makes agents publish drafts only (0.6.2's gate); the workspace file's `publish: agents_live: false` does too, and `false` in either wins. See [Publishing](publishing.md#agents-can-publish-live). |
| `publish.secrets` | none | `PUBLISH_*` name to the one host a destination may send it to, such as `PUBLISH_GHOST_KEY: ghost.example.com`. See [Publishing](publishing.md#where-a-destination-may-send). |
| `publish.allow_private_hosts` | none | Host names, addresses and CIDR networks a destination may reach although they are not public (a team server otherwise publishes only to public addresses). Never a cloud metadata address. See [Publishing](publishing.md#where-a-destination-may-send). |
| `registration_per_hour` | `10` | OAuth client registrations allowed per client address per hour. |
| `code_approval` | `ask` | `off` runs workspace code nobody approved, in the server and its jobs. Anyone who can push to the workspace repo or its org pack can then run code as the service account. Write `ask` or `off`; YAML reads a bare `off`, `no` or `false` as false, which counts as `off`, and a bare `on`, `yes` or `true` is refused. See [Publishing](publishing.md#turning-code-approval-off). |
| `packs.allow_urls` | none | Pack repos (https or SSH git URLs) the server may add, update or accept requests for although no trusted index (the public index, the `indexes:` list) lists them. Without it a team server refuses a pack by plain URL. See [Add and update packs](../how-to/add-and-update-packs.md). |
| `packs.public_index` | the public index | `off`, or the git URL of a mirror of the public pack index. The server and its jobs read packs from it; `DOCKITCHEN_PUBLIC_INDEX` in the server's shell is ignored. See [Find packs](../how-to/find-packs.md). |
| `plugins.allow` | none | The installed plugins the server runs, such as `[ghost, "wordpress>=1,<2"]`. Installed plugins it does not name are blocked and never imported. See [Which plugins the server runs](#which-plugins-the-server-runs). |
| `welcome` | `true` | `false` hides the Welcome screen for everyone. Without it each person sees it until they tick "Don't show this again". |

The top-level single values (`instance`, `state_dir`, `workspace`, `bind`, `port`, `public_url`, `database_url`,
`tls_cert`, `tls_key`, `trusted_proxies`, `admins`, `pause_retry_s`, `registration_per_hour`, `code_approval`, `laptop`) can
also come from a `DOCKITCHEN_SERVER_<KEY>` variable, such as `DOCKITCHEN_SERVER_PORT=8081`; the variable wins over the
file. A list there is comma-separated. `single_user: true` is for one person on their own computer, not for a team server (see
[Running without a server](../how-to/run-without-a-server.md)).

### Which plugins the server runs

Built-in plugins always run. An installed plugin (a pip package with an entry point in the `dockitchen.plugins` group,
such as `dockitchen-ghost`) runs only when `plugins: allow:` names it; installing it into the server's virtualenv is not
enough. An entry is the plugin's name, and can carry a range on its package's version. The list matches plugin names
(the entry point's name, and the `NAME` its module declares), not package names: write `ghost`, not `dockitchen-ghost`.

```yaml
plugins:
  allow:
    - ghost
    - "wordpress>=1.2,<2"
```

With no `plugins:` key a team server runs no installed plugin. An installed plugin the list leaves out, or whose
version is outside its range, is blocked: the server never imports it, logs `plugin <name> blocked: <reason>` when it
starts, and `dockitchen plugins` lists it under `blocked:` with the reason. A range is clauses joined by commas, each
an operator (`>=`, `<=`, `==`, `!=`, `>`, `<`; none means `==`) and a release number; a pre-release such as `1.3rc1`
counts as `1.3`. The server refuses to start, and `DOCKITCHEN_SERVE_CHECK_ONLY=1` fails, when the list is not a list of
names, names a plugin twice, or has a bad range.

To add a plugin: install it into the server's virtualenv, add it to `plugins: allow:`, and restart (the same drain,
install, restart as an upgrade). With `uv tool install`, install DocKitchen again with the plugin added by `--with`,
and keep the extras you had. For Ghost:

```sh
sudo -u dockitchen -H uv tool install --force \
  "dockitchen @ git+https://github.com/DataKitchen/dockitchen@v0.8.1" \
  --with dockitchen-ghost
```

With a virtualenv per instance: `uv pip install --python /opt/dockitchen/venvs/team <plugin>`. Check what the server
would run before the restart, as the service account:

```sh
dockitchen plugins --config /opt/dockitchen/team/config.yaml
```

Then restart: `sudo systemctl restart dockitchen-team.service` on Linux, or, on macOS as the service account,
`launchctl kickstart -k gui/$(id -u)/io.dockitchen.dockitchen-team`. To see what the server blocked, run the same
`dockitchen plugins --config` (its `blocked:` list), or look for `plugin_blocked` rows in the Admin page's audit log.
uv replaces a tool's `--with` list on each install, so an upgrade that leaves the `--with` out removes the plugin:
see [Upgrade a server](upgrade.md#3-install-the-new-release). [Install a plugin](../how-to/install-a-plugin.md) has
pipx, pip, removing a plugin and packs.

A workspace's or org pack's own plugins (a `plugin.yaml` in `plugins:`) are workspace code, not installed packages: the
allowlist does not cover them. They follow `code_approval`, like other workspace code. In laptop mode (`laptop: true`)
every installed plugin runs, as on any computer where a person ran `pip install`, unless the config has its own
`plugins:` key.

`laptop: true` is what `dockitchen start` writes for one person on their own computer: it needs `single_user: true`
and a loopback host, makes the owner from the computer's login without asking, signs in with a one-time link instead
of a password, and reads the model key from `secrets.env` in the state folder (mode 0600). A key saved there wins over
one exported in your shell. It is not for a server:
leave it out of a team configuration.

## Make the first admin

The server will not start without an account. Make the first admin on the host before the first start:

```sh
sudo -u dockitchen -H bash -c 'set -a; . /etc/dockitchen/team.env; set +a;
  exec /opt/dockitchen/home/.local/bin/dockitchen serve --config /opt/dockitchen/team/config.yaml \
  admin add ana@example.com --name "Ana Ruiz"'
```

It asks for the password twice on the terminal (at least 8 characters, and not a common password) and prints
`admin <user id> <email> created`. `--password-stdin` reads it from standard input instead, for a script; `--user-id`
picks the account's id when the email's first part is taken. The env file is loaded first because the configuration is checked, and
Google sign-in needs its client in the environment. This admin signs in with that password and sets up an
authenticator app at the first sign-in (every admin who signs in with a password must have one). An admin whose email
is in `signin.google_domain` can sign in with Google as the same account instead.

## Install the service

`serve service install` writes the unit and prints the commands that start it. It starts nothing itself. Run it as
root with `--system` and the account the server runs as:

```text
$ sudo env PYTHONDONTWRITEBYTECODE=1 /opt/dockitchen/home/.local/bin/dockitchen serve service install \
    --config /opt/dockitchen/team/config.yaml --system --user dockitchen
wrote /etc/systemd/system/dockitchen-team.service
next:
  systemctl daemon-reload
  systemctl enable --now dockitchen-team.service
```

`PYTHONDONTWRITEBYTECODE=1` keeps root from leaving files in the account's install that its next upgrade could not
remove.

The unit runs `<venv>/bin/dockitchen serve --config <file>` as `dockitchen`, reads `/etc/dockitchen/team.env`,
restarts after a crash (not after a refusal, exit 2), and is hardened: the system is read only except the state folder,
the workspace, the account's home and `publish.site_repo` (a website publish commits into it), and `~/.ssh` stays read
only. The installer checks `publish.site_repo` as root even though the clone belongs to the service account (git's
`safe.directory` check does not refuse that read-only check). If the clone belongs to another account, the printed
`next:` lines include a warning with the `chown -R dockitchen: <clone>` that fixes it: the server runs git there as
`dockitchen`, and git would refuse a clone it does not own. If it says the folder `is not a git clone`, the message
carries git's own reason; clone the website repo there as `dockitchen` (`sudo -u dockitchen -H git clone ...`). It refuses a path with a space, a second unit for
the same instance with another configuration, and a port another installed instance uses. With `--venv DIR` it runs
the package in that virtualenv instead of the one you ran it from. On `systemctl stop` or `restart` the unit
(`KillMode=mixed`) sends SIGTERM to the server alone: it stops taking jobs from its queue, waits up to 60 seconds for
the running jobs to end, stops those still running (each with everything it started), then stops its Postgres. A job
it stopped runs again from the start after the next start; one that had already committed a step is marked lost
instead, its commit kept. A publish or unpublish job it stopped is marked lost and never runs again on its own, since
it may have reached the destination already: check the destination before you publish again. Whatever is left when
the server exits gets SIGKILL, so the unit gives the stop 150 seconds (`TimeoutStopSec=150`); the server cuts its own
stop off at 120, and fits its wait for jobs inside the unit's real stop timeout. A unit written by 0.6.1 or earlier lets
systemd stop Postgres first, and one written by 0.7.0 or earlier gives the stop only systemd's default 90 seconds (the
server then waits less for its jobs and logs a warning at start); install the unit again to get the new one.

The server waits for and stops its jobs only when systemd runs it directly: the unit's `ExecStart` is
`dockitchen serve` itself. In a container (Docker or Podman), or in a unit whose `ExecStart` is a shell that runs
serve without `exec`, it doesn't, and a job still running when the server exits is killed with it. Set
`DOCKITCHEN_STOP_JOBS=1` in the server's environment to turn it on there; give the container's stop timeout
(`docker stop -t`, `podman stop -t`) at least 120 seconds to cover it.

Run the two printed commands, then check it:

```sh
sudo journalctl -u dockitchen-team.service -n 20     # ends with: ready team 8080
curl -s http://127.0.0.1:8080/api/version            # {"version":"0.8.1","instance":"team","draining":false}
```

On macOS, run `dockitchen serve service install --config <file>` as the account itself. It writes
`~/Library/LaunchAgents/io.dockitchen.dockitchen-team.plist` and prints the `launchctl bootstrap` line; the log goes to
`<state_dir>/serve.log`. launchd reads no env file, so add `--env-file <file>` to the install command: the server then
reads the secrets from it at each start, and none is in the plist. On Linux, `--env-file` replaces
`/etc/dockitchen/<instance>.env`.

## Put nginx in front

nginx ends TLS and passes everything to the server. The server needs the original host name, the scheme and the
client address, and it streams (the MCP and the live updates), so nginx must not buffer:

```nginx
# in the http block: a log format with no query string and no preview capability
map $uri $dk_uri { ~^/preview/c/[^/]+(?<rest>/.*)?$ /preview/c/***$rest; default $uri; }
log_format dockitchen '$remote_addr [$time_local] "$request_method $dk_uri $server_protocol" $status $body_bytes_sent';

server {
    listen 443 ssl;
    access_log /var/log/nginx/dockitchen.access.log dockitchen;
    server_name dockitchen.example.com;
    ssl_certificate     /etc/letsencrypt/live/dockitchen.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dockitchen.example.com/privkey.pem;

    client_max_body_size 14m;          # an image upload: up to 10 MB, sent as base64

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
    }
}

server {
    listen 80;
    server_name dockitchen.example.com;
    access_log /var/log/nginx/dockitchen.access.log dockitchen;
    return 301 https://$host$request_uri;
}
```

The default nginx log format writes the whole request line, `$request`, which includes the query string (OAuth codes
and states) and the preview address, which is a secret in its path. The `log_format` above writes `$dk_uri` instead: the
path without its query, with the preview capability shown as `***`. Use it for every `access_log` of this host,
the port 80 block too. nginx's `error_log` can still name a request's address when it reports a problem, so keep it at
`error` or above and treat it as private.

`public_url` must match the host name people use exactly, or every request is refused. `trusted_proxies` must list
the address nginx connects from (`127.0.0.1` on the same host), or the server treats every request as plain http.

Open `https://dockitchen.example.com/api/version`, then `https://dockitchen.example.com` and sign in.

## Two instances on one host

Each instance is a separate server: its own name, port, state folder, database, workspace, env file, unit and host
name. Nothing is shared but the package (and not even that, with one virtualenv each).

| | First | Second |
| --- | --- | --- |
| `instance` | `team` | `lab` |
| `port` | `8080` | `8081` |
| `state_dir` | `/opt/dockitchen/team/state` | `/opt/dockitchen/lab/state` |
| `workspace` | `/opt/dockitchen/team/workspace` | `/opt/dockitchen/lab/workspace` |
| env file | `/etc/dockitchen/team.env` | `/etc/dockitchen/lab.env` |
| unit | `dockitchen-team.service` | `dockitchen-lab.service` |
| `public_url` | `https://dockitchen.example.com` | `https://lab.dockitchen.example.com` |

Each embedded database lives in its own state folder, so the two never share one. With `database_url`, give each its
own database. Each has its own accounts, sessions and tokens: signing in to one does not sign you in to the other, and a
token made on one is refused by the other. With Google sign-in, add the second host's redirect URI to the OAuth client
(or make a second client). Add an nginx `server` block for the second host name that proxies to port 8081.

The second instance is refused if it names a port the first holds, or the first's state folder; the message names the
instance that holds it. To tell them apart:

- `curl -s https://lab.dockitchen.example.com/api/version` answers with the instance's name;
- the units and their logs are named after the instance (`journalctl -u dockitchen-lab.service`);
- the log's last start line is `ready lab 8081`;
- every host command takes the instance's configuration (`--config /opt/dockitchen/lab/config.yaml`), and the backup
  archives are named after it.

## Next

- [Sign-in](sign-in.md): Google, passwords and requests to join.
- [People and roles](people.md): approve people, admins, resets, tokens, the audit log.
- [Upgrade](upgrade.md) and [Back up and restore](backup.md).
