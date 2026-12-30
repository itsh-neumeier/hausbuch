"""SEPA-Lastschriftmandate: aus den Abbuchungen erkennen, benennen und einer Kategorie zuordnen.

Jede Lastschrift trägt die Gläubiger-ID (wer bucht ab) und die Mandatsreferenz (welche Vereinbarung). Damit lassen sich
zwei Kundenkonten beim selben Händler unterscheiden, obwohl beide Abbuchungen gleich heißen."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from . import payee
from .accounts import _page, _redirect
from .db import AccountTxn, FinCategory, Mandate, get_session

router = APIRouter()
URL = "/admin/finanzen/lastschriften"
_NONE = {"NOTPROVIDED", "NONREF", "NICHTANGEGEBEN"}


def clean(ref: str) -> str:
    ref = re.sub(r"\s+", "", ref or "").upper()[:35]
    return "" if ref in _NONE else ref


def key(t) -> Optional[tuple]:
    return (t.creditor or "", t.mandate) if getattr(t, "mandate", "") else None


def sync(s: Session) -> int:
    """Neue Mandate aus den gespeicherten Abbuchungen anlegen."""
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
        self.by_key = {(m.creditor, m.ref): m for m in s.query(Mandate) if m.name or m.category_id}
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
    """Alle Mandate mit Empfänger, letzter Abbuchung und Summe der letzten zwölf Monate; unbenannte je Empfänger beieinander."""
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
    same: dict[str, int] = {}
    for r in out:
        same[r["title"].upper()] = same.get(r["title"].upper(), 0) + 1
    for r in out:
        r["several"] = same[r["title"].upper()] > 1  # mehrere Mandate beim selben Empfänger
    return sorted(out, key=lambda r: (not r["several"], r["title"].upper(), -(r["last"] or date.min).toordinal()))


@router.get(URL, response_class=HTMLResponse)
def mandates_page(request: Request, s: Session = Depends(get_session)):
    from . import finance, konten
    from .banking import refresh_info

    finance.seed(s)
    cats = [c for c in s.query(FinCategory).order_by(FinCategory.sort, FinCategory.id) if c.kind in ("variabel", "fix")]
    return _page(request, "lastschriften.html", rows=overview(s), cats=cats, konto=konten.label, fin=finance.finance_iban(s),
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
    m.category_id = c.id if c is not None and c.kind in ("variabel", "fix") else None
    s.commit()
    return _redirect(f"{URL}#m{mid}", "Lastschrift gespeichert")
