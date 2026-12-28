"""Recorded HTTP for testing a destination: replay saved request and response pairs, with no network and no account.

    from dockitchen.testing import recorded

    with recorded.replay("tests/tapes/publish.yaml") as tape:
        result = MyDestination().publish(doc, settings)
    assert tape.requests[0].json["title"] == "Hello"

A tape is a YAML (or JSON) file, or the same list in Python: one entry per request the code is expected to send, in
order. Each entry has a `request` the code's request must match and the `response` it gets back:

    - request:
        method: POST                                  # required
        url: https://blog.example.com/api/posts?x=1   # required; the query may come in any order
        headers: {Authorization: Bearer test-key}     # optional; these must be sent (names in any case), others may be
        json: {title: Hello, draft: true}             # optional; the body, read as JSON, must equal this
        body: "exact text"                            # optional; or the body must be exactly this text
        body_contains: Hello                          # optional; or the body must contain this text
      response:
        status: 201                                   # default 200
        headers: {Content-Type: application/json}     # optional
        json: {id: "p1"}                              # a JSON body (Content-Type set for you), or
        body: "plain text"                            # a text body

Inside `replay`, every request made through Python's `http.client` (so `urllib.request`, and
`dockitchen.publishers.net.request` where your DocKitchen has it) is answered from the tape, and nothing reaches the
network: connecting or sending (`connect`, `connect_ex`, `sendto`) on any internet socket made with `socket.socket`,
and looking up a host name, fail too, so a client that bypasses `http.client` (such as `requests`) fails loudly instead
of going out. Every such attempt is recorded, so code that catches the error still fails when the block ends. One
limit: the C socket type `_socket.socket` cannot be patched in CPython, so code that builds a `_socket.socket`
directly, below the `socket` module, and connects it by address is not stopped.

A request that does not match the next entry, a request after the tape ran out, or an entry left unused when the
block ends raises `UnexpectedRequest` (an AssertionError) naming what was sent and what the tape expected. A message
shows a URL without its query (`?***`) and never the value of a credential-like header (Authorization, Cookie, a name
with key, token or secret in it), nor such a value in a JSON or form body (a key named so is shown as ***). Behind a
proxy (HTTPS_PROXY, a system proxy) the recorded URL is still the real one, not the proxy's. A request
the code made but caught the error for is still reported when the block ends, so a destination that wraps every
error in its own cannot hide it. `tape.requests` lists what was sent (`method`, `url`, `headers`, `body`, `text`,
`json`), for asserting on what the code sent.

One replay at a time per process (the patch is process-wide). Recording from a live service is not offered: write the
tape by hand from the service's API docs, or copy an exchange from a local test server; never put a real key in one.
"""
from __future__ import annotations

import _socket
import contextlib
import http.client
import io
import json
import socket
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qsl, unquote_plus, urlsplit, urlunsplit

import yaml

__all__ = ["replay", "Tape", "Sent", "UnexpectedRequest"]

_LOCK = threading.Lock()
_INHERITED = object()        # an attribute the class only inherits: deleted again, not set, when the replay ends
_REQUEST_KEYS = {"method", "url", "headers", "json", "body", "body_contains"}
_SECRET_HEADER_WORDS = ("auth", "cookie", "token", "key", "secret", "signature", "password", "session")
_RESPONSE_KEYS = {"status", "headers", "json", "body"}


class UnexpectedRequest(AssertionError):
    """The code sent a request the tape did not expect, or did not send one it did."""


@dataclass
class Sent:
    """One request the code sent during a replay."""
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)       # names as sent
    body: bytes = b""

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    @property
    def json(self):
        """The body read as JSON (ValueError when it is not JSON)."""
        return json.loads(self.body or b"null")

    def header(self, name: str) -> str | None:
        """A header's value, its name matched in any case; None when it was not sent."""
        return next((v for k, v in self.headers.items() if k.lower() == name.lower()), None)


def _load(tape) -> list[dict]:
    if isinstance(tape, (str, Path)):
        path = Path(tape)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        where = str(path)
    else:
        data, where = tape, "the tape"
    if data is None:
        data = []
    if not isinstance(data, list):
        raise ValueError(f"{where}: a tape is a list of {{request, response}} entries")
    for i, entry in enumerate(data, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("request"), dict):
            raise ValueError(f"{where}: entry {i} needs a request: mapping")
        req, resp = entry["request"], entry.get("response") or {}
        if not isinstance(resp, dict):
            raise ValueError(f"{where}: entry {i}: response must be a mapping")
        for key, allowed, part in ((set(req), _REQUEST_KEYS, "request"), (set(resp), _RESPONSE_KEYS, "response")):
            if key - allowed:
                raise ValueError(f"{where}: entry {i}: unknown {part} keys {', '.join(sorted(key - allowed))}; "
                                 f"known: {', '.join(sorted(allowed))}")
        if not req.get("method") or not req.get("url"):
            raise ValueError(f"{where}: entry {i}: a request needs method and url")
    return data


def secret_header(name: str) -> bool:
    """Is a header of this name likely to carry a credential (Authorization, Cookie, X-Api-Key, ...)? Its value is
    never shown in a message."""
    low = str(name).lower()
    return any(w in low for w in _SECRET_HEADER_WORDS)


def shown(url: str) -> str:
    """A URL as a message shows it (as `dockitchen.publishers.net.shown` does): scheme, host, port and path, never the
    user part or the fragment, and the query as `?***`, where some services take their key."""
    try:
        u = urlsplit(str(url))
        host = u.hostname or ""
        port = u.port
    except ValueError:
        return "(a URL that cannot be read)"
    if ":" in host:
        host = f"[{host}]"
    return f"{u.scheme}://{host}{f':{port}' if port else ''}{u.path}{'?***' if u.query else ''}"


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _same_url(sent: str, want: str) -> bool:
    a, b = urlsplit(sent), urlsplit(want)
    return ((a.scheme, a.hostname, a.port or _DEFAULT_PORTS.get(a.scheme), a.path or "/")
            == (b.scheme, b.hostname, b.port or _DEFAULT_PORTS.get(b.scheme), b.path or "/")
            and sorted(parse_qsl(a.query, keep_blank_values=True)) == sorted(parse_qsl(b.query, keep_blank_values=True)))


_MASK = "***"


def _masked_json(value):
    """A JSON value with every value under a credential-like key (as `secret_header` reads names) replaced by ***."""
    if isinstance(value, dict):
        return {k: _MASK if secret_header(str(k)) else _masked_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked_json(v) for v in value]
    return value


def _masked_text(text: str) -> str:
    """A body as a message shows it: read as JSON or as a form (a=1&b=2), with credential-like values masked; any
    other text as it is."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    else:
        if isinstance(data, (dict, list)):
            return json.dumps(_masked_json(data), sort_keys=True)
    if "=" not in text:
        return text
    parts = []
    for piece in text.split("&"):
        name, eq, value = piece.partition("=")
        parts.append(f"{name}={_MASK}" if eq and secret_header(unquote_plus(name)) else piece)
    return "&".join(parts)


def _mismatch(sent: Sent, want: dict) -> str | None:
    """Why `sent` does not match the tape's request `want`, or None when it does."""
    if sent.method.upper() != str(want["method"]).upper() or not _same_url(sent.url, str(want["url"])):
        return f"expected {str(want['method']).upper()} {shown(want['url'])}"
    for name, value in (want.get("headers") or {}).items():
        got = sent.header(str(name))
        if got != str(value):
            if got is None:
                return f"header {name} not sent"
            if secret_header(str(name)):        # a credential's value is never shown, sent or expected
                return f"header {name}: the value sent differs from the tape's (not shown)"
            return f"header {name}: expected {value!r}, sent {got!r}"
    # bodies are shown with credential-like values (key, token, secret, password ...) masked, sent or expected
    if "json" in want:
        try:
            body = sent.json
        except ValueError:
            return f"expected a JSON body, sent {_masked_text(sent.text)[:200]!r}"
        if body != want["json"]:
            return f"JSON body differs: expected {json.dumps(_masked_json(want['json']), sort_keys=True)[:300]}, " \
                   f"sent {json.dumps(_masked_json(body), sort_keys=True)[:300]}"
    if "body" in want and sent.text != str(want["body"]):
        return f"body differs: expected {_masked_text(str(want['body']))[:200]!r}, " \
               f"sent {_masked_text(sent.text)[:200]!r}"
    if "body_contains" in want and str(want["body_contains"]) not in sent.text:
        return f"body does not contain {_masked_text(str(want['body_contains']))!r}: " \
               f"sent {_masked_text(sent.text)[:200]!r}"
    return None


def _raw_response(resp: dict) -> bytes:
    status = int(resp.get("status", 200))
    headers = {str(k): str(v) for k, v in (resp.get("headers") or {}).items()}
    if "json" in resp:
        body = json.dumps(resp["json"]).encode()
        if not any(k.lower() == "content-type" for k in headers):
            headers["Content-Type"] = "application/json"
    else:
        body = str(resp.get("body", "")).encode()
    headers = {k: v for k, v in headers.items() if k.lower() not in ("content-length", "transfer-encoding")}
    headers["Content-Length"] = str(len(body))
    reason = http.client.responses.get(status, "")
    lines = [f"HTTP/1.1 {status} {reason}", *(f"{k}: {v}" for k, v in headers.items()), "", ""]
    return "\r\n".join(lines).encode("latin-1") + body


class _Sock:
    """Enough of a socket for http.client.HTTPResponse to read a canned answer from."""

    def __init__(self, raw: bytes):
        self._raw = raw

    def makefile(self, *args, **kw):
        return io.BytesIO(self._raw)

    def close(self):
        pass


def _body_bytes(body) -> bytes:
    if body is None:
        return b""
    if isinstance(body, str):
        return body.encode("utf-8")
    if isinstance(body, (bytes, bytearray, memoryview)):
        return bytes(body)
    if hasattr(body, "read"):
        data = body.read()
        return data.encode("utf-8") if isinstance(data, str) else bytes(data)
    return b"".join(c.encode("utf-8") if isinstance(c, str) else bytes(c) for c in body)


class Tape:
    """A replay in progress: `requests` is what the code sent; `remaining` the entries not yet used."""

    def __init__(self, entries: list[dict]):
        self.entries = entries
        self.requests: list[Sent] = []
        self.failures: list[str] = []
        self._next = 0

    @property
    def remaining(self) -> list[dict]:
        return self.entries[self._next:]

    def _fail(self, message: str) -> UnexpectedRequest:
        self.failures.append(message)
        return UnexpectedRequest(message)

    def answer(self, sent: Sent) -> bytes:
        self.requests.append(sent)
        n = len(self.requests)
        if self._next >= len(self.entries):
            raise self._fail(f"unexpected request {n}: {sent.method} {shown(sent.url)}; the tape has only "
                             f"{len(self.entries)} entr{'y' if len(self.entries) == 1 else 'ies'}")
        want = self.entries[self._next]
        why = _mismatch(sent, want["request"])
        if why:
            raise self._fail(f"unexpected request {n}: {sent.method} {shown(sent.url)} does not match tape entry "
                             f"{self._next + 1}: {why}")
        self._next += 1
        return _raw_response(want.get("response") or {})

    def check(self) -> None:
        """Raise UnexpectedRequest for a failure the code swallowed, or for entries it never asked for."""
        if self.failures:
            raise UnexpectedRequest(self.failures[0] + (f" (and {len(self.failures) - 1} more)"
                                                        if len(self.failures) > 1 else ""))
        if self.remaining:
            left = ", ".join(f"{str(e['request']['method']).upper()} {shown(e['request']['url'])}"
                             for e in self.remaining)
            raise UnexpectedRequest(f"{len(self.remaining)} tape entr{'y was' if len(self.remaining) == 1 else 'ies were'}"
                                    f" never requested: {left}")


def _url_of(conn: http.client.HTTPConnection, target: str) -> str:
    """The URL a request went to. Through a proxy: plain http sends the whole URL as the target (its default port
    dropped); https tunnels with CONNECT (`set_tunnel`), so the host is the tunnel's, not the proxy's."""
    if "://" in target:
        u = urlsplit(target)
        try:
            port = u.port
        except ValueError:
            return target
        if port is not None and port == _DEFAULT_PORTS.get(u.scheme.lower()) and u.hostname:
            host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
            return urlunsplit((u.scheme, host, u.path, u.query, u.fragment))
        return target
    scheme = "https" if isinstance(conn, http.client.HTTPSConnection) else "http"
    host, port = conn.host, conn.port
    if getattr(conn, "_tunnel_host", None):          # an https request through a proxy: CONNECT to the real host
        host, port = conn._get_hostport(conn._tunnel_host, getattr(conn, "_tunnel_port", None))
    host = host if ":" not in host else f"[{host}]"
    default = _DEFAULT_PORTS[scheme]
    port = f":{port}" if port and port != default else ""
    return f"{scheme}://{host}{port}{target or '/'}"


def _no_network(t: Tape, what: str):
    """A stand-in that refuses: the attempt is recorded on the tape (Tape._fail), so code that catches the error still
    fails the replay when the block ends."""
    def refuse(*args, **kw):
        raise t._fail(f"{what} during a recorded-HTTP replay: send requests through http.client "
                      f"(urllib.request, dockitchen.publishers.net) so the tape can answer them")
    return refuse


def _patchable(owner, attr: str) -> bool:
    """Can `owner.attr` be replaced? The C socket type (`_socket.socket`) is immutable in CPython, so code that builds a
    `_socket.socket` itself, under the `socket` module, cannot be stopped; the module docstring says so."""
    try:
        setattr(owner, attr, getattr(owner, attr))
    except (TypeError, AttributeError):
        return False
    return True


@contextlib.contextmanager
def replay(tape, *, check_unused: bool = True) -> Iterator[Tape]:
    """Answer every HTTP request in the block from `tape` (a path to a YAML or JSON file, or a list of entries), in
    order, with no network. `check_unused=False` allows entries the code never asked for. See the module docstring."""
    t = Tape(_load(tape))
    if not _LOCK.acquire(blocking=False):
        raise RuntimeError("a recorded-HTTP replay is already running in this process; replays do not nest")
    patched = [(http.client.HTTPConnection, "request"), (http.client.HTTPConnection, "getresponse"),
               (http.client.HTTPConnection, "connect"), (socket.socket, "connect"), (socket.socket, "connect_ex"),
               (socket.socket, "sendto"), (socket, "getaddrinfo"), (socket, "create_connection")]
    c_type = [(_socket.socket, a) for a in ("connect", "connect_ex", "sendto") if _patchable(_socket.socket, a)]
    patched += c_type
    saved = {(owner, attr): vars(owner).get(attr, _INHERITED) for owner, attr in patched}

    def request(conn, method, url, body=None, headers=None, **kw):
        sent = Sent(str(method).upper(), _url_of(conn, url), {str(k): str(v) for k, v in (headers or {}).items()},
                    _body_bytes(body))
        conn._dk_answer = (sent.method, t.answer(sent))

    def getresponse(conn):
        method, raw = getattr(conn, "_dk_answer", (None, None))
        if raw is None:
            raise t._fail("getresponse() with no request sent through the replay")
        conn._dk_answer = (None, None)
        resp = http.client.HTTPResponse(_Sock(raw), method=method)
        resp.begin()
        return resp

    def refuse_inet(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            raise t._fail(f"a network connection to {address!r} during a recorded-HTTP replay: send requests "
                          f"through http.client (urllib.request, dockitchen.publishers.net) so the tape can "
                          f"answer them")

    def guarded(real):
        def connect(sock, address, *a, **kw):
            refuse_inet(sock, address)
            return real(sock, address, *a, **kw)
        return connect

    def guarded_sendto(real):
        def sendto(sock, data, *rest):         # sendto(data, address) or sendto(data, flags, address)
            if rest:
                refuse_inet(sock, rest[-1])
            return real(sock, data, *rest)
        return sendto

    reals = {(owner, attr): getattr(owner, attr) for owner, attr in patched}

    try:
        http.client.HTTPConnection.request = request
        http.client.HTTPConnection.getresponse = getresponse
        http.client.HTTPConnection.connect = _no_network(t, "an http.client connection outside request()")
        for owner in (socket.socket, *{o for o, _ in c_type}):
            for attr in ("connect", "connect_ex", "sendto"):
                if (owner, attr) in reals:
                    real = reals[(owner, attr)]
                    setattr(owner, attr, guarded_sendto(real) if attr == "sendto" else guarded(real))
        socket.getaddrinfo = _no_network(t, "a host name lookup")
        socket.create_connection = _no_network(t, "a network connection")
        yield t
    finally:
        for (owner, attr), value in saved.items():
            if value is _INHERITED:
                delattr(owner, attr)
            else:
                setattr(owner, attr, value)
        _LOCK.release()
    if check_unused or t.failures:
        t.check()
