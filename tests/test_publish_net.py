"""0.7 P0: publish network safety (publishers/net.py): secrets bound to hosts, redirects refused, and on a server no
loopback, private or cloud metadata address, checked after DNS resolution."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dockitchen import keys
from dockitchen.publishers import net
from dockitchen.publishers.command import CommandDestination, secret_problems
from dockitchen.publishers.webhook import WebhookDestination


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB", net.ENV_LAPTOP, net.ENV_SECRET_HOSTS,
                 net.ENV_ALLOW_PRIVATE):
        monkeypatch.delenv(name, raising=False)


def server_mode(monkeypatch, *, laptop=False, secrets=None, allow=None):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    if laptop:
        monkeypatch.setenv(net.ENV_LAPTOP, "1")
    if secrets is not None:
        monkeypatch.setenv(net.ENV_SECRET_HOSTS, json.dumps(secrets))
    if allow is not None:
        monkeypatch.setenv(net.ENV_ALLOW_PRIVATE, json.dumps(allow))


@pytest.fixture
def receiver():
    """A local HTTP server: records (method, path, Host, Authorization); answers `state['status']` with
    `state['location']`."""
    seen, state = [], {"status": 200, "location": None}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(("POST", self.path, self.headers.get("Host"), self.headers.get("Authorization")))
            self.send_response(state["status"])
            if state["location"]:
                self.send_header("Location", state["location"])
            self.end_headers()
            self.wfile.write(b"ok")

        do_GET = do_POST

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port, seen, state
    srv.shutdown()
    srv.server_close()


class Doc:
    elements = []

    def render(self, markers=False):
        return ""


def fake_dns(monkeypatch, table):
    """getaddrinfo answers from `table` {name: [address, ...]}; records every lookup."""
    real = socket.getaddrinfo
    lookups = []

    def lookup(host, port, *a, **kw):
        lookups.append(host)
        if host not in table:
            return real(host, port, *a, **kw)
        out = []
        for addr in table[host]:
            fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
            out.append((fam, socket.SOCK_STREAM, 6, "", (addr, port) if fam == socket.AF_INET else (addr, port, 0, 0)))
        return out
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return lookups


# -- secrets bound to hosts -------------------------------------------------------------------------------------------

def test_bound_secret_only_for_its_host(monkeypatch):
    server_mode(monkeypatch, secrets={"PUBLISH_GHOST_KEY": "ghost.example.com"})
    monkeypatch.setenv("PUBLISH_GHOST_KEY", "k-123")
    assert keys.get_for("PUBLISH_GHOST_KEY", "https://ghost.example.com/ghost/api/admin/posts/") == "k-123"
    assert keys.get_for("PUBLISH_GHOST_KEY", "GHOST.example.com.") == "k-123"        # a host, any case, trailing dot
    for where in ("https://evil.example.net/x", "https://ghost.example.com.evil.net/", "http://10.0.0.5/",
                  "https://ghost.example.com@evil.example.net/"):
        with pytest.raises(net.Refused) as e:
            keys.get_for("PUBLISH_GHOST_KEY", where)
        assert "bound to ghost.example.com" in str(e.value) and "publish.secrets" in str(e.value)
        assert "k-123" not in str(e.value)


def test_unbound_secret_goes_anywhere(monkeypatch):
    server_mode(monkeypatch, secrets={"PUBLISH_GHOST_KEY": "ghost.example.com"})
    monkeypatch.setenv("PUBLISH_OTHER", "v")
    assert keys.get_for("PUBLISH_OTHER", "https://anywhere.example.org/") == "v"


def test_get_for_on_a_server_reads_only_publish_names_from_the_environment(monkeypatch):
    reads = []

    class Fake:
        @staticmethod
        def get_password(service, name):
            reads.append(name)
            return "from-keychain"
    monkeypatch.setattr(keys, "_keyring", lambda: Fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "model-key")
    monkeypatch.delenv("PUBLISH_ONLY_IN_KEYCHAIN", raising=False)
    server_mode(monkeypatch)
    with pytest.raises(net.Refused, match="starts with PUBLISH_"):
        keys.get_for("ANTHROPIC_API_KEY", "https://x.example.com/")
    assert keys.get_for("PUBLISH_ONLY_IN_KEYCHAIN", "https://x.example.com/") is None
    assert reads == []
    monkeypatch.delenv("DOCKITCHEN_SERVER")      # on your own computer: the environment, then the keychain
    assert keys.get_for("PUBLISH_ONLY_IN_KEYCHAIN", "https://x.example.com/") == "from-keychain"


def test_webhook_validate_shows_the_binding(monkeypatch):
    server_mode(monkeypatch, secrets={"PUBLISH_HOOK": "hooks.example.com"})
    dest = WebhookDestination()
    assert dest.validate({"url": "https://hooks.example.com/in", "secret": "PUBLISH_HOOK"}) == []
    problems = dest.validate({"url": "https://other.example.com/in", "secret": "PUBLISH_HOOK"})
    assert len(problems) == 1 and "bound to hooks.example.com" in problems[0]


def test_webhook_never_sends_a_bound_secret_elsewhere(monkeypatch, receiver):
    port, seen, _ = receiver
    server_mode(monkeypatch, laptop=True, secrets={"PUBLISH_HOOK": "hooks.example.com"})
    monkeypatch.setenv("PUBLISH_HOOK", "tok-999")
    with pytest.raises(ValueError, match="bound to hooks.example.com") as e:
        WebhookDestination().publish(Doc(), {"url": f"http://127.0.0.1:{port}/in", "secret": "PUBLISH_HOOK"})
    assert "tok-999" not in str(e.value) and seen == []


def test_command_may_not_use_a_bound_secret(monkeypatch):
    settings = {"argv": ["true"], "secret": "PUBLISH_GHOST_KEY", "files": ["x.py"]}
    assert secret_problems(settings) == []
    server_mode(monkeypatch, secrets={"PUBLISH_GHOST_KEY": "ghost.example.com"})
    problems = secret_problems(settings)
    assert len(problems) == 1 and "PUBLISH_GHOST_KEY (bound to ghost.example.com)" in problems[0]
    assert CommandDestination().validate(settings) == problems
    assert secret_problems({**settings, "secret": "PUBLISH_OTHER"}) == []


# -- the address rule -------------------------------------------------------------------------------------------------

REFUSED = {
    "127.0.0.1": "loopback", "127.8.9.1": "loopback", "::1": "loopback",
    "10.1.2.3": "private", "172.16.0.9": "private", "192.168.1.1": "private",
    "169.254.1.1": "link-local", "fe80::1": "link-local", "fc00::1": "private", "fd12:3456::1": "private",
    "169.254.169.254": "metadata", "169.254.170.2": "metadata", "fd00:ec2::254": "metadata",
    "100.100.100.200": "metadata", "168.63.129.16": "metadata",
    "::ffff:10.0.0.1": "private", "::ffff:169.254.169.254": "metadata", "100.64.0.1": "not public",
    "0.0.0.0": "unspecified", "::": "unspecified", "224.0.0.1": "multicast",
}


@pytest.mark.parametrize("address, kind", sorted(REFUSED.items()))
def test_server_refuses_addresses_that_are_not_public(monkeypatch, address, kind):
    server_mode(monkeypatch)
    problem = net.address_problem("h.example.com", address)
    assert problem and kind in problem


@pytest.mark.parametrize("address", ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111"])
def test_server_allows_public_addresses(monkeypatch, address):
    server_mode(monkeypatch)
    assert net.address_problem("h.example.com", address) is None


@pytest.mark.parametrize("address", sorted(REFUSED))
def test_no_address_rule_off_a_server(address):
    assert net.address_problem("h", address) is None


def test_laptop_server_allows_only_loopback(monkeypatch):
    server_mode(monkeypatch, laptop=True)
    assert net.address_problem("localhost", "127.0.0.1") is None
    assert net.address_problem("localhost", "::1") is None
    assert "private" in net.address_problem("nas", "192.168.1.10")
    assert "metadata" in net.address_problem("x", "169.254.169.254")


def test_allow_private_hosts_by_name_address_and_network(monkeypatch):
    server_mode(monkeypatch, allow=["wiki.internal", "10.9.9.9", "172.20.0.0/16", "fd00:1::/32"])
    assert net.address_problem("wiki.internal", "10.1.1.1") is None          # the name, whatever it resolves to
    assert net.address_problem("WIKI.internal.", "10.1.1.1") is None
    assert net.address_problem("other.internal", "10.9.9.9") is None         # the address
    assert net.address_problem("other.internal", "172.20.5.5") is None       # the network
    assert net.address_problem("other.internal", "fd00:1::5") is None
    assert "allow_private_hosts" in net.address_problem("other.internal", "10.1.1.1")
    assert "allow_private_hosts" in net.address_problem("other.internal", "127.0.0.1")


def test_metadata_refused_even_when_allowed(monkeypatch):
    server_mode(monkeypatch, allow=["meta.internal", "169.254.169.254", "169.254.0.0/16"])
    for host in ("meta.internal", "x"):
        assert "never publishes there" in net.address_problem(host, "169.254.169.254")
    assert net.address_problem("x", "169.254.3.3") is None          # the admin listed the network


def test_every_resolved_address_must_pass(monkeypatch):
    """A name that resolves to a public and a private address is refused: no picking the good one."""
    server_mode(monkeypatch)
    fake_dns(monkeypatch, {"mixed.example.com": ["93.184.216.34", "10.0.0.7"]})
    with pytest.raises(net.Refused, match="10.0.0.7"):
        net.resolve("mixed.example.com", 443)


def test_dns_rebinding_connects_to_the_checked_address(monkeypatch, receiver):
    """One lookup per request, and the socket connects to the address that lookup gave, so a second answer from the
    name's DNS server is never asked for. The Host header still names the host."""
    port, seen, _ = receiver
    lookups = fake_dns(monkeypatch, {"rebind.example.com": ["127.0.0.1"]})
    server_mode(monkeypatch, laptop=True)
    resp = net.request("POST", f"http://rebind.example.com:{port}/in?x=1", data=b"{}")
    assert resp.status == 200 and resp.body == b"ok"
    assert lookups == ["rebind.example.com"]
    assert seen == [("POST", "/in?x=1", f"rebind.example.com:{port}", None)]


def test_dns_rebinding_to_a_private_address_refused(monkeypatch, receiver):
    port, seen, _ = receiver
    fake_dns(monkeypatch, {"rebind.example.com": ["127.0.0.1"]})
    server_mode(monkeypatch)            # a team server: loopback is not allowed
    with pytest.raises(net.Refused, match="rebind.example.com resolves to 127.0.0.1, a loopback address"):
        net.request("POST", f"http://rebind.example.com:{port}/in", data=b"{}")
    assert seen == []


# -- redirects --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_refused(receiver, status):
    port, seen, state = receiver
    state.update(status=status, location=f"http://127.0.0.1:{port}/elsewhere?token=t-1")
    with pytest.raises(net.Refused) as e:
        net.request("POST", f"http://127.0.0.1:{port}/in", data=b"{}")
    assert f"answered {status}, a redirect to http://127.0.0.1:{port}/elsewhere" in str(e.value)
    assert "t-1" not in str(e.value)
    assert [p for _, p, _, _ in seen] == ["/in"]        # never followed


def test_bad_urls_refused():
    for url in ("ftp://x/y", "file:///etc/passwd", "http:///nohost", "http://x:notaport/"):
        with pytest.raises(net.Refused):
            net.request("GET", url)


# -- the webhook under the rules --------------------------------------------------------------------------------------

def test_webhook_on_a_team_server_refuses_loopback(monkeypatch, receiver):
    port, seen, _ = receiver
    server_mode(monkeypatch)
    with pytest.raises(ValueError, match="webhook refused: 127.0.0.1 resolves to 127.0.0.1, a loopback address"):
        WebhookDestination().publish(Doc(), {"url": f"http://127.0.0.1:{port}/in"})
    assert seen == []


def test_webhook_on_a_laptop_server_posts_to_loopback(monkeypatch, receiver):
    port, seen, _ = receiver
    server_mode(monkeypatch, laptop=True)
    monkeypatch.setenv("PUBLISH_HOOK", "tok-1")
    r = WebhookDestination().publish(Doc(), {"url": f"http://127.0.0.1:{port}/in", "secret": "PUBLISH_HOOK"})
    assert r.record == {"status": 200} and seen[0][3] == "Bearer tok-1"


def test_webhook_on_a_team_server_with_the_host_allowed(monkeypatch, receiver):
    port, seen, _ = receiver
    server_mode(monkeypatch, allow=["127.0.0.1"], secrets={"PUBLISH_HOOK": "127.0.0.1"})
    monkeypatch.setenv("PUBLISH_HOOK", "tok-2")
    r = WebhookDestination().publish(Doc(), {"url": f"http://127.0.0.1:{port}/in", "secret": "PUBLISH_HOOK"})
    assert r.record == {"status": 200} and seen[0][3] == "Bearer tok-2"


def test_webhook_redirect_refused(receiver):
    port, seen, state = receiver
    state.update(status=302, location="https://elsewhere.example.com/")
    with pytest.raises(ValueError, match="webhook refused: .* answered 302, a redirect"):
        WebhookDestination().publish(Doc(), {"url": f"http://127.0.0.1:{port}/in"})


def test_unreadable_rules_refuse(monkeypatch):
    server_mode(monkeypatch)
    monkeypatch.setenv(net.ENV_SECRET_HOSTS, "{not json")
    with pytest.raises(net.Refused, match="not valid JSON"):
        keys.get_for("PUBLISH_X", "https://x.example.com/")
