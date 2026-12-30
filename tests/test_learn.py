"""Lernende Kategorisierung: Lernmodell, Lernspeicher, KI-Vorschläge (OpenAI gemockt)."""

import json

import httpx
from fastapi.testclient import TestClient

from app import ai, learn
from app.db import Building, FinCategory, FinMemory, FinTxn, SessionLocal
from app.main import app
from tests.test_finance import camt_named, tx
from tests.test_reserves import GIRO, RESERVE


def _import(c, extra=()):
    entries = []
    for m in ("07", "08", "09", "10"):
        entries += [tx(f"2026-{m}-05", -60.0, "REWE Markt GmbH", "EINKAUF FILIALE KARTENZAHLUNG"),
                    tx(f"2026-{m}-12", -45.0, "EDEKA Center", "EINKAUF FILIALE KARTENZAHLUNG"),
                    tx(f"2026-{m}-20", -38.0, "Naturkost Erdgarten GmbH", "EINKAUF FILIALE KARTENZAHLUNG"),
                    tx(f"2026-{m}-22", -25.0, "Spielwelt Huber GmbH", "SPIELWAREN"),
                    tx(f"2026-{m}-25", -15.0, "Max Mustermann", "GESCHENK"),
                    tx(f"2026-{m}-08", -20.0, "DM DROGERIEMARKT", "DROGERIE KARTE"),
                    tx(f"2026-{m}-09", -30.0, "ARAL Tankstelle", "TANKEN KARTE")]
    entries += list(extra)
    c.post("/admin/settings", data={"vat_rate": "19"})
    with SessionLocal() as s:
        b = s.query(Building).first()
        b.account_name = b.reserve_name = "Timo Muster"
        b.account_iban, b.reserve_iban = GIRO, RESERVE
        s.commit()
    c.post("/admin/finanzen/import", files={"file": ("h.xml", camt_named(GIRO, entries, ("2026-11-10", 900.0)),
                                                    "application/xml")})


def test_model_suggests_and_memory_applies():
    with TestClient(app) as c:
        _import(c)
        page = c.get("/admin/finanzen/lernen").text
        assert "Naturkost Erdgarten GmbH" in page and "Lebensmittel" in page
        with SessionLocal() as s:
            leb = s.query(FinCategory).filter(FinCategory.name == "Lebensmittel").one().id
            key = learn.name_key(s.query(FinTxn).filter(FinTxn.name == "Naturkost Erdgarten GmbH").first())
        r = c.post("/admin/finanzen/lernen/accept", data={"source": "lern", "key": key, f"cat_{key}": str(leb),
                                                          f"label_{key}": "Naturkost Erdgarten GmbH", f"p_{key}": "0.8"})
        assert "1 Empfänger im Lernspeicher" in r.text
        from app.finance import Matcher
        with SessionLocal() as s:
            m = Matcher(s)
            rows = s.query(FinTxn).filter(FinTxn.name == "Naturkost Erdgarten GmbH").all()
            assert len(rows) == 4 and all(m.category(t).name == "Lebensmittel" for t in rows)
            mem = s.query(FinMemory).one()
            mid = mem.id
        # neuer Umsatz desselben Empfängers (andere Filialnummer) wird automatisch zugeordnet
        assert learn.name_key(type("T", (), {"name": "Naturkost Erdgarten GmbH 4711", "purpose": ""})()) == key
        c.post(f"/admin/finanzen/lernen/forget/{mid}")
        with SessionLocal() as s:
            assert s.query(FinMemory).count() == 0


def test_ai_categorization_sends_only_merchants(monkeypatch):
    sent = {}

    def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
        payload = __import__("json").loads(json["input"][1]["content"])
        sent["payload"] = payload
        z = [{"id": e["id"], "kategorie": "Kinder" if "SPIELWELT" in e["name"].upper() else "unklar", "sicher": 0.9}
             for e in payload["empfaenger"]]
        out = {"output": [{"type": "message", "content": [{"type": "output_text", "text": __import__("json").dumps({"zuordnungen": z})}]}]}
        return httpx.Response(200, json=out, request=httpx.Request("POST", url))

    monkeypatch.setattr(ai.httpx, "post", fake_post)
    with TestClient(app) as c:
        _import(c)
        c.post("/admin/pruefung/ki", data={"provider": "openai", "key": "sk-test-1234567890", "uses": "kategorien"})
        page = c.get("/admin/finanzen/lernen?show=vorschau").text
        assert "Spielwelt Huber GmbH" in page and "Max Mustermann" in page.split("Nicht gesendet")[1]
        r = c.post("/admin/finanzen/lernen/ki", data={})
        assert "KI: 1 Vorschläge" in r.text and "nicht gesendet (vermutlich Personen)" in r.text
        body = json.dumps(sent["payload"], ensure_ascii=False)
        for w in ("Mustermann", "Timo", "DE89", "-25.0", "25.0", "betrag", "SPIELWAREN", "2026-"):
            assert w not in body, w
        assert "Spielwelt Huber GmbH" in body
        key = learn.name_key(type("T", (), {"name": "Spielwelt Huber GmbH", "purpose": ""})())
        with SessionLocal() as s:
            kid = s.query(FinCategory).filter(FinCategory.name == "Kinder").one().id
        r = c.post("/admin/finanzen/lernen/accept", data={"source": "ki", "key": key, f"cat_{key}": str(kid),
                                                          f"label_{key}": "Spielwelt Huber GmbH", f"p_{key}": "0.9"})
        assert "1 Empfänger im Lernspeicher" in r.text and ">KI<" in r.text
        with SessionLocal() as s:
            assert s.query(FinMemory).one().source == "ki"


def test_merchant_detection():
    pw = {"MUSTER", "NEUMEIER"}
    assert learn.is_merchant("REWE", pw) and learn.is_merchant("Autohaus Beispiel GmbH", pw)
    assert not learn.is_merchant("Max Mustermann", pw) and not learn.is_merchant("NEUMEIER TIMO", pw)
    assert not learn.is_merchant("Timo Muster", pw)
    assert learn.sanitize("AMAZON MKTP DE 302-1234567-1234567") == "AMAZON MKTP DE"


def test_own_transfers_never_follow_the_own_name():
    """Bei Umbuchungen steht der eigene Name als Empfänger: gelernte Zuordnungen und Regeln darauf gelten dort nicht."""
    from app.finance import OWN_RESERVE, Matcher

    me = "Muster Timo"
    with TestClient(app) as c:
        _import(c, [tx("2026-11-03", 585.65, me, "BUDGET GARTEN ROBOTER", other=RESERVE), tx("2026-11-04", -9.0, me, "PRIVAT")])
        with SessionLocal() as s:
            for k in s.query(FinCategory):  # „Rücklagen“ hat eine Regel fürs Rücklagenkonto, hier geht es um den Namen
                k.rules = "" if OWN_RESERVE in k.rules.lower() else k.rules
            cash = s.query(FinCategory).filter(FinCategory.name == "Bargeld").one()
            cid, rules = cash.id, cash.rules
            tid = s.query(FinTxn).filter(FinTxn.amount == 585.65).one().id
            learn.remember(s, learn.name_key(s.get(FinTxn, tid)), cid, "lern")
            s.commit()
        cat = lambda s, amount: Matcher(s).category(s.query(FinTxn).filter(FinTxn.amount == amount).one())  # noqa: E731
        listed = lambda: "GARTEN ROBOTER" in c.get(f"/admin/finanzen/konto/{GIRO}?tage=alle&kat={cid}").text  # noqa: E731
        with SessionLocal() as s:
            assert cat(s, 585.65) is None and cat(s, -9.0).id == cid  # fremdes Konto gleichen Namens: Lernspeicher gilt
            assert tid not in learn.suggestions(s, Matcher(s), s.query(FinTxn).all())
            s.query(FinMemory).delete()
            s.get(FinCategory, cid).rules = rules + ", MUSTER TIMO"
            s.commit()
            assert cat(s, 585.65) is None and cat(s, -9.0).id == cid
        assert not listed()
        # bewusst zugeordnet bleibt möglich, wird angezeigt und merkt sich höchstens das Konto, nicht den Namen
        c.post(f"/admin/finanzen/txn/{tid}", data={"category": str(cid), "remember": "1"})
        with SessionLocal() as s:
            assert f"iban:{RESERVE}" in s.get(FinCategory, cid).rules and cat(s, 585.65).id == cid
        assert listed()


def test_salary_never_becomes_a_negative_expense():
    from app.db import BankLine, ReserveEntry
    from app.finance import Matcher

    with TestClient(app) as c:
        _import(c, [tx(f"2026-{m}-28", 1500.0, "Pflegedienst Beispiel", "VERGUETUNG") for m in ("08", "09", "10")]
                + [tx("2026-10-15", 12.0, "REWE Markt GmbH", "ERSTATTUNG"), tx("2026-10-16", 40.0, "Naturkost Erdgarten GmbH", "ERSTATTUNG"),
                   tx("2026-10-30", -6.9, "", "ENTGELTABRECHNUNG SIEHE ANLAGE", other=""), tx("2026-10-29", -119.68, "", "SAMMELUEBERWEISUNG", other="")])
        with SessionLocal() as s:
            fees = s.query(FinCategory).filter(FinCategory.kind == "fix").first()
            food = s.query(FinCategory).filter(FinCategory.name == "Lebensmittel").one()
            one = lambda amount: s.query(FinTxn).filter(FinTxn.amount == amount).first()  # noqa: E731
            learn.remember(s, learn.name_key(one(1500.0)), fees.id, "lern")
            learn.remember(s, learn.name_key(one(40.0)), food.id, "lern")
            line = BankLine(building_id=1, account="main", amount=-119.68, digest=one(-119.68).digest)
            s.add(line)
            s.flush()
            s.add(ReserveEntry(building_id=1, ref="fc:1", amount=119.68, main_line_id=line.id))
            s.commit()
            m = Matcher(s)
            assert m.category(one(1500.0)) is None  # Arbeitgeber: Einnahme statt negativer Ausgabe
            assert m.category(one(40.0)).id == food.id == m.category(one(12.0)).id  # Erstattungen mindern die Ausgabe weiter
            assert m.category(one(-6.9)) is None and m.category(one(-119.68)) is m.reserve_cat
            assert all(learn.suggestions(s, m, [t]).get(t.id, (None,))[0] is None or learn.suggestions(s, m, [t])[t.id][0].kind == "einnahme"
                       for t in s.query(FinTxn).filter(FinTxn.amount == 1500.0))
            learn.remember(s, learn.name_key(one(1500.0)), next(k.id for k in m.cats if k.name == "Gehalt"), "hand")
            s.commit()
            assert Matcher(s).category(one(1500.0)).name == "Gehalt"


def test_same_payee_pays_salary_and_collects_fees():
    """Arbeitgeber mit eigener Kita: Gehalt und Beitrag tragen denselben Namen und bleiben getrennt zugeordnet."""
    from app.finance import Matcher

    name = "Sozialwerk Beispielstadt"
    with TestClient(app) as c:
        _import(c, [x for m in ("08", "09", "10") for x in (tx(f"2026-{m}-29", 1500.0, name, "VERGUETUNG"), tx(f"2026-{m}-03", -180.0, name, "BEITRAG"))])
        with SessionLocal() as s:
            ids = {k.name: k.id for k in s.query(FinCategory)}
            pay, fee = (s.query(FinTxn).filter(FinTxn.name == name, FinTxn.amount == a).first().id for a in (1500.0, -180.0))
        got = lambda: [{k.name if (k := m.category(t)) else None for t in s.query(FinTxn).filter(FinTxn.name == name, FinTxn.amount == a)}  # noqa: E731
                       for s in [SessionLocal()] for m in [Matcher(s)] for a in (1500.0, -180.0)]
        send = lambda tid, cat: c.post(f"/admin/finanzen/txn/{tid}", data={"category": str(ids[cat]), "remember": "1"}).text  # noqa: E731
        assert "gemerkt (für Ausgaben)" in send(fee, "Kinder")
        assert got() == [{None}, {"Kinder"}]  # Gehalt zählt ohne Kategorie als Einnahme
        assert "gemerkt (für Eingänge)" in send(pay, "Gehalt")
        assert got() == [{"Gehalt"}, {"Kinder"}]
        send(fee, "Lebensmittel")  # neue Entscheidung ersetzt nur die Ausgaben-Seite
        assert got() == [{"Gehalt"}, {"Lebensmittel"}]
        with SessionLocal() as s:  # auch der Lernspeicher gilt nur in seiner Richtung
            for k in s.query(FinCategory):
                k.rules = k.rules.replace("SOZIALWERK BEISPIELSTADT", "")
            learn.remember(s, learn.name_key(s.get(FinTxn, pay)), ids["Gehalt"], "lern")
            s.commit()
        assert got() == [{"Gehalt"}, {None}]


def test_person_name_inside_company_name():
    assert not learn.is_merchant("Musterbau GmbH", {"MUSTER"}) and learn.has_person("Autohaus Mustermann", {"MUSTER"})
    assert learn.is_merchant("Holzbau GmbH", {"MUSTER"})
