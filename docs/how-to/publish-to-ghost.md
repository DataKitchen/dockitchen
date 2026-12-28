# Publish to Ghost

`dockitchen-ghost` is a publish destination for [Ghost](https://ghost.org), shipped as its own pip package rather
than built in: a document goes to your Ghost site as a draft, with its images, and later publishes update or
unpublish the same post. It's also the worked example of a plugin you install with pip (see
[write and share a plugin](write-and-share-a-plugin.md)). It needs DocKitchen 0.7 or later.

**How it was tested.** Against recorded Ghost Admin API answers, written from Ghost's API docs, and with a test
against a local Ghost 5 in Docker that runs before each release. It hasn't been tried with a real Ghost account or
Ghost(Pro) yet.

**Where this is done.** Installing is done where DocKitchen runs: your own computer, or the server (by its admin).
The destination file goes in the content repo, written in a clone and committed.

## Install it

The package isn't on PyPI yet. Install it from the DocKitchen repo, into the same Python environment as DocKitchen:

```text
pip install "git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost"
dockitchen plugins
```

`dockitchen plugins` lists `destination ghost entry-point:dockitchen-ghost`. If you installed DocKitchen with the
install line or `uv tool install`, add the package to that tool instead, and keep the extras you had:

```text
uv tool install --python 3.12 "dockitchen[anthropic,litellm]" --with "git+https://github.com/DataKitchen/dockitchen@v0.7.0#subdirectory=plugins/dockitchen-ghost"
```

[Install a plugin](install-a-plugin.md) has pipx, removing a plugin, and upgrading DocKitchen without losing it.

**On a server** the admin installs it into the service's environment and allows it in the server config, then
restarts the service. Installing a package isn't enough: a server runs only the plugins its config allows.

```yaml
plugins:
  allow: [ghost]
```

## Give it a key

1. In Ghost, open **Settings > Integrations > Add custom integration**. Copy the **Admin API key**
   (`<id>:<secret>`) and the **API URL**.
2. Put the key in an environment variable whose name starts with `PUBLISH_`, such as `PUBLISH_GHOST_KEY`. Never put
   it in a file in the repo. On your own computer the keychain works too.
3. On a server, bind the key to your Ghost's host in the server config, so no destination file can send it anywhere
   else (see [where a destination may send](../server/publishing.md#where-a-destination-may-send)):

   ```yaml
   publish:
     secrets:
       PUBLISH_GHOST_KEY: blog.example.com
   ```

## Add the destination

Add `destinations/blog.yaml` to the workspace:

```yaml
name: blog
label: Company blog (Ghost)
runs: server-queue
how: ghost
settings:
  url: https://blog.example.com     # the API URL: the site's address, not /ghost/api/...
  secret: PUBLISH_GHOST_KEY         # the key's name, never the key
  tags: product, news               # optional; description: sets Ghost's excerpt
```

Publish from the web app's **Publish…** box or with `dockitchen publish`. What happens:

- **A draft by default.** The post is a draft unless the publish says `draft: false`. A draft publish over a post
  that is live in Ghost fails and says so, rather than taking the post down.
- **Images** in the document are uploaded to Ghost once, and the post points at Ghost's copies.
- **The record** on the publish step names the post's id, its status, its editor URL
  (`https://blog.example.com/ghost/#/editor/post/<id>`) and its live URL once it's live.
- **Publishing again** changes the same post; a post sent by email only stays off the site unless the publish says
  `publish_now: true`. **Unpublish** puts it back to a draft; nothing is deleted. Two Ghost destinations each keep
  their own post of a document.
- **No email** to members: a live publish never asks Ghost to send one.

The package's [README](https://github.com/DataKitchen/dockitchen/tree/main/plugins/dockitchen-ghost) lists every
setting and the Admin API calls it makes, and says how to run its tests, including the one against a local Ghost in
Docker.
