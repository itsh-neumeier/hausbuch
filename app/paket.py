"""Buchungspaket: Aufträge zwischen eigenen Konten arbeitet die App Posten für Posten als Umbuchung ab.

Umbuchungen bucht die Bank sofort, Sammelaufträge nicht. Der Stand steht je Posten in der Datenbank und wird vor dem Senden
gesetzt: Bricht die Verbindung ab, ist der Posten „unklar“ und wird nie von selbst noch einmal geschickt."""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from .db import ReserveEntry, SepaExport, SessionLocal

SENT, UNCLEAR = "gesendet", "unklar"
MAX_REFUSED = 3  # so viele Ablehnungen in Folge, dann ist Schluss (z. B. Konto nicht gedeckt)


def linked(e: ReserveEntry) -> bool:
    return bool(e.bank_line_id or e.main_line_id)


def entries(s: Session, ex: SepaExport) -> list[ReserveEntry]:
    return s.query(ReserveEntry).filter(ReserveEntry.export_id == ex.id).order_by(ReserveEntry.id).all()


def info(s: Session, ex: SepaExport) -> dict:
    """Stand des Pakets: gebucht, unklar, noch offen (Anzahl und Summe)."""
    es = entries(s, ex)
    unclear = [e for e in es if e.send_state == UNCLEAR and not linked(e)]
    sent = [e for e in es if e.send_state == SENT or linked(e)]
    rest = [e for e in es if e not in unclear and e not in sent]
    total = lambda xs: round(sum(abs(e.amount) for e in xs), 2)  # noqa: E731
    return {"n": len(es), "sent": len(sent), "unclear": len(unclear), "unclear_sum": total(unclear),
            "rest": len(rest) if es else ex.count, "rest_sum": total(rest) if es else ex.total}


def touched(s: Session, ex: SepaExport) -> bool:
    i = info(s, ex)
    return bool(i["sent"] or i["unclear"])


def claim(entry_id: int) -> bool:
    """Posten vor dem Senden belegen; False = schon gebucht oder unklar, nicht senden."""
    with SessionLocal() as s:
        n = s.query(ReserveEntry).filter(ReserveEntry.id == entry_id, (ReserveEntry.send_state == "") |
                                         ReserveEntry.send_state.is_(None), ReserveEntry.bank_line_id.is_(None),
                                         ReserveEntry.main_line_id.is_(None)).update(
            {ReserveEntry.send_state: UNCLEAR}, synchronize_session=False)
        s.commit()
        return n == 1


def mark(entry_id: int, state: str, by: str = "FinTS") -> None:
    """Ergebnis sofort sichern; mit dem letzten Posten gilt der ganze Auftrag als ausgeführt."""
    from datetime import date

    from . import reserves

    with SessionLocal() as s:
        if (e := s.get(ReserveEntry, entry_id)) is not None:
            e.send_state = state
            if state == SENT:
                e.booking_date = date.today()
                s.flush()
                reserves._finish_exports(s, {e.export_id}, by)
            s.commit()


def matching(s: Session, ex: SepaExport, transfers: list) -> Optional[list[ReserveEntry]]:
    """Zu jeder Überweisung der Datei ihr Posten (Referenz und Betrag); None, wenn beides nicht genau zusammenpasst."""
    left = entries(s, ex)
    if not transfers or len(left) != len(transfers):
        return None
    out = []
    for t in transfers:
        e = next((e for e in left if e.e2e == t.end_to_end and abs(abs(e.amount) - t.amount) < 0.005), None)
        if e is None:
            return None
        left.remove(e)
        out.append(e)
    return out
