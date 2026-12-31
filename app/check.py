"""Lesezugang zur Prüfung: ``GET /api/v1/check`` mit einem eigenen API-Schlüssel (Art „lesen“, läuft ab).

Liefert Rücklagen-Töpfe, Buchungen, offene Zuführungen und Gutschriften, Umlagen/Fixkosten und die Einstellungen dazu.
Nur diese ausdrücklich aufgezählten Felder gehen raus: keine PIN, Passwörter oder Schlüssel, keine Kontoumsätze außer
erkannten Rechnungen zu einem Topf. Vom Budget nur die Warnstufe, von den Firmensymbolen nur Anzahlen. IBANs sind gekürzt, Namen von Personen ersetzt, Anteile nur als Eigentümer/Mieter."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from . import finance, learn, paket, reserves
from .accounts import require_admin
from .api import authenticate
from .db import (AccountTxn, AiAccess, AiUsage, Allocation, BankAccess, Billing, Building, FixedCost, Logo, LogoImage, Passkey, ReserveEntry, SelfLoan,
                 SepaExport, get_session, get_settings)
from .service import for_building

router = APIRouter()
ENTRIES = 300  # neueste Buchungen je Gebäude
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b", re.I)


class Scrub:
    """Freitext ohne IBANs und Personennamen."""

    def __init__(self, s: Session):
        self.words = learn.persons(s) - {"EIGENTUEMER", "MIETER", "PARTEI", "WOHNUNG"}

    def __call__(self, text) -> str:
        text = _IBAN.sub(lambda m: "…" + m[0].replace(" ", "")[-4:], str(text or ""))
        return re.sub(r"[^\W\d_]{4,}", lambda m: "[Name]" if learn.norm(m[0]) in self.words else m[0], text)


def _d(x) -> str:
    return x.isoformat()[:10] if x else ""


def _shares(s: Session, bld: Building, refs: dict) -> list[dict]:
    """Anteile Eigentümer/Mieter je Position mit Rücklage in den letzten abgeschlossenen Abrechnungen."""
    out = []
    q = s.query(Billing).filter(Billing.status == "final", Billing.building_id == bld.id)
    for b in q.order_by(Billing.period_start.desc(), Billing.id.desc()).limit(6):
        per: dict = {}
        for rp in (b.result or {}).get("parties", []):
            who = "eigentuemer" if rp.get("is_owner") else "mieter"
            for ln in rp.get("lines", []):
                ref = ln.get("ref") or next((r for r, p in refs.items() if p.name == ln.get("label")), "")
                if ref in refs:
                    row = per.setdefault(ref, {"eigentuemer": 0.0, "mieter": 0.0})
                    row[who] = round(row[who] + float(ln.get("amount") or 0), 2)
        out.append({"id": b.id, "von": _d(b.period_start), "bis": _d(b.period_end), "anteile": per})
    return out


def building_report(s: Session, bld: Building, clean: Scrub) -> dict:
    pos = reserves.positions(s, bld)
    bal = reserves.balances(s, bld)
    plans = {f"rp:{p.id}": p for p in reserves.plans(s, bld)}
    costs = [(f"fc:{c.id}", c) for c in for_building(s.query(FixedCost), FixedCost, bld.id).order_by(FixedCost.id)]
    allocs = [(f"al:{a.id}", a) for a in for_building(s.query(Allocation), Allocation, bld.id).order_by(Allocation.id)]
    entries = s.query(ReserveEntry).filter(ReserveEntry.building_id == bld.id)
    return {
        "gebaeude": clean(bld.code) or str(bld.id),
        "einstellungen": {"eigentuemeranteil_zuruecklegen": bool(bld.reserve_owner), "ruecklagen_ab": bld.reserve_start,
                          "auftraege_per_fints": bool(bld.fints_submit), "monatslauf": bool(bld.sepa_mail),
                          "monatslauf_tag": bld.sepa_mail_day, "ruecklagenkonto_ohne_datei": bool(bld.reserve_no_file)},
        "ruecklagenkonto": {"stand": bld.bank_reserve_balance, "datum": _d(bld.bank_reserve_date),
                            "toepfe_summe": round(sum(r["total"] for r in bal), 2)},
        "toepfe": [{"ref": r["ref"], "name": clean(r["name"]), "stand": r["total"], "eingang": r["in"], "ausgang": r["out"],
                    "vorgemerkt_ein": r["planned_in"], "vorgemerkt_aus": r["planned_out"], "unterwegs": r["transit"],
                    "aktiv": r["ref"] in pos} for r in bal],
        "feste_ruecklagen": [{"ref": ref, "name": clean(p.name), "jahresbetrag": p.annual_amount, "rhythmus_monate": p.interval,
                              "rate": p.rate, "ab": p.start, "faellig": clean(p.due_note), "bereich": p.category, "weg": p.funding,
                              "dauerauftrag": p.standing_order, "rechnung_von": clean(p.payee_rules),
                              "stichworte": clean(p.keywords), "aktiv": bool(p.active)} for ref, p in plans.items()],
        "fixkosten": [{"ref": ref, "name": clean(c.name), "betrag": c.amount_gross, "verteilung": c.split,
                       "parteien": len(c.party_ids or []) or "alle", "ruecklage": bool(c.reserve), "aktiv": bool(c.active),
                       "rechnung_von": clean(c.payee_rules)} for ref, c in costs],
        "umlagen": [{"ref": ref, "name": clean(a.name), "art": a.source_type, "betrag_oder_preis": a.default_amount,
                     "ruecklage": bool(a.reserve), "aktiv": bool(a.active), "rechnung_von": clean(a.payee_rules)}
                    for ref, a in allocs],
        "abrechnungen": _shares(s, bld, {k: p for k, p in pos.items() if k.startswith(("fc:", "al:"))}),
        "buchungen_gesamt": entries.count(),
        "buchungen": [{"id": e.id, "ref": e.ref, "datum": _d(e.booking_date), "betrag": e.amount, "art": e.kind,
                       "monat": e.period, "abrechnung": e.billing_id, "auftrag": e.export_id, "im_kontoauszug": bool(e.bank_line_id),
                       "im_auszug_hauptkonto": bool(e.main_line_id),
                       "text": clean(e.note)}
                      for e in entries.order_by(ReserveEntry.booking_date.desc(), ReserveEntry.id.desc()).limit(ENTRIES)],
        "offene_zufuehrungen": [{"ref": i.pos.ref, "betrag": i.amount, "monat": _d(i.month)[:7],
                                 "wer": "" if not i.party else "eigentuemer" if i.party.get("is_owner") else "mieter"}
                                for i in reserves.pending(s, bld)],
        "rechnungen_vom_hauptkonto": [{"ref": r["ref"], "datum": _d(r["txn"].booking_date), "empfaenger": clean(r["txn"].name),
                                       "zweck": clean(r["txn"].purpose), "betrag": r["bill"], "erstattet": r["covered"],
                                       "offen": 0.0 if r["probable"] else r["amount"]} for r in reserves.open_refunds(s, bld)],
        "unterwegs": [{"auftrag": t["ex"].id, "summe": t["sum"], "faellig": _d(t["due"]), "buchungen": t["n"], "von": t["of"],
                       "abbuchung_gefunden": t["main"], "umsatz_wartet_auf_zuordnung": t["match"], "nicht_angekommen": t["late"]}
                      for t in reserves.transit(s, bld, match=True)],
        "auftraege": [{"id": x.id, "art": x.kind, "ausfuehrung": _d(x.exec_date), "anzahl": x.count, "summe": x.total,
                       "status": x.status, "geplant": bool(x.planned), "einzeln": paket.info(s, x)} for x in s.query(SepaExport).filter(SepaExport.building_id == bld.id)
                      .order_by(SepaExport.id.desc()).limit(30)],
        "selbstkredite": [{"id": ln.id, "name": clean(ln.name), "betrag": ln.amount, "monate": ln.months, "ab": ln.start,
                           "status": ln.status, "offen": reserves.loan_state(s, ln)["open"]}
                          for ln in s.query(SelfLoan).filter(SelfLoan.building_id == bld.id).order_by(SelfLoan.id)],
        "offene_kontozeilen": len(reserves.open_lines(s, bld)),
        "offene_zeilen": [{"datum": str(l.booking_date or ""), "betrag": l.amount, "konto": l.account, "vorgemerkt": bool(l.pending),
                           "quelle": l.source} for l in reserves.open_lines(s, bld)[:20]],
    }


def bank_orders(s: Session) -> list[dict]:
    """Eingereichte Aufträge laut Bankprotokoll: Zeit, Anzahl, Summe und Rückmeldungscodes, kein Freitext."""
    out = []
    for acc in s.query(BankAccess).order_by(BankAccess.id):
        for e in acc.log or []:
            text = str(e.get("m", ""))
            if not text.startswith("Auftrag "):
                continue
            m = re.search(r"(\d+)(?: von \d+)? (?:Überweisung|Umbuchung)\(en\) über ([\d.,]+) €", text)
            out.append({"zeit": e.get("t"), "fehler": bool(e.get("e")), "anzahl": int(m[1]) if m else None,
                        "summe": m[2] if m else None, "codes": re.findall(r"(?:^|[ ;:])([0-9]{4}) (?=[A-ZÄÖÜ*])", text)})
    return out


_SHAPE = {"DEBITK", "KFN", "VJ", "FOLGENR", "VERFALLD", "KARTE", "KARTENNR", "GIROCARD", "VISA", "MASTERCARD", "DEBIT", "DATUM", "UHR", "GA",
          "NR", "BLZ", "TERMINAL", "KARTENZAHLUNG", "KONTAKTLOS", "APPLE", "GOOGLE", "PAY", "ELV", "PIN", "T"}


def cards(s: Session) -> dict:
    """Erkannte Bankkarten als Anzahl je Kartennummer; für nicht erkannte Kartenzahlungen nur das Textmuster: Ziffern werden
    zu 9, alle Wörter außer festen Bankbegriffen zu x. Keine Händler, Beträge oder Namen."""
    seen, shapes = {}, Counter()
    for t in s.query(AccountTxn).filter(AccountTxn.amount < 0):
        if t.creditor == "KARTE":
            k = (t.account_iban[-4:], t.mandate.rpartition("#")[2])
            seen[k] = seen.get(k, 0) + 1
        elif not t.mandate and "KART" in (t.info or "").upper():
            text = re.sub(r"\d", "9", (t.purpose or "").upper())
            shapes[re.sub(r"[^\W\d_]+", lambda m: m[0] if m[0] in _SHAPE else "x", text)[:60]] += 1
    return {"erkannt": [{"konto": f"…{k[0]}", "nr": k[1], "anzahl": n} for k, n in sorted(seen.items())],
            "nicht_erkannt": sum(shapes.values()), "muster": [{"text": x, "anzahl": n} for x, n in shapes.most_common(8)]}


def budget_state(s: Session) -> dict:
    """Warnstufe des Hauptkontos ohne Beträge und Empfänger."""
    d = finance.overview(s)
    return {"dispo_hinterlegt": d["dispo"] > 0, "warnstufe": d["risk"] or "keine", "im_dispo": d["overdraft"] > 0,
            "erwartete_zahlungen": len(d["expected"]), "ausgeblendet": len(d["hidden"]),
            "erwartete_einnahmen": [{"tag": f"{e['due']:%d.%m.}", "kategorie": e["category"].name if e["category"] else "", "von_hand": e["manual"]}
                                    for e in d["expected"] if e["amount"] > 0],
            "monate_mit_minus": sum(m["days"] > 0 for m in d["dispo_months"]), "monate_im_verlauf": len(d["dispo_months"])}


def ai_state(s: Session) -> dict:
    """KI-Zugänge ohne Schlüssel und Bezeichnung, Verbrauch der letzten 30 Tage nur als Zähler."""
    out: dict = {}
    for u in s.query(AiUsage).filter(AiUsage.at >= datetime.now() - timedelta(days=30)):
        x = out.setdefault(u.purpose, {"anfragen": 0, "fehler": 0, "tokens": 0})
        x["anfragen"] += 1
        x["fehler"] += not u.ok
        x["tokens"] += (u.tokens_in or 0) + (u.tokens_out or 0)
    return {"zugaenge": [{"anbieter": a.provider, "modell": a.model, "zwecke": a.uses, "aktiv": a.active} for a in s.query(AiAccess)],
            "verbrauch_30_tage": out}


def logo_state(s: Session) -> dict:
    """Firmensymbole nur als Anzahl, ohne Firmennamen und Internetadressen."""
    st = get_settings(s)
    failed = [e for (e,) in s.query(LogoImage.error).filter(LogoImage.image.is_(None))]
    return {"automatik": st.get("fin_logos") != "0", "ki": st.get("fin_logo_ai") == "1",
            "geladen": s.query(LogoImage).filter(LogoImage.image.isnot(None)).count(), "fehlgeschlagen": len(failed),
            "fehler": dict(Counter(e if re.fullmatch(r"HTTP \d{3}", e or "") else "anderer Fehler" for e in failed)),
            "per_ki_gefunden": s.query(Logo).filter(Logo.source == "ki", Logo.domain != "").count(),
            "per_ki_ohne_ergebnis": s.query(Logo).filter(Logo.source == "ki", Logo.domain == "").count(),
            "ki_heute_gefragt": st.get("fin_logo_ai_day") == date.today().isoformat()}


def report(s: Session, building_ids: list) -> dict:
    q = s.query(Building).order_by(Building.sort, Building.id)
    if building_ids:
        q = q.filter(Building.id.in_(building_ids))
    clean = Scrub(s)
    return {"version": os.getenv("APP_VERSION", "dev")[:12], "stand": datetime.now().isoformat(timespec="minutes"),
            "heute": date.today().isoformat(), "gebaeude": [building_report(s, b, clean) for b in q],
            "bankauftraege": [] if building_ids else bank_orders(s), "karten": {} if building_ids else cards(s),
            "budget": {} if building_ids else budget_state(s), "symbole": {} if building_ids else logo_state(s),
            "ki": {} if building_ids else ai_state(s),
            "fingerabdruck": {} if building_ids else {"geraete": s.query(Passkey).count()}}


def _json(data: dict) -> Response:
    return Response(json.dumps(data, ensure_ascii=False, indent=1), media_type="application/json; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


@router.get("/api/v1/check")
def check(request: Request, s: Session = Depends(get_session)):
    if getattr(request.state, "area", "") == "tenant":  # nur über die Verwaltungs-Domain
        raise HTTPException(404)
    k = authenticate(request, s, "read")
    return _json(report(s, k.building_ids or []))


@router.get("/admin/api-keys/vorschau", dependencies=[Depends(require_admin)])
def preview(s: Session = Depends(get_session)):
    """Genau das, was ein Lese-Schlüssel (alle Gebäude) sieht."""
    return _json(report(s, []))
