"""Wer bekommt das Geld wirklich? Zahlungsdienste (PayPal, Klarna …) buchen unter eigenem Namen ab, der Händler steht
nur im Verwendungszweck, z. B. „1048…/. Spotify AB, Ihr Einkauf bei Spotify AB“."""

from __future__ import annotations

import re

SERVICES = {"PAYPAL": "PayPal", "KLARNA": "Klarna", "ADYEN": "Adyen", "STRIPE": "Stripe", "MOLLIE": "Mollie"}


def _loose(words: str) -> str:
    """Banken trennen den Zweck nach 27 Zeichen mitten im Wort: Leerzeichen überall erlauben."""
    return r"\s*".join(re.escape(ch) for ch in words.replace(" ", ""))


_AFTER = re.compile(rf"(?:{_loose('Einkauf bei')}|{_loose('Zahlung an')})\s*(.*)", re.I | re.S)
_BEFORE = re.compile(rf"(?:{_loose('Ihr')}\s*)?(?:{_loose('Einkauf bei')}|{_loose('Zahlung an')}).*", re.I | re.S)
# Ende des Händlernamens: Trennzeichen, Kennung der Bank, Artikel-/Vorgangsnummer
_CUT = re.compile(r"[,;/|+]|\s{2,}|\b(?:EREF|MREF|KREF|CRED|SVWZ|ABWA|IBAN|BIC|ARTIKEL|END-TO-END|MANDAT\w*|GL[AÄ]UBIGER\S*|PP)\b|\S*\d{4,}", re.I)


def service(t) -> str:
    """Name des Zahlungsdienstes oder leer."""
    words = re.sub(r"[^A-Z0-9]+", " ", (t.name or "").upper()).split()
    return next((SERVICES[w] for w in words[:3] if w in SERVICES), "")


def _clean(text: str) -> str:
    part = _CUT.split(text.strip(), maxsplit=1)[0]
    part = " ".join(part.split()).strip(" .:-*")
    return part[:60] if len(re.sub(r"[^A-Za-zÄÖÜäöüß]", "", part)) >= 2 else ""


def merchant(t) -> str:
    """Händler hinter einem Zahlungsdienst laut Verwendungszweck; leer, wenn nicht erkennbar."""
    if not service(t):
        return ""
    purpose = t.purpose or ""
    if m := _AFTER.search(purpose):
        if name := _clean(m[1]):
            return name
        head = _BEFORE.sub("", purpose)  # Name fehlt hinten (abgeschnitten) → steht oft davor
        parts = [p for p in (_clean(x) for x in re.split(r"[,;/|]|\d{4,}|\bPP\b", head)) if p]
        return parts[-1] if parts else ""
    return ""


def name(t) -> str:
    """Empfänger für Zuordnung und Gruppen: Händler statt Zahlungsdienst."""
    return merchant(t) or t.name or ""


def label(t, limit: int = 60) -> str:
    """Für die Anzeige: „Spotify AB (PayPal)“."""
    if m := merchant(t):
        return f"{m} ({service(t)})"
    return t.name or (t.purpose or "")[:limit]
