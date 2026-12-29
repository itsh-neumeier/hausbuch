"""Rechnungslauf: Leistungen (Fixkosten, feste Umlagen, Sonderpositionen) ohne Stromrechnung abrechnen.

Je Gebäude gibt es eine Vorlage (``Building.run_template``), mit der der nächste Monat vorbelegt wird:
``pick``    {Partei-ID: [refs]} – was je Partei berechnet wird
``refs``    Positionen, die es beim Speichern gab (später angelegte sind im nächsten Lauf angehakt)
``parties`` Parteien, die es beim Speichern gab (neue sind ebenfalls angehakt)
``extras``  Sonderpositionen, die jeden Monat wiederkommen
``to``      Rechnung nur an diese Parteien (leer = alle)
``mode``    voraus | abrechnung, ``label`` Bezeichnung
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from . import service
from .db import Billing, Building
from .render import parse_float

NOTHING = {"0": []}  # Auswahl „keine Position“ (ein leeres dict hieße: alle)
SPLITS = {"each": "Betrag je Partei", "equal": "gleichmäßig aufteilen", "area": "nach Wohnfläche aufteilen"}


@dataclass
class Run:
    """Zustand der Eingabemaske bzw. ein auszuführender Lauf."""

    bld: Building
    start: date
    mode: str
    label: str
    run_id: str = ""
    checked: set[tuple[int, str]] = field(default_factory=set)
    to: list[int] = field(default_factory=list)  # Rechnung nur an diese Parteien, leer = alle
    extras: list[dict] = field(default_factory=list)  # dazu keep (in die Vorlage) und tpl (stammt aus der Vorlage)
    billed_extras: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def title(self) -> str:
        return service.run_title(self.mode, self.label)

    @property
    def pick(self) -> dict:
        out: dict[str, list[str]] = {}
        for pid, ref in sorted(self.checked):
            if self.to and pid not in self.to:
                continue
            out.setdefault(str(pid), []).append(ref)
        return out or dict(NOTHING)


def default_month(mode: str, today: Optional[date] = None) -> date:
    """Vorauszahlung: laufender Monat, ab dem 16. der nächste. Abrechnung: Vormonat."""
    first = (today or date.today()).replace(day=1)
    if mode != "voraus":
        return (first - timedelta(days=1)).replace(day=1)
    return first if (today or date.today()).day <= 15 else (first + timedelta(days=32)).replace(day=1)


def parse_month(value, mode: str) -> date:
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", str(value or "").strip())
    if m and 2000 <= int(m[1]) <= 2100 and 1 <= int(m[2]) <= 12:
        return date(int(m[1]), int(m[2]), 1)
    return default_month(mode)


def default_label(bld: Building) -> str:
    return (bld.run_template or {}).get("label") or (service.bill_label(bld) if bld.kind == "leistungen" else "Leistungen")


def _billing(s: Session, run: Run) -> Billing:
    return Billing(kind="leistungen", run_mode=run.mode, run_label=run.label, run_id=run.run_id, pick=run.pick,
                   run_to=list(run.to),
                   extras=[{k: x[k] for k in ("id", "name", "amount", "mode", "party_ids")} for x in run.extras],
                   building_id=run.bld.id, period_start=run.start, period_end=service._month_end(run.start),
                   title=f"{run.title} {run.start:%m/%Y}", grid_kwh=None, energy_cost_net=0.0, fixed_cost_net=0.0,
                   spot_price_ct=0.0, battery_rate_ct=0.0, pv_rate_ct=0.0, vat_rate=service._vat(s),
                   values={}, values_meta={}, amounts={}, result={}, sent={}, notes="")


def grid(s: Session, bld: Building, start: date, exclude: Optional[int] = None) -> dict:
    """Alle ohne Messwerte berechenbaren Positionen je Partei mit Betrag und „schon abgerechnet in …“."""
    b = _billing(s, Run(bld, start, "abrechnung", ""))
    b.pick = {}
    result = service.recompute(s, b, daily=False, store=False, skip_billed=False)
    done = service.billed_lines(s, bld.id, start, exclude=exclude)
    rows: dict[str, dict] = {}
    for rp in result["parties"]:
        for l in rp["lines"]:
            r = rows.setdefault(l["ref"], {"ref": l["ref"], "name": l["label"], "cells": {}})
            r["cells"][rp["id"]] = {"amount": l["amount"], "note": l["note"], "billed": done.get((rp["id"], l["ref"]))}
    parties = [{"id": p.id, "name": p.name, "unit_id": p.unit_id, "area": p.area}
               for p in service.active_parties(s, bld.id)]
    return {"parties": parties, "rows": list(rows.values()), "warnings": result["warnings"], "done": done}


def _in_template(tpl: dict, pid: int, ref: str) -> bool:
    if not tpl or ref not in tpl.get("refs", []) or pid not in tpl.get("parties", []):
        return True
    return ref in (tpl.get("pick") or {}).get(str(pid), [])


def defaults(s: Session, bld: Building, start: date, mode: str = "", g: Optional[dict] = None) -> Run:
    """Vorbelegung aus der Vorlage; schon Abgerechnetes ist nicht angehakt."""
    tpl = bld.run_template or {}
    g = g or grid(s, bld, start)
    run = Run(bld, start, mode or tpl.get("mode") or "abrechnung", default_label(bld), run_id=secrets.token_hex(8),
              to=[int(p) for p in tpl.get("to") or []])
    run.checked = {(pid, r["ref"]) for r in g["rows"] for pid, c in r["cells"].items()
                   if c["billed"] is None and _in_template(tpl, pid, r["ref"])}
    for x in tpl.get("extras") or []:
        targets = [p["id"] for p in g["parties"] if not x["party_ids"] or p["id"] in x["party_ids"]]
        rest = [pid for pid in targets if (pid, f"x:{x['id']}") not in g["done"]]
        if len(rest) == len(targets):
            run.extras.append({**x, "keep": True, "tpl": True})
        elif rest and x["mode"] == "each":  # nur noch für die Parteien, die sie diesen Monat noch nicht bekommen haben
            run.extras.append({**x, "party_ids": rest, "keep": True, "tpl": True})
        else:
            run.billed_extras.append(x["name"])
    return run


def parse_extras(form, party_ids: set[int]) -> tuple[list[dict], list[str]]:
    """Sonderpositionen aus dem Formular (Zeilen x_idx) und Eingabefehler."""
    out, errors = [], []
    for i in form.getlist("x_idx"):
        name = " ".join(str(form.get(f"x_name_{i}", "")).split())[:120]
        raw = str(form.get(f"x_amount_{i}", "")).strip()
        amount = parse_float(raw, None)
        if not name and not raw:
            continue
        if not name:
            errors.append(f"Sonderposition über {raw} €: Bezeichnung fehlt.")
        elif not amount:
            errors.append(f"Sonderposition „{name}“: Betrag fehlt oder ist ungültig.")
        mode = str(form.get(f"x_mode_{i}", "each"))
        xid = str(form.get(f"x_id_{i}", ""))
        out.append({"id": xid if re.fullmatch(r"[0-9a-f]{8}", xid) else secrets.token_hex(4), "name": name,
                    "amount": round(amount or 0.0, 2), "mode": mode if mode in SPLITS else "each",
                    "party_ids": [int(p) for p in form.getlist(f"x_party_{i}") if str(p).isdigit() and int(p) in party_ids],
                    "keep": form.get(f"x_keep_{i}") == "1", "tpl": form.get(f"x_tpl_{i}") == "1"})
    return out, errors


def parse_to(form, g: dict) -> list[int]:
    ids = {p["id"] for p in g["parties"]}
    return sorted({int(v) for v in form.getlist("to") if str(v).isdigit()} & ids)


def parse_pick(form, g: dict) -> set[tuple[int, str]]:
    valid = {(pid, r["ref"]) for r in g["rows"] for pid in r["cells"]}
    got = set()
    for v in form.getlist("pick"):
        pid, _, ref = str(v).partition("|")
        if pid.isdigit() and (int(pid), ref) in valid:
            got.add((int(pid), ref))
    return got


def from_form(s: Session, bld: Building, form, g: Optional[dict] = None) -> Run:
    mode = "voraus" if form.get("mode") == "voraus" else "abrechnung"
    start = parse_month(form.get("month"), mode)
    g = g or grid(s, bld, start)
    run = Run(bld, start, mode, " ".join(str(form.get("label", "")).split())[:60],
              run_id=str(form.get("run_id", ""))[:32])
    run.to = parse_to(form, g)
    run.checked = parse_pick(form, g)
    run.extras, run.errors = parse_extras(form, {p["id"] for p in g["parties"]})
    return run


def preview(s: Session, run: Run) -> dict:
    return service.recompute(s, _billing(s, run), daily=False, store=False)


def create(s: Session, run: Run) -> Optional[Billing]:
    """Entwurf anlegen; None, wenn nichts zu berechnen ist."""
    b = _billing(s, run)
    if not service.recompute(s, b, daily=False)["parties"]:
        return None
    s.add(b)
    s.commit()
    return b


def save_template(s: Session, run: Run, g: dict) -> None:
    """Lauf als Vorlage merken. Diesen Monat schon Abgerechnetes und Parteien ohne Rechnung behalten ihren Stand;
    Sonderpositionen kommen nur mit, wenn das bestätigt wurde (``keep``)."""
    old = run.bld.run_template or {}
    pick: dict[str, list[str]] = {}
    for r in g["rows"]:
        for pid, c in r["cells"].items():
            on = (pid, r["ref"]) in run.checked
            if (not on and c["billed"] is not None) or (run.to and pid not in run.to):
                on = _in_template(old, pid, r["ref"])
            if on:
                pick.setdefault(str(pid), []).append(r["ref"])
    billed_refs = {ref for _, ref in g["done"]}  # diesen Monat (teilweise) berechnet: Vorlage nicht verkleinern
    kept = [x for x in old.get("extras") or [] if f"x:{x['id']}" in billed_refs]
    now = {x["id"] for x in kept}
    kept += [{k: x[k] for k in ("id", "name", "amount", "mode", "party_ids")} for x in run.extras
             if x["keep"] and x["id"] not in now]
    run.bld.run_template = {"mode": run.mode, "label": run.label, "to": list(run.to), "pick": pick, "refs": [r["ref"] for r in g["rows"]],
                            "parties": [p["id"] for p in g["parties"]], "extras": kept,
                            "saved": datetime.now().isoformat(timespec="minutes")}
    s.commit()
