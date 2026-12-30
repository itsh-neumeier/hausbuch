"""Gegenrechnen: Geldeingänge (jemand zahlt eine Auslage zurück) mit Ausgaben des Hauptkontos verrechnen.

Ein Eingang kann auf mehrere Ausgaben verteilt werden und umgekehrt, auch mit Teilbeträgen. Der verrechnete Betrag zählt
in Limits, Budget und Monatsübersicht weder als Ausgabe noch als Einnahme; Umsätze und Kontostand bleiben unverändert.
Auch eine Umbuchung vom eigenen Konto (Rücklage, Selbstkredit) kann eine Ausgabe decken; Umbuchungen weg vom Hauptkonto
sind keine Ausgaben und werden nicht angeboten.
Vorgemerkte Umsätze sind ausgenommen, weil die Bank sie beim Buchen durch neue ersetzen kann."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from . import sepa
from .accounts import _page, _redirect
from .db import FinOffset, FinTxn, get_session
from .render import parse_float

router = APIRouter()
DAYS = 120  # so weit um die Buchung herum werden Gegenbuchungen angeboten


def nets(s: Session) -> dict[int, float]:
    """Korrektur je Umsatz-ID: bei Ausgaben positiv, bei Eingängen negativ (Betrag + Korrektur = zählt wirklich)."""
    out: dict[int, float] = defaultdict(float)
    for o in s.query(FinOffset):
        out[o.out_id] = round(out[o.out_id] + o.amount, 2)
        out[o.in_id] = round(out[o.in_id] - o.amount, 2)
    return out


def net(t: FinTxn, adj: dict[int, float]) -> float:
    return round(t.amount + adj.get(t.id, 0.0), 2) + 0.0


def partners(s: Session, ids: set[int]) -> dict[int, list[dict]]:
    """Gegenbuchungen je Umsatz-ID für die Anzeige."""
    out: dict[int, list[dict]] = defaultdict(list)
    if not ids:
        return out
    links = [o for o in s.query(FinOffset).order_by(FinOffset.id) if o.in_id in ids or o.out_id in ids]
    need = {i for o in links for i in (o.in_id, o.out_id)}
    txns = {t.id: t for t in s.query(FinTxn) if t.id in need} if need else {}
    own = own_name(s)
    for o in links:
        for a, b in ((o.in_id, o.out_id), (o.out_id, o.in_id)):
            if a in ids and b in txns:
                out[a].append({"t": txns[b], "amount": o.amount, "own": own(txns[b])})
    return out


def own_name(s: Session):
    """Funktion Umsatz → Name des eigenen Kontos auf der Gegenseite, leer bei Fremden."""
    from .konten import names, own_ibans

    nm, own = names(s), own_ibans(s)

    def name(t: FinTxn) -> str:
        iban = sepa.normalize_iban(t.iban)
        return (nm.get(iban) or "eigenes Konto") if iban and iban in own else ""

    return name


def waiting(s: Session, t: FinTxn) -> list[FinTxn]:
    """Vorgemerkte Gegenbuchungen: noch nicht wählbar, aber gut zu wissen, dass sie unterwegs sind."""
    own = own_name(s)
    q = s.query(FinTxn).filter(FinTxn.account_iban == t.account_iban, FinTxn.pending.is_(True),
                               FinTxn.amount < 0 if t.amount > 0 else FinTxn.amount > 0)
    return [x for x in q.order_by(FinTxn.id.desc()) if x.amount > 0 or not own(x)][:5]


def links_of(s: Session, t: FinTxn) -> dict[int, float]:
    """Verrechnete Beträge dieses Umsatzes: Gegenbuchung → Betrag."""
    mine, other = (FinOffset.in_id, "out_id") if t.amount > 0 else (FinOffset.out_id, "in_id")
    return {getattr(o, other): o.amount for o in s.query(FinOffset).filter(mine == t.id)}


def candidates(s: Session, t: FinTxn, everything: bool = False) -> list[dict]:
    """Mögliche Gegenbuchungen mit offenem Betrag: verrechnete zuerst, dann gleicher Betrag, dann die neuesten."""
    from .finance import Matcher

    adj, linked, own, matcher = nets(s), links_of(s, t), own_name(s), Matcher(s)
    q = s.query(FinTxn).filter(FinTxn.account_iban == t.account_iban, FinTxn.pending.isnot(True),
                               FinTxn.amount < 0 if t.amount > 0 else FinTxn.amount > 0)
    if not everything and t.booking_date:
        near = FinTxn.booking_date.between(t.booking_date - timedelta(days=DAYS), t.booking_date + timedelta(days=DAYS))
        q = q.filter(or_(near, FinTxn.id.in_(linked)))
    rows = []
    for x in q:
        used = linked.get(x.id, 0.0)
        free = round(abs(net(x, adj)) + used, 2)  # ohne diese Verrechnung noch frei
        if x.id not in linked and (free < 0.005 or (x.amount < 0 and own(x))):
            continue
        rows.append({"t": x, "cat": matcher.category(x), "used": used, "free": free, "own": own(x),
                     "same": abs(free - abs(t.amount)) < 0.005})
    rows.sort(key=lambda r: (not r["used"], not r["same"], -(r["t"].booking_date or date.min).toordinal(), -r["t"].id))
    return rows


def save(s: Session, t: FinTxn, picks: dict[int, float]) -> float:
    """Verrechnung dieses Umsatzes ersetzen; wirft ValueError, wenn Beträge nicht aufgehen. → verrechnete Summe"""
    adj, linked, own = nets(s), links_of(s, t), own_name(s)
    total = round(sum(picks.values()), 2)
    if total > abs(t.amount) + 0.004:
        raise ValueError(f"Zu viel verteilt: {_eur(total)} von {_eur(abs(t.amount))}")
    for oid, amount in picks.items():
        x = s.get(FinTxn, oid)
        if x is None or x.account_iban != t.account_iban or x.pending or t.pending or x.amount * t.amount >= 0:
            raise ValueError("Diese Buchung lässt sich nicht gegenrechnen")
        if oid not in linked and own(t if t.amount < 0 else x):
            raise ValueError("Umbuchungen auf eigene Konten zählen nicht als Ausgabe und lassen sich nicht gegenrechnen")
        free = round(abs(net(x, adj)) + linked.get(oid, 0.0), 2)
        if amount <= 0 or amount > free + 0.004:
            raise ValueError(f"{(x.name or x.purpose)[:40]}: möglich sind 0,01 € bis {_eur(free)}")
    s.query(FinOffset).filter((FinOffset.in_id if t.amount > 0 else FinOffset.out_id) == t.id).delete()
    for oid, amount in picks.items():
        s.add(FinOffset(in_id=t.id if t.amount > 0 else oid, out_id=oid if t.amount > 0 else t.id, amount=amount))
    s.commit()
    return total


def _eur(x: float) -> str:
    return f"{x:,.2f} €".replace(",", "_").replace(".", ",").replace("_", ".")


def _back(url: str) -> str:
    return url if url.startswith("/admin/finanzen") and "//" not in url and "\\" not in url else "/admin/finanzen/umsaetze"


@router.get("/admin/finanzen/gegenrechnen/{tid}", response_class=HTMLResponse)
def offset_page(request: Request, tid: int, back: str = "", alle: int = 0, s: Session = Depends(get_session)):
    t = s.get(FinTxn, tid)
    if t is None:
        raise HTTPException(404)
    return _page(request, "gegenrechnen.html", t=t, rows=[] if t.pending else candidates(s, t, bool(alle)),
                 back=_back(back), alle=alle, days=DAYS, own=own_name(s)(t), own_of=own_name(s), waiting=waiting(s, t))


@router.post("/admin/finanzen/gegenrechnen/{tid}")
async def offset_save(request: Request, tid: int, s: Session = Depends(get_session)):
    t = s.get(FinTxn, tid)
    if t is None:
        raise HTTPException(404)
    form = await request.form()
    back = _back(str(form.get("back", "")))
    picks = {int(i): round(parse_float(form.get(f"betrag_{i}")) or 0.0, 2) for i in form.getlist("pick") if str(i).isdigit()}
    try:
        total = save(s, t, picks)
    except ValueError as e:
        from urllib.parse import quote

        return _redirect(f"/admin/finanzen/gegenrechnen/{tid}?back={quote(back, safe='')}", f"Nicht gespeichert. {e}")
    return _redirect(back, f"{_eur(total)} gegengerechnet" if picks else "Gegenrechnung entfernt")
