"""macOS's own word on heat and memory (runtime/mac_pressure.py), and what
slows down for it."""
import sys

import pytest

from ninaivu.archive.pacing import ArchivePacer, SystemConditions
from ninaivu.runtime import mac_pressure as mac
from ninaivu.server.pressure import Pressure

GB = 1024 ** 3


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's own levels")
def test_this_mac_answers():
    assert mac.thermal() in range(6)
    assert mac.memory() in (mac.NORMAL, mac.WARNING, mac.CRITICAL)


def _pressure(heat, memory):
    return Pressure(None, memory=lambda: (64 * GB, 128 * GB), cores=16, levels=lambda: (heat, memory))


@pytest.mark.parametrize("heat, memory, room, held", [
    (None, None, 8, False), (mac.COOL, mac.NORMAL, 8, False),
    (mac.WARM, mac.NORMAL, 8, False),               # a Mac at full work is often warm, and well
    (mac.HOT, mac.NORMAL, 4, False), (mac.COOL, mac.WARNING, 4, False),
    (mac.TOO_HOT, mac.NORMAL, 4, True), (mac.COOL, mac.CRITICAL, 4, True)])
def test_the_analysis_slows_and_waits(heat, memory, room, held):
    pressure = _pressure(heat, memory)
    assert bool(pressure.hold()) is held
    if not held:
        assert pressure.room(8) == room


def test_a_test_with_its_own_memory_figures_is_not_told_of_this_mac():
    assert Pressure(None, memory=lambda: (1, 2)).levels() == (None, None)


@pytest.mark.parametrize("heat, state", [(None, "running"), (mac.WARM, "running"),
                                         (mac.HOT, "throttled"), (mac.TOO_HOT, "paused")])
def test_a_backup_slows_and_waits(heat, state):
    decided = ArchivePacer._decision(SystemConditions(False, None, None, heat))[0]
    assert decided == state or (state == "running" and decided not in ("throttled", "paused"))
