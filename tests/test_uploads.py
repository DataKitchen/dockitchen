"""The image upload link (0.6.2, H): `image_upload` hands an agent a short-lived, single-use address; it sends the
picture there with one curl, so the bytes never pass through the model; `add_image` then takes `upload: <id>`.
These are the store's own rules (`dockitchen.uploads`): tied to one account and one document, ten minutes, one use,
10 MB, a PNG, JPEG, WebP or GIF by its bytes (never SVG), and unused uploads deleted."""
from __future__ import annotations

import pytest

from dockitchen import images_store, uploads
from dockitchen.uploads import UploadError

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
T0 = 1_000_000.0


@pytest.fixture
def root(tmp_path):
    return tmp_path


def _new(root, doc="alpha", account="acct-a", now=T0):
    return uploads.create(root, doc, account, now=now)


def test_create_gives_an_unguessable_token_and_an_id(root):
    a, b = _new(root), _new(root)
    assert a["id"] != b["id"] and a["token"] != b["token"]
    assert len(a["token"]) >= 43                    # secrets.token_urlsafe(32)
    assert a["expires_in_s"] == uploads.TTL_S == 600
    # the token itself is never written down: only its hash
    stored = b"".join(p.read_bytes() for p in (root / uploads.DIR).iterdir())
    assert a["token"].encode() not in stored


def test_receive_then_take_gives_the_bytes_once(root):
    u = _new(root)
    got = uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 1)
    assert got["type"] == "png" and got["bytes"] == len(PNG)
    with uploads.claimed(root, u["id"], "alpha", "acct-a", now=T0 + 2) as c:
        assert c.data == PNG
    with pytest.raises(UploadError, match="no upload"):
        with uploads.claimed(root, u["id"], "alpha", "acct-a", now=T0 + 3):
            pass
    assert list((root / uploads.DIR).iterdir()) == [root / uploads.DIR / ".gitignore"]


def test_a_failed_add_keeps_the_upload_for_another_try(root):
    u = _new(root)
    uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 1)
    with uploads.claimed(root, u["id"], "alpha", "acct-a", now=T0 + 2) as c:
        c.keep()                            # the add failed: give it back
    with uploads.claimed(root, u["id"], "alpha", "acct-a", now=T0 + 3) as c:
        assert c.data == PNG


def test_wrong_token_refused(root):
    u = _new(root)
    with pytest.raises(UploadError) as e:
        uploads.receive(root, u["id"], u["token"][:-1] + ("A" if u["token"][-1] != "A" else "B"), PNG, now=T0 + 1)
    assert e.value.status == 403
    with pytest.raises(UploadError) as e:
        uploads.receive(root, "u" + "x" * 16, u["token"], PNG, now=T0 + 1)
    assert e.value.status == 403


def test_reused_token_refused(root):
    u = _new(root)
    uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 1)
    with pytest.raises(UploadError) as e:
        uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 2)
    assert e.value.status == 409 and "already used" in str(e.value)


def test_expired_token_refused(root):
    u = _new(root)
    with pytest.raises(UploadError) as e:
        uploads.receive(root, u["id"], u["token"], PNG, now=T0 + uploads.TTL_S + 1)
    assert e.value.status in (403, 410)


def test_expired_upload_cannot_be_taken(root):
    u = _new(root)
    uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 1)
    with pytest.raises(UploadError, match="expired|no upload"):
        with uploads.claimed(root, u["id"], "alpha", "acct-a", now=T0 + uploads.TTL_S + 1):
            pass


def test_wrong_document_refused(root):
    u = _new(root)
    uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 1)
    with pytest.raises(UploadError, match="another document"):
        with uploads.claimed(root, u["id"], "beta", "acct-a", now=T0 + 2):
            pass
    with uploads.claimed(root, u["id"], "alpha", "acct-a", now=T0 + 3) as c:     # still there for its own
        assert c.data == PNG


def test_wrong_person_refused(root):
    u = _new(root)
    uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 1)
    with pytest.raises(UploadError, match="no upload"):
        with uploads.claimed(root, u["id"], "alpha", "acct-b", now=T0 + 2):
            pass


def test_nothing_sent_yet(root):
    u = _new(root)
    with pytest.raises(UploadError, match="nothing was sent"):
        with uploads.claimed(root, u["id"], "alpha", "acct-a", now=T0 + 1):
            pass


def test_oversize_refused_and_token_still_usable(root):
    u = _new(root)
    big = PNG + b"\x00" * images_store.MAX_IMAGE_BYTES
    with pytest.raises(UploadError) as e:
        uploads.receive(root, u["id"], u["token"], big, now=T0 + 1)
    assert e.value.status == 413
    assert uploads.receive(root, u["id"], u["token"], PNG, now=T0 + 2)["type"] == "png"


def test_svg_refused(root):
    u = _new(root)
    with pytest.raises(UploadError) as e:
        uploads.receive(root, u["id"], u["token"], SVG, now=T0 + 1)
    assert e.value.status == 415 and "PNG, JPEG, WebP or GIF" in str(e.value)


def test_unused_uploads_are_deleted(root):
    a = _new(root)
    uploads.receive(root, a["id"], a["token"], PNG, now=T0 + 1)
    _new(root)
    assert uploads.sweep(root, now=T0 + uploads.TTL_S + 1) == 2
    assert [p.name for p in (root / uploads.DIR).iterdir()] == [".gitignore"]
    # and any later call sweeps too
    _new(root, now=T0)
    _new(root, now=T0 + uploads.TTL_S + 5)
    assert len([p for p in (root / uploads.DIR).glob("*.json")]) == 1


def test_pending_uploads_per_person_are_capped(root):
    for _ in range(uploads.MAX_PENDING):
        _new(root)
    with pytest.raises(UploadError, match="too many"):
        _new(root)
    _new(root, account="acct-b")            # someone else is not held up


def test_ids_are_checked(root):
    for bad in ("../x", "u" + "a" * 3, "", "u" + "a" * 16 + "/"):
        with pytest.raises(UploadError):
            uploads.receive(root, bad, "t", PNG, now=T0)
