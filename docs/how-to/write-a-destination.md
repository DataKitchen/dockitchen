# Write a destination

A destination is where a finished document goes. Four ship with DocKitchen: `file` (a file in the workspace),
`command` (a program that reads the document on stdin), `webhook` (a JSON POST) and `website` (a page in the
workspace's site folder, built by `dockitchen site build`). Write your own when the document must go somewhere else.

**Where this is done.** A destination is a file (and, for your own, code) in the content repo or an org pack: write
it in a clone and commit it. On a team server, people publish to it from the web app's **Publish…** box or from Claude
Code; see [Publishing and CI](../server/publishing.md).

A destination is a class or an object with three methods and a name:

```python
from dockitchen.publishers import PublishResult


class Wiki:
    name = "wiki"
    CONTRACT_SETTINGS = {"folder": "wiki"}

    def validate(self, settings: dict) -> list[str]:
        """Problems with the settings, one sentence each. Run before anything is published. Do not touch anything."""
        return [] if settings.get("folder") else ["wiki needs folder: a folder in the workspace"]

    def preview(self, doc, settings: dict) -> str:
        """What a publish would do, as text."""
        return f"would write {settings['folder']}/page.md"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        ...  # write the page
        return PublishResult(target="wiki", record={"path": "wiki/page.md"})


DESTINATION = Wiki
```

- `doc` is the document: `doc.render(markers=False)` is its Markdown, `doc.elements` its parts. The helpers in
  `dockitchen.publishers.base` (`markdown_of`, `html_of`, `title_of`, `slug_of`) cover the common needs.
- `settings` are the destination file's settings and the publish's own (slug, description and the like), plus `doc_root`, the
  document's folder. A value that is a JSON array or object becomes a list or dict
  (`--set 'argv=["./publish.sh", "--live"]'`), `tags` is a comma list (`--set tags=a,b`), and anything else is a
  string. The publish queue passes list and dict settings the same way.
- A publish request (`dockitchen publish-queue request`) may set only `slug`, `title`, `description`, `tags`, `date`,
  `draft`, `author` and `topic`. Where and how a document is sent (`url`, `secret`, `argv`, `path`, `site_dir`, ...)
  stays in the destination file, so a request cannot redirect a publish.
- Drafts (0.6.2): say your destination can hold a draft with `drafts = True` on the class (or `DRAFTS = True` at the
  top of a `publishers:` file), and when `settings["draft"]` is `"true"` keep the post off the live site (a draft
  post, front matter `draft: true`). Agents may publish live (0.6.5), but where `publish: agents_live: false` is set, a
  publish an agent makes (Claude through MCP, a command run with no terminal) reaches your destination only if it can
  hold a draft; without it, agents are refused and only a person publishes to it. See
  [Agents can publish live](../server/publishing.md#agents-can-publish-live).
- A failure is a `ValueError` with the reason. The publish stops, nothing is recorded in `published.json`, and
  DocKitchen shows the reason.
- `dockitchen publish <doc> <step> --dry-run` runs `validate` and prints `preview`; it never calls `publish` and
  never writes anything. `publish(..., dry_run=True)` must write nothing too: the contract check calls it.
- The `record` you return is stored in `published.json`; a republish may use it to replace only what this document
  wrote. Never put a secret in it.
- Unpublish (optional): a method `unpublish(self, doc, settings, record)` (or, for a publisher file, a module-level
  function `unpublish(doc, settings, record)`) takes the page down again. `record` is the document's `published.json`
  entry. A website page should get `draft: true` and keep its file (`dockitchen.publishers.base.set_draft` changes
  only that line). Return a `PublishResult` whose record has `path`, the file it changed. Without it, the destination
  has no Unpublish.
- Secrets: take the name of a key in a setting (the `webhook` destination's `secret`) and read it with
  `dockitchen.keys.get_for(name, url)`, never the key itself, and send with `dockitchen.publishers.net.request(...)`
  (or build on the base below, which does both).
  On a server that keeps the secret to the host it is bound to, refuses redirects and refuses private addresses (see
  [the Destination reference](../reference/plugin-api.md#destination)).

## A destination for a web service: build on the base

A destination that sends the document to a blog or another web service (Ghost, WordPress, a CMS with an API) should
subclass `dockitchen.publishers.service.ServiceDestination`. You write the few calls that are particular to the
service; the base does the rest the same way for every service:

- the secret: the `secret` setting names a key, the base reads it with `keys.get_for(name, url)` (on a server only a
  `PUBLISH_*` variable, and only for the host the server config binds it to) and puts it on each request;
- HTTP through `dockitchen.publishers.net`: no redirects, and on a server only public addresses. The secret only ever
  goes to the destination's own host;
- images: each image in the document is read from the document's folder (never outside it), uploaded once, and its
  address in the HTML and Markdown replaced by the service's URL; a republish skips images whose bytes did not change;
- a draft by default: the post is a draft unless the publish says `draft: false`;
- the record: the service, the post's id, its draft (editor) URL, its live URL, its status, kept in the document's
  `published.json` with the publish step;
- update: publishing the same document to the same destination again changes that post instead of making a new one
  (a post deleted in the service is made again, with a note);
- unpublish: the app's **Unpublish** and `dockitchen unpublish` take the post down;
- rate limits: a `429` (or a `503` with `Retry-After`) is retried after the wait the service asks for, up to three
  times when the wait is 30 seconds or less; otherwise the publish fails and says when to try again;
- errors: the secret, the Authorization header and the URL's user part and query are replaced by `***` in every
  message, and never land in a record.

Destinations are two layers. The **publisher** is your code (`how:` names it); the **destination file** is workspace
content, `destinations/<name>.yaml`, which picks the publisher and holds the settings:

```yaml
name: blog
label: Company blog
runs: server-queue
how: myblog                 # the publisher
settings:
  url: https://blog.example.com/
  secret: PUBLISH_MYBLOG    # the key's name, never the key
```

A pack can name a destination file (`destinations: [blog]` in a template); it can never ship a publisher. Two
destination files with the same `how` keep separate records only if they set different `site:` values.

The publisher, for a service with a small REST API:

```python
from dockitchen.publishers.service import Remote, ServiceDestination


class MyBlog(ServiceDestination):
    name = "myblog"
    service = "My Blog"                   # what messages and the record call it
    secret_required = True
    secret_help = "the name of the key that holds the blog's API token"
    CONTRACT_SETTINGS = {"url": "https://blog.example.com/", "secret": "PUBLISH_MYBLOG"}

    def create(self, client, post, settings):
        data = client.json("POST", "api/posts", {"title": post.title, "slug": post.slug, "html": post.body_html,
                                                 "status": "draft" if post.draft else "published"})
        return Remote(id=str(data["id"]), url=data.get("url", ""), draft_url=data.get("edit_url", ""),
                      status=data["status"])

    def change(self, client, record, post, settings):          # optional: update the post the record names
        data = client.json("PUT", f"api/posts/{record['id']}", {"title": post.title, "html": post.body_html,
                                                                "status": "draft" if post.draft else "published"})
        return Remote(id=str(data["id"]), url=data.get("url", ""), status=data["status"])

    def take_down(self, client, record, settings):             # optional: Unpublish (back to a draft)
        data = client.json("PUT", f"api/posts/{record['id']}", {"status": "draft"})
        return Remote(id=str(data["id"]), status=data["status"])

    def upload_image(self, client, path, data, content_type, settings):     # optional: image uploads
        return client.upload("api/images", path.name, data, content_type)["url"]


DESTINATION = MyBlog
```

- `post` is what to publish: `title`, `slug`, `html` (the whole document), `body_html` (without the title, for a
  service that takes the title separately), `markdown`, `draft`, `excerpt` (the `description` setting), `tags`,
  `date`, `author`, and `images` (each image path and its uploaded URL).
- `client` sends to the destination's `url`: `client.json(method, path, body)` returns the answer's JSON,
  `client.request(...)` the raw answer, `client.upload(path, filename, data, content_type)` posts a file as
  multipart. A failed answer raises `ServiceError` (`NotFound` for a 404) with the service's own message, redacted.
- Return a `Remote`: `id` (what `change` and `take_down` get back as `record["id"]`), `url` (the live address),
  `draft_url` (where a person opens it in the service), `status`, and `extra` for anything else worth keeping.
  A `Remote` with no `id` means there is no post to keep (the bundled `webhook` works so): nothing is recorded.
- The secret goes on as `Authorization: Bearer <secret>`. A service that wants something else (a signed token, Basic
  auth) overrides `auth_headers(secret, settings)` and returns the headers; their values are redacted too.
- More settings: list their problems in `check(settings)`; the base checks `url` and `secret` itself.
- Without `upload_image`, a local image fails the publish with a clear message (put it at a public URL); set
  `local_images = "keep"` to send the paths as they are.
- Without `change`, a republish makes a new post; without `take_down`, the destination has no Unpublish.
- A publisher in a `plugins:` manifest says `drafts: true` in the manifest, so DocKitchen knows it can hold a draft
  (with `publish: agents_live: false`, agents may publish only drafts, and only to a destination that holds them).

The bundled `webhook` is built on the same base. A test can stand up a small fake service on `127.0.0.1` (not on a
server, loopback is allowed): see `tests/fake_service.py` and `tests/test_destination_base.py` in the DocKitchen repo.

## Register it

Put the class in a `.py` file next to a manifest:

```yaml
name: wiki
api_version: 1
kind: destination
description: Write the document into the team wiki folder.
module: wiki.py
contract_settings: {folder: wiki}
```

`module` is the file, relative to the manifest, that defines `DESTINATION` (a class, or an object). Name the manifest
in the workspace file:

```yaml
plugins:
  wiki: plugins/wiki/plugin.yaml
```

A package can ship a destination through the `dockitchen.plugins` entry-point group instead: the entry point's module
defines `KIND = "destination"`, `NAME`, `API_VERSION = 1` and `DESTINATION`. The older `publishers: {name: file.py}`
map still works (a function `name(doc, settings) -> PublishResult`); a name in that map wins over a `plugins:`
manifest of the same name. Don't name a destination after a built-in (`file`, `command`, `webhook`, `website`,
`local-site`, `wordpress`): a built-in always wins, and the plugin, or the `publishers:` entry (0.7), is refused. On a server, an installed package runs only when the
server config's `plugins: allow:` names it.

## Check it

```text
dockitchen plugin check wiki
```

The check calls `validate({})` and expects a list of strings. If the destination supplies contract settings (a
`CONTRACT_SETTINGS` attribute, or `contract_settings` in the manifest), it also calls `validate` with them and runs
`publish(doc, settings, dry_run=True)` in a temporary workspace with an empty `site/` folder, and fails if anything
under the temporary folder changed. Without contract settings the dry run cannot be exercised (real settings make a
destination refuse before it writes), so the command prints a note and does not fail. The check cannot see writes
outside the temporary folders, so keep a dry run free of side effects.

Then add a destination file that names it, commit it, and publish a document to it from the web app's **Publish…**
box or from Claude Code (`request_publish`). In a clone, `dockitchen publish <doc> <step> --to <destination>
--dry-run` shows what would happen without publishing. On a server, the code runs only after someone approves it;
see [Publishing and CI](../server/publishing.md).
