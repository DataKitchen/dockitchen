"""A stand-in for Google's OpenID Connect endpoints, so no test ever calls Google (Task 27).

`FakeGoogle` runs a small Starlette app on a free loopback port in a uvicorn thread:
- `GET /authorize` checks the client id, remembers the nonce, PKCE challenge and redirect URI against a fresh code,
  and answers 303 back to `redirect_uri` with the code and the state;
- `POST /token` takes the code once, checks the client secret, the redirect URI and the PKCE verifier (S256), and
  answers an ID token signed with its own RSA key, saying what `next_identity` set;
- `GET /jwks` is its public key set.

It records every code, ID token and verifier it saw (`codes`, `id_tokens`, `verifiers`) so a test can look for them
where they must not be. `TestKey` is the signing key, usable on its own for unit tests."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode

import httpx

CLIENT_ID = "test-client"
CLIENT_SECRET = "test-secret"
ISSUER = "https://accounts.google.com"


class TestKey:
    """An RSA key with a random key id: `sign(claims)` makes a JWT, `jwks()` is the public key set."""

    __test__ = False        # not a pytest class

    def __init__(self) -> None:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from authlib.jose import JsonWebKey
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.kid = "k-" + secrets.token_hex(8)
        self._private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._jwk = JsonWebKey.import_key(self._private, {"kty": "RSA", "kid": self.kid})

    def jwks(self) -> dict:
        public = self._jwk.as_dict(is_private=False)
        return {"keys": [{**public, "kid": self.kid, "alg": "RS256", "use": "sig"}]}

    def sign(self, claims: dict, alg: str = "RS256") -> str:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from authlib.jose import JsonWebToken
        header = {"alg": alg, "kid": self.kid, "typ": "JWT"}
        key = self._jwk if alg == "RS256" else b"h" * 32
        return JsonWebToken([alg]).encode(header, claims, key).decode("ascii")


class FakeGoogle:
    def __init__(self) -> None:
        import uvicorn
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse, RedirectResponse, Response
        from starlette.routing import Route

        from dockitchen.server import google
        from .harness import free_port

        self.key = TestKey()
        self.codes: list[str] = []
        self.id_tokens: list[str] = []
        self.verifiers: list[str] = []
        self.exchanged = 0
        self._pending: dict[str, dict] = {}
        self._identity: dict = {}
        self.next_identity("someone@example.com")
        self.port = free_port()
        base = f"http://127.0.0.1:{self.port}"
        self.endpoints = google.Endpoints(f"{base}/authorize", f"{base}/token", f"{base}/jwks",
                                          (ISSUER, "accounts.google.com"))

        async def authorize(request):
            q = request.query_params
            if q.get("client_id") != CLIENT_ID or q.get("response_type") != "code" \
                    or q.get("code_challenge_method") != "S256":
                return Response("bad authorize request", 400)
            code = "4/" + secrets.token_urlsafe(24)
            self.codes.append(code)
            self._pending[code] = {"nonce": q.get("nonce"), "challenge": q.get("code_challenge"),
                                   "redirect_uri": q.get("redirect_uri"), "identity": dict(self._identity)}
            sep = "&" if "?" in q["redirect_uri"] else "?"
            return RedirectResponse(q["redirect_uri"] + sep + urlencode({"code": code, "state": q.get("state", "")}),
                                    303)

        async def token(request):
            form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
            pending = self._pending.pop(form.get("code", ""), None)
            if pending is None:
                return JSONResponse({"error": "invalid_grant"}, 400)
            verifier = form.get("code_verifier", "")
            self.verifiers.append(verifier)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if (form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET
                    or form.get("grant_type") != "authorization_code" or challenge != pending["challenge"]
                    or form.get("redirect_uri") != pending["redirect_uri"]):
                return JSONResponse({"error": "invalid_grant"}, 400)
            self.exchanged += 1
            ident = pending["identity"]
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": CLIENT_ID, "azp": CLIENT_ID,
                      "sub": ident.get("sub") or hashlib.sha256(ident["email"].lower().encode()).hexdigest()[:21],
                      "email": ident["email"], "email_verified": ident["email_verified"], "name": ident["name"],
                      "iat": now, "exp": now + 3600, "nonce": pending["nonce"]}
            if ident["hd"] is not None:
                claims["hd"] = ident["hd"]
            id_token = self.key.sign(claims)
            self.id_tokens.append(id_token)
            return JSONResponse({"access_token": "ya29." + secrets.token_urlsafe(16), "expires_in": 3599,
                                 "token_type": "Bearer", "scope": "openid email profile", "id_token": id_token})

        async def jwks(_request):
            return Response(json.dumps(self.key.jwks()), media_type="application/json")

        app = Starlette(routes=[Route("/authorize", authorize), Route("/token", token, methods=["POST"]),
                                Route("/jwks", jwks)])
        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning",
                                                     lifespan="off"))
        self._thread = threading.Thread(target=self._server.run, name="fake-google", daemon=True)
        self._thread.start()
        deadline = time.time() + 30
        while not self._server.started:
            if not self._thread.is_alive() or time.time() > deadline:
                raise AssertionError("FakeGoogle never started")
            time.sleep(0.02)
        self.http = httpx.Client(follow_redirects=False, timeout=30)

    def next_identity(self, email: str, hd: str | None = "example.com", email_verified=True,
                      name: str = "Test Person", sub: str | None = None) -> None:
        """What the ID tokens from now on say (`hd=None` leaves the claim out; `sub` defaults to a hash of the
        email)."""
        self._identity = {"email": email, "hd": hd, "email_verified": email_verified, "name": name, "sub": sub}

    def close(self) -> None:
        self.http.close()
        self._server.should_exit = True
        self._thread.join(timeout=30)
