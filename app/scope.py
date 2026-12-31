"""Sichtbarkeit je Gebäude (Multi-Site) für die laufende Anfrage.

Super-Admin (oder App ohne Login): alle Gebäude. Verwalter: nur zugewiesene Gebäude. Die Middleware setzt den
angemeldeten Benutzer; Routen fragen hier nach, statt den Benutzer überall durchzureichen.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from typing import Optional

current_user: ContextVar = ContextVar("current_user", default=None)
auth_enabled: ContextVar = ContextVar("auth_enabled", default=False)

# nur für Super-Admins (globale Einstellungen, Benutzer, Schnittstellen)
SUPER_ONLY = ("/admin/users", "/admin/settings", "/admin/whatsapp", "/admin/mailbox", "/admin/vrm",
              "/admin/victron", "/admin/api-keys", "/admin/finanzen",
              "/admin/bank", "/admin/pruefung")


# Rolle „Online-Banking“: NUR diese Adressen, alles andere ist gesperrt (auch neue Seiten, bis sie hier stehen)
_BANKING_GET = re.compile("|".join((
    r"/admin/finanzen", r"/admin/finanzen/(umsaetze|umsaetze\.csv|monat|budget|limits|zahlung|freigabe)",
    r"/admin/finanzen/konto(/[A-Za-z0-9]+)?", r"/admin/finanzen/kommentare", r"/admin/finanzen/lastschriften", r"/admin/finanzen/gegenrechnen/\d+", r"/admin/finanzen/symbol/\d+", r"/admin/reserves",
    r"/admin/bank/job/\d+/poll", r"/account(/2fa|/entsperren)?", r"/api/push/config")))
_BANKING_POST = re.compile("|".join((
    r"/admin/finanzen/(txn|gegenrechnen|budget|kommentar|lastschriften)/\d+", r"/admin/finanzen/kommentare/\d+/delete", r"/admin/finanzen/limits", r"/admin/finanzen/erwartet",
    r"/admin/bank/(refresh|transfer)", r"/admin/bank/(export|job)/\d+", r"/admin/bank/export/\d+/(pause|unclear)",
    r"/account", r"/account/entsperren", r"/account/passkey/(options|register|verify|\d+/delete)", r"/account/2fa/(enable|recovery|disable|renew)", r"/api/push/(subscribe|unsubscribe|test)")))


def banking_allowed(method: str, path: str) -> bool:
    if method in ("GET", "HEAD"):
        return _BANKING_GET.fullmatch(path) is not None
    return method == "POST" and _BANKING_POST.fullmatch(path) is not None


def allowed_buildings() -> Optional[set]:
    """None = alle Gebäude; sonst Menge der erlaubten Gebäude-IDs."""
    u = current_user.get()
    if not auth_enabled.get() or u is None or u.is_super or u.is_banking:
        return None  # Online-Banking: Aufträge aller Gebäude, aber nur die oben freigegebenen Seiten
    return set(u.building_ids) if u.is_admin else set()


def can(building_id) -> bool:
    allowed = allowed_buildings()
    return allowed is None or building_id in allowed


def is_super() -> bool:
    u = current_user.get()
    return not auth_enabled.get() or (u is not None and u.is_super)


def is_banking() -> bool:
    """Angemeldet mit der Rolle „Online-Banking“ (keine Einstellungen)."""
    u = current_user.get()
    return auth_enabled.get() and u is not None and u.is_banking


def filter_query(q, column):
    """SQLAlchemy-Abfrage auf erlaubte Gebäude einschränken."""
    allowed = allowed_buildings()
    if allowed is None:
        return q
    return q.filter(column.in_(allowed or [-1]))
