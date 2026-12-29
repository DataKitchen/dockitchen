"""Outbound HTTP for destinations (0.7 P0): the checked way a destination sends a document, or a secret, to a host.

A destination's settings are workspace content: anyone who can push to the workspace or its org pack can point a
destination's `url` anywhere. Two rules hold every bundled destination, and every destination that sends through
`request` and reads its keys through `dockitchen.keys.get_for`, to what the server's admin allowed:

- **Secrets bound to hosts.** The server config's `publish.secrets` binds a `PUBLISH_*` secret to one host
  (`PUBLISH_GHOST_KEY: ghost.example.com`). `keys.get_for(name, url)` (which calls `check_secret_host`) refuses to
  hand out a bound secret for any other host, or over plain http to anything but a loopback address. A secret with
  no binding is handed out as before.
- **Outbound guard, on a server.** `request` never follows a redirect (a 3xx answer is refused), and on a server it
  refuses to connect to any address that is not public: loopback, private (RFC 1918, CGNAT), link-local, unique local
  (fc00::/7), unspecified, multicast, reserved, and the cloud metadata addresses (169.254.169.254, fd00:ec2::254 and
  friends). The host is resolved once and the connection goes to the address that was checked, so a name that
  resolves to a public address for the check and a private one for the connection (DNS rebinding) cannot get through.
  Every address a name resolves to must pass. An IPv6 address that carries an IPv4 one (IPv4-mapped `::ffff:0:0/96`,
  IPv4-translated `::ffff:0:0:0/96`, IPv4-compatible `::/96`, NAT64 `64:ff9b::/96`) is judged by that IPv4 address;
  the local-use NAT64 prefix `64:ff9b:1::/48`, whose IPv4 address cannot be told, is refused.
- **Proxies.** On a server, proxies from the environment are never used: the connection goes to the address that was
  checked. When that connection fails and a proxy is set, the error names the variable and says so (0.7.1). Off a server (no address rule), `request` uses `HTTPS_PROXY` / `HTTP_PROXY` / `NO_PROXY` (and the system's
  proxy settings) as urllib does.

Who is held where (`address_problem`):
- not on a server (`dockitchen publish` on your own computer): no address rule; your own code, your own network;
- a laptop server (`dockitchen start`, $DOCKITCHEN_LAPTOP=1): loopback is allowed, so local receivers work; the rest
  is refused;
- a team server: only public addresses, plus the hosts, addresses and networks the config's
  `publish.allow_private_hosts` lists (a name matches the URL's host exactly; an address or CIDR network matches what
  the name resolves to). Metadata addresses are refused even then.

The server hands its config to itself and its workers as $DOCKITCHEN_PUBLISH_SECRET_HOSTS (JSON object) and
$DOCKITCHEN_PUBLISH_ALLOW_PRIVATE (JSON list) (server/config.py publish_env, backends/env.py TUNING). This is a guard
for workspace content, not a sandbox for plugin code: a plugin that opens its own sockets is not held by it."""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import socket
import ssl
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

ENV_SECRET_HOSTS = "DOCKITCHEN_PUBLISH_SECRET_HOSTS"  # noqa: S105 (an env var name)
ENV_ALLOW_PRIVATE = "DOCKITCHEN_PUBLISH_ALLOW_PRIVATE"
ENV_LAPTOP = "DOCKITCHEN_LAPTOP"
TIMEOUT = 30
MAX_BODY = 1 << 20      # the most of an answer's body `request` reads

# Cloud metadata and host-agent endpoints: AWS (IMDS and the ECS task endpoints, IPv4 and IPv6), GCP and Azure IMDS
# (169.254.169.254), Azure's wire server, Alibaba Cloud. Refused on every server, whatever allow_private_hosts says.
METADATA = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254", "169.254.170.2", "169.254.170.23", "fd00:ec2::254", "fd00:ec2::23", "168.63.129.16",
    "100.100.100.200"))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """For urllib openers outside the publish path (notify.py): a 3xx answer is raised as an HTTPError."""

    def redirect_request(self, *args, **kw):
        return None


class Refused(ValueError):
    """A send the rules refuse: the message says which rule and how to change it, never a secret."""


@dataclass
class Response:
    status: int
    reason: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


def on_server() -> bool:
    """True in `dockitchen serve` and in the workers it starts."""
    return "1" in (os.environ.get("DOCKITCHEN_SERVER"), os.environ.get("DOCKITCHEN_SERVER_JOB"))


def on_laptop() -> bool:
    """True in a laptop server (`dockitchen start`) and its workers."""
    return os.environ.get(ENV_LAPTOP) == "1"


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
    """Why a request to `url` failed, as messages may show it: the error's reason with the URL as shown() shows it and
    its user part, password, query and fragment as `***`."""
    reason = str(getattr(err, "reason", err)).replace(url, shown(url))
    u = urlsplit(url)
    for part in (u.username, u.password, u.query, u.fragment):
        if part:
            reason = reason.replace(part, "***")
    return reason


def host_of(where: str) -> str:
    """The host of a URL (`https://ghost.example.com/x`) or of a bare host name, lowercased, without brackets, port or
    a trailing dot."""
    where = str(where or "").strip()
    host = urlsplit(where).hostname if "://" in where else where.strip("[]")
    return (host or "").lower().rstrip(".")


def _env_json(name: str, kind: type):
    raw = os.environ.get(name)
    if not raw:
        return kind()
    try:
        value = json.loads(raw)
    except ValueError:
        raise Refused(f"${name} is not valid JSON; the server sets it from its config's publish: section") from None
    if not isinstance(value, kind):
        raise Refused(f"${name} must be a JSON {kind.__name__}; the server sets it from its config's publish: section")
    return value


def secret_hosts() -> dict[str, str]:
    """{secret name: the one host it may be sent to}: the server config's `publish.secrets`."""
    return {str(k): host_of(str(v)) for k, v in _env_json(ENV_SECRET_HOSTS, dict).items()}


def allowed_private() -> tuple[str, ...]:
    """The server config's `publish.allow_private_hosts`: host names, addresses and CIDR networks."""
    return tuple(str(x).strip().lower() for x in _env_json(ENV_ALLOW_PRIVATE, list))


def bound_host(name: str) -> str | None:
    """The host secret `name` is bound to, or None when it is not bound."""
    return secret_hosts().get(name)


def _loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_secret_host(name: str, where: str) -> None:
    """Refused when secret `name` is bound to a host and `where` (a URL or a host) is another one, or is a plain http
    URL to anything but a loopback address (a bound secret never crosses the network in the clear)."""
    bound = bound_host(name)
    if bound is None:
        return
    host = host_of(where)
    if host != bound:
        raise Refused(f"secret {name} is bound to {bound} in the server config (publish.secrets), so it is never sent "
                      f"to {host or 'an address with no host'}; point the destination at {bound}, or change the "
                      f"binding")
    if "://" in str(where) and urlsplit(str(where).strip()).scheme.lower() != "https" and not _loopback(host):
        raise Refused(f"secret {name} is bound to {bound} in the server config (publish.secrets), so it goes only "
                      f"over https: make the destination's url https://{bound}/...")


def _allowed_by_config(host: str, ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    for entry in allowed_private():
        if entry == host:
            return True
        try:
            if ip in ipaddress.ip_network(entry.strip("[]"), strict=False):
                return True
        except ValueError:
            continue
    return False


def _kind(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """What makes `ip` not public ('a loopback address', ...), or None for a public address."""
    if ip in METADATA:
        return "a cloud metadata address"
    if ip.is_loopback:
        return "a loopback address"
    if ip.is_link_local:
        return "a link-local address"
    if ip.is_unspecified:
        return "an unspecified address"
    if ip.is_multicast:
        return "a multicast address"
    if ip.is_private:
        return "a private address"
    if not ip.is_global:
        return "an address that is not public"
    return None


_EMBEDS_V4 = tuple(ipaddress.ip_network(n) for n in ("::ffff:0:0/96", "::ffff:0:0:0/96", "64:ff9b::/96", "::/96"))
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address carries in its last 32 bits (IPv4-mapped, IPv4-translated, NAT64,
    IPv4-compatible), or None. `::` and `::1` are themselves, not IPv4-compatible addresses."""
    if ip in (ipaddress.IPv6Address("::"), ipaddress.IPv6Address("::1")):
        return None
    if any(ip in n for n in _EMBEDS_V4):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def address_problem(host: str, address: str) -> str | None:
    """Why a publish may not connect to `address` (what `host` resolved to), or None when it may. The rule of this
    process: see the module docstring."""
    if not on_server():
        return None
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64_LOCAL:
            return (f"{host} resolves to {ip}, a local-use NAT64 address whose IPv4 address cannot be told; a server "
                    f"never publishes there")
        ip = _embedded_v4(ip) or ip
    kind = _kind(ip)
    if kind is None:
        return None
    if ip in METADATA:
        return f"{host} resolves to {ip}, {kind}; a server never publishes there"
    if ip.is_loopback and on_laptop():
        return None
    if _allowed_by_config(host_of(host), ip):
        return None
    return (f"{host} resolves to {ip}, {kind}; a server publishes only to public addresses (list the host in the "
            f"server config's publish.allow_private_hosts to allow it)")


def resolve(host: str, port: int) -> list[tuple]:
    """The addresses to connect to for `host`:`port` (getaddrinfo's), every one of them checked: Refused when any
    is not allowed, so a name cannot mix a public address with a private one."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise OSError(f"cannot resolve {host}: {e.strerror or e}") from None
    for info in infos:
        problem = address_problem(host, info[4][0])
        if problem:
            raise Refused(problem)
    return infos


def _connect(host: str, port: int, timeout) -> socket.socket:
    last: OSError | None = None
    for family, kind, proto, _, sockaddr in resolve(host, port):
        sock = socket.socket(family, kind, proto)
        try:
            if timeout is not None:
                sock.settimeout(timeout)
            sock.connect(sockaddr)       # the address resolve() checked, never a second lookup
            return sock
        except OSError as e:
            sock.close()
            last = e
    raise last or OSError(f"cannot connect to {host}")


class _Plain(http.client.HTTPConnection):
    def connect(self):
        self.sock = _connect(self.host, self.port, self.timeout)


class _TLS(http.client.HTTPSConnection):
    def connect(self):
        sock = _connect(self.host, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)      # the certificate is for the name


def _proxy_for(scheme: str, host: str) -> str | None:
    """The proxy URL the environment (or the system's settings) gives for `scheme` and `host`, as urllib reads it, or
    None. Never on a server: there the connection goes only to the address that was checked."""
    if on_server():
        return None
    proxy = urllib.request.getproxies().get(scheme)
    if not proxy or urllib.request.proxy_bypass(host):
        return None
    return proxy if "://" in proxy else f"http://{proxy}"


def _proxy_var(scheme: str, host: str) -> str | None:
    """On a server: the proxy setting this process has for `scheme` and `host` but does not use (the variable's name,
    or 'a system proxy setting'), or None. Named in the error of a connection that failed, so an admin whose server
    reaches the internet only through a proxy learns why its publishes fail (0.7.1)."""
    if not on_server():
        return None
    try:
        if not urllib.request.getproxies().get(scheme) or urllib.request.proxy_bypass(host):
            return None
    except Exception:  # noqa: BLE001 - only a hint: never a reason to fail differently
        return None
    for name in (f"{scheme.upper()}_PROXY", f"{scheme}_proxy", "ALL_PROXY", "all_proxy"):
        if os.environ.get(name):
            return name
    return "a system proxy setting"


def _no_proxy_hint(var: str, host: str) -> str:
    return (f"{var} is set, but a DocKitchen server never sends a publish through a proxy (since 0.7): it connects "
            f"straight to {host}. Let the server reach {host} directly, or publish from your own computer "
            f"(`dockitchen publish` uses the proxy). See docs/server/upgrade.md, \"No proxy for destinations\"")


def _proxied(u, port: int, timeout, proxy: str) -> tuple[http.client.HTTPConnection, str, dict[str, str]]:
    """(the connection, the request target, extra headers) for a request through `proxy`: https tunnels through it
    (CONNECT), plain http sends the whole URL to it."""
    p = urlsplit(proxy)
    pport = p.port or (443 if p.scheme == "https" else 80)
    auth = {}
    if p.username:
        import base64
        from urllib.parse import unquote
        pair = f"{unquote(p.username)}:{unquote(p.password or '')}".encode()
        auth = {"Proxy-Authorization": "Basic " + base64.b64encode(pair).decode()}
    cls = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(p.hostname, pport, timeout=timeout, context=ssl.create_default_context())
        conn.set_tunnel(u.hostname, port, headers=auth)
        return conn, path, {}
    conn = cls(p.hostname, pport, timeout=timeout)
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return conn, f"http://{host}:{port}{path}", auth


def request(method: str, url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None,
            timeout: float = TIMEOUT, max_body: int = MAX_BODY) -> Response:
    """Send one HTTP request under the rules (module docstring) and return the answer, whatever its status but 3xx.

    Refused (a ValueError) when the URL is not http or https, when a server may not connect to what its host resolves
    to, or when the answer is a redirect. OSError (and http.client.HTTPException) when the connection fails: show it
    with `safe_reason`. On a server, proxies from the environment are not used; off a server they are, as urllib uses
    them. Read secrets for it with `keys.get_for(name, url)` with the same `url`."""
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Refused(f"{shown(url)} is not an http or https address")
    try:
        port = u.port
    except ValueError:
        raise Refused(f"{shown(url)} has a port that is not a number") from None
    port = port or (443 if u.scheme == "https" else 80)     # always given: an IPv6 literal's colons are not a port
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    sent = dict(headers or {})
    proxy = _proxy_for(u.scheme, u.hostname)
    if proxy:
        conn, path, extra = _proxied(u, port, timeout, proxy)
        sent.update(extra)
    elif u.scheme == "https":
        conn = _TLS(u.hostname, port, timeout=timeout, context=ssl.create_default_context())
    else:
        conn = _Plain(u.hostname, port, timeout=timeout)
    try:
        conn.request(method, path, body=data, headers=sent)
        resp = conn.getresponse()
        answer = Response(resp.status, resp.reason, {k.lower(): v for k, v in resp.getheaders()},
                          resp.read(max_body))
    except OSError as e:
        var = None if proxy else _proxy_var(u.scheme, u.hostname)
        if var is None:
            raise
        raise OSError(f"{e.strerror or e}; {_no_proxy_hint(var, u.hostname)}") from e
    finally:
        conn.close()
    if 300 <= answer.status < 400:
        where = answer.headers.get("location")
        to = f" to {shown(where)}" if where and "://" in where else ""
        raise Refused(f"{shown(url)} answered {answer.status}, a redirect{to}; a destination never follows a redirect: "
                      f"point it at the final address")
    return answer
