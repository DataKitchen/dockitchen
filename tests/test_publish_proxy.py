"""docs/server/upgrade.md, "No proxy for destinations": since 0.7 a server never sends a publish through HTTPS_PROXY or
HTTP_PROXY, so "a server that reaches the internet only through a proxy stops publishing", while `dockitchen publish`
on your own computer still uses the proxy. Checked here (0.7.1) with a tiny local proxy that records what reaches it,
and a destination the server cannot reach directly: a name that does not resolve, a connection refused (a firewall's
REJECT), and an address that does not answer (a firewall's DROP). The server's publish fails fast, and its message
names the proxy variable and points to the upgrade guide."""
import socket
import socketserver
import threading
import time

import pytest

from dockitchen.publishers import net
from dockitchen.publishers.webhook import WebhookDestination

PROXY_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY",
              "no_proxy")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB", net.ENV_LAPTOP, net.ENV_SECRET_HOSTS,
                 net.ENV_ALLOW_PRIVATE, *PROXY_VARS):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def proxy(monkeypatch):
    """A local proxy on 127.0.0.1, set as HTTP_PROXY and HTTPS_PROXY: records each request's first line; a plain http
    request gets 200 `via proxy`, a CONNECT gets 403 (it tunnels nowhere)."""
    seen: list[str] = []

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            first = self.rfile.readline().decode("latin-1").strip()
            seen.append(first)
            length = 0
            while (line := self.rfile.readline()) not in (b"\r\n", b"\n", b""):
                name, _, value = line.decode("latin-1").partition(":")
                if name.strip().lower() == "content-length":
                    length = int(value.strip())
            self.rfile.read(length)         # all of it: a body left unread resets the connection (Windows)
            if first.startswith("CONNECT "):
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            else:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\nConnection: close\r\n\r\nvia proxy")

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setenv("HTTP_PROXY", url)
    monkeypatch.setenv("HTTPS_PROXY", url)
    yield seen
    srv.shutdown()
    srv.server_close()


def fake_dns(monkeypatch, table):
    real = socket.getaddrinfo

    def lookup(host, port, *a, **kw):
        if host not in table:
            return real(host, port, *a, **kw)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port)) for addr in table[host]]
    monkeypatch.setattr(socket, "getaddrinfo", lookup)


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def says_proxy(message: str, var: str = "HTTPS_PROXY") -> bool:
    return var in message and "never sends a publish through a proxy" in message and "docs/server/upgrade.md" in message


# --- your own computer: the proxy is used ---

def test_on_your_own_computer_a_plain_http_publish_goes_through_the_proxy(proxy):
    r = net.request("POST", "http://dest.invalid/hook", data=b"x")
    assert (r.status, r.body) == (200, b"via proxy")
    assert proxy == ["POST http://dest.invalid:80/hook HTTP/1.1"]


def test_on_your_own_computer_an_https_publish_tunnels_through_the_proxy(proxy):
    with pytest.raises(OSError, match="403"):
        net.request("POST", "https://dest.invalid/hook", data=b"x")
    assert proxy == ["CONNECT dest.invalid:443 HTTP/1.0"] or proxy == ["CONNECT dest.invalid:443 HTTP/1.1"]


# --- a server: never the proxy; a destination it cannot reach directly fails fast and says why ---

def test_a_server_never_uses_the_proxy_and_a_name_it_cannot_resolve_says_so(monkeypatch, proxy):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    t0 = time.monotonic()
    with pytest.raises(OSError) as e:
        net.request("POST", "https://dest.invalid/hook", data=b"x")
    assert time.monotonic() - t0 < 10
    assert proxy == []
    assert "cannot resolve dest.invalid" in str(e.value) and says_proxy(str(e.value)), str(e.value)


def test_a_server_refused_directly_says_the_proxy_is_not_used(monkeypatch, proxy):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.setenv(net.ENV_ALLOW_PRIVATE, '["127.0.0.0/8"]')
    t0 = time.monotonic()
    with pytest.raises(OSError) as e:
        net.request("POST", f"http://127.0.0.1:{closed_port()}/hook", data=b"x")
    assert time.monotonic() - t0 < 10
    assert proxy == []
    assert says_proxy(str(e.value), "HTTP_PROXY"), str(e.value)      # plain http: the http proxy variable


def test_a_server_whose_direct_connection_goes_unanswered_stops_at_the_timeout(monkeypatch, proxy):
    """A firewall that drops direct traffic: the connection is given up after the request's timeout (30 s by default,
    2 s here), not later, and the message says the proxy is not used."""
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    fake_dns(monkeypatch, {"dest.example.com": ["10.255.255.1"]})       # not routed: no answer, or unreachable
    monkeypatch.setenv(net.ENV_ALLOW_PRIVATE, '["10.255.255.1"]')
    t0 = time.monotonic()
    with pytest.raises(OSError) as e:
        net.request("POST", "https://dest.example.com/hook", data=b"x", timeout=2)
    assert time.monotonic() - t0 < 6
    assert proxy == []
    assert says_proxy(str(e.value)), str(e.value)


def test_a_server_without_a_proxy_variable_says_nothing_about_proxies(monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    with pytest.raises(OSError) as e:
        net.request("POST", "https://dest.invalid/hook", data=b"x")
    assert "proxy" not in str(e.value).lower(), str(e.value)


def test_a_server_job_says_it_too(monkeypatch, proxy):
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")        # a job's worker, where publishes run
    with pytest.raises(OSError) as e:
        net.request("POST", "https://dest.invalid/hook", data=b"x")
    assert proxy == [] and says_proxy(str(e.value)), str(e.value)


def test_a_server_webhook_publish_names_the_proxy_in_its_error(monkeypatch, proxy):
    class Doc:
        elements = []

        def render(self, markers=False):
            return ""
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    with pytest.raises(ValueError) as e:
        WebhookDestination().publish(Doc(), {"url": "https://dest.invalid/in"})
    assert proxy == []
    assert str(e.value).startswith("webhook https://dest.invalid/in failed: cannot resolve dest.invalid")
    assert says_proxy(str(e.value)), str(e.value)
