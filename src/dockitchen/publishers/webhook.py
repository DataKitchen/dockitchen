"""The `webhook` destination: POST the document as JSON to a URL.

Settings: `url` (http or https), `secret` (the name of an environment or keychain key; its value goes in
`Authorization: Bearer ...` and is never printed), `slug`. The body is `{slug, title, markdown, html}`. A 2xx answer
is success and the record is `{status}`; anything else fails with the reason. It sends through publishers/net.py
(0.7 P0): a redirect is refused; on a server the secret must be one the config's `publish.secrets` lets go to the
URL's host, and the URL must resolve to a public address (a laptop server allows loopback;
`publish.allow_private_hosts` lists the exceptions)."""
from __future__ import annotations

import http.client
import json
from urllib.parse import urlsplit

from dockitchen.keys import PUBLISH_PREFIX as SERVER_SECRET_PREFIX

from . import net
from .base import PublishResult, html_of, markdown_of, slug_of, title_of
from .net import NoRedirect as _NoRedirect  # noqa: F401 - notify.py's opener
from .net import on_server, safe_reason, shown

__all__ = ["DESTINATION", "WebhookDestination", "on_server", "safe_reason", "shown"]

TIMEOUT = net.TIMEOUT


class WebhookDestination:
    name = "webhook"
    CONTRACT_SETTINGS = {"url": "http://127.0.0.1:9/contract"}

    def validate(self, settings: dict) -> list[str]:
        problems = []
        url = settings.get("url")
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
            problems.append("webhook needs url: an http or https address")
        secret = settings.get("secret")
        if secret is not None and (not isinstance(secret, str) or not secret):
            problems.append("webhook secret must be the name of a key (an environment variable or keychain entry)")
        elif secret and on_server() and not secret.startswith(SERVER_SECRET_PREFIX):
            # a destination file is workspace content: on a server it may name only a PUBLISH_* variable, never a model
            # key or anything else the server holds, and never a keychain entry
            problems.append(f"webhook secret {secret} is refused on a server: name an environment variable that "
                            f"starts with {SERVER_SECRET_PREFIX}")
        if secret and not problems:
            try:
                net.check_secret_host(secret, url)      # seen in the Publish box's check, before any job
            except ValueError as e:
                problems.append(f"webhook {e}")
        return problems

    def preview(self, doc, settings: dict) -> str:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        auth = f", Authorization from key {settings['secret']}" if settings.get("secret") else ""
        return f"would POST {{slug, title, markdown, html}} for {slug_of(doc, settings)!r} to {shown(settings['url'])}{auth}"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        url = settings["url"]
        headers = {"Content-Type": "application/json"}
        name = settings.get("secret")
        if name:
            from dockitchen import keys
            value = keys.get_for(name, url)      # bound to a host? a server never reads the keychain
            if not value:
                raise ValueError(f"webhook secret {name} is not set (environment variable or keychain entry)")
            headers["Authorization"] = f"Bearer {value}"
        body = json.dumps({"slug": slug_of(doc, settings), "title": title_of(doc), "markdown": markdown_of(doc),
                           "html": html_of(doc)}).encode()
        try:
            status = net.request("POST", url, data=body, headers=headers, timeout=TIMEOUT).status
        except net.Refused as e:
            raise ValueError(f"webhook refused: {e}") from None
        except (OSError, http.client.HTTPException) as e:
            raise ValueError(f"webhook {shown(url)} failed: {safe_reason(e, url)}") from None
        if not 200 <= status < 300:
            raise ValueError(f"webhook {shown(url)} answered {status}")
        return PublishResult(target="webhook", record={"status": status})


DESTINATION = WebhookDestination
