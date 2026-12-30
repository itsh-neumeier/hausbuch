"""Eingereichte Aufträge zählen erst, wenn das Geld auf dem Rücklagenkonto gebucht ist."""
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import notify, reserves
from app.bankimport import Balance, Txn
from app.db import Building, ReserveEntry, ReservePlan, SepaExport, SessionLocal
from app.main import app

GIRO, RESERVE = "DE89370400440532013000", "DE02120300000000202051"


def _txn(d, amount, purpose, e2e=""):
    return Txn(RESERVE, d, amount, purpose, "Timo Muster", GIRO, e2e, "", 0, "", f"{d}{amount}{purpose}", "camt")


def _order(s, bid, refs, when, tag, amount=10.0):
    ex = SepaExport(building_id=bid, kind="in", msg_id=tag, exec_date=when, count=len(refs), total=amount * len(refs),
                    filename=f"{tag}.xml", xml="<x/>", status="done", confirmed_by="FinTS (Test)")
    s.add(ex)
    s.flush()
    for i, ref in enumerate(refs):
        s.add(ReserveEntry(building_id=bid, ref=ref, name=ref, booking_date=when, amount=amount, kind="in", export_id=ex.id,
                           e2e=f"RL{tag}{i}", period=when.strftime("%Y-%m"), note=f"RUECKLAGE {tag} {i}"))
    s.commit()
    return ex.id


def test_orders_count_only_after_arrival(monkeypatch):
    pushed = []
    monkeypatch.setattr(notify, "to_admins", lambda s, key, title, body, **kw: pushed.append((title, body)) or 1)
    today = date.today()
    with TestClient(app) as c:
        with SessionLocal() as s:
            b = s.query(Building).first()
            bid, b.account_iban, b.reserve_iban = b.id, GIRO, RESERVE
            b.account_name = b.reserve_name = "Timo Muster"
            for n in ("Grundsteuer", "Versicherung"):
                s.add(ReservePlan(building_id=bid, name=n, label=n.upper(), annual_amount=120, interval=1,
                                  start=today.strftime("%Y-%m"), funding="sepa", active=True))
            s.commit()
            refs = [f"rp:{p.id}" for p in s.query(ReservePlan)]
            stand = lambda: {r["ref"]: (r["total"], r["transit"]) for r in reserves.balances(s, b)}  # noqa: E731

            # ohne Kontoauszug zählt die bestätigte Ausführung wie bisher
            old = _order(s, bid, refs, today - timedelta(days=90), "ALT")
            assert stand() == {r: (10.0, 0.0) for r in refs}

            # der Auszug beginnt später: ältere Aufträge bleiben gezählt, neue sind unterwegs bzw. nicht angekommen
            late = _order(s, bid, refs, today - timedelta(days=20), "WEG")
            soon = _order(s, bid, refs, today + timedelta(days=5), "NEU")
            msg = reserves.ingest_bank(s, b, [_txn(today - timedelta(days=60), 1.0, "ZINSEN")],
                                       [Balance(RESERVE, today, "CLBD", 21.0)])
            assert "angekommen" not in msg
            assert stand() == {r: (10.0, 20.0) for r in refs}
            state = {t["ex"].id: t["late"] for t in reserves.transit(s, b, match=True)}
            assert state == {late: True, soon: False} and old not in state
            # im laufenden Monat eingereicht → nicht noch einmal vorgeschlagen
            assert not [i for i in reserves.plan_pending(s, b, today=today + timedelta(days=5))
                        if i.month.strftime("%Y-%m") == (today + timedelta(days=5)).strftime("%Y-%m")]
            assert len(pushed) == 1 and "20,00 €" in pushed[0][1]
            reserves.ingest_bank(s, b, [], [])
            assert len(pushed) == 1  # nur einmal melden

        page = c.get("/admin/reserves").text
        assert "nicht auf dem Rücklagenkonto angekommen" in page and page.count("Wurde nicht ausgeführt") == 1
        assert "Geld nicht angekommen" in c.get("/admin/finanzen").text

        with SessionLocal() as s:  # eine von zwei Überweisungen wird gebucht → zählt sofort, ohne Bestätigung
            b = s.get(Building, bid)
            msg = reserves.ingest_bank(s, b, [_txn(today - timedelta(days=1), 10.0, "RUECKLAGE", "RLWEG0")], [])
            assert "1 Buchungen aus eingereichten Aufträgen angekommen" in msg
            t = next(t for t in reserves.transit(s, b) if t["ex"].id == late)
            assert (t["n"], t["of"], t["sum"]) == (1, 2, 10.0)

        # nicht ausgeführt → wieder offen (vorgemerkt), verwerfen gibt die Posten frei
        r = c.post(f"/admin/reserves/export/{soon}/confirm", data={"undo": "1"})
        assert "wieder offen" in r.text
        with SessionLocal() as s:
            assert s.get(SepaExport, soon).status == "open"
            assert sum(r["planned_in"] for r in reserves.balances(s, s.get(Building, bid))) == 20
        # von Hand als angekommen bestätigen
        r = c.post(f"/admin/reserves/export/{late}/confirm", data={"arrived": "1"})
        assert "als angekommen bestätigt" in r.text and "nicht auf dem Rücklagenkonto angekommen" not in r.text
        with SessionLocal() as s:
            assert sum(r["total"] for r in reserves.balances(s, s.get(Building, bid))) == 40
