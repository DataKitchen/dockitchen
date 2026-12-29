"""0.7.3 (Snyk Code: open redirect in signin.html): the pages check a redirect the server sends before following it.

signin.html follows `next` only when it is a path on this server (`safeNext`, the twin of signin.safe_next), the
account menu's sign-out the same (`sameOrigin` in core.js), and the consent page only the three loopback callback
forms (`loopback`, the twin of oauth/redirects.py). Each function is cut out of its file and run in node."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from dockitchen.server.oauth import redirects
from dockitchen.server.signin import safe_next

STATIC = Path(__file__).resolve().parents[2] / "src" / "dockitchen" / "app" / "static"

PATHS = ["/", "/documents/x?y=1", "/oauth/authorize?client_id=a&redirect_uri=http%3A%2F%2F127.0.0.1%3A5%2Fcb",
         "//evil.example/x", "/\\evil.example", "https://evil.example", "javascript:alert(1)", "", "evil.example",
         "/\t/evil.example", "/\n/evil.example", " /x", "/x y", "/caf\u00e9", "\\\\evil.example", "http:/x", None, 5]
CALLBACKS = ["http://127.0.0.1:53682/callback?code=x&state=y", "http://localhost:1/", "http://[::1]:65535/cb",
             "https://127.0.0.1:5/cb", "http://127.0.0.1/cb", "http://127.0.0.2:5/cb", "http://evil.example:5/cb",
             "http://127.0.0.1:5/cb#x", "http://127.0.0.1:5/c\\b", "http://127.0.0.1:05/cb", "javascript:alert(1)",
             "http://127.0.0.1:5@evil.example/cb", "//127.0.0.1:5/cb", "", None]


def _function(file: str, name: str) -> str:
    text = (STATIC / file).read_text(encoding="utf-8")
    m = re.search(rf"^( *)function {name}\(.*?^\1\}}$", text, re.S | re.M)
    assert m, f"no function {name} in {file}"
    return m.group(0)


def _run(file: str, name: str, values: list) -> list:
    if shutil.which("node") is None:
        pytest.skip("needs node")
    js = _function(file, name) + f"\nprocess.stdout.write(JSON.stringify({json.dumps(values)}.map({name})));"
    return json.loads(subprocess.run(["node", "-e", js], check=True, capture_output=True, text=True).stdout)


def _server_path(v):
    return safe_next(v) if isinstance(v, str) else "/"


def test_signin_page_follows_only_a_path_on_this_server():
    assert _run("signin.html", "safeNext", PATHS) == [_server_path(v) for v in PATHS]


def test_signin_page_never_follows_next_unchecked():
    text = (STATIC / "signin.html").read_text(encoding="utf-8")
    assigns = re.findall(r"location\.(?:assign|replace|href)\b[^;]*", text)
    assert len(assigns) == 3 and all(a == "location.assign(safeNext(data.next))" for a in assigns), assigns


def test_sign_out_follows_only_a_path_on_this_server():
    got = _run("core.js", "sameOrigin", PATHS)
    assert got == [(safe_next(v) if isinstance(v, str) and safe_next(v) == v else None) for v in PATHS]


def test_consent_page_follows_only_a_loopback_callback():
    """The answer's redirect is the registered callback plus code and state: the page's limit is the server's own
    MAX_ANSWER_LENGTH (the callback's 512 characters and a state of MAX_STATE bytes, percent-encoded)."""
    base = "http://127.0.0.1:5/cb?code=" + "c" * 48 + "&state="
    edge = [base + "s" * (redirects.MAX_ANSWER_LENGTH - len(base)), base + "s" * (redirects.MAX_ANSWER_LENGTH - len(base) + 1)]
    values = CALLBACKS + edge
    assert _run("consent.html", "loopback", values) == [redirects.is_loopback_answer(v) for v in values]
    assert [redirects.is_loopback_answer(v) for v in edge] == [True, False]
    longest = "http://127.0.0.1:5/" + "p" * (redirects.MAX_LENGTH - len("http://127.0.0.1:5/"))
    assert redirects.is_loopback_redirect(longest)
    answer = longest + "?code=" + "c" * 48 + "&state=" + "%E2%82%AC" * (redirects.MAX_STATE // 3)
    assert redirects.is_loopback_answer(answer)      # the longest callback, with the longest state, is followed
    assert "location.assign(data.redirect)" in (STATIC / "consent.html").read_text(encoding="utf-8")
    assert "loopback(data.redirect)" in (STATIC / "consent.html").read_text(encoding="utf-8")


def test_consent_page_says_a_refused_redirect_is_refused():
    """A 200 answer whose redirect fails the check is not a failed sign-in with a status code: the page says it
    refused the redirect."""
    text = (STATIC / "consent.html").read_text(encoding="utf-8")
    assert "a redirect this page refuses to follow" in text
    assert "response.ok\n        ? " in text
