"""What the Mac's desktop widgets are given (runtime/widgets.py).

Only photographs everybody may see, only this day's, in the one folder the
widgets can read; hidden later or turned off, they are gone from it. The
Swift side is compiled where there is a compiler and drawn from what the
server wrote.
"""
from __future__ import annotations

import json
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ninaivu.runtime import widgets

ROOT = Path(__file__).resolve().parents[1]
MACOS = ROOT / "installers" / "macos"

REPORT = {"current": {"verdict": "attention", "headline": "A good week, with 1 thing to look at.",
                      "parts": [{"title": "Copies", "status": "ok", "lines": ["/Volumes/secret"]},
                                {"title": "Free space", "status": "attention"}]}}


@pytest.fixture()
def folder(tmp_path, monkeypatch):
    where = tmp_path / "widgets"
    monkeypatch.setenv(widgets.SWITCH, str(where))
    return where


@pytest.fixture()
def today(scanned):
    """The library, three of its pictures taken on this day in earlier years."""
    cfg, conn, _ = scanned
    now = time.localtime()
    ids = [row[0] for row in conn.execute(
        "SELECT id FROM assets WHERE kind='picture' AND thumb<>'' AND visibility<=1 "
        "AND trashed=0 AND COALESCE(nsfw,0)=0 ORDER BY id LIMIT 3")]
    assert len(ids) == 3
    conn.execute("UPDATE assets SET date_key='2001-07-08'")
    for back, asset in enumerate(ids, start=1):
        conn.execute("UPDATE assets SET date_key=?, dup_group='', sharpness=900, brightness=0.5, "
                     "city='Madurai' WHERE id=?",
                     (f"{now.tm_year - back}-{now.tm_mon:02d}-{now.tm_mday:02d}", asset))
    conn.commit()
    return cfg, conn, ids


def _shown(folder: Path) -> dict:
    return json.loads((folder / widgets.NAME).read_text(encoding="utf-8"))


def test_the_days_photographs_and_the_verdict_are_written(today, folder):
    cfg, conn, ids = today
    assert widgets.write(cfg, conn, REPORT)
    shown = _shown(folder)
    assert shown["day"] == time.strftime("%Y-%m-%d")
    assert {int(p["file"].split("-")[0]) for p in shown["photos"]} == set(ids)
    # A click on one opens that very photograph.
    assert all(int(p["file"].split("-")[0]) == p["id"] for p in shown["photos"])
    for photo in shown["photos"]:
        assert (folder / photo["file"]).read_bytes()[:2] == b"\xff\xd8"
        assert photo["line"].startswith("Madurai · ")
    assert "A year ago today" in {p["title"] for p in shown["photos"]}
    assert shown["health"]["verdict"] == "attention"
    assert "secret" not in json.dumps(shown)
    assert folder.stat().st_mode & 0o077 == 0


def test_nothing_new_asks_for_nothing(today, folder):
    cfg, conn, _ = today
    assert widgets.write(cfg, conn, REPORT)
    assert not widgets.write(cfg, conn, REPORT)


@pytest.mark.parametrize("change", ["visibility=2", "private_to=1", "nsfw=1", "trashed=1"])
def test_a_photograph_hidden_later_leaves_the_folder(today, folder, change):
    cfg, conn, ids = today
    widgets.write(cfg, conn, REPORT)
    conn.execute(f"UPDATE assets SET {change} WHERE id=?", (ids[0],))
    conn.commit()
    assert widgets.write(cfg, conn, REPORT)
    assert not list(folder.glob(f"{ids[0]}-*"))
    assert len(list(folder.glob("*.jpg"))) == 2


def test_turning_it_off_empties_the_folder(today, folder, monkeypatch):
    cfg, conn, _ = today
    asked = []
    monkeypatch.setattr(widgets, "app", lambda: Path("app"))
    monkeypatch.setattr(widgets, "_show_again", asked.append)
    keeper = widgets.WidgetKeeper(cfg, lambda: conn, lambda: REPORT)
    cfg.mac_widgets = True
    assert keeper.tick() and list(folder.iterdir())
    cfg.mac_widgets = False
    assert keeper.tick() and not list(folder.iterdir())
    assert not keeper.tick()
    assert len(asked) == 2


def test_a_second_ninaivu_leaves_the_familys_widgets_alone(today, folder, monkeypatch, tmp_path):
    """A browser test's server, with the widgets off, emptied the real folder."""
    cfg, conn, _ = today
    widgets.write(cfg, conn, REPORT)
    kept = sorted(p.name for p in folder.iterdir())
    monkeypatch.setattr(widgets, "app", lambda: Path("app"))
    monkeypatch.setattr(widgets, "_show_again", lambda app: pytest.fail("nothing changed"))
    other = SimpleNamespace(state_dir=tmp_path / "another", mac_widgets=False)
    assert not widgets.WidgetKeeper(other, lambda: conn, lambda: REPORT).tick()
    assert sorted(p.name for p in folder.iterdir()) == kept


def test_without_the_app_nothing_is_written(today, folder, monkeypatch):
    cfg, conn, _ = today
    monkeypatch.setattr(widgets, "app", lambda: None)
    assert not widgets.WidgetKeeper(cfg, lambda: conn, lambda: REPORT).tick()
    assert not folder.exists()


def test_an_app_without_widgets_is_not_one(tmp_path, monkeypatch):
    from ninaivu.runtime import spotlight
    executable = tmp_path / "Ninaivu.app" / "Contents" / "MacOS" / "ninaivu"
    executable.parent.mkdir(parents=True)
    monkeypatch.setattr(spotlight, "app_executable", lambda: executable)
    monkeypatch.setattr(widgets.sys, "platform", "darwin")
    assert widgets.app() is None
    (executable.parent.parent / "PlugIns" / "NinaivuWidgets.appex").mkdir(parents=True)
    assert widgets.app() == executable


def test_the_sandbox_opens_the_folder_the_server_writes(monkeypatch):
    monkeypatch.delenv(widgets.SWITCH, raising=False)
    with (MACOS / "widgets.entitlements").open("rb") as handle:
        rights = plistlib.load(handle)
    assert rights["com.apple.security.app-sandbox"] is True
    [allowed] = rights["com.apple.security.temporary-exception.files.home-relative-path.read-only"]
    assert Path(str(Path.home()) + allowed) == widgets.folder()
    # Nothing else: no network, no other file.
    assert len(rights) == 2


DRAW = r"""
import AppKit
import SwiftUI

@main struct Draw {
    @MainActor static func main() {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1])
        let shown = Shown.read(folder)
        let days = DayProvider.entries(shown, from: Date(), folder: folder)
        let health = HealthProvider.entry(shown, at: Date())
        let day = ImageRenderer(content: DayView(entry: days[0]).frame(width: 330, height: 155)
            .background(DayBackground(entry: days[0])))
        let safe = ImageRenderer(content: HealthView(entry: health).frame(width: 330, height: 155))
        print(days.count, days.allSatisfy { $0.picture != nil }, health.health?.verdict ?? "none",
              day.cgImage != nil && safe.cgImage != nil,
              DayProvider.entries(nil, from: Date())[0].photo == nil,
              DayProvider.entries(shown, from: Date().addingTimeInterval(172800), folder: folder)[0].photo == nil,
              HealthProvider.entry(shown, at: Date().addingTimeInterval(86400)).health == nil)
    }
}
"""


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"),
                    reason="needs the Mac's Swift compiler")
def test_the_widgets_draw_what_the_server_wrote(today, folder, tmp_path):
    cfg, conn, _ = today
    widgets.write(cfg, conn, REPORT)
    (tmp_path / "draw.swift").write_text(DRAW, encoding="utf-8")
    built = subprocess.run(
        ["swiftc", "-parse-as-library", "-DNINAIVU_WIDGET_TEST",
         "-target", "arm64-apple-macos14.0", str(MACOS / "ninaivu_widgets.swift"),
         str(tmp_path / "draw.swift"), "-o", str(tmp_path / "draw")],
        capture_output=True, text=True, timeout=300, check=False)
    assert built.returncode == 0, built.stderr[-2000:]
    said = subprocess.run([str(tmp_path / "draw"), str(folder)], capture_output=True, text=True,
                          timeout=60, check=False)
    count, *rest = said.stdout.split()
    assert int(count) == 24 - time.localtime().tm_hour, said.stderr[-500:]
    assert rest == ["true", "attention", "true", "true", "true", "true"]
