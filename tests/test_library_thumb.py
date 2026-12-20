"""0.5.2: Library thumbnails are made with Pillow, so they work on Linux (macOS `sips` is gone): a JPEG at most 480px on
its longest side, quality 78; a failure leaves a title tile and warns once per build."""
from __future__ import annotations

import inspect

import pytest
from PIL import Image

from dockitchen import library


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "_out", lambda: tmp_path / "out")
    monkeypatch.setattr(library, "_thumb_warned", [False])
    return tmp_path / "out"


def test_a_wide_png_with_transparency_becomes_a_480px_jpeg(out, tmp_path):
    src = tmp_path / "hero.png"
    Image.new("RGBA", (1536, 595), (10, 120, 60, 128)).save(src)
    assert library.thumb(src, "demo") == "thumbs/demo.jpg"
    with Image.open(out / "thumbs" / "demo.jpg") as im:
        assert im.format == "JPEG" and im.mode == "RGB" and im.size == (480, 186)
    assert (out / "thumbs" / "demo.src").read_text() == f"{src}:{src.stat().st_mtime_ns}"


def test_a_tall_webp_fits_480_on_its_longest_side_and_a_small_one_is_not_enlarged(out, tmp_path):
    tall, small = tmp_path / "tall.webp", tmp_path / "small.jpg"
    Image.new("RGB", (600, 1200), "white").save(tall)
    Image.new("RGB", (200, 100), "white").save(small)
    library.thumb(tall, "tall")
    library.thumb(small, "small")
    with Image.open(out / "thumbs" / "tall.jpg") as a, Image.open(out / "thumbs" / "small.jpg") as b:
        assert a.size == (240, 480) and b.size == (200, 100)


def test_it_is_rebuilt_only_when_the_hero_changes(out, tmp_path, monkeypatch):
    src = tmp_path / "hero.png"
    Image.new("RGB", (800, 400), "white").save(src)
    library.thumb(src, "demo")
    made = []
    monkeypatch.setattr(library, "_make_thumb", lambda s, d: made.append(s))
    library.thumb(src, "demo")
    assert made == []


def test_a_bad_image_is_a_title_tile_and_warns_once(out, tmp_path, capsys):
    for name in ("a", "b"):
        (tmp_path / f"{name}.png").write_bytes(b"not an image")
    assert library.thumb(tmp_path / "a.png", "a") is None
    assert library.thumb(tmp_path / "b.png", "b") is None
    err = capsys.readouterr().err
    assert err.count("warning: no thumbnail") == 1 and "for a" in err
    assert not list((out / "thumbs").glob("*.jpg")) and not list((out / "thumbs").glob("*.tmp"))


def test_no_sips():
    assert "sips" not in inspect.getsource(library)
