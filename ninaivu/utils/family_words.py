"""What a family calls each other, for the search box.

Amma, Mom and Mother's other names are one person when the family named
somebody by one of them, so any of them typed finds that person. Only when
exactly one person this viewer can see is named by a word of that group: two
"Amma"s (a grandmother and a mother) are left to their names. "Mother" and
"father" are not in the groups: they are as often what a photograph shows as
who is in it.

The names in a library are the family's own and stay as they wrote them, so a
person called பாட்டி there is found by "grandma" too. That is all the Tamil
this edition's search knows; its questions and searches are read in English.

Nothing here touches the database or the network.
"""
from __future__ import annotations

import unicodedata
from typing import Iterable

__all__ = ["RELATIONS", "aliases"]

#: Each group is one relation, every way a family writes it. The first word
#: of a group is only its label.
RELATIONS: tuple[tuple[str, ...], ...] = (
    ("amma", "அம்மா", "mom", "mum", "mummy"),
    ("appa", "அப்பா", "dad", "daddy"),
    ("paati", "patti", "paatti", "பாட்டி", "ஆயா", "grandma", "granny"),
    ("thatha", "thaatha", "தாத்தா", "grandpa", "grandad", "granddad"),
    ("akka", "அக்கா"),
    ("anna", "annan", "அண்ணா", "அண்ணன்"),
    ("thambi", "தம்பி"),
    ("thangai", "thangachi", "தங்கை", "தங்கச்சி"),
    ("mama", "maama", "மாமா"),
    ("mami", "maami", "மாமி"),
    ("athai", "aththai", "அத்தை"),
    ("chithi", "சித்தி"),
    ("chithappa", "சித்தப்பா"),
    ("periyamma", "பெரியம்மா"),
    ("periyappa", "பெரியப்பா"),
)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").strip().casefold()


def aliases(people: Iterable[tuple[int, str]]) -> list[tuple[int, str]]:
    """Other spellings for the people named by a family word, as
    ``(id, spelling)`` pairs, for whoever reads names out of a phrase.

    Only when one person alone, of those this viewer can see, is named by a
    word of that relation: with two, a spelling would have to choose.
    """
    people = [(int(pid), _norm(name)) for pid, name in people if (name or "").strip()]
    found: list[tuple[int, str]] = []
    for group in RELATIONS:
        words = set(group)
        owners = {pid for pid, name in people if name in words}
        if len(owners) != 1:
            continue
        (pid,) = owners
        taken = {name for p, name in people if p == pid}
        # A spelling that is somebody else's whole name stays theirs.
        others = {name for p, name in people if p != pid}
        found.extend((pid, w) for w in group if w not in taken and w not in others)
    return found
