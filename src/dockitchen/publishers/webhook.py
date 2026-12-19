"""The `webhook` destination: POST the document as JSON to a URL.

Settings: `url` (http or https), `secret` (the name of an environment or keychain key; its value goes in
`Authorization: Bearer ...` and is never printed), `slug`. The body is `{slug, title, markdown, html}`. A 2xx answer
is success and the record is `{status}`; anything else fails with the reason."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from .base import PublishResult, html_of, markdown_of, slug_of, title_of

TIMEOUT = 30


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kw):
        return None


def shown(url: str) -> str:
    """The URL as messages show it: scheme, host, port and path; never the user part, the query or the fragment,
    where Slack- and Discord-style webhooks keep their secret."""
    u = urlsplit(url)
    host = u.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    try:
        port = u.port
    except ValueError:
        port = None
    return urlunsplit((u.scheme, host + (f":{port}" if port else ""), u.path, "", ""))


def safe_reason(err: BaseException, url: str) -> str:
    """Why a POST to `url` failed, as messages may show it: the error's reason with the URL as shown() shows it and
    its user part, password, query and fragment as `***`."""
    reason = str(getattr(err, "reason", err)).replace(url, shown(url))
    u = urlsplit(url)
    for part in (u.username, u.password, u.query, u.fragment):
        if part:
            reason = reason.replace(part, "***")
    return reason


SERVER_SECRET_PREFIX = "PUBLISH_"


def on_server() -> bool:
    """True in `dockitchen serve` and in the workers it starts."""
    return "1" in (os.environ.get("DOCKITCHEN_SERVER"), os.environ.get("DOCKITCHEN_SERVER_JOB"))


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
        headers = {"Content-Type": "application/json"}
        name = settings.get("secret")
        if name:
            from dockitchen import keys
            value = os.environ.get(name) if on_server() else keys.get(name)      # a server never reads the keychain
            if not value:
                raise ValueError(f"webhook secret {name} is not set (environment variable or keychain entry)")
            headers["Authorization"] = f"Bearer {value}"
        body = json.dumps({"slug": slug_of(doc, settings), "title": title_of(doc), "markdown": markdown_of(doc),
                           "html": html_of(doc)}).encode()
        req = urllib.request.Request(settings["url"], data=body, headers=headers, method="POST")
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as resp:
                status = resp.status
        except urllib.error.HTTPError as e:
            raise ValueError(f"webhook {shown(settings['url'])} answered {e.code} {e.reason}") from None
        except (urllib.error.URLError, OSError) as e:
            raise ValueError(f"webhook {shown(settings['url'])} failed: {safe_reason(e, settings['url'])}") from None
        if not 200 <= status < 300:
            raise ValueError(f"webhook {shown(settings['url'])} answered {status}")
        return PublishResult(target="webhook", record={"status": status})


DESTINATION = WebhookDestination
