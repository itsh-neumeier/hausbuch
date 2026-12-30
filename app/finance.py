"""Private Finanzplanung fürs Hauptkonto: Budgets je Kategorie und „Spielraum“ – wie viel bis Monatsende (bzw. bis
zum nächsten Gehalt) noch ausgegeben werden kann, ohne ins Minus zu gehen.

Grundlage sind die Umsätze und Kontostände aus dem CAMT-/CSV-Kontoauszug (derselbe Upload wie bei den Rücklagen).
* Kategorien ordnen Umsätze per Regel zu (Empfängername, ``zweck:…``, ``iban:…``); von Hand gesetzte Kategorie hat Vorrang.
* Wiederkehrende Einnahmen/Fixkosten (mind. 3 der letzten 4 Monate, ähnlicher Betrag) werden erkannt und – sofern im
  laufenden Zeitraum noch nicht gebucht – als erwartet eingeplant.
* Spielraum = tiefster voraussichtlicher Kontostand bis Periodenende (Kontostand + erwartete Eingänge − erwartete
  Fixkosten, tagesgenau) minus Puffer. Davon gehen die Rest-Budgets ab → „frei“.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median
from typing import Optional

from sqlalchemy.orm import Session

from . import payee, sepa
from .db import Building, FinBalance, FinCategory, FinTxn, get_settings, save_settings

KINDS = {"variabel": "Budget (variabel)", "fix": "Fixkosten", "einnahme": "Einnahmen", "ignorieren": "nicht zählen"}
OWN_RESERVE = "auto:ruecklagenkonto"

DEFAULTS = [  # Name, Art, Budget, Regeln (Empfängername; zweck:… im Verwendungszweck), Farbe
    ("Lebensmittel", "variabel", 0, "REWE, EDEKA, ALDI, LIDL, NETTO, PENNY, KAUFLAND, NORMA, GLOBUS, MARKTKAUF, "
     "E CENTER, TEGUT, DENNS, BAECKEREI, BAECKER, METZGEREI, METZGER, GETRAENKEMARKT, GETRAENKE, HOFLADEN", "#16a34a"),
    ("Drogerie & Apotheke", "variabel", 0, "DM, DM DROGERIE*, DROGERIEMARKT, ROSSMANN, MUELLER HANDELS, "
     "MULLER HANDELS, APOTHEKE, BUDNI",
     "#db2777"),
    ("Tanken", "variabel", 0, "ARAL, SHELL, ESSO, JET, TOTALENERGIES, AGIP, AVIA, OMV, TANKSTELLE", "#ea580c"),
    ("Online-Shopping", "variabel", 0, "AMAZON, PAYPAL, EBAY, ZALANDO, OTTO, TEMU, SHEIN, ADYEN", "#7c3aed"),
    ("Kleidung & Schuhe", "variabel", 0, "H M, TAKKO, ZARA, DEICHMANN, PRIMARK, KIK, SCHUHMODE, C A MODE", "#0891b2"),
    ("Haus & Garten", "variabel", 0, "OBI, HORNBACH, BAUHAUS, TOOM, HAGEBAU, IKEA, DEHNER, BAUMARKT", "#a16207"),
    ("Restaurant & Freizeit", "variabel", 0, "MCDONALDS, BURGER KING, LIEFERANDO, RESTAURANT, GASTHAUS, GASTHOF, "
     "PIZZERIA, CAFE, KINO", "#f59e0b"),
    ("Kinder", "variabel", 0, "SMYTHS, MYTOYS, BABYONE, SPIELWAREN, KITA, KINDERGARTEN", "#ec4899"),
    ("Bargeld", "variabel", 0, "GA NR*, zweck:BARGELDAUSZAHLUNG, zweck:GELDAUTOMAT, zweck:GA NR*", "#475569"),
    ("Kredit & Finanzierung", "fix", 0, "DARLEHEN, BAUSPARKASSE, SCHWAEBISCH HALL, WUESTENROT, LBS, zweck:DARLEHEN, "
     "zweck:TILGUNG", "#b91c1c"),
    ("Versicherungen", "fix", 0, "VERSICHERUNG, VERSICHERUNGEN, ALLIANZ, HUK, ERGO, DEVK, AXA, GOTHAER, DEBEKA, "
     "SIGNAL IDUNA, ZURICH, WWK", "#9333ea"),
    ("Energie, Telefon & Internet", "fix", 0, "TELEKOM, VODAFONE, TELEFONICA, AWATTAR, STADTWERKE, E ON", "#0d9488"),
    ("Abos & Mitgliedschaften", "fix", 0, "NETFLIX, SPOTIFY, DISNEY, APPLE, GOOGLE, MICROSOFT, HETZNER, STRATO, ADAC, "
     "FITNESS", "#6366f1"),
    ("Gebühren & Abgaben", "fix", 0, "KOMMUNALUNTERNEHMEN, LANDRATSAMT, LANDKREIS, FINANZAMT, GEMEINDE, "
     "BEITRAGSSERVICE, RUNDFUNK", "#64748b"),
    ("Rücklagen (Umbuchung)", "fix", 0, OWN_RESERVE, "#2563eb"),
    ("Gehalt", "einnahme", 0, "zweck:LOHN, zweck:GEHALT, zweck:BEZUEGE, zweck:ENTGELTABRECHNUNG", "#15803d"),
    ("Kindergeld & Elterngeld", "einnahme", 0, "FAMILIENKASSE, ELTERNGELD, ZBFS", "#22c55e"),
    ("Mieteinnahmen", "einnahme", 0, "zweck:MIETE", "#65a30d"),
]


def norm(text: str) -> str:
    """Großbuchstaben, Umlaute ausgeschrieben, Sonderzeichen → Leerzeichen."""
    t = sepa.clean(text or "", 500, umlauts=False).upper()
    return " " + " ".join(re.sub(r"[^A-Z0-9]+", " ", t).split()) + " "


def seed(s: Session) -> None:
    st = get_settings(s)
    if st.get("fin_seeded"):
        return
    if s.query(FinCategory).first() is None:
        for i, (name, kind, budget, rules, color) in enumerate(DEFAULTS):
            s.add(FinCategory(name=name, kind=kind, budget=budget, rules=rules, color=color, sort=i))
    save_settings(s, {"fin_seeded": "1"})
    s.commit()


def finance_iban(s: Session) -> str:
    st = get_settings(s)
    if st.get("fin_iban"):
        return sepa.normalize_iban(st["fin_iban"])
    b = s.query(Building).filter(Building.account_iban != "").order_by(Building.id).first()
    return sepa.normalize_iban(b.account_iban) if b else ""


def reserve_ibans(s: Session) -> set:
    return {sepa.normalize_iban(b.reserve_iban) for b in s.query(Building) if b.reserve_iban}


# --------------------------------------------------------------------------- Zuordnung
@dataclass
class Rule:
    field: str  # name | purpose | iban | reserve
    text: str
    rx: Optional[re.Pattern] = None


def parse_rules(text: str) -> list[Rule]:
    out = []
    for raw in re.split(r"[,\n;]", text or ""):
        raw = raw.strip()
        if not raw:
            continue
        if raw.lower() == OWN_RESERVE:
            out.append(Rule("reserve", raw))
            continue
        field = "name"
        for prefix, f in (("zweck:", "purpose"), ("iban:", "iban"), ("name:", "name")):
            if raw.lower().startswith(prefix):
                field, raw = f, raw[len(prefix):].strip()
        if field == "iban":
            out.append(Rule("iban", sepa.normalize_iban(raw)))
            continue
        prefix = raw.endswith("*")  # „GA NR*“: Wortanfang genügt (z. B. GA NR00002317)
        words = norm(raw.rstrip("*")).strip()
        if words:
            tail = "" if prefix else r"(?![A-Z0-9])"
            out.append(Rule(field, words, re.compile(r"(?<![A-Z0-9])" + re.escape(words) + tail)))
    return out


def holder_words(s: Session) -> set:
    """Namensteile des Inhabers des Hauptkontos."""
    from .db import BankAccess

    iban = finance_iban(s)
    names = [b.account_name for b in s.query(Building) if iban and sepa.normalize_iban(b.account_iban) == iban]
    names += [x.get("owner", "") for a in s.query(BankAccess) for x in (a.accounts or []) if iban and x.get("iban") == iban]
    return {w for n in names for w in norm(n or "").split()}


class Matcher:
    def __init__(self, s: Session):
        self.cats = s.query(FinCategory).order_by(FinCategory.sort, FinCategory.id).all()
        self.by_id = {c.id: c for c in self.cats}
        self.rules = [(c, parse_rules(c.rules)) for c in self.cats]
        self.reserve = reserve_ibans(s)
        self.cache: dict = {}
        from .learn import memory

        self.memory = memory(s)  # Lernspeicher: Empfänger → Kategorie
        from .audit import own_ibans

        self.own = own_ibans(s)
        self.holder = holder_words(s)
        self._s, self._net = s, None
        from .mandate import Book

        self.mandates = Book(s)
        from .db import BankLine, ReserveEntry

        # Sammelbuchungen nennen keinen Empfänger: dem Rücklagenkonto zugeordnete Umsätze sind trotzdem Umbuchungen
        self.booked = {d for (d,) in s.query(BankLine.digest).join(ReserveEntry, ReserveEntry.main_line_id == BankLine.id) if d}
        self.reserve_cat = next((c for c, rules in self.rules if any(r.field == "reserve" for r in rules)), None)

    def internal(self, t: FinTxn) -> bool:
        """Umbuchung zwischen eigenen Konten: Der Empfänger ist man selbst, sein Name sagt nichts über den Zweck."""
        return bool(t.iban) and sepa.normalize_iban(t.iban) in self.own

    def is_income(self, t: FinTxn) -> bool:
        """Eingang von jemandem, der unterm Strich zahlt (Arbeitgeber …) – keine Erstattung zu eigenen Ausgaben."""
        if (t.amount or 0) <= 0:
            return False
        from .learn import name_key

        if self._net is None:
            self._net = defaultdict(float)
            for x in self._s.query(FinTxn).filter(FinTxn.account_iban == finance_iban(self._s)):
                self._net[name_key(x)] += x.amount or 0
        return self._net.get(name_key(t), t.amount) > 0

    def learned(self, t: FinTxn, cid: Optional[int]) -> Optional[FinCategory]:
        """Gelernte Kategorie, wenn sie zur Richtung des Umsatzes passt."""
        c = self.by_id.get(cid) if cid else None
        return c if c is not None and self.fits(c, t) else None

    def fits(self, c: FinCategory, t: FinTxn) -> bool:
        """Derselbe Empfänger kann Gehalt zahlen und Beiträge einziehen (Arbeitgeber mit eigener Kita): Einnahme-Kategorien
        gelten nur für Eingänge, Ausgaben-Kategorien für Ausgaben und Erstattungen, nicht für das Gehalt."""
        if c.kind == "einnahme":
            return (t.amount or 0) >= 0
        return c.kind not in ("variabel", "fix") or not self.is_income(t)

    def category(self, t: FinTxn) -> Optional[FinCategory]:
        if t.category_id and t.category_id in self.by_id:
            return self.by_id[t.category_id]
        if t.id is not None and t.id in self.cache:
            return self.cache[t.id]
        m = self.mandates.of(t)
        c = (self.by_id.get(m.category_id) if m is not None else None) or self._match(t)
        if t.id is not None:
            self.cache[t.id] = c
        return c

    def _by_merchant(self, t: FinTxn) -> Optional[FinCategory]:
        """PayPal, Klarna …: Der Händler im Verwendungszweck zählt vor dem Zahlungsdienst."""
        shop = payee.merchant(t)
        text = norm(shop or t.purpose)
        compact = text.replace(" ", "")  # Zweck kann mitten im Wort getrennt sein
        services = set(payee.SERVICES)
        best, best_len = None, 0
        for c, rules in self.rules:
            if not self.fits(c, t):
                continue
            for r in rules:
                if r.field not in ("name", "purpose") or services & set(r.text.split()):
                    continue
                size = len(r.text)
                hit = bool(r.rx.search(norm(t.purpose) if r.field == "purpose" else text)) and (shop or size >= 4)
                if (hit or (size >= 6 and r.text.replace(" ", "") in compact)) and size > best_len:
                    best, best_len = c, size
        if best is None and shop and self.memory:
            from .learn import name_key

            best = self.learned(t, self.memory.get(name_key(t)))
        return best

    def _match(self, t: FinTxn) -> Optional[FinCategory]:
        if payee.service(t) and (c := self._by_merchant(t)) is not None:
            return c
        name, purpose, iban = norm(t.name), norm(t.purpose), sepa.normalize_iban(t.iban)
        if not iban and self.reserve_cat is not None and t.digest in self.booked:
            return self.reserve_cat
        best, best_len, internal = None, 0, self.internal(t)
        for c, rules in self.rules:
            if c is not self.reserve_cat and not internal and not self.fits(c, t):
                continue  # z. B. „Entgeltabrechnung“ der Bank ist kein Gehalt
            for r in rules:
                if internal and r.field == "name" and set(r.text.split()) <= self.holder:
                    continue  # Regel auf den eigenen Namen träfe jede Umbuchung
                if r.field == "reserve":
                    hit, size = iban in self.reserve, 99
                elif r.field == "iban":
                    hit, size = bool(iban) and iban == r.text, 98
                else:
                    hit, size = bool(r.rx.search(name if r.field == "name" else purpose)), len(r.text)
                    if r.field == "name" and not t.name.strip():  # ohne Empfänger: Regel im Zweck suchen
                        hit = bool(r.rx.search(purpose))
                if hit and size > best_len:
                    best, best_len = c, size
        if best is None and self.memory and not internal:
            from .learn import name_key

            best = self.learned(t, self.memory.get(name_key(t)))
        return best


# --------------------------------------------------------------------------- Import
def ingest(s: Session, txns: list, balances: list, snapshot: Optional[set] = None) -> tuple[int, int]:
    """Umsätze und Kontostände des Hauptkontos übernehmen (Dubletten werden erkannt). → (neu, vorhanden)

    Vorgemerkte Umsätze (FinTS) werden gespeichert und beim Buchen ersetzt (Kategorie bleibt). ``snapshot`` = Konten,
    deren vorgemerkte Umsätze vollständig mitgeliefert wurden – dort verschwundene Vormerkungen werden entfernt."""
    from .bankimport import match_pending

    iban = finance_iban(s)
    if not iban:
        return 0, 0
    seen = {d for (d,) in s.query(FinTxn.digest).filter(FinTxn.account_iban == iban)}
    open_pending = s.query(FinTxn).filter(FinTxn.account_iban == iban, FinTxn.pending.is_(True)).all()
    kept: set = set()
    new = dup = 0
    for t in txns:
        if sepa.normalize_iban(t.account_iban) != iban:
            continue
        if t.digest in seen:
            kept |= {p.id for p in open_pending if p.digest == t.digest}
            dup += 1
            continue
        seen.add(t.digest)
        old = None if t.pending else match_pending([p for p in open_pending if p.id not in kept], t)
        if old is not None:  # Vormerkung ist jetzt gebucht → übernehmen
            old.booking_date, old.amount, old.digest, old.pending = t.booking_date, t.amount, t.digest, False
            old.name, old.iban, old.purpose = t.name[:200] or old.name, t.iban[:34] or old.iban, t.purpose[:2000]
            open_pending.remove(old)
            continue
        s.add(FinTxn(account_iban=iban, booking_date=t.booking_date, amount=t.amount, name=t.name[:200],
                     iban=t.iban[:34], purpose=t.purpose[:2000], digest=t.digest, pending=bool(t.pending)))
        new += 1
    if snapshot and iban in snapshot:
        for p in open_pending:
            if p.id not in kept:
                s.delete(p)  # nicht mehr vorgemerkt (gebucht unter anderem Text oder storniert)
    known = {(b.day, round(b.amount, 2)) for b in s.query(FinBalance).filter(FinBalance.account_iban == iban)}
    for b in balances:
        if b.kind == "CLBD" and b.day and sepa.normalize_iban(b.account_iban) == iban and (b.day, b.amount) not in known:
            s.query(FinBalance).filter(FinBalance.account_iban == iban, FinBalance.day == b.day).delete()
            s.add(FinBalance(account_iban=iban, day=b.day, amount=b.amount))
            known.add((b.day, b.amount))
    s.commit()
    return new, dup


# --------------------------------------------------------------------------- Zeitraum, wiederkehrende Zahlungen
def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    last = [31, 29 if (d.year + y) % 4 == 0 and ((d.year + y) % 100 or (d.year + y) % 400 == 0) else 28,
            31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m]
    return date(d.year + y, m + 1, min(d.day, last))


MONTHS = ["", "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]


@dataclass(frozen=True)
class Period:
    """Finanzmonat. Von Gehalt zu Gehalt heißt er nach dem Monat, in dem der größte Teil liegt (25.12.–24.01. = Januar)."""

    start: date
    end: date

    @property
    def _mid(self) -> date:
        return self.start + timedelta(days=15)

    @property
    def key(self) -> str:
        return f"{self._mid:%Y-%m}"

    @property
    def label(self) -> str:
        return f"{MONTHS[self._mid.month]} {self._mid.year}"

    @property
    def short(self) -> str:
        return f"{self._mid:%m/%y}"

    @property
    def span(self) -> str:
        return f"{self.start:%d.%m.} bis {self.end:%d.%m.%Y}"

    @property
    def query(self) -> str:
        """Zeitraum für die Umsatzansicht (konten.span)."""
        return f"{self.start}_{self.end}"

    def has(self, d: Optional[date]) -> bool:
        return d is not None and self.start <= d <= self.end


def cycle_day(st: dict) -> int:
    """Tag, an dem der Finanzmonat beginnt; 0 = Kalendermonat."""
    if st.get("fin_cycle") != "gehalt":
        return 0
    day = str(st.get("fin_day") or "")
    return min(max(int(day), 1), 31) if day.isdigit() else 25


def periods(s: Session, today: date, txns: list, matcher: Matcher) -> list[Period]:
    """Finanzmonate vom ältesten Umsatz bis heute, neuester zuerst.

    Beginn ist der Gehaltstag. Kommt das Gehalt bis zu 5 Tage früher (Wochenende, Feiertag) oder einen Tag später,
    zählt der Eingang; ein zweites Gehalt danach (z. B. am 27.) beginnt keinen neuen Monat."""
    day = cycle_day(get_settings(s))
    dates = [t.booking_date for t in txns if t.booking_date]
    first = min([*dates, today])
    salary = sorted({t.booking_date for t in txns if t.amount > 0 and t.booking_date and t.booking_date <= today
                     and (c := matcher.category(t)) is not None and c.kind == "einnahme"
                     and re.search("gehalt|lohn", c.name, re.I)}) if day else []
    starts = []
    m = _add_months(first.replace(day=1), -1)
    while m <= _add_months(today.replace(day=1), 2):
        nominal = min(m + timedelta(days=max(day, 1) - 1), _add_months(m, 1) - timedelta(days=1))
        hit = [d for d in salary if nominal - timedelta(days=5) <= d <= nominal + timedelta(days=1)]
        starts.append(hit[0] if hit else nominal)
        m = _add_months(m, 1)
    out = [Period(a, b - timedelta(days=1)) for a, b in zip(starts, starts[1:])]
    return [p for p in reversed(out) if p.start <= today and p.end >= first]


def _key(t: FinTxn) -> str:
    if shop := payee.merchant(t):  # sonst wären alle PayPal-Zahlungen eine einzige „Dauerzahlung“
        return norm(shop).strip() + ("+" if t.amount > 0 else "-")
    return (sepa.normalize_iban(t.iban) or norm(t.name).strip() or norm(t.purpose)[:30]) + ("+" if t.amount > 0 else "-")


def _close(items: list, ref: float, tol: float) -> list:
    return [x for x in items if ref and abs(abs(x[0].amount) - abs(ref)) <= tol * abs(ref)]


def _months(items: list) -> int:
    return len({t.booking_date.strftime("%Y-%m") for t, _ in items})


def recurring(txns: list, matcher: Matcher, start: date, manual: Optional[dict] = None) -> list[dict]:
    """Wiederkehrende Fixkosten/Einnahmen aus den 4 Monaten vor Periodenbeginn (mind. 3 Monate, ±20 % Betrag).

    Einnahmen: derselbe Absender zählt auch mit wechselnder oder fehlender IBAN zusammen, und nach einer Änderung gilt der
    neue Betrag, sobald er zweimal kam. ``manual`` = von Hand als monatlich markiert (Schlüssel → Betrag)."""
    manual = manual or {}
    window_start = _add_months(start.replace(day=1), -4)
    groups, senders = defaultdict(list), {}
    for t in sorted((t for t in txns if t.booking_date and window_start <= t.booking_date < start), key=lambda t: t.booking_date):
        c, key = matcher.category(t), _key(t)
        if c is not None and key not in manual and (c.kind == "ignorieren" or (c.kind == "variabel" and t.amount < 0)):
            continue  # variable Ausgaben laufen über Budgets
        if t.amount > 0 and t.name.strip() and not payee.service(t) and not matcher.internal(t):
            key = senders.setdefault(norm(t.name).strip(), key)
        groups[key].append((t, c))
    out = []
    for items in groups.values():
        keys = {_key(t) for t, _ in items}
        last, c = items[-1]
        income = last.amount > 0
        similar = _close(items, median(abs(t.amount) for t, _ in items), 0.05 if income and c is not None and c.kind == "variabel" else 0.2)
        by_hand = False
        if _months(similar) < 3:
            newest = _close(items, last.amount, 0.05)
            if income and c is not None and _months(items) >= 3 and _months(newest) >= 2:
                similar = newest
            elif mark := next((manual[k] for k in keys if k in manual), None):
                similar, by_hand = _close(items, mark, 0.2) or items[-1:], True
                if (start - similar[-1][0].booking_date).days > 62:
                    continue  # kommt nicht mehr
            else:
                continue
        last3 = similar[-3:]
        amount = round(median(t.amount for t, _ in last3), 2)
        c = last3[-1][1]
        out.append({"key": _key(last3[-1][0]), "keys": keys, "manual": by_hand, "name": payee.label(last3[-1][0], 40), "amount": amount,
                    "day": int(median(t.booking_date.day for t, _ in similar)), "category": c, "last": [t for t, _ in reversed(last3)],
                    "kind": c.kind if c else ("einnahme" if amount > 0 else "fix"), "months": _months(similar)})
    return sorted(out, key=lambda r: r["amount"])


def not_expected(s: Session) -> set:
    """Regelmäßige Zahlungen, die nicht mehr erwartet werden sollen (von Hand ausgeblendet)."""
    try:
        return set(json.loads(get_settings(s).get("fin_not_expected") or "[]"))
    except ValueError:
        return set()


def marked(s: Session) -> dict:
    """Von Hand als monatlich markierte Zahlungen: Schlüssel → Betrag."""
    try:
        return dict(json.loads(get_settings(s).get("fin_expected") or "{}"))
    except ValueError:
        return {}


def _due(day: int, start: date, end: date) -> Optional[date]:
    d = start
    for _ in range(3):
        try:
            cand = d.replace(day=min(day, 28 if d.month == 2 else 30 if d.month in (4, 6, 9, 11) else 31))
        except ValueError:
            cand = None
        if cand and start <= cand <= end:
            return cand
        d = _add_months(d.replace(day=1), 1)
    return None


def parse_euro(v) -> float:
    """„1.000“, „1.000,00“, „1000.50“ oder „-1000“ → Betrag ohne Vorzeichen; Unlesbares → 0."""
    v = re.sub(r"[\s€−-]", "", str(v or ""))
    if "," in v or re.fullmatch(r"\d{1,3}(\.\d{3})+", v):
        v = v.replace(".", "").replace(",", ".")
    try:
        return round(float(v or 0), 2)
    except ValueError:
        return 0.0


def dispo_history(txns: list, balance: float, as_of: date, months: list, columns: int = 6) -> list[dict]:
    """Je Finanzmonat der tiefste Tagesendstand und die Tage im Minus, vom heutigen Saldo aus zurückgerechnet."""
    moved = defaultdict(float)
    for t in txns:
        if t.booking_date and not t.pending and t.booking_date <= as_of:
            moved[t.booking_date] += t.amount
    if not moved:
        return []
    first, stand, day, out = min(moved), balance, as_of, []
    for p in months[:columns]:
        if p.end < first:
            break
        row = {"period": p, "low": None, "days": 0}
        while day >= max(p.start, first):
            if day <= p.end:
                eod = round(stand, 2)
                row["low"] = eod if row["low"] is None else min(row["low"], eod)
                row["days"] += eod < 0
            stand -= moved.get(day, 0.0)
            day -= timedelta(days=1)
        if row["low"] is not None:
            out.append(row)
    return out


# --------------------------------------------------------------------------- Übersicht
def overview(s: Session, today: Optional[date] = None) -> dict:
    from .offsets import net, nets

    seed(s)
    st = get_settings(s)
    today = today or date.today()
    iban = finance_iban(s)
    matcher = Matcher(s)
    txns = s.query(FinTxn).filter(FinTxn.account_iban == iban).order_by(FinTxn.booking_date, FinTxn.id).all() if iban else []
    bal = s.query(FinBalance).filter(FinBalance.account_iban == iban).order_by(FinBalance.day.desc()).first() if iban else None
    months = periods(s, today, txns, matcher)
    cur = months[0]
    start, end = cur.start, cur.end
    as_of = bal.day if bal else (max((t.booking_date for t in txns if t.booking_date and not t.pending), default=today))
    pending = [t for t in txns if t.pending]
    pending_sum = round(sum(t.amount for t in pending), 2)
    in_period = [t for t in txns if t.booking_date and start <= t.booking_date <= end]

    # Budgets
    cats = matcher.cats
    adj = nets(s)  # gegengerechnete Auslagen zählen weder als Ausgabe noch als Einnahme
    spent = defaultdict(float)
    for t in in_period:
        c = matcher.category(t)
        spent[c.id if c else 0] += net(t, adj)
    first = min((t.booking_date for t in txns if t.booking_date), default=today)
    past = [p for p in months[1:4] if p.start >= first] or months[1:2]  # bis zu 3 volle Finanzmonate
    hist_start = past[-1].start if past else start
    hist = defaultdict(float)
    for t in txns:
        if t.booking_date and hist_start <= t.booking_date < start:
            c = matcher.category(t)
            hist[c.id if c else 0] += net(t, adj)
    budgets, fixed = [], []
    for c in cats:
        if c.kind not in ("variabel", "fix") or (c.kind == "fix" and (not c.budget or is_transfer_cat(c))):
            continue
        used = round(-spent.get(c.id, 0.0), 2) + 0.0  # + 0.0: keine „-0,00 €“
        avg = round(-hist.get(c.id, 0.0) / max(len(past), 1), 2) + 0.0
        rest = round((c.budget or 0) - used, 2) if c.budget else None
        (budgets if c.kind == "variabel" else fixed).append({"cat": c, "used": used, "avg": avg, "rest": rest,
                        "pct": min(100, round(used / c.budget * 100)) if c.budget else 0})

    # erwartete Eingänge/Fixkosten bis Periodenende (ab Stand des Kontoauszugs)
    rec = recurring(txns, matcher, start, marked(s))
    done_keys = {_key(t) for t in txns if t.booking_date and start <= t.booking_date <= as_of} | \
        {_key(t) for t in pending}  # vorgemerkt = schon unterwegs
    from .konten import names, own_ibans

    own, acct, hide = own_ibans(s), names(s), not_expected(s)  # own: Umbuchungen zwischen eigenen Konten brauchen keine Kategorie
    expected, hidden = [], []
    for r in rec:
        other = sepa.normalize_iban(r["last"][0].iban)
        if other and other in own:  # der eigene Name als Empfänger sagt nichts, das Zielkonto schon
            r["internal"] = True
            r["name"] = f"Umbuchung {'auf' if r['amount'] < 0 else 'von'} {acct.get(other) or 'eigenes Konto …' + other[-4:]}"
        if r["keys"] & hide:
            hidden.append(r)
            continue
        if r["keys"] & done_keys:
            continue
        due = _due(r["day"], start, end)
        if due is None:
            continue
        expected.append({**r, "due": max(due, as_of + timedelta(days=1))})
    expected.sort(key=lambda r: (r["due"], r["amount"]))

    # Spielraum: tiefster voraussichtlicher Kontostand bis Periodenende
    buffer = float(str(st.get("fin_buffer") or "0").replace(",", ".") or 0)
    balance = bal.amount if bal else None
    low, low_day, proj = None, None, None
    if balance is not None:
        proj = low = balance + pending_sum  # vorgemerkte Umsätze sind im gebuchten Saldo noch nicht enthalten
        low_day = as_of
        for e in expected:
            proj += e["amount"]
            if proj < low:
                low, low_day = proj, e["due"]
    dispo = parse_euro(st.get("fin_dispo"))
    # Der Dispo ist kein verfügbares Geld: Spielraum und „frei“ rechnen weiter bis zum Puffer, er bestimmt nur die Warnstufe
    risk = "" if low is None else "gesperrt" if low < -dispo and low < 0 else "dispo" if low < 0 else "puffer" if low < buffer else ""
    budget_rest = round(sum(max(b["rest"] or 0, 0) for b in budgets), 2)
    room = round(low - buffer, 2) if low is not None else None
    free = round(room - budget_rest, 2) if room is not None else None
    days_left = max((end - max(today, as_of)).days + 1, 1)
    uncategorized = defaultdict(lambda: {"count": 0, "sum": 0.0, "name": "", "example": None})
    for t in txns:
        if t.booking_date and t.booking_date >= hist_start and matcher.category(t) is None \
                and sepa.normalize_iban(t.iban) not in own and net(t, adj):
            u = uncategorized[norm(payee.name(t)).strip() or norm(t.purpose).strip()[:30]]
            u["count"] += 1
            u["sum"] += net(t, adj)
            u["name"] = payee.label(t, 40)
            u["example"] = t
    top_unc = sorted(uncategorized.values(), key=lambda u: u["sum"])[:15]
    return {
        "iban": iban, "balance": balance, "as_of": as_of, "pending_sum": pending_sum, "pending_count": len(pending), "start": start, "end": end, "period": cur, "periods": months,
        "budgets": budgets, "fixed": fixed, "expected": expected, "hidden": hidden, "dispo": dispo, "risk": risk,
        "overdraft": round(max(-(balance + pending_sum), 0), 2) if balance is not None else 0.0,
        "dispo_months": dispo_history(txns, balance, as_of, months) if balance is not None else [], "exp_in": round(sum(e["amount"] for e in expected if e["amount"] > 0), 2),
        "exp_out": round(sum(e["amount"] for e in expected if e["amount"] < 0), 2), "low": low, "low_day": low_day,
        "proj_end": round(proj - budget_rest, 2) if proj is not None else None, "buffer": buffer, "room": room,
        "free": free, "budget_rest": budget_rest, "per_day": round(room / days_left, 2) if room is not None else None,
        "days_left": days_left, "txns": list(reversed(in_period)), "matcher": matcher, "cats": cats,
        "uncategorized": top_unc, "recurring": rec, "count": len(txns),
        "income": round(sum(net(t, adj) for t in in_period if t.amount > 0), 2),
        "outgo": round(sum(net(t, adj) for t in in_period if t.amount < 0), 2),
    }


def budget_alerts(s: Session, today: Optional[date] = None) -> int:
    """Push an Super-Admins, wenn ein Budget im Zeitraum 80 % erreicht bzw. überschritten ist – je Stufe einmal."""
    from . import notify
    from .db import User

    if not notify.enabled(s, "push_admin_budget"):
        return 0
    data = overview(s, today)
    sent = set(filter(None, (get_settings(s).get("fin_alerts_sent") or "").split(",")))
    period = data["period"].key
    subs = notify.subs_for_users(s, [u.id for u in s.query(User).filter(User.role == "superadmin", User.active.is_(True))])
    n = 0
    key = f"{period}:dispo:{data['risk']}"
    if data["risk"] in ("dispo", "gesperrt") and key not in sent:  # je Stufe einmal im Finanzmonat
        sent.add(key)
        title, body = risk_text(data)
        if subs:
            notify.send_to(s, subs, {"title": title, "body": body, "url": "/admin/finanzen/budget", "tag": "dispo"}, "high")
        n += 1
    for b in data["budgets"] + data["fixed"]:
        c = b["cat"]
        if not c.budget:
            continue
        level = 100 if b["used"] > c.budget else 80 if b["used"] >= 0.8 * c.budget and c.kind == "variabel" else 0
        key = f"{period}:{c.id}:{level}"
        if not level or key in sent:
            continue
        sent.add(key)
        if level == 100:
            title, body = f"Budget überschritten: {c.name}", f"{_eur(b['used'])} von {_eur(c.budget)} ausgegeben"
        else:
            title, body = f"Budget fast aufgebraucht: {c.name}", f"{_eur(b['used'])} von {_eur(c.budget)} – noch {_eur(b['rest'])}"
        if subs:
            notify.send_to(s, subs, {"title": title, "body": body, "url": "/admin/finanzen/budget", "tag": f"budget-{c.id}"},
                           "high" if level == 100 else "normal")
        n += 1
    keep = sorted(k for k in sent if k.startswith(period))  # nur den laufenden Zeitraum merken
    save_settings(s, {"fin_alerts_sent": ",".join(keep)})
    s.commit()
    return n


def risk_text(d: dict) -> tuple[str, str]:
    """Warnung zum voraussichtlich tiefsten Stand (Titel, Text)."""
    when = f" am {d['low_day']:%d.%m.}" if d["low_day"] and d["low_day"] > d["as_of"] else ""
    if d["risk"] == "gesperrt" and d["dispo"]:
        return "Dispo reicht nicht", (f"Tiefster Stand{when}: {_eur(d['low'])}, der Rahmen endet bei {_eur(-d['dispo'])}. "
                                      f"Es fehlen {_eur(-d['low'] - d['dispo'])}, sonst können Zahlungen platzen.")
    if d["risk"] in ("dispo", "gesperrt"):
        where = ("im Dispo", "in den Dispo") if d["dispo"] else ("im Minus", "ins Minus")
        return (f"Hauptkonto ist {where[0]}" if d["overdraft"] else f"Hauptkonto rutscht {where[1]}",
                f"Tiefster Stand{when}: {_eur(d['low'])}. Mit {_eur(-d['low'])} mehr bleibt das Konto im Plus.")
    return "Hauptkonto wird knapp", f"Tiefster Stand{when}: {_eur(d['low'])}, der Puffer von {_eur(d['buffer'])} wird angegriffen."


def _eur(x: float) -> str:
    return f"{x:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


# --------------------------------------------------------------------------- Monatsübersicht
def is_transfer_cat(c: Optional[FinCategory]) -> bool:
    return c is not None and any(r.field == "reserve" for r in parse_rules(c.rules))


def bucket(t: FinTxn, c: Optional[FinCategory], own: set) -> str:
    """ein | aus | um (Rücklagen und eigene Konten – kein Verbrauch) | ignoriert"""
    if c is not None and c.kind == "ignorieren":
        return "ignoriert"
    if is_transfer_cat(c) or (c is None and sepa.normalize_iban(t.iban) in own):
        return "um"
    if c is not None:
        return "ein" if c.kind == "einnahme" else "aus"
    return "ein" if t.amount > 0 else "aus"


def _payees(items: list, adj: dict, mandates=None) -> list[dict]:
    """Umsätze je Empfänger zusammengefasst, größte Beträge zuerst."""
    from .offsets import net

    rows: dict[str, dict] = {}
    for t in items:
        k = norm(payee.name(t)).strip() or norm(t.purpose).strip()[:30]
        own = mandates.name(t) if mandates is not None else ""  # benanntes Lastschriftmandat getrennt zeigen
        k += f"|{own}"
        r = rows.setdefault(k, {"name": (payee.label(t) or "ohne Namen") + (f" · {own}" if own else ""), "sum": 0.0, "off": 0.0, "n": 0, "last": None})
        r["sum"] = round(r["sum"] + net(t, adj), 2) + 0.0
        r["off"] = round(r["off"] + abs(adj.get(t.id, 0.0)), 2)
        r["n"] += 1
        r["last"] = max(filter(None, (r["last"], t.booking_date)), default=None)
    return sorted(rows.values(), key=lambda r: -abs(r["sum"]))


def month_report(s: Session, key: str = "", today: Optional[date] = None, columns: int = 6) -> dict:
    """Was wurde im Finanzmonat wo ausgegeben: je Kategorie mit Empfängern, Limit, Vormonat und Verlauf."""
    from .konten import own_ibans
    from .offsets import net, nets

    seed(s)
    adj = nets(s)
    today = today or date.today()
    iban = finance_iban(s)
    matcher = Matcher(s)
    txns = s.query(FinTxn).filter(FinTxn.account_iban == iban, FinTxn.booking_date.isnot(None)) \
        .order_by(FinTxn.booking_date, FinTxn.id).all() if iban else []
    months = periods(s, today, txns, matcher)
    i = next((n for n, p in enumerate(months) if p.key == key), 0)
    cur = months[i]
    shown = months[i:i + columns]
    own = own_ibans(s) | reserve_ibans(s)
    cells: dict = defaultdict(lambda: defaultdict(float))  # Kategorie-ID (0 = ohne) → Zeitraum → ausgegeben
    totals = {p.key: {"ein": 0.0, "aus": 0.0, "um": 0.0} for p in shown}
    mine: dict = {"ein": [], "aus": defaultdict(list), "um": []}
    for t in txns:
        p = next((p for p in shown if p.has(t.booking_date)), None)
        if p is None:
            continue
        c = matcher.category(t)
        b = bucket(t, c, own)
        if b == "ignoriert":
            continue
        totals[p.key][b] += net(t, adj)
        cid = c.id if c else 0
        if b == "aus":
            cells[cid][p.key] -= net(t, adj)
        if p is cur:
            (mine["aus"][cid] if b == "aus" else mine[b]).append(t)
    for v in totals.values():
        for k in v:
            v[k] = round(v[k], 2) + 0.0
        v["rest"] = round(v["ein"] + v["aus"] + v["um"], 2) + 0.0
    prev = shown[1] if len(shown) > 1 else None
    rows = []
    for cid, per in cells.items():
        c = matcher.by_id.get(cid)
        used = round(per.get(cur.key, 0.0), 2) + 0.0
        limit = (c.budget or 0.0) if c else 0.0
        rows.append({"cat": c, "used": used, "limit": limit, "rest": round(limit - used, 2) if limit else None,
                     "pct": min(100, max(0, round(used / limit * 100))) if limit else 0,
                     "prev": round(per.get(prev.key, 0.0), 2) + 0.0 if prev else None,
                     "by": {p.key: round(per.get(p.key, 0.0), 2) + 0.0 for p in shown},
                     "payees": _payees(mine["aus"][cid], adj, matcher.mandates) if cid in mine["aus"] else [], "n": len(mine["aus"].get(cid, []))})
    rows.sort(key=lambda r: -r["used"])
    big = sorted(({"t": t, "net": net(t, adj)} for items in mine["aus"].values() for t in items if net(t, adj) < 0),
                 key=lambda r: r["net"])[:8]
    here = [t for t in txns if cur.has(t.booking_date) and adj.get(t.id)]
    offset = {"aus": round(sum(adj[t.id] for t in here if t.amount < 0), 2),
              "ein": round(-sum(adj[t.id] for t in here if t.amount > 0), 2)}
    return {"iban": iban, "cur": cur, "months": months, "newer": months[i - 1] if i else None,
            "older": months[i + 1] if i + 1 < len(months) else None, "running": i == 0 and cur.end >= today,
            "rows": rows, "shown": shown, "totals": totals, "sum": totals[cur.key], "count": len(txns),
            "income": [p for p in _payees(mine["ein"], adj) if p["sum"]], "transfers": [p for p in _payees(mine["um"], adj) if p["sum"]], "big": big, "offset": offset, "matcher": matcher,
            "over": [r for r in rows if r["rest"] is not None and r["rest"] < 0]}


def planned(s: Session, r: dict, today: Optional[date] = None) -> Optional[dict]:
    """Bis Monatsende noch erwartete Zahlungen des laufenden Finanzmonats, aufgeteilt wie die gebuchten."""
    from .konten import own_ibans

    if not r["running"]:
        return None
    own, out = own_ibans(s) | reserve_ibans(s), {"ein": [], "aus": [], "um": []}
    for e in overview(s, today)["expected"]:
        if (b := bucket(e["last"][0], e["category"], own)) in out:
            out[b].append(e)
    total = {b: round(sum(e["amount"] for e in rows), 2) + 0.0 for b, rows in out.items()}
    return {**out, "sum": total, "rest": round(r["sum"]["rest"] + sum(total.values()), 2) + 0.0}


def limit_rows(s: Session, today: Optional[date] = None) -> dict:
    """Alle Ausgaben-Kategorien mit Durchschnitt, letztem vollen Monat und Vorschlag fürs Limit."""
    from .konten import own_ibans
    from .offsets import net, nets

    adj = nets(s)
    today = today or date.today()
    data = overview(s, today)
    first = min((t.booking_date for t in s.query(FinTxn).filter(FinTxn.account_iban == data["iban"]) if t.booking_date),
                default=today)
    past = [p for p in data["periods"][1:4] if p.start >= first] or data["periods"][1:2]
    own = own_ibans(s) | reserve_ibans(s)
    use: dict = defaultdict(lambda: defaultdict(float))
    flow = {"ein": 0.0, "um": 0.0}
    for t in s.query(FinTxn).filter(FinTxn.account_iban == data["iban"], FinTxn.booking_date.isnot(None)):
        p = next((p for p in past if p.has(t.booking_date)), None)
        if p is None:
            continue
        c = data["matcher"].category(t)
        b = bucket(t, c, own)
        if b in flow:
            flow[b] += net(t, adj)
        elif b == "aus" and c is not None:
            use[c.id][p.key] -= net(t, adj)
    n = max(len(past), 1)
    up = lambda x: float(int((x + 9.99) // 10 * 10)) if x > 0 else 0.0  # noqa: E731
    rows = {"variabel": [], "fix": []}
    for c in data["cats"]:
        if c.kind not in rows or is_transfer_cat(c):
            continue
        vals = [use[c.id].get(p.key, 0.0) for p in past]
        # Fixkosten schwanken nach Fälligkeit (Quartal, Jahr): höchster Monat statt Durchschnitt
        proposal = up(max(vals, default=0) if c.kind == "fix" else sum(vals) / n)
        rows[c.kind].append({"cat": c, "avg": round(sum(vals) / n, 2) + 0.0, "last": round(vals[0], 2) + 0.0 if vals else 0.0,
                             "proposal": proposal, "value": c.budget or proposal})
    return {"rows": rows, "past": past, "income": round(flow["ein"] / n, 2), "transfers": round(flow["um"] / n, 2) + 0.0,
            "iban": data["iban"], "count": data["count"]}


def remember_rule(cat: FinCategory, t: FinTxn, internal: bool = False) -> str:
    """Empfänger als Regel übernehmen (Name; ohne Namen und bei eigenen Konten die IBAN)."""
    words = "" if internal else norm(payee.name(t)).strip()  # bei PayPal & Co. der Händler, nicht der Zahlungsdienst
    if words:
        words = " ".join(words.split()[:3])
        rule = words
    elif t.iban:
        rule = f"iban:{sepa.normalize_iban(t.iban)}"
    else:
        return ""
    existing = {r.text for r in parse_rules(cat.rules)}
    if norm(rule).strip() not in existing and rule not in existing:
        cat.rules = (cat.rules + ", " if cat.rules.strip() else "") + rule
    return rule


# --------------------------------------------------------------------------- Seiten (nur Super-Admin)
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402

from . import bankimport  # noqa: E402
from .accounts import _page, _redirect  # noqa: E402
from .db import get_session  # noqa: E402

router = APIRouter()
COLORS = ["#16a34a", "#db2777", "#ea580c", "#7c3aed", "#0891b2", "#a16207", "#f59e0b", "#2563eb", "#64748b"]


@router.get("/admin/finanzen/budget", response_class=HTMLResponse)
def finance_page(request: Request, show: str = "", s: Session = Depends(get_session)):
    """Budget: was ist bis Periodenende frei, Limits je Kategorie, erwartete Zahlungen."""
    from .banking import refresh_info

    data = overview(s)
    if show == "offen":  # frühere Adresse: Umsätze ohne Kategorie
        return _redirect(f"/admin/finanzen/konto/{data['iban']}?art=offen" if data["iban"] else "/admin/finanzen/umsaetze")
    due = round((data["low"] or 0) - (data["balance"] or 0) - data["pending_sum"], 2) if data["low"] is not None else 0.0
    return _page(request, "finance.html", bank_refresh=refresh_info(s), d=data, due_before_low=due, risk=risk_text(data) if data["risk"] else None,
                 month=data["period"].query, colors=COLORS)


@router.get("/admin/finanzen/monat", response_class=HTMLResponse)
def month_page(request: Request, m: str = "", s: Session = Depends(get_session)):
    """Monatsübersicht: was wurde wo ausgegeben, je Kategorie und Empfänger, mit Verlauf."""
    from .banking import refresh_info

    r = month_report(s, m)
    return _page(request, "finance_month.html", bank_refresh=refresh_info(s), r=r, plan=planned(s, r),
                 here=f"/admin/finanzen/monat?m={m}" if re.fullmatch(r"\d{4}-\d{2}", m) else "/admin/finanzen/monat")


@router.get("/admin/finanzen/limits", response_class=HTMLResponse)
def limits_page(request: Request, s: Session = Depends(get_session)):
    return _page(request, "finance_limits.html", x=limit_rows(s))


@router.post("/admin/finanzen/limits")
async def limits_save(request: Request, s: Session = Depends(get_session)):
    """Alle Limits auf einmal speichern (leer oder 0 = kein Limit)."""
    from .render import parse_float

    form = await request.form()
    n = 0
    for c in s.query(FinCategory):
        if f"limit_{c.id}" in form:
            c.budget = round(max(parse_float(form.get(f"limit_{c.id}")) or 0.0, 0.0), 2)
            n += bool(c.budget)
    s.commit()
    return _redirect("/admin/finanzen/budget", f"{n} Limits gespeichert")


@router.get("/admin/finanzen/einstellungen", response_class=HTMLResponse)
def finance_config(request: Request, s: Session = Depends(get_session)):
    """Einstellungen: Hauptkonto, Zeitraum, Puffer, Kontoauszug als Datei einlesen."""
    seed(s)
    return _page(request, "finance_settings.html", st=get_settings(s), main=finance_iban(s), fmt_iban=sepa.format_iban,
                 count=s.query(FinTxn).filter(FinTxn.account_iban == finance_iban(s)).count())


@router.post("/admin/finanzen/import")
async def finance_import(request: Request, file: UploadFile, s: Session = Depends(get_session)):
    """Kontoauszug einlesen – füllt Finanzplanung und (passende IBAN) auch den Rücklagen-Abgleich."""
    from . import reserves

    data = await file.read()
    bals: list = []
    try:
        txns = bankimport.parse(file.filename or "", data, bals)
    except bankimport.ImportError_ as e:
        return _redirect("/admin/finanzen/einstellungen#import", f"Import fehlgeschlagen: {e}")
    seed(s)
    from . import konten

    konten.store(s, txns)  # Umsatzansicht je Konto
    new, dup = ingest(s, txns, bals)
    if new:
        budget_alerts(s)
    msg = f"Finanzen: {new} Umsätze neu" + (f", {dup} schon vorhanden" if dup else "")
    if not finance_iban(s):
        msg = "Bitte zuerst das Hauptkonto (IBAN) eintragen – unter Finanzen → Einstellungen."
    for bld in s.query(Building):
        ibans = {sepa.normalize_iban(bld.account_iban), sepa.normalize_iban(bld.reserve_iban)} - {""}
        if ibans & {sepa.normalize_iban(t.account_iban) for t in txns}:
            m = reserves.ingest_bank(s, bld, txns, bals)
            msg += f" · Rücklagen ({bld.label}): {m}"
    return _redirect("/admin/finanzen/umsaetze", msg)


@router.post("/admin/finanzen/txn/{tid}")
async def finance_txn(request: Request, tid: int, s: Session = Depends(get_session)):
    t = s.get(FinTxn, tid)
    if t is None:
        raise HTTPException(404)
    form = await request.form()
    cid = int(form.get("category") or 0) if str(form.get("category", "")).isdigit() else 0
    cat = s.get(FinCategory, cid) if cid else None
    t.category_id = cat.id if cat else None
    msg = f"Zugeordnet: {cat.name}" if cat else "Zuordnung entfernt"
    if cat and form.get("remember"):
        rule = remember_rule(cat, t, Matcher(s).internal(t))
        if rule:
            words = norm(rule).strip()
            for other in s.query(FinCategory).filter(FinCategory.id != cat.id):  # letzte Entscheidung gilt
                if (other.kind == "einnahme") == (cat.kind == "einnahme") and any(r.field == "name" and r.text == words for r in parse_rules(other.rules)):
                    other.rules = ", ".join(x.strip() for x in re.split(r"[,\n;]", other.rules)
                                            if x.strip() and norm(x).strip() != words)
            t.category_id = None  # künftig per Regel
            s.flush()
            if (hit := Matcher(s).category(t)) is None or hit.id != cat.id:
                t.category_id = cat.id  # eine genauere Regel greift: diesen Umsatz trotzdem fest zuordnen
            msg += f" · Regel „{rule}“ gemerkt (für {'Eingänge' if cat.kind == 'einnahme' else 'Ausgaben'})"
    s.commit()
    back = str(form.get("back", ""))
    if not back.startswith("/admin/finanzen") or "//" in back:
        back = f"/admin/finanzen/konto/{t.account_iban}"
    return _redirect(back, msg)


@router.post("/admin/finanzen/categories")
async def finance_categories(request: Request, s: Session = Depends(get_session)):
    form = await request.form()
    from .render import parse_float

    for c in s.query(FinCategory):
        if form.get(f"delete_{c.id}"):
            s.query(FinTxn).filter(FinTxn.category_id == c.id).update({FinTxn.category_id: None})
            s.delete(c)
            continue
        if f"name_{c.id}" not in form:
            continue
        c.name = " ".join(str(form.get(f"name_{c.id}", c.name)).split())[:100] or c.name
        kind = str(form.get(f"kind_{c.id}", c.kind))
        c.kind = kind if kind in KINDS else c.kind
        c.budget = round(parse_float(form.get(f"budget_{c.id}")) or 0.0, 2)
        c.rules = str(form.get(f"rules_{c.id}", c.rules)).strip()[:4000]
    name = " ".join(str(form.get("new_name", "")).split())[:100]
    if name:
        kind = str(form.get("new_kind", "variabel"))
        n = s.query(FinCategory).count()
        s.add(FinCategory(name=name, kind=kind if kind in KINDS else "variabel",
                          budget=round(parse_float(form.get("new_budget")) or 0.0, 2),
                          rules=str(form.get("new_rules", "")).strip()[:4000], color=COLORS[n % len(COLORS)], sort=n))
    s.commit()
    return _redirect("/admin/finanzen/lernen#kategorien", "Kategorien gespeichert")


@router.post("/admin/finanzen/erwartet")
async def expect_toggle(request: Request, s: Session = Depends(get_session)):
    """Regelmäßige Zahlung aus der Vorschau nehmen, wieder aufnehmen oder einen Umsatz als monatlich markieren."""
    form = await request.form()
    key, hide, hand = str(form.get("key", "")), not_expected(s), marked(s)
    t = s.get(FinTxn, int(form["txn"])) if str(form.get("txn", "")).isdigit() else None
    if t is not None:
        key = _key(t)
    row = next((r for r in overview(s)["recurring"] if key in r["keys"]), None)
    same = row["keys"] if row else {key}
    if t is not None:
        hide -= same
        if row is None:
            hand[key] = t.amount
    elif form.get("action") == "show":
        hide -= same
        msg = "Wird wieder erwartet"
    elif row and row["manual"]:
        hand = {k: v for k, v in hand.items() if k not in same}
        msg = "Wird nicht mehr erwartet. Wieder einschalten: Umsatz öffnen, „Jeden Monat erwarten“"
    elif row:
        hide.add(key)
        msg = "Wird nicht mehr erwartet"
    else:
        msg = "Zahlung nicht gefunden"
    save_settings(s, {"fin_not_expected": json.dumps(sorted(hide)), "fin_expected": json.dumps(hand)})
    s.commit()
    if t is not None:
        e = next((e for e in overview(s)["expected"] if key in e["keys"]), None)
        msg = f"Wird jeden Monat erwartet, als nächstes am {e['due']:%d.%m.} mit {_eur(e['amount'])}" if e else \
            "Wird jeden Monat erwartet, in diesem Finanzmonat ist keine weitere Zahlung offen"
        back = str(form.get("back", ""))
        return _redirect(back if back.startswith("/admin/finanzen") and "//" not in back else "/admin/finanzen/budget#erwartet", msg)
    return _redirect("/admin/finanzen/budget#erwartet", msg)


@router.post("/admin/finanzen/budget/{cid}")
async def finance_budget(request: Request, cid: int, s: Session = Depends(get_session)):
    """Limit einer Budget-Kategorie direkt setzen (leer oder 0 = kein Limit)."""
    from .render import parse_float

    c = s.get(FinCategory, cid)
    if c is None:
        raise HTTPException(404)
    form = await request.form()
    c.budget = round(max(parse_float(form.get("budget")) or 0.0, 0.0), 2)
    s.commit()
    msg = f"Limit {c.name}: {_eur(c.budget)} pro Monat" if c.budget else f"Limit {c.name} entfernt"
    return _redirect("/admin/finanzen/budget#budgets", msg)


@router.post("/admin/finanzen/settings")
async def finance_settings(request: Request, s: Session = Depends(get_session)):
    form = await request.form()
    iban = sepa.normalize_iban(str(form.get("fin_iban", "")))
    if iban and not sepa.iban_ok(iban):
        return _redirect("/admin/finanzen/einstellungen", f"IBAN {iban} ist ungültig.")
    raw = str(form.get("fin_day", "25")).strip().rstrip(".")
    day = min(max(int(raw), 1), 31) if raw.isdigit() else 25
    buffer = f"{parse_euro(form.get('fin_buffer', '0')):.2f}"
    if "fin_dispo" in form:
        save_settings(s, {"fin_dispo": f"{parse_euro(form.get('fin_dispo')):.2f}"})
    save_settings(s, {"fin_iban": iban, "fin_cycle": "gehalt" if form.get("fin_cycle") == "gehalt" else "monat",
                      "fin_day": str(day), "fin_buffer": buffer})
    s.commit()
    return _redirect("/admin/finanzen/einstellungen", "Einstellungen gespeichert")
