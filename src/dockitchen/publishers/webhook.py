"""The `webhook` destination: POST the document as JSON to a URL.

Settings: `url` (http or https), `secret` (the name of an environment or keychain key; its value goes in
`Authorization: Bearer ...` and is never printed), `slug`. The body is `{slug, title, markdown, html}`. A 2xx answer
is success and the record is `{status}`; anything else fails with the reason.

It is built on the destination base (publishers/service.py, 0.7 P3), which sends through publishers/net.py (0.7 P0):
a redirect is refused; on a server the secret must be one the config's `publish.secrets` lets go to the URL's host,
and the URL must resolve to a public address (a laptop server allows loopback; `publish.allow_private_hosts` lists the
exceptions); a 429 answer is retried after the wait it asks for. A webhook keeps no post: it has no draft, no update
and no unpublish, and nothing goes in published.json. Images stay at the paths the document gives them."""
from __future__ import annotations

from . import net
from .net import NoRedirect as _NoRedirect  # noqa: F401 - notify.py's opener
from .net import on_server, safe_reason, shown
from .service import Client, Post, Remote, ServiceDestination

__all__ = ["DESTINATION", "WebhookDestination", "on_server", "safe_reason", "shown"]

TIMEOUT = net.TIMEOUT


class WebhookDestination(ServiceDestination):
    name = "webhook"
    service = "webhook"
    drafts = False              # a POST is not a draft: agents are refused (live_gate.py)
    local_images = "keep"
    CONTRACT_SETTINGS = {"url": "http://127.0.0.1:9/contract"}

    def describe(self, post: Post, settings: dict) -> str:
        return f"would POST {{slug, title, markdown, html}} for {post.slug!r} to {shown(settings['url'])}"

    def preview(self, doc, settings: dict) -> str:
        self._refuse_bad(settings)
        auth = f", Authorization from key {settings['secret']}" if settings.get("secret") else ""
        return self.describe(self.post(doc, settings), settings) + auth

    def create(self, client: Client, post: Post, settings: dict) -> Remote:
        resp = client.request("POST", "", json={"slug": post.slug, "title": post.title, "markdown": post.markdown,
                                                "html": post.html})
        return Remote(extra={"status": resp.status})      # no id: nothing to keep


DESTINATION = WebhookDestination
