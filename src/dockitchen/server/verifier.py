"""The MCP's bearer check: `AccessVerifier(cfg, keys)` answers the SDK's `verify_token` for every request to `/mcp`.

- A token starting `dkp_` is a personal access token: `pat.verify` (Task 20; the account is
  checked below like any other).
- Any other token is an OAuth access token: the instance's `AuthorizationServer.verify_access` (Task 18) decodes it
  (`tokens.decode_access`: HS256 under `keys.token`, `aud` exactly this instance's `/mcp`, `typ` access), finds its
  row by `jti` (unrevoked, unexpired, same account) and loads the account.

The account must be `active`. A live token whose account is pending or disabled raises `AccountInactive`, which the
MCP answers with 403 (signing in again cannot help); anything else wrong is None, which the MCP answers with 401 and
the protected-resource metadata. Nothing is cached: every request is checked against the database, so a disabled
account or a revoked token is refused on its very next call. On success `current_account` holds who called.
Tokens are never logged.
"""
from __future__ import annotations

import contextvars
import logging
from dataclasses import asdict, dataclass

from mcp.server.auth.provider import AccessToken
from starlette.authentication import AuthenticationError

from dockitchen.server import audit, pat, workers
from dockitchen.server.config import ServerConfig
from dockitchen.server.oauth import tokens
from dockitchen.server.statedir import Keys

LOG = logging.getLogger("dockitchen.server.mcp")

PAT_PREFIX = "dkp_"


@dataclass(frozen=True)
class CallingAccount:
    """Who called, read from the database on this request: never a value the client supplies."""
    id: str
    user_id: str
    name: str
    email: str
    role: str
    voice: str = ""         # the account's favorite voice (0.6.2), "" for none

    @classmethod
    def of(cls, account) -> CallingAccount:
        return cls(id=str(account.id), user_id=account.user_id, name=account.name or "", email=account.email,
                   role=account.role, voice=getattr(account, "voice", None) or "")


current_account: contextvars.ContextVar[CallingAccount | None] = contextvars.ContextVar("dk_mcp_account", default=None)


class AccountInactive(AuthenticationError):
    """The token is live but its account is not active: 403."""


class AccessVerifier:
    """The SDK's `TokenVerifier` for one instance. `oauth` (the instance's `AuthorizationServer`) and `sessionmaker`
    default to a new server on `cfg`, `keys` and the process's database session."""

    def __init__(self, cfg: ServerConfig, keys: Keys, *, oauth=None, sessionmaker=None):
        from dockitchen.server import db
        from dockitchen.server.oauth.server import AuthorizationServer
        self.cfg = cfg
        self.keys = keys
        self.oauth = oauth if oauth is not None else AuthorizationServer(cfg, keys)
        self.sessionmaker = sessionmaker if sessionmaker is not None else db._require()

    def _check(self, token: str) -> tuple[CallingAccount, str, int | None]:
        """(account, client id, expiry) for a valid token; raises tokens.InvalidToken (AccountInactive included)."""
        with self.sessionmaker() as session:
            if token.startswith(PAT_PREFIX):
                account = pat.verify(session, token, self.cfg.instance)
                if account is None:
                    raise tokens.InvalidToken("no such personal token")
                if account.state != "active":
                    raise tokens.AccountInactive("account not active")
                audit.token_used(session, account, token_hash=tokens.sha256(token))
                return CallingAccount.of(account), "pat", None
            account = self.oauth.verify_access(session, token)
            claims = tokens.decode_access(self.keys.token, token, self.oauth.audience)
            audit.token_used(session, account, jti=claims["jti"])      # once an hour per token (C23)
            return CallingAccount.of(account), "oauth", int(claims["exp"])

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            who, client_id, exp = await workers.run_on_worker_thread(self._check, token)
        except tokens.AccountInactive:
            LOG.warning("MCP call refused: the token's account is not active")
            raise AccountInactive("account not active") from None
        except tokens.InvalidToken as e:
            LOG.info("MCP token refused: %s", e)        # the reason only, never the token
            return None
        current_account.set(who)
        return AccessToken(token=token, client_id=client_id, scopes=[], expires_at=exp, resource=self.cfg.mcp_url,
                           subject=who.id, claims={"account": asdict(who)})
