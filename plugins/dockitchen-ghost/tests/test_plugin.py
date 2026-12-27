import pytest

from dockitchen.engine.document import Document
from dockitchen.testing import contract, recorded

from dockitchen_ghost.plugin import DESTINATION, NAME, TAPES

DOC = Document.parse("# Hello team\n\nA first paragraph.\n")
SETTINGS = {"url": "https://ghost.example.com/api/posts", "secret": "PUBLISH_GHOST_KEY"}


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("PUBLISH_GHOST_KEY", "test-key")


def test_contract():
    assert contract.check_destination(NAME) == []


def test_publish_sends_a_draft(key):
    with recorded.replay(TAPES / "publish.yaml") as tape:
        result = DESTINATION().publish(DOC, SETTINGS)
    assert result.record == {"id": "post-1", "status": 201, "draft": True}
    sent = tape.requests[0]
    assert sent.header("Authorization") == "Bearer test-key"
    assert sent.json["title"] == "Hello team" and sent.json["slug"] == "hello-team" and sent.json["draft"] is True


def test_publish_live_when_asked(key):
    with recorded.replay(TAPES / "publish.yaml") as tape:
        DESTINATION().publish(DOC, {**SETTINGS, "draft": "false"})
    assert tape.requests[0].json["draft"] is False


def test_an_error_answer_fails_with_the_reason(key):
    tape = [{"request": {"method": "POST", "url": SETTINGS["url"]},
             "response": {"status": 401, "json": {"error": "bad token"}}}]
    with recorded.replay(tape):
        with pytest.raises(ValueError, match="answered 401"):
            DESTINATION().publish(DOC, SETTINGS)


def test_a_dry_run_sends_nothing(key):
    with recorded.replay([]):
        assert DESTINATION().publish(DOC, SETTINGS, dry_run=True).record == {}


def test_settings_are_checked():
    assert DESTINATION().validate({}) == [f"{NAME} needs url: an http or https address",
                                          f"{NAME} needs secret: the name of the key that holds the token"]
