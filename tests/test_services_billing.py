"""Leistungsabrechnung ohne Strom (z. B. IPTV & Internet) mit eigener Bezeichnung und monatlicher Automatik."""

import re
import smtplib
from datetime import date

from fastapi.testclient import TestClient

from app import render, service
from app.db import Billing, Building, Party, SessionLocal
from app.main import app

SENT = []


class FakeSMTP:
    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **kw):
        pass

    def login(self, *a):
        pass

    def send_message(self, msg, to_addrs=None):
        SENT.append(msg)


def _setup(c):
    c.post("/admin/settings", data={"vat_rate": "19", "landlord_iban": "DE89370400440532013000"})
    r = c.post("/admin/buildings/0", data={"code": "GID-07", "name": "Ferienwohnung Nord", "address": "Weg 1, 12345 Ort",
                                            "title": "Rechnung Internet & IPTV", "active": "1", "kind_form": "1", "kind": "leistungen",
                                            "bill_label": "IPTV & Internet", "recurring_period": "monat",
                                            "recurring_day": "3"})
    assert "Gespeichert" in r.text or r.status_code == 200
    with SessionLocal() as s:
        bld = s.query(Building).filter(Building.code == "GID-07").one()
        bid = bld.id
        assert bld.kind == "leistungen" and bld.bill_label == "IPTV & Internet"
    c.post("/admin/parties/0", data={"name": "Familie Gast", "unit_id": "WE-1", "active": "1", "building_id": bid,
                                      "email": "gast@example.test", "notify_mail": "1"})
    with SessionLocal() as s:
        pid = s.query(Party).filter(Party.name == "Familie Gast").one().id
    c.post("/admin/costs/fixed/0", data={"name": "IPTV-Bereitstellung", "amount_gross": "10", "active": "1",
                                         "building_id": bid, f"party_{pid}": "1"})
    c.post("/admin/costs/fixed/0", data={"name": "Internet & Telefon", "amount_gross": "29,90", "active": "1",
                                         "building_id": bid, f"party_{pid}": "1"})
    return bid, pid


def test_service_billing_without_electricity():
    with TestClient(app) as c:
        bid, pid = _setup(c)
        page = c.get("/admin/billings/new").text
        assert 'data-kind="leistungen"' in page
        r = c.post("/admin/billings", data={"building_id": bid, "period_start": "2026-12-01", "period_end": "2026-12-31"},
                   follow_redirects=True)
        assert r.status_code == 200
        with SessionLocal() as s:
            b = s.query(Billing).filter(Billing.building_id == bid).one()
            assert b.title == "IPTV & Internet 12/2026"
            rp = next(p for p in b.result["parties"] if p["id"] == pid)
            assert [l["label"] for l in rp["lines"]] == ["IPTV-Bereitstellung", "Internet & Telefon"]
            assert rp["total"] == 39.9 and not any("kWh" in w for w in b.result["warnings"])
            html = render.invoice_html(b, rp)
            assert "Rechnung Internet &amp; IPTV" in html or "Rechnung Internet & IPTV" in html
            assert "Netzstrom" not in html and "Berechnungsgrundlage" not in html
            assert re.search(r"Verwendungszweck: IPTV (&amp;|&) Internet 12/2026 WE-1", html)
            assert render.pdf_name(b, rp) == "Rechnung_Internet_IPTV_2026-12_WE-1.pdf"


def test_recurring_monthly_creates_and_sends(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    SENT.clear()
    with TestClient(app) as c:
        bid, pid = _setup(c)
        c.post(f"/admin/buildings/{bid}", data={"code": "GID-07", "name": "Ferienwohnung Nord", "title": "Rechnung Internet & IPTV", "active": "1",
                                                 "kind_form": "1", "kind": "leistungen", "bill_label": "IPTV & Internet",
                                                 "recurring": "1", "recurring_period": "monat", "recurring_day": "3",
                                                 "recurring_send": "1"})
        with SessionLocal() as s:
            assert service.recurring_tick(s, date(2027, 1, 2)) == []  # vor dem 3.
            out = service.recurring_tick(s, date(2027, 1, 3))
            assert len(out) == 1 and "abgeschlossen, 1 versendet" in out[0]
            assert service.recurring_tick(s, date(2027, 1, 20)) == []  # nur einmal je Monat
            b = s.query(Billing).filter(Billing.building_id == bid).one()
            assert b.status == "final" and b.period_start == date(2027, 1, 1) and b.period_end == date(2027, 1, 31)
            assert b.title == "IPTV & Internet 01/2027"
        msg = SENT[-1]
        assert "Rechnung Internet & IPTV" in msg["Subject"]
        assert any((p.get_filename() or "") == "Rechnung_Internet_IPTV_2027-01_WE-1.pdf" for p in msg.walk())
