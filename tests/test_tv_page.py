"""The TV album in a TV's web browser, at /tv (ninaivu/server/tv_page.py).

What is covered: the page and its photographs open with nobody signed in;
only the chosen album's photographs are listed or served, never a hidden one;
a device outside the house, a request a proxy passed on and a foreign host
name are refused; the port opens only with HTTPS on and an album chosen; and
the console says what to type.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import urllib.error
import urllib.request

import pytest

from conftest import ADMIN, login
from ninaivu.server import tv_album, tv_page
from ninaivu.server.tv_album import TvAlbum
from ninaivu.server.tv_page import TvPage
from ninaivu.storage import db

LAN_PEER = "192.168.1.20"
HOST = {"Host": "ninaivu.local"}


@pytest.fixture()
def house(monkeypatch):
    monkeypatch.setattr(tv_album, "on_link_networks",
                        lambda: (ipaddress.ip_network("192.168.1.0/24"),))
    monkeypatch.setattr(tv_page, "_ipv4_home_addresses", lambda: ["192.168.1.10"])


@pytest.fixture()
def page(scanned, house):
    cfg, conn, _ = scanned
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM assets WHERE kind='picture' AND trashed=0 ORDER BY id")]
    found = TvPage(TvAlbum(cfg, lambda: db.connect(cfg.db_path)))
    cfg.tv_album = db.create_album(conn, "Living room")
    db.album_add(conn, cfg.tv_album, ids[:3])
    conn.commit()
    yield cfg, conn, found, ids
    found.close()


def _get(page, path, peer=LAN_PEER, headers=HOST, method="GET"):
    return page.respond(method, path, headers, b"", peer, "")


def _listed(page):
    return json.loads(_get(page, "/tv/album.json").body)


def _free_port():
    with socket.socket() as probe:
        probe.bind(("0.0.0.0", 0))
        return probe.getsockname()[1]


def test_the_page_and_its_photographs(page):
    _, _, tv, ids = page
    assert _get(tv, "/").headers["Location"] == "/tv"
    for path, mime in (("/tv", "text/html"), ("/tv/tv.js", "text/javascript"),
                       ("/tv/tv.css", "text/css"), ("/tv/awake.mp4", "video/mp4")):
        reply = _get(tv, path)
        assert reply.status == 200 and reply.headers["Content-Type"].startswith(mime)
        assert "frame-ancestors 'none'" in reply.headers["Content-Security-Policy"]
    listed = _listed(tv)
    assert listed["album"] == "Living room"
    assert sorted(i for i, _ in listed["photos"]) == ids[:3]
    photo = _get(tv, f"/tv/photo/{ids[0]}.jpg")
    assert photo.status == 200 and photo.headers["Content-Type"] == "image/jpeg"
    assert photo.headers["Cross-Origin-Resource-Policy"] == "same-origin"


def test_only_the_chosen_album_and_nothing_hidden(page):
    cfg, conn, tv, ids = page
    assert _get(tv, f"/tv/photo/{ids[3]}.jpg").status == 404
    conn.execute("UPDATE assets SET visibility=2 WHERE id=?", (ids[0],))
    conn.commit()
    assert sorted(i for i, _ in _listed(tv)["photos"]) == ids[1:3]
    assert _get(tv, f"/tv/photo/{ids[0]}.jpg").status == 404
    cfg.tv_album = 0
    assert _listed(tv) == {"album": None, "photos": []}
    assert _get(tv, f"/tv/photo/{ids[1]}.jpg").status == 404


@pytest.mark.parametrize("path", ["/tv", "/tv/album.json", "/tv/photo/1.jpg"])
def test_who_is_refused(page, path):
    _, _, tv, _ = page
    assert _get(tv, path, peer="8.8.8.8").status == 403
    assert _get(tv, path, peer="100.100.1.1").status == 403          # Tailscale
    assert _get(tv, path, peer="127.0.0.1",
                headers={**HOST, "X-Forwarded-For": "8.8.8.8"}).status == 403
    assert _get(tv, path, headers={"Host": "photos.example.com"}).status == 421
    assert _get(tv, path, method="POST").status == 405


def test_the_port_opens_only_with_https_and_an_album(page, monkeypatch):
    cfg, _, tv, _ = page
    port = _free_port()
    monkeypatch.setattr(tv_page, "PORTS", (port,))
    tv.sync()
    assert tv.port is None, "with HTTPS off the family app answers /tv itself"
    tv.https = True
    tv.sync()
    assert tv.port == port and tv.problem is None
    assert tv.addresses("ninaivu.local") == [f"http://192.168.1.10:{port}/tv",
                                             f"http://ninaivu.local:{port}/tv"]
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:
        assert response.url.endswith("/tv") and b"tv.js" in response.read()
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=10)
    assert refused.value.code == 404
    cfg.tv_album = 0
    tv.sync()
    assert tv.port is None and tv.addresses("ninaivu.local") == []


def test_ports_in_use_are_said_not_raised(page, monkeypatch):
    _, _, tv, _ = page
    with socket.socket() as holder:
        holder.bind(("0.0.0.0", 0))
        holder.listen(1)
        monkeypatch.setattr(tv_page, "PORTS", (holder.getsockname()[1],))
        tv.https = True
        tv.sync()
        assert tv.port is None and "used by other programs" in tv.problem


def test_only_this_mac_and_tailscale_keeps_it_shut(page, monkeypatch):
    cfg, _, tv, _ = page
    monkeypatch.setattr(tv_page, "PORTS", (_free_port(),))
    monkeypatch.setattr(cfg, "tailscale_only", True)
    tv.https = True
    tv.sync()
    assert tv.port is None


def test_the_family_app_answers_it_with_nobody_signed_in(app, people, scanned, house, monkeypatch):
    cfg, conn, _ = scanned
    cfg.open_browsing = False
    first = conn.execute("SELECT id FROM assets WHERE kind='picture' ORDER BY id").fetchone()["id"]
    album_id = db.create_album(conn, "Living room")
    db.album_add(conn, album_id, [first])
    conn.commit()
    monkeypatch.setattr(TvAlbum, "start", lambda self, **_: False)
    monkeypatch.setattr(cfg, "port", 80)
    app.config["MV_HOSTNAMES"] = {"family": "ninaivu.local"}
    chosen = login(app.test_client(), *ADMIN).put("/api/admin/tv-album", json={"album_id": album_id})
    assert chosen.get_json()["browser_addresses"] == ["http://192.168.1.10/tv",
                                                       "http://ninaivu.local/tv"]

    home = {"REMOTE_ADDR": LAN_PEER}
    nobody = app.test_client()
    assert nobody.get("/tv", environ_base=home).status_code == 200
    assert nobody.get("/tv/album.json", environ_base=home).get_json()["photos"][0][0] == first
    assert nobody.get(f"/tv/photo/{first}.jpg", environ_base=home).status_code == 200
    part = nobody.get("/tv/awake.mp4", environ_base=home, headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and len(part.data) == 10
    assert nobody.get("/tv", environ_base={"REMOTE_ADDR": "100.100.1.1"}).status_code == 403
    assert nobody.get("/api/assets", environ_base=home).status_code == 401
