"""Finanzen mit Fingerabdruck entsperren (WebAuthn) – mit nachgebautem Authenticator."""

import hashlib
import json
import os
import time

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from webauthn import base64url_to_bytes as unb64
from webauthn.helpers import bytes_to_base64url as b64

from app import auth, passkey
from app.db import Passkey, SessionLocal, User
from app.main import app

PW = "sehr-geheim-1"
ORIGIN = "http://testserver"


class Device:
    def __init__(self):
        self.key, self.cid, self.count = ec.generate_private_key(ec.SECP256R1()), os.urandom(16), 0

    def _auth(self, flags, extra=b""):
        self.count += 1
        return hashlib.sha256(b"testserver").digest() + bytes([flags]) + self.count.to_bytes(4, "big") + extra

    def _client(self, kind, challenge, origin):
        return json.dumps({"type": f"webauthn.{kind}", "challenge": challenge, "origin": origin}).encode()

    def _wrap(self, **response):
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key",
                "response": {k: v if isinstance(v, list) else b64(v) for k, v in response.items()}}

    def create(self, o, origin=ORIGIN):
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        data = self._auth(0x45, bytes(16) + len(self.cid).to_bytes(2, "big") + self.cid + cose)
        return self._wrap(clientDataJSON=self._client("create", o["challenge"], origin), transports=["internal"],
                          attestationObject=cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data}))

    def get(self, o, flags=0x05, origin=ORIGIN):
        client, data = self._client("get", o["challenge"], origin), self._auth(flags)
        sig = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._wrap(clientDataJSON=client, authenticatorData=data, signature=sig)


def options(c, kind):
    return c.post(f"/account/passkey/options?kind={kind}")


def register(c, dev):
    return c.post("/account/passkey/register", json=dev.create(options(c, "create").json()))


def scan(c, dev):
    return c.post("/account/passkey/verify", json=dev.get(options(c, "get").json())).status_code


def goto(c, path):
    r = c.get(path, follow_redirects=False)
    return r.headers.get("location", "") if r.status_code in (302, 303) else r.status_code


@pytest.fixture
def chef():
    auth.login_throttle.hits.clear()
    auth.totp_throttle.hits.clear()
    with TestClient(app) as c:
        c.post("/setup", data={"username": "chef", "password": PW, "password2": PW})
        c.get("/logout")
        c.post("/login", data={"username": "chef", "password": PW, "remember": "1"})
        yield c


def lock_now(c):
    c.cookies.delete(passkey.UNLOCK)


def test_lock_and_unlock(chef):
    c, dev = chef, Device()
    assert goto(c, "/admin/finanzen") == 200  # ohne Einrichtung ändert sich nichts
    assert "data-passkey-hint" in c.get("/admin/finanzen").text
    assert register(c, dev).status_code == 200
    assert goto(c, "/admin/finanzen").startswith("/account/entsperren")  # gleich nach dem Einrichten gesperrt
    assert scan(c, dev) == 200
    page = c.get("/admin/finanzen").text
    assert "data-fin-lock" in page and "fin-wait" in page and "data-passkey-hint" not in page
    assert "data-fin-lock" in c.get("/admin").text and "data-fin-lock" not in c.get("/admin/abrechnungen").text
    # App neu geöffnet: Oberfläche sperrt sofort wieder
    assert goto(c, "/account/entsperren?sperren=1&next=/admin/finanzen") == "/account/entsperren?next=/admin/finanzen"
    assert scan(c, dev) == 200 and goto(c, "/account/entsperren?sperren=1&next=/admin") == "/admin"
    for path in ("/admin/finanzen", "/admin/finanzen/umsaetze", "/admin/reserves", "/admin/bank", "/admin/pruefung", "/admin/users", "/admin/api-keys"):
        assert goto(c, path).startswith("/account/entsperren?next=" + path), path
    assert goto(c, "/admin/abrechnungen") == 200  # Immobilie bleibt ohne Scan offen
    start = c.get("/admin").text
    assert "Gesperrt, mit Fingerabdruck" in start and "Guthaben" not in start
    assert c.get("/account/entsperren?status=1").json() == {"locked": True}
    assert "Mit Fingerabdruck entsperren" in c.get("/account/entsperren").text
    assert c.post("/account/passkey/verify", json=dev.get(options(c, "get").json())).status_code == 200
    assert goto(c, "/admin/finanzen") == 200 and "Guthaben" in c.get("/admin").text
    assert c.get("/account/entsperren?status=1").json() == {"locked": False}


def test_post_while_locked_is_not_executed(chef):
    c = chef
    register(c, Device())
    lock_now(c)
    r = c.post("/admin/bank/refresh", headers={"referer": ORIGIN + "/admin/finanzen/monat?m=1"}, follow_redirects=False)
    assert r.status_code == 303 and "next=/admin/finanzen/monat%3Fm%3D1" in r.headers["location"] and "Noch%20nicht" in r.headers["location"]
    r = c.post("/admin/bank/refresh", headers={"referer": "http://fremd.example/admin/finanzen/x"}, follow_redirects=False)
    assert "next=/admin/finanzen&" in r.headers["location"]
    assert goto(c, "/admin/finanzen/umsaetze.csv").endswith("next=/admin/finanzen")


def test_rejects_wrong_answers(chef):
    c, dev = chef, Device()
    register(c, dev)
    lock_now(c)

    def verify(body):
        return c.post("/account/passkey/verify", json=body).status_code

    assert verify(dev.get(options(c, "get").json(), flags=0x01)) == 400  # nur berührt, kein Fingerabdruck
    assert verify(dev.get(options(c, "get").json(), origin="http://fremd.example")) == 400
    other = Device()
    other.cid = dev.cid
    assert verify(other.get(options(c, "get").json())) == 400  # falscher Schlüssel
    assert verify(Device().get(options(c, "get").json())) == 404
    assert verify(dev.get({"challenge": b64(os.urandom(32))})) == 400  # fremde Challenge
    assert verify({}) == 400 and verify([]) == 400
    assert goto(c, "/admin/finanzen").startswith("/account/entsperren")
    assert verify(dev.get(options(c, "get").json(), origin="https://testserver")) == 200  # Proxy ohne X-Forwarded-Proto
    lock_now(c)
    good = dev.get(options(c, "get").json())
    assert verify(good) == 200
    lock_now(c)
    assert verify(good) == 400  # keine Wiederverwendung


def test_lock_cannot_be_bypassed(chef):
    c, dev = chef, Device()
    register(c, dev)
    lock_now(c)
    with SessionLocal() as s:
        uid, pid = s.query(User.id).scalar(), s.query(Passkey.id).scalar()
    assert options(c, "create").status_code == 403  # kein zweiter Fingerabdruck ohne Entsperren
    assert "entsperren" in c.post(f"/account/passkey/{pid}/delete", follow_redirects=False).headers["location"]
    c.cookies.delete(passkey.device_cookie(uid))
    assert goto(c, "/admin/finanzen").startswith("/account/entsperren")  # Sperre steckt in der Sitzung
    with SessionLocal() as s:  # abgelaufene Freigabe
        c.cookies.set(passkey.UNLOCK, passkey._signed(s, f"fin.{uid}.{pid}.{int(time.time()) - 1}"))
    assert goto(c, "/admin/finanzen").startswith("/account/entsperren")
    # Passwortwechsel behält die Sperre
    c.post("/account", data={"name": "", "email": "", "current": PW, "password": PW + "x", "password2": PW + "x"})
    assert goto(c, "/admin/finanzen").startswith("/account/entsperren")


def test_new_login_on_same_device_stays_locked(chef):
    c = chef
    register(c, Device())
    c.get("/logout")
    c.post("/login", data={"username": "chef", "password": PW, "remember": "1"})
    assert goto(c, "/admin/finanzen") == 200  # gerade mit Passwort angemeldet
    lock_now(c)
    assert goto(c, "/admin/finanzen").startswith("/account/entsperren")
    with TestClient(app) as pc:  # anderes Gerät ohne Fingerabdruck: keine Sperre
        pc.post("/login", data={"username": "chef", "password": PW, "remember": "1"})
        assert goto(pc, "/admin/finanzen") == 200


def test_renewal_keeps_lock(chef):
    c = chef
    register(c, Device())
    lock_now(c)
    with SessionLocal() as s:
        u, pid = s.query(User).one(), s.query(Passkey.id).scalar()
        c.cookies.delete(auth.COOKIE)
        c.cookies.set(auth.COOKIE, auth.make_cookie(s, u, 100, pid), domain="testserver.local", path="/")
    r = c.get("/admin/abrechnungen")
    new = r.cookies.get(auth.COOKIE)
    assert new and auth.cookie_lock(new) == pid and auth.cookie_expiry(new) > time.time() + 390 * 86400


def test_password_as_way_out_and_removal(chef):
    c = chef
    register(c, Device())
    lock_now(c)
    r = c.post("/account/entsperren", data={"code": "falsch", "next": "/admin/reserves"}, follow_redirects=False)
    assert "Passwort%20falsch" in r.headers["location"]
    r = c.post("/account/entsperren", data={"code": PW, "next": "//fremd.example"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/finanzen" and goto(c, "/admin/finanzen") == 200
    with SessionLocal() as s:
        pid = s.query(Passkey.id).scalar()
    assert "(dieses Gerät)" in c.get("/account").text
    c.post(f"/account/passkey/{pid}/delete")
    lock_now(c)
    assert goto(c, "/admin/finanzen") == 200


def test_tenant_has_no_access(chef):
    with SessionLocal() as s:
        s.add(User(username="mieter", role="tenant", password_hash=auth.hash_password(PW)))
        s.commit()
    with TestClient(app) as t:
        t.post("/login", data={"username": "mieter", "password": PW})
        assert options(t, "create").status_code == 401
        assert "Finanzen mit Fingerabdruck" not in t.get("/account").text


def test_banking_role_can_use_it(chef):
    from app import scope

    for method, path in (("GET", "/account/entsperren"), ("POST", "/account/entsperren"), ("POST", "/account/passkey/options"),
                         ("POST", "/account/passkey/register"), ("POST", "/account/passkey/verify"), ("POST", "/account/passkey/3/delete")):
        assert scope.banking_allowed(method, path), path
