"""What Siri and Shortcuts ask of Ninaivu, through the App Intents that live
in the app's own executable (installers/macos/ninaivu_intents.swift).

The intents have no session and no password to offer, the way ``stop.bat``
has none for ``/api/admin/shutdown``: they prove themselves with the token
from the run file in the state directory, which is written readable only by
the account Ninaivu runs as. Anybody able to read that file already owns this
machine's library by other means; anybody who cannot gets a 404, not a 403,
because a route that answers "wrong token" invites guessing at the right one.

Three asks are answered here, each a small piece of what the app can do:

* ``POST /api/admin/intents/backup`` — make one backup now, instead of
  waiting for the schedule.
* ``POST /api/admin/intents/day`` — how many photographs were taken on a day
  a year ago ("Show this day last year").
* ``POST /api/admin/intents/ask`` — a question about the photographs,
  answered plainly, within the owner's own limits, exactly as the family app
  answers it.

A Shortcut on a phone, a tablet or another Mac has no run file to read. It
proves itself instead with the **Shortcut key** that ``ninaivu shortcuts``
made and wrote into the Shortcuts it made (cli/shortcuts.py), sent as the
``X-Ninaivu-Shortcut-Key`` header. Only its SHA-256 is kept here, in the
state folder, readable by Ninaivu's own account alone; making a new key
turns the old one away. The key counts only from the home network or
Tailscale, and never through a proxy or tunnel: the same 404 everywhere
else.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
from datetime import date, datetime
from pathlib import Path

from flask import current_app, g, jsonify, request

from ..server import auth, features, visibility
from ..storage import db
from ..words import Said, filled
from ._body import json_object
from .admin_api import admin_bp, from_this_machine


def _cfg():
    return current_app.config["MV_CONFIG"]


def _token_proves_local() -> bool:
    """Whether the request is from this machine, holding the run file's token
    — the same proof ``/api/admin/shutdown`` asks of ``stop.bat``.

    The token travels as the body's ``token`` or the ``X-Ninaivu-Token``
    header. The comparison is constant time, because it is the whole of the
    check.
    """
    if not from_this_machine():
        return False
    expected = current_app.config.get("MV_STOP_TOKEN")
    if not expected:
        return False
    data = json_object()
    data = data if isinstance(data, dict) else {}       # still 404, never 400
    offered = str(data.get("token") or request.headers.get("X-Ninaivu-Token") or "")
    return hmac.compare_digest(offered.encode("utf-8"), str(expected).encode("utf-8"))


#: The file in the state folder that keeps the Shortcut key's SHA-256.
KEY_FILE = "shortcut-key.sha256"
#: The header a Shortcut sends its key in.
KEY_HEADER = "X-Ninaivu-Shortcut-Key"
#: Tailscale's addresses (100.64.0.0/10), which ``is_private`` leaves out.
TAILNET = ipaddress.ip_network("100.64.0.0/10")


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def make_key(state_dir: Path) -> str:
    """A new Shortcut key: its SHA-256 written to the state folder, readable
    by this account alone, and the key itself handed back once, to be written
    into the Shortcuts. The key before it no longer counts."""
    key = secrets.token_urlsafe(32)
    target = Path(state_dir) / KEY_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(_digest(key) + "\n")
    os.replace(partial, target)
    return key


def _from_home(address: str) -> bool:
    """Whether *address* is on this home's network or its Tailscale: a
    private, link-local or loopback address, or one of Tailscale's."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_link_local or ip.is_loopback or ip in TAILNET


def _key_proves_home() -> bool:
    """Whether the request carries the Shortcut key from the home network or
    Tailscale. A request through a proxy or a tunnel never counts: behind one
    the address is the proxy's own, whoever is on the other side."""
    offered = request.headers.get(KEY_HEADER, "")
    if not offered:
        return False
    if any(request.headers.get(h) for h in auth.FORWARDING_HEADERS):
        return False
    if int(getattr(_cfg(), "trusted_proxies", 0) or 0) > 0:
        return False
    if not _from_home((request.remote_addr or "").strip()):
        return False
    try:
        kept = (Path(_cfg().state_dir) / KEY_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not kept:
        return False
    return hmac.compare_digest(_digest(offered).encode("ascii"), kept.encode("ascii"))


def _proven() -> bool:
    """This machine's run-file token, or a Shortcut's key from home."""
    return _token_proves_local() or _key_proves_home()


def _owner() -> auth.User | None:
    """The first active administrator — the account Ninaivu runs as.

    The token proves the request came from this machine; this machine's owner
    is the administrator, and the intents answer with this person's view of
    the library: the same one the console shows.
    """
    for user in auth.list_users(db.connect(_cfg().db_path)):
        if user.role == auth.ROLE_ADMIN and user.active:
            return user
    return None


def _day_a_year_ago() -> str:
    """Today's month and day, one year back: what "this day last year"
    means. A 29th of February falls back to the 28th, the year before having
    none of its own."""
    today = date.today()
    try:
        return today.replace(year=today.year - 1).isoformat()
    except ValueError:                                   # 29 February
        return today.replace(year=today.year - 1, day=28).isoformat()


@admin_bp.post("/api/admin/intents/backup")
def intents_backup():
    """Back up now, at the request of a Shortcut or of Siri."""
    if not _proven():
        return jsonify({"error": "not found"}), 404
    keeper = current_app.config.get("MV_BACKUPS")
    if keeper is None:
        return jsonify({"error": "Backups are not configured."}), 400
    made = keeper.run()
    if made is None:
        return jsonify({"error": keeper.last_error
                        or "A backup is already being written."}), 409
    return jsonify({"ok": True, **keeper.state()})


@admin_bp.post("/api/admin/intents/day")
def intents_day():
    """How many photographs were taken on a day, for "Show this day last
    year": the day a year ago, unless a ``date`` is asked for in the body
    (``YYYY-MM-DD``; one that is not a day is taken as the day a year ago).

    Counted within the owner's own limits, the way the gallery counts them:
    the bin is left out, as everywhere else.
    """
    if not _proven():
        return jsonify({"error": "not found"}), 404
    owner = _owner()
    if owner is None:
        return jsonify({"error": "not found"}), 404
    g.user = owner

    day = _day_a_year_ago()
    asked = str(json_object().get("date") or "")
    if asked:
        try:
            day = datetime.strptime(asked, "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass                                           # the day stands

    limits = visibility.current().limits()
    _rows, total = db.query_assets(db.connect(_cfg().db_path),
                                    visibility.current().roots,
                                    limit=1, offset=0,
                                    columns=("id",), sort="date_desc",
                                    **limits,
                                    date_from=day, date_to=day)
    return jsonify({"ok": True, "date": day, "count": int(total)})


@admin_bp.post("/api/admin/intents/ask")
def intents_ask():
    """A question about the photographs, for "Ask Ninaivu" in Shortcuts or
    Siri: answered plainly, as the family app answers it, within the owner's
    own limits. Nothing leaves the computer, and no writing model is asked
    for — the answer is the plain one, ready to be read aloud."""
    if not _proven():
        return jsonify({"error": "not found"}), 404
    if not features.on(_cfg(), "ask_ninaivu"):
        return jsonify({"error": "not found"}), 404
    owner = _owner()
    if owner is None:
        return jsonify({"error": "not found"}), 404

    asked = str(json_object().get("question") or "").strip()
    from ..features.ask_ninaivu import routes as ask_routes   # noqa: PLC0415
    if not asked or len(asked) > ask_routes.MAX_QUESTION:
        return jsonify({"error": Said("A question can be at most {max} characters.",
                                      max=ask_routes.MAX_QUESTION)}), 400

    g.user = owner
    if not ask_routes._asking.acquire(timeout=1.0):            # noqa: SLF001
        return jsonify({"error": "Ninaivu is answering other questions; ask again in a moment."}), 429
    try:
        answer = ask_routes._answer(asked, plain=True)          # noqa: SLF001
    finally:
        ask_routes._asking.release()                            # noqa: SLF001
    text = "\n".join(_plain_sentence(line) for line in answer["lines"])
    return jsonify({"ok": True, "total": answer["total"], "text": text})


def _plain_sentence(line: dict) -> str:
    """One answer line, in the words it was given: the blanks filled.

    The lines arrive as ``{"key", "params"}``, the plain sentences the
    family app's page puts in its own language; here they are read as they
    were written, for a Shortcut's dialog or for Siri to speak.
    """
    return filled(str(line["key"]), line.get("params") or {})
