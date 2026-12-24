"""A video that lies on its side, found and played the right way up."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from ninaivu.media import media, orientnet, scrub_sheet, straighten, turned_video
from ninaivu.server import turn as turn_file

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="needs ffmpeg")


def _film(path: Path, *before: str) -> Path:
    """Two seconds, 320 x 180: red along the top, blue below."""
    plain = path.with_name("_plain.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=blue:s=320x180:d=2:r=10,drawbox=0:0:320:60:red:fill",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(plain)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", *before, "-i", str(plain), "-c", "copy",
                    str(path)], check=True)
    plain.unlink()
    return path


def _red_side(image: Image.Image) -> str:
    image = image.convert("RGB")
    w, h = image.size
    at = {"top": (w // 2, 8), "bottom": (w // 2, h - 8), "left": (8, h // 2), "right": (w - 8, h // 2)}
    red = [side for side, spot in at.items() if image.getpixel(spot)[0] > 150]
    return red[0] if len(red) == 1 else str(red)


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".mp4", ".mov"])
@pytest.mark.parametrize("carried", [0, 90, 180, 270])
@pytest.mark.parametrize("turn", [90, 180, 270])
def test_the_player_is_told_the_turn_and_nothing_else_changes(tmp_path, suffix, carried, turn):
    source = _film(tmp_path / f"a{suffix}",
                   *(["-display_rotation", str(-carried % 360)] if carried else []))
    assert turn_file.video_rotation(source) == carried
    original = source.read_bytes()
    with turned_video.TurnedFile(source, turned_video.patches(source, turn)) as handle:
        sent = handle.read()
    assert len(sent) == len(original) and source.read_bytes() == original
    assert sum(a != b for a, b in zip(sent, original, strict=True)) <= 36
    out = tmp_path / f"out{suffix}"
    out.write_bytes(sent)
    assert turn_file.video_rotation(out) == (carried + turn) % 360
    side = ["top", "right", "bottom", "left"][((carried + turn) % 360) // 90]
    assert _red_side(media.extract_video_frame(out, 0.5)) == side


def test_a_file_that_is_no_such_video_is_sent_as_it_is(tmp_path):
    odd = tmp_path / "a.mp4"
    for data in (b"", b"not a video", b"\0\0\0\x10moov\0\0\0\xffjunk", b"\0" * 64):
        odd.write_bytes(data)
        assert turned_video.patches(odd, 90) == ()
    assert turned_video.patches(tmp_path / "gone.mp4", 90) == ()
    assert turned_video.needs_copy({"kind": "video", "ext": "webm", "rotation": 90})
    assert not turned_video.needs_copy({"kind": "video", "ext": "webm", "rotation": 0})
    assert not turned_video.needs_copy({"kind": "video", "ext": "MOV", "rotation": 90})


def _looks(monkeypatch, answers, camera=0):
    frame = Image.new("RGB", (64, 36))
    said = iter(answers)
    monkeypatch.setattr(media, "extract_video_frame", lambda *a, **k: frame.copy())
    monkeypatch.setattr(orientnet, "predict", lambda *a, **k: next(said))
    monkeypatch.setattr(orientnet, "agrees_all_ways", lambda *a, **k: True)
    monkeypatch.setattr(turn_file, "video_rotation", lambda path: camera)
    return turned_video.judge(Path("a.mp4"), 20.0, 768)[1]


SURE, UNSURE, UP = (90, 0.97), (90, 0.6), (0, 0.99)


@pytest.mark.parametrize("answers, turn", [
    ([SURE] * 5, 90),
    ([SURE, UNSURE, SURE, SURE, UNSURE], 90),
    ([SURE, UP, SURE, SURE, SURE], 0),            # upright somewhere, so it is a film that moves
    ([SURE, SURE, UNSURE, UNSURE, UNSURE], 0),
    ([SURE, (270, 0.97), SURE, SURE, SURE], 0),
    ([UP, UP, UP], 0),                            # settled in three looks
])
def test_a_video_is_turned_only_when_its_moments_agree(monkeypatch, answers, turn):
    assert _looks(monkeypatch, answers).rotation == turn


def test_the_direction_a_camera_wrote_is_never_questioned(monkeypatch):
    assert not _looks(monkeypatch, [SURE] * 5, camera=90).turns


@pytest.fixture()
def shelf(cfg, monkeypatch):
    from ninaivu.media.scanner import Scanner
    from ninaivu.server import auth
    from ninaivu.storage import db

    _film(Path(cfg.active_root) / "lying.mp4")
    cfg.straighten_requires_face = False
    conn = db.init_db(cfg.db_path)
    auth.init_auth_schema(conn)
    Scanner(cfg)._run(Path(cfg.active_root), full=True)
    monkeypatch.setattr(orientnet, "available", lambda state_dir=None: True)
    monkeypatch.setattr(orientnet, "agrees_all_ways", lambda *a, **k: True)
    # Only what is lying as the film is filmed counts as sideways here.
    monkeypatch.setattr(orientnet, "predict", lambda img, *a, **k:
                        (90, 0.99) if _red_side(img) == "top" and img.width > img.height else (0, 0.99))
    return cfg, conn


def _row(conn):
    return dict(conn.execute("SELECT * FROM assets WHERE rel_path='lying.mp4'").fetchone())


def _thumb(cfg, row):
    name = media.thumb_file(row["thumb"], cfg.thumb_sizes[0], cfg.thumb_format)
    with Image.open(Path(cfg.thumbs_dir) / name) as image:
        return _red_side(image), image.width < image.height


@needs_ffmpeg
def test_the_search_turns_a_video_a_rescan_keeps_it_and_undo_puts_it_back(shelf):
    from ninaivu.media.scanner import Scanner

    cfg, conn = shelf
    job = straighten.Straightener(cfg)
    job.survey([cfg.active_root])
    job._thread.join(60)
    video = _row(conn)
    waiting = conn.execute("SELECT rotation FROM orientation_proposals WHERE asset_id=? AND status='pending'",
                           (video["id"],)).fetchone()
    assert waiting["rotation"] == 90
    job.apply([video["id"]])
    job._thread.join(60)
    Scanner(cfg)._run(Path(cfg.active_root), full=True)
    video = _row(conn)
    assert (video["rotation"], video["rot_source"], video["width"], video["height"]) == (90, "model", 180, 320)
    assert _thumb(cfg, video) == ("right", True)

    assert job.undo()["restored"] == 1
    video = _row(conn)
    assert (video["rotation"], video["width"], video["height"]) == (0, 320, 180)
    assert _thumb(cfg, video) == ("top", False)


@needs_ffmpeg
def test_a_live_photos_clip_is_not_looked_at_by_itself(shelf):
    cfg, conn = shelf
    conn.execute("UPDATE assets SET live_clip=1 WHERE rel_path='lying.mp4'")
    conn.commit()
    straighten.init_schema(conn)
    job = straighten.Straightener(cfg)
    assert _row(conn)["id"] not in [r["id"] for r in job._candidates(conn, [cfg.active_root])]


@needs_ffmpeg
def test_the_viewers_button_saves_a_videos_turn_and_it_can_be_skipped_through(as_admin, app, tmp_path):
    from ninaivu.media.scanner import Scanner
    from ninaivu.storage import db

    cfg = app.config["MV_CONFIG"]
    source = _film(Path(cfg.active_root) / "lying.mp4")
    Scanner(cfg)._run(Path(cfg.active_root), full=True)
    conn = db.connect(cfg.db_path)
    asset = _row(conn)["id"]

    said = as_admin.post(f"/api/asset/{asset}/rotate", json={"rotation": 90}).get_json()
    assert (said["width"], said["height"], said["src"]) == (180, 320, f"/api/file/{asset}?t=90")
    assert as_admin.get(f"/api/asset/{asset}").get_json()["src"] == said["src"]

    whole = as_admin.get(said["src"])
    assert whole.status_code == 200 and len(whole.data) == source.stat().st_size
    out = tmp_path / "sent.mp4"
    out.write_bytes(whole.data)
    assert turn_file.video_rotation(out) == 90
    at = turned_video.patches(source, 90)[0][0]
    part = as_admin.get(said["src"], headers={"Range": f"bytes={at + 3}-{at + 20}"})
    assert part.status_code == 206 and part.data == whole.data[at + 3:at + 21]
    assert part.headers["Content-Range"] == f"bytes {at + 3}-{at + 20}/{len(whole.data)}"
    assert as_admin.get(said["src"], headers={"If-None-Match": whole.headers["ETag"]}).status_code == 304

    back = as_admin.post(f"/api/asset/{asset}/rotate", json={"rotation": 0}).get_json()
    assert (back["width"], back["height"]) == (320, 180)
    assert as_admin.get(back["src"]).data == source.read_bytes()


@needs_ffmpeg
def test_films_and_the_seek_bar_follow_the_turn(tmp_path):
    from ninaivu.features.films import media as films

    source = _film(tmp_path / "a.mp4")
    clip = films.Clip("ffmpeg", {"path": str(source), "rotation": 90}, {"kind": "video", "dur": 1, "offset": 0}, (640, 360))
    try:
        assert clip.frame(0.2).getpixel((400, 180))[0] > 150      # red, now on the right
    finally:
        clip.close()
    sheet = tmp_path / "sheet.jpg"
    assert scrub_sheet.make(source, 10.0, sheet, 90) in (True, False)
    if sheet.exists():
        with Image.open(sheet) as image:
            assert image.height > image.width / scrub_sheet.COLUMNS


@needs_ffmpeg
@pytest.mark.parametrize("had, step, carried", [(90, 90, 180), (90, 270, 0), (0, 90, 90)])
def test_turning_the_file_starts_from_how_it_is_seen(as_admin, app, had, step, carried):
    from conftest import ADMIN
    from ninaivu.media.scanner import Scanner
    from ninaivu.storage import db

    cfg = app.config["MV_CONFIG"]
    source = _film(Path(cfg.active_root) / "lying.mp4")
    before = source.read_bytes()
    Scanner(cfg)._run(Path(cfg.active_root), full=True)
    conn = db.connect(cfg.db_path)
    asset = _row(conn)["id"]
    as_admin.post(f"/api/asset/{asset}/rotate", json={"rotation": had})
    said = as_admin.post("/api/rotate", json={"ids": [asset], "rotation": step,
                                              "password": ADMIN[1]}).get_json()
    assert said["rotated"] == 1, said
    assert (_row(conn)["rotation"], turn_file.video_rotation(source)) == (0, carried)
    assert (source.read_bytes() == before) is (carried == 0)
    assert _thumb(cfg, _row(conn))[0] == ["top", "right", "bottom", "left"][carried // 90]
