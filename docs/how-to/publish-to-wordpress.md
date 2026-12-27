# Publish to WordPress

DocKitchen has a built-in WordPress destination (0.7). It sends a finished document to a WordPress site through the
site's REST API: as a draft unless a person publishes it live, with the document's images uploaded to the site's media
library. Publishing again changes the same post, and **Unpublish** moves it to WordPress's trash.

**How it was tested.** The WordPress destination was tested against recorded WordPress REST API answers (in CI) and
written to run against a local WordPress in Docker, not against a real WordPress account. If you are the first to use
it with a real site, start with a draft and check it in WordPress before you publish anything live, and tell us how
it went (see [Get help](get-help.md)).

## 1. Make an application password in WordPress

DocKitchen signs in with an application password, never with your account's own password.

1. In WordPress, sign in as the user the posts should belong to. That user needs the Author role or higher (Editor
   to change other people's posts), and must be allowed to upload files for the images.
2. Go to **Users > Profile**, find **Application Passwords**, type a name (`DocKitchen`), and press **Add New
   Application Password**.
3. Copy the password WordPress shows. It is shown only once. Spaces in it are fine.

Application passwords need the site to be on https (WordPress turns them off on plain http, except on a site that
says it is a local one). If the section is missing, a security plugin or your host may have turned them off.

## 2. Keep the password as a secret

The destination file names the secret; it never holds it.

- On a team server, put it in the server's env file as a `PUBLISH_*` variable, and bind it to the site's host so it
  can only ever go there (see [Where a destination may send](../server/publishing.md#where-a-destination-may-send)):

  ```text
  # /etc/dockitchen/team.env
  PUBLISH_WORDPRESS=abcd efgh ijkl mnop qrst uvwx
  ```

  ```yaml
  # the server config
  publish:
    secrets:
      PUBLISH_WORDPRESS: blog.example.com
  ```

- On your own computer, set it in your shell (`export PUBLISH_WORDPRESS='abcd efgh ...'`) or keep it in your
  keychain under that name.

## 3. Write the destination file

In the content repo (or your org pack), add `destinations/blog.yaml`:

```yaml
name: blog
label: The company blog
runs: server-queue
how: wordpress
settings:
  url: https://blog.example.com/      # where WordPress is installed
  user: editor-name                   # the WordPress user the application password belongs to
  secret: PUBLISH_WORDPRESS           # the key that holds the application password
```

Then list `blog` in a template's `destinations:`. Commit and push, as for any change to the workspace.

| Setting | Meaning |
| --- | --- |
| `url` | the site's address. Must be https, except for a WordPress on this computer (`http://localhost:8080/`), because the password goes with every request. |
| `user` | the WordPress user name |
| `secret` | the name of the key that holds the application password (on a server, a `PUBLISH_*` variable) |
| `unpublish` | what **Unpublish** does: `trash` (the default; WordPress keeps it in the trash for 30 days), `draft` (back to a draft) or `delete` (gone for good) |
| `rest_route` | `true` for a site whose permalinks are set to Plain (see below) |
| `tags` | tag names; a tag that does not exist yet is made |
| `categories` | category names; each must exist in WordPress already |
| `publish_now` | `true` to publish a post that is scheduled or private in WordPress now; otherwise a live republish keeps it scheduled, or private |

The publish's own `title`, `slug`, `description` (sent as the excerpt) and `draft` work as for other destinations.

## 4. Publish

Press **Publish…** in the web app, or run `dockitchen publish <doc> <step> --to blog`. Try it first with `--dry-run`:
it checks the settings and says what it would send, and sends nothing.

- **A draft by default.** The post is made with `status: draft`. The Publish box and `published.json` give its
  editor link (`wp-admin/post.php?post=<id>&action=edit`), where you can look it over in WordPress. A person makes it
  live with `--set draft=false`, or by publishing it live from the Publish box. An agent's publish goes up as its
  settings say too, unless `publish: agents_live: false` holds agents to drafts, and an agent may not publish a draft
  over a live post (see [Agents can publish live](../server/publishing.md#agents-can-publish-live)).
- **Images** in the document are uploaded to the media library (`/wp/v2/media`) and the post points at their
  WordPress addresses. Publishing again uploads only an image that changed.
- **Publishing again** changes the same post. If someone deleted it in WordPress, a new one is made and the result
  says so. DocKitchen reads the post's state in WordPress first: a draft publish over a post that is live there
  (`publish`, `future` or `private`) is refused rather than taking it off the site (with no question first), and a
  live publish over a scheduled or private post keeps it scheduled, or private, unless the publish says
  `publish_now: true`.
- **Two WordPress destinations** (two sites, or two accounts on one) each keep their own post of a document:
  publishing to one never changes the other's post, and needs no `site:` setting to tell them apart.
- **Unpublish** (the web app's **Unpublish…**, or `dockitchen unpublish <doc> --from blog`) moves the post to the
  trash, or does what `unpublish:` says. A post that DocKitchen published as a draft but someone made live in
  WordPress counts as live: with `publish: agents_live: false` an agent may not take it down, and a person at a
  terminal is asked first.

## When it fails

Every failure says what to check. The common ones:

- **"refused the login (401)"**: `user` is not the WordPress user name, or the secret does not hold an application
  password for that user (an account password does not work). If both are right, the web server may be dropping the
  `Authorization` header (some Apache and CGI setups do; your host can fix it), or application passwords are off.
- **"has no WordPress REST API at /wp-json/"**: most often the site's permalinks are set to Plain. Choose any other
  setting in **Settings > Permalinks**, or add `rest_route: true` to the destination file, which reaches the API as
  `?rest_route=/wp/v2/...`. Check too that `url` is where WordPress is installed (`https://example.com/blog/` if it
  is in a folder).
- **"answered with a web page, not the REST API's JSON"**: the REST API is turned off (a security plugin can do this)
  or `url` is not a WordPress site.
- **"may not make posts (403)"** or **"may not upload images (403)"**: the user's role is too low, or a security
  plugin or firewall blocked the request.
- **"is limiting requests"**: the host answered 429. DocKitchen waits and tries again when the host asks for a short
  wait; otherwise it says when to try again.
- **"a destination never follows a redirect"**: DocKitchen never follows a redirect. Use the address the site redirects to (often
  `https://` or `www.`) as `url`.

## Test it on your own computer

The tests in `tests/test_wordpress.py` replay recorded WordPress answers (`tests/tapes/wordpress/`) with
`dockitchen.testing.recorded`, with no network and no account; CI runs them. `tests/test_wordpress_docker.py` runs
the same steps against a real WordPress and MariaDB in Docker (`tests/docker/wordpress/compose.yaml`). It is skipped
unless you ask for it, and it pulls the `wordpress:6-apache`, `wordpress:cli` and `mariadb:11` images the first time.
With Docker running, from a clone of the DocKitchen repo:

```bash
DOCKITCHEN_E2E_DOCKER=1 uv run pytest -m docker_services tests/test_wordpress_docker.py
```

It starts the site on `127.0.0.1:8089` (set `DOCKITCHEN_E2E_WP_PORT` to change it), sets it up with WP-CLI, publishes
a draft with an image, updates it live, unpublishes it, checks a bad login and Plain permalinks, and takes the site
and its volumes down at the end.
