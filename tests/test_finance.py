import re
from datetime import date

from fastapi.testclient import TestClient

from app import finance
from app.db import Building, FinCategory, FinTxn, SessionLocal, get_settings, save_settings
from app.main import app
from tests.test_reserves import GIRO, RESERVE, camt


def tx(day, amount, name, purpose="", other="DE44500105175407324931"):
    return {"date": day, "amount": amount, "purpose": purpose or name, "name": name, "other": other}


def camt_named(own, entries, closing):
    return camt(own, entries, None, closing)


def test_rules_and_matching():
    rules = finance.parse_rules("REWE, GA NR*, zweck:LOHN, iban:DE89 3704 0044 0532 0130 00")
    assert [r.field for r in rules] == ["name", "name", "purpose", "iban"]
    t = FinTxn(name="REWE Markt GmbH", purpose="", amount=-12, iban="")
    assert rules[0].rx.search(finance.norm(t.name))
    assert rules[1].rx.search(finance.norm("GA NR00002317 BLZ77050000"))
    assert not rules[0].rx.search(finance.norm("BREWERY"))  # nur ganze Wörter


def test_spielraum_budgets_recurring_and_rules():
    entries = []
    for m in ("07", "08", "09", "10"):
        entries += [tx(f"2026-{m}-28", 2500.0, "Arbeitgeber GmbH", "LOHN/GEHALT"),
                    tx(f"2026-{m}-01", -850.0, "Sparkasse", "DARLEHEN 4711"),
                    tx(f"2026-{m}-05", -120.0, "REWE Markt GmbH"), tx(f"2026-{m}-15", -80.0, "EDEKA Center"),
                    tx(f"2026-{m}-03", -40.0, "DM DROGERIEMARKT SAGT DANKE"),
                    tx(f"2026-{m}-02", -50.0, "Timo Muster", "RUECKBILDUNG GRUNDSTEUER", other=RESERVE)]
    entries += [tx("2026-11-01", -850.0, "Sparkasse", "DARLEHEN 4711"), tx("2026-11-04", -150.0, "REWE Markt GmbH"),
                tx("2026-11-06", -33.0, "Kiosk Ecke")]
    with TestClient(app) as c:
        c.post("/admin/settings", data={"vat_rate": "19"})
        with SessionLocal() as s:
            b = s.query(Building).first()
            b.account_name = b.reserve_name = "Timo Muster"
            b.account_iban, b.reserve_iban = GIRO, RESERVE
            save_settings(s, {"fin_cycle": "monat"})
            s.commit()
        r = c.post("/admin/finanzen/import", files={"file": ("h.xml", camt_named(GIRO, entries, ("2026-11-10", 400.0)),
                                                            "application/xml")})
        assert "Finanzen: 27 Umsätze neu" in r.text and "Rücklagen" in r.text
        assert "Finanzen: 0 Umsätze neu, 27 schon vorhanden" in c.post(
            "/admin/finanzen/import", files={"file": ("h.xml", camt_named(GIRO, entries, ("2026-11-10", 400.0)),
                                                       "application/xml")}).text
        with SessionLocal() as s:
            d = finance.overview(s, date(2026, 11, 12))
            cats = {b["cat"].name: b for b in d["budgets"]}
            assert cats["Lebensmittel"]["used"] == 150.0 and cats["Lebensmittel"]["avg"] == 200.0
            assert cats["Drogerie & Apotheke"]["avg"] == 40.0
            # erwartet: Gehalt am 28. (+2500) und Grundsteuer-Dauerauftrag? (am 02. schon vorbei, aber noch nicht gebucht)
            exp = {(e["category"].name if e["category"] else e["name"]): e for e in d["expected"]}
            assert exp["Gehalt"]["amount"] == 2500.0 and exp["Gehalt"]["due"] == date(2026, 11, 28)
            assert exp["Rücklagen (Umbuchung)"]["amount"] == -50.0 and "Kredit & Finanzierung" not in exp  # schon gebucht
            assert d["balance"] == 400.0 and d["low"] == 350.0 and d["room"] == 250.0  # Puffer 100
        with SessionLocal() as s:  # Vorschlag hängt vom Stichtag ab → fest auf den 12.11. rechnen
            for cat in s.query(FinCategory):
                cat.budget = 0
            s.commit()
            x = finance.limit_rows(s, date(2026, 11, 12))
            props = {r["cat"].name: r["proposal"] for k in x["rows"].values() for r in k}
            assert props["Lebensmittel"] == 200 and props["Drogerie & Apotheke"] == 40 and props["Kredit & Finanzierung"] == 850
            assert "Rücklagen (Umbuchung)" not in props and x["income"] == 2500 and x["transfers"] == -50
            data = {f"limit_{r['cat'].id}": str(r["proposal"]) for r in x["rows"]["variabel"]}
        assert "Limits gespeichert" in c.post("/admin/finanzen/limits", data=data).text
        with SessionLocal() as s:
            d = finance.overview(s, date(2026, 11, 12))
            leb = next(b for b in d["budgets"] if b["cat"].name == "Lebensmittel")
            assert leb["cat"].budget == 200.0 and leb["rest"] == 50.0
            assert d["free"] == round(d["room"] - d["budget_rest"], 2)
            kiosk = s.query(FinTxn).filter(FinTxn.name == "Kiosk Ecke").one()
            kid = kiosk.id
            leb_id = leb["cat"].id
        # Limit direkt an der Budget-Karte setzen, Warnungen 80 % / überschritten je Stufe einmal
        r = c.post(f"/admin/finanzen/budget/{leb_id}", data={"budget": "180,00"})
        assert "Limit Lebensmittel: 180,00 € pro Monat" in r.text and 'id="lim-%d"' % leb_id in r.text
        with SessionLocal() as s:
            assert s.get(FinCategory, leb_id).budget == 180.0
            assert finance.budget_alerts(s, date(2026, 11, 12)) == 1  # 150 von 180 = 83 %
            assert finance.budget_alerts(s, date(2026, 11, 12)) == 0  # schon gemeldet
        c.post(f"/admin/finanzen/budget/{leb_id}", data={"budget": "120"})
        with SessionLocal() as s:
            assert finance.budget_alerts(s, date(2026, 11, 12)) == 1  # jetzt überschritten
        c.post(f"/admin/finanzen/budget/{leb_id}", data={"budget": "200"})
        assert "Spielraum bis" in c.get("/admin/finanzen/budget").text
        assert "Kiosk Ecke" in c.get("/admin/finanzen/umsaetze?art=offen&tage=0").text
        r = c.post(f"/admin/finanzen/txn/{kid}", data={"category": leb_id, "remember": "1"})
        assert "Regel „KIOSK ECKE“ gemerkt" in r.text
        with SessionLocal() as s:
            assert "KIOSK ECKE" in s.get(FinCategory, leb_id).rules
            d = finance.overview(s, date(2026, 11, 12))
            assert next(b for b in d["budgets"] if b["cat"].name == "Lebensmittel")["used"] == 183.0


def test_finance_only_for_super_admin():
    with TestClient(app) as c:
        c.post("/setup", data={"username": "admin", "password": "admin-pass-1", "password2": "admin-pass-1"})
        c.post("/admin/users/0", data={"username": "verw", "role": "admin", "password": "verwalter-1", "active": "1"})
        page = c.get("/admin").text
        assert "🏠 Immobilie" in page and 'href="/admin/finanzen"' in page and "⚙️ System" in page
        c.get("/logout")
        c.post("/login", data={"username": "verw", "password": "verwalter-1"})
        assert c.get("/admin/finanzen", follow_redirects=False).status_code == 303
        page = c.get("/admin").text
        assert 'href="/admin/finanzen"' not in page and 'href="/admin/reserves"' in page  # Rücklagen ja, Budget nein
        assert "⚙️ System" not in page


def test_refunds_cut_and_monthly_collective_orders():
    import xml.etree.ElementTree as ET
    from app import reserves
    from app.db import ReserveEntry, ReservePlan, SepaExport
    from tests.test_reserves import NS

    main = [tx("2026-10-01", -50.0, "Timo Muster", "RUECKBILDUNG GRUNDSTEUER MUSTERSTR ZYKLUS P.Q.", other=RESERVE),
            tx("2026-08-17", -147.99, "GEMEINDE MUSTERSTADT", "GRUNDSTEUER FINANZADRESSE 19379 - 1"),
            tx("2026-11-16", -147.99, "GEMEINDE MUSTERSTADT", "GRUNDSTEUER FINANZADRESSE 19379 - 1"),
            tx("2026-11-20", -12.00, "GEMEINDE MUSTERSTADT", "Debitk. Wertstoffhof")]
    res = [tx("2026-08-17", -147.00, "Timo Muster", "GUTSCHRIFT GRUNDSTEUER RUECKBILDUNG", other=GIRO)]
    with TestClient(app) as c:
        c.post("/admin/settings", data={"vat_rate": "19"})
        with SessionLocal() as s:
            b = s.query(Building).first()
            bid, b.code = b.id, "GID-134"
            b.account_name = b.reserve_name = "Timo Muster"
            b.account_iban, b.reserve_iban = GIRO, RESERVE
            s.add(ReservePlan(building_id=bid, name="Grundsteuer", label="GRUNDSTEUER", annual_amount=591.96,
                              interval=1, start="2026-01", funding="dauerauftrag", standing_order=50, active=True))
            s.commit()
        c.post("/admin/finanzen/import", files={"file": ("h.xml", camt(GIRO, main, None, ("2026-11-20", 500.0)), "application/xml")})
        c.post("/admin/reserves/bank/import", data={"building": bid},
               files={"file": ("r.xml", camt(RESERVE, res, None, ("2026-11-20", 900.0)), "application/xml")})
        c.post("/admin/reserves/bank/confirm-sure", data={"building": bid})  # Auszahlung 147,00 → Topf Grundsteuer
        with SessionLocal() as s:
            pid = s.query(ReservePlan).one().id
        # Rechnung kommt von … eintragen
        c.post("/admin/reserves/plan", data={"building": bid, "id": pid, "name": "Grundsteuer", "label": "GRUNDSTEUER",
                                             "annual_amount": "591,96", "interval": "1", "start": "2026-01",
                                             "category": "immobilie", "funding": "dauerauftrag", "standing_order": "50",
                                             "payee_rules": "GEMEINDE MUSTERSTADT & zweck:GRUNDSTEUER", "active": "1"})
        with SessionLocal() as s:
            rows = reserves.open_refunds(s, s.get(Building, bid))
            assert [(r["amount"], r["bill"], bool(r["probable"])) for r in rows] == [(0.0, 147.99, True), (147.99, 147.99, False)]
            open_bill = rows[1]["txn"].id
            assert rows[1]["purpose"] == ("GUTSCHRIFT RUECKLAGE GRUNDSTEUER GID: 134 RECHNUNG GEMEINDE MUSTERSTADT "
                                          "16.11.2026 147,99 EUR")
            done_bill = rows[0]["txn"].id
        page = c.get("/admin/reserves").text
        assert "Bezahlte Rechnungen aus der Rücklage erstatten" in page and "vermutlich erstattet am 17.08.2026" in page and "Wertstoffhof" not in page
        c.post(f"/admin/reserves/refunds/{done_bill}", data={"building": bid, "action": "done"})
        r = c.post("/admin/reserves/refunds/export", data={"building": bid, "bills": [open_bill]})
        assert "Sammelauftrag Gutschriften erzeugt: 1 Überweisung(en), 147,99 €" in r.text
        ex_id = int(re.search(r"dl=(\d+)", str(r.url)).group(1))
        doc = ET.fromstring(c.get(f"/admin/reserves/export/{ex_id}.xml").content)
        assert doc.find(".//p:DbtrAcct//p:IBAN", NS).text == RESERVE and doc.find(".//p:CdtrAcct//p:IBAN", NS).text == GIRO
        assert doc.find(".//p:EndToEndId", NS).text == f"RG{open_bill}"
        with SessionLocal() as s:
            assert not reserves.open_refunds(s, s.get(Building, bid))
            e = s.query(ReserveEntry).filter(ReserveEntry.export_id == ex_id).one()
            assert e.amount == -147.99 and e.fin_txn_id == open_bill
        # Datei verwerfen → Rechnung wieder offen
        c.post(f"/admin/reserves/export/{ex_id}/delete")
        with SessionLocal() as s:
            assert [r["txn"].id for r in reserves.open_refunds(s, s.get(Building, bid))] == [open_bill]
        # Cut: Daueraufträge → monatlicher Sammelauftrag ab 12/2026
        assert "1 Töpfe ab 12/2026 auf monatlichen Sammelauftrag umgestellt" in c.post(
            "/admin/reserves/plans/cut", data={"building": bid, "month": "2026-12"}).text
        with SessionLocal() as s:
            p = s.get(ReservePlan, pid)
            assert (p.funding, p.start, p.standing_order, p.rate) == ("sepa", "2026-12", 0.0, 49.33)
            items = reserves.plan_pending(s, s.get(Building, bid), today=date(2026, 12, 3))
            assert [i.purpose for i in items] == ["RUECKLAGE GRUNDSTEUER 12/2026 GID: 134 49,33 EUR"]
            # nach der Umstellung bleiben ältere Rechnungen erstattbar (Beginn = erste Buchung im Topf)
            assert [r["txn"].id for r in reserves.open_refunds(s, s.get(Building, bid))] == [open_bill]
            bill = s.get(FinTxn, open_bill)
            assert "GID" not in reserves.refund_purpose("ADAC", bill, 79.0, s.get(Building, bid), private=True)


def test_protected_manual_pot_is_never_touched():
    from app import reserves
    from app.db import ReservePlan

    with TestClient(app) as c:
        c.post("/admin/settings", data={"vat_rate": "19"})
        with SessionLocal() as s:
            b = s.query(Building).first()
            bid, b.account_name, b.reserve_name = b.id, "Timo Muster", "Timo Muster"
            b.account_iban, b.reserve_iban = GIRO, RESERVE
            s.commit()
        c.post("/admin/reserves/plan", data={"building": bid, "name": "Urlaub", "label": "URLAUB", "annual_amount": "2400",
                                             "interval": "1", "start": "2026-01", "category": "privat", "funding": "manuell",
                                             "payee_rules": "zweck:URLAUB"})
        c.post("/admin/finanzen/import", files={"file": ("h.xml", camt(GIRO, [tx("2026-11-05", -900.0, "Reisebuero",
                                                                                      "URLAUB TUERKEI")], None,
                                                                            ("2026-11-10", 100.0)), "application/xml")})
        assert "0 Töpfe" in c.post("/admin/reserves/plans/cut", data={"building": bid, "month": "2026-12"}).text
        with SessionLocal() as s:
            bld = s.get(Building, bid)
            p = s.query(ReservePlan).one()
            assert p.funding == "manuell" and p.start == "2026-01"
            assert not reserves.plan_pending(s, bld, today=date(2026, 12, 3))  # keine Zuführung
            assert not reserves.open_refunds(s, bld)  # keine Gutschrift
        assert ">geschützt<" in c.get("/admin/reserves").text


def test_monthly_collective_order_mail(monkeypatch):
    import smtplib
    import xml.etree.ElementTree as ET

    from app import reserves
    from app.db import ReservePlan, SepaExport
    from tests.test_reserves import NS

    sent = []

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
            sent.append((msg, to_addrs))

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    with TestClient(app) as c:
        c.post("/admin/settings", data={"vat_rate": "19"})
        with SessionLocal() as s:
            b = s.query(Building).first()
            bid, b.code = b.id, "GID-01"
            b.account_name = b.reserve_name = "Timo Muster"
            b.account_iban, b.reserve_iban = GIRO, RESERVE
            s.add(ReservePlan(building_id=bid, name="Immobilie · Grundsteuer", label="GRUNDSTEUER", annual_amount=600,
                              interval=1, start="2026-12", funding="sepa", category="immobilie", active=True))
            s.add(ReservePlan(building_id=bid, name="Fahrzeug · HU-AU FUER BA-AT9314 (Corsa)", label="HU-AU FUER BA-AT9314",
                              annual_amount=84, interval=1, start="2026-12", funding="sepa", category="privat", active=True))
            s.add(ReservePlan(building_id=bid, name="Privat · Urlaub", label="URLAUB", funding="manuell", active=True,
                              start="2026-11"))
            s.commit()
        c.post("/admin/reserves/accounts", data={"building": bid, "account_name": "Timo Muster", "account_iban": GIRO,
                                                 "reserve_name": "Timo Muster", "reserve_iban": RESERVE,
                                                 "sepa_format": "pain.001.001.09", "reserve_owner": "1", "sepa_mail": "1",
                                                 "sepa_mail_to": "timo@example.test", "sepa_mail_day": "25"})
        with SessionLocal() as s:
            cyc = reserves.cycle_status(s, s.get(Building, bid), date(2026, 11, 20))
            assert cyc["phase"] == "Warten auf Versand am 25.11." and cyc["month"] == date(2026, 12, 1)
            assert reserves.monthly_tick(s, date(2026, 11, 24)) == []  # vor dem 25.
            out = reserves.monthly_tick(s, date(2026, 11, 25))
            assert out and "Sammelauftrag 12/2026 (57,00 €, 2 Überweisungen)" in out[0]
            assert reserves.monthly_tick(s, date(2026, 11, 28)) == []  # nur einmal je Monat
        msg, to = sent[0]
        assert to == ["timo@example.test"] and "SEPA-Sammelauftrag Rücklagen 12/2026: 57,00 €" in msg["Subject"]
        att = [p for p in msg.iter_attachments()][0]
        assert att.get_content_type() == "application/xml" and att.get_filename().endswith(".xml")
        doc = ET.fromstring(att.get_payload(decode=True))
        assert doc.find(".//p:ReqdExctnDt/p:Dt", NS).text == "2026-12-01"  # erster Bankarbeitstag
        texts = sorted(u.text for u in doc.findall(".//p:Ustrd", NS))
        assert texts == ["RUECKLAGE GRUNDSTEUER 12/2026 GID: 01 50,00 EUR", "RUECKLAGE HU-AU FUER BA-AT9314 12/2026 7,00 EUR"]
        # erneut senden (Knopf) → dieselbe Datei, keine zweite
        with SessionLocal() as s:
            assert "per E-Mail" in reserves.monthly_run(s, s.get(Building, bid), today=date(2026, 11, 26), force=True)
            assert s.query(SepaExport).count() == 1
        assert len(sent) == 2
        # Phase nach dem Versand: hochladen; nach Bestätigung: Kontoabgleich
        with SessionLocal() as s:
            bld = s.get(Building, bid)
            cyc = reserves.cycle_status(s, bld, date(2026, 11, 26))
            assert cyc["month"] == date(2026, 12, 1) and cyc["phase"] == "Hochgeladen & ausgeführt"
            assert cyc["steps"][0][1] == "done" and "per E-Mail versandt" in cyc["steps"][0][2]
            ex_id = s.query(SepaExport).one().id
        c.post(f"/admin/reserves/export/{ex_id}/confirm", data={"executed_on": "2026-12-01"})
        with SessionLocal() as s:
            assert reserves.cycle_status(s, s.get(Building, bid), date(2026, 12, 2))["phase"] == "Kontoabgleich"
        assert "Monatsablauf" in c.get("/admin/reserves").text
        # Dezember: Zuführungen sind vorgemerkt, nicht mehr offen
        with SessionLocal() as s:
            assert not reserves.plan_pending(s, s.get(Building, bid), today=date(2026, 12, 3))


def test_manual_transfer_with_token_for_savings_account():
    import re as _re

    from app import reserves
    from app.db import BankLine, ReservePlan, SepaExport

    main = [tx("2026-11-16", -147.99, "GEMEINDE MUSTERSTADT", "GRUNDSTEUER FINANZADRESSE 19379 - 1"),
            tx("2026-11-17", -36.00, "PayPal", "Cookidoo Vorwerk")]
    with TestClient(app) as c:
        c.post("/admin/settings", data={"vat_rate": "19"})
        with SessionLocal() as s:
            b = s.query(Building).first()
            bid, b.code = b.id, "GID-01"
            s.add(ReservePlan(building_id=bid, name="Immobilie · Grundsteuer", label="GRUNDSTEUER", annual_amount=600,
                              start="2026-01", funding="sepa", category="immobilie", active=True,
                              payee_rules="GEMEINDE MUSTERSTADT & zweck:GRUNDSTEUER"))
            s.add(ReservePlan(building_id=bid, name="Abo · Cookidoo", label="COOKIDOO", annual_amount=36, start="2026-01",
                              funding="sepa", category="privat", active=True, payee_rules="zweck:COOKIDOO"))
            s.commit()
        c.post("/admin/reserves/accounts", data={"building": bid, "account_name": "Timo Muster", "account_iban": GIRO,
                                                 "reserve_name": "Timo Muster", "reserve_iban": RESERVE,
                                                 "sepa_format": "pain.001.001.09", "reserve_no_file": "1"})
        c.post("/admin/finanzen/import", files={"file": ("h.xml", camt(GIRO, main, None, ("2026-11-17", 100.0)), "application/xml")})
        with SessionLocal() as s:
            bills = [str(r["txn"].id) for r in reserves.open_refunds(s, s.get(Building, bid))]
        r = c.post("/admin/reserves/refunds/export", data={"building": bid, "bills": bills})
        assert "als eine Überweisung" in r.text and "Überweisung vorbereitet" in r.text
        with SessionLocal() as s:
            ex = s.query(SepaExport).one()
            assert ex.manual and _re.fullmatch(r"RG-[A-HJ-NP-Z2-9]{8}", ex.token)
            assert ex.manual_purpose.startswith(ex.token + " GUTSCHRIFT RUECKLAGE SAMMEL 2 POSTEN") and "183,99 EUR" in ex.manual_purpose
            token, purpose = ex.token, ex.manual_purpose
        assert token in r.text and "183,99" in r.text
        # Kontoauszug: gleicher Betrag ohne Kennung (Köder) + die echte Überweisung mit Kennung
        res = [{"amount": -183.99, "purpose": "GUTSCHRIFT RUECKLAGE IRGENDWAS", "date": "2026-11-18", "other": GIRO},
               {"amount": -183.99, "purpose": purpose, "date": "2026-11-19", "other": GIRO}]
        c.post("/admin/reserves/bank/import", data={"building": bid},
               files={"file": ("r.xml", camt(RESERVE, res), "application/xml")})
        c.post("/admin/reserves/bank/confirm-sure", data={"building": bid})
        with SessionLocal() as s:
            assert s.query(SepaExport).one().status == "done"
            linked = {l.purpose[:20] for l in s.query(BankLine) if l.entry_ids}
            assert linked == {purpose[:20]}  # nur die Überweisung mit Kennung, der Köder bleibt offen


def test_delete_pot_with_zero_balance_archives_history():
    from app import reserves
    from app.db import ReserveEntry, ReservePlan

    with TestClient(app) as c:
        c.post("/admin/settings", data={"vat_rate": "19"})
        with SessionLocal() as s:
            bid = s.query(Building).first().id
            for n in ("Haushalt · Hühnerfutter", "Abo · Office 365"):
                s.add(ReservePlan(building_id=bid, name=n, label=n.upper(), funding="sepa", active=True, start="2026-01"))
            s.commit()
            hf, off = (s.query(ReservePlan).filter(ReservePlan.name == n).one().id for n in ("Haushalt · Hühnerfutter", "Abo · Office 365"))
        for ref, kind, amt in ((f"rp:{hf}", "in", "545"), (f"rp:{hf}", "out", "545"), (f"rp:{off}", "in", "144")):
            c.post("/admin/reserves/entry", data={"building": bid, "kind": kind, "ref": ref, "amount": amt, "note": "x"})
        r = c.post(f"/admin/reserves/plan/{off}/delete")
        assert "hat noch 144,00 €" in r.text  # mit Geld: nur deaktiviert
        r = c.post(f"/admin/reserves/plan/{hf}/delete")
        assert "„Haushalt · Hühnerfutter“ gelöscht – 2 alte Buchungen archiviert" in r.text
        with SessionLocal() as s:
            assert s.get(ReservePlan, hf) is None and s.get(ReservePlan, off).active is False
            assert s.query(ReserveEntry).filter(ReserveEntry.ref == reserves.ARCHIVE).count() == 2
            names = {r["name"] for r in reserves.balances(s, s.get(Building, bid))}
            assert names == {"Abo · Office 365"}  # Archiv (Summe 0) unsichtbar


def test_transactions_view_filters_transfers_and_backfill():
    from app import konten
    from app.db import AccountTxn, BankAccess, FinTxn

    giro, spar, shop = "DE89370400440532013000", "DE02120300000000202051", "DE12500105170648489890"
    d = date.today()
    with TestClient(app) as c:
        with SessionLocal() as s:
            s.add(BankAccess(name="Bank", accounts=[{"iban": giro, "alias": "Giro"}, {"iban": spar, "alias": "Sparen"}]))
            rows = [(giro, -100.0, "Ich", spar, "SPAREN"), (spar, 100.0, "Ich", giro, "SPAREN"),
                    (giro, -20.5, "=Shop & Co", shop, "RECHNUNG 7"), (giro, 900.0, "Arbeitgeber", "", "LOHN")]
            for i, (a, amt, n, other, z) in enumerate(rows):
                s.add(AccountTxn(account_iban=a, booking_date=d, amount=amt, name=n, iban=other, purpose=z, digest=f"d{i}"))
            s.commit()
            konten.invalidate()
            both = konten.txn_rows(s)
            assert len(both) == 3  # Umbuchung nur einmal
            assert konten.sums(both, False) == {"ein": 900.0, "aus": -20.5, "saldo": 879.5, "n": 3, "off_ein": 0, "off_aus": 0}
            assert len(konten.txn_rows(s, spar)) == 1
            assert [r["t"].amount for r in konten.txn_rows(s, q="20,50")] == [-20.5]
            assert [r["t"].amount for r in konten.txn_rows(s, art="ein")] == [900.0]
            assert [r["t"].amount for r in konten.txn_rows(s, q="DE12 5001 0517")] == [-20.5]
        page = c.get("/admin/finanzen/umsaetze").text
        assert "Heute" in page and "Umbuchung" in page and "Shop &amp; Co" in page
        assert c.get("/admin/finanzen/konto/DE00000").status_code == 404
        csv = c.get("/admin/finanzen/umsaetze.csv").text
        assert "'=Shop & Co" in csv and "-20,50" in csv  # Formelzeichen entschärft
        r = c.get("/admin/finanzen/zahlung?name=Shop&betrag=20,50&iban=" + shop).text
        assert 'value="20,50"' in r and "=Shop &amp; Co" in r  # Vorbelegung und bisherige Empfänger
        # ältere Umsätze der Finanzplanung einmalig übernehmen, ohne Dubletten
        with SessionLocal() as s:
            save_settings(s, {"acct_backfill": ""})
            s.add(FinTxn(account_iban=giro, booking_date=d, amount=-20.5, name="Shop", purpose="Rechnung-7", digest="alt1"))
            s.add(FinTxn(account_iban=giro, booking_date=date(2020, 1, 2), amount=-5.0, name="Alt", purpose="ALT", digest="alt2"))
            s.commit()
            assert konten.backfill(s) == 1 and konten.backfill(s) == 0
        assert "Alt" in c.get(f"/admin/finanzen/konto/{giro}?tage=2020-01").text


def test_overview_todos():
    with TestClient(app) as c:
        with SessionLocal() as s:
            from app.db import BankAccess
            s.add(BankAccess(name="Musterbank", accounts=[{"iban": "DE89370400440532013000"}], last_error="PIN gesperrt"))
            s.commit()
        page = c.get("/admin/finanzen").text
        assert "Musterbank: Abruf fehlgeschlagen" in page and "PIN gesperrt" in page
        assert c.get("/admin/finanzen/freigabe", follow_redirects=False).headers["location"].startswith("/admin/finanzen?msg=")


def test_expected_transfer_shows_account_and_can_be_dismissed():
    from app import konten
    from app.db import BankAccess

    save = "DE75512108001245126199"
    with TestClient(app) as c:
        with SessionLocal() as s:
            s.query(FinTxn).delete()
            b = s.query(Building).first()
            b.account_name, b.account_iban, b.reserve_iban = "Max Beispiel", GIRO, RESERVE
            s.add(BankAccess(name="Bank", accounts=[{"iban": GIRO, "alias": "Haushalt"}, {"iban": save, "alias": "Tagesgeld"}]))
            save_settings(s, {"fin_cycle": "monat", "fin_iban": GIRO})
            for m in (8, 9, 10):
                s.add(FinTxn(account_iban=GIRO, booking_date=date(2026, m, 18), amount=-1000.0, name="Max Beispiel", iban=save, digest=f"u{m}"))
                s.add(FinTxn(account_iban=GIRO, booking_date=date(2026, m, 20), amount=-20.0, name="Verein", purpose="BEITRAG", digest=f"v{m}"))
            s.commit()
            konten.invalidate()
            exp = lambda d: {e["name"]: e["amount"] for e in d["expected"]}  # noqa: E731
            d = finance.overview(s, date(2026, 11, 12))
            assert exp(d) == {"Umbuchung auf Tagesgeld": -1000.0, "Verein": -20.0}
            e = next(x for x in d["expected"] if x["amount"] == -1000)
            assert [t.booking_date.month for t in e["last"]] == [10, 9, 8]
            save_settings(s, {"fin_not_expected": finance.json.dumps([e["key"]])})
            s.commit()
            d = finance.overview(s, date(2026, 11, 12))
            assert exp(d) == {"Verein": -20.0} and [h["key"] for h in d["hidden"]] == [e["key"]] and d["exp_out"] == -20
        assert "wieder erwartet" in c.post("/admin/finanzen/erwartet", data={"key": e["key"], "action": "show"}).text
        with SessionLocal() as s:
            assert finance.not_expected(s) == set()
        assert "nicht gefunden" in c.post("/admin/finanzen/erwartet", data={"key": "quatsch"}).text


def test_parse_euro():
    for text, want in (("1.000", 1000), ("-1000", 1000), ("1.000,50 €", 1000.5), ("100", 100), ("99,9", 99.9), ("12.5", 12.5), ("", 0), ("abc", 0), (None, 0)):
        assert finance.parse_euro(text) == want, text


def test_dispo_is_a_warning_not_available_money(monkeypatch):
    from app import notify
    from app.db import FinBalance

    today = date(2026, 11, 12)
    with TestClient(app) as c:
        def setup(balance, dispo):
            with SessionLocal() as s:
                for m in (FinTxn, FinBalance):
                    s.query(m).delete()
                s.query(Building).first().account_iban = GIRO
                save_settings(s, {"fin_cycle": "monat", "fin_iban": GIRO, "fin_buffer": "100", "fin_alerts_sent": "", "fin_dispo": dispo})
                for m in (8, 9, 10):  # Miete am 20. steht im November noch aus
                    s.add(FinTxn(account_iban=GIRO, booking_date=date(2026, m, 20), amount=-500.0, name="Vermieter", purpose="WOHNEN", digest=f"m{m}"))
                s.add(FinTxn(account_iban=GIRO, booking_date=date(2026, 10, 25), amount=600.0, name="Arbeitgeber", purpose="X", digest="g"))
                s.add(FinBalance(account_iban=GIRO, day=today, amount=balance))
                s.commit()
                return finance.overview(s, today)

        for balance, dispo, risk, title in ((700, "1000", "", ""), (550, "1000", "puffer", "wird knapp"), (300, "1000", "dispo", "rutscht in den Dispo"),
                                            (-100, "1000", "dispo", "ist im Dispo"), (-600, "1000", "gesperrt", "Dispo reicht nicht"),
                                            (300, "0", "gesperrt", "rutscht ins Minus"), (-1, "0", "gesperrt", "ist im Minus")):
            d = setup(balance, dispo)
            assert (d["risk"], d["low"], d["room"]) == (risk, balance - 500, balance - 600), balance  # Dispo vergrößert den Spielraum nie
            assert not risk or title in " ".join(finance.risk_text(d)), (balance, finance.risk_text(d))
        d = setup(300, "1000")
        assert [(m["period"].key, m["low"], m["days"]) for m in d["dispo_months"]] == [("2026-11", 300, 0), ("2026-10", -300, 5), ("2026-09", 200, 0), ("2026-08", 700, 0)]
        sent = []
        monkeypatch.setattr(notify, "subs_for_users", lambda *a: ["x"])
        monkeypatch.setattr(notify, "send_to", lambda s, subs, msg, *a: sent.append(msg["title"]) or (1, []))
        with SessionLocal() as s:
            assert finance.budget_alerts(s, today) == 1 and finance.budget_alerts(s, today) == 0  # je Stufe einmal
        assert sent == ["Hauptkonto rutscht in den Dispo"]
        c.post("/admin/finanzen/settings", data={"fin_cycle": "monat", "fin_day": "25", "fin_buffer": "1.000,00", "fin_dispo": "1.500"})
        with SessionLocal() as s:
            assert (get_settings(s)["fin_buffer"], get_settings(s)["fin_dispo"]) == ("1000.00", "1500.00")
        page = c.get("/admin/finanzen/budget").text
        assert "Ohne Dispo auskommen" in page and "1.500,00 €" in page and 'value="1500.00"' in c.get("/admin/finanzen/einstellungen").text
