"""Geldeingänge mit Ausgaben gegenrechnen."""

from datetime import date

from fastapi.testclient import TestClient

from app import finance, konten, offsets
from app.db import AccountTxn, Building, FinCategory, FinOffset, FinTxn, SessionLocal, save_settings
from app.main import app
from tests.test_reserves import GIRO, RESERVE

TODAY = date(2026, 12, 15)


def test_offset_counts_in_budget_and_month():
    with TestClient(app) as c:
        with SessionLocal() as s:
            for m in (FinTxn, AccountTxn, FinOffset):
                s.query(m).delete()
            b = s.query(Building).first()
            b.account_iban, b.reserve_iban = GIRO, RESERVE
            save_settings(s, {"fin_cycle": "gehalt", "fin_day": "25", "fin_iban": GIRO})
            finance.seed(s)
            shop = s.query(FinCategory).filter(FinCategory.name == "Online-Shopping").one()
            shop.budget, sid = 250, shop.id
            ids = {}
            for key, day, amount, name in (("a", 1, -300, "PayPal Europe"), ("b", 2, -100, "PayPal Europe"), ("c", 3, -200, "PayPal Europe"),
                                           ("in", 10, 500, "Erika Beispiel"), ("in2", 11, 80, "Max Beispiel")):
                f = FinTxn(account_iban=GIRO, booking_date=date(2026, 12, day), amount=amount, name=name, purpose=key, digest=f"o{key}")
                s.add_all([f, AccountTxn(account_iban=GIRO, booking_date=f.booking_date, amount=amount, name=name, purpose=key, digest=f.digest)])
                s.flush()
                ids[key] = f.id
            p = FinTxn(account_iban=GIRO, booking_date=TODAY, amount=-50, name="PayPal Europe", digest="op", pending=True)
            s.add(p)
            s.commit()
            pend = p.id
            used = lambda: next(x["used"] for x in finance.overview(s, TODAY)["budgets"] if x["cat"].id == sid)  # noqa: E731
            assert used() == 650
        url = f"/admin/finanzen/gegenrechnen/{ids['in']}"
        page = c.get(url + "?back=/admin/finanzen/monat").text
        assert page.count('name="pick"') == 3 and "Erika Beispiel" in page  # Vorgemerktes wird nicht angeboten
        # 300 + 100 + 200 = 600 passen nicht in 500
        pick = {"pick": [str(ids[k]) for k in "abc"], f"betrag_{ids['a']}": "300", f"betrag_{ids['b']}": "100,00", "back": "/admin/finanzen/monat"}
        assert "Zu viel verteilt: 600,00 € von 500,00 €" in c.post(url, data={**pick, f"betrag_{ids['c']}": "200"}).text
        assert "möglich sind" in c.post(url, data={"pick": str(ids["a"]), f"betrag_{ids['a']}": "300,01"}).text
        assert "nicht gegenrechnen" in c.post(url, data={"pick": str(ids["in2"]), f"betrag_{ids['in2']}": "10"}).text
        assert "nicht gegenrechnen" in c.post(url, data={"pick": str(pend), f"betrag_{pend}": "10"}).text
        with SessionLocal() as s:
            assert s.query(FinOffset).count() == 0
        # letzte Position nur teilweise
        r = c.post(url, data={**pick, f"betrag_{ids['c']}": "100"}, follow_redirects=False)
        assert r.headers["location"].startswith("/admin/finanzen/monat?msg=500")
        with SessionLocal() as s:
            used = next(x["used"] for x in finance.overview(s, TODAY)["budgets"] if x["cat"].id == sid)
            assert used == 150  # 100 offen + 50 vorgemerkt
            m = finance.month_report(s, "", TODAY)
            row = next(x for x in m["rows"] if x["cat"] and x["cat"].id == sid)
            assert row["used"] == 150 and row["payees"][0]["off"] == 500 and m["offset"] == {"aus": 500, "ein": 500}
            assert m["sum"]["ein"] == 80 and [p["name"] for p in m["income"]] == ["Max Beispiel"]
            assert [x["net"] for x in m["big"]] == [-100, -50]
            rows = {r["t"].purpose: r for r in konten.txn_rows(s, GIRO)}
            assert rows["in"]["done"] and rows["a"]["done"] and not rows["c"]["done"] and len(rows["in"]["links"]) == 3
            assert [r["t"].purpose for r in konten.txn_rows(s, GIRO, art="offen")] == ["in2"]
        # von der Ausgabe aus: Rest mit anderem Eingang, bestehende Verrechnung bleibt
        page = c.get(f"/admin/finanzen/gegenrechnen/{ids['c']}").text
        assert page.count('name="pick"') == 2 and page.count('" checked>') == 1
        c.post(f"/admin/finanzen/gegenrechnen/{ids['c']}", data={"pick": [str(ids["in"]), str(ids["in2"])], f"betrag_{ids['in']}": "100", f"betrag_{ids['in2']}": "80"})
        with SessionLocal() as s:
            assert offsets.net(s.get(FinTxn, ids["c"]), offsets.nets(s)) == -20
            assert offsets.net(s.get(FinTxn, ids["in"]), offsets.nets(s)) == 0
        html = c.get(f"/admin/finanzen/konto/{GIRO}?tage=0").text
        assert "Gegenrechnung ändern" in html and "davon gegengerechnet" in html
        # wieder lösen; fremde Rücksprungziele werden ignoriert
        r = c.post(url, data={"back": "https://evil.example/"}, follow_redirects=False)
        assert r.headers["location"].startswith("/admin/finanzen/umsaetze?msg=Gegenrechnung")
        with SessionLocal() as s:
            assert s.query(FinOffset).count() == 1
        assert c.get("/admin/finanzen/gegenrechnen/999999").status_code == 404


def test_transfer_from_own_account_covers_expense():
    """Küchengeräte aus der Rücklage bezahlt: Umbuchung aufs Hauptkonto deckt die Ausgabe."""
    with TestClient(app) as c:
        with SessionLocal() as s:
            for m in (FinTxn, AccountTxn, FinOffset):
                s.query(m).delete()
            b = s.query(Building).first()
            b.account_iban, b.reserve_iban = GIRO, RESERVE
            save_settings(s, {"fin_cycle": "gehalt", "fin_day": "25", "fin_iban": GIRO})
            finance.seed(s)
            shop = s.query(FinCategory).filter(FinCategory.name == "Online-Shopping").one()
            shop.budget, sid = 250, shop.id
            ids = {}
            for key, d, amount, name, iban, pend in (
                    ("buy", date(2026, 12, 10), -900, "Amazon", "", False), ("loan", date(2026, 12, 30), 1000, "Timo Muster", RESERVE, False),
                    ("save", date(2026, 12, 12), -200, "Timo Muster", RESERVE, False), ("soon", date(2026, 12, 30), 77, "Timo Muster", RESERVE, True)):
                f = FinTxn(account_iban=GIRO, booking_date=d, amount=amount, name=name, iban=iban, purpose=key, digest=f"u{key}", pending=pend)
                s.add_all([f, AccountTxn(account_iban=GIRO, booking_date=d, amount=amount, name=name, iban=iban, purpose=key, digest=f.digest, pending=pend)])
                if iban:  # andere Seite der Umbuchung
                    s.add(AccountTxn(account_iban=RESERVE, booking_date=d, amount=-amount, name=name, iban=GIRO, purpose=key, digest=f"r{key}", pending=pend))
                s.flush()
                ids[key] = f.id
            s.commit()
        url = "/admin/finanzen/gegenrechnen/"
        page = c.get(f"{url}{ids['buy']}").text
        assert page.count('name="pick"') == 1 and f'value="{ids["loan"]}"' in page and "Umbuchung</span>" in page
        assert "Noch vorgemerkt" in page and "77,00" in page
        page = c.get(f"{url}{ids['loan']}").text  # Umbuchung in die Rücklage ist keine Ausgabe
        assert page.count('name="pick"') == 1 and f'value="{ids["buy"]}"' in page
        assert "zählen nicht als Ausgabe" in c.post(f"{url}{ids['loan']}", data={"pick": str(ids["save"]), f"betrag_{ids['save']}": "200"}).text
        # in „Alle Konten“ steht nur der Abgang vom Rücklagenkonto, gegenrechnen geht trotzdem
        html = c.get("/admin/finanzen/umsaetze?tage=0").text
        assert f"{url}{ids['loan']}?" in html and f"{url}{ids['save']}?" not in html and f"{url}{ids['soon']}?" not in html
        c.post(f"{url}{ids['loan']}", data={"pick": str(ids["buy"]), f"betrag_{ids['buy']}": "900"})
        with SessionLocal() as s:
            m = finance.month_report(s, "", date(2026, 12, 20))  # Kauf im Finanzmonat davor
            assert next(x for x in m["rows"] if x["cat"] and x["cat"].id == sid)["used"] == 0
            assert m["sum"]["ein"] == 0 and m["sum"]["um"] == -200
            m = finance.month_report(s, "", date(2026, 12, 31))
            assert m["sum"]["ein"] == 0 and m["sum"]["um"] == 177  # 100 nicht verteilt + 77 vorgemerkt
            rows = {(r["iban"], r["t"].purpose): r for r in konten.txn_rows(s)}
            r = rows[(RESERVE, "loan")]
            assert r["off"] == 900 and not r["done"] and [x["t"].purpose for x in r["links"]] == ["buy"]
            assert rows[(GIRO, "buy")]["done"] and rows[(GIRO, "buy")]["links"][0]["own"]
            t = konten.sums(list(rows.values()), False)
            assert t["n"] == 4 and t["aus"] == -900 and t["off_aus"] == 900 and t["off_ein"] == 0
        assert "Umbuchung von" in c.get("/admin/finanzen/umsaetze?tage=0").text
