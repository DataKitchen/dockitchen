"""The destination base (0.7 P3): what every destination that sends a document to a web service shares.

Destinations are two layers (the packs spec's Review 2). The **publisher** is code: a built-in, or a class in an
installed package (`dockitchen-ghost`), that knows one service's API. The **destination file** is workspace content:
`destinations/<name>.yaml` names the publisher (`how: ghost`) and holds the settings (the site's `url`, the name of
the `secret`). Each destination file keeps its own post of a document (`key`), so two of them on one publisher need
no `site:` to tell them apart. A pack names destination files, never publishers.

A publisher subclasses `ServiceDestination` and writes only what is particular to its service:

- `create(client, post, settings) -> Remote`: make the post (a draft unless `post.draft` is False);
- `change(client, record, post, settings) -> Remote`: optional, change the post `record` names (`record["id"]`);
- `take_down(client, record, settings) -> Remote`: optional, take it off the live site (back to a draft, or deleted);
- `upload_image(client, path, data, content_type, settings) -> str`: optional, upload one image and return its URL;
- `auth_headers(secret, settings) -> dict`: how the secret goes on a request (default `Authorization: Bearer ...`);
- `check(settings) -> list[str]`: more problems for `validate`, beyond the base's `url` and `secret` checks.

The base gives it the destination interface (`validate`, `preview`, `publish`, `update`, `unpublish`,
`can_unpublish`) and, on the way:

- **secrets** through `dockitchen.keys.get_for(name, url)`: the `secret` setting names a key, never holds one; on a
  server it must be a `PUBLISH_*` variable, and a secret bound to a host (`publish.secrets`) only goes there;
- **HTTP** through `publishers.net.request`: no redirects, and on a server only public addresses. A `Client` sends
  every request to the destination's own host; it refuses to put the secret on a request to any other scheme, host
  or port;
- **images**: each local image in the document is read from the document's folder (never outside it), uploaded once
  through `upload_image`, and its address in the HTML and Markdown replaced by the service's URL. A republish reuses
  an upload whose bytes did not change (`uploads` in the record);
- **a draft record**: the publish's record names the service, the post's id, its draft (editor) URL and live URL,
  its status and whether it is a draft; the engine keeps it in published.json with the publish step, so a republish
  updates that post (`update`) and Unpublish takes it down (`unpublish`);
- **rate limits**: a 429 answer (or a 503 with Retry-After) is retried after the wait the service asks for, up to
  `RETRIES` times, when that wait is at most `MAX_WAIT` seconds; otherwise the publish fails and says when to try;
- **redacted errors**: every message the base raises, and every error a hook raises, has the secret (and each half of
  an `<id>:<secret>` key, such as Ghost's), the Authorization header's value and the URL's user part and query
  replaced by `***`; a record never holds them either.

Draft by default: a publish makes a draft unless its settings say `draft: false`. Since 0.6.5 an agent's publish goes
up as its settings say too, unless `publish: agents_live: false` holds agents to drafts, and an agent may not publish
a draft over a live post (live_gate.py). A destination file may say `draft: false` to make live the default.

A send with no post to keep (a webhook) returns a `Remote` with no `id`: its record is only `Remote.extra`, nothing
goes in published.json, and there is nothing to update or take down."""
from __future__ import annotations

import email.utils
import hashlib
import http.client
import json as _json
import mimetypes
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dockitchen.keys import PUBLISH_PREFIX

from dockitchen.unpublish import Refused

from . import net
from .base import PublishResult, html_of, markdown_of, slug_of, title_of

__all__ = ["Client", "Post", "Remote", "ServiceDestination", "ServiceError", "NotFound"]

RETRIES = 3             # tries after the first, for an answer that asks to wait (429, or 503 with Retry-After)
MAX_WAIT = 30           # the longest wait (seconds) a publish sits through; a longer one fails with when to try
MAX_IMAGE = 20 << 20    # the largest image a publish uploads (20 MiB)
DETAIL = 300            # the most of a service's own error message a failure shows
RECORD_KEYS = ("service", "id", "slug", "status", "draft", "url", "draft_url", "uploads", "note")
SLEEP = time.sleep      # tests replace it


class ServiceError(ValueError):
    """A service answered with a failure (a status that is not 2xx). `status` and `detail` (its own message,
    redacted) are kept so a hook can tell one failure from another."""

    def __init__(self, message: str, status: int = 0, detail: str = ""):
        super().__init__(message)
        self.status = status
        self.detail = detail


class NotFound(ServiceError):
    """The service answered 404: the post a record names is gone (deleted in the service)."""


@dataclass
class Post:
    """What to publish, made once by the base from the document and the settings."""
    title: str
    slug: str
    html: str                   # the whole document as HTML, images at their uploaded URLs
    body_html: str              # the same without the title: for a service that takes the title separately
    markdown: str               # the whole document as Markdown, images at their uploaded URLs
    draft: bool                 # True: make or keep a draft; False: publish live
    excerpt: str = ""           # the `description` setting
    tags: list[str] = field(default_factory=list)
    date: str = ""
    author: str = ""
    images: dict[str, str] = field(default_factory=dict)   # {the document's image path: its URL in the service}


@dataclass
class Remote:
    """What the service says about the post after a call."""
    id: str = ""                # its id in the service: what change and take_down need. Empty: nothing to keep
    url: str = ""               # its public address (when it is live)
    draft_url: str = ""         # where a person opens it in the service's editor
    status: str = ""            # the service's word for its state: draft, published, scheduled, deleted, ...
    extra: dict = field(default_factory=dict)      # more for the record (never a secret)


PART_MIN = 8      # the shortest half of an `id:secret` key that is hidden on its own (shorter would hide common words)


def key_parts(value: str) -> list[str]:
    """Each half of an `<id>:<secret>` key (Ghost's Admin API key, say), so a message or record that shows only one
    half hides it too; [] for a key with no colon. A half shorter than PART_MIN is left to the whole key's redaction."""
    left, sep, right = str(value or "").partition(":")
    if not sep:
        return []
    return [p for p in (left.strip(), right.strip()) if len(p) >= PART_MIN]


def _redactor(values: list[str]):
    secrets = sorted({v for v in values if v and len(v) >= 4}, key=len, reverse=True)

    def redact(text: Any) -> str:
        out = str(text)
        for v in secrets:
            out = out.replace(v, "***")
        return out
    return redact


def _wait_of(resp: net.Response, attempt: int) -> float | None:
    """How long the service asks to wait before trying again (Retry-After as seconds or a date), else a backoff of
    1, 2, 4 ... seconds for a 429 with no Retry-After; None for any other answer."""
    after = resp.headers.get("retry-after")
    if resp.status not in (429, 503) or (resp.status == 503 and not after):
        return None
    if after:
        after = after.strip()
        if after.isdigit():
            return float(after)
        try:
            when = email.utils.parsedate_to_datetime(after)
            return max(0.0, when.timestamp() - time.time())
        except (TypeError, ValueError):
            pass
    return float(2 ** attempt)


def _detail(body: bytes) -> str:
    """A service's own message from a JSON error body (`message`, `error`, `errors[0].message`, ...), else ''."""
    try:
        data = _json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return ""
    for _ in range(3):
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            for k in ("message", "error_description", "detail", "error", "errors", "context"):
                v = data.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
                if isinstance(v, (dict, list)) and v:
                    data = v
                    break
            else:
                return ""
    return ""


class Client:
    """HTTP to one service for one publish: the destination's base URL, its secret (read once through
    `keys.get_for`), its auth headers, retries for rate limits, and redaction of every message.

    `request(method, path)` joins `path` to the base URL (an absolute URL must have the base URL's scheme, host and
    port, or pass `auth=False` to send it without the secret). It returns the `net.Response` of a 2xx answer, raises
    `NotFound` for a 404 and `ServiceError` for any other failure, and ValueError for a refused or failed connection,
    every message redacted.

    `auth` (a function with no arguments that returns the auth headers) is called again for every request, so a
    short-lived token (Ghost's lasts 5 minutes) never runs out partway through a publish; each value it returns is
    redacted too."""

    def __init__(self, name: str, base_url: str, headers: dict[str, str] | None = None,
                 secrets: list[str] | None = None, timeout: float = net.TIMEOUT, auth=None):
        self.name = name
        self.base_url = base_url
        self.host = net.host_of(base_url)
        self.headers = dict(headers or {})
        self._auth = auth
        u = urlsplit(base_url)
        self._hidden = [*(secrets or []), *self.headers.values(), u.username or "", u.password or "", u.query or "",
                        u.fragment or ""]
        self.timeout = timeout

    def redact(self, text: Any) -> str:
        """`text` with every secret, every auth header value made so far and the URL's user part and query as ***."""
        return _redactor(self._hidden)(text)

    def auth_headers(self) -> dict[str, str]:
        """The headers that carry the secret, made now (a fresh token for each request)."""
        if self._auth is None:
            return dict(self.headers)
        fresh = dict(self._auth() or {})
        self._hidden.extend(v for v in fresh.values() if v not in self._hidden)
        return {**self.headers, **fresh}

    @staticmethod
    def _origin(url: str) -> tuple[str, str, int | None]:
        """(scheme, host, port) of `url`, the port filled in from the scheme."""
        u = urlsplit(url)
        try:
            port = u.port
        except ValueError:
            port = -1
        default = {"https": 443, "http": 80}.get(u.scheme.lower())
        return u.scheme.lower(), net.host_of(url), port if port is not None else default

    def url(self, path: str = "") -> str:
        """`path` on the base URL: '' is the base URL itself; an absolute http(s) URL is used as it is."""
        if "://" in path:
            return path
        if not path:
            return self.base_url
        base = self.base_url.split("?", 1)[0].split("#", 1)[0]
        return base.rstrip("/") + "/" + path.lstrip("/")

    def request(self, method: str, path: str = "", *, data: bytes | None = None, json: Any = None,
                headers: dict[str, str] | None = None, auth: bool = True) -> net.Response:
        url = self.url(path)
        if auth and self._origin(url) != self._origin(self.base_url):
            raise ValueError(f"{self.name} refused: the secret goes only to {net.shown(self.base_url)} (its scheme, "
                             f"host and port), not to {net.shown(url) or 'an address with no host'}")
        sent = {**(self.auth_headers() if auth else {}), **(headers or {})}
        if json is not None:
            data = _json.dumps(json).encode()
            sent.setdefault("Content-Type", "application/json")
        sent.setdefault("Accept", "application/json")
        attempt = 0
        while True:
            try:
                resp = net.request(method, url, data=data, headers=sent, timeout=self.timeout)
            except net.Refused as e:
                raise ValueError(self.redact(f"{self.name} refused: {e}")) from None
            except (OSError, http.client.HTTPException) as e:
                raise ValueError(self.redact(f"{self.name} {net.shown(url)} failed: {net.safe_reason(e, url)}")) \
                    from None
            wait = _wait_of(resp, attempt)
            if wait is None or 200 <= resp.status < 300:
                break
            if wait > MAX_WAIT or attempt >= RETRIES:
                secs = int(wait + 0.999)
                raise ServiceError(f"{self.name} {net.shown(url)} is limiting requests (answered {resp.status}); "
                                   f"try again in about {secs} second{'s' if secs != 1 else ''}", resp.status)
            SLEEP(wait)
            attempt += 1
        if 200 <= resp.status < 300:
            return resp
        detail = self.redact(_detail(resp.body))[:DETAIL]
        msg = f"{self.name} {net.shown(url)} answered {resp.status}" + (f": {detail}" if detail else "")
        raise (NotFound if resp.status == 404 else ServiceError)(msg, resp.status, detail)

    def json(self, method: str, path: str = "", body: Any = None, **kw) -> Any:
        """`request` with a JSON body (when `body` is not None), and the answer's JSON ({} for an empty body)."""
        resp = self.request(method, path, json=body, **kw)
        if not resp.body.strip():
            return {}
        try:
            return _json.loads(resp.body.decode("utf-8"))
        except ValueError:
            raise ServiceError(f"{self.name} {net.shown(self.url(path))} answered {resp.status} with a body that is "
                               f"not JSON", resp.status) from None

    def upload(self, path: str, filename: str, data: bytes, content_type: str, field_name: str = "file",
               fields: dict[str, str] | None = None) -> Any:
        """POST one file as multipart/form-data (with `fields` beside it) and return the answer's JSON."""
        boundary = "dockitchen-" + uuid.uuid4().hex
        safe = filename.replace('"', "").replace("\r", "").replace("\n", "")
        parts = []
        for k, v in (fields or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{safe}"\r\n'
                     f"Content-Type: {content_type}\r\n\r\n".encode() + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        resp = self.request("POST", path, data=b"".join(parts),
                            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            return _json.loads(resp.body.decode("utf-8")) if resp.body.strip() else {}
        except ValueError:
            return {}


def _tags(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(t).strip() for t in value if str(t).strip()]
    return [t.strip() for t in str(value or "").split(",") if t.strip()]


def _flag(value) -> bool | None:
    from dockitchen import live_gate
    return live_gate.flag(value)


class ServiceDestination:
    """The base for a destination that publishes to a web service (module docstring). Subclass it, set `name` and
    `service`, and write `create` (and, where the service allows, `change`, `take_down` and `upload_image`)."""

    name = "service"
    service = "the service"         # what messages and the record call it ("Ghost", "WordPress")
    drafts = True                   # it holds drafts (live_gate.py): a post is a draft unless `draft: false`
    refuses_draft_over_live = False     # True: `change` always refuses a draft over a live post, so nobody is asked
    secret_required = False         # True: `secret` must be set
    secret_help = "the name of the key that holds the service's token"  # noqa: S105 (help text)
    local_images: str | None = None   # "upload" (the default when upload_image is written), "keep" or "refuse"
    CONTRACT_SETTINGS = {"url": "https://example.com/"}

    # ---- what a subclass writes

    def check(self, settings: dict) -> list[str]:
        """More problems with the settings, beyond `url` and `secret`."""
        return []

    def auth_headers(self, secret: str, settings: dict) -> dict[str, str]:
        """The headers that carry the secret. Every value returned is redacted from messages."""
        return {"Authorization": f"Bearer {secret}"}

    def create(self, client: Client, post: Post, settings: dict) -> Remote:
        raise NotImplementedError(f"{type(self).__name__} has no create()")

    def change(self, client: Client, record: dict, post: Post, settings: dict) -> Remote:
        raise NotImplementedError

    def take_down(self, client: Client, record: dict, settings: dict) -> Remote:
        raise NotImplementedError

    def upload_image(self, client: Client, path: Path, data: bytes, content_type: str, settings: dict) -> str:
        raise NotImplementedError

    def describe(self, post: Post, settings: dict) -> str:
        """One line for the preview."""
        how = "a draft" if post.draft else "a live post"
        return f"would publish {post.title or post.slug!r} to {self.service} at {net.shown(settings['url'])} as {how}"

    # ---- what the base gives

    def _has(self, hook: str) -> bool:
        return getattr(type(self), hook) is not getattr(ServiceDestination, hook)

    def _image_rule(self) -> str:
        return self.local_images or ("upload" if self._has("upload_image") else "refuse")

    def validate(self, settings: dict) -> list[str]:
        problems = []
        url = settings.get("url")
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
            problems.append(f"{self.name} needs url: an http or https address")
        secret = settings.get("secret")
        if secret is None and self.secret_required:
            problems.append(f"{self.name} needs secret: {self.secret_help}")
        elif secret is not None and (not isinstance(secret, str) or not secret):
            problems.append(f"{self.name} secret must be the name of a key (an environment variable or keychain "
                            f"entry)")
        elif secret and net.on_server() and not secret.startswith(PUBLISH_PREFIX):
            # a destination file is workspace content: on a server it may name only a PUBLISH_* variable, never a model
            # key or anything else the server holds, and never a keychain entry
            problems.append(f"{self.name} secret {secret} is refused on a server: name an environment variable that "
                            f"starts with {PUBLISH_PREFIX}")
        if secret and not problems:
            try:
                net.check_secret_host(secret, url)      # seen in the Publish box's check, before any job
            except ValueError as e:
                problems.append(f"{self.name} {e}")
        return problems + list(self.check(settings) or [])

    def _refuse_bad(self, settings: dict) -> None:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))

    def is_draft(self, settings: dict) -> bool:
        """Draft unless the settings say `draft: false`. A destination that holds no drafts (`drafts = False`, a
        webhook) never makes one: what it sends goes out live."""
        if not self.drafts:
            return False
        return _flag(settings.get("draft")) is not False

    def client(self, settings: dict) -> Client:
        """A Client for this publish: the secret read through `keys.get_for` (bound to the URL's host)."""
        url = settings["url"]
        name = settings.get("secret")
        headers, values = {}, []
        if name:
            from dockitchen import keys
            value = keys.get_for(name, url)      # bound to a host? a server never reads the keychain
            if not value:
                raise ValueError(f"{self.name} secret {name} is not set (environment variable or keychain entry)")
            values.append(value)
            values.extend(key_parts(value))
            headers = dict(self.auth_headers(value, settings) or {})     # made once now, so a bad key fails here
            return Client(self.name, url, headers, values, auth=lambda: self.auth_headers(value, settings))
        return Client(self.name, url, headers, values)

    def _images(self, client: Client | None, doc, settings: dict, before: dict | None) -> tuple[dict, dict]:
        """({image path in the document: its URL}, {path: {sha256, url}} for the record), uploading what changed.
        With `client` None (a preview) nothing is read or sent: the paths map to themselves."""
        rule = self._image_rule()
        mapping, uploads = {}, {}
        root = Path(str(settings.get("doc_root") or ".")).resolve()
        for e in getattr(doc, "elements", []) or []:
            if getattr(e, "kind", "") != "image" or not getattr(e, "image", None):
                continue
            src = str(e.image.path or "")
            if not src or src in mapping or src.startswith(("https://", "http://", "data:")):
                continue
            if rule == "keep":
                continue
            if rule == "refuse":
                raise ValueError(f"{self.name}: {self.service} takes no image uploads here, so {src} must be at a "
                                 f"public https address")
            path = (root / src).resolve()
            if not path.is_relative_to(root):
                raise ValueError(f"{self.name}: image {src} is outside the document's folder")
            if client is None:
                mapping[src] = src
                continue
            if not path.is_file():
                raise ValueError(f"{self.name}: image {src} is not there")
            data = path.read_bytes()
            if len(data) > MAX_IMAGE:
                raise ValueError(f"{self.name}: image {src} is larger than {MAX_IMAGE >> 20} MiB")
            ctype = mimetypes.guess_type(path.name)[0] or ""
            if not ctype.startswith("image/"):
                raise ValueError(f"{self.name}: {src} is not an image file this destination uploads")
            sha = hashlib.sha256(data).hexdigest()
            old = (before or {}).get(src)
            if isinstance(old, dict) and old.get("sha256") == sha and str(old.get("url", "")).startswith("http"):
                url = old["url"]
            else:
                url = self.upload_image(client, path, data, ctype, settings)
                if not isinstance(url, str) or not url.startswith(("https://", "http://")):
                    raise ValueError(f"{self.name}: {self.service} gave no address for image {src}")
            mapping[src] = url
            uploads[src] = {"sha256": sha, "url": url}
        return mapping, uploads

    def post(self, doc, settings: dict, images: dict | None = None) -> Post:
        """The Post for `doc`: title, slug, HTML and Markdown (images at `images`), tags, draft."""
        images = images or {}
        md = markdown_of(doc)
        for src, url in images.items():
            md = md.replace(f"]({src})", f"]({url})").replace(f"]({src} ", f"]({url} ")
        elements = list(getattr(doc, "elements", []) or [])
        first_title = next((e for e in elements if getattr(e, "kind", "") == "title"), None)
        body = type("Body", (), {"elements": [e for e in elements if e is not first_title]})()
        return Post(title=str(settings.get("title") or title_of(doc)), slug=slug_of(doc, settings),
                    html=html_of(doc, images), body_html=html_of(body, images), markdown=md,
                    draft=self.is_draft(settings), excerpt=str(settings.get("description") or ""),
                    tags=_tags(settings.get("tags")), date=str(settings.get("date") or ""),
                    author=str(settings.get("author") or ""), images=dict(images))

    def preview(self, doc, settings: dict) -> str:
        self._refuse_bad(settings)
        mapping, _ = self._images(None, doc, settings, None)
        line = self.describe(self.post(doc, settings, mapping), settings)
        if settings.get("secret"):
            line += f", with the key {settings['secret']}"
        if mapping:
            line += f"; uploads {len(mapping)} image{'s' if len(mapping) != 1 else ''}"
        return line

    def _record(self, remote: Remote, post: Post, uploads: dict, client: Client, note: str = "") -> dict:
        if not remote.id:
            rec = dict(remote.extra)
        else:
            rec = {"service": self.service, "id": str(remote.id), "status": remote.status or (
                "draft" if post.draft else "published"), "draft": post.draft, "slug": post.slug, **remote.extra}
            for k, v in (("url", remote.url), ("draft_url", remote.draft_url), ("uploads", uploads), ("note", note)):
                if v:
                    rec[k] = v
        return _scrub(rec, client.redact)

    def _guard(self, client: Client | None, fn):
        """Run a hook; any error comes back as a ValueError with the secret redacted."""
        redact = client.redact if client is not None else str
        try:
            return fn()
        except ServiceError as e:       # its type kept (NotFound decides an update), its message redacted
            e.args = (redact(str(e)),)
            e.detail = redact(e.detail)
            raise
        except NotImplementedError as e:
            raise ValueError(f"{self.name}: {e or 'a hook is not written'}") from None
        except Refused as e:            # a takedown refused (live_takedown): kept a Refused, so the command exits 2
            e.args = (redact(str(e)),)
            raise
        except ValueError as e:
            raise ValueError(redact(str(e))) from None
        except Exception as e:  # noqa: BLE001 - a hook's failure is a failed publish, never a traceback with a secret
            raise ValueError(redact(f"{self.name}: {type(e).__name__}: {e}")) from None

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        return self._send(doc, settings, None, dry_run)

    def update(self, doc, settings: dict, record: dict, dry_run: bool = False) -> PublishResult:
        """Publish again over the post `record` (the document's published.json entry) names: `change` it when the
        publisher can, else make a new one. A post deleted in the service (404) is made again, with a note."""
        return self._send(doc, settings, record, dry_run)

    def _send(self, doc, settings: dict, record: dict | None, dry_run: bool) -> PublishResult:
        self._refuse_bad(settings)
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        client = self.client(settings)
        before = (record or {}).get("uploads") if isinstance((record or {}).get("uploads"), dict) else None
        mapping, uploads = self._guard(client, lambda: self._images(client, doc, settings, before))
        post = self.post(doc, settings, mapping)
        note = ""
        remote = None
        if record and record.get("id") and self._has("change"):
            try:
                remote = self._guard(client, lambda: self.change(client, dict(record), post, settings))
            except NotFound:
                note = f"the post was gone from {self.service}, so a new one was made"
        if remote is None:
            remote = self._guard(client, lambda: self.create(client, post, settings))
        if not isinstance(remote, Remote):
            raise ValueError(f"{self.name}: create/change must return a Remote")
        return PublishResult(target=self.name, record=self._record(remote, post, uploads, client, note))

    def can_unpublish(self, settings: dict) -> bool:
        return self._has("take_down")

    def live_takedown(self, record: dict, status: str) -> None:
        """For `take_down`, when the service says the post is live (`status`, the service's word for it): ValueError
        when it may not be taken down here. The engine's own gate (unpublish.py) judged the post by its record: one
        recorded live was asked about there (a person at a terminal) or refused (an agent, with `publish: agents_live:
        false`). This covers a post recorded as a draft that is live in the service (someone published it there): an
        agent is refused with the switch off, and a person at a terminal is asked; `--yes` answers for a script. A
        refusal, or a no, is unpublish.Refused (the command exits 2; on a server an agent's is `unpublish_refused`).
        One that goes on is noted (`live_in_service` in the record), so a server audits an agent's takedown as live."""
        if record.get("draft") is not True:
            return
        from dockitchen import live_gate
        self._live_seen = status
        if live_gate.person_asked():
            return
        question = f"The post is {status} on {self.service}, though it was published as a draft: take it off the site?"
        if live_gate.agents_live():
            if live_gate.at_terminal() and not live_gate.confirm(question):
                raise Refused(live_gate.DECLINED_TAKEDOWN)
            return
        if not live_gate.person(question):
            raise Refused(f"{self.name}: the post is {status} on {self.service}. {live_gate.UNPUBLISH_REFUSED}")

    def unpublish(self, doc, settings: dict, record: dict) -> PublishResult:
        """Take the post `record` names off the live site through `take_down`. A post already gone (404) counts as
        taken down."""
        if not self._has("take_down"):
            raise ValueError(f"{self.name} cannot unpublish: take the post down in {self.service}")
        self._refuse_bad(settings)
        if not record.get("id"):
            raise ValueError(f"{self.name}: the publish record has no post id, so there is nothing to take down")
        client = self.client(settings)
        self._live_seen = None
        try:
            remote = self._guard(client, lambda: self.take_down(client, dict(record), settings))
        except NotFound:
            remote = Remote(id=str(record["id"]), status="gone", extra={"note": f"it was already gone from "
                                                                                f"{self.service}"})
        remote = remote if isinstance(remote, Remote) else Remote(id=str(record["id"]), status="draft")
        rec = {"service": self.service, "id": str(remote.id or record["id"]), "status": remote.status or "draft",
               **remote.extra}
        if remote.draft_url:
            rec["draft_url"] = remote.draft_url
        if self._live_seen:             # recorded as a draft, but it was live in the service (live_takedown)
            rec["live_in_service"] = self._live_seen
        return PublishResult(target=self.name, record=_scrub(rec, client.redact))


def _scrub(value, redact):
    """`value` with every string redacted (a record never holds a secret)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _scrub(v, redact) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, redact) for v in value]
    return value


# ---- the engine's side (engine/cli._publish_step): find the post to update, and keep the record

def is_post(record: dict) -> bool:
    """A record of a post kept in a service (it has `service` and `id`)."""
    return isinstance(record, dict) and bool(record.get("service")) and bool(record.get("id"))


def key(publisher: str, target: str, settings: dict) -> str:
    """The published.json key of the post destination `target` keeps (0.7 review): `<publisher>:<destination>`, so two
    WordPress or Ghost destinations never share one record, whatever their `site`; plain `<publisher>` for a publish
    that names no destination. `@<version>` for a version's publish."""
    name = target if target and target != publisher else ""
    return f"{publisher}:{name}".rstrip(":") + (f"@{settings['head']}" if settings.get("head") else "")


def _old_key(publisher: str, settings: dict) -> str:
    """The key a 0.7 pre-release kept a post under (`<publisher>[:<site>]`, shared by every destination without
    `site`)."""
    from dockitchen.unpublish import site_key
    return site_key(publisher, settings) + (f"@{settings['head']}" if settings.get("head") else "")


def _mine(rec, target: str) -> bool:
    return is_post(rec) and (rec.get("target") or target) == target


def find(doc: str, publisher: str, target: str, settings: dict, recs: dict | None = None) -> tuple[str, dict] | None:
    """(key, entry) of the post destination `target` keeps for `doc` (live, a draft, or taken down), or None. Its own
    key first (`key`), then the old one, which serves only the destination its entry names (`target`)."""
    from dockitchen.unpublish import _read
    recs = _read(doc) if recs is None else recs
    for k in dict.fromkeys((key(publisher, target, settings), _old_key(publisher, settings))):
        if _mine(recs.get(k), target):
            return k, dict(recs[k])
    return None


def previous(doc: str, key: str, target: str | None = None) -> dict | None:
    """The published.json entry `key` of `doc` when it names a post in a service (live, a draft, or taken down: the
    post may still be there to change) and, with `target`, one that destination published; else None."""
    from dockitchen.unpublish import _read
    rec = _read(doc).get(key)
    return dict(rec) if is_post(rec) and (target is None or _mine(rec, target)) else None


class _Updating:
    """`dest` with `publish` meaning `update(..., record)`: what sitepush.publish runs for a republish."""

    def __init__(self, dest, record: dict):
        self._dest, self._record = dest, record

    def __getattr__(self, name):
        return getattr(self._dest, name)

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        return self._dest.update(doc, settings, self._record, dry_run=dry_run)


def runner(dest, prior: dict | None):
    """What to publish with: `dest`, or, when it can `update` and `prior` is its post's entry (`find`), `dest`
    updating that post."""
    if not callable(getattr(dest, "update", None)):
        return dest
    return _Updating(dest, prior) if prior else dest


def record(doc: str, key: str, step: str, target: str, settings: dict, rec: dict, replaces: str | None = None,
           **extra) -> None:
    """Keep a post's record in published.json under `key`: `kind: service`, the destination (`target`), the step, the
    service, its id, URLs, status and draft, plus `extra` (an agent's publish: `agent`, live_gate.agent_record). A
    republish replaces it (and clears an unpublished mark); `replaces` is the old key it was found under (`find`),
    which goes in the same atomic write."""
    import datetime as dt
    import os

    from dockitchen.unpublish import _file, _read
    entry = {"kind": "service", "target": target, "step": step}
    entry.update({k: rec[k] for k in RECORD_KEYS if k in rec and rec[k] not in (None, "", {})})
    entry.setdefault("slug", settings.get("slug", ""))
    if settings.get("head"):
        entry["head"] = str(settings["head"])
    entry.update(extra)
    entry["at"] = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    data = _read(doc)
    if replaces and replaces != key and _mine(data.get(replaces), target):
        del data[replaces]
    data[key] = entry
    f = _file(doc)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(_json.dumps(data, indent=1) + "\n")
    os.replace(tmp, f)
