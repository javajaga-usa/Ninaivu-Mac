"""Ninaivu-Mac counts its versions from 1.0.0, after the original Ninaivu's 6.0.0."""
from ninaivu import __version__, version_key
from ninaivu.desktop import portable
from ninaivu.storage import full_export


def test_the_original_ninaivus_versions_come_before_this_editions():
    assert version_key("6.0.0") < version_key("1.0.0") < version_key("1.0.1") < version_key("1.10.0")
    assert version_key("6.9.9") < version_key(__version__)
    assert version_key(None) < version_key("6.0.0")


def test_every_comparison_goes_through_the_same_order():
    assert portable._version_key("6.0.0") < portable._version_key("1.0.0")
    assert full_export._version_key("6.0.0") < full_export._version_key("1.0.0")
