"""The sheet of small pictures behind the viewer's seek bar."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from conftest import FAMILY, login
from ninaivu.media import media, scrub_sheet
from test_photo_pairs import add

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")


def _film(path: Path, seconds: int = 12) -> Path:
    """Red, then blue from half way."""
    path.parent.mkdir(parents=True, exist_ok=True)
    half = seconds // 2
    subprocess.run(
        [FFMPEG, "-v", "error", "-y",
         "-f", "lavfi", "-i", f"color=red:size=320x180:rate=10:duration={half}",
         "-f", "lavfi", "-i", f"color=blue:size=320x180:rate=10:duration={half}",
         "-filter_complex", "concat=n=2", "-c:v", "mpeg4", "-g", "5",
         "-metadata", "location=+12.9716+077.5946/", str(path)],
        check=True, timeout=60)
    return path


def test_how_many_pictures_a_video_has():
    assert scrub_sheet.frame_count(3) == 0
    assert scrub_sheet.frame_count(25.7) == 25
    assert scrub_sheet.frame_count(9000) == scrub_sheet.MOST


@needs_ffmpeg
def test_the_pictures_are_in_the_order_of_the_video(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "FFMPEG", FFMPEG)
    sheet = tmp_path / "sheets" / "1.jpg"
    assert scrub_sheet.make(_film(tmp_path / "film.avi"), 12.0, sheet)
    with Image.open(sheet) as image:
        wide, tall = image.width // scrub_sheet.COLUMNS, image.height // 2
        assert (wide, tall) == (176, 98) or (wide, tall) == (176, 99)
        first, last = image.getpixel((wide // 2, tall // 2)), image.getpixel((wide + 80, tall + 40))
    assert first[0] > 200 > 60 > first[2] and last[2] > 200 > 60 > last[0]
    assert [p.name for p in sheet.parent.iterdir()] == ["1.jpg"]


@needs_ffmpeg
def test_something_that_is_not_a_video_leaves_nothing_behind(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "FFMPEG", FFMPEG)
    junk = tmp_path / "junk.avi"
    junk.write_bytes(b"nothing" * 500)
    assert not scrub_sheet.make(junk, 30.0, tmp_path / "s.jpg")
    assert not (tmp_path / "s.jpg").exists()


@needs_ffmpeg
def test_only_who_may_see_the_video_sees_its_pictures(client, people, scanned, monkeypatch):
    monkeypatch.setattr(media, "FFMPEG", FFMPEG)
    cfg, conn, _ = scanned
    root = cfg.active_root
    _film(Path(root) / "pub/film.avi")
    seen = add(conn, root, "pub/film.avi", "video", visibility=1, duration=12.0)
    hidden = add(conn, root, "pub/hidden.avi", "video", visibility=2, duration=12.0)
    shutil.copy(Path(root) / "pub/film.avi", Path(root) / "pub/hidden.avi")
    assert client.get(f"/api/scrub/{seen}").status_code in (401, 403, 404)
    login(client, *FAMILY)
    assert client.get(f"/api/scrub/{hidden}").status_code == 404
    answer = client.get(f"/api/scrub/{seen}")
    assert answer.status_code == 200 and answer.mimetype == "image/jpeg"
    assert answer.headers["X-Scrub-Frames"] == "12"
    assert b"12.97" not in answer.data
    assert client.get(f"/api/scrub/{seen}", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
