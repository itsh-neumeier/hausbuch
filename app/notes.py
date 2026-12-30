"""Bemerkungen zu Umsätzen: ein Text je Umsatz, für alle eigenen Konten, dazu die Übersicht aller Bemerkungen.

Der Text hängt am Umsatz und bleibt beim Buchen einer Vormerkung erhalten. Verschwindet eine Vormerkung (nie gebucht), bleibt
die Bemerkung mit den damaligen Angaben stehen. Bei Umbuchungen zwischen eigenen Konten gilt sie für beide Seiten."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from . import sepa
from .accounts import _page, _redirect, current
from .db import AccountTxn, TxnNote, get_session

router = APIRouter()
MAX_LEN = 1000


def _plain(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


class Notes:
    """Bemerkungen zu Umsätzen nachschlagen, bei Umbuchungen auch über die Gegenseite."""

    def __init__(self, s: Session):
        rows = s.query(TxnNote, AccountTxn).join(AccountTxn, AccountTxn.id == TxnNote.txn_id).all()
        self.by_txn = {n.txn_id: n for n, _ in rows}
        self.sides: dict[tuple, list] = {}
        for n, t in rows:
            if t.iban:
                self.sides.setdefault((sepa.normalize_iban(t.iban), t.account_iban, round(-t.amount, 2)), []).append((n, t))

    def get(self, t: AccountTxn) -> Optional[TxnNote]:
        if (n := self.by_txn.get(t.id)) is not None or not t.iban:
            return n
        for n, o in self.sides.get((t.account_iban, sepa.normalize_iban(t.iban), round(t.amount, 2)), []):
            near = not (o.booking_date and t.booking_date) or abs((o.booking_date - t.booking_date).days) <= 5
            if near and ((t.e2e and t.e2e == o.e2e) or _plain(t.purpose) == _plain(o.purpose)):
                return n
        return None


def detach(s: Session, txn_id: int) -> None:
    """Umsatz wird gelöscht (Vormerkung ohne Buchung): Bemerkung behalten, aber lösen – die ID kann neu vergeben werden."""
    s.query(TxnNote).filter(TxnNote.txn_id == txn_id).update({TxnNote.txn_id: None})


def save(s: Session, t: AccountTxn, text: str, author: str = "") -> str:
    text = "\n".join(" ".join(line.split()) for line in str(text or "").strip().splitlines())[:MAX_LEN].strip()
    n = Notes(s).get(t)
    if not text:
        if n is not None:
            s.delete(n)
            s.commit()
            return "Bemerkung gelöscht"
        return "Keine Bemerkung eingegeben"
    if n is None:
        n = TxnNote(txn_id=t.id)
        s.add(n)
    if n.text != text:
        n.text, n.author, n.updated_at = text, author[:100], datetime.now()
    n.account_iban, n.booking_date, n.amount, n.title = t.account_iban, t.booking_date, t.amount, (t.name or t.purpose or "")[:200]
    s.commit()
    return "Bemerkung gespeichert"


@router.post("/admin/finanzen/kommentar/{tid}")
async def note_save(request: Request, tid: int, s: Session = Depends(get_session)):
    t = s.get(AccountTxn, tid)
    if t is None:
        raise HTTPException(404)
    form = await request.form()
    me = current(request)
    msg = save(s, t, str(form.get("text", "")), me.display if me else "")
    back = str(form.get("back", ""))
    if not back.startswith("/admin/finanzen") or "//" in back:
        back = "/admin/finanzen/kommentare"
    row = str(form.get("row", ""))  # angezeigte Zeile (bei Umbuchungen kann die Bemerkung an der Gegenbuchung hängen)
    return _redirect(f"{back.partition('#')[0]}#t{row if row.isdigit() else tid}", msg)


@router.post("/admin/finanzen/kommentare/{nid}/delete")
def note_delete(nid: int, s: Session = Depends(get_session)):
    """Bemerkung ohne Umsatz (Vormerkung kam nie zur Buchung) entfernen."""
    n = s.get(TxnNote, nid)
    if n is not None and n.txn_id is None:
        s.delete(n)
        s.commit()
    return _redirect("/admin/finanzen/kommentare", "Bemerkung gelöscht")


@router.get("/admin/finanzen/kommentare", response_class=HTMLResponse)
def notes_page(request: Request, q: str = "", s: Session = Depends(get_session)):
    from . import finance, konten
    from .banking import refresh_info

    finance.seed(s)
    matcher = finance.Matcher(s)
    ids = {i for (i,) in s.query(TxnNote.txn_id).filter(TxnNote.txn_id.isnot(None))}
    rows = konten.txn_rows(s, "", None, None, q, matcher=matcher, only=ids) if ids else []
    needle = " ".join(q.split()).lower()
    lost = [n for n in s.query(TxnNote).filter(TxnNote.txn_id.is_(None)).order_by(TxnNote.booking_date.desc(), TxnNote.id.desc())
            if needle in f"{n.text} {n.title}".lower()]
    return _page(request, "kommentare.html", groups=konten.by_day(rows, bundle=False), n=len(rows), lost=lost, q=q, any=bool(ids) or bool(lost), cats=matcher.cats,
                 fmt_iban=sepa.format_iban, konto=konten.label, bank_refresh=refresh_info(s), here="/admin/finanzen/kommentare")
