"""Image store and the URL fetch that refuses non-public addresses (images from the app, Task 2, 2026-12-14)."""
from __future__ import annotations

import http.client
import http.server
import socket
import ssl
import threading
import time

import pytest

from dockitchen import images_store
from dockitchen.images_store import ImageInputError, fetch_url, sniff_type, store_image

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PUBLIC_IP = "93.184.216.34"  # a global address the fake resolver hands out; connections to it reach the test server


def _info(*ips):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80)) for ip in ips]


def _fake_resolve(table):
    def resolve(host, port, *a, **k):
        if host not in table:
            raise socket.gaierror(f"unknown host {host}")
        return _info(*table[host])
    return resolve


@pytest.fixture
def server(monkeypatch):
    """A 127.0.0.1 server; `routes` maps a path to (status, headers, body). Connections to PUBLIC_IP go to it."""
    routes, seen = {}, []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Host")))
            status, headers, body = routes.get(self.path, (404, {}, b""))
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    real = images_store._create_connection

    def route(addr, *a, **k):  # the test's stand-in for the network: PUBLIC_IP is this server, nothing else is dialled
        ip, p = addr
        assert ip == PUBLIC_IP, f"test tried to dial {ip}"
        return real(("127.0.0.1", p), *a, **k)

    monkeypatch.setattr(images_store, "_create_connection", route)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port, routes, seen
    httpd.shutdown()
    httpd.server_close()


def test_sniff_types():
    assert sniff_type(PNG) == "png"
    assert sniff_type(b"\xff\xd8\xff\xe0" + b"\x00" * 16) == "jpg"
    assert sniff_type(b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16) == "webp"
    assert sniff_type(b"GIF89a" + b"\x00" * 16) == "gif"
    assert sniff_type(b"GIF87a" + b"\x00" * 16) == "gif"
    assert sniff_type(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>') is None
    assert sniff_type(b"\x13\x37random bytes") is None
    assert sniff_type(b"") is None


def test_store_image_names_and_suffix(tmp_path):
    assert store_image(tmp_path, "doc", "Six clauses, one YAML file", PNG) == "images/out/doc-six-clauses-one-yaml-file.png"
    assert (tmp_path / "images/out/doc-six-clauses-one-yaml-file.png").read_bytes() == PNG
    assert store_image(tmp_path, "doc", "Six clauses, one YAML file", PNG) == "images/out/doc-six-clauses-one-yaml-file-2.png"
    assert store_image(tmp_path, "doc", "Six clauses, one YAML file", PNG) == "images/out/doc-six-clauses-one-yaml-file-3.png"
    assert store_image(tmp_path, "doc", "!!!", PNG) == "images/out/doc-image.png"
    assert store_image(tmp_path, "doc", "x", b"\xff\xd8\xff\xe0" + b"\x00" * 8) == "images/out/doc-x.jpg"
    long = store_image(tmp_path, "doc", "a" * 30 + " " + "b" * 30, PNG)
    slug = long[len("images/out/doc-"):-len(".png")]
    assert len(slug) <= 40 and not slug.endswith("-") and set(slug) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")


def test_store_refuses_unknown_and_too_big(tmp_path):
    with pytest.raises(ImageInputError, match="not a PNG, JPEG, WebP or GIF"):
        store_image(tmp_path, "doc", "svg", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    with pytest.raises(ImageInputError, match="larger than 10 MB"):
        store_image(tmp_path, "doc", "big", PNG + b"\x00" * (10_000_001 - len(PNG)))
    assert not (tmp_path / "images/out").exists() or not any((tmp_path / "images/out").iterdir())


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x", "gopher://x/", "javascript:alert(1)", "//x/y.png"])
def test_fetch_refuses_bad_scheme(url):
    def resolve(*a, **k):
        raise AssertionError("a refused scheme must not be resolved")
    with pytest.raises(ImageInputError, match="only http and https URLs"):
        fetch_url(url, resolve=resolve)


def test_fetch_refuses_private_redirect(server):
    port, routes, seen = server
    routes["/start.png"] = (302, {"Location": f"http://127.0.0.1:{port}/x.png"}, b"")
    routes["/x.png"] = (200, {}, PNG)
    resolve = _fake_resolve({"acme.example": [PUBLIC_IP], "127.0.0.1": ["127.0.0.1"]})
    with pytest.raises(ImageInputError, match="not a public address"):
        fetch_url(f"http://acme.example:{port}/start.png", resolve=resolve)
    assert [p for p, _ in seen] == ["/start.png"]  # the private target was never requested


def test_fetch_refuses_relative_redirect_to_private_host(server):
    port, routes, seen = server
    routes["/start.png"] = (301, {"Location": f"//intranet.acme:{port}/x.png"}, b"")
    resolve = _fake_resolve({"acme.example": [PUBLIC_IP], "intranet.acme": ["192.168.1.7"]})
    with pytest.raises(ImageInputError, match="not a public address"):
        fetch_url(f"http://acme.example:{port}/start.png", resolve=resolve)


def test_fetch_refuses_redirect_to_bad_scheme(server):
    port, routes, _ = server
    routes["/start.png"] = (302, {"Location": "file:///etc/passwd"}, b"")
    with pytest.raises(ImageInputError, match="only http and https URLs"):
        fetch_url(f"http://acme.example:{port}/start.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}))


def test_fetch_refuses_too_many_redirects(server):
    port, routes, seen = server
    for i in range(5):
        routes[f"/r{i}"] = (302, {"Location": f"/r{i + 1}"}, b"")
    with pytest.raises(ImageInputError, match="redirect"):
        fetch_url(f"http://acme.example:{port}/r0", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}))
    assert len(seen) == 4  # the first request and three redirects


@pytest.mark.parametrize("ips", [
    [PUBLIC_IP, "10.0.0.5"], ["127.0.0.1"], ["169.254.169.254"], ["::1"], ["::ffff:127.0.0.1"], ["fe80::1"],
    ["224.0.0.1"], ["ff0e::1"], ["0.0.0.0"], ["100.64.0.1"], ["240.0.0.1"], ["64:ff9b::7f00:1"], ["::127.0.0.1"],
])
def test_fetch_refuses_mixed_resolution(ips):
    with pytest.raises(ImageInputError, match="not a public address"):
        fetch_url("http://acme.example/x.png", resolve=_fake_resolve({"acme.example": ips}))


def test_fetch_refuses_unresolvable():
    with pytest.raises(ImageInputError, match="could not resolve nowhere.acme"):
        fetch_url("http://nowhere.acme/x.png", resolve=_fake_resolve({}))


def test_fetch_ok(server):
    port, routes, seen = server
    routes["/x.png"] = (200, {"Content-Type": "image/png"}, PNG)
    assert fetch_url(f"http://acme.example:{port}/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]})) == PNG
    assert seen == [("/x.png", f"acme.example:{port}")]  # Host is the name, though the connection went to the IP


def test_fetch_follows_public_redirect(server):
    port, routes, _ = server
    routes["/old.png"] = (301, {"Location": "/x.png"}, b"")
    routes["/x.png"] = (200, {}, PNG)
    assert fetch_url(f"http://acme.example:{port}/old.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]})) == PNG


def test_fetch_http_error_and_size(server):
    port, routes, _ = server
    routes["/big.png"] = (200, {}, PNG + b"\x00" * 100)
    resolve = _fake_resolve({"acme.example": [PUBLIC_IP]})
    with pytest.raises(ImageInputError, match="the URL answered 404"):
        fetch_url(f"http://acme.example:{port}/missing.png", resolve=resolve)
    with pytest.raises(ImageInputError, match="larger than"):
        fetch_url(f"http://acme.example:{port}/big.png", resolve=resolve, max_bytes=50)


def test_fetch_timeout(monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)  # accepts the connection in the backlog and never answers
    port = listener.getsockname()[1]
    real = images_store._create_connection
    monkeypatch.setattr(images_store, "_create_connection", _only_public(real, port))
    try:
        with pytest.raises(ImageInputError, match="did not answer within 0.5 s"):
            fetch_url(f"http://acme.example:{port}/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}),
                      timeout=0.5)
    finally:
        listener.close()


def test_https_connection_pins_address_and_keeps_name(monkeypatch):
    opened = []

    class FakeCtx:
        real = ssl.create_default_context()  # what the code asked for; the asserts below check it verifies

        def __getattr__(self, name):  # http.client on 3.11 reads verify_mode and friends off the context
            return getattr(self.real, name)

        def wrap_socket(self, sock, server_hostname):
            opened.append(server_hostname)
            raise ssl.SSLError("stop here")

    monkeypatch.setattr(images_store, "_create_connection", lambda addr, *a, **k: opened.append(addr) or object())
    made = []
    monkeypatch.setattr(images_store.ssl, "create_default_context", lambda: made.append(FakeCtx()) or made[-1])
    with pytest.raises(ImageInputError, match="could not fetch"):
        fetch_url("https://acme.example/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}))
    assert opened == [(PUBLIC_IP, 443), "acme.example"]
    ctx = made[0].real
    assert ctx.check_hostname is True and ctx.verify_mode == ssl.CERT_REQUIRED


def _only_public(real, port):
    def dial(addr, *a, **k):
        assert addr[0] == PUBLIC_IP, f"test tried to dial {addr[0]}"
        return real(("127.0.0.1", port), *a, **k)
    return dial


def _raw_server(monkeypatch, answer):
    """A one-shot socket server running `answer(conn)` after reading the request; PUBLIC_IP dials reach it."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve():
        try:
            c, _ = listener.accept()
            c.recv(65536)
            answer(c)
            c.close()
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setattr(images_store, "_create_connection", _only_public(images_store._create_connection, port))
    return listener, port


def _drip(head: bytes, body: bytes, gap: float = 0.2):
    """Send `head` at once, then `body` one byte every `gap` seconds: each recv returns quickly, none times out."""
    def answer(c):
        try:
            c.sendall(head)
            for b in body:
                time.sleep(gap)
                c.sendall(bytes([b]))
        except OSError:
            pass
    return answer


@pytest.mark.parametrize("dripping", ["body", "headers"])
def test_fetch_whole_timeout_holds_against_a_drip(monkeypatch, dripping):
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n"
    answer = _drip(head, b"x" * 20) if dripping == "body" else _drip(b"", head)
    listener, port = _raw_server(monkeypatch, answer)
    t = time.monotonic()
    try:
        with pytest.raises(ImageInputError, match="did not answer within 0.5 s"):
            fetch_url(f"http://acme.example:{port}/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}),
                      timeout=0.5)
    finally:
        listener.close()
    assert time.monotonic() - t < 1.0


def test_fetch_non_ascii_url(server):
    port, routes, seen = server
    routes["/caf%C3%A9.png?w=caf%C3%A9"] = (200, {}, PNG)
    got = fetch_url(f"http://acme.example:{port}/café.png?w=café", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}))
    assert got == PNG and seen[0][0] == "/caf%C3%A9.png?w=caf%C3%A9"


def test_fetch_wraps_protocol_errors(monkeypatch):
    listener, port = _raw_server(monkeypatch, lambda c: c.sendall(b"\xff\xfe not http at all\r\n\r\n"))
    try:
        with pytest.raises(ImageInputError, match="could not fetch the URL"):
            fetch_url(f"http://acme.example:{port}/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}),
                      timeout=5)
    finally:
        listener.close()


def test_fetch_wraps_unicode_errors_from_the_request(monkeypatch):
    def boom(self, *a, **k):
        raise UnicodeEncodeError("ascii", "é", 0, 1, "ordinal not in range(128)")
    monkeypatch.setattr(images_store._PinnedHTTP, "request", boom)
    with pytest.raises(ImageInputError, match="could not fetch the URL"):
        fetch_url("http://acme.example/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}))


_CHUNKED_CLOSE = b"HTTP/1.1 200 OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n"


@pytest.mark.parametrize("label,head,drip", [
    ("chunk-size line", _CHUNKED_CLOSE, b"0" * 30 + b"\r\n"),
    ("trailers", _CHUNKED_CLOSE + b"4\r\nabcd\r\n0\r\n", b"X: y\r\n" * 10),
    ("keep-alive trailers", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\nabcd\r\n0\r\n", b"X: y\r\n" * 10),
])
def test_fetch_deadline_holds_for_chunked_drip(monkeypatch, label, head, drip):
    # Connection: close makes getresponse() drop conn.sock; the watchdog must still reach the socket (2026-12-14).
    listener, port = _raw_server(monkeypatch, _drip(head, drip, gap=0.1))
    t = time.monotonic()
    try:
        with pytest.raises(ImageInputError, match="did not answer within 0.5 s"):
            fetch_url(f"http://acme.example:{port}/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}),
                      timeout=0.5)
    finally:
        listener.close()
    assert time.monotonic() - t < 1.0, label


def test_fetch_short_body_is_cut_off(monkeypatch):
    head = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 20\r\n\r\n"
    listener, port = _raw_server(monkeypatch, lambda c: c.sendall(head + PNG[:5]))
    try:
        with pytest.raises(ImageInputError, match="the URL's answer was cut off"):
            fetch_url(f"http://acme.example:{port}/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}),
                      timeout=5)
    finally:
        listener.close()


def test_fetch_read_ended_by_the_watchdog_is_a_timeout(server, monkeypatch):
    # The watchdog's shutdown can make read1 return a clean b"": past the deadline that is a timeout, not a body.
    port, routes, _ = server
    routes["/x.png"] = (200, {}, PNG)

    def late_eof(self, n=-1):
        time.sleep(0.6)
        return b""
    monkeypatch.setattr(http.client.HTTPResponse, "read1", late_eof)
    with pytest.raises(ImageInputError, match="did not answer within 0.5 s"):
        fetch_url(f"http://acme.example:{port}/x.png", resolve=_fake_resolve({"acme.example": [PUBLIC_IP]}),
                  timeout=0.5)


@pytest.mark.parametrize("url", ["http://[::1/x", "http://[not-an-ip]/x"])
def test_fetch_refuses_malformed_url(url):
    with pytest.raises(ImageInputError, match="not a valid URL"):
        fetch_url(url, resolve=_fake_resolve({}))
