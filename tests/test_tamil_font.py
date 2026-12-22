"""Names the family wrote in Tamil are drawn in Tamil Sangam MN, the face every
Mac, iPhone and iPad has, and no page asks the server for a font file."""

import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parent.parent / "ninaivu" / "static" / "css"


@pytest.mark.parametrize("sheet", ["style.css", "share.css", "ask.css"])
def test_tamil_letters_take_the_devices_own_face(sheet):
    text = (CSS / sheet).read_text(encoding="utf-8")
    faces = [f for f in re.findall(r"@font-face\s*\{(.*?)\}", text, re.S) if '"Ninaivu Tamil"' in f]
    assert len(faces) == 2
    for face in faces:
        assert "Tamil Sangam MN" in face and "U+0B80-0BFF" in face and "url(" not in face
    assert re.search(r':[^;]*"Ninaivu Tamil",\s*"Inter', text), "it leads the text stack"
