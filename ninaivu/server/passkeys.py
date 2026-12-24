"""Signing in with Touch ID, Face ID or a device's own screen lock (passkeys).

A passkey is a key pair the person's phone or computer makes for Ninaivu. The
private half stays in the device's keychain and is used only after it has
recognised its owner; Ninaivu keeps the public half, which signs nobody in by
itself. The finger or face never leaves the device, and nothing here learns
anything about it beyond "the owner was recognised".

A passkey is one more way in beside the password or PIN, never instead of it:
no account loses either by adding one, so a lost phone locks nobody out.

Where it works is the browser's rule, not ours. A passkey belongs to the host
*name* it was made at, over HTTPS (or on ``localhost``), and never to a bare
IP address. The port does not count: one made at ``https://ninaivu.local:444``
also opens the console at ``https://ninaivu.local:3000``. One made there does
not work at the Tailscale name, which is another name; add one at each.

The registration answer is read without its attestation, which would say what
make of device it is and nothing we need: the person has just given their
password or PIN, and it is their own account the key is added to.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

#: What Ninaivu accepts, in the order it prefers them: ES256 (every Apple and
#: Android device), Ed25519, and RS256 (Windows Hello).
ES256, ED25519, RS256 = -7, -8, -257
ALGORITHMS = (ES256, ED25519, RS256)

#: How long somebody has to touch the sensor after pressing the button.
CHALLENGE_TTL = 300.0
#: More than anybody has devices, and a bound on one person's rows.
MAX_PER_PERSON = 20
#: No real answer comes near this; anything longer is refused undecoded.
_MAX_FIELD = 8192

_USER_PRESENT, _USER_VERIFIED, _ATTESTED = 0x01, 0x04, 0x40


class Refused(ValueError):
    """The answer does not prove what it has to. Not worded for people."""


@dataclass(frozen=True)
class Passkey:
    id: int
    user_id: int
    credential: str
    public_key: bytes
    algorithm: int
    sign_count: int
    rp_id: str
    handle: str
    name: str
    created_at: float
    used_at: float | None

    def public(self) -> dict[str, Any]:
        """What the person's own profile page shows."""
        return {"id": self.id, "name": self.name, "address": self.rp_id,
                "created_at": self.created_at, "used_at": self.used_at}


# ---------------------------------------------------------------------------
# Small things
# ---------------------------------------------------------------------------

def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64(text: Any) -> bytes:
    if not isinstance(text, str) or not text or len(text) > _MAX_FIELD:
        raise Refused("missing or oversized field")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise Refused("not base64url") from exc


def usable_name(name: str) -> bool:
    """Whether browsers allow a passkey at this host name: any name, no IP."""
    from . import hosts                                          # noqa: PLC0415
    return bool(name) and not hosts._is_ip(name)                 # noqa: SLF001


# ---------------------------------------------------------------------------
# Challenges
# ---------------------------------------------------------------------------
#
# Asking for a challenge needs no sign-in, so nothing is kept per challenge:
# a table of them could be filled by anyone who can reach the page. Each one
# carries its own expiry and a seal only this process can make, over what it
# was asked for. Only the ones that went on to sign somebody in are
# remembered, until they expire, so that an answer cannot be used twice.

_SECRET = secrets.token_bytes(32)
_spent: dict[str, float] = {}
_spent_lock = threading.Lock()


def _seal(nonce: bytes, expires: bytes, purpose: str) -> bytes:
    return hmac.new(_SECRET, nonce + expires + purpose.encode("utf-8"), hashlib.sha256).digest()


def challenge(purpose: str, now: float | None = None) -> str:
    """A fresh challenge, good only for *purpose* (what is being asked, on
    which app, and for whose session)."""
    now = time.time() if now is None else now
    nonce = secrets.token_bytes(16)
    expires = int(now + CHALLENGE_TTL).to_bytes(8, "big")
    return b64(nonce + expires + _seal(nonce, expires, purpose))


def _check_challenge(given: Any, purpose: str, now: float) -> None:
    raw = unb64(given)
    if len(raw) != 56:
        raise Refused("not our challenge")
    nonce, expires, seal = raw[:16], raw[16:24], raw[24:]
    if not hmac.compare_digest(seal, _seal(nonce, expires, purpose)):
        raise Refused("not our challenge")
    if int.from_bytes(expires, "big") < now:
        raise Refused("the challenge has expired")


def _spend(given: str, now: float) -> None:
    """Use the challenge up; refused if it already was."""
    key = b64(unb64(given))
    with _spent_lock:
        for old in [k for k, until in _spent.items() if until < now]:
            del _spent[old]
        if key in _spent:
            raise Refused("the challenge was used already")
        _spent[key] = now + CHALLENGE_TTL + 1


# ---------------------------------------------------------------------------
# Reading what the browser sent
# ---------------------------------------------------------------------------

def _origin_allowed(origin: Any, rp_id: str, netlocs: Iterable[str]) -> bool:
    """The page that asked was one of ours: HTTPS (or this computer), at the
    very host and port this request came to."""
    if not isinstance(origin, str):
        return False
    parts = urlsplit(origin)
    try:
        name, port = parts.hostname or "", parts.port
    except ValueError:
        return False
    if name.rstrip(".") != rp_id:
        return False
    if parts.scheme != "https" and not (
            parts.scheme == "http" and (name == "localhost" or name.endswith(".localhost"))):
        return False
    default = 443 if parts.scheme == "https" else 80
    for netloc in netlocs:
        try:
            ours = urlsplit(f"//{netloc}")
            if (ours.hostname or "").rstrip(".") == rp_id and (ours.port or default) == (port or default):
                return True
        except ValueError:
            continue
    return False


def _client_data(raw: bytes, kind: str, purpose: str, rp_id: str,
                 netlocs: Iterable[str], now: float) -> str:
    """Check the browser's own account of what was asked; the challenge."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise Refused("client data is not JSON") from exc
    if not isinstance(data, dict) or data.get("type") != kind:
        raise Refused("an answer to another question")
    if data.get("crossOrigin"):
        raise Refused("asked from inside another site's page")
    if not _origin_allowed(data.get("origin"), rp_id, netlocs):
        raise Refused("asked from another address")
    _check_challenge(data.get("challenge"), purpose, now)
    return data["challenge"]


def _authenticator_data(raw: bytes, rp_id: str) -> tuple[int, int]:
    """``(flags, sign_count)``, once the device vouches for this name and for
    having recognised its owner (not merely for being touched)."""
    if len(raw) < 37:
        raise Refused("authenticator data is too short")
    if not hmac.compare_digest(raw[:32], hashlib.sha256(rp_id.encode("utf-8")).digest()):
        raise Refused("made for another address")
    flags = raw[32]
    if not flags & _USER_PRESENT or not flags & _USER_VERIFIED:
        raise Refused("the device did not check who was there")
    return flags, int.from_bytes(raw[33:37], "big")


def _load_key(der: bytes, algorithm: int):
    from cryptography.exceptions import UnsupportedAlgorithm      # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa  # noqa: PLC0415
    from cryptography.hazmat.primitives.serialization import load_der_public_key  # noqa: PLC0415
    try:
        key = load_der_public_key(der)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise Refused("unreadable public key") from exc
    fits = {
        ES256: isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1),
        ED25519: isinstance(key, ed25519.Ed25519PublicKey),
        RS256: isinstance(key, rsa.RSAPublicKey) and 2048 <= key.key_size <= 4096,
    }
    if not fits.get(algorithm):
        raise Refused("a kind of key Ninaivu does not take")
    return key


def _verify_signature(key, algorithm: int, signature: bytes, signed: bytes) -> None:
    from cryptography.exceptions import InvalidSignature          # noqa: PLC0415
    from cryptography.hazmat.primitives import hashes             # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec, padding  # noqa: PLC0415
    try:
        if algorithm == ES256:
            key.verify(signature, signed, ec.ECDSA(hashes.SHA256()))
        elif algorithm == RS256:
            key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            key.verify(signature, signed)
    except InvalidSignature as exc:
        raise Refused("the signature is wrong") from exc


# ---------------------------------------------------------------------------
# What is kept
# ---------------------------------------------------------------------------

_COLUMNS = ("id, user_id, credential, public_key, algorithm, sign_count, rp_id, handle, "
            "name, created_at, used_at")


def _row(row: sqlite3.Row) -> Passkey:
    return Passkey(**{c.strip(): row[c.strip()] for c in _COLUMNS.split(",")})


def listed(conn: sqlite3.Connection, user_id: int) -> list[Passkey]:
    return [_row(r) for r in conn.execute(
        f"SELECT {_COLUMNS} FROM passkeys WHERE user_id=? ORDER BY id", (int(user_id),))]  # noqa: S608


def people_at(conn: sqlite3.Connection, rp_id: str) -> set[int]:
    """Whose passkeys work at this address."""
    return {int(r[0]) for r in conn.execute(
        "SELECT DISTINCT p.user_id FROM passkeys p JOIN users u ON u.id=p.user_id "
        "WHERE p.rp_id=? AND u.active=1", (rp_id,))}


def remove(conn: sqlite3.Connection, user_id: int, passkey_id: int) -> bool:
    gone = conn.execute("DELETE FROM passkeys WHERE id=? AND user_id=?",
                        (int(passkey_id), int(user_id))).rowcount
    conn.commit()
    return bool(gone)


# ---------------------------------------------------------------------------
# Adding one
# ---------------------------------------------------------------------------

def _handle(conn: sqlite3.Connection, user_id: int) -> str:
    """The random name the device files this person's passkeys under. The same
    for all of theirs, so making one again on a device replaces the old one."""
    row = conn.execute("SELECT handle FROM passkeys WHERE user_id=? LIMIT 1",
                       (int(user_id),)).fetchone()
    return row["handle"] if row else b64(secrets.token_bytes(24))


def creation_options(conn: sqlite3.Connection, user: Any, rp_id: str, app_name: str,
                     purpose: str) -> dict[str, Any]:
    """What the page hands ``navigator.credentials.create``. The handle is
    sealed into the challenge, so the one that comes back is the one given."""
    handle = _handle(conn, user.id)
    return {
        "challenge": challenge(f"{purpose}|{handle}"),
        "rp": {"id": rp_id, "name": app_name},
        "user": {"id": handle, "name": user.username, "displayName": user.display_name},
        "pubKeyCredParams": [{"type": "public-key", "alg": a} for a in ALGORITHMS],
        "excludeCredentials": [{"type": "public-key", "id": p.credential}
                               for p in listed(conn, user.id) if p.rp_id == rp_id],
        "authenticatorSelection": {"residentKey": "required", "requireResidentKey": True,
                                   "userVerification": "required"},
        "attestation": "none",
        "timeout": int(CHALLENGE_TTL * 1000),
    }


def register(conn: sqlite3.Connection, user_id: int, answer: dict[str, Any], *,
             rp_id: str, netlocs: Iterable[str], purpose: str, name: str) -> Passkey:
    """Keep the passkey the device just made. :class:`Refused` if it is not
    an answer to :func:`creation_options`."""
    now = time.time()
    handle = b64(unb64(answer.get("handle")))
    given = _client_data(unb64(answer.get("clientDataJSON")), "webauthn.create",
                         f"{purpose}|{handle}", rp_id, netlocs, now)
    data = unb64(answer.get("authenticatorData"))
    flags, count = _authenticator_data(data, rp_id)
    credential = unb64(answer.get("id"))
    # After the 37 fixed bytes: the device model (16), the length of the
    # credential's id (2), and the id itself.
    length = int.from_bytes(data[53:55], "big") if len(data) >= 55 else 0
    if not flags & _ATTESTED or not 16 <= length <= 1023 or data[55:55 + length] != credential:
        raise Refused("the device vouches for another passkey")
    algorithm = answer.get("algorithm")
    if isinstance(algorithm, bool) or algorithm not in ALGORITHMS:
        raise Refused("a kind of key Ninaivu does not take")
    public_key = unb64(answer.get("publicKey"))
    _load_key(public_key, algorithm)
    _spend(given, now)
    try:
        cur = conn.execute(
            "INSERT INTO passkeys(user_id, credential, public_key, algorithm, sign_count, "
            "rp_id, handle, name, created_at) "
            "SELECT ?,?,?,?,?,?,?,?,? WHERE (SELECT COUNT(*) FROM passkeys WHERE user_id=?) < ?",
            (int(user_id), b64(credential), public_key, int(algorithm), count, rp_id, handle,
             name[:60], now, int(user_id), MAX_PER_PERSON))
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise Refused("that passkey is here already") from exc
    conn.commit()
    if not cur.rowcount:
        raise Refused("too many passkeys")
    return _row(conn.execute(f"SELECT {_COLUMNS} FROM passkeys WHERE id=?",  # noqa: S608
                             (cur.lastrowid,)).fetchone())


# ---------------------------------------------------------------------------
# Signing in with one
# ---------------------------------------------------------------------------

def request_options(rp_id: str, purpose: str, only: Iterable[Passkey] = ()) -> dict[str, Any]:
    """What the page hands ``navigator.credentials.get``. With no *only*, the
    device offers whichever passkeys it holds for this address, so asking
    tells a stranger nothing about who has one."""
    return {
        "challenge": challenge(purpose),
        "rpId": rp_id,
        "allowCredentials": [{"type": "public-key", "id": p.credential}
                             for p in only if p.rp_id == rp_id],
        "userVerification": "required",
        "timeout": int(CHALLENGE_TTL * 1000),
    }


def verify(conn: sqlite3.Connection, answer: dict[str, Any], *, rp_id: str,
           netlocs: Iterable[str], purpose: str, user_id: int | None = None) -> Passkey:
    """Whose passkey answered, or :class:`Refused`. *user_id* limits it to
    that person's. The caller still decides whether they may come in."""
    now = time.time()
    credential = b64(unb64(answer.get("id")))
    row = conn.execute(f"SELECT {_COLUMNS} FROM passkeys WHERE credential=?",  # noqa: S608
                       (credential,)).fetchone()
    if row is None:
        raise Refused("unknown passkey")
    found = _row(row)
    if found.rp_id != rp_id or (user_id is not None and found.user_id != int(user_id)):
        raise Refused("a passkey for somebody or somewhere else")
    if answer.get("userHandle") and b64(unb64(answer["userHandle"])) != found.handle:
        raise Refused("a passkey for somebody else")
    client = unb64(answer.get("clientDataJSON"))
    given = _client_data(client, "webauthn.get", purpose, rp_id, netlocs, now)
    data = unb64(answer.get("authenticatorData"))
    _flags, count = _authenticator_data(data, rp_id)
    _verify_signature(_load_key(found.public_key, found.algorithm), found.algorithm,
                      unb64(answer.get("signature")), data + hashlib.sha256(client).digest())
    # Devices that count their signatures (Apple's do not) only count up. One
    # that went back is a copy of the key somewhere else.
    if (count or found.sign_count) and count <= found.sign_count:
        raise Refused("the passkey's counter went backwards")
    _spend(given, now)
    conn.execute("UPDATE passkeys SET sign_count=?, used_at=? WHERE id=?", (count, now, found.id))
    conn.commit()
    return found


def device_name(agent: str) -> str:
    """"iPhone", "Mac" …: what the list calls the device it was made on."""
    agent = agent or ""
    for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                       ("Macintosh", "Mac"), ("Windows", "Windows PC"), ("CrOS", "Chromebook"),
                       ("Linux", "Linux PC")):
        if mark in agent:
            return name
    return "Device"
