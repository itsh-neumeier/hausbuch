"""Rolle „Online-Banking“: Finanzen nutzen, aber keine Immobilie und keine Einstellungen."""

import re

from fastapi.testclient import TestClient

from app import banking, scope, totp
from app.db import BankAccess, SessionLocal, User
from app.main import app
from tests import test_banking as tb
from tests.test_banking import GIRO, SPAR, FakeTAN

PW = "partner-pass-1"


def setup_module():
    banking.CLIENT_FACTORY = tb.FakeClient


def teardown_module():
    banking.CLIENT_FACTORY = banking.make_client


def _login(c, twofa=True):
    c.post("/login", data={"username": "partner", "password": PW})
    if twofa:
        secret = re.search(r'class="secret">([A-Z2-7 ]+)<', c.get("/account/2fa").text).group(1).replace(" ", "")
        c.post("/account/2fa/enable", data={"code": totp.code_at(secret, totp.now_counter())})


def _users(c):
    c.post("/setup", data={"username": "chef", "password": "chef-pass-1", "password2": "chef-pass-1"})
    r = c.post("/admin/users/0", data={"username": "partner", "name": "Partner", "role": "banking", "password": PW, "active": "1"})
    assert "Online-Banking" in r.text


def test_every_route_is_blocked_unless_listed():
    """Freigabeliste gegen alle Routen der App: neue Seiten bleiben gesperrt, bis sie bewusst freigegeben werden."""
    with TestClient(app) as adm, TestClient(app, follow_redirects=False) as c:
        _users(adm)
        c.post("/login", data={"username": "partner", "password": PW})
        # ohne 2FA geht nichts, obwohl die Pflicht für Verwalter hier ausgeschaltet ist
        assert c.get("/admin/finanzen").headers["location"].startswith("/account/2fa")
        assert c.post("/admin/bank/transfer", data={}).status_code == 403
        _login(c)
        assert c.get("/admin/finanzen").status_code == 200
        allowed, tested = set(), 0
        routes = [x for r in app.routes for x in (r.original_router.routes if hasattr(r, "original_router") else [r])]
        for r in routes:
            path = re.sub(r"\{[^}]+\}", "1", getattr(r, "path", ""))
            if not path or path.startswith(("/login", "/logout", "/setup", "/password", "/static", "/healthz", "/favicon", "/apple", "/api/n8n",
                                            "/api/whatsapp", "/api/v1", "/manifest", "/sw.js", "/offline", "/app")):
                continue
            for m in (getattr(r, "methods", None) or set()) - {"HEAD", "OPTIONS"}:
                if scope.banking_allowed(m, path):
                    allowed.add(f"{m} {r.path}")
                    continue
                res = c.request(m, path)
                tested += 1
                assert res.status_code == 403 or (m == "GET" and res.headers.get("location", "").startswith("/admin/finanzen")), (m, path)
        assert tested > 90 and len(allowed) > 20
        assert not [a for a in allowed if re.search(r"users|settings|access|categories|einstellungen|import|plan|entry|loan|accounts|pruefung|lernen", a)]
        for p in ("/admin/bank/", "/admin/finanzen/budget/../einstellungen", "/admin/finanzen/konto/X/Y", "/admin/finanzen/einstellungen%0a", "//admin/users"):
            assert "users" not in c.get(p).text and c.get(p).status_code != 200


def test_navigation_and_pages():
    with TestClient(app) as adm, TestClient(app) as c:
        _users(adm)
        _login(c)
        html = c.get("/").text
        assert "<h1>Finanzen</h1>" in html
        for word in ("Immobilie", "System", "Einstellungen", "Prüfung", "Mein Zuhause", "Benutzer"):
            assert word not in html, word
        for p in ("finanzen/umsaetze", "finanzen/kommentare", "finanzen/lastschriften", "finanzen/monat", "finanzen/budget", "finanzen/limits", "finanzen/zahlung", "reserves"):
            r = c.get(f"/admin/{p}")
            assert r.status_code == 200 and 'href="/admin/users"' not in r.text and str(r.url).endswith(p), p
        assert "/admin/reserves/accounts" not in c.get("/admin/reserves").text
        assert "Pflicht" in c.post("/account/2fa/disable", data={"code": "1"}).text
        # Sperren wirkt sofort
        with SessionLocal() as s:
            s.query(User).filter(User.username == "partner").one().active = False
            s.commit()
        assert "Anmelden" in c.get("/admin/finanzen").text


def test_transfer_and_foreign_jobs():
    with TestClient(app) as adm, TestClient(app) as c:
        tb._prepare(adm)
        aid = tb._connect(adm)
        with SessionLocal() as s:
            s.query(User).delete()
            s.commit()
        _users(adm)
        _login(c)
        order = {"from": GIRO, "to": SPAR, "amount": "10", "purpose": "SPAREN"}
        n = len(tb.BANK.sent)
        assert "AUSFÜHREN" in c.post("/admin/bank/transfer", data=order).text and len(tb.BANK.sent) == n
        # Vorgang des Super-Admins: weder sehen noch abbrechen noch verdrängen
        tb.BANK.pay_challenges = [FakeTAN(decoupled=False)]
        adm.post("/admin/bank/transfer", data={**order, "confirm": "AUSFÜHREN"})
        assert "Keine offene Freigabe" in c.get("/admin/finanzen/freigabe").text
        assert "jemand anderes" in c.post(f"/admin/bank/job/{aid}", data={"cancel": "1"}).text
        assert c.get(f"/admin/bank/job/{aid}/poll").status_code == 403
        assert "wartet ein anderer Vorgang" in c.post("/admin/bank/transfer", data={**order, "confirm": "AUSFÜHREN"}).text
        assert adm.post(f"/admin/bank/job/{aid}", data={"cancel": "1"}).status_code == 200
        # eigener Auftrag mit TAN
        tb.BANK.pay_challenges = [FakeTAN(decoupled=False)]
        r = c.post("/admin/bank/transfer", data={**order, "confirm": "AUSFÜHREN"})
        assert "Freigabe" in r.text and 'name="tan"' in r.text
        r = c.post(f"/admin/bank/job/{aid}", data={"tan": "123456"})
        assert str(r.url).split("?")[0].endswith("/admin/finanzen/zahlung") and r.status_code == 200
        assert "Umsätze" in c.post("/admin/bank/refresh", data={"back": "/admin/finanzen"}).text
        # Bankzugang bleibt unberührt
        assert c.post(f"/admin/bank/access/{aid}", data={"delete": "1"}).status_code == 403
        with SessionLocal() as s:
            assert s.get(BankAccess, aid) is not None
