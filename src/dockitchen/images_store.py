"""Image store and safe URL fetch for `dockitchen add-image` (images from the app, 2026-12-14).

`store_image` writes `images/out/<doc>-<slug>.<ext>` under a document's root after checking the bytes are a PNG, JPEG,
WebP or GIF (sniffed, never trusted from a name or Content-Type; SVG is refused because it can carry script) of at
most 10 MB. `fetch_url` gets the bytes of a user-supplied URL: the app passes it straight through, so it must not
reach the machine's loopback or private network. Each hop resolves the host once, refuses unless every address is
global, then connects to that exact address (no second lookup a rebinding DNS could answer differently), with the
Host header, SNI and certificate check still on the name. Redirects are followed by hand, at most 3, each re-checked.
Environment proxies are never used: a proxy would make the address check meaningless.
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

MAX_IMAGE_BYTES = 10_000_000
_REDIRECTS = {301, 302, 303, 307, 308}
_CHUNK = 64 * 1024
CUT_OFF = "the URL's answer was cut off"
_URL_SAFE = "/%?=&;:@!$'()*+,~-._"
# The one place a socket is opened; tests point a fake public address at a local server through it (2026-12-14).
_create_connection = socket.create_connection


class ImageInputError(ValueError):
    """The image or URL a user gave cannot be used; the message is shown to them as is."""


def sniff_type(data: bytes) -> str | None:
    """The image type from the first bytes: "png", "jpg", "webp", "gif", or None for anything else (SVG included)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def _mb(n: int) -> str:
    return f"{n / 1_000_000:g} MB"


def _slug(alt: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", alt.lower()).strip("-")[:40].rstrip("-")
    return s or "image"


def store_image(doc_root: Path, doc: str, alt: str, data: bytes) -> str:
    """Check `data` and write it as `images/out/<doc>-<slug>.<ext>` (-2, -3, ... if taken); returns that relative path."""
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageInputError(f"the image is larger than {_mb(MAX_IMAGE_BYTES)}")
    ext = sniff_type(data)
    if ext is None:
        raise ImageInputError("the file is not a PNG, JPEG, WebP or GIF")
    out = Path(doc_root) / "images" / "out"
    out.mkdir(parents=True, exist_ok=True)
    base = f"{doc}-{_slug(alt)}"
    n = 1
    while True:
        name = f"{base}.{ext}" if n == 1 else f"{base}-{n}.{ext}"
        try:
            with open(out / name, "xb") as f:  # exclusive create: two adds at once never overwrite each other
                f.write(data)
            return f"images/out/{name}"
        except FileExistsError:
            n += 1


def _is_public(addr: str) -> bool:
    # is_global alone passes multicast (224/4, ff0e::) and NAT64/compat forms of 127.0.0.1, so the spec's other
    # classes are refused by name too (2026-12-14).
    ip = ipaddress.ip_address(addr.split("%", 1)[0])  # drop an IPv6 zone id
    ips = [ip] + ([ip.ipv4_mapped] if getattr(ip, "ipv4_mapped", None) else [])
    return all(x.is_global and not (x.is_multicast or x.is_reserved or x.is_loopback or x.is_private
                                    or x.is_link_local or x.is_unspecified) for x in ips)


def _checked_address(resolve, host: str, port: int) -> str:
    """Resolve once; every address must be global. Returns the address to connect to."""
    try:
        infos = resolve(host, port, 0, socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as e:
        raise ImageInputError(f"could not resolve {host}: {e}") from None
    addrs = [info[4][0] for info in infos]
    if not addrs:
        raise ImageInputError(f"could not resolve {host}")
    for a in addrs:
        try:
            ok = _is_public(a)
        except ValueError:
            ok = False
        if not ok:
            raise ImageInputError(f"{host} resolves to {a}, which is not a public address")
    return addrs[0]


class _PinnedHTTP(http.client.HTTPConnection):
    """Talks to `ip` while every header still names the host."""

    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = _create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Talks TLS to `ip`; SNI and the certificate check use the host name."""

    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = _create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _shut(conn, held: list) -> None:
    """The watchdog's blow: end a hop that is still talking at the deadline, even one dripping a byte at a time.

    It shuts the socket captured after the request, not `conn.sock`: getresponse() sets that to None on
    `Connection: close`, while the response's makefile keeps the fd open and reading (review fix 2, 2026-12-14).
    """
    sock = held[0] if held else conn.sock  # conn.sock is None only before connect, which has its own timeout
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def fetch_url(url: str, *, max_bytes: int = MAX_IMAGE_BYTES, timeout: float = 20, resolve=socket.getaddrinfo,
              max_redirects: int = 3) -> bytes:
    """GET `url` and return at most `max_bytes` of body; refuses non-http(s), non-public addresses and slow answers.

    `timeout` bounds the whole fetch, redirects included: each recv gets only the time left, and a watchdog shuts the
    socket at the deadline, so a server dripping bytes (headers or body) cannot stretch it (review fix, 2026-12-14).
    """
    deadline = time.monotonic() + timeout
    too_slow = f"the URL did not answer within {timeout:g} s"

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise ImageInputError(too_slow)
        return left

    for _hop in range(max_redirects + 1):
        try:
            parts = urlsplit(url)
            scheme, hostname = parts.scheme.lower(), parts.hostname
        except ValueError:  # e.g. "http://[::1/x"
            raise ImageInputError(f"not a valid URL: {url[:200]!r}") from None
        if scheme not in ("http", "https") or not hostname:
            raise ImageInputError(f"only http and https URLs can be fetched, not {url[:200]!r}")
        try:
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError:
            raise ImageInputError(f"the URL has a bad port: {url[:200]!r}") from None
        host = hostname
        ip = _checked_address(resolve, host, port)
        conn_cls = _PinnedHTTPS if scheme == "https" else _PinnedHTTP
        conn = conn_cls(host, port, ip, remaining())
        held: list = []
        watchdog = threading.Timer(remaining(), _shut, (conn, held))
        watchdog.daemon = True
        watchdog.start()
        try:
            # Non-ASCII paths go out percent-encoded (http.client would raise UnicodeEncodeError); existing %xx stay.
            path = quote(parts.path or "/", safe=_URL_SAFE)
            if parts.query:
                path += "?" + quote(parts.query, safe=_URL_SAFE)
            conn.request("GET", path, headers={"User-Agent": "dockitchen", "Accept": "image/*"})
            sock = conn.sock  # kept: getresponse() sets conn.sock to None when the server will close
            held.append(sock)
            sock.settimeout(remaining())
            resp = conn.getresponse()
            if resp.status in _REDIRECTS:
                location = resp.getheader("Location")
                if not location:
                    raise ImageInputError(f"the URL answered {resp.status} without a Location")
                url = urljoin(url, location.strip())
                continue
            if resp.status != 200:
                raise ImageInputError(f"the URL answered {resp.status}")
            length = resp.getheader("Content-Length")
            if length and length.isdigit() and int(length) > max_bytes:
                raise ImageInputError(f"the image is larger than {_mb(max_bytes)}")
            body = bytearray()
            while len(body) <= max_bytes and not resp.isclosed():  # closed = the whole body is in, fd released
                sock.settimeout(remaining())
                chunk = resp.read1(min(_CHUNK, max_bytes + 1 - len(body)))  # one recv, so the timeout above holds
                if not chunk:
                    break
                body += chunk
            if len(body) > max_bytes:
                raise ImageInputError(f"the image is larger than {_mb(max_bytes)}")
            remaining()  # a read the watchdog cut short ends like a clean b"": past the deadline it is a timeout
            if length and length.isdigit() and len(body) < int(length):
                raise ImageInputError(CUT_OFF)
            return bytes(body)
        except ImageInputError:
            raise
        except http.client.IncompleteRead:
            remaining()
            raise ImageInputError(CUT_OFF) from None
        except (socket.timeout, TimeoutError):
            raise ImageInputError(too_slow) from None
        except (OSError, UnicodeError, ValueError, http.client.HTTPException) as e:
            if time.monotonic() >= deadline:  # the watchdog shut the socket: report it as the timeout it is
                raise ImageInputError(too_slow) from None
            raise ImageInputError(f"could not fetch the URL: {e}") from None
        finally:
            watchdog.cancel()
            conn.close()
    raise ImageInputError(f"the URL redirected more than {max_redirects} times")
