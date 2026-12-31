"""Startseite der Verwaltung („/admin“): Stand und Absprung zu Immobilie und Finanzen."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from . import scope, service
from .accounts import _page
from .db import Billing, Party, get_session, get_settings

router = APIRouter()
BILLINGS = "/admin/abrechnungen"


def setup_missing(s: Session) -> list[str]:
    st = get_settings(s)
    out = [label for key, label in (("entity_total", "Gesamtverbrauch-Entität"), ("entity_grid", "Zähler-Entität")) if not st[key]]
    return out if service.active_parties(s) else [*out, "Parteien"]


@router.get("/admin", response_class=HTMLResponse)
def start(request: Request, s: Session = Depends(get_session)):
    billings = scope.filter_query(s.query(Billing), Billing.building_id).order_by(Billing.period_start.desc(), Billing.id.desc()).all()
    drafts = [b for b in billings if b.status != "final"]
    todos = []
    if drafts:
        todos.append({"level": "mittel", "title": f"{len(drafts)} Abrechnung abschließen" if len(drafts) == 1 else f"{len(drafts)} Abrechnungen abschließen",
                      "sub": ", ".join(b.title or f"{b.period_start:%m.%Y}" for b in drafts[:3]) + (" …" if len(drafts) > 3 else ""),
                      "href": f"/admin/billings/{drafts[0].id}" if len(drafts) == 1 else BILLINGS})
    if missing := setup_missing(s):
        todos.append({"level": "niedrig", "title": "Noch einzurichten", "sub": ", ".join(missing),
                      "href": "/admin/settings" if scope.is_super() else "/admin/parties"})
    fin = None
    locked = getattr(request.state, "fin_locked", False)  # Beträge erst nach dem Fingerabdruck
    if scope.is_super() and not locked:
        from . import konten

        fin = konten.summary(s)
        todos = sorted(todos + konten.todos(s, fin["d"], fin["res"], fin["exports"]), key=lambda x: ["hoch", "mittel", "niedrig"].index(x["level"]))
    parties = scope.filter_query(s.query(Party).filter(Party.active.is_(True)), Party.building_id).count()
    return _page(request, "start.html", drafts=len(drafts), last=next((b for b in billings if b.status == "final"), None),
                 parties=parties, fin=fin, locked=locked, todos=todos, billings_url=BILLINGS)
