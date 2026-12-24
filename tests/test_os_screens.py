"""What each screen shows on macOS, Windows and Linux.

The Control Panel on the portable Linux download runs on a Tk built without
Xft (python-build-standalone's), which has X's core fonts only and no
fallback to another face: the shapes on its buttons and its curly quotes came
out as boxes. Linux desktops other than GNOME keep dark mode and scaling in
their own places. The console's hints showed Windows and Mac paths on every
computer, and only the Windows build carried a Tamil font.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytest.importorskip("tkinter")
from ninaivu.desktop import app, theme  # noqa: E402
from conftest import stop_panel  # noqa: E402


# ---------------------------------------------------------------------------
# The Control Panel on a Tk with core fonts only
# ---------------------------------------------------------------------------

def test_core_fonts_are_told_from_xft_by_the_tk_itself():
    def root(answer):
        return SimpleNamespace(tk=SimpleNamespace(call=lambda *a: answer))
    assert app.core_fonts_only(root("x11")) is True
    assert app.core_fonts_only(root("xft")) is False

    def no_such(*a):
        raise app.tk.TclError("no pkgconfig")       # Windows and macOS have none
    assert app.core_fonts_only(SimpleNamespace(tk=SimpleNamespace(call=no_such))) is False


def test_core_fonts_get_plain_letters_and_nothing_else_changes():
    assert app.glyphs('▶  Start', plain=True) == 'Start'
    assert app.glyphs('●  Running', plain=True) == 'Running'
    assert app.glyphs('○  Stopped', plain=True) == 'Stopped'
    assert app.glyphs('✕ Hide', plain=True) == 'Hide'
    assert app.glyphs('Checking server…', plain=True) == 'Checking server...'
    assert app.glyphs('The two passwords don’t match.', plain=True) == "The two passwords don't match."
    assert app.glyphs('•', plain=True) == '*'
    # Every letter left is one a core font has.
    for _fancy, simple in app.PLAIN:
        assert all(ord(c) < 128 for c in simple)
    assert app.glyphs('▶  Start', plain=False) == '▶  Start'
    assert app.glyphs('', plain=True) == ''


@pytest.mark.fresh_process
def test_the_panel_says_its_lines_in_letters_its_fonts_have(monkeypatch):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display for Tk")
    try:
        monkeypatch.setattr(app, "_plain", True)
        line = app.Words(root, value='Checking server…')
        assert line.get() == 'Checking server...'
        line.set('●  Running')
        assert line.get() == 'Running'
        monkeypatch.setattr(app, "_plain", False)
        line.set('●  Running')
        assert line.get() == '●  Running'
    finally:
        root.destroy()


def test_a_password_box_is_never_a_line_the_panel_rewrites():
    source = (ROOT / "ninaivu" / "desktop" / "app.py").read_text(encoding="utf-8")
    assert "first, again = tk.StringVar(), tk.StringVar()" in source
    assert "show=glyphs('•')" in source


# ---------------------------------------------------------------------------
# Scaling
# ---------------------------------------------------------------------------

def _xrdb(text):
    return lambda *a, **k: SimpleNamespace(stdout=text, returncode=0)


def test_a_linux_desktop_scaled_up_says_so_in_xft_dpi():
    assert app.desktop_dpi("linux", run=_xrdb("Xft.antialias:\t1\nXft.dpi:\t192\n")) == 192.0
    assert app.desktop_dpi("linux", run=_xrdb("Xft.dpi:\t96\n")) is None       # Tk's own
    assert app.desktop_dpi("linux", run=_xrdb("")) is None
    assert app.desktop_dpi("linux", run=_xrdb("Xft.dpi: lots\n")) is None
    assert app.desktop_dpi("darwin", run=_xrdb("Xft.dpi:\t192\n")) is None

    def missing(*a, **k):
        raise FileNotFoundError("xrdb")
    assert app.desktop_dpi("linux", run=missing) is None


# ---------------------------------------------------------------------------
# Dark mode on Linux desktops that are not GNOME
# ---------------------------------------------------------------------------

def _answers(by_program):
    def run(command, **kwargs):
        answer = by_program.get(command[0])
        if answer is None:
            raise FileNotFoundError(command[0])
        return SimpleNamespace(stdout=answer, returncode=0)
    return run


def test_xfce_says_dark_in_its_own_settings(tmp_path):
    # MX Linux and Xubuntu: gsettings is there, but GNOME's keys stay at default.
    run = _answers({"gsettings": "'default'\n", "xfconf-query": "Greybird-dark\n"})
    assert theme.system_prefers_dark("linux", run=run, environ={"HOME": str(tmp_path)}) is True
    run = _answers({"gsettings": "'default'\n", "xfconf-query": "Greybird\n"})
    assert theme.system_prefers_dark("linux", run=run, environ={"HOME": str(tmp_path)}) is False


def test_kde_and_a_theme_named_in_the_environment_say_dark(tmp_path):
    nothing = _answers({})
    assert theme.system_prefers_dark("linux", run=nothing, environ={"GTK_THEME": "Adwaita:dark"}) is True
    (tmp_path / "kdeglobals").write_text("[General]\nColorScheme=BreezeDark\n", encoding="utf-8")
    assert theme.system_prefers_dark("linux", run=nothing, environ={"XDG_CONFIG_HOME": str(tmp_path)}) is True
    (tmp_path / "kdeglobals").write_text("[General]\nColorScheme=BreezeLight\n", encoding="utf-8")
    assert theme.system_prefers_dark("linux", run=nothing, environ={"XDG_CONFIG_HOME": str(tmp_path)}) is False


# ---------------------------------------------------------------------------
# The console's sample paths, and the system-folder refusal
# ---------------------------------------------------------------------------

def test_what_people_read_is_written_for_a_mac():
    """No Explorer, no drive letters and no Ctrl keys in the pages' own words.
    The pop-up that turns photographs said "opened in Explorer"."""
    static = ROOT / "ninaivu" / "static"
    said = [json.loads((static / "i18n" / "en.json").read_text(encoding="utf-8"))]
    words = [text for table in said for pair in table.items() for text in pair if isinstance(text, str)]
    words += [(ROOT / "ninaivu" / "templates" / name).read_text(encoding="utf-8")
              for name in ("index.html", "admin.html")]
    for text in words:
        found = re.search(r"(?:in|or) Explorer|\b[A-Z]:\\|\bCtrl\b", text)
        assert not found, text[max(0, found.start() - 80):found.end() + 40]


def test_the_system_folder_refusal_uses_this_computers_paths():
    import sys
    from ninaivu.api import api_library
    example = api_library._MEDIA_EXAMPLE
    if sys.platform.startswith("win"):
        assert example.startswith("C:\\Users\\you\\Pictures")
    else:
        assert "C:\\" not in example and example.endswith("rather than /")


@pytest.mark.fresh_process
def test_a_line_that_comes_later_is_not_cut_off_the_bottom(tmp_path, monkeypatch):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display for Tk")
    from ninaivu.desktop.control import Controller
    monkeypatch.setattr(Controller, "record", lambda _: None)
    monkeypatch.setattr("ninaivu.desktop.autostart.supported", lambda platform=None: False)
    monkeypatch.setattr(theme, "system_prefers_dark", lambda platform=None, run=None, environ=None: False)
    controller = Controller(root=tmp_path, cfg=SimpleNamespace(
        state_dir=tmp_path / "state", host="127.0.0.1", port=443, admin_port=3000,
        ai_engine="off", network_access=False))
    dashboard = None
    try:
        dashboard = app.Dashboard(root, controller)
        root.update()
        # The divided pane went on asking for the height it was laid out at.
        dashboard.notice.set("A notice long enough to wrap. " * 40)
        root.update_idletasks()
        upper = dashboard.upper_pane
        assert dashboard._wanted_height() >= upper.winfo_reqheight()
        dashboard._grow_to_fit()
        root.update()
        # Only where the window may grow that tall: it keeps to the room the
        # screen leaves (_room), and the macOS 15 runner's screen is smaller
        # than "screen height less 120" took it to be.
        if dashboard._wanted_height() <= dashboard._room()[1]:
            assert upper.winfo_height() >= upper.winfo_reqheight()
    finally:
        stop_panel(dashboard)
        root.destroy()
