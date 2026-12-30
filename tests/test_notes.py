"""Bemerkungen zu Umsätzen und ihre Übersicht."""

from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import konten
from app.bankimport import Txn
from app.db import AccountTxn, Building, SessionLocal, TxnNote
from app.main import app
from tests.test_reserves import GIRO, RESERVE

DAY = date.today() - timedelta(days=3)


def _tx(iban, amount, name, purpose, other="", pending=False, day=DAY):
    return Txn(booking_date=day, amount=amount, name=name, purpose=purpose, iban=other, account_iban=iban, pending=pending)


def _reset(s):
    for m in (AccountTxn, TxnNote):
        s.query(m).delete()
    b = s.query(Building).first()
    b.account_iban, b.reserve_iban = GIRO, RESERVE
    s.commit()


def _id(purpose, iban=GIRO):
    with SessionLocal() as s:
        return s.query(AccountTxn).filter(AccountTxn.purpose == purpose, AccountTxn.account_iban == iban).one().id


def test_note_save_edit_search_overview_delete():
    with TestClient(app) as c:
        with SessionLocal() as s:
            _reset(s)
            konten.store(s, [_tx(GIRO, -49.9, "Baumarkt Beispiel", "EINKAUF 1"), _tx(GIRO, -12, "Kiosk Ecke", "EINKAUF 2")])
        assert "Noch keine Bemerkungen" in c.get("/admin/finanzen/kommentare").text
        tid = _id("EINKAUF 1")
        url = f"/admin/finanzen/kommentar/{tid}"
        r = c.post(url, data={"text": "  Farbe   fürs Kinderzimmer \n <b>Quittung</b> ", "back": "/admin/finanzen/umsaetze?tage=90", "row": str(tid)}, follow_redirects=False)
        assert r.headers["location"].startswith("/admin/finanzen/umsaetze?tage=90&msg=") and r.headers["location"].endswith(f"#t{tid}")
        page = c.get("/admin/finanzen/kommentare").text
        assert "Farbe fürs Kinderzimmer\n&lt;b&gt;Quittung&lt;/b&gt;" in page and "1 Bemerkung<" in page and "Kiosk Ecke" not in page
        found = c.get("/admin/finanzen/umsaetze?q=kinderzimmer").text  # Suche findet auch Bemerkungen
        assert "Baumarkt Beispiel" in found and "Kiosk Ecke" not in found
        assert "Farbe fürs Kinderzimmer" in c.get("/admin/finanzen/umsaetze.csv").text
        assert "Keine Bemerkung passt" in c.get("/admin/finanzen/kommentare?q=garten").text
        c.post(url, data={"text": "Nur Farbe"})
        with SessionLocal() as s:
            assert [n.text for n in s.query(TxnNote)] == ["Nur Farbe"]
        assert c.post(url, data={"text": "x", "back": "//boese.example"}, follow_redirects=False).headers["location"].startswith("/admin/finanzen/kommentare?")
        assert "Bemerkung gelöscht" in c.post(url, data={"text": " "}).text
        with SessionLocal() as s:
            assert s.query(TxnNote).count() == 0
        assert c.post("/admin/finanzen/kommentar/999999", data={"text": "x"}).status_code == 404


def test_note_survives_booking_and_vanished_pending():
    with TestClient(app) as c:
        with SessionLocal() as s:
            _reset(s)
            konten.store(s, [_tx(GIRO, -30, "Tankstelle", "TANKEN", pending=True), _tx(GIRO, -5, "Parkhaus", "PARKEN", pending=True)])
        for p in ("TANKEN", "PARKEN"):
            c.post(f"/admin/finanzen/kommentar/{_id(p)}", data={"text": f"Notiz {p}"})
        with SessionLocal() as s:  # eine wird gebucht, die andere verschwindet
            konten.store(s, [_tx(GIRO, -30, "Tankstelle", "TANKEN", day=DAY + timedelta(days=1))], snapshot={GIRO})
            assert [t.purpose for t in s.query(AccountTxn)] == ["TANKEN"]
            konten.store(s, [_tx(GIRO, -7, "Bäcker", "BROT")])  # darf die frei gewordene ID samt Bemerkung nicht erben
        page = c.get("/admin/finanzen/kommentare").text
        assert "1 Bemerkung<" in page and "Notiz TANKEN" in page and "Ohne Umsatz" in page and "Notiz PARKEN" in page
        assert "Notiz PARKEN" not in c.get("/admin/finanzen/umsaetze").text
        with SessionLocal() as s:
            lost, kept = (s.query(TxnNote).filter(TxnNote.text == f"Notiz {p}").one().id for p in ("PARKEN", "TANKEN"))
        for n in (lost, kept):  # nur die gelöste lässt sich hier entfernen
            c.post(f"/admin/finanzen/kommentare/{n}/delete")
        with SessionLocal() as s:
            assert [n.id for n in s.query(TxnNote)] == [kept]


def test_note_on_own_transfer_counts_for_both_sides():
    with TestClient(app) as c:
        with SessionLocal() as s:
            _reset(s)
            konten.store(s, [_tx(GIRO, -80, "Max Beispiel", "SPAREN", RESERVE), _tx(RESERVE, 80, "Max Beispiel", "SPAREN", GIRO)])
        c.post(f"/admin/finanzen/kommentar/{_id('SPAREN', RESERVE)}", data={"text": "Für den Urlaub"})
        for p in ("umsaetze", f"konto/{GIRO}", f"konto/{RESERVE}"):
            page = c.get(f"/admin/finanzen/{p}").text
            assert page.count('class="tx-note"') == 1 and f'/admin/finanzen/kommentar/{_id("SPAREN", RESERVE)}"' in page, p
        assert c.get("/admin/finanzen/kommentare").text.count("<details class=\"tx\"") == 1
