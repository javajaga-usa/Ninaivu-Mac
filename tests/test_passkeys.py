"""Signing in with Touch ID or Face ID (ninaivu/server/passkeys.py).

A small software authenticator below answers as a phone would, so each test
can bend exactly one thing about the answer. What is protected: only the
device's own key, asked by this page, for this person, once, signs in; and
the password and PIN go on working whatever happens to the passkeys.
"""
from __future__ import annotations

import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from conftest import ADMIN, FAMILY, GUEST, login
from ninaivu.server import auth, passkeys

HOST = "ninaivu.local:444"
NAME = "ninaivu.local"
ORIGIN = f"https://{HOST}"
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 27_3 like Mac OS X) Safari"


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Device:
    """A phone with one passkey."""

    def __init__(self, algorithm: int = passkeys.ES256, credential: bytes = b"c" * 20):
        self.algorithm, self.credential, self.count, self.handle = algorithm, credential, 0, ""
        self.key = {
            passkeys.ES256: lambda: ec.generate_private_key(ec.SECP256R1()),
            passkeys.ED25519: ed25519.Ed25519PrivateKey.generate,
            passkeys.RS256: lambda: rsa.generate_private_key(65537, 2048),
        }[algorithm]()

    def _data(self, flags: int, rp_id: str, extra: bytes = b"") -> bytes:
        return (hashlib.sha256(rp_id.encode()).digest() + bytes([flags])
                + self.count.to_bytes(4, "big") + extra)

    def make(self, options, *, origin=ORIGIN, rp_id=NAME, flags=0x45, **bend):
        self.handle = options["user"]["id"]
        client = {"type": "webauthn.create", "challenge": options["challenge"], "origin": origin}
        attested = b"\0" * 16 + len(self.credential).to_bytes(2, "big") + self.credential + b"cose"
        return {"id": b64(self.credential), "handle": self.handle,
                "clientDataJSON": b64(json.dumps(client).encode()),
                "authenticatorData": b64(self._data(flags, rp_id, attested)),
                "publicKey": b64(self.key.public_key().public_bytes(
                    Encoding.DER, PublicFormat.SubjectPublicKeyInfo)),
                "algorithm": self.algorithm, **bend}

    def sign(self, options, *, origin=ORIGIN, rp_id=NAME, flags=0x05, kind="webauthn.get",
             client_extra=None, **bend):
        client = json.dumps({"type": kind, "challenge": options["challenge"],
                             "origin": origin, **(client_extra or {})}).encode()
        data = self._data(flags, rp_id)
        signed = data + hashlib.sha256(client).digest()
        if self.algorithm == passkeys.ES256:
            signature = self.key.sign(signed, ec.ECDSA(hashes.SHA256()))
        elif self.algorithm == passkeys.RS256:
            signature = self.key.sign(signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            signature = self.key.sign(signed)
        return {"id": b64(self.credential), "userHandle": self.handle,
                "clientDataJSON": b64(client), "authenticatorData": b64(data),
                "signature": b64(signature), **bend}


def browser(app, host=HOST, agent=PHONE):
    """A client that arrives as Safari does: HTTPS, at Ninaivu's name."""
    client = app.test_client()
    client.environ_base["HTTP_USER_AGENT"] = agent
    plain = client.open
    client.open = lambda *a, **k: plain(*a, **{"base_url": f"https://{host}", **k})
    return client


def add(client, device, secret=FAMILY[1]):
    options = client.post("/api/me/passkeys/options", json={"secret": secret})
    assert options.status_code == 200, options.get_json()
    return client.post("/api/me/passkeys", json=device.make(options.get_json()))


def ask(client, **body):
    return client.post("/api/auth/passkey/options", json=body).get_json()


def enter(client, device, **bend):
    return client.post("/api/auth/passkey/login", json=device.sign(ask(client), **bend))


@pytest.fixture()
def phone(app, people):
    """A family member's phone with a passkey, signed in."""
    client, device = login(browser(app), *FAMILY), Device()
    made = add(client, device)
    assert made.status_code == 200, made.get_json()
    return client, device


@pytest.fixture()
def apps(scanned, people):
    from ninaivu import build_services, create_admin_app, create_home_app

    cfg, _, _ = scanned
    services = build_services(cfg)
    services.scanner.stop()
    yield {"home": create_home_app(services), "admin": create_admin_app(services)}
    services.stop(timeout=5.0)


# -- signing in ---------------------------------------------------------------

@pytest.mark.parametrize("algorithm", passkeys.ALGORITHMS)
def test_a_device_added_once_signs_in(app, people, algorithm):
    device = Device(algorithm)
    made = add(login(browser(app), *FAMILY), device)
    assert made.status_code == 200, made.get_json()
    assert [p["name"] for p in made.get_json()["passkeys"]] == ["iPhone"]

    fresh = browser(app)
    answer = enter(fresh, device)
    assert answer.status_code == 200, answer.get_json()
    assert answer.get_json()["user"]["username"] == FAMILY[0]
    assert fresh.get("/api/me").get_json()["username"] == FAMILY[0]
    assert "Secure" in answer.headers["Set-Cookie"]


def test_the_password_still_works_beside_it(app, phone):
    assert login(browser(app), *FAMILY).get("/api/me").get_json()["username"] == FAMILY[0]


def test_a_spent_password_allowance_does_not_keep_the_phone_out(app, phone):
    stranger = browser(app)
    for _ in range(9):
        stranger.post("/api/auth/login", json={"username": FAMILY[0], "password": "wrong"})
    assert stranger.post("/api/auth/login", json={
        "username": FAMILY[0], "password": FAMILY[1]}).status_code == 429
    assert enter(browser(app), phone[1]).status_code == 200


def test_the_button_is_offered_only_where_it_can_work(app, phone):
    assert browser(app).get("/api/auth/state").get_json()["passkeys"] is True
    elsewhere = browser(app, host="mac.tail1234.ts.net")
    assert elsewhere.get("/api/auth/state").get_json()["passkeys"] is False


# -- answers that prove nothing -----------------------------------------------

@pytest.mark.parametrize("bend", [
    {"origin": "https://evil.example"},
    {"origin": "https://ninaivu.local:8443"},          # another app on this computer
    {"origin": "http://ninaivu.local:444"},
    {"origin": "https://ninaivu.local.evil.example:444"},
    {"origin": "null"},
    {"rp_id": "evil.example"},
    {"flags": 0x01},                                   # touched, nobody recognised
    {"flags": 0x04},
    {"kind": "webauthn.create"},
    {"client_extra": {"crossOrigin": True}},
    {"signature": b64(b"nonsense")},
    {"signature": ""},
    {"userHandle": b64(b"somebody else entirely")},
    {"id": b64(b"an unknown credential")},
    {"id": "***"},
    {"id": 7},
    {"clientDataJSON": b64(b"[]")},
    {"clientDataJSON": b64(b"\xff\xfe")},
    {"authenticatorData": b64(b"short")},
])
def test_a_bent_answer_is_refused(app, phone, bend):
    client = browser(app)
    answer = enter(client, phone[1], **bend)
    assert answer.status_code == 403, answer.get_json()
    assert client.get("/api/auth/state").get_json()["signed_in"] is False


def test_another_devices_key_is_refused(app, phone):
    impostor = Device(credential=phone[1].credential)
    impostor.handle = phone[1].handle
    assert enter(browser(app), impostor).status_code == 403


def test_an_answer_works_once(app, phone):
    client = browser(app)
    body = phone[1].sign(ask(client))
    assert client.post("/api/auth/passkey/login", json=body).status_code == 200
    assert browser(app).post("/api/auth/passkey/login", json=body).status_code == 403


def test_a_challenge_runs_out_and_cannot_be_made_up(app, phone, monkeypatch):
    client = browser(app)
    old = {"challenge": passkeys.challenge("login|home", now=1_000_000.0)}
    assert client.post("/api/auth/passkey/login", json=phone[1].sign(old)).status_code == 403
    made_up = {"challenge": b64(b"x" * 56)}
    assert client.post("/api/auth/passkey/login", json=phone[1].sign(made_up)).status_code == 403


def test_a_copied_key_is_noticed_by_its_counter(app, phone):
    device = phone[1]
    device.count = 5
    assert enter(browser(app), device).status_code == 200
    device.count = 5
    assert enter(browser(app), device).status_code == 403
    device.count = 6
    assert enter(browser(app), device).status_code == 200


def test_refusals_are_limited(app, phone):
    client = browser(app)
    codes = {enter(client, phone[1], signature=b64(b"no")).status_code for _ in range(25)}
    assert codes == {403, 429}


def test_somebody_switched_off_stays_out(app, phone, people):
    conn = people["conn"]
    user = auth.get_user_by_name(conn, FAMILY[0])
    auth.set_active(conn, user.id, False)
    assert enter(browser(app), phone[1]).status_code == 403


# -- adding one ---------------------------------------------------------------

def test_adding_asks_for_the_password_again(app, people):
    client = login(browser(app), *FAMILY)
    for secret in ("", "wrong"):
        assert client.post("/api/me/passkeys/options", json={"secret": secret}).status_code == 403
    # And a question nobody was given is no way round it.
    forged = {"challenge": passkeys.challenge("login|home"), "user": {"id": b64(b"h" * 24)}}
    assert client.post("/api/me/passkeys", json=Device().make(forged)).status_code == 400
    assert client.get("/api/me/passkeys").get_json()["passkeys"] == []


def test_nobody_signed_in_adds_nothing(app, people):
    client = browser(app)
    assert client.get("/api/me/passkeys").status_code == 401
    assert client.post("/api/me/passkeys/options", json={"secret": "x"}).status_code == 401
    assert client.post("/api/me/passkeys", json={}).status_code == 401


def test_one_session_cannot_finish_what_another_started(app, people):
    mum, dad = login(browser(app), *FAMILY), login(browser(app), *ADMIN)
    options = mum.post("/api/me/passkeys/options", json={"secret": FAMILY[1]}).get_json()
    assert dad.post("/api/me/passkeys", json=Device().make(options)).status_code == 400


def test_a_bare_address_cannot_have_one(app, people):
    client = login(browser(app, host="10.0.0.63:444"), *FAMILY)
    assert client.get("/api/me/passkeys").get_json()["name_ok"] is False
    assert client.post("/api/me/passkeys/options",
                       json={"secret": FAMILY[1]}).status_code == 400


def test_a_tap_to_enter_profile_cannot_have_one(app, people):
    """Anybody at home opens it, so anybody could have given their own phone
    a key that also opens it from outside."""
    conn = people["conn"]
    user = auth.get_user_by_name(conn, GUEST[0])
    client = login(browser(app), *GUEST)
    conn.execute("UPDATE users SET password=NULL, pin=NULL WHERE id=?", (user.id,))
    conn.commit()
    assert client.post("/api/me/passkeys/options", json={"secret": ""}).status_code == 409


def test_the_same_passkey_is_not_added_twice_and_the_list_is_bounded(app, phone, people):
    client, device = phone
    assert add(client, device).status_code == 400
    for n in range(passkeys.MAX_PER_PERSON - 1):
        assert add(client, Device(passkeys.ED25519, bytes([n]) * 20)).status_code == 200
    assert client.post("/api/me/passkeys/options",
                       json={"secret": FAMILY[1]}).status_code == 409


# -- the screen lock ----------------------------------------------------------

def test_it_opens_the_owners_locked_screen(app, phone):
    client, device = phone
    client.post("/api/auth/lock", json={})
    assert client.get("/api/auth/session").get_json()["passkey"] is True
    # Locked: no adding or removing devices from under the lock.
    assert client.get("/api/me/passkeys").status_code == 423
    options = ask(client, unlock=True)
    assert [c["id"] for c in options["allowCredentials"]] == [b64(device.credential)]
    assert client.post("/api/auth/passkey/unlock", json=device.sign(options)).status_code == 200
    assert client.get("/api/auth/session").get_json()["locked"] is False


def test_somebody_elses_does_not(app, phone):
    dad = login(browser(app), *ADMIN)
    dad.post("/api/auth/lock", json={})
    answer = dad.post("/api/auth/passkey/unlock", json=phone[1].sign(ask(dad, unlock=True)))
    assert answer.status_code == 403
    assert dad.get("/api/auth/session").get_json()["locked"] is True


# -- the console --------------------------------------------------------------

def test_the_console_takes_an_administrators_and_nobody_elses(apps, people):
    """One made in the family app opens the console too: a passkey goes by
    the name, not the port."""
    dads, mums = Device(credential=b"d" * 20), Device(credential=b"m" * 20)
    assert add(login(browser(apps["home"]), *ADMIN), dads, ADMIN[1]).status_code == 200
    assert add(login(browser(apps["home"]), *FAMILY), mums).status_code == 200

    origin = f"https://{NAME}:3000"
    console = browser(apps["admin"], host=f"{NAME}:3000")
    assert enter(console, mums, origin=origin).status_code == 403
    assert enter(console, dads, origin=origin).status_code == 200
    assert console.get("/api/people").status_code == 200


# -- taking them away ---------------------------------------------------------

def test_the_owner_removes_one_and_nobody_else_can(app, phone):
    client, device = phone
    number = client.get("/api/me/passkeys").get_json()["passkeys"][0]["id"]
    assert login(browser(app), *ADMIN).delete(f"/api/me/passkeys/{number}").status_code == 404
    assert client.delete(f"/api/me/passkeys/{number}").get_json()["passkeys"] == []
    assert enter(browser(app), device).status_code == 403


def test_sign_out_everywhere_takes_them_all(app, phone, people):
    conn = people["conn"]
    auth.end_all_sessions(conn, auth.get_user_by_name(conn, FAMILY[0]).id)
    assert enter(browser(app), phone[1]).status_code == 403


def test_a_deleted_persons_passkey_is_not_inherited(app, phone, people):
    conn = people["conn"]
    gone = auth.get_user_by_name(conn, FAMILY[0]).id
    conn.execute("PRAGMA foreign_keys=OFF")
    auth.delete_user(conn, gone)
    assert conn.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 0
    assert enter(browser(app), phone[1]).status_code == 403
