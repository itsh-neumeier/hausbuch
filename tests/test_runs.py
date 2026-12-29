"""Rechnungslauf: Leistungen ohne Stromrechnung, Sonderpositionen, Vorlage, Vorauszahlung/Abrechnung."""

import re
from datetime import date

from fastapi.testclient import TestClient

from app import render, reserves, runs, service
from app.db import Billing, Building, FixedCost, Party, SessionLocal, save_settings
from app.main import app


def _setup(c, code, kind="nebenkosten"):
    c.post("/admin/settings", data={"vat_rate": "19"})
    c.post("/admin/buildings/0", data={"code": code, "name": "Haus " + code, "title": "Nebenkostenabrechnung", "active": "1",
                                       "kind_form": "1", "kind": kind, "bill_label": "IPTV & Internet" if kind != "nebenkosten" else ""})
    with SessionLocal() as s:
        bid = s.query(Building).filter(Building.code == code).one().id
    for n in ("A", "B"):
        c.post("/admin/parties/0", data={"name": f"{code} {n}", "unit_id": f"WE-{n}", "active": "1", "building_id": bid})
    with SessionLocal() as s:
        a, b = [p.id for p in s.query(Party).filter(Party.building_id == bid).order_by(Party.id)]
    c.post("/admin/costs/fixed/0", data={"name": "IPTV", "amount_gross": "20", "active": "1", "building_id": bid, "reserve": "1"})
    c.post("/admin/costs/fixed/0", data={"name": "Internet", "amount_gross": "30", "active": "1", "building_id": bid, "party_ids": a})
    with SessionLocal() as s:
        iptv, net = [f"fc:{f.id}" for f in s.query(FixedCost).filter(FixedCost.building_id == bid).order_by(FixedCost.id)]
    return bid, a, b, iptv, net


def _form(bid, month, picks, mode="abrechnung", label="Leistungen", extras=(), **kw):
    d = {"building_id": bid, "month": month, "mode": mode, "label": label, "action": "draft", "run_id": f"{bid}{month}{mode}{len(extras)}",
         "pick": [f"{p}|{r}" for p, r in picks], "x_idx": [str(i) for i in range(len(extras))], **kw}
    for i, x in enumerate(extras):
        for k, v in x.items():
            d[f"x_{k}_{i}"] = v
    return d


def _runs(bid):
    with SessionLocal() as s:
        return s.query(Billing).filter(Billing.building_id == bid, Billing.kind == "leistungen").order_by(Billing.id).all()


def _checked(html):
    return set(re.findall(r'name="pick" value="([^"]+)" checked', html))


def test_run_with_one_off_fee_and_template():
    with TestClient(app) as c:
        bid, a, b, iptv, net = _setup(c, "R1")
        page = c.get(f"/admin/billings/run?building={bid}&mode=voraus&month=2027-01").text
        assert _checked(page) == {f"{a}|{iptv}", f"{b}|{iptv}", f"{a}|{net}"}
        fee = {"name": "Bereitstellungsgebühr", "amount": "49,90", "mode": "each", "party": [b]}
        rent = {"name": "Router-Miete", "amount": "5", "mode": "equal", "keep": "1"}
        data = _form(bid, "2027-01", [(a, iptv), (b, iptv)], "voraus", extras=[fee, rent], save_template="1")
        pv = c.post("/admin/billings/run/preview", data=data).text
        assert "Vorauszahlung Leistungen 01/2027" in pv and "62,40" in pv and "<html" not in pv
        assert _runs(bid) == []  # Vorschau speichert nichts
        r = c.post("/admin/billings/run", data=data)
        assert "2 Rechnung(en) angelegt" in r.text and "Vorlage gespeichert" in r.text
        assert "schon angelegt" in c.post("/admin/billings/run", data=data).text  # doppelt abgesendet
        (bill,) = _runs(bid)
        tot = {p["id"]: p["total"] for p in bill.result["parties"]}
        assert tot == {a: 12.5, b: 62.4} and bill.result["charged_total"] == 74.9
        assert bill.title == "Vorauszahlung Leistungen 01/2027" and bill.period_end == date(2027, 1, 31)
        html = render.invoice_html(bill, bill.result["parties"][1])
        assert "<h1>Vorauszahlung Leistungen</h1>" in html and "Netzstrom" not in html and "Sonderpositionen" in html
        assert "Verwendungszweck: Vorauszahlung Leistungen 01/2027 WE-B" in html
        assert render.pdf_name(bill, bill.result["parties"][1]) == "Vorauszahlung_Leistungen_2027-01_WE-B.pdf"

        # nächster Monat: Vorlage ohne die einmalige Gebühr, abgewählte Position bleibt abgewählt
        page = c.get(f"/admin/billings/run?building={bid}&month=2027-02").text
        assert _checked(page) == {f"{a}|{iptv}", f"{b}|{iptv}"}
        assert "Router-Miete" in page and "Bereitstellungsgebühr" not in page.replace("Einmalige Bereitstellungsgebühr", "")
        assert '<option value="voraus" selected>' in page
        # derselbe Monat noch einmal: nichts vorbelegt; Speichern der Vorlage verliert dabei nichts
        page = c.get(f"/admin/billings/run?building={bid}&month=2027-01").text
        assert _checked(page) == set() and "schon in „Vorauszahlung Leistungen 01/2027“" in page and "schon berechnet: Router-Miete" in page
        c.post("/admin/billings/run", data=_form(bid, "2027-01", [], extras=[{"name": "Nachtrag", "amount": "-3"}], save_template="1"))
        assert _runs(bid)[-1].result["charged_total"] == -6
        with SessionLocal() as s:
            t = s.get(Building, bid).run_template
            assert t["pick"] == {str(a): [iptv], str(b): [iptv]} and [x["name"] for x in t["extras"]] == ["Router-Miete"]


def test_invalid_input_keeps_form():
    with TestClient(app) as c:
        bid, a, b, iptv, net = _setup(c, "R2")
        r = c.post("/admin/billings/run", data=_form(bid, "2027-01", [(a, iptv)], extras=[{"name": "Gebühr", "amount": "abc"}]))
        assert "Betrag fehlt oder ist ungültig" in r.text and _checked(r.text) == {f"{a}|{iptv}"} and 'value="Gebühr"' in r.text
        assert "nichts ausgewählt" in c.post("/admin/billings/run", data=_form(bid, "2027-01", [])).text
        assert _runs(bid) == []


def test_electricity_billing_skips_what_a_run_already_billed():
    with TestClient(app) as c:
        bid, a, b, iptv, net = _setup(c, "R3")
        c.post("/admin/billings/run", data=_form(bid, "2027-01", [(a, iptv), (b, iptv)], action="finalize"))
        r = c.post("/admin/billings", data={"building_id": bid, "period_start": "2027-01-01", "period_end": "2027-01-31",
                                            "grid_kwh": "100", "energy_cost_net": "20", "fixed_cost_net": "0"})
        assert "schon in „Abrechnung Leistungen 01/2027“ berechnet" in r.text
        with SessionLocal() as s:
            strom = s.query(Billing).filter(Billing.building_id == bid, Billing.kind == "").one()
            labels = {p["id"]: [l["label"] for l in p["lines"] if l["group"] == "fix"] for p in strom.result["parties"]}
            assert labels == {a: ["Internet"], b: []}
            # Rücklage: IPTV zählt genau einmal, Sonderpositionen nie
            strom.status = "final"
            s.commit()
            items = reserves.billing_pending(s, s.get(Building, bid))
            assert sorted(i.amount for i in items) == [10, 10]
        # anderer Monat: nichts ausgelassen
        c.post("/admin/billings", data={"building_id": bid, "period_start": "2027-02-01", "period_end": "2027-02-28", "energy_cost_net": "1"})
        with SessionLocal() as s:
            feb = s.query(Billing).filter(Billing.building_id == bid, Billing.period_start == date(2027, 2, 1)).one()
            assert feb.result["hints"] == [] and sum(l["group"] == "fix" for p in feb.result["parties"] for l in p["lines"]) == 3


def test_edit_run_and_extras_on_electricity_billing():
    with TestClient(app) as c:
        bid, a, b, iptv, net = _setup(c, "R4")
        c.post("/admin/billings/run", data=_form(bid, "2027-03", [(a, iptv), (b, iptv)]))
        x = _runs(bid)[0]
        page = c.get(f"/admin/billings/{x.id}").text
        assert "Energiemix" not in page and "Werte laden" not in page and _checked(page) == {f"{a}|{iptv}", f"{b}|{iptv}"}
        c.post(f"/admin/billings/{x.id}", data={"title": x.title, "period_start": "2027-04-01", "period_end": "2027-04-30", "mode": "voraus",
                                                "label": "Internet", "pick_form": "1", "pick": [f"{a}|{net}"], "extras_form": "1"})
        x = _runs(bid)[0]
        assert x.title == "Vorauszahlung Internet 04/2027" and [p["total"] for p in x.result["parties"]] == [30]
        c.post("/admin/billings", data={"building_id": bid, "period_start": "2027-05-01", "period_end": "2027-05-31", "grid_kwh": "1", "energy_cost_net": "0"})
        with SessionLocal() as s:
            sid = s.query(Billing).filter(Billing.building_id == bid, Billing.kind == "").one().id
        c.post(f"/admin/billings/{sid}", data={"period_start": "2027-05-01", "period_end": "2027-05-31", "grid_kwh": "1", "energy_cost_net": "0",
                                               "extras_form": "1", "x_idx": "7", "x_name_7": "Schlüssel", "x_amount_7": "15", "x_party_7": str(b)})
        with SessionLocal() as s:
            rows = {p["id"]: p["total"] for p in s.get(Billing, sid).result["parties"]}
            assert rows == {a: 40, b: 25}


def test_monthly_automation_uses_template():
    with TestClient(app) as c:
        bid, a, b, iptv, net = _setup(c, "R5", kind="leistungen")
        c.post("/admin/billings/run", data=_form(bid, "2027-01", [(a, iptv)], "voraus", "IPTV", [{"name": "Router", "amount": "5", "keep": "1", "party": [a]}],
                                                 save_template="1"))
        with SessionLocal() as s:
            bld = s.get(Building, bid)
            bld.recurring, bld.recurring_period, bld.recurring_day = True, "monat", 1
            s.commit()
            assert service.recurring_tick(s, date(2027, 1, 5)) == []  # Januar ist schon berechnet
            assert "Vorauszahlung IPTV 02/2027 angelegt" in service.recurring_tick(s, date(2027, 2, 5))[0]
            assert service.recurring_tick(s, date(2027, 2, 6)) == []
        assert [p["total"] for p in _runs(bid)[-1].result["parties"]] == [15]


def test_invoice_to_single_party():
    with TestClient(app) as c:
        bid, a, b, iptv, net = _setup(c, "R7")
        allp = [(a, iptv), (b, iptv), (a, net)]
        fee = {"name": "Gebühr", "amount": "8", "mode": "equal"}
        rent = {"name": "Router", "amount": "5", "keep": "1"}
        r = c.post("/admin/billings/run", data=_form(bid, "2027-01", allp, extras=[fee, rent], to=[b], save_template="1"))
        assert "1 Rechnung(en) angelegt" in r.text and "nur für R7 B" in r.text
        x = _runs(bid)[0]
        assert [(p["id"], p["total"]) for p in x.result["parties"]] == [(b, 23)]  # IPTV-Anteil 10 + 8 + 5
        assert x.pick == {str(b): [iptv]} and x.run_to == [b]
        with SessionLocal() as s:
            bld = s.get(Building, bid)
            nxt = runs.defaults(s, bld, date(2027, 2, 1))
            assert nxt.to == [b] and nxt.checked == set(allp)  # Haken der anderen Partei bleiben erhalten
            assert [p["id"] for p in runs.preview(s, nxt)["parties"]] == [b]
            same = runs.defaults(s, bld, date(2027, 1, 1))  # derselbe Monat: Rest nur noch für A
            assert same.checked == {(a, iptv), (a, net)} and [e["party_ids"] for e in same.extras] == [[a]]
            runs.save_template(s, same, runs.grid(s, bld, date(2027, 1, 1)))
            assert bld.run_template["extras"][0]["party_ids"] == []  # Vorlage wird dadurch nicht kleiner
        # im Entwurf auf die andere Partei umstellen
        c.post(f"/admin/billings/{x.id}", data={"title": x.title, "period_start": "2027-01-01", "period_end": "2027-01-31", "mode": "abrechnung",
                                                "label": "Leistungen", "pick_form": "1", "to": [a], "pick": [f"{p}|{r}" for p, r in allp]})
        assert [(p["id"], p["total"]) for p in _runs(bid)[0].result["parties"]][0][0] == a
        # gelöschte Partei in der Vorlage: Automatik rechnet dann nicht plötzlich alle ab
        with SessionLocal() as s:
            bld = s.get(Building, bid)
            bld.run_template = {**bld.run_template, "to": [99999]}
            assert runs.create(s, runs.defaults(s, bld, date(2027, 3, 1))) is None


def test_no_electricity_warnings_on_service_billing():
    with TestClient(app) as c:
        bid, a, b, iptv, net = _setup(c, "R6")
        with SessionLocal() as s:
            save_settings(s, {"entity_total": "sensor.haus", "entity_grid": "sensor.netz", "entity_battery_charge_grid": "sensor.lad"})
        try:
            c.post("/admin/billings/run", data=_form(bid, "2027-01", [(a, iptv)]))
            x = _runs(bid)[0]
            assert x.result["warnings"] == []
            with SessionLocal() as s:  # vor der Korrektur gespeichertes Ergebnis
                s.get(Billing, x.id).result = {**x.result, "warnings": ["Kein Gesamtverbrauch vorhanden – …"]}
                s.commit()
            assert "Gesamtverbrauch" not in c.get(f"/admin/billings/{x.id}").text
            assert "Gesamtverbrauch" not in c.get(f"/admin/billings/run?building={bid}&month=2027-02").text
        finally:
            with SessionLocal() as s:
                save_settings(s, {"entity_total": "", "entity_grid": "", "entity_battery_charge_grid": ""})


def test_default_month():
    assert runs.default_month("abrechnung", date(2027, 1, 10)) == date(2026, 12, 1)
    assert runs.default_month("voraus", date(2026, 12, 28)) == date(2027, 1, 1)
    assert runs.default_month("voraus", date(2027, 1, 3)) == date(2027, 1, 1)
