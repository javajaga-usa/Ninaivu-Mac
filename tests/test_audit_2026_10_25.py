"""Eleventh audit (after 3.0.0, G-01..): two computers, the Secondary's
update, the second copy on any disk, and moved or folded library folders.

Each test names the finding it holds to; the report is
project-audit/ninaivu-audit-2026-10-25.md in the project's files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ninaivu.storage import nested_roots, reroot

from test_nested_library_folders import nested  # noqa: F401 - a fixture used by name
from test_second_copy_any_disk import _run as _copy_run, house  # noqa: F401 - fixture


# --- G-01: a moved library keeps what the Secondary keeps for it -------------------

# As the scanner spells them on this system (reroot.normalise), Windows too.
OLD = str(Path("/Volumes/JApple Extreme SSD/Library"))
NEW = str(Path("/Volumes/JApple Extreme SSD 1/Library"))



def test_the_let_go_record_is_in_the_moved_tables():
    assert "mugil_let_go" in reroot.KEYED_ROOT_TABLES
    assert set(nested_roots._KEYED) == set(reroot.KEYED_ROOT_TABLES)   # noqa: SLF001


# --- G-02: a folder with let-go originals is not folded while they are away ---------

def _let_go(conn, root: str, rel: str) -> None:
    conn.execute("INSERT INTO mugil_let_go (root, rel_path, size, mtime, algo, digest, let_go_at) "
                 "VALUES (?,?,1,1.0,'blake3','x',1.0)", (root, rel))
    conn.commit()


def test_folding_refuses_while_originals_are_only_on_the_secondary(nested):  # noqa: F811
    conn = nested["conn"]
    _let_go(conn, nested["archive"], "2024/01/02/p0.jpg")
    with pytest.raises(nested_roots.HeldOnTheSecondary):
        nested_roots.fold(conn, nested["archive"], nested["master"])
    assert nested_roots.let_go_in(conn, nested["archive"]) == 1


# --- G-04: a second-copy name another file was given is not written over ------------

def test_a_file_named_as_another_was_stored_gets_a_name_of_its_own(house, scanned):  # noqa: F811
    if not house["conn"].execute("SELECT 1 FROM assets WHERE rel_path='trips/what?.jpg'"
                                 ).fetchone():
        pytest.skip("this system's own disk cannot hold the name either")
    _copy_run(house, "exfat")
    copy = house["disk"] / "trips"
    assert (copy / "what.jpg").read_bytes() == b"a question"
    # Later a real "what.jpg" is added to the library.
    (house["library"] / "trips" / "what.jpg").write_bytes(b"an answer")
    scanned[2]._run(house["library"], full=True)
    status = _copy_run(house, "exfat")
    assert not status["error"], status
    assert (copy / "what.jpg").read_bytes() == b"a question", \
        "the copy of what?.jpg was set aside and written over"
    stored = dict(tuple(r) for r in house["conn"].execute(
        "SELECT rel_path, stored_as FROM mirror_copies WHERE rel_path LIKE 'trips/what%'"))
    assert stored["trips/what?.jpg"] == "trips/what.jpg"
    assert stored["trips/what.jpg"] == "trips/what (2).jpg"
    assert (copy / "what (2).jpg").read_bytes() == b"an answer"
    assert not [p for p in copy.iterdir() if "before" in p.name]
