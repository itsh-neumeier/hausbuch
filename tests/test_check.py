"""Lesezugang zur Prüfung: nur lesen, nur aufgezählte Felder, ohne IBAN und Namen."""

import re
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from app import secretbox
from app.db import (ApiKey, BankAccess, Billing, Building, FinTxn, FixedCost, Party, ReserveEntry, ReservePlan, SessionLocal,
                    save_settings)
from app.main import app
from tests.test_reserves import GIRO, RESERVE


def _key(c, **data):
    return re.search(r"(imv_[A-Za-z0-9_-]{20,})", c.post("/admin/api-keys", data=data).text).group(1)


def test_read_key_reports_reserves_only():
    with TestClient(app) as c:
        with SessionLocal() as s:
            b = s.query(Building).first()
            b.account_iban, b.reserve_iban, b.account_name, b.reserve_owner = GIRO, RESERVE, "Erika Beispielfrau", True
            b.bank_reserve_balance, b.bank_reserve_date = 250.0, date(2026, 12, 29)
            save_settings(s, {"fin_iban": GIRO})
            s.add_all([Party(id=71, name="Erika Beispielfrau", is_owner=True, building_id=b.id), Party(id=72, name="Familie Zwirnlein", building_id=b.id),
                       BankAccess(name="Bank", login="legi-4711", pin=secretbox.encrypt("geheim-9"), accounts=[])])
            p = ReservePlan(building_id=b.id, name="Immobilie · Grundsteuer", label="GRUNDSTEUER", annual_amount=600, start="2026-12",
                            payee_rules="GEMEINDE MUSTERSTADT & zweck:GRUNDSTEUER")
            f = FixedCost(building_id=b.id, name="Grundsteuer (anteilig)", amount_gross=50, split="area", reserve=True)
            s.add_all([p, f])
            s.flush()
            line = {"ref": f"fc:{f.id}", "group": "fix", "label": f.name}
            s.add(Billing(building_id=b.id, status="final", period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
                          result={"parties": [{"id": 71, "name": "Erika Beispielfrau", "is_owner": True, "lines": [{**line, "amount": 30}]},
                                              {"id": 72, "name": "Familie Zwirnlein", "lines": [{**line, "amount": 20}]}]}))
            s.add_all([ReserveEntry(building_id=b.id, ref=f"rp:{p.id}", name=p.name, booking_date=date(2026, 12, 2), amount=200, kind="in",
                                    note=f"RUECKLAGE ZWIRNLEIN {RESERVE}"),
                       FinTxn(account_iban=GIRO, booking_date=date(2026, 12, 15), amount=-147.99, name="Gemeinde Musterstadt",
                              purpose="GRUNDSTEUER 1", digest="chk1"),
                       FinTxn(account_iban=GIRO, booking_date=date(2026, 12, 16), amount=-9, name="Privater Einkauf", purpose="x", digest="chk2")])
            s.commit()
            bid, pid, fid = b.id, p.id, f.id
        read, hook = _key(c, name="Prüfung", kind="read", days="7"), _key(c, name="n8n")
        H = {"X-Api-Key": read}
        r = c.get("/api/v1/check", headers=H)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        g = next(x for x in r.json()["gebaeude"] if any(t["ref"] == f"rp:{pid}" for t in x["toepfe"]))
        assert next(t for t in g["toepfe"] if t["ref"] == f"rp:{pid}")["stand"] == 200
        assert g["einstellungen"]["eigentuemeranteil_zuruecklegen"] and g["ruecklagenkonto"]["stand"] == 250
        assert g["abrechnungen"][0]["anteile"][f"fc:{fid}"] == {"eigentuemer": 30, "mieter": 20}
        assert next(x for x in g["fixkosten"] if x["ref"] == f"fc:{fid}")["ruecklage"]
        assert [(x["betrag"], x["empfaenger"]) for x in g["rechnungen_vom_hauptkonto"]] == [(147.99, "Gemeinde Musterstadt")]
        # nichts Persönliches, keine anderen Umsätze
        for text in (r.text, c.get("/admin/api-keys/vorschau").text):
            low = text.lower().replace(" ", "")
            for secret in ("zwirnlein", "beispielfrau", GIRO.lower(), RESERVE.lower(), "legi-4711", "geheim-9", "privatereinkauf"):
                assert secret not in low, secret
        # jede Art darf nur ihre eigenen Aufrufe
        assert c.get("/api/v1/check").status_code == 401
        assert c.get("/api/v1/check", headers={"X-Api-Key": hook}).status_code == 403
        assert c.post("/api/v1/notify", headers=H, json={"title": "x"}).status_code == 403
        assert c.get("/api/v1/parties", headers=H).status_code == 403
        assert c.post("/api/v1/check", headers=H).status_code == 405
        page = c.get("/admin/api-keys").text
        assert "nur lesen" in page and "benachrichtigen" in page and read not in page
        with SessionLocal() as s:  # auf ein anderes Gebäude beschränkt, danach abgelaufen
            k = s.query(ApiKey).filter(ApiKey.kind == "read").one()
            assert timedelta(days=6) < k.expires_at - datetime.now() < timedelta(days=8) and not k.allow_admins
            k.building_ids = [bid + 999]
            s.commit()
        assert c.get("/api/v1/check", headers=H).json()["gebaeude"] == []
        with SessionLocal() as s:
            s.query(ApiKey).filter(ApiKey.kind == "read").one().expires_at = datetime.now() - timedelta(minutes=1)
            s.commit()
        assert c.get("/api/v1/check", headers=H).status_code == 401


def test_check_only_on_admin_domain(monkeypatch):
    from app import hosts

    with TestClient(app) as c:
        H = {"X-Api-Key": _key(c, name="Prüfung", kind="read", days="999")}
        assert c.get("/api/v1/check", headers=H).status_code == 200
        monkeypatch.setattr(hosts, "area", lambda request: "tenant")
        assert c.get("/api/v1/check", headers=H).status_code == 404


def test_budget_and_logos_without_details():
    from app import check
    from app.db import Logo, LogoImage, SessionLocal, get_settings, save_settings

    with TestClient(app), SessionLocal() as s:
        old = get_settings(s).get("fin_dispo")
        s.query(Logo).delete()
        s.query(LogoImage).delete()
        s.add_all([Logo(key="GEHEIMLADEN", name="Geheimladen", domain="geheimladen.de", source="ki"), Logo(key="X", name="X", source="ki"),
                   LogoImage(domain="geheimladen.de", image=b"x"), LogoImage(domain="a.de", error="HTTP 403"),
                   LogoImage(domain="b.de", error="Fehler bei b.de")])
        save_settings(s, {"fin_dispo": "1234.00"})
        s.commit()
        d = check.report(s, [])
        assert d["budget"]["dispo_hinterlegt"] is True and d["budget"]["warnstufe"] in ("keine", "puffer", "dispo", "gesperrt")
        assert (d["symbole"]["geladen"], d["symbole"]["per_ki_gefunden"], d["symbole"]["per_ki_ohne_ergebnis"]) == (1, 1, 1)
        assert d["symbole"]["fehler"] == {"HTTP 403": 1, "anderer Fehler": 1}
        text = str([d["budget"], d["symbole"]]).lower()
        assert not any(w in text for w in ("geheimladen", "b.de", "1234"))
        d = check.report(s, [1])  # Schlüssel für einzelne Gebäude: nichts vom Hauptkonto
        assert d["budget"] == {} and d["symbole"] == {}
        s.query(Logo).delete()
        s.query(LogoImage).delete()
        save_settings(s, {"fin_dispo": old or "0"})
        s.commit()
