"""The `wordpress` destination (0.7 P5): publish a document to a WordPress site through its REST API.

It is built on the destination base (publishers/service.py, 0.7 P3), so the secret is read through `keys.get_for`,
every request goes through `publishers.net.request` (no redirects; on a server, public addresses only), a 429 answer
is retried after the wait it asks for, and the secret is redacted from every error.

A destination file names it with `how: wordpress`:

    name: blog
    label: The company blog
    runs: server
    how: wordpress
    settings:
      url: https://blog.example.com/      # the site's address (where WordPress is installed)
      user: editor-name                   # the WordPress user name
      secret: PUBLISH_WORDPRESS           # the key that holds that user's application password

Settings:
- `url`: the site's address. https, or http only for a site on this computer (an application password is sent with
  every request, so it never goes over plain http to another machine).
- `user`: the WordPress user name the application password belongs to.
- `secret`: the name of the key (on a server, a `PUBLISH_*` environment variable) that holds an application password
  (Users > Profile > Application Passwords in WordPress), never the account's own password.
- `rest_route: true`: reach the REST API as `?rest_route=/wp/v2/...` instead of `/wp-json/wp/v2/...`, for a site whose
  permalinks are set to Plain.
- `unpublish`: what Unpublish does: `trash` (the default: the post goes to WordPress's trash), `draft` (back to a
  draft) or `delete` (deleted for good, with no trash).
- `tags` (names; a missing one is made) and `categories` (names; each must exist).
- The publish's own `title`, `slug`, `description` (the excerpt) and `draft`.

What it sends:
- each local image in the document: `POST /wp/v2/media` (multipart, field `file`); the document then points at the
  image's `source_url`;
- a new post: `POST /wp/v2/posts` with `status: draft` (or `publish` when the publish says `draft: false`), `title`,
  `slug`, `content` (the document's HTML without its title), `excerpt`, `tags` and `categories`;
- a republish: `GET /wp/v2/posts/<id>?context=edit` for the post's state in WordPress, then `POST /wp/v2/posts/<id>`
  with the same, over the post published.json names; a post deleted in WordPress is made again. A draft publish over
  a post that is live in WordPress (`publish`, `future` or `private`) is refused rather than taking it off the site,
  and a live republish of a scheduled post (`future`) keeps it scheduled, and of a private one keeps it private, unless
  the publish says `publish_now: true`;
- Unpublish: the same GET, then `DELETE /wp/v2/posts/<id>` (to the trash), `DELETE ...?force=true` (deleted), or
  `POST /wp/v2/posts/<id>` with `status: draft`. A post live in WordPress that DocKitchen recorded as a draft is taken
  down only as a live post would be (ServiceDestination.live_takedown).

A post id from published.json goes into a path only when it is all digits.

The record names the post's id, its status, its editor URL (`wp-admin/post.php?post=<id>&action=edit`) as the
draft URL, and its address once it is live.

A bad login, a site with no REST API and a permalink problem each fail with what to check, not only a status code."""
from __future__ import annotations

import base64
import html
import ipaddress
import re
from urllib.parse import quote, urlsplit

from . import net
from .service import Client, NotFound, Post, Remote, ServiceDestination, ServiceError

__all__ = ["DESTINATION", "WordPressDestination"]

UNPUBLISH = ("trash", "draft", "delete")
LIVE = ("publish", "future", "private")      # WordPress's states of a post that is on the site, or will be
_ID = re.compile(r"[0-9]{1,20}")

# One real publish of the contract document (`dockitchen plugin check wordpress`, testing/contract.py): a draft, no
# images, no tags. The Authorization header is not matched: the check sets the secret to a random canary.
CONTRACT_TAPE = [
    {"request": {"method": "POST", "url": "https://blog.example.com/wp-json/wp/v2/posts",
                 "json": {"title": "Contract check", "slug": "contract-check", "status": "draft",
                          "content": "<p>One paragraph of text for the step to look at.</p>\n"}},
     "response": {"status": 201, "json": {"id": 41, "status": "draft", "slug": "contract-check",
                                          "link": "https://blog.example.com/?p=41"}}},
]


def _local(host: str) -> bool:
    """Is `host` this computer (localhost, or a loopback address)?"""
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _flag(value) -> bool:
    from dockitchen import live_gate
    return live_gate.flag(value) is True


def _names(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value or "").split(",") if v.strip()]


def _pid(record: dict) -> str:
    """The record's post id, when it is a WordPress post id (digits only): it goes into a request's path."""
    pid = str(record.get("id") or "")
    if not _ID.fullmatch(pid):
        raise ValueError(f"wordpress: the publish record's post id {pid[:40]!r} is not a WordPress post id (digits "
                         f"only)")
    return pid


class WordPressDestination(ServiceDestination):
    name = "wordpress"
    service = "WordPress"
    refuses_draft_over_live = True      # `change` refuses a draft over a live post: nobody is asked first
    secret_required = True
    secret_help = "the name of the key that holds the user's application password (on a server, a PUBLISH_* variable)"  # noqa: S105
    CONTRACT_SETTINGS = {"url": "https://blog.example.com/", "user": "dockitchen", "secret": "PUBLISH_WORDPRESS"}
    CONTRACT_TAPE = CONTRACT_TAPE

    # ---- settings

    def check(self, settings: dict) -> list[str]:
        problems = []
        user = settings.get("user")
        if not isinstance(user, str) or not user.strip():
            problems.append("wordpress needs user: the WordPress user name the application password belongs to")
        elif ":" in user:
            problems.append("wordpress user must be a WordPress user name (no ':')")
        url = settings.get("url")
        if isinstance(url, str) and urlsplit(url).scheme == "http" and not _local(urlsplit(url).hostname or ""):
            problems.append("wordpress url must be https: an application password goes with every request, so plain "
                            "http is allowed only for a site on this computer")
        how = str(settings.get("unpublish") or "trash")
        if how not in UNPUBLISH:
            problems.append(f"wordpress unpublish must be one of {', '.join(UNPUBLISH)}, not {how!r}")
        return problems

    def auth_headers(self, secret: str, settings: dict) -> dict[str, str]:
        pair = f"{str(settings.get('user') or '').strip()}:{secret}".encode()
        return {"Authorization": "Basic " + base64.b64encode(pair).decode()}

    def describe(self, post: Post, settings: dict) -> str:
        how = "a draft" if post.draft else "a live post"
        return (f"would publish {post.title or post.slug!r} to WordPress at {net.shown(settings['url'])} as {how}, "
                f"as user {settings.get('user')}")

    # ---- addresses

    @staticmethod
    def _path(route: str, settings: dict, query: str = "") -> str:
        """The REST route `route` (`posts/5`) on the site: `wp-json/wp/v2/posts/5?q`, or `?rest_route=/wp/v2/posts/5&q`
        for a site with Plain permalinks (`rest_route: true`)."""
        if _flag(settings.get("rest_route")):
            return f"?rest_route=/wp/v2/{route}" + (f"&{query}" if query else "")
        return f"wp-json/wp/v2/{route}" + (f"?{query}" if query else "")

    @staticmethod
    def _admin(client: Client, page: str) -> str:
        return client.url("wp-admin/" + page)

    def _edit_url(self, client: Client, pid) -> str:
        return self._admin(client, f"post.php?post={pid}&action=edit")

    # ---- calls, with WordPress's failures told in words

    def _explain(self, e: ServiceError, settings: dict, what: str) -> ServiceError:
        """`e` told as what to check: a bad login, no REST API, a permalink problem, a missing permission. A 404 the
        REST API itself answered (a post that is gone) is kept as it is."""
        site = net.shown(str(settings.get("url") or ""))
        said = f" (WordPress said: {e.detail})" if e.detail else ""
        if isinstance(e, NotFound) and e.detail:
            return e
        if e.status == 404:
            if _flag(settings.get("rest_route")):
                msg = (f"wordpress: {site} has no WordPress REST API at ?rest_route=/wp/v2/ (it answered 404 with a "
                       f"web page): check that url is the WordPress site's address")
            else:
                msg = (f"wordpress: {site} has no WordPress REST API at /wp-json/ (it answered 404 with a web page, not "
                       f"the API's JSON). Most often the site's permalinks are set to Plain: choose any other setting "
                       f"in Settings > Permalinks, or add rest_route: true to the destination file. Check too that url "
                       f"is the WordPress site's address")
            return ServiceError(msg, 404)
        if 200 <= e.status < 300:
            return ServiceError(f"wordpress: {site} answered {what} with a web page, not the REST API's JSON: the REST "
                                f"API may be turned off (a security plugin can do that), or url is not the WordPress "
                                f"site's address", e.status)
        if e.status == 401:
            return ServiceError(f"wordpress: {site} refused the login (401){said}. Check that user is the WordPress "
                                f"user name and that the key {settings.get('secret')} holds an application password "
                                f"for that user (Users > Profile > Application Passwords), not the account's own "
                                f"password. If both are right, the web server may be dropping the Authorization "
                                f"header, or application passwords are turned off", 401, e.detail)
        if e.status == 403:
            why = said or " (a security plugin or firewall may have blocked the request)"
            return ServiceError(f"wordpress: user {settings.get('user')} may not {what} on {site} (403){why}. Posts "
                                f"need the Author role or higher, and images the right to upload files", 403, e.detail)
        if e.status == 400 and e.detail:
            return ServiceError(f"wordpress: {site} would not {what}: {e.detail}", 400, e.detail)
        return e

    def _call(self, client: Client, method: str, route: str, settings: dict, body=None, query: str = "",
              what: str = "change posts"):
        try:
            return client.json(method, self._path(route, settings, query), body)
        except ServiceError as e:
            raise self._explain(e, settings, what) from None

    # ---- the hooks the base calls

    def upload_image(self, client: Client, path, data: bytes, content_type: str, settings: dict) -> str:
        try:
            got = client.upload(self._path("media", settings), path.name, data, content_type)
        except ServiceError as e:
            raise self._explain(e, settings, "upload images") from None
        url = got.get("source_url") if isinstance(got, dict) else None
        if not isinstance(url, str) or not url:
            raise ServiceError(f"wordpress: {net.shown(settings['url'])} took image {path.name} but gave no "
                               f"source_url for it", 0)
        return url

    def _terms(self, client: Client, taxonomy: str, names: list[str], settings: dict, make: bool) -> list[int]:
        """The ids of the tags or categories named, found by search; a missing tag is made, a missing category is an
        error (making one needs more than an author's rights)."""
        ids = []
        for name in names:
            found = self._call(client, "GET", taxonomy, settings, query=f"search={quote(name)}&per_page=100",
                               what=f"read {taxonomy}")
            match = next((t for t in found if isinstance(t, dict) and html.unescape(str(t.get("name", ""))).lower()
                          == name.lower()), None) if isinstance(found, list) else None
            if match is None and not make:
                raise ValueError(f"wordpress: {net.shown(settings['url'])} has no category {name!r}: make it in "
                                 f"WordPress first, or take it out of categories")
            if match is None:
                match = self._call(client, "POST", taxonomy, settings, {"name": name}, what="make tags")
            ids.append(int(match["id"]))
        return ids

    def _body(self, client: Client, post: Post, settings: dict) -> dict:
        body = {"title": post.title, "slug": post.slug, "status": "draft" if post.draft else "publish",
                "content": post.body_html}
        if post.excerpt:
            body["excerpt"] = post.excerpt
        if post.tags:
            body["tags"] = self._terms(client, "tags", post.tags, settings, make=True)
        cats = _names(settings.get("categories"))
        if cats:
            body["categories"] = self._terms(client, "categories", cats, settings, make=False)
        return body

    def _remote(self, client: Client, data) -> Remote:
        if not isinstance(data, dict) or "id" not in data:
            raise ServiceError("wordpress: the answer had no post id", 0)
        status = str(data.get("status") or "")
        return Remote(id=str(data["id"]), url=str(data.get("link") or "") if status == "publish" else "",
                      draft_url=self._edit_url(client, data["id"]), status=status)

    def create(self, client: Client, post: Post, settings: dict) -> Remote:
        body = self._body(client, post, settings)
        try:
            data = client.json("POST", self._path("posts", settings), body)
        except NotFound as e:
            if e.detail:            # the REST API answered, but making a post: a 404 is never a post that is gone
                raise ServiceError(f"wordpress: {net.shown(settings['url'])} has a REST API but no posts route "
                                   f"(/wp/v2/posts): {e.detail}. A plugin may have removed it", 404, e.detail) from None
            raise self._explain(e, settings, "make posts") from None
        except ServiceError as e:
            raise self._explain(e, settings, "make posts") from None
        return self._remote(client, data)

    def _current(self, client: Client, pid: str, settings: dict) -> dict:
        """The post as WordPress has it now; NotFound when it was deleted there."""
        data = self._call(client, "GET", f"posts/{pid}", settings, query="context=edit", what="read posts")
        if not isinstance(data, dict):
            raise ServiceError("wordpress: the answer had no post", 0)
        return data

    def change(self, client: Client, record: dict, post: Post, settings: dict) -> Remote:
        pid = _pid(record)
        state = str(self._current(client, pid, settings).get("status") or "")
        if post.draft and state in LIVE:
            raise ValueError(f"wordpress: the post is {state} on WordPress, and a draft publish would take it off the "
                             f"site. Publish it live (draft: false) to change the live post, or Unpublish it first")
        body = self._body(client, post, settings)
        if state in ("future", "private") and not post.draft and not _flag(settings.get("publish_now")):
            body["status"] = state      # still scheduled, still private: publish_now: true makes it public now
        return self._remote(client, self._call(client, "POST", f"posts/{pid}", settings, body, what="change posts"))

    def take_down(self, client: Client, record: dict, settings: dict) -> Remote:
        pid = _pid(record)
        how = str(settings.get("unpublish") or "trash")
        state = str(self._current(client, pid, settings).get("status") or "")
        if state in LIVE:
            self.live_takedown(record, state)
        if how == "draft":
            if state == "draft":
                return Remote(id=pid, status="draft", draft_url=self._edit_url(client, pid))
            data = self._call(client, "POST", f"posts/{pid}", settings, {"status": "draft"}, what="change posts")
            return Remote(id=pid, status=str(data.get("status") or "draft"), draft_url=self._edit_url(client, pid))
        if how == "delete":
            self._call(client, "DELETE", f"posts/{pid}", settings, query="force=true", what="delete posts")
            return Remote(id=pid, status="deleted", extra={"note": "deleted from WordPress for good"})
        if state != "trash":
            try:
                self._call(client, "DELETE", f"posts/{pid}", settings, what="delete posts")
            except ServiceError as e:
                if e.status != 410:         # rest_already_trashed: it is in the trash already
                    raise
        return Remote(id=pid, status="trash", draft_url=self._admin(client, "edit.php?post_status=trash"),
                      extra={"note": "moved to WordPress's trash, where it can be restored for 30 days"})


DESTINATION = WordPressDestination
