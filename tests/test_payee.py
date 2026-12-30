"""PayPal & Co.: Händler aus dem Verwendungszweck."""

from datetime import date
from types import SimpleNamespace as T

import pytest
from fastapi.testclient import TestClient

from app import finance, learn, payee
from app.db import FinCategory, FinTxn, SessionLocal, save_settings
from app.main import app
from tests.test_reserves import GIRO

PP = "PayPal Europe S.a.r.l. et Cie S.C.A"


@pytest.mark.parametrize("purpose,want", [
    ("1048261234567/. Spotify AB, Ihr Einkauf bei Spotify AB", "Spotify AB"),
    ("PP.1234.PP . SPOTIFY, Ihr Einkauf bei SPOTIFY", "SPOTIFY"),
    ("1048261234567/PP.1234.PP/. Spotify AB, Ihr Eink auf b ei Spotify AB EREF: 1048 MREF: X", "Spotify AB"),
    ("1048261234567 PP Spotify AB, Ihr Einkauf bei", "Spotify AB"),
    ("Ihr Einkauf bei Booking.com B.V., Artikel-12345678", "Booking.com B.V"),
    ("1048261234567 ABBUCHUNG", ""), ("", ""),
])
def test_merchant(purpose, want):
    assert payee.merchant(T(name=PP, purpose=purpose)) == want
    assert payee.merchant(T(name="REWE Markt", purpose=purpose)) == ""


def test_paypal_goes_to_merchant_category():
    with TestClient(app) as c:
        with SessionLocal() as s:
            finance.seed(s)
            save_settings(s, {"fin_iban": GIRO, "fin_cycle": "monat"})
            rows = {}

            def add(key, m, amount, purpose, name=PP):
                t = FinTxn(account_iban=GIRO, booking_date=date(2026, m, 5), amount=amount, name=name, purpose=purpose,
                           iban="LU89751000135104200E", digest=f"{key}{m}")
                s.add(t)
                s.flush()
                rows[key] = t.id

            for m in (8, 9, 10, 11):
                add("spotify", m, -10.99, "104826123/. Spotify AB, Ihr Einkauf bei Spotify AB")
                add("shop", m, -20.0 * m, "104826124/. Lampenwelt GmbH, Ihr Einkauf bei Lampenwelt GmbH")
            add("split", 11, -10.99, "104826125/. Spot ify AB")
            add("plain", 11, -5, "104826126 ABBUCHUNG")
            add("direct", 11, -10.99, "Abo", "Spotify AB")
            s.commit()
            cat = lambda k: finance.Matcher(s).category(s.get(FinTxn, rows[k])).name  # noqa: E731
            abo = "Abos & Mitgliedschaften"
            assert [cat(k) for k in ("spotify", "split", "direct", "shop", "plain")] == [abo, abo, abo, "Online-Shopping", "Online-Shopping"]
            # Abo wird als wiederkehrend erkannt, trotz anderer PayPal-Zahlungen
            exp = [r for r in finance.recurring(s.query(FinTxn).all(), finance.Matcher(s), date(2026, 12, 1))]
            assert [(r["name"], r["amount"]) for r in exp] == [("Spotify AB (PayPal)", -10.99)]
            haus = s.query(FinCategory).filter(FinCategory.name == "Haus & Garten").one().id
            kinder = s.query(FinCategory).filter(FinCategory.name == "Kinder").one().id
            r = finance.month_report(s, "2026-11", date(2026, 11, 20))
            shops = {p["name"] for x in r["rows"] for p in x["payees"]}
            assert {"Spotify AB (PayPal)", "Lampenwelt GmbH (PayPal)"} <= shops
            assert not any("LAMPEN" in g["key"] for g in learn.candidates(s, finance.Matcher(s))[0])
        page = c.get("/admin/finanzen/umsaetze?tage=0").text
        # „Künftig immer“ merkt sich den Händler, nicht PayPal
        r = c.post(f"/admin/finanzen/txn/{rows['shop']}", data={"category": haus, "remember": "1", "back": "/admin/finanzen/budget"})
        assert "Regel „LAMPENWELT GMBH“ gemerkt" in r.text and page
        with SessionLocal() as s:
            m = finance.Matcher(s)
            got = {t.digest: m.category(t).name for t in s.query(FinTxn)}
            assert {got[f"shop{i}"] for i in (8, 9, 10, 11)} == {"Haus & Garten"}
            assert got["plain11"] == "Online-Shopping" and got["spotify11"] == abo
        # umentscheiden: die letzte Zuordnung gilt
        c.post(f"/admin/finanzen/txn/{rows['shop']}", data={"category": kinder, "remember": "1", "back": "/admin/finanzen/budget"})
        with SessionLocal() as s:
            assert finance.Matcher(s).category(s.get(FinTxn, rows["shop"])).name == "Kinder"
            assert "LAMPENWELT" not in s.get(FinCategory, haus).rules and "HORNBACH" in s.get(FinCategory, haus).rules
