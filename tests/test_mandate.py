"""Lastschriftmandate erkennen, benennen und zuordnen."""

import re
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import bankimport, check, finance, konten, mandate
from app.db import AccountTxn, Building, FinCategory, FinTxn, Mandate, SessionLocal, save_settings
from app.main import app
from tests.test_reserves import GIRO, camt

DAY = (date.today() - timedelta(days=2)).isoformat()
SHOP = "Versandhaus Beispiel"


def _file(rows, mandates=True, version="052.001.08"):
    """camt mit Lastschriften: (Betrag, Zweck, Mandat)."""
    xml = camt(GIRO, [{"amount": a, "name": SHOP, "purpose": p, "date": DAY, "other": "DE02120300000000202051"} for a, p, _ in rows]).decode()
    xml = xml.replace("052.001.08", version)
    if mandates:
        for _, _, ref in rows:
            xml = xml.replace("<Refs><Prtry>", f"<Refs><MndtId>{ref}</MndtId><Prtry>", 1)
        ident = "<Id><PrvtId><Othr><Id>DE98ZZZ09999999999</Id></Othr></PrvtId></Id>"
        xml = xml.replace(f"<Cdtr><Pty><Nm>{SHOP}</Nm></Pty>", f"<Cdtr><Pty><Nm>{SHOP}</Nm>{ident}</Pty>")
    return bankimport.parse_camt(xml.encode())


ROWS = [(-20.0, "BESTELLUNG A", "M-001"), (-35.0, "BESTELLUNG B", "M-002"), (-5.0, "BESTELLUNG C", "M-001")]


def _load(txns):
    with SessionLocal() as s:
        for m in (AccountTxn, FinTxn, Mandate):
            s.query(m).delete()
        s.query(Building).first().account_iban = GIRO
        save_settings(s, {"fin_iban": GIRO})
        finance.seed(s)
        konten.store(s, txns)
        finance.ingest(s, txns, [])
        s.commit()


def test_parse_mandate_from_camt_and_csv():
    t = _file(ROWS)[0]
    assert (t.mandate, t.creditor) == ("M-001", "DE98ZZZ09999999999")
    assert t.digest == _file(ROWS, mandates=False)[0].digest  # sonst käme jeder alte Umsatz doppelt
    csv = ("Auftragskonto;Buchungstag;Betrag;Verwendungszweck;Beguenstigter/Zahlungspflichtiger;Glaeubiger ID;Mandatsreferenz\n"
           f"{GIRO};29.12.26;-9,99;ABO;{SHOP};DE98ZZZ09999999999;M 003\n")
    t = bankimport.parse_csv(csv.encode())[0]
    assert (t.mandate, t.creditor) == ("M 003", "DE98ZZZ09999999999")


def test_name_two_accounts_at_one_shop():
    with TestClient(app) as c:
        _load(_file(ROWS))
        page = c.get("/admin/finanzen/lastschriften").text
        assert page.count("Mandat M-00") == 2 and "Mit Namen" not in page
        assert "Noch ohne Namen (1)" in page and "nur einmal benutzt (1)" in page
        with SessionLocal() as s:
            ids = {m.ref: m.id for m in s.query(Mandate)}
            cat = {k.name: k.id for k in s.query(FinCategory)}
        c.post(f"/admin/finanzen/lastschriften/{ids['M-001']}", data={"name": " Erika ", "category": str(cat["Kinder"])})
        c.post(f"/admin/finanzen/lastschriften/{ids['M-002']}", data={"name": "Max", "category": str(cat["Gehalt"])})  # Einnahme passt nicht
        page = c.get("/admin/finanzen/lastschriften").text  # Benannte stehen gruppiert für sich
        assert "Noch ohne Namen" not in page and "nur einmal benutzt" not in page
        assert re.search(r"<b>Erika</b> <span[^>]*>1 Mandat, -25,00 € in 12 Monaten", page) and page.index("<b>Erika</b>") < page.index("<b>Max</b>")
        page = c.get("/admin/finanzen/umsaetze").text
        assert page.count(f"<b>{SHOP} · Erika</b>") == 2 and page.count(f"<b>{SHOP} · Max</b>") == 1
        assert c.get("/admin/finanzen/umsaetze?q=erika").text.count('<details class="tx"') == 2
        with SessionLocal() as s:
            m = finance.Matcher(s)
            got = {t.purpose[-1]: (k.name if (k := m.category(t)) else None) for t in s.query(FinTxn)}
            assert got["A"] == got["C"] == "Kinder" and got["B"] != "Kinder"
            assert s.query(Mandate).filter(Mandate.ref == "M-002").one().category_id is None
            s.query(FinTxn).filter(FinTxn.purpose == "BESTELLUNG A").one().category_id = cat["Lebensmittel"]  # von Hand geht vor
            s.commit()
            assert finance.Matcher(s).category(s.query(FinTxn).filter(FinTxn.purpose == "BESTELLUNG A").one()).name == "Lebensmittel"
            rows = finance.month_report(s, today=date.fromisoformat(DAY))["rows"]
        got = sorted((p["name"], p["sum"]) for r in rows for p in r["payees"])
        assert got == [(f"{SHOP} · Erika", -20.0), (f"{SHOP} · Erika", -5.0), (f"{SHOP} · Max", -35.0)]
        assert c.post("/admin/finanzen/lastschriften/99999", data={"name": "x"}).status_code == 404


def test_mandate_is_added_to_stored_transactions_without_duplicates():
    with TestClient(app):
        _load(_file(ROWS, mandates=False))
        for txns in (_file(ROWS), _file(ROWS, version="053.001.02"), _file(ROWS)):  # gleicher Abruf, andere Quelle, nochmal
            for t in txns if txns[0].source.startswith("camt.053") else []:
                t.ref = "X" + t.ref  # andere Bankreferenz → anderer Fingerabdruck
            with SessionLocal() as s:
                konten.store(s, txns)
                assert sorted(t.mandate for t in s.query(AccountTxn)) == ["M-001", "M-001", "M-002"]
                assert s.query(Mandate).count() == 2
        with SessionLocal() as s:  # zwei echte gleiche Buchungen aus einer Quelle bleiben zwei
            konten.store(s, _file([ROWS[0], ROWS[0]], version="054.001.08"))
            assert s.query(AccountTxn).filter(AccountTxn.purpose == "BESTELLUNG A").count() == 2


def test_navigation_links():
    with TestClient(app) as c:
        page = c.get("/admin/finanzen/umsaetze").text
        for p in ("kommentare", "lastschriften"):
            assert re.search(rf'href="/admin/finanzen/{p}"', page) and c.get(f"/admin/finanzen/{p}").status_code == 200


def test_card_number_from_purpose():
    for text, no in (("2026-12-29T14:33 Debitk.1 2028-12", "1"), ("KFN 2 VJ 2812", "2"), ("Folgenr. 001 Verfalld. 1228", "1"),
                     ("GA NR00002317 BLZ79050000 0 30.12/13.40UHR", "0"), ("Debitk. Wertstoffhof", ""), ("RECHNUNG 4711", "")):
        assert mandate.card_no(text) == no, text


def test_cards_are_named_per_account_and_reported_without_details():
    with TestClient(app) as c:
        _load([])
        with SessionLocal() as s:
            mk = lambda p, a, info="KARTENZAHLUNG": bankimport.Txn(GIRO, date.fromisoformat(DAY), a, p, "Bäckerei Geheim", info=info)  # noqa: E731
            txns = [mk("2026-12-29T14:33 Debitk.0 2028-12", -4.0), mk("2026-12-29T15:01 Debitk.1 2028-12", -6.0), mk("Einkauf Geheim 77 UHR", -8.0)]
            konten.store(s, txns)
            finance.ingest(s, txns, [])
            s.commit()
            ids = {m.card: m.id for m in s.query(Mandate)}
            assert set(ids) == {"Karte 0", "Karte 1"}
        c.post(f"/admin/finanzen/lastschriften/{ids['Karte 1']}", data={"name": "Erika", "category": "1"})
        page = c.get(f"/admin/finanzen/konto/{GIRO}?q=karte+erika").text
        assert page.count('<details class="tx"') == 1 and "Karte Erika</span>" in page and "Bäckerei Geheim ·" not in page
        page = c.get("/admin/finanzen/lastschriften").text
        assert "Karte 1 · Erika" in page and "wer die Karte nutzt" in page and "Mit Namen" not in page
        with SessionLocal() as s:
            assert s.get(Mandate, ids["Karte 1"]).category_id is None
            got = check.cards(s)
        assert [(x["nr"], x["anzahl"]) for x in got["erkannt"]] == [("0", 1), ("1", 1)]
        assert got["muster"] == [{"text": "x x 99 UHR", "anzahl": 1}] and "Geheim" not in str(got).title()


def test_filter_by_card():
    with TestClient(app) as c:
        _load([])
        with SessionLocal() as s:
            mk = lambda no, a: bankimport.Txn(GIRO, date.fromisoformat(DAY), a, f"Debitk.{no} 2028-12", f"Laden {no}", info="KARTENZAHLUNG")  # noqa: E731
            konten.store(s, [mk(1, -1.0), mk(2, -2.0), mk(3, -3.0), bankimport.Txn(GIRO, date.fromisoformat(DAY), -4.0, "MIETE", "Vermieter"),
                             bankimport.Txn(GIRO, date.fromisoformat(DAY), -5.0, "EINKAUF", "Laden ohne Nummer", info="Kartenzahlung")])
            ids = {m.card[6:]: m.id for m in s.query(Mandate)}
        shown = lambda q, base="umsaetze": sorted(re.findall(r"<b>(Laden \w+(?: Nummer)?|Vermieter)</b>\s*<span class=\"tx-sub", c.get(f"/admin/finanzen/{base}?{q}").text))  # noqa: E731
        assert len(shown("")) == 5 and shown("karte=ec") == ["Laden 1", "Laden 2", "Laden 3", "Laden ohne Nummer"]
        assert shown(f"karte={ids['2']}") == ["Laden 2"]
        for n in "13":  # zwei Karten derselben Person: ein Eintrag im Filter
            c.post(f"/admin/finanzen/lastschriften/{ids[n]}", data={"name": "Erika"})
        page = c.get(f"/admin/finanzen/umsaetze?karte={ids['1']}").text
        assert f'value="{ids["1"]}" data-one checked> Karte Erika (1, 3)</label>' in page and page.count("> Karte Erika (") == 1
        assert shown(f"karte={ids['1']}") == ["Laden 1", "Laden 3"] == shown(f"karte={ids['1']}&art=aus", f"konto/{GIRO}")
        assert page.count('class="tx-ic is-ec"') == 2 and f"karte={ids['1']}" in page.split("umsaetze.csv?")[1][:80]
        link = re.findall(rf'href="(/admin/finanzen/konto/{GIRO}[^"]*)"', c.get("/admin/finanzen/lastschriften").text)
        assert sorted(c.get(x.replace("&amp;", "&")).text.count('<details class="tx"') for x in link) == [1, 1, 1]  # je Karte einzeln
        csv = c.get(f"/admin/finanzen/umsaetze.csv?karte={ids['2']}").text
        assert "Laden 2" in csv and "Laden 1" not in csv
        assert len(shown("karte=99999")) == len(shown("karte=x")) == 5  # unbekannte Karte: ungefiltert


def test_multi_filter():
    from app.db import FinCategory

    save = "DE75512108001245126199"
    with TestClient(app) as c:
        _load([])
        d = date.fromisoformat(DAY)
        with SessionLocal() as s:
            own = s.query(Building).first()
            old, own.reserve_iban = own.reserve_iban, save
            T = bankimport.Txn
            konten.store(s, [T(GIRO, d, -1.0, "Debitk.1 2028-12", "Laden Eins", info="KARTENZAHLUNG"), T(GIRO, d, -20.0, "Debitk.2 2028-12", "Laden Zwei", info="KARTENZAHLUNG"),
                             T(GIRO, d, -30.0, "1048/. Spotify AB, Ihr Einkauf bei Spotify AB", "PayPal Europe", info="LASTSCHRIFT"),
                             T(GIRO, d, -40.0, "Beitrag", "Verein", info="FOLGELASTSCHRIFT"), T(GIRO, d, -50.0, "Miete", "Vermieter", info="Dauerauftrag"),
                             T(GIRO, d, 600.0, "Lohn", "Arbeitgeber", info="GEHALT"), T(GIRO, d, -70.0, "Sparen", "Max", iban=save), T(GIRO, d, -8.0, "Entgelt", "", info="ABSCHLUSS")])
            ids = {m.card[6:]: m.id for m in s.query(Mandate)}
            konten.invalidate()
            s.commit()
        try:
            def got(q, base="umsaetze"):
                r = c.get(f"/admin/finanzen/{base}?{q}")
                assert r.status_code == 200
                return sorted(abs(float(x.replace(".", "").replace(",", "."))) for x in re.findall(r'class="tx-amt[^"]*">\+?(-?[\d.,]+)', r.text))

            assert got("karte=ohne-ec") == [8, 30, 40, 50, 70, 600] and got("karte=ec") == [1, 20]
            for k, want in (("lastschrift", 40), ("dienst", 30), ("ueberweisung", 50), ("eingang", 600), ("umbuchung", 70), ("sonst", 8)):
                assert got(f"karte={k}") == [want], k
            assert got(f"karte={ids['1']}&karte=lastschrift") == [1, 40]
            assert got("von=20&bis=50") == [20, 30, 40, 50] == got("von=50&bis=20,00") and got("karte=ohne-ec&von=50,00&art=aus&kat=&nur=") == [50]
            assert got("nur=notiz") == [] and got("kat=x&karte=quatsch&von=abc") == got("")  # Unbekanntes filtert nicht
            page = c.get(f"/admin/finanzen/umsaetze?karte=ohne-ec&von=20").text
            assert "Alles außer Karten ✕" in page and "ab 20 € ✕" in page and page.count("karte=ohne-ec") >= 2
            assert 'value="lastschrift" checked' in page and 'data-all >' in page
            csv = c.get("/admin/finanzen/umsaetze.csv?karte=ohne-ec&von=20").text
            assert "Vermieter" in csv and "Laden" not in csv and "Entgelt" not in csv
            with SessionLocal() as s:
                a, b = [x.id for x in s.query(FinCategory).limit(2)]
            page = c.get(f"/admin/finanzen/konto/{GIRO}?kat={a}&kat={b}").text
            assert f"kat={a}&amp;kat={b}" in page and "Alle Filter entfernen" in page
        finally:
            with SessionLocal() as s:
                s.query(Building).first().reserve_iban = old
                s.commit()
            konten.invalidate()


def test_own_transfers_of_a_day_are_bundled():
    save = "DE75512108001245126199"
    with TestClient(app) as c:
        _load([])
        d = date.fromisoformat(DAY)
        with SessionLocal() as s:
            b = s.query(Building).first()
            old, b.reserve_iban = b.reserve_iban, save
            T = bankimport.Txn
            konten.store(s, [T(GIRO, d, -115.0, "RUECKLAGE VERSICHERUNG", "Max", iban=save), T(GIRO, d, -2.0, "Kaffee", "Laden"), T(GIRO, d, -7.0, "RUECKLAGE GRUNDSTEUER", "Max", iban=save),
                             T(GIRO, d, -9.5, "RUECKLAGE KAMIN", "Max", iban=save), T(GIRO, d, 50.0, "ZURUECK", "Max", iban=save),
                             T(GIRO, d - timedelta(days=1), -3.0, "A", "Max", iban=save), T(GIRO, d - timedelta(days=1), -4.0, "B", "Max", iban=save)])
            konten.invalidate()
            s.commit()
            rows = konten.txn_rows(s)
            groups = konten.by_day(rows)
            assert [len(x) for _, x in groups] == [5, 2] and sum("bundle" in r for _, x in groups for r in x) == 1  # zwei am Vortag bleiben einzeln
            i = next(i for i, r in enumerate(groups[0][1]) if "bundle" in r)
            part = groups[0][1][i:i + 3]
            assert part[0]["bundle"]["sum"] == -131.5 and part[0]["bundle"]["n"] == 3 and part[2]["bundle_end"] and all(r["internal"] for r in part)
            assert [len(x) for _, x in konten.first_lines(groups, 3)] == [5] and [len(x) for _, x in konten.first_lines(groups, 4)] == [5, 1]
            assert konten.whole_days(rows, 1) == 5 and konten.whole_days(rows, 5) == 5 and konten.whole_days(rows, 6) == 7 and konten.whole_days([], 150) == 0
            tid = part[1]["t"].id
        try:
            page = c.get(f"/admin/finanzen/konto/{GIRO}").text
            assert page.count('<details class="tx-bundle">') == 1 and "3 Umbuchungen" in page and "-131,50 €" in page and page.count('<details class="tx"') == 7
            assert page.count("<details") == page.count("</details>")
            assert '<details class="tx-bundle" open>' in c.get(f"/admin/finanzen/konto/{GIRO}?q=ruecklage").text
            c.post(f"/admin/finanzen/kommentar/{tid}", data={"text": "wichtig", "row": str(tid), "back": "/admin/finanzen/umsaetze"})
            assert "tx-bundle" not in c.get("/admin/finanzen/kommentare").text and "3 Umbuchungen" in c.get("/admin/finanzen").text
        finally:
            with SessionLocal() as s:
                from app.db import TxnNote

                s.query(TxnNote).delete()
                s.query(Building).first().reserve_iban = old
                s.commit()
            konten.invalidate()
