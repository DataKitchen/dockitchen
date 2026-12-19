"""The site preview's capability token (Step 2.6 Task 33, fix round 1).

A preview page runs sandboxed in an opaque origin (`middleware.PREVIEW_CSP`), so the browser sends its own image,
stylesheet and script requests cross-site and without the session cookie. The signed-in `/preview/<path>` therefore
answers with a 303 to `/preview/c/<cap>/<path>`, and everything under that prefix is served on the strength of the
capability alone (GET and HEAD only; `gate.RequestGate` lets exactly that through cross-site).

`<cap>` is `<account uuid hex>.<expiry, unix seconds>.<mac>`: the mac is HMAC-SHA256, under the instance's token key,
over a purpose label, the instance's name, the account and the expiry, base64url without padding. So a cap is bound to
this instance and that account, lasts `TTL` seconds, and can be neither forged nor stretched. It grants reading the
site build and nothing else; the route also checks the account is still active on every request.

The cap is visible to the preview page's own script (it is in the page's URL). That is acceptable: it reads only what
that page can already see, the site build, and it expires within the hour. `Referrer-Policy: no-referrer` keeps it out
of the Referer sent to other sites.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import re
import uuid

TTL = 3600                  # seconds a capability lasts
_PURPOSE = b"dockitchen-preview-cap-v1"
_SHAPE = re.compile(r"([0-9a-f]{32})\.([0-9]{1,12})\.([A-Za-z0-9_-]{43})")


def _mac(key: bytes, instance: str, account: str, exp: str) -> str:
    msg = b"\0".join((_PURPOSE, instance.encode("utf-8"), account.encode(), exp.encode()))
    return base64.urlsafe_b64encode(hmac.new(key, msg, hashlib.sha256).digest()).rstrip(b"=").decode()


def _now(now: dt.datetime | None) -> int:
    return int((now or dt.datetime.now(dt.UTC)).timestamp())


def issue(key: bytes, instance: str, account_id: uuid.UUID, *, now: dt.datetime | None = None) -> str:
    """A capability for `account_id` on `instance`, good for `TTL` seconds from `now`."""
    account, exp = uuid.UUID(str(account_id)).hex, str(_now(now) + TTL)
    return f"{account}.{exp}.{_mac(key, instance, account, exp)}"


def verify(key: bytes, instance: str, cap: str, *, now: dt.datetime | None = None) -> uuid.UUID | None:
    """The account a capability names, or None when it is malformed, forged, for another instance or key, or
    expired. (Whether that account is still active is the caller's check.)"""
    m = _SHAPE.fullmatch(cap or "")
    if m is None:
        return None
    account, exp, mac = m.groups()
    if not hmac.compare_digest(mac, _mac(key, instance, account, exp)):
        return None
    if int(exp) <= _now(now):
        return None
    return uuid.UUID(hex=account)
