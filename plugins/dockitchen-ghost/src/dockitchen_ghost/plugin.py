"""The ghost destination: send a finished document to a web service as JSON.

Settings (the workspace's destination file, plus what the publish adds):
  url:    where to POST the document (http or https)
  secret: the NAME of the key that holds the service's token, never the token itself (on a server it must start
          with PUBLISH_)
  draft:  "false" publishes live; anything else, or nothing, makes a draft
  slug:   optional; else made from the title

Keep it importable as a plain file too (plugin.yaml loads it by path): absolute imports only."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from dockitchen.publishers import PublishResult
from dockitchen.publishers.base import html_of, markdown_of, slug_of, title_of

try:    # DocKitchen 0.7 (P0): a key bound to one host, and a send that refuses redirects and, on a server, private
        # addresses. Use these whenever your DocKitchen has them.
    from dockitchen.keys import get_for as _key_for
    from dockitchen.publishers.net import request as _request
    from dockitchen.publishers.net import safe_reason as _safe_reason
except ImportError:     # TODO(P0): delete this fallback once you require a DocKitchen with keys.get_for and
                        # publishers.net (0.7 P0); until then a plain urllib send that never follows a redirect.
    import urllib.error
    import urllib.request
    from dataclasses import dataclass, field

    from dockitchen import keys as _keys

    @dataclass
    class _Response:
        status: int
        reason: str = ""
        headers: dict = field(default_factory=dict)
        body: bytes = b""

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kw):
            return None

    def _key_for(name: str, where: str) -> str | None:
        return _keys.get(name)

    def _request(method: str, url: str, *, data: bytes | None = None, headers: dict | None = None,
                 timeout: float = 30) -> _Response:
        req = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
                return _Response(resp.status, resp.reason, dict(resp.headers), resp.read())
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                raise ValueError(f"{_shown(url)} answered {e.code}, a redirect; a destination never follows one") \
                    from None
            return _Response(e.code, str(e.reason), dict(e.headers or {}), e.read())

    def _safe_reason(err: BaseException, url: str) -> str:
        return str(getattr(err, "reason", err)).replace(url, _shown(url))

KIND = "destination"
NAME = "ghost"
API = ">=1,<2"          # the DocKitchen plugin API versions this plugin supports
TAPES = Path(__file__).parent / "tapes"


def _shown(url: str) -> str:
    """The URL as messages show it: no user part, query or fragment (where some services keep a token)."""
    u = urlsplit(url)
    return f"{u.scheme}://{u.hostname or ''}{f':{u.port}' if u.port else ''}{u.path}"


class GhostDestination:
    name = NAME
    drafts = True       # it can hold a draft: settings["draft"] keeps a post off the live site
    # The contract check (dockitchen plugin check) validates these and runs a dry run with them; with CONTRACT_TAPE
    # it also runs one real publish against that tape, with no network.
    CONTRACT_SETTINGS = {"url": "https://ghost.example.com/api/posts", "secret": "PUBLISH_GHOST_KEY"}
    CONTRACT_TAPE = TAPES / "publish.yaml"

    def validate(self, settings: dict) -> list[str]:
        """Problems with the settings, one sentence each; [] when fine. Never sends or writes anything."""
        problems = []
        url = settings.get("url")
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
            problems.append(f"{NAME} needs url: an http or https address")
        secret = settings.get("secret")
        if not isinstance(secret, str) or not secret:
            problems.append(f"{NAME} needs secret: the name of the key that holds the token")
        return problems

    def preview(self, doc, settings: dict) -> str:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        state = "a draft" if _draft(settings) else "live"
        return f"would POST {title_of(doc)!r} to {_shown(settings['url'])} as {state}"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        url = settings["url"]
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        token = _key_for(settings["secret"], url)
        if not token:
            raise ValueError(f"{NAME}: the key {settings['secret']} is not set (environment or keychain)")
        body = json.dumps(_payload(doc, settings)).encode("utf-8")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
        try:
            resp = _request("POST", url, data=body, headers=headers)
        except OSError as e:
            raise ValueError(f"{NAME}: could not reach {_shown(url)}: {_safe_reason(e, url)}") from None
        if not 200 <= resp.status < 300:
            raise ValueError(f"{NAME}: {_shown(url)} answered {resp.status} {resp.reason}".rstrip())
        try:
            answer = json.loads(resp.body or b"{}")
        except ValueError:
            answer = {}
        post_id = answer.get("id") if isinstance(answer, dict) else None
        # The record is kept in published.json: what a republish or unpublish needs, never a secret.
        return PublishResult(target=_shown(url), record={"id": post_id, "status": resp.status,
                                                         "draft": _draft(settings)})


def _draft(settings: dict) -> bool:
    return str(settings.get("draft", "true")).lower() != "false"


def _payload(doc, settings: dict) -> dict:
    """What the service is sent. Change this to its API's shape."""
    return {"title": title_of(doc), "slug": slug_of(doc, settings), "markdown": markdown_of(doc),
            "html": html_of(doc), "draft": _draft(settings)}


DESTINATION = GhostDestination
