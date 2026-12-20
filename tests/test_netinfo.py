"""Picking the address a phone can actually reach.

A Windows machine with Hyper-V, WSL, VirtualBox or a VPN has several IPv4
addresses and several of them start 192.168., so "looks like a LAN address" is
not enough. The adapter with a default gateway is the one on the home network;
the virtual ones have none. Getting this wrong is what makes a phone sit and
time out rather than fail fast, so it is worth pinning down properly.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import netinfo


def test_no_gateway_anywhere_returns_nothing_rather_than_guessing(monkeypatch):
    monkeypatch.setattr(netinfo.sys, "platform", "darwin")
    monkeypatch.setattr(netinfo, "_run", lambda command: (
        "en0: flags=8863<UP,BROADCAST,RUNNING> mtu 1500\n"
        "\tinet 192.168.176.1 netmask 0xfffff000 broadcast 192.168.191.255\n"
        if command[0].endswith("ifconfig") else ""))
    assert netinfo.best_address() is None, (
        "offering an address with no route out is worse than saying nothing")


def test_unparsable_output_is_soft(monkeypatch):
    monkeypatch.setattr(netinfo.sys, "platform", "darwin")
    monkeypatch.setattr(netinfo, "_run", lambda command: "")
    assert netinfo.adapters() == []
    assert netinfo.best_address() is None


def test_linux_falls_back_to_proc_when_there_is_no_ip_binary(monkeypatch):
    """Containers and cut-down systems have /proc/net/route and no `ip`."""
    if not Path("/proc/net/route").is_file():
        # The fallback reads the host's real routing table; only a Linux
        # machine has one to read.
        pytest.skip("needs a Linux /proc/net/route to read")
    monkeypatch.setattr(netinfo.sys, "platform", "linux")
    monkeypatch.setattr(netinfo, "_run", lambda command: "")
    rows = netinfo.adapters()
    assert rows, "the routing table was readable and still produced nothing"
    assert all(r["gateway"] for r in rows)


def test_same_network_compares_the_subnet():
    assert netinfo.same_network("192.168.1.24", "192.168.1.1")
    assert not netinfo.same_network("192.168.1.24", "192.168.176.1")


# --- the address the banner offers ------------------------------------------

def test_lan_addresses_puts_the_routed_adapter_first(monkeypatch):
    """Hyper-V's 192.168.176.1 must not outrank the real Wi-Fi address."""
    from ninaivu.utils import netinfo as bundled
    from ninaivu.utils import tls

    monkeypatch.setattr(tls, "_probe", lambda target: None)
    monkeypatch.setattr(bundled, "gateway_addresses", lambda: ["192.168.1.24"])
    monkeypatch.setattr(
        tls.socket, "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", (addr, 0)) for addr in
                         ("192.168.0.1", "192.168.1.24", "172.29.16.1")])
    assert tls.lan_addresses()[0] == "192.168.1.24"
