"""The iPhone's camera from the Mac, for Scan old prints
(runtime/print_camera.py and print_camera.swift).

The window itself needs a person and a phone. What is tested is all round it:
who may open it, what comes back, that its pictures go when they are taken in
or the page is closed, and, where there is a compiler, that whatever macOS
puts on the pasteboard becomes files the scanner can read.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import sys
import time

import pytest
from PIL import Image

from ninaivu.media import print_scan
from ninaivu.runtime import apple, print_camera
from tests.test_print_scan import lay, table

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a Mac's window")


@pytest.fixture(autouse=True)
def closed():
    yield
    print_camera.stop()


def _program(tmp_path, monkeypatch, body: str):
    """A stand-in for the window: a script given the folder and the limit."""
    program = tmp_path / "window.sh"
    program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setattr(print_camera, "available", lambda: True)
    monkeypatch.setattr(apple, "compiled", lambda source, name="": program)
    return program


@pytest.fixture()
def photo(tmp_path):
    path = tmp_path / "prints.jpg"
    lay(lay(table(), (100, 150, 700, 600)), (850, 500, 1450, 950)).save(path, "JPEG", quality=95)
    return path


def _wait(as_family, token, state):
    for _ in range(100):
        said = as_family.get(f"/api/prints/camera/{token}").get_json()["state"]
        if said == state:
            return
        time.sleep(0.05)
    raise AssertionError(f"still {said}")


def test_what_the_iphone_took_is_looked_at_like_a_chosen_photo(as_family, tmp_path, monkeypatch, photo):
    _program(tmp_path, monkeypatch, f'cp "{photo}" "$1/01.jpg"')
    assert as_family.get("/api/prints/capabilities").get_json()["iphone"] is True
    token = as_family.post("/api/prints/camera").get_json()["id"]
    _wait(as_family, token, "done")
    folder = print_camera._window.folder                                # noqa: SLF001
    batch = as_family.post(f"/api/prints/camera/{token}/take")
    assert batch.status_code == 200, batch.get_json()
    found = batch.get_json()
    assert len(found["photos"]) == 1 and len(found["photos"][0]["prints"]) == 2
    assert found["session"]
    # Held as the batch now, and nowhere else.
    assert not folder.exists()
    assert as_family.get(f"/api/prints/camera/{token}").status_code == 404


def test_a_window_closed_without_photographs_is_cancelled(as_family, tmp_path, monkeypatch):
    _program(tmp_path, monkeypatch, "exit 2")
    token = as_family.post("/api/prints/camera").get_json()["id"]
    _wait(as_family, token, "cancelled")
    assert as_family.post(f"/api/prints/camera/{token}/take").status_code == 409


def test_one_window_at_a_time_and_closing_the_page_closes_it(as_family, tmp_path, monkeypatch):
    _program(tmp_path, monkeypatch, "exec sleep 60")
    token = as_family.post("/api/prints/camera").get_json()["id"]
    for _ in range(100):
        if print_camera._window.proc is not None:                       # noqa: SLF001
            break
        time.sleep(0.05)
    window = print_camera._window                                       # noqa: SLF001
    assert as_family.post("/api/prints/camera").status_code == 409
    assert as_family.delete(f"/api/prints/camera/{token}").status_code == 200
    assert window.proc.poll() is not None and not window.folder.exists()
    assert as_family.post("/api/prints/camera").status_code == 202


def test_only_from_the_mac_itself(as_family, as_admin, tmp_path, monkeypatch):
    _program(tmp_path, monkeypatch, "exec sleep 60")
    away = {"REMOTE_ADDR": "192.168.1.30"}
    assert as_family.get("/api/prints/capabilities", environ_overrides=away).get_json()["iphone"] is False
    assert as_family.post("/api/prints/camera", environ_overrides=away).status_code == 404
    token = as_family.post("/api/prints/camera").get_json()["id"]
    assert as_family.get(f"/api/prints/camera/{token}", environ_overrides=away).status_code == 404
    # Nor for anybody else in the family.
    assert as_admin.get(f"/api/prints/camera/{token}").status_code == 404


def test_not_for_a_guest(as_guest, tmp_path, monkeypatch):
    _program(tmp_path, monkeypatch, "exec sleep 60")
    assert as_guest.post("/api/prints/camera").status_code in (401, 403)


def test_not_offered_where_it_cannot_be_compiled(as_family, tmp_path, monkeypatch):
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(tmp_path / "nothing"))
    monkeypatch.setattr(apple, "compilers", lambda: [])
    assert not print_camera.available()
    assert as_family.post("/api/prints/camera").status_code == 404


FEED = r"""
import AppKit
import PDFKit

@main struct Feed {
    static func main() {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1])
        let board = NSPasteboard(name: .init("org.ninaivu.test.\(getpid())"))
        defer { board.releaseGlobally() }
        func put(_ data: Data, _ kind: NSPasteboard.PasteboardType) {
            let item = NSPasteboardItem()
            item.setData(data, forType: kind)
            board.clearContents()
            board.writeObjects([item])
        }
        let tray = Tray(folder: folder, most: 4)
        let jpeg = try! Data(contentsOf: folder.appendingPathComponent("in.jpg"))
        put(jpeg, .init("public.jpeg"))
        print(tray.take(board))
        let pages = PDFDocument()
        for at in 0..<2 { pages.insert(PDFPage(image: NSImage(data: jpeg)!)!, at: at) }
        put(pages.dataRepresentation()!, .pdf)
        print(tray.take(board))
        put(Data("words".utf8), .string)
        print(tray.take(board))
        put(NSImage(data: jpeg)!.tiffRepresentation!, .tiff)
        print(tray.take(board), tray.take(board), tray.full)
        print(tray.files.map { $0.lastPathComponent }.joined(separator: " "))
    }
}
"""


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"),
                    reason="needs the Mac's Swift compiler")
def test_what_macos_hands_over_becomes_photographs(tmp_path):
    (tmp_path / "feed.swift").write_text(FEED, encoding="utf-8")
    built = subprocess.run(
        ["swiftc", "-parse-as-library", "-DNINAIVU_CAMERA_TEST", str(print_camera.SOURCE),
         str(tmp_path / "feed.swift"), "-o", str(tmp_path / "feed")],
        capture_output=True, text=True, timeout=300, check=False)
    assert built.returncode == 0, built.stderr[-2000:]
    folder = tmp_path / "out"
    folder.mkdir()
    taken = io.BytesIO()
    Image.new("RGB", (800, 600), (200, 40, 40)).save(taken, "JPEG")
    (folder / "in.jpg").write_bytes(taken.getvalue())
    said = subprocess.run([str(tmp_path / "feed"), str(folder)], capture_output=True, text=True,
                          timeout=60, check=False)
    # One photo; a two-page scan; words are not a picture; and no more than fit.
    assert said.stdout.split("\n")[:5] == ["1", "2", "0", "1 0 true",
                                           "01.jpg 02.jpg 03.jpg 04.tiff"], said.stderr[-500:]
    # The phone's own bytes, not a copy made of them.
    assert (folder / "01.jpg").read_bytes() == taken.getvalue()
    for name in ("02.jpg", "04.tiff"):
        red, green, _ = print_scan.open_photo(folder / name).getpixel((50, 50))
        assert red > 150 and green < 90
