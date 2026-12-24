"""The TV album in a television's own web browser, at an address short enough
to type with a remote: ``ninaivu.local/tv``.

It plays the album the administrator chose for the TVs (server/tv_album.py),
full screen, one photograph after another, with nothing to sign in to. What it
may show and to whom is the TV album's rule and nothing of its own: that one
album, the photographs a family member could see, and only for a device on the
home network. The page adds two refusals a DLNA player never needed, because
its address can be guessed and a browser is what asks for it:

* a request whose ``Host`` is not a name a home uses is refused, so a page on
  the internet cannot read the album through DNS rebinding (server/hosts.py);
* a request a proxy or tunnel passed on is refused. It arrives from this
  computer's own address, and whoever sent it is not in the house.

With HTTPS on, the family app is on another port, with a certificate a TV does
not trust and no way to install one. So this answers plain HTTP on port 80,
which HTTPS leaves free, and serves nothing there but the slideshow. With HTTPS
off the family app has port 80 itself and answers ``/tv`` with the same code
(api/api.py).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .tv_album import Reply, TvAlbum, _ipv4_home_addresses, _plain, _Server, _Handler, \
    album_items, album_name, file_reply

log = logging.getLogger(__name__)

#: Where the page is answered with HTTPS on: 80, which needs no port typed
#: after the name, or 8080 when another program has 80.
PORTS = (80, 8080)

#: How long port 80 is waited for: a restart starts the new Ninaivu while the
#: old one is still letting go of it.
WAIT = 8.0

#: The most photographs one slideshow is given.
MAX_PHOTOS = 20_000

_FILES = Path(__file__).resolve().parent.parent / "static" / "tv"
_STATIC = {
    "/tv": ("tv.html", "text/html; charset=utf-8"),
    "/tv/tv.css": ("tv.css", "text/css; charset=utf-8"),
    "/tv/tv.js": ("tv.js", "text/javascript; charset=utf-8"),
    "/tv/awake.mp4": ("awake.mp4", "video/mp4"),
}

#: On everything the page is made of. Same-origin, so another site cannot put
#: the family's photographs in a page of its own.
_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; "
                                "img-src 'self'; media-src 'self'; connect-src 'self'; "
                                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


class TvPage:
    """The slideshow, and the plain-HTTP port it is served on with HTTPS on."""

    def __init__(self, album: TvAlbum) -> None:
        self.album = album
        self.cfg = album.cfg
        #: Whether the family app is on HTTPS, and so needs the port here.
        #: Said by __main__ before Ninaivu starts.
        self.https = False
        self.problem: str | None = None
        self.port: int | None = None
        self._lock = threading.Lock()
        self._http: _Server | None = None
        self._thread: threading.Thread | None = None
        self._closed = False

    # -- running ---------------------------------------------------------------
    def _wanted(self) -> bool:
        return bool(self.https and not self._closed and self.album.album_id
                    and not getattr(self.cfg, "tailscale_only", False)
                    and self.album._why_not() is None)       # noqa: SLF001

    def sync(self, wait: float = 0.0) -> None:
        """Open the port if a TV album is chosen, close it if not. Never
        raises: what went wrong is kept in :attr:`problem` for the console."""
        with self._lock:
            self.problem = None
            if not self._wanted():
                self._stop()
                return
            if self._http is not None:
                return
            server = self._open(wait)
            if server is None:
                self.problem = ("Ports " + " and ".join(map(str, PORTS))
                                + " are both used by other programs")
                log.warning("tv page: not started: %s", self.problem)
                return
            server.album = self                              # type: ignore[assignment]
            self._http = server
            self.port = int(server.server_address[1])
            self._thread = threading.Thread(target=server.serve_forever,
                                            kwargs={"poll_interval": 0.5},
                                            name="tv-page-http", daemon=True)
            self._thread.start()
            log.info("tv page: serving /tv on port %s", self.port)

    def _open(self, wait: float) -> _Server | None:
        until = time.monotonic() + wait
        own = {int(getattr(self.cfg, name, 0) or 0) for name in ("port", "admin_port", "tv_port")}
        for port in PORTS:
            if port in own:
                continue
            while True:
                try:
                    return _Server(("0.0.0.0", port), _Handler)
                except PermissionError:
                    break
                except OSError:
                    if self._closed or time.monotonic() >= until:
                        break
                    time.sleep(0.25)
        return None

    def _stop(self) -> None:
        server, self._http = self._http, None
        thread, self._thread = self._thread, None
        self.port = None
        if server is not None:
            server.shutdown()
            server.server_close()
            server.drop_open()
        if thread is not None:
            thread.join(5)

    def close(self) -> None:
        """Stop for good: Ninaivu is stopping."""
        self._closed = True
        with self._lock:
            self._stop()

    def addresses(self, hostname: str | None = None) -> list[str]:
        """What to type on the TV: this computer's address first, then its
        name. Every TV can open the address; an Android TV's browser could not
        find the ``.local`` name (24 December 2026). With ``http://``, which
        some browsers otherwise take for ``https``."""
        port = self.port if self.https else int(getattr(self.cfg, "port", 0) or 0)
        if not port or not self.album.album_id \
                or self.album._why_not() is not None:        # noqa: SLF001
            return []
        suffix = "" if port == 80 else f":{port}"
        names = _ipv4_home_addresses() + ([hostname] if hostname else [])
        return [f"http://{name}{suffix}/tv" for name in names]

    # -- answering --------------------------------------------------------------
    def allowed(self, address: Any) -> bool:
        return self.album.allowed(address)

    def respond(self, method: str, target: str, headers: Any, body: bytes,  # noqa: ARG002
                peer: str, host: str) -> Reply:              # noqa: ARG002
        """Answer one request, wherever it came in: this port or the family app."""
        reply = self._answer(method, target, headers, peer)
        for name, value in _HEADERS.items():
            reply.headers.setdefault(name, value)
        return reply

    def _answer(self, method: str, target: str, headers: Any, peer: str) -> Reply:
        from . import hosts                                  # noqa: PLC0415
        from .auth import FORWARDING_HEADERS                 # noqa: PLC0415
        if not self.allowed(peer) or any(headers.get(h) for h in FORWARDING_HEADERS):
            return _plain(403)
        if not hosts.allowed(headers.get("Host") or "", self.cfg):
            return _plain(421, "Not a name for this computer")
        if method not in ("GET", "HEAD"):
            return _plain(405)
        path = urlsplit(target).path
        if path in ("", "/", "/tv/"):
            return Reply(302, {"Location": "/tv", "Cache-Control": "no-store"})
        if path in _STATIC:
            name, mime = _STATIC[path]
            reply = file_reply(_FILES / name, mime, headers.get("Range"))
            reply.headers["Cache-Control"] = "no-cache"
            return reply
        if path == "/tv/album.json":
            return self._list()
        if match := re.fullmatch(r"/tv/photo/(\d{1,18})\.jpg", path):
            if not self.album.album_id:
                return _plain(404)
            return self.album._media("photo", int(match.group(1)), headers,  # noqa: SLF001
                                     self.album.album_id)
        return _plain(404)

    def _list(self) -> Reply:
        """The album's name, and its photographs as [number, day taken]."""
        album_id = self.album.album_id
        conn = self.album.connect()
        items, _ = album_items(conn, self.cfg, album_id, limit=MAX_PHOTOS)
        body = json.dumps({
            "album": album_name(conn, album_id) if items else None,
            "photos": [[item["id"], item.get("date_key") or ""] for item in items
                       if item["kind"] == "picture"],
        }).encode()
        return Reply(200, {"Content-Type": "application/json", "Cache-Control": "no-store"}, body)
