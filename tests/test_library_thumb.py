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


def _refused(out, tmp_path, capsys, name, data):
    src = tmp_path / name
    src.write_bytes(data)
    assert library.thumb(src, "x") is None
    assert "warning: no thumbnail" in capsys.readouterr().err
    assert not list((out / "thumbs").glob("*.jpg"))


def test_a_psd_or_eps_named_png_is_refused_not_decoded(out, tmp_path, capsys, monkeypatch):
    """Pillow picks the decoder from the bytes, so only PNG, JPEG, WebP and GIF may be opened."""
    psd = b"8BPS\x00\x01" + b"\x00" * 6 + b"\x00\x03" + (64).to_bytes(4, "big") * 2 + b"\x00\x08\x00\x03" + b"\x00" * 64
    eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n%%EndComments\nshowpage\n"
    _refused(out, tmp_path, capsys, "hero.png", psd)
    monkeypatch.setattr(library, "_thumb_warned", [False])
    _refused(out, tmp_path, capsys, "hero2.png", eps)


def test_an_image_over_the_pixel_cap_is_refused_before_decoding(out, tmp_path, capsys, monkeypatch):
    src = tmp_path / "big.png"
    Image.new("1", (2000, 2000)).save(src)
    monkeypatch.setattr(library, "THUMB_MAX_PIXELS", 1_000_000)
    loads = []
    real = Image.Image.load
    monkeypatch.setattr(Image.Image, "load", lambda self: loads.append(1) or real(self))
    assert library.thumb(src, "big") is None
    assert "pixel limit" in capsys.readouterr().err and loads == []


def test_pillows_decompression_bomb_warning_is_an_error(out, tmp_path, capsys, monkeypatch):
    src = tmp_path / "bomb.png"
    Image.new("1", (1000, 1000)).save(src)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 600_000)     # between 1x and 2x: Pillow only warns
    assert library.thumb(src, "bomb") is None
    assert "warning: no thumbnail" in capsys.readouterr().err


@pytest.mark.parametrize("fmt,ext", [("PNG", "png"), ("JPEG", "jpg"), ("WEBP", "webp"), ("GIF", "gif")])
def test_every_allowed_format_still_thumbnails(out, tmp_path, fmt, ext):
    src = tmp_path / f"hero.{ext}"
    Image.new("RGB", (960, 480), (200, 30, 30)).save(src, fmt)
    assert library.thumb(src, ext) == f"thumbs/{ext}.jpg"
    with Image.open(out / "thumbs" / f"{ext}.jpg") as im:
        assert im.size == (480, 240)
