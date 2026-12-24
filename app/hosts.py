"""Getrennte Domains für Mieter („Mein Zuhause“, APP_BASE_URL) und Verwaltung (ADMIN_BASE_URL).

Aktiv nur, wenn beide Adressen gesetzt sind und sich unterscheiden. Aufrufe über andere Namen (IP-Adresse, interner
Hostname) verhalten sich wie ohne Trennung – so sperrt ein Tippfehler in der Konfiguration niemanden aus.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request

from .config import config


def _host(url: str) -> str:
    """Hostname (mit Port, falls nicht Standard) in Kleinschreibung."""
    try:
        p = urlsplit(url if "://" in url else f"https://{url}")
        port = p.port
    except ValueError:
        return ""
    return (p.hostname or "") + (f":{port}" if port and port not in (80, 443) else "")


def split() -> bool:
    t, a = _host(config.app_base_url), _host(config.admin_base_url)
    return bool(t and a and t != a)


def area(request: Request) -> str:
    """„tenant“, „admin“ oder „“ (keine Trennung bzw. anderer Hostname)."""
    if not split():
        return ""
    host = _host(request.headers.get("host", ""))
    return {_host(config.app_base_url): "tenant", _host(config.admin_base_url): "admin"}.get(host, "")


def admin_base() -> str:
    """Basis für Links in den Verwalterbereich (Mails); ohne eigene Domain die gemeinsame Adresse."""
    return config.admin_base_url or config.app_base_url


def tenant_base() -> str:
    return config.app_base_url
