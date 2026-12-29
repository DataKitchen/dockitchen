# dockitchen-ghost

A [DocKitchen](https://github.com/DataKitchen/dockitchen) publish destination for [Ghost](https://ghost.org). It
sends a finished document to a Ghost site through the Ghost Admin API: as a **draft** unless told otherwise, with its
images uploaded to Ghost, and it updates or unpublishes the same post later.

It's a separate package, made with `dockitchen plugin new destination ghost`, to prove the way plugins are
shared: anyone installs it with pip. It needs DocKitchen 0.7 or later.

**How it was tested.** Against recorded Ghost Admin API answers (the tapes in `src/dockitchen_ghost/tapes/`, written
from Ghost's API docs), and with a test against a local Ghost 5 in Docker that runs before each release. It hasn't
been tried with a real Ghost account or Ghost(Pro) yet.

## Install

It isn't on PyPI yet. Install it from the DocKitchen repo, into the same Python environment as DocKitchen. Once it is
published, its PyPI name will be `dockitchen-ghost`. Use the line for the way you installed DocKitchen:

```sh
# the install line (install.sh, install.ps1) or uv tool install: install DocKitchen again with Ghost added.
# Keep the extras you had; uv installs only what the command names.
uv tool install --python 3.12 "dockitchen[anthropic,litellm]" \
  --with "git+https://github.com/DataKitchen/dockitchen@v0.7.2#subdirectory=plugins/dockitchen-ghost"

# pipx
pipx inject dockitchen "git+https://github.com/DataKitchen/dockitchen@v0.7.2#subdirectory=plugins/dockitchen-ghost"

# pip, in DocKitchen's virtualenv
pip install "git+https://github.com/DataKitchen/dockitchen@v0.7.2#subdirectory=plugins/dockitchen-ghost"
```

Then check it:

```sh
dockitchen plugins          # lists: destination ghost entry-point:dockitchen-ghost  (allowed: ...)
```

**Remove it** with `pip uninstall dockitchen-ghost`, `pipx uninject --leave-deps dockitchen dockitchen-ghost`
(without `--leave-deps` pipx removes DocKitchen too), or, with uv, the install command again without the `--with`.

**Upgrade DocKitchen and keep it:** with uv, `uv tool upgrade dockitchen` keeps it. Running the install line again,
or `uv tool install --force dockitchen`, reinstalls DocKitchen without it: add `--with` again. `pipx upgrade
dockitchen` and `pip install --upgrade dockitchen` keep it.

**On a server**, installing it isn't enough: the server runs only the plugins its config allows. DocKitchen 0.7 blocks
every installed plugin the list leaves out. Add it to the server config, then restart the service
(`systemctl restart dockitchen-<instance>.service`, or `launchctl kickstart -k` on macOS):

```yaml
plugins:
  allow: [ghost]
```

`dockitchen plugins --config <config.yaml>` shows whether the server would run it, and a blocked plugin gets a
`plugin_blocked` row in the audit log. On your own computer, an installed plugin runs as any pip package does.

[Install a plugin](https://datakitchen.github.io/dockitchen/how-to/install-a-plugin/) has the details.

## Set it up

1. In Ghost, open **Settings > Integrations > Add custom integration**, name it DocKitchen, and copy the **Admin API
   key** (it looks like `<24 hex characters>:<64 hex characters>`) and the **API URL**.
2. Put the key in an environment variable, never in a file. On a server its name must start with `PUBLISH_`:
   `PUBLISH_GHOST_KEY=<the Admin API key>`. On a laptop the keychain works too.
3. On a server, bind the key to your Ghost's host, so no destination file can send it anywhere else:

   ```yaml
   publish:
     secrets:
       PUBLISH_GHOST_KEY: blog.example.com
   ```

4. Add a destination file to the workspace, `destinations/blog.yaml`:

   ```yaml
   name: blog
   label: Company blog (Ghost)
   runs: server-queue
   how: ghost
   settings:
     url: https://blog.example.com     # the API URL from step 1: the site's address, not /ghost/api/...
     secret: PUBLISH_GHOST_KEY         # the key's NAME
     tags: product, news               # optional
   ```

Then publish from the web app's **Publish…** box, or with `dockitchen publish`.

## Settings

| Setting | Meaning |
| --- | --- |
| `url` | the Ghost site's address (`https://blog.example.com`, or `https://<site>.ghost.io`). https only, except for a Ghost on this computer (`http://localhost:2368`) |
| `secret` | the name of the environment variable (or keychain entry) that holds the Admin API key |
| `draft` | `false` publishes live. Anything else, or nothing, makes a draft |
| `tags` | optional: a list, or names separated by commas |
| `description` | optional: Ghost's custom excerpt |
| `title`, `slug` | optional: else from the document |

## What it does

| | The Ghost Admin API call |
| --- | --- |
| Publish | each local image once: `POST /ghost/api/admin/images/upload/`; then `POST /ghost/api/admin/posts/?source=html` with the document's HTML (its title goes in Ghost's title), `status: draft` unless `draft: false` |
| Publish again | `GET` the post for its current `updated_at` (Ghost refuses a change without it), then `PUT` it. An image whose bytes didn't change isn't uploaded again. A post deleted in Ghost is made again, with a note |
| Unpublish | `GET` the post, then `PUT` it back to `status: draft`. Nothing is deleted |

- **The record** DocKitchen keeps for the publish (in the document's `published.json`) names the service, the post's
  id, its status, its **editor URL** (`https://blog.example.com/ghost/#/editor/post/<id>`), and its live URL once
  it's published.
- **A draft publish never takes a live post down.** If the post is live in Ghost, a draft publish fails and says so.
  Publish live to change the live post, or Unpublish it first.
- **No email.** Publishing live never asks Ghost to email the post to members.
- **Auth** is a short-lived token, made fresh for each publish: an HS256 JWT valid for 5 minutes, signed with the
  Admin API key's secret, made with Python's standard library. The key and the token are replaced by `***` in every
  error, and never go in a record.
- **On a server**, DocKitchen's publish rules hold: no redirects, public addresses only, and a bound key goes only to
  its host.

## Develop and test

```sh
pip install -e "plugins/dockitchen-ghost[test]"      # from a clone of the DocKitchen repo
python -m pytest plugins/dockitchen-ghost/tests
dockitchen plugin check ghost --kind destination
```

The tests replay recorded HTTP (`dockitchen.testing.recorded`): no network, no account. `CONTRACT_TAPE` hands
`tapes/contract.yaml` to `dockitchen plugin check`, which runs one real publish against it. DocKitchen's CI runs both
on every pull request (the `plugin-ghost` job).

**Against a local Ghost in Docker.** `tests/test_ghost_docker.py` starts a Ghost 5 (`ghost:5`, a download of several hundred MB the
first time) on `127.0.0.1`, sets up an owner and an integration through Ghost's own setup API, and publishes a draft with
an image, updates it, publishes it live, and unpublishes it. It needs Docker running, and it's skipped unless you
ask for it:

```sh
DOCKITCHEN_E2E_DOCKER=1 python -m pytest -m docker plugins/dockitchen-ghost/tests/test_ghost_docker.py
```

`DOCKITCHEN_GHOST_IMAGE` picks another image, `DOCKITCHEN_GHOST_PORT` a fixed port. The container is removed at the
end. CI doesn't run it. It's part of the pre-release run.

`plugin.yaml` lets a workspace use the folder without installing it: `plugins: {ghost: path/to/dockitchen_ghost/plugin.yaml}`.

## Licence

Apache-2.0, as DocKitchen.
