"""SEPA-Lastschriftmandate: aus den Abbuchungen erkennen, benennen und einer Kategorie zuordnen.

Jede Lastschrift trägt die Gläubiger-ID (wer bucht ab) und die Mandatsreferenz (welche Vereinbarung). Damit lassen sich
zwei Kundenkonten beim selben Händler unterscheiden, obwohl beide Abbuchungen gleich heißen.

Kartenzahlungen nennen im Verwendungszweck die Kartenfolgenummer („Debitk.1 2028-12“, „KFN 1 VJ 2812“): Sie unterscheidet die
Karten eines Kontos, z. B. die von zwei Kontoinhabern."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from . import payee
from .accounts import _page, _redirect
from .db import AccountTxn, FinCategory, Mandate, get_session

router = APIRouter()
URL = "/admin/finanzen/lastschriften"
_NONE = {"NOTPROVIDED", "NONREF", "NICHTANGEGEBEN"}


CARD = "KARTE"
_CARD = re.compile(r"\bDEBITK\.?\s*(\d)(?!\d)|\bKFN\s*(\d{1,2})\b|FOLGENR\.?\s*(\d{1,3})\b|\bGA NR\s?\w+ BLZ\s?\d{8} (\d)\b", re.I)
_CARD_HINTS = ("%DEBITK%", "%KFN%", "%FOLGENR%", "%GA NR%")


def card_no(purpose: str) -> str:
    """Kartenfolgenummer aus dem Verwendungszweck einer Kartenzahlung oder Abhebung."""
    m = _CARD.search(purpose or "")
    return str(int(next(g for g in m.groups() if g))) if m else ""


def clean(ref: str) -> str:
    ref = re.sub(r"\s+", "", ref or "").upper()[:35]
    return "" if ref in _NONE else ref


def key(t) -> Optional[tuple]:
    return (t.creditor or "", t.mandate) if getattr(t, "mandate", "") else None


def sync(s: Session) -> int:
    """Neue Mandate und Karten aus den gespeicherten Umsätzen anlegen."""
    s.flush()
    for t in s.query(AccountTxn).filter(AccountTxn.mandate == "", or_(*[AccountTxn.purpose.ilike(h) for h in _CARD_HINTS])):
        if n := card_no(t.purpose):
            t.creditor, t.mandate = CARD, f"{t.account_iban}#{n}"
    s.flush()
    have = {(m.creditor, m.ref) for m in s.query(Mandate)}
    new = 0
    for creditor, ref in s.query(AccountTxn.creditor, AccountTxn.mandate).filter(AccountTxn.mandate != "").distinct().all():
        if (k := (creditor or "", ref)) not in have:
            have.add(k)
            s.add(Mandate(creditor=k[0], ref=ref))
            new += 1
    return new


class Book:
    """Mandate nachschlagen; Umsätze der Finanzplanung über Fingerabdruck bzw. Datum, Betrag und Zweck."""

    def __init__(self, s: Session):
        from .konten import soft_key

        self.soft_key = soft_key
        self.by_key = {(m.creditor, m.ref): m for m in s.query(Mandate) if (m.name or m.category_id) and not m.card}
        self.digest, self.soft = {}, {}
        if self.by_key:
            for t in s.query(AccountTxn).filter(AccountTxn.mandate != ""):
                if (m := self.by_key.get(key(t))) is not None:
                    self.digest[t.digest] = m
                    k = soft_key(t.account_iban, t.booking_date, t.amount, t.purpose)
                    self.soft[k] = m if self.soft.get(k, m) is m else None  # gleiche Buchung, zwei Mandate: offen lassen

    def of(self, t) -> Optional[Mandate]:
        if not self.by_key:
            return None
        return self.digest.get(t.digest) or self.soft.get(self.soft_key(t.account_iban, t.booking_date, t.amount, t.purpose))

    def name(self, t) -> str:
        m = self.of(t)
        return m.name if m is not None else ""


def overview(s: Session) -> list[dict]:
    """Alle Mandate und Karten mit letzter Abbuchung und Summe der letzten zwölf Monate; mehrere beim selben Empfänger zuerst."""
    rows = {(m.creditor, m.ref): {"m": m, "title": "", "n": 0, "year": 0.0, "last": None, "amount": 0.0, "iban": ""} for m in s.query(Mandate)}
    since = date.today() - timedelta(days=365)
    for t in s.query(AccountTxn).filter(AccountTxn.mandate != "").order_by(AccountTxn.booking_date, AccountTxn.id):
        if (r := rows.get(key(t))) is None:
            continue
        r["n"] += 1
        if t.amount < 0 or not r["title"]:
            r.update(title=payee.service(t) or t.name or "Unbekannt", last=t.booking_date, amount=t.amount, iban=t.account_iban)
        if t.booking_date and t.booking_date >= since:
            r["year"] = round(r["year"] + t.amount, 2)
    out = [r for r in rows.values() if r["n"]]
    for r in out:
        # Kartenzahlung mit Unterschrift erzeugt jedes Mal ein neues Mandat: nicht zwischen die echten Mandate mischen
        r["once"] = r["n"] == 1 and not r["m"].card and not r["m"].name and not r["m"].category_id
        if r["m"].card:
            r["title"] = r["m"].card
    same: dict[str, int] = {}
    for r in out:
        if r["once"]:
            continue
        same[r["title"].upper()] = same.get(r["title"].upper(), 0) + 1
    for r in out:
        r["several"] = same.get(r["title"].upper(), 0) > 1  # mehrere Mandate beim selben Empfänger
    return sorted(out, key=lambda r: (not r["several"], r["title"].upper(), -(r["last"] or date.min).toordinal()))


def is_card(t, m: Optional[Mandate]) -> bool:
    """Kartenzahlung oder Abhebung: an der Kartennummer erkannt, sonst am Buchungstext der Bank."""
    return bool(m is not None and m.card) or "KARTENZAHLUNG" in (t.info or "").upper()


def card_options(s: Session, iban: str = "") -> list[tuple[str, str]]:
    """Karten für den Filter der Umsatzliste (Wert, Text); gleich benannte Karten einer Person stehen als ein Eintrag."""
    cards = [m for m in s.query(Mandate).filter(Mandate.creditor == CARD) if not iban or m.ref.startswith(iban + "#")]
    groups: dict[str, list] = {}
    for m in sorted(cards, key=lambda m: (not m.name, m.name.casefold(), m.ref)):
        groups.setdefault(m.name.casefold() or f"#{m.id}", []).append(m)
    return [(str(g[0].id), (f"Karte {g[0].name} (" + ", ".join(m.card[6:] for m in g) + ")") if g[0].name else g[0].card)
            for g in groups.values()]


def card_filter(s: Session, value: str):
    """Filter „ec“ (alle Kartenzahlungen) oder Karten-ID (samt gleich benannter Karten) → Prüfung je Umsatz."""
    if value == "ec":
        return is_card
    m = s.get(Mandate, int(value)) if (value or "").isdigit() else None
    if m is None or not m.card:
        return None
    return lambda _t, x: x is not None and bool(x.card) and (x.id == m.id or bool(m.name) and x.name.casefold() == m.name.casefold())


def by_name(rows: list[dict]) -> list[dict]:
    """Benannte Mandate je Name zusammengefasst."""
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(r["m"].name.casefold(), {"name": r["m"].name, "rows": [], "year": 0.0})
        g["rows"].append(r)
        g["year"] = round(g["year"] + r["year"], 2)
    return [groups[k] for k in sorted(groups)]


@router.get(URL, response_class=HTMLResponse)
def mandates_page(request: Request, s: Session = Depends(get_session)):
    from . import finance, konten
    from .banking import refresh_info

    finance.seed(s)
    cats = [c for c in s.query(FinCategory).order_by(FinCategory.sort, FinCategory.id) if c.kind in ("variabel", "fix")]
    rows = overview(s)
    return _page(request, "lastschriften.html", cards=[r for r in rows if r["m"].card], once=[r for r in rows if r["once"]],
                 rows=[r for r in rows if not r["m"].card and not r["once"] and not r["m"].name],
                 named=by_name([r for r in rows if not r["m"].card and r["m"].name]), cats=cats, konto=konten.label, fin=finance.finance_iban(s),
                 bank_refresh=refresh_info(s), here=URL)


@router.post(URL + "/{mid}")
async def mandate_save(request: Request, mid: int, s: Session = Depends(get_session)):
    m = s.get(Mandate, mid)
    if m is None:
        raise HTTPException(404)
    form = await request.form()
    m.name = " ".join(str(form.get("name", "")).split())[:60]
    raw = str(form.get("category", ""))
    c = s.get(FinCategory, int(raw)) if raw.isdigit() else None
    m.category_id = c.id if c is not None and c.kind in ("variabel", "fix") and not m.card else None
    s.commit()
    return _redirect(f"{URL}#m{mid}", "Karte gespeichert" if m.card else "Lastschrift gespeichert")
