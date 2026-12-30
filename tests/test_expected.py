"""Regelmäßige Einnahmen in der Vorschau, von Hand markierte Zahlungen."""

from datetime import date
from types import SimpleNamespace as T

import pytest
from fastapi.testclient import TestClient

from app import finance
from app.db import FinBalance, FinTxn, SessionLocal, get_settings, save_settings
from app.main import app
from tests.test_reserves import GIRO

A, B = "DE75512108001245126199", "DE02120300000000202051"
NAME = "Bundesagentur für Arbeit - Familienkasse"


class M:
    def __init__(self, kind="einnahme"):
        self.c = T(kind=kind, name="Kindergeld") if kind else None

    def category(self, t):
        return self.c

    def internal(self, t):
        return False


def find(rows, kind="einnahme", **k):
    tx = [T(booking_date=date(2026, m, 7), amount=a, name=NAME, purpose="KG", iban=i) for m, a, i in rows]
    return [(r["amount"], r["day"]) for r in finance.recurring(tx, M(kind), date(2026, 12, 25), **k)]


@pytest.mark.parametrize("rows,kind,want", [
    ([(9, 518, A), (10, 518, A), (11, 518, A), (12, 518, A)], "einnahme", [(518, 7)]),
    ([(9, 259, A), (10, 259, A), (11, 518, A), (12, 518, A)], "einnahme", [(518, 7)]),  # neuer Betrag
    ([(9, 518, A), (10, 518, A), (11, 518, B), (12, 518, "")], "einnahme", [(518, 7)]),  # IBAN wechselt oder fehlt
    ([(10, 518, A), (11, 518, A), (12, 518, A)], "variabel", [(518, 7)]),  # Ausgabenkategorie „Kinder“
    ([(10, 30, A), (11, 34, A), (12, 38, A)], "variabel", []),  # wechselnde Erstattungen sind keine feste Einnahme
    ([(9, 259, A), (10, 259, A), (12, 518, A)], "einnahme", []),
    ([(9, -40, A), (10, -40, A), (11, -90, A), (12, -90, A)], "fix", []),
    ([(11, 518, A), (12, 518, A)], "einnahme", []),
    ([(10, 518, A), (11, 518, A), (12, 518, A)], "ignorieren", [])])
def test_income_is_recognised(rows, kind, want):
    assert find(rows, kind) == want


def test_manual_mark():
    mark = {A + "+": 518}
    assert find([(12, 518, A)], manual=mark) == [(518, 7)] and find([(12, 90, A), (11, 518, A)], manual=mark) == [(518, 7)]
    assert find([(9, 518, A)], manual=mark) == []  # kommt nicht mehr


def test_mark_in_the_app():
    with TestClient(app) as c:
        with SessionLocal() as s:
            finance.seed(s)
            save_settings(s, {"fin_iban": GIRO, "fin_cycle": "monat", "fin_expected": "{}", "fin_not_expected": "[]"})
            today = date.today()
            last = finance._add_months(today.replace(day=1), -1)
            s.add_all([t := FinTxn(account_iban=GIRO, booking_date=last.replace(day=28), amount=77.0, name="Oma Beispiel", purpose="x", iban=B, digest="exp-1"),
                       FinBalance(account_iban=GIRO, day=last.replace(day=28), amount=500)])
            s.commit()
            tid = t.id
        try:
            has = lambda: "Oma Beispiel" in c.get("/admin/finanzen/budget").text.split('id="erwartet"')[1].split("</table>")[0]  # noqa: E731
            r = c.post("/admin/finanzen/erwartet", data={"txn": tid, "back": "/admin/finanzen/umsaetze"})
            assert "als nächstes am 28." in r.text and "77,00" in r.text and r.url.path == "/admin/finanzen/umsaetze" and has()
            r = c.post("/admin/finanzen/erwartet", data={"key": B + "+"})
            assert "nicht mehr erwartet" in r.text
            with SessionLocal() as s:
                assert get_settings(s)["fin_expected"] == "{}" and not any(e["name"] == "Oma Beispiel" for e in finance.overview(s)["expected"])
            assert "nicht gefunden" in c.post("/admin/finanzen/erwartet", data={"key": "gibt es nicht"}).text
        finally:
            with SessionLocal() as s:
                s.query(FinTxn).filter(FinTxn.digest == "exp-1").delete()
                s.query(FinBalance).filter(FinBalance.account_iban == GIRO).delete()
                s.commit()
