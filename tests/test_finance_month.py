"""Finanzmonat von Gehalt zu Gehalt, Monatsübersicht und Limits."""

from datetime import date

from fastapi.testclient import TestClient

from app import finance, konten
from app.db import Building, FinCategory, FinTxn, SessionLocal, get_settings, save_settings
from app.main import app
from tests.test_reserves import GIRO, RESERVE



def _seed(s):
    s.query(FinTxn).delete()
    b = s.query(Building).first()
    b.account_iban, b.reserve_iban = GIRO, RESERVE
    save_settings(s, {"fin_cycle": "gehalt", "fin_day": "25", "fin_iban": GIRO})
    finance.seed(s)
    rows = []

    def add(day, amount, name, purpose="", iban=""):
        rows.append(FinTxn(account_iban=GIRO, booking_date=date.fromisoformat(day), amount=amount, name=name,
                           purpose=purpose, iban=iban, digest=f"m{len(rows)}"))

    # 25.10. ist Sonntag (Eingang Freitag 23.), 25.12. Feiertag (Eingang 23.)
    for me, wife in (("2026-09-25", "2026-09-28"), ("2026-10-23", "2026-10-27"), ("2026-11-25", "2026-11-27"), ("2026-12-23", "2026-12-28")):
        add(me, 3000, "Arbeitgeber A", "LOHN/GEHALT")
        add(wife, 1500, "Arbeitgeber B", "GEHALT")
    add("2026-10-24", -30, "REWE Markt")   # nach frühem Gehalt → schon November
    add("2026-11-24", -50, "REWE Markt")   # letzter Tag im November
    add("2026-11-30", -100, "REWE Markt")
    add("2026-12-10", -70, "EDEKA Center")
    add("2026-12-12", -20, "REWE Markt")
    add("2026-12-13", 15, "REWE Markt", "Erstattung")
    add("2026-12-01", -850, "Sparkasse", "DARLEHEN 4711")
    add("2026-12-02", -200, "Timo Muster", "RUECKLAGEN", RESERVE)
    add("2026-12-05", -9, "Kiosk Ecke")
    add("2026-12-24", -40, "REWE Markt")   # nach frühem Gehalt → Januar
    s.add_all(rows)
    s.commit()


def test_salary_months():
    with TestClient(app), SessionLocal() as s:
        _seed(s)
        txns = s.query(FinTxn).all()
        ps = {p.key: p for p in finance.periods(s, date(2026, 12, 29), txns, finance.Matcher(s))}
        assert list(ps) == ["2027-01", "2026-12", "2026-11", "2026-10"]
        assert (ps["2027-01"].start, ps["2027-01"].end) == (date(2026, 12, 23), date(2027, 1, 24))
        assert (ps["2026-12"].start, ps["2026-12"].end) == (date(2026, 11, 25), date(2026, 12, 22))
        assert ps["2026-11"].start == date(2026, 10, 23) and ps["2026-12"].label == "Dezember 2026"
        # Gehalt noch nicht da: am 24. läuft der alte Monat, am 25. beginnt der neue trotzdem
        cur = lambda d: finance.periods(s, d, txns, finance.Matcher(s))[0]  # noqa: E731
        assert cur(date(2027, 1, 24)).key == "2027-01" and cur(date(2027, 1, 25)).start == date(2027, 1, 25)
        save_settings(s, {"fin_cycle": "monat"})
        assert cur(date(2026, 12, 29)).start == date(2026, 12, 1) and cur(date(2026, 12, 29)).end == date(2026, 12, 31)
        for day in ("1", "31"):  # Randtage, auch im Februar lückenlos
            save_settings(s, {"fin_cycle": "gehalt", "fin_day": day})
            all_ = finance.periods(s, date(2027, 3, 31), txns, finance.Matcher(s))
            assert all((a.start - b.end).days == 1 for a, b in zip(all_, all_[1:]))
            assert len({p.key for p in all_}) == len(all_)
        save_settings(s, {"fin_day": "25"})
        s.commit()


def test_month_report_and_pages():
    with TestClient(app) as c:
        with SessionLocal() as s:
            _seed(s)
            leb = s.query(FinCategory).filter(FinCategory.name == "Lebensmittel").one()
            leb.budget = 150
            s.commit()
            r = finance.month_report(s, "2026-12", date(2026, 12, 29))
            rows = {x["cat"].name if x["cat"] else "": x for x in r["rows"]}
            assert rows["Lebensmittel"]["used"] == 175 and rows["Lebensmittel"]["prev"] == 80 and rows["Lebensmittel"]["rest"] == -25
            assert [(p["name"], p["sum"], p["n"]) for p in rows["Lebensmittel"]["payees"]] == [("REWE Markt", -105, 3), ("EDEKA Center", -70, 1)]
            assert rows["Kredit & Finanzierung"]["used"] == 850 and rows[""]["used"] == 9 and "Rücklagen (Umbuchung)" not in rows
            assert r["sum"] == {"ein": 4500, "aus": -1034, "um": -200, "rest": 3266}
            assert [x["cat"].name for x in r["over"]] == ["Lebensmittel"] and not r["running"] and r["newer"].key == "2027-01"
            assert finance.month_report(s, "", date(2026, 12, 29))["sum"]["aus"] == -40
        page = c.get("/admin/finanzen/monat?m=2026-12").text
        assert "Dezember 2026" in page and "25.11. bis 22.12.2026" in page and "1 Limit überschritten: Lebensmittel" in page
        assert "tage=2026-11-25_2026-12-22" in page
        assert konten.span("2026-11-25_2026-12-22") == (date(2026, 11, 25), date(2026, 12, 22))
        assert "25.11.2026 bis 22.12.2026" in c.get("/admin/finanzen/umsaetze?tage=2026-11-25_2026-12-22").text
        for bad in ("/admin/finanzen/monat?m=xx", "/admin/finanzen/umsaetze?tage=2026-99-99_2026-01-01"):
            assert c.get(bad).status_code == 200
        assert "Limits speichern" in c.get("/admin/finanzen/limits").text
        c.post("/admin/finanzen/limits", data={f"limit_{leb.id}": "1.200,50"})
        c.post("/admin/finanzen/settings", data={"fin_iban": GIRO, "fin_cycle": "gehalt", "fin_day": "99", "fin_buffer": "100"})
        with SessionLocal() as s:
            assert s.get(FinCategory, leb.id).budget == 1200.5 and get_settings(s)["fin_day"] == "31"


def test_running_month_shows_planned_income():
    with TestClient(app) as c, SessionLocal() as s:
        _seed(s)
        s.add_all([FinTxn(account_iban=GIRO, booking_date=date(2026, m, 7), amount=518, name="Familienkasse", iban="DE91100000000123456789", digest=f"kg{m}") for m in (10, 11, 12)])
        s.add_all([FinTxn(account_iban=GIRO, booking_date=date(2026, m, 3), amount=-40, name="Beispiel Versicherung", digest=f"vs{m}") for m in (10, 11, 12)])
        s.commit()
        today = date(2026, 12, 30)
        r = finance.month_report(s, "", today)
        p = finance.planned(s, r, today)
        assert [(e["name"], e["due"], e["amount"]) for e in p["ein"]] == [("Familienkasse", date(2027, 1, 7), 518)]
        assert p["sum"]["ein"] == 518 and p["sum"]["aus"] == -40 and p["rest"] == round(r["sum"]["rest"] + sum(p["sum"].values()), 2)
        assert finance.planned(s, finance.month_report(s, "2026-12", today), today) is None  # abgeschlossen
        assert c.get("/admin/finanzen/monat").status_code == 200 and "geplant" not in c.get("/admin/finanzen/monat?m=2026-11").text
        s.query(FinTxn).delete()
        s.commit()
