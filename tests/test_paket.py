"""Buchungspaket: Aufträge zwischen eigenen Konten werden Posten für Posten umgebucht, nichts geht doppelt raus."""
import re
import time
from datetime import date, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient
from fints.client import ResponseStatus

import tests.test_banking as tb
from app import banking, reserves, sepa
from app.db import BankAccess, Building, ReserveEntry, SepaExport, SessionLocal
from app.fints_pay import PaymentNotReleased
from app.main import app

GO = {"confirm": "AUSFÜHREN"}


class Client(tb.FakeClient):
    script: dict = {}  # Referenz → Antworten (Fehler, Rückfrage), danach angenommen
    booked: list = []

    def _pay(self, kind, xml):
        ref = re.search(r"<EndToEndId>([^<]+)", xml)[1]
        assert xml.count("<CdtTrfTxInf>") == 1  # immer nur ein Posten
        self.now = (kind, ref)
        step = self.script.get(ref, [])
        res = step.pop(0) if step else None
        if isinstance(res, Exception):
            raise res
        return res or self._accept()

    def _accept(self):
        self.booked.append(self.now)
        return SimpleNamespace(status=ResponseStatus.SUCCESS, responses=[SimpleNamespace(code="0010", text="Auftrag entgegengenommen")])

    def sepa_transfer(self, account, xml, multiple=False, control_sum=None, pain_descriptor=""):
        assert not multiple
        return self._pay("HKCCS", xml)

    def _send_pay_with_possible_retry(self, dialog, seg, resume):
        return self._pay(seg.header.type, seg.sepa_pain_message.decode())

    def approve_vop_response(self, ch):
        return self._accept()


def _setup(c, cum=True, when=None, refs=("RLA", "RLB", "RLC")):
    tb._prepare(c)
    if cum:
        tb.BANK.ops[tb.GIRO].append("HKCUM")
    Client.script, Client.booked = {}, []
    banking.CLIENT_FACTORY = Client
    aid = tb._connect(c)
    when = when or date.today()
    with SessionLocal() as s:
        bid = s.query(Building).first().id
        _, xml = sepa.credit_transfer(sepa.Account("Timo Muster", tb.GIRO, "COBADEFFXXX"), sepa.Account("Timo Muster", tb.SPAR),
                                      [sepa.Transfer(10 + i, f"RUECKLAGE {r}", r) for i, r in enumerate(refs)], when)
        ex = SepaExport(building_id=bid, kind="in", msg_id="M", exec_date=when, count=len(refs), xml=xml.decode(), filename="R.xml",
                        total=sum(10 + i for i in range(len(refs))))
        s.add(ex)
        s.flush()
        for i, r in enumerate(refs):
            s.add(ReserveEntry(building_id=bid, ref="x:1", name="Topf", booking_date=when, amount=10 + i, kind="in", export_id=ex.id, e2e=r))
        s.commit()
        return aid, bid, ex.id


def _wait(running=False):
    for _ in range(200):
        j = next(iter(banking.JOBS.values()))
        if (j.done or (j.challenge is not None and not j.running)) and j.lock.acquire(blocking=False):
            j.lock.release()
            return j
        time.sleep(0.02)
    raise AssertionError("Paket läuft noch")


def _submit(c, eid, **kw):
    c.post(f"/admin/bank/export/{eid}", data={**GO, **kw})
    return _wait()


def _states(eid):
    with SessionLocal() as s:
        return s.get(SepaExport, eid).status, {e.e2e: e.send_state for e in s.query(ReserveEntry).filter(ReserveEntry.export_id == eid)}


def teardown_function():
    banking.CLIENT_FACTORY = banking.make_client


def test_each_item_is_booked_and_refused_one_stays_open():
    with TestClient(app) as c:
        _, _, eid = _setup(c)
        no = lambda: PaymentNotReleased("Bank hat den Auftrag abgelehnt: 9210 Konto nicht gedeckt")  # noqa: E731
        Client.script = {"RLB": [no(), no()]}  # Umbuchung und Einzelüberweisung abgelehnt
        j = _submit(c, eid)
        assert not j.ok and "2 von 3 Umbuchung(en) über 22,00 € angenommen" in j.message and "1 noch offen (11,00 €)" in j.message
        assert Client.booked == [("HKCUM", "RLA"), ("HKCCS", "RLC")]
        assert _states(eid) == ("open", {"RLA": "gesendet", "RLB": "", "RLC": "gesendet"})
        page = c.get("/admin/finanzen/zahlung").text
        assert "2 von 3 gebucht" in page and "1 Überweisung(en) über 11,00 €" in page
        assert "nicht verwerfen" in c.post(f"/admin/reserves/export/{eid}/delete").text
        assert "doppelt überweisen" in c.get(f"/admin/reserves/export/{eid}.xml").text
        j = _submit(c, eid)  # nur der offene Posten geht noch einmal raus
        assert j.ok and Client.booked[2:] == [("HKCUM", "RLB")] and _states(eid)[0] == "done"
        assert "2 von 3 gebucht" not in c.get("/admin/reserves").text


def test_lost_connection_is_unclear_and_never_resent():
    with TestClient(app) as c:
        _, bid, eid = _setup(c)
        Client.script = {"RLB": [ConnectionError("weg")]}
        j = _submit(c, eid)
        assert not j.ok and "1 unklar" in j.message
        assert _states(eid)[1] == {"RLA": "gesendet", "RLB": "unklar", "RLC": ""}  # danach angehalten
        assert "Umbuchung unklar" in c.get("/admin/finanzen").text and "Wurde nicht gebucht" in c.get("/admin/finanzen/zahlung").text
        _submit(c, eid)
        assert Client.booked == [("HKCUM", "RLA"), ("HKCUM", "RLC")]
        r = c.post(f"/admin/bank/export/{eid}", data=GO)
        assert "Kein Posten offen" in r.text
        c.post(f"/admin/bank/export/{eid}/unclear", data={"booked": "0"})
        assert _submit(c, eid).ok and Client.booked[2:] == [("HKCUM", "RLB")] and _states(eid)[0] == "done"
        # zurückgenommen: im Kontoauszug gefundene Posten werden trotzdem nie erneut geschickt
        with SessionLocal() as s:
            s.query(ReserveEntry).filter(ReserveEntry.e2e.in_(["RLA", "RLB"])).update({ReserveEntry.main_line_id: 1}, synchronize_session=False)
            s.commit()
        c.post(f"/admin/reserves/export/{eid}/confirm", data={"undo": "1"})
        assert "Kein Posten offen" in c.post(f"/admin/bank/export/{eid}", data=GO).text  # RLC war gesendet: erst prüfen
        c.post(f"/admin/bank/export/{eid}/unclear", data={"booked": "0"})
        assert _submit(c, eid).ok and Client.booked[3:] == [("HKCUM", "RLC")]


def test_failed_refresh_afterwards_does_not_reopen(monkeypatch):
    with TestClient(app) as c:
        _, _, eid = _setup(c)
        real = banking._exec

        def boom(job, step):
            if step[0] != "order":
                raise ConnectionError("Abruf weg")
            return real(job, step)

        monkeypatch.setattr(banking, "_exec", boom)
        j = _submit(c, eid)
        assert "3 von 3 Umbuchung(en)" in j.message and _states(eid)[0] == "done"


def test_fallback_payee_question_once_and_cancel():
    with TestClient(app) as c:
        aid, _, eid = _setup(c, cum=False)  # Bank erlaubt keine Umbuchung → Einzelüberweisung
        Client.script = {r: [tb.FakeVOP("RVNA")] for r in ("RLA", "RLB", "RLC")}
        j = _submit(c, eid)
        assert j.challenge_info()["type"] == "vop" and not Client.booked
        c.post(f"/admin/bank/job/{aid}", data={"cancel": "1"})  # abgebrochen → sicher nicht gebucht
        assert _states(eid) == ("open", {"RLA": "", "RLB": "", "RLC": ""})
        Client.script = {r: [tb.FakeVOP("RVNA")] for r in ("RLA", "RLB", "RLC")}
        _submit(c, eid)
        c.post(f"/admin/bank/job/{aid}", data={"vop_ok": "1"})  # gilt für das ganze Paket
        assert _wait().ok and [k for k, _ in Client.booked] == ["HKCCS"] * 3


def test_future_order_is_planned_and_counts_as_transit_after_booking():
    later = sepa.next_business_day(date.today() + timedelta(days=5))
    with TestClient(app) as c:
        _, bid, eid = _setup(c, when=later)
        with SessionLocal() as s:  # ohne gespeicherte PIN kann die App nicht selbst buchen
            acc = s.query(BankAccess).one()
            pin, acc.pin = acc.pin, ""
            s.commit()
        assert "nicht als Terminauftrag" in c.post(f"/admin/bank/export/{eid}", data={**GO, "pin": "geheim"}).text
        with SessionLocal() as s:
            s.query(BankAccess).one().pin = pin
            s.commit()
        r = c.post(f"/admin/bank/export/{eid}", data=GO)
        assert f"am {later:%d.%m.%Y} selbst" in r.text and "Planung aufheben" in r.text and not Client.booked
        assert "geplant" in c.get("/admin/reserves").text
        c.post(f"/admin/bank/export/{eid}/pause")
        assert _submit(c, eid, now="1").ok and len(Client.booked) == 3
        with SessionLocal() as s:
            b = s.get(Building, bid)
            from app.db import BankLine

            b.bank_reserve_date = date.today()
            s.add(BankLine(building_id=bid, account="reserve", booking_date=date.today() - timedelta(days=30), amount=1, digest="a"))
            s.commit()
            assert [(t["n"], t["sum"], t["late"]) for t in reserves.transit(s, b)] == [(3, 33.0, False)]


def test_same_reference_twice_is_two_items():
    with TestClient(app) as c:  # z. B. Zuführung und Kreditrate desselben Topfs im selben Monat
        _, _, eid = _setup(c, refs=("RLA", "RLA"))
        assert _submit(c, eid).ok and len(Client.booked) == 2 and _states(eid)[0] == "done"


def test_ambiguous_answer_is_not_resent_as_transfer():
    with TestClient(app) as c:  # weder bestätigt noch abgelehnt → kein zweiter Versuch als Einzelüberweisung
        _, _, eid = _setup(c)
        Client.script = {"RLA": [PaymentNotReleased("nicht eindeutig bestätigt", certain=False)]}
        assert "1 unklar" in _submit(c, eid).message
        assert not Client.booked and _states(eid)[1] == {"RLA": "unklar", "RLB": "", "RLC": ""}


def test_only_clear_refusals_count_as_refused():
    from app.fints_pay import _not_released

    r = lambda *codes: [SimpleNamespace(code=x, text="") for x in codes]  # noqa: E731
    assert _not_released(r("3945", "3093"), {"3945"}).certain and _not_released(r("9210"), {"9210"}).certain
    assert not _not_released(r("0020", "3945"), {"0020", "3945"}).certain and not _not_released(r("3999"), {"3999"}).certain
