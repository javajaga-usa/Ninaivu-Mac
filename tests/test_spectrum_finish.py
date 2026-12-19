"""The Spectrum edition's own sheet (static/css/spectrum.css).

It is loaded last on both apps, so a mistake in it wins over everything the
pages lay out. Nothing checked it until a rule meant for the narrow window's
bar made the console's sidebar sticky at every width and the console opened
on an empty screen. These read the sheet's rules for the things that went
wrong, or would be easy to get wrong again; tests/spectrum_console_ui.mjs
looks at the console itself in a browser.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHEET = ROOT / "ninaivu" / "static" / "css" / "spectrum.css"


def _text() -> str:
    return re.sub(r"/\*.*?\*/", "", SHEET.read_text(encoding="utf-8"), flags=re.DOTALL)


def _rules(text: str) -> list[tuple[list[str], str, str]]:
    """Every rule as (the @media conditions around it, its selector, its body)."""
    out, stack, at = [], [], 0
    pattern = re.compile(r"([^{}]*)\{|\}")
    while (m := pattern.search(text, at)):
        at = m.end()
        if m.group(0) == "}":
            if stack:
                stack.pop()
            continue
        head = m.group(1).strip()
        if head.startswith("@"):
            stack.append(head)
            continue
        close = text.index("}", at)
        if not any(h.startswith("@keyframes") for h in stack):
            out.append(([h for h in stack if h.startswith("@media")], head, text[at:close]))
        at = close + 1
    return out


def test_the_sheet_is_scoped_to_the_edition():
    for _media, selector, _ in _rules(_text()):
        for part in selector.split(","):
            assert 'html[data-edition="spectrum"]' in part, part.strip()


def test_the_console_sidebar_is_never_made_sticky_at_full_width():
    for media, selector, body in _rules(_text()):
        if re.search(r"\.admin-bar(?![\w:-])", selector) and re.search(r"position\s*:\s*sticky", body):
            assert any("max-width: 1099px" in m for m in media), (media, selector)


def test_the_segmented_track_is_only_for_the_narrow_rows():
    for media, selector, body in _rules(_text()):
        if re.search(r"\.admin-(tabs|groups)(?![\w-])", selector) and "var(--r-pill)" in body:
            assert any("max-width: 1099px" in m for m in media), (media, selector)


def test_every_animation_waits_for_no_preference():
    for media, selector, body in _rules(_text()):
        for value in re.findall(r"(?<![\w-])animation\s*:\s*([^;]+)", body):
            if value.strip() == "none":
                continue
            assert any("prefers-reduced-motion: no-preference" in m for m in media), selector


def test_every_press_and_lift_is_undone_under_reduce():
    text = _text()
    moved = {selector for media, selector, body in _rules(text)
             if re.search(r"(?<![\w-])transform\s*:\s*(?!none)", body)
             and not any("no-preference" in m for m in media)}
    stilled = set()
    for media, selector, body in _rules(text):
        if any("prefers-reduced-motion: reduce" in m for m in media) and "transform: none" in body:
            stilled |= {s.strip() for s in selector.split(",")}
    for selector in moved:
        for part in selector.split(","):
            assert part.strip() in stilled, part.strip()


def test_the_dark_looks_take_their_own_button_face():
    """The light look once pinned the button's gradient to its own hex
    colours, so the dark looks showed the light ones."""
    for _, _, body in _rules(_text()):
        for value in re.findall(r"--spec-face\s*:\s*([^;]+)", body):
            assert "#" not in value, value


def test_the_sheet_ends_with_a_newline():
    assert SHEET.read_text(encoding="utf-8").endswith("\n")
