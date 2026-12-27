"""dockitchen.testing.recorded: replay saved HTTP exchanges with no network (0.7 P4)."""
import json
import socket
import urllib.error
import urllib.request

import pytest

from dockitchen.testing import recorded

POST = {"request": {"method": "POST", "url": "https://blog.example.com/api/posts?b=2&a=1",
                    "headers": {"authorization": "Bearer k1"}, "json": {"title": "Hi"}},
        "response": {"status": 201, "json": {"id": "p1"}}}


def _post(url, body, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read())


def test_replays_a_matching_request_and_records_what_was_sent():
    with recorded.replay([POST]) as tape:
        status, body = _post("https://blog.example.com/api/posts?a=1&b=2", {"title": "Hi"},
                             {"Authorization": "Bearer k1"})
    assert (status, body) == (201, {"id": "p1"})
    sent = tape.requests[0]
    assert sent.method == "POST" and sent.json == {"title": "Hi"} and sent.header("AUTHORIZATION") == "Bearer k1"


def test_a_yaml_tape_file(tmp_path):
    tape = tmp_path / "t.yaml"
    tape.write_text("- request: {method: GET, url: 'http://h.example:8080/x'}\n"
                    "  response: {status: 404, body: gone}\n")
    with recorded.replay(tape):
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen("http://h.example:8080/x", timeout=5)
    assert e.value.code == 404 and e.value.read() == b"gone"


@pytest.mark.parametrize("change, why", [
    ({"url": "https://blog.example.com/api/other"}, "expected POST https://blog.example.com/api/posts"),
    ({"headers": {"Authorization": "Bearer wrong"}}, "header authorization"),
    ({"body": {"title": "Bye"}}, "JSON body differs"),
])
def test_a_request_that_does_not_match_fails_clearly(change, why):
    url = change.get("url", "https://blog.example.com/api/posts?a=1&b=2")
    with pytest.raises(recorded.UnexpectedRequest, match=why):
        with recorded.replay([POST]):
            _post(url, change.get("body", {"title": "Hi"}), change.get("headers", {"Authorization": "Bearer k1"}))


def test_a_swallowed_mismatch_is_still_reported_when_the_block_ends():
    with pytest.raises(recorded.UnexpectedRequest, match="unexpected request 1: GET"):
        with recorded.replay([POST]):
            try:
                urllib.request.urlopen("https://blog.example.com/elsewhere", timeout=5)
            except Exception:  # noqa: BLE001 - a destination that wraps every error
                pass


def test_a_request_past_the_end_and_an_unused_entry_fail():
    with pytest.raises(recorded.UnexpectedRequest, match="the tape has only 0 entries"):
        with recorded.replay([]):
            urllib.request.urlopen("https://blog.example.com/", timeout=5)
    with pytest.raises(recorded.UnexpectedRequest, match="never requested: POST"):
        with recorded.replay([POST]):
            pass
    with recorded.replay([POST], check_unused=False):
        pass


def test_no_network_inside_a_replay_and_everything_restored_after():
    before = (socket.socket.connect, socket.getaddrinfo, socket.create_connection)
    with pytest.raises(recorded.UnexpectedRequest, match="network connection"):
        with recorded.replay([]):
            with socket.socket() as s:
                s.connect(("192.0.2.1", 80))
    with pytest.raises(recorded.UnexpectedRequest, match="host name lookup"):
        with recorded.replay([]):
            socket.getaddrinfo("example.com", 80)
    assert (socket.socket.connect, socket.getaddrinfo, socket.create_connection) == before
    assert "connect" not in vars(socket.socket)


def test_replays_do_not_nest_and_bad_tapes_are_refused():
    with recorded.replay([]):
        with pytest.raises(RuntimeError, match="do not nest"):
            with recorded.replay([]):
                pass
    with pytest.raises(ValueError, match="unknown request keys"):
        with recorded.replay([{"request": {"method": "GET", "url": "http://x/", "jsn": {}}}]):
            pass
    with pytest.raises(ValueError, match="needs method and url"):
        with recorded.replay([{"request": {"url": "http://x/"}}]):
            pass


def test_net_request_is_answered_when_dockitchen_has_it():
    net = pytest.importorskip("dockitchen.publishers.net")
    with recorded.replay([{"request": {"method": "GET", "url": "https://h.example/a"}, "response": {"body": "ok"}}]):
        resp = net.request("GET", "https://h.example/a")
    assert (resp.status, resp.body) == (200, b"ok")


# -- 0.7 review ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("attempt, why", [
    (lambda: socket.getaddrinfo("example.com", 80), "host name lookup"),
    (lambda: socket.create_connection(("192.0.2.1", 80), timeout=1), "network connection"),
])
def test_a_swallowed_network_attempt_still_fails_the_replay(attempt, why):
    with pytest.raises(recorded.UnexpectedRequest, match=why):
        with recorded.replay([]):
            try:
                attempt()
            except Exception:  # noqa: BLE001 - code that wraps every error
                pass


def test_sendto_is_blocked_and_restored():
    with pytest.raises(recorded.UnexpectedRequest, match="network connection to"):
        with recorded.replay([]):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                try:
                    s.sendto(b"x", ("192.0.2.1", 53))
                except Exception:  # noqa: BLE001
                    pass
    assert "sendto" not in vars(socket.socket)


def test_messages_hide_the_query_and_credential_headers():
    tape = [{"request": {"method": "POST", "url": "https://blog.example.com/api/posts?key=tape-secret-1",
                         "headers": {"X-Api-Key": "tape-secret-2"}}}]
    with pytest.raises(recorded.UnexpectedRequest) as e:
        with recorded.replay(tape):
            _post("https://blog.example.com/api/posts?key=tape-secret-1", {}, {"X-Api-Key": "sent-secret-3"})
    assert "header X-Api-Key" in str(e.value)
    with pytest.raises(recorded.UnexpectedRequest) as e2:
        with recorded.replay([]):
            _post("https://blog.example.com/api/posts?token=sent-secret-4", {})
    with pytest.raises(recorded.UnexpectedRequest) as e3:
        with recorded.replay(tape):
            pass
    shown = str(e.value) + str(e2.value) + str(e3.value)
    assert "https://blog.example.com/api/posts?***" in shown
    for secret in ("tape-secret-1", "tape-secret-2", "sent-secret-3", "sent-secret-4"):
        assert secret not in shown
