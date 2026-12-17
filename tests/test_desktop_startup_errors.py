"""Packaged entry points report failures before claiming the desktop."""
from ninaivu.desktop import app, errors, tray


def test_startup_failure_is_visible(monkeypatch):
    def fail(argv):
        raise ValueError('The relocated index is unavailable')
    told = []
    monkeypatch.setattr(app, '_main', fail)
    monkeypatch.setattr(errors, 'tell', told.append)
    assert app.main([]) == 1
    assert 'relocated index is unavailable' in told[0]


def test_packaged_entry_reports_import_failure(monkeypatch):
    import sys
    from ninaivu.desktop import launch
    told = []
    monkeypatch.setitem(sys.modules, 'ninaivu.desktop.app', None)
    monkeypatch.setattr(errors, 'tell', told.append)
    assert launch.main([]) == 1
    assert 'Could not open Ninaivu' in told[0]
