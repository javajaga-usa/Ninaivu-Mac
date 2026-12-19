"""The folder picker must not wait on drives it does not need.

The obvious way to find Windows drive letters — `Path("Z:\\").exists()` for
every letter — blocks on exactly the drives that are slow: a mapped network
share whose server is off waits for SMB to give up, an empty optical drive
spins up, a card reader with no card stalls. Twenty-four of those ran on every
folder the picker opened, which is why it sat on "Loading…".
"""

from pathlib import Path

import pytest

from ninaivu.server import config as cfg_mod
from ninaivu.server.config import default_browse_roots


def test_the_answer_is_cached_between_navigations(monkeypatch):
    """The picker asks on every click; the answer changes when hardware does."""
    cfg_mod._BROWSE_CACHE.update(at=0.0, roots=None)
    calls = []
    real = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: calls.append(self) or real(self))

    default_browse_roots()
    first = len(calls)
    assert first > 0
    default_browse_roots()
    assert len(calls) == first, "the second navigation walked the disk again"


def test_the_cache_expires_so_a_new_drive_turns_up(monkeypatch):
    cfg_mod._BROWSE_CACHE.update(at=0.0, roots=None)
    default_browse_roots()
    cached_at = cfg_mod._BROWSE_CACHE["at"]
    monkeypatch.setattr(cfg_mod.time, "time",
                        lambda: cached_at + cfg_mod.BROWSE_CACHE_SECONDS + 1)
    calls = []
    real = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: calls.append(self) or real(self))
    default_browse_roots()
    assert calls, "the cache never expired, so a drive plugged in stays invisible"


# --- macOS ------------------------------------------------------------------

ROUTE = """   route to: default
destination: default
       mask: default
    gateway: 192.168.1.1
  interface: en0
      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>
"""

IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.1.42 netmask 0xffffff00 broadcast 192.168.1.255
bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.64.1 netmask 0xffffff00 broadcast 192.168.64.255
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1400
\tinet 100.85.1.2 --> 100.85.1.2 netmask 0xffffffff
"""


@pytest.fixture()
def macos(monkeypatch):
    from ninaivu.utils import netinfo as ni

    monkeypatch.setattr(ni.sys, "platform", "darwin")
    monkeypatch.setattr(ni, "_run", lambda command:
                        ROUTE if command[0] == "route" else IFCONFIG)
    return ni


def test_macos_finds_its_adapters_without_ip_or_proc(macos):
    """macOS has neither `ip` nor /proc — the Linux branch returns nothing."""
    names = [a["name"] for a in macos.adapters()]
    assert "en0" in names and "bridge100" in names
    assert "lo0" not in names


def test_macos_picks_the_wifi_address_not_the_vm_bridge(macos):
    assert macos.best_address() == "192.168.1.42", (
        "bridge100 is UTM/Parallels and utun4 is a VPN; neither is reachable "
        "from a phone, and both look like ordinary addresses")


def test_macos_marks_only_the_routed_adapter(macos):
    routed = {a["name"] for a in macos.adapters() if a["gateway"]}
    assert routed == {"en0"}
