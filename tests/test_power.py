"""Race-to-idle power policy: the phase books, kept unmanaged everywhere."""

from ninaivu.utils.power import PowerPolicy


def test_serving_stays_unmanaged():
    policy = PowerPolicy()

    assert policy.start() is False
    assert policy.snapshot() == {
        "mode": "unmanaged", "managed": False, "archive_active": False,
    }


def test_archive_phase_is_counted_and_returns_to_serving():
    policy = PowerPolicy()
    policy.start()

    assert policy.archive_started() is False
    assert policy.snapshot()["archive_active"] is True

    policy.archive_finished()
    assert policy.snapshot()["archive_active"] is False


def test_nested_archive_holds_the_phase_until_the_last_finish():
    policy = PowerPolicy()
    policy.start()
    policy.archive_started()
    policy.archive_started()

    policy.archive_finished()
    assert policy.snapshot()["archive_active"] is True
    policy.archive_finished()

    assert policy.snapshot()["archive_active"] is False


def test_stop_clears_the_books():
    policy = PowerPolicy()
    policy.start()
    policy.stop()

    assert policy.snapshot() == {
        "mode": "unmanaged", "managed": False, "archive_active": False,
    }
