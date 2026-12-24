"""An iPhone's colours, and its HDR highlights, in what the browser is given.

A phone's photographs are in Display P3. The tiles and the viewing copy were
saved without that profile, so a browser took their numbers for sRGB and every
strong red and green looked duller than in the photograph itself.
"""

import io
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageCms

from ninaivu.media import media, stills
from ninaivu.media.scanner import Scanner
from ninaivu.runtime import apple
from ninaivu.server import auth
from ninaivu.server.config import Config
from ninaivu.storage import db

_P3 = Path("/System/Library/ColorSync/Profiles/Display P3.icc")
pytestmark = pytest.mark.skipif(not _P3.exists(), reason="needs macOS's colour profiles")
RED = (250, 20, 20)


def _photo(path: Path, profile: bytes | None = None, size=(900, 600), colour=RED) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    extra = {"icc_profile": profile} if profile else {}
    kind = {"heic": "HEIF", "jpg": "JPEG"}[path.suffix[1:]]
    Image.new("RGB", size, colour).save(path, kind, quality=95, **extra)
    return path


def _p3() -> bytes:
    return _P3.read_bytes()


def _profile(path: Path) -> bytes | None:
    with Image.open(path) as img:
        return img.info.get("icc_profile")


@pytest.fixture
def no_apple(monkeypatch):
    monkeypatch.setenv(apple.SWITCH, "0")
    apple.reset()
    yield
    apple.reset()


@pytest.mark.parametrize("fmt", ["WEBP", "JPEG"])
@pytest.mark.parametrize("name", ["a.heic", "a.jpg"])
def test_a_tile_keeps_a_phones_colours(tmp_path, no_apple, name, fmt):
    img, _ = media.open_for_index(_photo(tmp_path / name, _p3()), 640)
    media.write_thumbnails(img, tmp_path / "t", "x", (256, 640), fmt)
    for size in (256, 640):
        assert _profile(tmp_path / "t" / media.thumb_file("x", size, fmt)) == _p3()


def test_the_large_view_keeps_them_too(tmp_path, no_apple):
    built = stills.StillStore(tmp_path / "state").build(
        1, _photo(tmp_path / "a.heic", _p3()), orient=media._open_oriented)
    assert _profile(built) == _p3()


def test_an_ordinary_photograph_carries_nothing_extra(tmp_path):
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    for profile in (None, srgb, b"not a profile" * 20):
        img = Image.new("RGB", (900, 600), RED)
        if profile:
            img.info["icc_profile"] = profile
        media.write_thumbnails(img, tmp_path / "t", "x", (256,))
        assert _profile(tmp_path / "t" / "x_256.webp") is None


def test_a_profile_larger_than_a_tile_is_converted_not_carried(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "PROFILE_MAX_BYTES", 100)
    media._profile_kind.cache_clear()
    try:
        img = Image.new("RGB", (900, 600), (0, 200, 0))
        img.info["icc_profile"] = _p3()
        rgb, extra = media.for_saving(img)
        assert extra == {}
        # The same green needs different numbers in sRGB.
        assert rgb.getpixel((5, 5)) != (0, 200, 0)
    finally:
        media._profile_kind.cache_clear()


def test_a_print_profile_never_ends_up_on_an_rgb_copy():
    cmyk = Path("/System/Library/ColorSync/Profiles/Generic CMYK Profile.icc")
    img = Image.new("CMYK", (40, 40))
    img.info["icc_profile"] = cmyk.read_bytes()
    rgb, extra = media.for_saving(img)
    assert rgb.mode == "RGB" and extra == {}


# --- the tiles made before ------------------------------------------------------

@pytest.fixture
def library(tmp_path, no_apple):
    root = tmp_path / "library"
    _photo(root / "phone.heic", _p3())
    _photo(root / "turned.jpg", _p3(), colour=(20, 200, 40))
    _photo(root / "plain.jpg", colour=(90, 90, 200))
    cfg = Config(roots=[str(root)], state_dir=tmp_path / "state", ai_enabled=False,
                 watch=False, min_media_bytes=0)
    conn = db.connect(cfg.db_path)
    auth.init_auth_schema(conn)
    scanner = Scanner(cfg, None)
    scanner._run(root, False)
    yield cfg, conn, scanner, root
    db.close_all()


def _rows(conn):
    return {r["filename"]: dict(r) for r in conn.execute("SELECT * FROM assets")}


def _as_before(cfg, conn, root):
    """The library as an earlier version left it: tiles with no profile."""
    for row in _rows(conn).values():
        for size in cfg.thumb_sizes:
            tile = cfg.thumbs_dir / media.thumb_file(row["thumb"], size, cfg.thumb_format)
            with Image.open(tile) as img:
                bare = img.convert("RGB")
            bare.save(tile, "WEBP")
            assert _profile(tile) is None
    conn.execute("UPDATE assets SET rotation=90 WHERE filename='turned.jpg'")
    conn.execute("DELETE FROM meta WHERE key LIKE 'tile_colours:%'")
    conn.commit()


def _tile(cfg, row, size=640):
    return cfg.thumbs_dir / media.thumb_file(row["thumb"], size, cfg.thumb_format)


def test_dull_tiles_are_remade_once_and_only_those(library, monkeypatch):
    cfg, conn, scanner, root = library
    _as_before(cfg, conn, root)
    before = _rows(conn)
    plain = _tile(cfg, before["plain.jpg"]).stat().st_mtime_ns

    scanner._run(root, False)
    after = _rows(conn)
    for name in ("phone.heic", "turned.jpg"):
        assert _profile(_tile(cfg, after[name])) == _p3()
        assert _profile(_tile(cfg, after[name], 256)) == _p3()
        # The address changes with the picture, or no browser would ask again.
        assert media.thumb_version(after[name]) != media.thumb_version(before[name]) \
            or after[name]["indexed_at"] > before[name]["indexed_at"]
    with Image.open(_tile(cfg, after["turned.jpg"])) as img:
        assert img.height > img.width, "the turn is still in the tile"
    assert _tile(cfg, after["plain.jpg"]).stat().st_mtime_ns == plain
    assert after["plain.jpg"]["indexed_at"] == before["plain.jpg"]["indexed_at"]

    monkeypatch.setattr(scanner, "_true_colours",
                        lambda *a: pytest.fail("looked at a second time"))
    scanner._run(root, False)


def test_a_stopped_remake_carries_on_where_it_was(library):
    cfg, conn, scanner, root = library
    _as_before(cfg, conn, root)
    scanner._owe_true_colours(conn, str(root))
    scanner._stop.set()
    scanner._remake_dull_tiles(conn, str(root))
    assert db.get_meta(conn, f"tile_colours:{root}").startswith("0:")
    scanner._stop.clear()
    scanner._remake_dull_tiles(conn, str(root))
    assert _profile(_tile(cfg, _rows(conn)["phone.heic"])) == _p3()


def test_a_new_library_has_nothing_to_remake(library):
    _cfg, conn, _scanner, root = library
    assert db.get_meta(conn, f"tile_colours:{root}") == "0:0"


def test_a_photograph_turned_meanwhile_keeps_its_turn(library, monkeypatch):
    cfg, conn, scanner, root = library
    _as_before(cfg, conn, root)
    real = scanner._true_colours
    turned = []

    def turn_during(folder, row):
        out = real(folder, row)
        if row["rel_path"] == "phone.heic" and not turned:
            turned.append(1)
            other = db.connect(cfg.db_path)
            other.execute("UPDATE assets SET rotation=90 WHERE filename='phone.heic'")
            other.commit()
        return out

    monkeypatch.setattr(scanner, "_true_colours", turn_during)
    scanner._remake_dull_tiles(conn, str(root))
    with Image.open(_tile(cfg, _rows(conn)["phone.heic"])) as img:
        assert img.height > img.width


# --- HDR ------------------------------------------------------------------------

def test_a_photograph_that_is_not_hdr_is_asked_about_once(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(apple, "can", lambda what: what == "hdr")
    monkeypatch.setattr(apple, "hdr", lambda *a, **k: asked.append(1) and False)
    source = _photo(tmp_path / "a.heic")
    store = stills.StillStore(tmp_path / "state")
    orient = lambda path: Image.open(path)                     # noqa: E731
    built = store.build_hdr(1, source, orient=orient)
    assert built and not stills.is_hdr(built)
    count = len(asked)
    assert store.build_hdr(1, source, orient=orient) == built and len(asked) == count


_MAKE_HDR = """
import CoreImage; import Foundation; import ImageIO
let out = URL(fileURLWithPath: CommandLine.arguments[1])
let p3 = CGColorSpace(name: CGColorSpace.displayP3)!
let linear = CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3)!
let all = CGRect(x: 0, y: 0, width: 3000, height: 2000)
let sun = CGRect(x: 0, y: 1500, width: 500, height: 500)   // top left
let sky = CIImage(color: CIColor(red: 0.1, green: 0.2, blue: 0.7, colorSpace: p3)!).cropped(to: all)
let plain = CIImage(color: CIColor(red: 1, green: 1, blue: 1, colorSpace: p3)!)
    .cropped(to: sun).composited(over: sky)
let bright = CIImage(color: CIColor(red: 4, green: 4, blue: 4, colorSpace: linear)!)
    .cropped(to: sun).composited(over: sky)
try CIContext().writeHEIFRepresentation(
    of: plain.settingProperties([kCGImagePropertyGPSDictionary as String:
        [kCGImagePropertyGPSLatitude as String: 12.5, kCGImagePropertyGPSLatitudeRef as String: "N"],
        kCGImagePropertyOrientation as String: 6]),
    to: out, format: .RGBA8, colorSpace: p3, options: [.hdrImage: bright])
"""


@pytest.mark.skipif(sys.platform != "darwin" or not apple.compilers(),
                    reason="needs a Mac with the Swift compiler")
def test_the_real_helper_keeps_the_highlights_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(tmp_path / "cache"))
    apple.reset()
    if not apple.can("hdr"):
        pytest.skip("the helper could not be built here")
    (tmp_path / "make.swift").write_text(_MAKE_HDR)
    source = tmp_path / "hdr.heic"
    subprocess.run([apple.compilers()[0], "-o", str(tmp_path / "make"),
                    str(tmp_path / "make.swift")], check=True, capture_output=True)
    subprocess.run([str(tmp_path / "make"), str(source)], check=True)
    with Image.open(source) as img:
        assert img.getexif().get_ifd(0x8825), "the photograph says where it was taken"
    built = stills.StillStore(tmp_path / "state").build_hdr(
        1, source, orient=media._open_oriented)
    assert stills.is_hdr(built)
    with Image.open(built) as img:
        # Taken with the phone upright: turned, as the plain copy is.
        with media._open_oriented(source) as plain:
            assert plain.height > plain.width
        assert max(img.size) == stills.MAX_EDGE and img.height > img.width
        assert not img.getexif().get_ifd(0x8825)
        name = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(
            io.BytesIO(img.info["icc_profile"])))
        assert "P3" in name
        assert min(img.convert("RGB").getpixel((img.width - 50, 50))) > 230   # the sun, now top right
        assert img.convert("RGB").getpixel((200, 1200))[2] > 150
    apple.reset()


def test_the_viewer_is_offered_hdr_for_a_heic_and_given_it_when_on(monkeypatch, tmp_path):
    from ninaivu import create_app

    root = tmp_path / "library"
    _photo(root / "phone.heic", _p3())
    _photo(root / "plain.jpg")
    cfg = Config(roots=[str(root)], state_dir=tmp_path / "state", ai_enabled=False,
                 watch=False, min_media_bytes=0, open_browsing=True)
    cfg.ensure_dirs()
    conn = db.init_db(cfg.db_path)
    auth.init_auth_schema(conn)
    Scanner(cfg)._run(root, True)
    monkeypatch.setattr(apple, "can", lambda what: what == "hdr")
    gain_map = stills._GAIN_MAP

    def fake(path, out, *, edge):
        _photo(tmp_path / "made.jpg")
        Path(out).write_bytes((tmp_path / "made.jpg").read_bytes() + gain_map)
        return True

    monkeypatch.setattr(apple, "hdr", fake)
    conn.execute("UPDATE assets SET visibility=0")
    conn.commit()
    ids = {n: r["id"] for n, r in _rows(conn).items()}
    app = create_app(cfg)
    with app.test_request_context("/"):
        from ninaivu.api import api
        heic, jpeg = (db.get_asset(conn, ids[n]) for n in ("phone.heic", "plain.jpg"))
        assert api._view_url(heic) == f"/api/preview/{heic['id']}"
        assert api._may_be_hdr(heic) and not api._may_be_hdr(jpeg)
        answer = api._hdr_copy(heic, root / "phone.heic")
        assert answer.headers["X-Ninaivu-HDR"] == "1"
        assert answer.mimetype == "image/jpeg"
        answer.close()
        cfg.hdr_photos = True
        assert api._view_url(heic) == f"/api/preview/{heic['id']}?hdr=1"
        assert api._view_url(jpeg) == f"/api/file/{jpeg['id']}"
    app.config["MV_SCANNER"].stop() if app.config.get("MV_SCANNER") else None
    db.close_all()
