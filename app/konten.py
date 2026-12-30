"""Eigene Konten: Klartextnamen je IBAN und Umsatzansicht je Konto (von → an mit Name und IBAN).

Namen werden am Bankzugang je Konto gepflegt (Finanzen → Bankzugang) und überall unter Finanzen angezeigt. Die
Umsätze aller Konten (auch Tagesgeld, Sparkonten, Kinderkonten) werden beim Abruf bzw. Datei-Import gespeichert;
vorgemerkte Umsätze werden beim Buchen ersetzt.
"""

from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Iterable, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from . import payee, scope, sepa
from .accounts import _page, _redirect
from .db import AccountTxn, BankAccess, Building, Mandate, SessionLocal, get_session

router = APIRouter()
_names: Optional[dict] = None
_names_at = 0.0
TTL = 15  # Sekunden – Namen ändern sich selten


# --------------------------------------------------------------------------- Namen
def invalidate() -> None:
    global _names
    _names = None


def names(s: Optional[Session] = None) -> dict[str, str]:
    """IBAN → Klartextname (eigener Name, sonst Rolle in der App bzw. Produkt der Bank)."""
    global _names, _names_at
    if _names is not None and time.time() - _names_at < TTL:
        return _names
    own = s is None
    s = s or SessionLocal()
    try:
        out: dict[str, str] = {}
        for b in s.query(Building).order_by(Building.id):
            if b.account_iban:
                out.setdefault(sepa.normalize_iban(b.account_iban), f"Hauptkonto {b.code or b.name}".strip())
            if b.reserve_iban:
                out.setdefault(sepa.normalize_iban(b.reserve_iban), f"Rücklagenkonto {b.code or b.name}".strip())
        for a in s.query(BankAccess).order_by(BankAccess.id):
            for x in a.accounts or []:
                iban = x.get("iban", "")
                if x.get("alias"):
                    out[iban] = x["alias"]
                else:
                    out.setdefault(iban, " ".join(v for v in (x.get("product") or x.get("type") or "Konto",
                                                              (x.get("owner") or "").split(" ")[0]) if v))
        _names, _names_at = out, time.time()
        return out
    finally:
        if own:
            s.close()


def label(iban: str, fallback: str = "") -> str:
    iban = sepa.normalize_iban(iban)
    return names().get(iban, "") or fallback


def own_ibans(s: Session) -> set:
    return {x.get("iban") for a in s.query(BankAccess) for x in (a.accounts or [])} | set(names(s))


# --------------------------------------------------------------------------- Umsätze speichern
def store(s: Session, txns: list, snapshot: Optional[set] = None) -> int:
    """Umsätze aller eigenen Konten speichern (Dubletten über den Fingerabdruck, Vormerkungen ersetzen)."""
    from . import mandate, notes
    from .bankimport import match_pending

    def sepa_info(row, t):  # Mandat auch bei schon gespeicherten Umsätzen nachtragen
        if ref := mandate.clean(t.mandate):
            row.mandate, row.creditor = ref, mandate.clean(t.creditor)

    by_acc: dict[str, list] = {}
    for t in txns:
        iban = sepa.normalize_iban(t.account_iban)
        if iban:
            by_acc.setdefault(iban, []).append(t)
    new = 0
    for iban, items in by_acc.items():
        stored = {r.digest: r for r in s.query(AccountTxn).filter(AccountTxn.account_iban == iban)}
        seen, batch = set(stored), {t.digest for t in items}
        # Dieselbe Buchung aus anderer Quelle (Datei/Abruf, andere camt-Version) hat einen anderen Fingerabdruck
        soft = defaultdict(list)
        for r in stored.values():
            if not r.pending and r.digest not in batch:
                soft[soft_key(iban, r.booking_date, r.amount, r.purpose)].append(r)
        open_p = s.query(AccountTxn).filter(AccountTxn.account_iban == iban, AccountTxn.pending.is_(True)).all()
        kept = set()
        for t in items:
            if t.digest in seen:
                kept |= {p.id for p in open_p if p.digest == t.digest}
                if t.digest in stored:
                    sepa_info(stored[t.digest], t)
                continue
            seen.add(t.digest)
            twins = [] if t.pending else soft[soft_key(iban, t.booking_date, t.amount, t.purpose)]
            twin = next((r for r in twins if r.source != t.source[:20]), None)
            if twin is not None:
                twins.remove(twin)
                sepa_info(twin, t)
                continue
            old = None if t.pending else match_pending([p for p in open_p if p.id not in kept], t)
            if old is not None:
                old.booking_date, old.amount, old.digest, old.pending = t.booking_date, t.amount, t.digest, False
                old.name, old.iban, old.purpose = t.name[:200] or old.name, t.iban[:34] or old.iban, t.purpose[:2000]
                old.e2e, old.info = t.e2e[:100], t.info[:100]
                sepa_info(old, t)
                open_p.remove(old)
                continue
            s.add(AccountTxn(account_iban=iban, booking_date=t.booking_date, amount=t.amount, name=t.name[:200],
                             iban=t.iban[:34], purpose=t.purpose[:2000], e2e=t.e2e[:100], info=t.info[:100],
                             pending=bool(t.pending), digest=t.digest, source=t.source[:20],
                             mandate=mandate.clean(t.mandate), creditor=mandate.clean(t.creditor)))
            new += 1
        if snapshot and iban in snapshot:
            for p in open_p:
                if p.id not in kept:
                    notes.detach(s, p.id)
                    s.delete(p)
    mandate.sync(s)
    s.commit()
    return new


# --------------------------------------------------------------------------- Web
def accounts_list(s: Session) -> list[dict]:
    out, seen = [], set()
    for a in s.query(BankAccess).order_by(BankAccess.id):
        for x in a.accounts or []:
            out.append({**x, "name": label(x["iban"]), "access": a.name})
            seen.add(x["iban"])
    for iban, nm in names(s).items():
        if iban not in seen:
            out.append({"iban": iban, "name": nm, "access": ""})
    return out


MONTHS = ["", "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November",
          "Dezember"]
DAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
PAGE = 150  # Umsätze je Seite („weitere anzeigen“)


def soft_key(iban: str, day, amount: float, purpose: str) -> tuple:
    return iban, day, round(amount or 0, 2), re.sub(r"[^A-Z0-9]", "", (purpose or "").upper())[:40]


def backfill(s: Session) -> int:
    """Einmalig: ältere Umsätze aus Finanzplanung und Rücklagen-Abgleich in die Kontoumsätze übernehmen. Die gab es
    dort schon, bevor alle Konten gespeichert wurden – sonst fehlte in der Umsatzansicht die Vergangenheit."""
    from .db import BankLine, FinTxn, get_settings, save_settings

    if get_settings(s).get("acct_backfill") == "1":
        return 0
    ibans = {}
    for b in s.query(Building):
        ibans[(b.id, "main")] = sepa.normalize_iban(b.account_iban)
        ibans[(b.id, "reserve")] = sepa.normalize_iban(b.reserve_iban)
    new = 0
    for model, acc in ((FinTxn, lambda r: r.account_iban), (BankLine, lambda r: ibans.get((r.building_id, r.account), ""))):
        have = list(s.query(AccountTxn))
        digests = {(t.account_iban, t.digest) for t in have}
        left = Counter(soft_key(t.account_iban, t.booking_date, t.amount, t.purpose) for t in have)
        rows = [(acc(r), r) for r in s.query(model).filter(model.pending.isnot(True)).order_by(model.id)]
        todo = []
        for iban, r in rows:
            if (iban, r.digest) in digests:
                left[soft_key(iban, r.booking_date, r.amount, r.purpose)] -= 1
            elif iban:
                todo.append((iban, r))
        for iban, r in todo:
            k = soft_key(iban, r.booking_date, r.amount, r.purpose)
            if left[k] > 0:  # schon da, nur anderer Fingerabdruck (z. B. andere camt-Version)
                left[k] -= 1
                continue
            s.add(AccountTxn(account_iban=iban, booking_date=r.booking_date, amount=r.amount, name=r.name, iban=r.iban,
                             purpose=r.purpose, e2e=getattr(r, "e2e", "") or "", info=getattr(r, "info", "") or "",
                             digest=r.digest, source="alt"))
            new += 1
        s.commit()
    save_settings(s, {"acct_backfill": "1"})
    return new


def span(zeit: str, today: Optional[date] = None) -> tuple[Optional[date], Optional[date]]:
    """Zeitraum aus der Auswahl: „90“ = letzte 90 Tage, „2026-12“ = Monat, „0“ = alles."""
    today = today or date.today()
    if m := re.fullmatch(r"(\d{4})-(\d{2})", zeit or ""):
        y, mo = int(m[1]), int(m[2])
        if 1 <= mo <= 12:
            nxt = date(y + mo // 12, mo % 12 + 1, 1)
            return date(y, mo, 1), nxt - timedelta(days=1)
    if m := re.fullmatch(r"(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})", zeit or ""):  # Finanzmonat: von_bis
        try:
            return date.fromisoformat(m[1]), date.fromisoformat(m[2])
        except ValueError:
            pass
    days = int(zeit) if (zeit or "").isdigit() else 90
    return (today - timedelta(days=min(days, 36500)), None) if days else (None, None)


def day_label(d: Optional[date], today: Optional[date] = None) -> str:
    today = today or date.today()
    if d is None:
        return "Ohne Datum"
    if d == today:
        return "Heute"
    if d == today - timedelta(days=1):
        return "Gestern"
    return f"{DAYS[d.weekday()]}, {d:%d.%m.%Y}"


def _collapse(rows: list) -> tuple[list, dict]:
    """Alle Konten zusammen: Umbuchungen zwischen eigenen Konten nur einmal zeigen (Abgang), nicht auch den Zugang.
    → Zeilen, ausgeblendeter Zugang je ID des Abgangs"""
    out_side: dict[tuple, list] = defaultdict(list)
    for t in rows:
        if t.amount < 0 and t.iban:
            out_side[(t.account_iban, sepa.normalize_iban(t.iban), round(-t.amount, 2))].append(t)
    keep, hidden = [], {}
    for t in rows:
        if t.amount > 0 and t.iban:
            outs = out_side.get((sepa.normalize_iban(t.iban), t.account_iban, round(t.amount, 2)), [])
            hit = next((i for i, o in enumerate(outs) if o.booking_date is None
                        or t.booking_date is None or abs((o.booking_date - t.booking_date).days) <= 5), None)
            if hit is not None:
                hidden[outs.pop(hit).id] = t
                continue
        keep.append(t)
    return keep, hidden


# Zahlungsarten im Filter: jeder Umsatz gehört zu genau einer, „alles außer Karten“ sind also alle übrigen
PAY_TYPES = {"lastschrift": "Lastschriften", "dienst": "PayPal, Klarna & Co.", "ueberweisung": "Überweisungen & Daueraufträge",
             "eingang": "Gutschriften & Gehalt", "umbuchung": "Umbuchungen zwischen eigenen Konten", "sonst": "Gebühren & Sonstiges"}
NO_CARD = "ohne-ec"  # Kurzform für alle Arten außer Karten
MARKS = {"notiz": "mit Bemerkung", "vorgemerkt": "vorgemerkt", "gegen": "gegengerechnet"}


def pay_type(t, m, internal: bool) -> str:
    """Zahlungsart eines Umsatzes: „ec“ oder ein Schlüssel aus PAY_TYPES."""
    from . import mandate

    info = (t.info or "").upper().replace("Ü", "UE")
    if internal:
        return "umbuchung"
    if mandate.is_card(t, m):
        return "ec"
    if payee.service(t):
        return "dienst"
    if m is not None or t.mandate or "LASTSCHR" in info:
        return "lastschrift"
    if t.amount > 0:
        return "eingang"
    return "ueberweisung" if t.iban or re.search(r"UEBERW|DAUERAUF", info) else "sonst"


def txn_rows(s: Session, iban: str = "", start: Optional[date] = None, end: Optional[date] = None, q: str = "",
             art: str = "", kat: Iterable[int] = (), matcher=None, only: Optional[set] = None, karte: Iterable[str] = (),
             nur: Iterable[str] = (), von: float = 0.0, bis: float = 0.0) -> list[dict]:
    """Umsätze (ein Konto oder alle) mit Gegenseite, Kategorie und Lernvorschlag, neueste zuerst. ``only``: nur diese IDs.

    Innerhalb einer Filtergruppe genügt ein Treffer (mehrere Karten, mehrere Kategorien), die Gruppen gelten zusammen;
    die Merkmale ``nur`` müssen alle zutreffen. ``von``/``bis``: Betrag ohne Vorzeichen."""
    from . import finance, learn, mandate, notes, offsets
    from .db import FinTxn

    qry = s.query(AccountTxn)
    if iban:
        qry = qry.filter(AccountTxn.account_iban == iban)
    if start:
        qry = qry.filter(or_(AccountTxn.booking_date >= start, AccountTxn.booking_date.is_(None)))
    if end:
        qry = qry.filter(AccountTxn.booking_date <= end)
    rows = qry.order_by(AccountTxn.pending.desc(), AccountTxn.booking_date.desc(), AccountTxn.id.desc()).all()
    hidden: dict = {}
    if only is not None:
        rows = [t for t in rows if t.id in only]
    elif not iban:
        rows, hidden = _collapse(rows)
    remarks, mandates = notes.Notes(s), {(m.creditor, m.ref): m for m in s.query(Mandate)}
    kat, nur, karte = set(kat), set(nur), set(karte)
    types = karte | (set(PAY_TYPES) if NO_CARD in karte else set())
    card_ids = mandate.card_ids(s, karte)
    nm, own = names(s), own_ibans(s)
    # Kategorien gibt es für das Konto der Finanzplanung
    fin = finance.finance_iban(s)
    by_digest, by_soft = {}, defaultdict(list)
    if fin and any(t.account_iban == fin for t in [*rows, *hidden.values()]):
        matcher = matcher or finance.Matcher(s)
        fq = s.query(FinTxn).filter(FinTxn.account_iban == fin)
        if start:
            fq = fq.filter(or_(FinTxn.booking_date >= start - timedelta(days=5), FinTxn.booking_date.is_(None)))
        for f in fq.order_by(FinTxn.id):
            by_digest[f.digest] = f
            by_soft[soft_key(fin, f.booking_date, f.amount, f.purpose)].append(f)
    needle = " ".join(q.split()).lower()
    compact = needle.replace(" ", "")
    out, open_fin, adj = [], [], offsets.nets(s)

    def fin_txn(t):
        if t is None or t.account_iban != fin:
            return None
        f = by_digest.get(t.digest)
        if f is None and (c := by_soft.get(soft_key(fin, t.booking_date, t.amount, t.purpose))):
            f = c[0]
        return f

    for t in rows:
        m = mandates.get(mandate.key(t))
        other = sepa.normalize_iban(t.iban)
        internal = other in own
        if karte and pay_type(t, m, internal) not in types and not (m is not None and m.id in card_ids):
            continue
        if (von and abs(t.amount) < von - 0.004) or (bis and abs(t.amount) > bis + 0.004) or ("vorgemerkt" in nur and not t.pending):
            continue
        f = fin_txn(t)
        # Umbuchung aufs Hauptkonto: der Zugang dort deckt Ausgaben, auch wenn nur der Abgang in der Liste steht
        g = fin_txn(hidden.get(t.id)) if f is None else f
        if internal and g is not None and g.amount < 0 and g.id not in adj:
            g = None  # Umbuchung weg vom Hauptkonto ist keine Ausgabe
        cat = matcher.category(f) if f is not None else None
        if art == "ein" and (t.amount <= 0 or (internal and not iban)):
            continue
        if art == "aus" and (t.amount >= 0 or (internal and not iban)):
            continue
        off = adj.get(g.id, 0.0) if g is not None else 0.0
        done = bool(off) and not offsets.net(g, adj)  # ganz gegengerechnet → braucht keine Kategorie
        if art == "offen" and (f is None or cat is not None or internal or done):
            continue
        if kat and (cat is None or cat.id not in kat):
            continue
        r = {"t": t, "iban": t.account_iban, "account": nm.get(t.account_iban, "Konto"), "other_iban": other,
             "internal": internal, "title": (nm.get(other) if internal else "") or payee.label(t) or t.info or "Umsatz",
             "shop": payee.merchant(t),
             "cat": cat, "show_cat": cat is not None and not (internal and finance.is_transfer_cat(cat)), "fin": f, "gegen": g, "sugg": None, "off": off if g is None or g.amount * t.amount > 0 else -off, "done": done, "links": [],
             "note": remarks.get(t) or (remarks.get(hidden[t.id]) if t.id in hidden else None)}
        if ("notiz" in nur and not r["note"]) or ("gegen" in nur and not off):
            continue
        r["mandate"], r["card"] = m, mandate.is_card(t, m)
        if m is not None and m.name and not m.card:  # Karte steht in der zweiten Zeile
            r["title"] += f" · {m.name}"
        if needle:
            hay = " ".join([r["title"], (f"{m.card} · Karte {m.name}" if m.card else m.ref) if m else "", t.name, t.purpose, t.info, cat.name if cat else "", r["note"].text if r["note"] else ""]).lower()
            money = f"{abs(t.amount):.2f}".replace(".", ",")
            if needle not in hay and compact not in other.lower() and compact.replace(".", "") != money:
                continue
        if f is not None and cat is None and not internal and not done:
            open_fin.append(f)
        out.append(r)
    if open_fin:
        sg = learn.suggestions(s, matcher, open_fin)
        for r in out:
            if r["fin"] is not None:
                r["sugg"] = sg.get(r["fin"].id)
    links = offsets.partners(s, {r["gegen"].id for r in out if r["off"]})
    for r in out:
        if r["off"]:
            r["links"] = links[r["gegen"].id]
    return out


BUNDLE = 3  # ab so vielen gleichartigen Umbuchungen eines Tages steht nur eine aufklappbare Zeile da


def by_day(rows: list[dict], bundle: bool = True, unfold: bool = False) -> list[tuple[str, list]]:
    """Umsätze je Tag. Umbuchungen desselben Tages zwischen denselben Konten (z. B. die Zuführungen in die Töpfe) stehen
    beieinander: die erste trägt ``bundle`` (Anzahl, Summe), die letzte ``bundle_end``."""
    groups: list[tuple[str, list]] = []
    for r in rows:
        k = "Vorgemerkt" if r["t"].pending else day_label(r["t"].booking_date)
        if not groups or groups[-1][0] != k:
            groups.append((k, []))
        groups[-1][1].append(r)
    if not bundle:
        return groups
    out = []
    for day, items in groups:
        same: dict = {}
        for i, r in enumerate(items):
            key = (r["iban"], r["other_iban"], r["t"].amount > 0) if r["internal"] else i
            same.setdefault(key, []).append(r)
        for part in same.values():
            if len(part) >= BUNDLE:
                part[0]["bundle"] = {"n": len(part), "sum": round(sum(r["t"].amount for r in part), 2), "open": unfold,
                                     "notes": sum(bool(r["note"]) for r in part)}
                part[-1]["bundle_end"] = True
                for r in part:
                    r["bundled"] = True
        out.append((day, [r for part in same.values() for r in part]))
    return out


def first_lines(groups: list[tuple[str, list]], n: int) -> list[tuple[str, list]]:
    """Die ersten ``n`` sichtbaren Zeilen; ein Bündel zählt als eine und bleibt vollständig."""
    out, inside = [], False
    for day, items in groups:
        keep = []
        for r in items:
            if not inside:
                if n == 0:
                    break
                n -= 1
            inside = (inside or "bundle" in r) and "bundle_end" not in r
            keep.append(r)
        if keep:
            out.append((day, keep))
        if n == 0:
            break
    return out


def whole_days(rows: list[dict], n: int) -> int:
    """Seitenende auf das Tagesende schieben, damit kein Bündel mit halber Summe stehen bleibt."""
    day = lambda r: None if r["t"].pending else r["t"].booking_date  # noqa: E731
    while 0 < n < len(rows) and day(rows[n]) == day(rows[n - 1]):
        n += 1
    return min(n, len(rows))


def sums(rows: list[dict], single: bool) -> dict:
    """Summen der Auswahl; über alle Konten zählen eigene Umbuchungen nicht als Einnahme/Ausgabe."""
    rows, n = [r for r in rows if single or not r["internal"]], len(rows)
    vals = [r["t"].amount for r in rows]
    inc, out = round(sum(v for v in vals if v > 0), 2), round(sum(v for v in vals if v < 0), 2)
    return {"ein": inc, "aus": out, "saldo": round(inc + out, 2), "n": n,
            "off_ein": round(-sum(r["off"] for r in rows if r["off"] < 0), 2), "off_aus": round(sum(r["off"] for r in rows if r["off"] > 0), 2)}


def month_options(s: Session, iban: str = "") -> list[tuple[str, str]]:
    q = s.query(AccountTxn.booking_date).filter(AccountTxn.booking_date.isnot(None)).distinct()
    if iban:
        q = q.filter(AccountTxn.account_iban == iban)
    keys = sorted({d.strftime("%Y-%m") for (d,) in q}, reverse=True)[:36]
    return [(k, f"{MONTHS[int(k[5:])]} {k[:4]}") for k in keys]


class Filters:
    """Filter der Umsatzliste aus der Adresse; Unbekanntes fällt weg. Dient Liste, Konto und CSV."""

    def __init__(self, q: str = "", tage: str = "90", art: str = "", kat: list[str] = Query([]), karte: list[str] = Query([]),
                 nur: list[str] = Query([]), von: str = "", bis: str = ""):
        from .finance import parse_euro

        self.q, self.tage, self.art = q, tage, art
        self.kat = list(dict.fromkeys(int(k) for k in kat if k.isdecimal() and int(k)))
        self.karte = list(dict.fromkeys(k for k in karte if k.isdecimal() or k in ("ec", NO_CARD) or k in PAY_TYPES))
        self.nur = [k for k in MARKS if k in nur]
        self.von, self.bis = parse_euro(von), parse_euro(bis)
        if self.bis and self.von > self.bis:
            self.von, self.bis = self.bis, self.von

    def limit_cards(self, cards: list) -> None:
        """Karten anderer Konten verwerfen; „alle Karten“ schließt einzelne ein, die Kurzform wird ausgeschrieben."""
        ids = {v for v, _ in cards}
        self.karte = [k for k in self.karte if not k.isdecimal() or (k in ids and "ec" not in self.karte)]
        if NO_CARD in self.karte:
            self.karte = [k for k in self.karte if k != NO_CARD and k not in PAY_TYPES] + list(PAY_TYPES)

    def rows(self, s: Session, iban: str, matcher=None) -> list[dict]:
        start, end = span(self.tage)
        return txn_rows(s, iban, start, end, self.q, self.art, self.kat, matcher, karte=self.karte, nur=self.nur, von=self.von, bis=self.bis)

    def params(self) -> dict:
        euro = lambda v: f"{v:.2f}".replace(".", ",").removesuffix(",00") if v else ""  # noqa: E731
        # Alles außer Karten bleibt in der Adresse kurz
        karte = [NO_CARD] if set(self.karte) == set(PAY_TYPES) else self.karte
        return {"q": self.q, "tage": self.tage, "art": self.art, "kat": self.kat, "karte": karte, "nur": self.nur,
                "von": euro(self.von), "bis": euro(self.bis)}


def _txn_page(request: Request, s: Session, iban: str, f: Filters, n: int):
    from . import finance, mandate
    from .banking import refresh_info

    iban = sepa.normalize_iban(iban)
    accs = accounts_list(s)
    acct = next((a for a in accs if a["iban"] == iban), None)
    if iban and acct is None:
        raise HTTPException(404)
    finance.seed(s)
    matcher = finance.Matcher(s)
    start, end = span(f.tage)
    rng = f"{start:%d.%m.%Y} bis {end:%d.%m.%Y}" if "_" in f.tage and start and end else ""
    cards = mandate.card_options(s, iban)
    f.limit_cards(cards)
    f.kat = [k for k in f.kat if k in matcher.by_id]
    rows = f.rows(s, iban, matcher)
    n = max(PAGE, min(n, 5000))
    cut = whole_days(rows, n)
    params = {k: v for k, v in f.params().items() if v}
    enc = lambda p: urlencode({k: v for k, v in p.items() if v}, doseq=True)  # noqa: E731
    base = f"/admin/finanzen/konto/{iban}" if iban else "/admin/finanzen/umsaetze"
    link = lambda **kw: base + (("?" + p) if (p := enc({**params, **kw})) else "")  # noqa: E731
    without = lambda k, v: link(**{k: [x for x in getattr(f, k) if x != v]})  # noqa: E731
    # Aktive Filter als Marken zum Wegklicken
    label = {"ec": "Alle Karten", **PAY_TYPES, **dict(cards)}
    chips = [{"text": "Alles außer Karten", "href": link(karte="")}] if params.get("karte") == [NO_CARD] else \
        [{"text": label[k], "href": without("karte", k)} for k in f.karte]
    chips += [{"text": matcher.by_id[k].name, "color": matcher.by_id[k].color, "href": without("kat", k)} for k in f.kat]
    if f.von or f.bis:
        p = f.params()
        chips.append({"text": " ".join(x for x in (f"ab {p['von']} €" if f.von else "", f"bis {p['bis']} €" if f.bis else "") if x),
                      "href": link(von="", bis="")})
    chips += [{"text": MARKS[k], "href": without("nur", k)} for k in f.nur]
    total = s.query(AccountTxn.id).filter(*([AccountTxn.account_iban == iban] if iban else [])).first() is not None
    return _page(request, "umsaetze.html", acct=acct, accs=accs, groups=by_day(rows[:cut], unfold=bool(f.q.strip())), sums=sums(rows, bool(iban)),
                 shown=cut, q=f.q, tage=f.tage, rng=rng, f=f, fp_=f.params(), chips=chips, no_moves=["ec", *(k for k in PAY_TYPES if k != "umbuchung")], pay_types=PAY_TYPES, marks=MARKS, cards=cards, art=f.art,
                 total=total, link=link, keep=enc(params),
                 base=base, months=month_options(s, iban), cats=matcher.cats, fmt_iban=sepa.format_iban, more=n + PAGE,
                 query=enc({**params, "konto": iban}), bank_refresh=refresh_info(s), here=link())


@router.get("/admin/finanzen/konto")
def account_default():
    return _redirect("/admin/finanzen/umsaetze")


@router.get("/admin/finanzen/umsaetze", response_class=HTMLResponse)
def all_txns(request: Request, f: Filters = Depends(), n: int = PAGE, s: Session = Depends(get_session)):
    return _txn_page(request, s, "", f, n)


@router.get("/admin/finanzen/konto/{iban}", response_class=HTMLResponse)
def account_page(request: Request, iban: str, f: Filters = Depends(), n: int = PAGE, s: Session = Depends(get_session)):
    return _txn_page(request, s, iban, f, n)


@router.get("/admin/finanzen/umsaetze.csv")
def txns_csv(konto: str = "", f: Filters = Depends(), s: Session = Depends(get_session)):
    """Aktuelle Auswahl als CSV (Excel: Semikolon, UTF-8 mit BOM)."""
    import csv
    import io

    safe = lambda v: ("'" + v) if v[:1] in ("=", "+", "-", "@", "\t") else v  # noqa: E731 – keine Formeln aus Zwecken
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Datum", "Konto", "IBAN", "Gegenseite", "IBAN Gegenseite", "Verwendungszweck", "Kategorie", "Betrag", "Status", "Bemerkung", "Mandat/Karte"])
    for r in f.rows(s, sepa.normalize_iban(konto)):
        t = r["t"]
        w.writerow([f"{t.booking_date:%d.%m.%Y}" if t.booking_date else "", safe(r["account"]), r["iban"], safe(r["title"]),
                    r["other_iban"], safe(" ".join(t.purpose.split())), safe(r["cat"].name) if r["cat"] else "",
                    f"{t.amount:.2f}".replace(".", ","), "vorgemerkt" if t.pending else "gebucht",
                    safe(" ".join(r["note"].text.split())) if r["note"] else "", safe((f"{m.card} {m.name}".strip() if m.card else m.ref) if (m := r["mandate"]) else "")])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="umsaetze.csv"', "Cache-Control": "no-store"})


@router.post("/admin/bank/access/{aid}/names")
async def save_names(request: Request, aid: int, s: Session = Depends(get_session)):
    form = await request.form()
    acc = s.get(BankAccess, aid)
    if acc is None:
        raise HTTPException(404)
    accounts = []
    for x in acc.accounts or []:
        x = dict(x)
        x["alias"] = " ".join(str(form.get(f"alias_{x['iban']}", x.get("alias", ""))).split())[:60]
        x["no_sum"] = bool(form.get(f"aus_{x['iban']}"))  # zählt nicht zum Guthaben
        accounts.append(x)
    acc.accounts = accounts
    s.commit()
    invalidate()
    return _redirect(f"/admin/bank#bank-{aid}", "Konten gespeichert")


# --------------------------------------------------------------------------- Online-Banking: Übersicht, Zahlungsverkehr
def group(x: dict) -> str:
    t = (x.get("type") or "").lower()
    pr = f"{x.get('product', '')} {x.get('alias', '')}".lower()
    if "darlehen" in t or "kredit" in t or "darlehen" in pr or "baudarlehen" in pr:
        return "kredite"
    if any(k in t for k in ("spar", "festgeld", "depot")) or any(k in pr for k in ("spar", "tagesgeld", "festgeld")):
        return "sparen"
    return "konten"


GROUPS = [("konten", "Girokonten"), ("sparen", "Sparen & Tagesgeld"), ("kredite", "Kredite & Darlehen")]


def todos(s: Session, d: dict, res: list, exports: list) -> list[dict]:
    """„Zu erledigen“ auf der Übersicht – nur Punkte, bei denen wirklich etwas zu tun ist."""
    from . import banking, reserves
    from .db import AuditReport

    eur = lambda x: banking._de(abs(x)) + " €"  # noqa: E731
    out = []

    def add(level: str, title: str, sub: str, href: str) -> None:
        out.append({"level": level, "title": title, "sub": sub, "href": href})

    for a in s.query(BankAccess):
        j = banking.current_job(a.id)
        if j is not None and j.waiting and banking.may_answer(j):
            add("hoch", "Freigabe offen", f"{j.title} – in der TAN-App bestätigen", "/admin/finanzen/freigabe")
        if a.last_error:
            add("hoch", f"{a.name}: Abruf fehlgeschlagen", a.last_error[:120], "/admin/bank")
        elif a.accounts and (a.last_sync is None or (datetime.now() - a.last_sync).days >= 2):
            add("mittel", f"{a.name}: Umsätze nicht aktuell",
                f"letzter Abruf {a.last_sync:%d.%m.%Y}" if a.last_sync else "noch nie abgerufen", "/admin/bank")
    if d["risk"]:
        from .finance import risk_text

        add("mittel" if d["risk"] == "puffer" else "hoch", *risk_text(d), "/admin/finanzen/budget")
    if unclear := [e for e in exports if e["info"]["unclear"]]:
        add("hoch", "Umbuchung unklar", f"{eur(sum(e['info']['unclear_sum'] for e in unclear))} im Online-Banking prüfen",
            "/admin/finanzen/zahlung#auftraege")
    exports = [e for e in exports if not e["ex"].planned and e["info"]["rest"]]
    if exports:
        add("mittel", f"{len(exports)} Auftrag einreichen" if len(exports) == 1 else f"{len(exports)} Aufträge einreichen",
            eur(sum(e["info"]["rest_sum"] for e in exports)), "/admin/finanzen/zahlung#auftraege")
    for r in res:
        b, base = r["bld"], f"/admin/reserves?building={r['bld'].id}"
        if late := [t for t in reserves.transit(s, b, match=True) if t["late"]]:
            add("hoch", "Rücklagen: Geld nicht angekommen", f"{eur(sum(abs(t['sum']) for t in late))} eingereicht, aber nicht gebucht",
                base + "#toepfe")
        refunds = [x for x in reserves.open_refunds(s, b) if not x["probable"] and x["amount"] >= 0.01]
        if refunds:
            add("mittel", "Gutschriften aus Rücklagen holen",
                f"{len(refunds)} bezahlte Rechnungen, {eur(sum(x['amount'] for x in refunds))}", base + "#gutschriften")
        if not b.sepa_mail and (items := reserves.pending(s, b)):
            add("mittel", "Rücklagen überweisen", f"{len(items)} Zuführungen, {eur(sum(i.amount for i in items))}",
                base + "#zufuehren")
        if r["lines"]:
            add("niedrig", "Kontoabgleich", f"{r['lines']} Umsätze keinem Topf zugeordnet", base + "#abgleich")
        if r["negative"]:
            add("niedrig", "1 Topf im Minus" if len(r["negative"]) == 1 else f"{len(r['negative'])} Töpfe im Minus",
                f"zusammen {eur(sum(x['total'] for x in r['negative']))}", base + "#toepfe")
    own = own_ibans(s)
    from . import offsets

    adj = offsets.nets(s)
    unc = [t for t in d["txns"] if d["matcher"].category(t) is None and offsets.net(t, adj) and sepa.normalize_iban(t.iban) not in own]
    if unc:
        add("niedrig", "Umsätze ohne Kategorie", f"{len(unc)} im laufenden Zeitraum",
            f"/admin/finanzen/konto/{d['iban']}?art=offen")
    rep = s.query(AuditReport).order_by(AuditReport.id.desc()).first()
    if rep is not None:
        high = [i for i, f in enumerate(rep.findings or []) if f.get("schwere") == "hoch" and i not in (rep.done or [])]
        if high:
            add("niedrig", "Kassenprüfung", f"{len(high)} wichtige Befunde offen", f"/admin/pruefung/{rep.id}")
    if scope.is_banking():  # nur, was diese Rolle auch erledigen kann
        out = [x for x in out if not x["href"].startswith(("/admin/bank", "/admin/reserves", "/admin/pruefung"))]
    order = {"hoch": 0, "mittel": 1, "niedrig": 2}
    return sorted(out, key=lambda x: order[x["level"]])


def summary(s: Session) -> dict:
    """Guthaben, Kredite, Spielraum und Rücklagen für die Übersichten."""
    from . import banking, finance, reserves

    accs, left_out = [], []
    for a in accounts_list(s):  # vom Guthaben ausgeschlossene Konten zählen in keiner Summe mit
        (left_out if a.get("no_sum") else accs).append(a)
    grouped = []
    for key, title in GROUPS:
        items = [a for a in accs if group(a) == key]
        if items:
            known = [a["balance"] for a in items if a.get("balance") is not None]
            grouped.append({"key": key, "title": title, "items": items, "sum": round(sum(known), 2) if known else None})
    by = {g["key"]: g["sum"] or 0 for g in grouped}
    assets, loans = round(by.get("konten", 0) + by.get("sparen", 0), 2), round(by.get("kredite", 0), 2)
    finance.seed(s)
    d = finance.overview(s)
    res = []
    for b in s.query(Building).order_by(Building.id):
        if not b.reserve_iban:
            continue
        rows = reserves.balances(s, b)
        total = round(sum(r["total"] for r in rows), 2)
        res.append({"bld": b, "total": total, "bank": b.bank_reserve_balance, "lines": len(reserves.open_lines(s, b)),
                    "negative": [r for r in rows if r["total"] < -0.005 and not r["ref"].startswith("kr:")],
                    "diff": round(b.bank_reserve_balance - total, 2) if b.bank_reserve_balance is not None else None})
    return {"grouped": grouped, "left_out": left_out, "assets": assets, "loans": loans, "d": d, "res": res, "exports": banking.open_exports(s)}


@router.get("/admin/finanzen", response_class=HTMLResponse)
def home(request: Request, s: Session = Depends(get_session)):
    from . import banking

    x = summary(s)
    grouped, assets, loans, d, res, exports = (x[k] for k in ("grouped", "assets", "loans", "d", "res", "exports"))
    latest = txn_rows(s, "", date.today() - timedelta(days=45), None, matcher=d["matcher"])
    return _page(request, "finance_home.html", grouped=grouped, left_out=x["left_out"], assets=assets, loans=loans, net=round(assets + loans, 2),
                 groups=first_lines(by_day(latest), 8), d=d, res=res, todos=todos(s, d, res, exports), fmt_iban=sepa.format_iban,
                 budgets=sorted([b for b in d["budgets"] if b["cat"].budget], key=lambda b: -(b["used"] / b["cat"].budget))[:5],
                 cats=d["matcher"].cats, here="/admin/finanzen", bank_refresh=banking.refresh_info(s),
                 has_access=s.query(BankAccess).first() is not None)


def recipients(s: Session, limit: int = 40) -> list[dict]:
    """Empfänger bisheriger Überweisungen (wie Vorlagen im Online-Banking), häufigste zuerst."""
    own = own_ibans(s)
    found: dict[str, dict] = {}
    for t in s.query(AccountTxn).filter(AccountTxn.amount < 0, AccountTxn.iban != "", AccountTxn.name != "",
                                        AccountTxn.booking_date >= date.today() - timedelta(days=550)) \
            .order_by(AccountTxn.booking_date):
        iban = sepa.normalize_iban(t.iban)
        if iban in own or not sepa.iban_ok(iban):
            continue
        e = found.setdefault(iban, {"iban": iban, "n": 0})
        e["n"] += 1
        e["name"], e["purpose"], e["amount"] = t.name, " ".join(t.purpose.split())[:140], -t.amount
    return sorted(found.values(), key=lambda e: (-e["n"], e["name"]))[:limit]


@router.get("/admin/finanzen/zahlung", response_class=HTMLResponse)
def payments(request: Request, von: str = "", iban: str = "", name: str = "", betrag: str = "", zweck: str = "",
             s: Session = Depends(get_session)):
    """Zahlungsverkehr: Überweisung, Umbuchung zwischen eigenen Konten, offene Aufträge der App, Protokoll."""
    from . import banking, finance

    accesses = s.query(BankAccess).order_by(BankAccess.id).all()
    own = [{**x, "name": label(x["iban"], x.get("type") or "Konto"), "pin": bool(a.pin),
            "ext": banking.allows(x, "HKCCS") is not False, "um": banking.allows(x, "HKCCS") is not False
            or banking.allows(x, "HKCUM") is True} for a in accesses for x in (a.accounts or [])]
    main = finance.finance_iban(s)
    own.sort(key=lambda x: x["iban"] != main)  # Hauptkonto zuerst
    log = sorted(([dict(e, bank=a.name) for a in accesses for e in (a.log or [])
                   if any(k in e.get("m", "") for k in ("Auftrag", "Übertrag", "Überweisung", "Auffüllen", "eingereicht"))]),
                 key=lambda e: e["t"][6:10] + e["t"][3:5] + e["t"][0:2] + e["t"][11:], reverse=True)[:20]
    return _page(request, "zahlung.html", own=own, exports=banking.open_exports(s), de=banking._de,
                 fmt_iban=sepa.format_iban, today=date.today(), log=log, recipients=recipients(s),
                 pre={"von": sepa.normalize_iban(von), "iban": iban, "name": name, "betrag": betrag, "zweck": zweck},
                 bank_refresh=banking.refresh_info(s))


@router.get("/admin/finanzen/freigabe", response_class=HTMLResponse)
def release(request: Request, s: Session = Depends(get_session)):
    """TAN-Freigabe bzw. Empfängerprüfung des laufenden Bankvorgangs."""
    from . import banking

    waiting = [(a, j) for a in s.query(BankAccess).order_by(BankAccess.id)
               if (j := banking.current_job(a.id)) is not None and j.waiting and banking.may_answer(j)]
    if not waiting:
        return _redirect("/admin/finanzen", request.query_params.get("msg") or "Keine offene Freigabe.")
    return _page(request, "freigabe.html", waiting=waiting)
