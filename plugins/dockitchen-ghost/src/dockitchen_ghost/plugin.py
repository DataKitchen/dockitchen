"""The `ghost` destination: publish a finished document to a Ghost site through the Ghost Admin API (Ghost 5).

Settings (the workspace's destination file, `how: ghost`, plus what the publish adds):
  url:    the Ghost site's address, as the integration screen shows it (https://blog.example.com, or
          https://<site>.ghost.io); not the API's address. https, except for a Ghost on this computer (localhost)
  secret: the NAME of the key that holds the Admin API key (`<id>:<secret>`, from Settings > Integrations), never the
          key itself. On a server it must start with PUBLISH_ (for example PUBLISH_GHOST_KEY)
  draft:  "false" publishes live; anything else, or nothing, makes a draft
  tags, description (Ghost's custom excerpt), slug, title: optional

What it sends, all through DocKitchen's destination base (dockitchen.publishers.service):
- a post: POST /ghost/api/admin/posts/?source=html, the document's HTML without its title, status draft unless the
  publish says draft: false. It never asks Ghost to email the post to members (no `newsletter`);
- each local image once: POST /ghost/api/admin/images/upload/, and the post points at the URL Ghost gives back;
- a republish changes the same post: GET it for its `updated_at` (Ghost refuses an update without the current one),
  then PUT. A draft publish over a post that is live in Ghost is refused rather than taking the post down, and a live
  republish of a scheduled post keeps it scheduled, and of one sent by email only (`sent`) keeps it off the site,
  unless the publish says `publish_now: true`;
- Unpublish: the post goes back to a draft (PUT status draft), so nothing is deleted. A post live in Ghost that
  DocKitchen recorded as a draft is taken down only as a live post would be (ServiceDestination.live_takedown).

A post id from published.json goes into a path only when it is a Ghost id (24 hexadecimal characters).

Auth: a short-lived token (HS256 JWT, 5 minutes, audience /admin/) signed with the Admin API key's secret, made with
the standard library, sent as `Authorization: Ghost <token>`. The key is read through dockitchen.keys.get_for (bound to
the site's host on a server). The destination base redacts the key, each half of it and the token from every
message and record.

The record: service Ghost, the post's id, status, slug, its editor URL (draft_url) and its live URL once published.

Keep it importable as a plain file too (plugin.yaml loads it by path): absolute imports only."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

try:
    from dockitchen.publishers.service import Client, Post, Remote, ServiceDestination
except ImportError:         # an older DocKitchen: say what to do instead of a bare ImportError
    raise ImportError("dockitchen-ghost needs DocKitchen 0.7 or later (the destination base); upgrade DocKitchen") \
        from None

KIND = "destination"
NAME = "ghost"
API = ">=1,<2"          # the DocKitchen plugin API versions this plugin supports
TAPES = Path(__file__).parent / "tapes"

ADMIN = "ghost/api/admin/"
POSTS = ADMIN + "posts/"
IMAGES = ADMIN + "images/upload/"
EDITOR = "ghost/#/editor/post/"
ACCEPT = {"Accept-Version": "v5.0"}
TOKEN_SECONDS = 300     # Ghost accepts a token for at most 5 minutes
LIVE = ("published", "scheduled", "sent")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
_ID = re.compile(r"[0-9a-f]{24}")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _json_b64(value: dict) -> str:
    return _b64(json.dumps(value, separators=(",", ":")).encode())


def split_key(key: str) -> tuple[str, bytes]:
    """The Admin API key `<id>:<secret>` as (id, the secret's bytes). ValueError, never naming the key, when it is not
    that shape."""
    kid, sep, secret = str(key or "").strip().partition(":")
    if not sep or not kid or not secret:
        raise ValueError("ghost: the key is not a Ghost Admin API key: it must be <id>:<secret>, as Ghost shows it "
                         "under Settings > Integrations (a Content API key will not do)")
    try:
        raw = bytes.fromhex(secret)
    except ValueError:
        raise ValueError("ghost: the Admin API key's secret (the part after the colon) must be hexadecimal; copy the "
                         "whole Admin API key from Settings > Integrations") from None
    return kid, raw


def admin_token(key: str, now: float | None = None) -> str:
    """A Ghost Admin API token: an HS256 JWT with `kid` the key's id, `aud` /admin/, valid for TOKEN_SECONDS."""
    kid, secret = split_key(key)
    iat = int(time.time() if now is None else now)
    signing = _json_b64({"alg": "HS256", "typ": "JWT", "kid": kid}) + "." + _json_b64(
        {"iat": iat, "exp": iat + TOKEN_SECONDS, "aud": "/admin/"})
    signature = hmac.new(secret, signing.encode("ascii"), hashlib.sha256).digest()
    return signing + "." + _b64(signature)


def _contract_key(canary: str) -> str:
    """For `dockitchen plugin check`'s publish against CONTRACT_TAPE: a key of the right shape built around the
    check's canary, so the check can tell if any of it lands in the record."""
    return "c0ffee" + canary.encode().hex() + ":" + hashlib.sha256(canary.encode()).hexdigest()


def _first(data, what: str) -> dict:
    """The one post (or image) in Ghost's `{"posts": [...]}` answer."""
    items = data.get(what) if isinstance(data, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise ValueError(f"ghost: Ghost's answer has no {what}")
    return items[0]


def _pid(record: dict) -> str:
    """The record's post id, when it is a Ghost id (24 hexadecimal characters): it goes into a request's path."""
    pid = str(record.get("id") or "")
    if not _ID.fullmatch(pid):
        raise ValueError(f"ghost: the publish record's post id {pid[:40]!r} is not a Ghost post id (24 hexadecimal "
                         f"characters)")
    return pid


def _flag(value) -> bool:
    return str(value).strip().lower() in ("true", "yes", "1") if value is not None else False


class GhostDestination(ServiceDestination):
    name = NAME
    service = "Ghost"
    refuses_draft_over_live = True      # `change` refuses a draft over a live post: nobody is asked first
    secret_required = True
    secret_help = "the name of the key that holds the Ghost Admin API key (<id>:<secret>), such as PUBLISH_GHOST_KEY"  # noqa: S105
    # The contract check (dockitchen plugin check) validates these and runs a dry run with them; with CONTRACT_TAPE it
    # also runs one real publish against that tape, with no network, the key made by CONTRACT_KEY.
    CONTRACT_SETTINGS = {"url": "https://ghost.example.com", "secret": "PUBLISH_GHOST_KEY"}
    CONTRACT_TAPE = TAPES / "contract.yaml"
    CONTRACT_KEY = staticmethod(_contract_key)

    def check(self, settings: dict) -> list[str]:
        url = settings.get("url")
        if not isinstance(url, str) or not urlsplit(url).hostname:
            return []                                   # the base already says url is missing or not an address
        u = urlsplit(url)
        problems = []
        if "/ghost/" in (u.path.rstrip("/") + "/"):
            problems.append(f"{NAME} url is the site's address (such as {u.scheme}://{u.hostname}), not the Admin "
                            f"API's: leave out /ghost/...")
        if u.scheme == "http" and u.hostname not in LOCAL_HOSTS:
            problems.append(f"{NAME} url must be https: the Admin API token would cross the network in the clear "
                            f"(http is allowed only for a Ghost on this computer, localhost)")
        if u.query or u.fragment:
            problems.append(f"{NAME} url takes no ?query or #fragment")
        return problems

    def auth_headers(self, secret: str, settings: dict) -> dict[str, str]:
        return {"Authorization": f"Ghost {admin_token(secret)}"}

    def describe(self, post: Post, settings: dict) -> str:
        how = "a draft" if post.draft else "a live post (no email to members)"
        return f"would publish {post.title or post.slug!r} to Ghost at {settings['url']} as {how}"

    # ---- the Admin API calls

    def _fields(self, post: Post) -> dict:
        fields = {"title": post.title, "slug": post.slug, "html": post.body_html,
                  "status": "draft" if post.draft else "published"}
        if post.tags:
            fields["tags"] = [{"name": t} for t in post.tags]
        if post.excerpt:
            fields["custom_excerpt"] = post.excerpt
        return fields

    def _remote(self, client: Client, p: dict) -> Remote:
        pid, status = str(p.get("id") or ""), str(p.get("status") or "")
        if not pid:
            raise ValueError("ghost: Ghost's answer has no post id")
        return Remote(id=pid, status=status, url=str(p.get("url") or "") if status in LIVE else "",
                      draft_url=client.url(EDITOR + pid))

    def _current(self, client: Client, pid: str) -> dict:
        """The post as Ghost has it now (for its updated_at); NotFound when it was deleted in Ghost."""
        return _first(client.json("GET", f"{POSTS}{pid}/", headers=ACCEPT), "posts")

    def create(self, client: Client, post: Post, settings: dict) -> Remote:
        data = client.json("POST", POSTS + "?source=html", {"posts": [self._fields(post)]}, headers=ACCEPT)
        return self._remote(client, _first(data, "posts"))

    def change(self, client: Client, record: dict, post: Post, settings: dict) -> Remote:
        pid = _pid(record)
        now = self._current(client, pid)
        if post.draft and now.get("status") in LIVE:
            raise ValueError(f"ghost: the post is {now.get('status')} on Ghost, and a draft publish would take it off "
                             f"the site. Publish it live (draft: false) to change the live post, or Unpublish it first")
        fields = {**self._fields(post), "updated_at": now.get("updated_at")}
        if now.get("status") == "scheduled" and not post.draft and not _flag(settings.get("publish_now")):
            fields["status"] = "scheduled"          # still scheduled: publish_now: true publishes it now
        if now.get("status") == "sent" and not post.draft and not _flag(settings.get("publish_now")):
            del fields["status"]        # sent by email only, not on the site: it stays so; publish_now puts it there
        data = client.json("PUT", f"{POSTS}{pid}/?source=html", {"posts": [fields]}, headers=ACCEPT)
        return self._remote(client, _first(data, "posts"))

    def take_down(self, client: Client, record: dict, settings: dict) -> Remote:
        pid = _pid(record)
        now = self._current(client, pid)
        if now.get("status") == "draft":
            return Remote(id=pid, status="draft", draft_url=client.url(EDITOR + pid))
        if now.get("status") in LIVE:
            self.live_takedown(record, str(now["status"]))
        body = {"posts": [{"status": "draft", "updated_at": now.get("updated_at")}]}
        return self._remote(client, _first(client.json("PUT", f"{POSTS}{pid}/", body, headers=ACCEPT), "posts"))

    def upload_image(self, client: Client, path: Path, data: bytes, content_type: str, settings: dict) -> str:
        answer = client.upload(IMAGES, path.name, data, content_type, fields={"purpose": "image", "ref": path.name})
        return str(_first(answer, "images").get("url") or "")


DESTINATION = GhostDestination
