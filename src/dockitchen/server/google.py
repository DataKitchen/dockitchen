"""Google sign-in for a team server (OpenID Connect, authorization code with PKCE).

`signin.mount` adds the two routes; this module holds the parts that are not HTTP plumbing:

- `verify_id_token` checks the ID token Google's token endpoint returned: RS256 only, signed by a key in Google's key
  set, `iss` one of Google's issuers, `aud` exactly this client, `exp` and `iat` within 60 s (Google may backdate
  `iat`), the `nonce` this browser was given, `hd` equal to the configured domain, and `email_verified` true. The
  token check never reads the email's domain: only `hd` says that Google manages the account for that Workspace.
  `sign_in` then also requires the email to be in the configured domain before it matches or makes an account.
- `exchange_code` and `fetch_jwks` are the only calls out, through `urllib.request` with a 10 s timeout and no
  environment proxy.
- `sign_in` refuses an email outside the configured domain (a Workspace may hold other domains), then finds the
  account by email whatever its method (an admin made by `serve admin add` signs in with Google
  as itself), or makes a `google` one: `admin` when the email is in `admins:`, else `user`.

Never logged or stored: the client secret, the code, the ID token, the PKCE verifier. `GoogleRefused` carries a fixed
code and a fixed message, never a claim's value.
"""
from __future__ import annotations

import base64
import datetime as dt
import hmac
import json
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import warnings
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dockitchen.server import accounts
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account

LEEWAY_S = 60
TIMEOUT_S = 10
JWKS_TTL_S = 3600
MAX_RESPONSE = 1024 * 1024


@dataclass(frozen=True)
class Endpoints:
    authorize: str
    token: str
    jwks: str
    issuers: tuple[str, ...]


GOOGLE = Endpoints("https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
                   "https://www.googleapis.com/oauth2/v3/certs", ("https://accounts.google.com", "accounts.google.com"))


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str
    hd: str


_MESSAGES = {
    "domain": "that Google account is not in this server's domain",
    "unverified": "that Google account's email address is not verified",
    "token": "Google sign-in failed",
    "state": "the Google sign-in expired or was not started in this browser",
    "inactive": "this account is not active",
}
CODES = tuple(_MESSAGES)


class GoogleRefused(ValueError):
    """A refused Google sign-in. `code` is one of `CODES`; the message is fixed for the code."""

    def __init__(self, code: str):
        if code not in _MESSAGES:
            raise AssertionError(f"unknown refusal code {code!r}")
        super().__init__(_MESSAGES[code])
        self.code = code


# ---- the ID token

def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def verify_id_token(token: str, client_id: str, domain: str, *, jwks: dict, issuers: tuple[str, ...], nonce: str,
                    now: int | None = None) -> GoogleIdentity:
    """The identity in a Google ID token, or GoogleRefused: `token` for a bad signature, algorithm, issuer, audience,
    time or nonce; `domain` when `hd` is missing or not `domain`; `unverified` when `email_verified` is not true."""
    with warnings.catch_warnings():     # authlib.jose warns that joserfc will replace it; it works until authlib 2
        warnings.simplefilter("ignore")
        from authlib.jose import JsonWebKey, JsonWebToken
    try:
        keys = JsonWebKey.import_key_set(jwks)
        claims = dict(JsonWebToken(["RS256"]).decode(token, keys))
    except Exception:           # noqa: BLE001 - any failure to parse or verify is the same refusal, no detail
        raise GoogleRefused("token") from None
    now = int(time.time()) if now is None else now
    iss, aud, exp, iat, got_nonce = (claims.get(k) for k in ("iss", "aud", "exp", "iat", "nonce"))
    if (not isinstance(iss, str) or iss not in issuers
            or not isinstance(aud, str) or not _same(aud, client_id)
            or not _number(exp) or now > exp + LEEWAY_S
            or not _number(iat) or iat > now + LEEWAY_S
            or not isinstance(got_nonce, str) or not nonce or not _same(got_nonce, nonce)):
        raise GoogleRefused("token")
    sub, email = claims.get("sub"), claims.get("email")
    if not isinstance(sub, str) or not sub or not isinstance(email, str) or "@" not in email:
        raise GoogleRefused("token")
    hd = claims.get("hd")
    if not isinstance(hd, str) or hd.strip().casefold() != domain.strip().casefold():
        raise GoogleRefused("domain")
    verified = claims.get("email_verified")
    if not (verified is True or (isinstance(verified, str) and verified.strip().lower() == "true")):
        raise GoogleRefused("unverified")
    name = claims.get("name")
    return GoogleIdentity(sub=sub, email=email.strip().lower(), name=name if isinstance(name, str) else "",
                          hd=hd.strip().lower())


# ---- calls out

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))     # no environment proxy
_jwks_lock = threading.Lock()
_jwks_cache: dict[str, tuple[float, dict]] = {}


def _read_json(req: urllib.request.Request) -> dict:
    try:
        with _OPENER.open(req, timeout=TIMEOUT_S) as resp:
            body = resp.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            raise GoogleRefused("token")
        data = json.loads(body)
    except GoogleRefused:
        raise
    except (urllib.error.URLError, OSError, ValueError):     # HTTPError is a URLError; no body or URL in the error
        raise GoogleRefused("token") from None
    if not isinstance(data, dict):
        raise GoogleRefused("token")
    return data


def fetch_jwks(url: str, *, refresh: bool = False) -> dict:
    """Google's signing keys, cached per URL for an hour. `refresh` fetches again (a key id not in the cached set:
    Google rotated its keys)."""
    now = time.monotonic()
    with _jwks_lock:
        hit = _jwks_cache.get(url)
        if hit is not None and not refresh and now < hit[0]:
            return hit[1]
    # S310: Google's fixed https JWKS address
    data = _read_json(urllib.request.Request(url, headers={"Accept": "application/json"}))  # noqa: S310
    if not isinstance(data.get("keys"), list):
        raise GoogleRefused("token")
    with _jwks_lock:
        _jwks_cache[url] = (now + JWKS_TTL_S, data)
    return data


def jwks_for(url: str, token: str) -> dict:
    """The key set for `token`: the cached one, fetched again once when it lacks the token's key id."""
    jwks = fetch_jwks(url)
    try:
        head = token.split(".", 1)[0]
        kid = json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4))).get("kid")
    except Exception:           # noqa: BLE001 - a malformed token fails verification instead
        return jwks
    if kid and kid not in {k.get("kid") for k in jwks.get("keys", []) if isinstance(k, dict)}:
        jwks = fetch_jwks(url, refresh=True)
    return jwks


def exchange_code(endpoints: Endpoints, code: str, verifier: str, redirect_uri: str, client: tuple[str, str]) -> str:
    """Trade the authorization code (and the PKCE verifier) for the ID token at the token endpoint."""
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": redirect_uri,
        "client_id": client[0], "client_secret": client[1],
    }).encode("ascii")
    # S310: the provider's fixed https token address
    req = urllib.request.Request(endpoints.token, data=body, method="POST", headers={  # noqa: S310
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    token = _read_json(req).get("id_token")
    if not isinstance(token, str) or not token:
        raise GoogleRefused("token")
    return token


# ---- the account

def _clean_name(name: str, email: str) -> str:
    name = "".join(c for c in name if not unicodedata.category(c).startswith("C")).strip()[:200]
    return name or email.split("@", 1)[0]


def sign_in(session: Session, identity: GoogleIdentity, cfg: ServerConfig) -> Account:
    """The account `identity` signs in to. The email must be in `cfg.signin.google_domain`, else
    GoogleRefused("domain"), before any account is looked up or made. Found by Google's `sub` first (Task 30: a
    returning person whose address changed keeps their account); else by email (case-folded) whatever its method, but
    only an account holding no sub yet, which then takes this one (an address that now names another Google person,
    reused or recycled, is refused, GoogleRefused("token"), rather than handed the old account). It must be `active`,
    else GoogleRefused("inactive"); a `google` account's name, and its email when that is free, follow the token.
    None found: a new active `google` account with this sub, `admin` when the email is in `cfg.admins` (no restart
    needed), else `user`. Sets `last_sign_in`."""
    email = identity.email.strip().lower()
    domain = (cfg.signin.google_domain or "").strip().lower()
    if not domain or email.rsplit("@", 1)[-1] != domain:
        # `hd` says the Workspace manages the account, but a Workspace may hold users on secondary or alias domains:
        # only an address in the configured domain may reach an account (or make one).
        raise GoogleRefused("domain")
    acct = session.scalar(select(Account).where(Account.google_sub == identity.sub))
    if acct is None:
        acct = session.scalar(select(Account).where(Account.email == email))
        if acct is not None and acct.google_sub is not None:
            raise GoogleRefused("token")            # this address belongs to another Google person now
    elif acct.email != email and acct.method == "google" \
            and session.scalar(select(Account.id).where(Account.email == email)) is None:
        acct.email = email                          # Google changed the person's address: follow it
    if acct is None:
        admins = {e.strip().lower() for e in cfg.admins}
        role = "admin" if email in admins else "user"
        name = _clean_name(identity.name, email)
        try:
            try:
                acct = accounts.create(session, email, name, "google", role, approved_by="google")
            except accounts.IdTaken as e:
                acct = accounts.create(session, email, name, "google", role, approved_by="google",
                                       user_id=e.suggestion)
        except accounts.IdTaken:
            raise GoogleRefused("token") from None
        except ValueError:
            # Another sign-in for the same email made the account between our lookup and the insert: use it.
            session.rollback()
            acct = session.scalar(select(Account).where(Account.email == email))
            if acct is None or (acct.google_sub is not None and acct.google_sub != identity.sub):
                raise GoogleRefused("token") from None
    if acct.state != "active":
        raise GoogleRefused("inactive")
    if acct.google_sub is None:
        acct.google_sub = identity.sub              # matched on email the first time: on its sub from now on
    if acct.method == "google":
        acct.name = _clean_name(identity.name, email) if identity.name else acct.name
    acct.last_sign_in = dt.datetime.now(dt.UTC)
    try:
        session.commit()
    except IntegrityError:          # another account took this sub (or the new email) in between
        session.rollback()
        raise GoogleRefused("token") from None
    return acct
