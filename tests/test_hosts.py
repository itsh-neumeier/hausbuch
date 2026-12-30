"""Getrennte Domains für Mieter und Verwaltung."""
import pytest
from fastapi.testclient import TestClient

from app import hosts
from app.config import config
from app.db import Party, SessionLocal
from app.main import app

T, A = "https://zuhause.test", "https://verwaltung.test"


@pytest.fixture
def domains():
    old = config.app_base_url, config.admin_base_url
    object.__setattr__(config, "app_base_url", T)
    object.__setattr__(config, "admin_base_url", A)
    yield
    object.__setattr__(config, "app_base_url", old[0])
    object.__setattr__(config, "admin_base_url", old[1])


def _users(c):
    c.post("/setup", data={"username": "admin", "password": "admin-pass-1", "password2": "admin-pass-1"})
    with SessionLocal() as s:
        p = Party(name="Familie Muster")
        s.add(p)
        s.commit()
        pid = p.id
    c.post("/admin/users/0", data={"username": "mieter", "role": "tenant", "party_id": pid, "password": "mieter-pass-1",
                                    "active": "1"})
    c.get("/logout")
    return pid


def test_admin_area_only_on_admin_domain(domains):
    with TestClient(app, base_url=A, follow_redirects=False) as adm, TestClient(app, base_url=T, follow_redirects=False) as ten:
        pid = _users(adm)
        # Mieter-Domain: Verwaltung wird umgeleitet, Schreibzugriffe und Verwalter-API gesperrt
        r = ten.get("/admin/finanzen?x=1")
        assert r.status_code == 302 and r.headers["location"] == A + "/admin/finanzen?x=1"
        assert ten.get("/setup").headers["location"] == A + "/setup"
        assert ten.post("/admin/users/0", data={"username": "x"}).status_code == 403
        assert ten.get("/billings").headers["location"].startswith("/admin")  # Altadresse → danach zur Verwaltung
        # Verwalter-Anmeldung auf der Mieter-Domain: weiterleiten, keine Sitzung
        r = ten.post("/login", data={"username": "admin", "password": "admin-pass-1"})
        assert r.headers["location"].startswith(A + "/login?next=/admin") and "set-cookie" not in r.headers
        assert "falsch" in ten.post("/login", data={"username": "admin", "password": "nein"}).headers["location"]
        # Mieter: hier ja, auf der Verwaltungs-Domain nicht
        assert ten.post("/login", data={"username": "mieter", "password": "mieter-pass-1"}).headers["location"] == "/"
        assert ten.get("/").status_code == 200
        r = adm.post("/login", data={"username": "mieter", "password": "mieter-pass-1"})
        assert r.headers["location"].startswith(T + "/login") and "set-cookie" not in r.headers
        # Verwaltungs-Domain: Start = Verwaltung, Mieter-Vorschau bleibt erreichbar
        assert adm.get("/").headers["location"] == "/admin"
        assert adm.post("/login", data={"username": "admin", "password": "admin-pass-1"}).headers["location"] == "/admin"
        assert adm.get("/admin").status_code == 200 and adm.get(f"/?party={pid}").status_code == 200
        assert 'href="/?vorschau=1"' in adm.get("/admin").text
        # Mitgenommene Verwalter-Sitzung gilt auf der Mieter-Domain nicht (und umgekehrt)
        for src, dst, path in ((adm, T, f"/?party={pid}"), (ten, A, "/admin")):
            with TestClient(app, base_url=dst, follow_redirects=False, cookies=dict(src.cookies)) as x:
                assert x.get(path).headers["location"].startswith("/login")
        assert ten.get("/manifest.webmanifest?app=admin").json()["start_url"].startswith("/?")
        assert adm.get("/manifest.webmanifest?app=tenant").json()["start_url"].startswith("/admin")
        assert ten.get("/healthz").status_code == adm.get("/healthz").status_code == 200


def test_other_hosts_and_single_domain_unchanged(domains):
    with TestClient(app, base_url="http://192.168.1.5:8000") as c:  # Notzugang über IP
        _users(c)
        c.post("/login", data={"username": "admin", "password": "admin-pass-1"})
        assert c.get("/admin").status_code == 200 and c.get("/", follow_redirects=False).status_code == 200
    object.__setattr__(config, "admin_base_url", "")
    assert not hosts.split() and hosts.admin_base() == T
    object.__setattr__(config, "admin_base_url", T + "/")
    assert not hosts.split()


def test_links_in_mails_use_matching_domain(domains):
    from app import reserves

    assert reserves.config_base() == A and hosts.tenant_base() == T


def test_old_default_name_is_migrated():
    from app import branding
    from app.db import get_settings, save_settings

    with SessionLocal() as s:
        for before, after in (("ImmoVerwaltung", "Hausbuch"), ("ImmoVerwaltung &  Finanzen", "Hausbuch"), ("Mein Büro", "Mein Büro")):
            save_settings(s, {"admin_app_name": before})
            s.commit()
            branding.migrate(s)
            assert get_settings(s)["admin_app_name"] == after
