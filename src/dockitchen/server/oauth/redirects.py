"""The only redirect URIs a client may register: plain http on a loopback address, with an explicit port.

Claude Code (and the MCP SDK client) listen on an ephemeral loopback port for the authorization code and register
exactly that callback, so nothing else is ever needed. Exactly three forms are accepted, matched as text rather than
parsed, so no reading of the URI by a browser can differ from the one checked here:

- `http://127.0.0.1:<port>/…`
- `http://localhost:<port>/…`
- `http://[::1]:<port>/…`

`<port>` is 1 to 65535 with no leading zero, the path starts with `/`, and the rest is printable ASCII with no
backslash, no fragment and no space. Anything else (https, another loopback spelling such as `127.0.0.2` or
`[::ffff:127.0.0.1]`, user info, a missing port) is refused.
"""
from __future__ import annotations

import re

MAX_LENGTH = 512
_LOOPBACK = re.compile(r"http://(?:127\.0\.0\.1|localhost|\[::1\]):([1-9][0-9]{0,4})/[!-~]*")
_FORBIDDEN = re.compile(r"[\\#]")


def is_loopback_redirect(uri) -> bool:
    """True when `uri` is one of the three loopback forms above."""
    if not isinstance(uri, str) or len(uri) > MAX_LENGTH:
        return False
    m = _LOOPBACK.fullmatch(uri)
    if m is None or _FORBIDDEN.search(uri):
        return False
    return 1 <= int(m.group(1)) <= 65535


def host_port(uri: str) -> str:
    """`127.0.0.1:53682` for `http://127.0.0.1:53682/callback`: what the consent page shows the person."""
    return uri.split("://", 1)[1].split("/", 1)[0]
