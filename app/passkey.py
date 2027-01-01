"""Finanzen mit Fingerabdruck entsperren (WebAuthn/Passkey).

Die Sperre gilt je Gerät: Beim Einrichten kommt die Nummer des Passkeys signiert in die Sitzung (``auth.make_cookie``),
sie lässt sich also nicht durch Löschen eines Cookies umgehen. Nach dem Scan ist der Finanzbereich offen, bis
``MINUTES`` lang nichts passiert. Die Oberfläche sperrt früher: bei jedem neuen Öffnen der App und nach kurzer Zeit im
Hintergrund (``base.html`` und ``app.js``, Adresse ``PAGE?sperren=1``). Der Fingerabdruck selbst bleibt auf dem Gerät, hier liegt nur der öffentliche Schlüssel.
"""

from __future__ import annotations

import base64
import json
import re
import time
from datetime import datetime
from typing import Optional
from urllib.parse import quote, urlsplit

import webauthn
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AuthenticatorAttachment, AuthenticatorSelectionCriteria, AuthenticatorTransport,
                                      PublicKeyCredentialDescriptor, ResidentKeyRequirement, UserVerificationRequirement)

from . import auth
from .db import Passkey, User, get_session

router = APIRouter()
UNLOCK = "nk_unlock"
MINUTES = 10  # so lange ohne Aufruf, dann ist wieder ein Scan nötig
PAGE = "/account/entsperren"
# Benutzer und API-Schlüssel gehören dazu, sonst könnte man sich dort einen Zugang ohne Sperre anlegen
LOCKED = ("/admin/finanzen", "/admin/bank", "/admin/reserves", "/admin/pruefung", "/admin/users", "/admin/api-keys")
_challenges: dict[tuple[int, str, bytes], float] = {}  # (Benutzer, Zweck, Challenge) → gültig bis; nur einmal verwendbar


# --------------------------------------------------------------------------- Zustand der Sitzung
def device_cookie(uid: int) -> str:
    return f"nk_device_{uid}"


def _signed(s: Session, msg: str) -> str:
    return base64.urlsafe_b64encode(f"{msg}.{auth._sign(auth._secret(s), msg)}".encode()).decode()


def _read(s: Session, value: str) -> Optional[list[str]]:
    try:
        msg, _, sig = base64.urlsafe_b64decode((value or "").encode()).decode().rpartition(".")
    except (ValueError, UnicodeDecodeError):
        return None
    return msg.split(".") if msg and auth.hmac.compare_digest(auth._sign(auth._secret(s), msg), sig) else None


def lock_of(s: Session, request: Request, uid: int) -> int:
    """Nummer des Passkeys, mit dem diese Sitzung gesperrt ist (0 = keine Sperre oder Passkey entfernt)."""
    pid = auth.cookie_lock(request.cookies.get(auth.COOKIE, ""))
    row = s.get(Passkey, pid) if pid else None
    return pid if row is not None and row.user_id == uid else 0


def unlocked(s: Session, request: Request, uid: int, pid: int) -> bool:
    parts = _read(s, request.cookies.get(UNLOCK, ""))
    return bool(parts) and parts[:3] == ["fin", str(uid), str(pid)] and int(parts[3]) > time.time()


def device_lock(s: Session, request: Request, uid: int) -> int:
    """Beim Anmelden: War dieses Gerät schon gesperrt? Dann gilt das auch für die neue Sitzung."""
    parts = _read(s, request.cookies.get(device_cookie(uid), ""))
    if not parts or parts[:2] != ["dev", str(uid)]:
        return 0
    row = s.get(Passkey, int(parts[2]))
    return row.id if row is not None and row.user_id == uid else 0


def _cookie(resp: Response, request: Request, name: str, value: str, seconds: int) -> None:
    resp.set_cookie(name, value, max_age=seconds, httponly=True, samesite="lax", secure=request.url.scheme == "https", path="/")


def open_for(resp: Response, request: Request, s: Session, uid: int, pid: int) -> None:
    """Finanzbereich für die nächsten Minuten öffnen (auch zum Verlängern)."""
    _cookie(resp, request, UNLOCK, _signed(s, f"fin.{uid}.{pid}.{int(time.time() + MINUTES * 60)}"), MINUTES * 60)


def remember_device(resp: Response, request: Request, s: Session, uid: int, pid: int) -> None:
    _cookie(resp, request, device_cookie(uid), _signed(s, f"dev.{uid}.{pid}"), auth.REMEMBER_DAYS * 86400)


def is_locked_path(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in LOCKED)


def ask(request: Request) -> Response:
    """Umleitung auf die Entsperrseite; danach geht es dort weiter, wo man hinwollte."""
    path, query, msg = request.url.path, request.url.query, ""
    if request.method != "GET" or re.search(r"\.\w+$|/poll$", path):  # Absenden/Download: zurück zur Seite davor
        ref = urlsplit(request.headers.get("referer", ""))
        same = ref.netloc == request.headers.get("host", "") and is_locked_path(ref.path)
        path, query = (ref.path, ref.query) if same else ("/admin/finanzen", "")
        if request.method != "GET":
            msg = "&msg=" + quote("Noch nicht ausgeführt: Finanzen waren gesperrt. Bitte entsperren und noch einmal absenden.")
    return RedirectResponse(f"{PAGE}?next={quote(path + (f'?{query}' if query else ''))}{msg}", status_code=303)


# --------------------------------------------------------------------------- Seiten und Schnittstelle für den Browser
def _me(request: Request, s: Session) -> Optional[User]:
    me = getattr(request.state, "user", None)
    return s.get(User, me.id) if me is not None and me.in_house else None


def _next(value: str) -> str:
    return value if value.startswith("/admin") or value.split("?")[0] == "/account" else "/admin/finanzen"


def _rp(request: Request) -> tuple[str, list[str]]:
    """Hostname und Herkunft, für die der Passkey gilt (jede Domain für sich). https zählt immer, auch wenn der Proxy
    X-Forwarded-Proto nicht mitschickt."""
    host = request.headers.get("host", "")
    return urlsplit(f"//{host}").hostname or "", [f"{request.url.scheme}://{host}", f"https://{host}"]


def _challenge(uid: int, kind: str, value: bytes) -> None:
    now = time.time()
    for k in [k for k, until in _challenges.items() if until < now]:
        del _challenges[k]
    _challenges[(uid, kind, value)] = now + 300


def _take_challenge(uid: int, kind: str, credential: dict) -> Optional[bytes]:
    try:
        client = json.loads(webauthn.base64url_to_bytes(credential["response"]["clientDataJSON"]))
        value = webauthn.base64url_to_bytes(client["challenge"])
    except (KeyError, TypeError, ValueError):
        return None
    return value if _challenges.pop((uid, kind, value), 0) > time.time() else None


def _descriptors(rows: list[Passkey]) -> list[PublicKeyCredentialDescriptor]:
    known = {t.value: t for t in AuthenticatorTransport}
    return [PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(r.credential_id),
                                          transports=[known[t] for t in r.transports or [] if t in known] or None) for r in rows]


def _error(text: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": text}, status_code=status)


@router.get(PAGE, response_class=HTMLResponse)
def unlock_page(request: Request, next: str = "", status: int = 0, sperren: int = 0, s: Session = Depends(get_session)):
    from .accounts import _page

    u = _me(request, s)
    pid = lock_of(s, request, u.id) if u else 0
    locked = bool(pid) and not unlocked(s, request, u.id, pid)
    if status:  # Abfrage der App, wenn sie wieder in den Vordergrund kommt
        return JSONResponse({"locked": locked})
    if sperren and pid:  # App neu geöffnet oder länger im Hintergrund
        resp = RedirectResponse(f"{PAGE}?next={quote(_next(next))}" if is_locked_path(_next(next).split("?")[0]) else _next(next), status_code=303)
        resp.delete_cookie(UNLOCK, path="/")
        return resp
    if not locked:
        return RedirectResponse(_next(next), status_code=303)
    return _page(request, "entsperren.html", next=_next(next), totp=u.totp_enabled)


@router.post(PAGE)
async def unlock_by_code(request: Request, s: Session = Depends(get_session)):
    """Ausweg ohne Scan: Code aus der Authenticator-App (ohne 2FA das Passwort)."""
    u = _me(request, s)
    if u is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    nxt, code = _next(str(form.get("next", ""))), str(form.get("code", ""))
    back = f"{PAGE}?next={quote(nxt)}&msg="
    keys = (f"ip:{request.client.host if request.client else '?'}", f"user:{u.id}")
    if any(auth.totp_throttle.blocked(k) for k in keys):
        return RedirectResponse(back + quote("Zu viele Fehlversuche – bitte in einigen Minuten erneut versuchen."), status_code=303)
    if not (auth.check_second_factor(s, u, code) if u.totp_enabled else auth.verify_password(code, u.password_hash)):
        for k in keys:
            auth.totp_throttle.hit(k)
        return RedirectResponse(back + quote("Code falsch oder abgelaufen." if u.totp_enabled else "Passwort falsch."), status_code=303)
    for k in keys:
        auth.totp_throttle.clear(k)
    s.commit()
    resp = RedirectResponse(nxt, status_code=303)
    open_for(resp, request, s, u.id, lock_of(s, request, u.id))
    return resp


@router.post("/account/passkey/options")
def options(request: Request, kind: str = "get", s: Session = Depends(get_session)):
    u = _me(request, s)
    if u is None:
        return _error("Anmeldung erforderlich", 401)
    rp_id, _ = _rp(request)
    rows = s.query(Passkey).filter(Passkey.user_id == u.id, Passkey.rp_id == rp_id).all()
    if kind == "create":
        pid = lock_of(s, request, u.id)
        if pid and not unlocked(s, request, u.id, pid):
            return _error("Bitte zuerst entsperren.", 403)
        opts = webauthn.generate_registration_options(
            rp_id=rp_id, rp_name="Hausbuch", user_id=f"hausbuch-{u.id}".encode(), user_name=u.username,
            user_display_name=u.name or u.username, exclude_credentials=_descriptors(rows),
            authenticator_selection=AuthenticatorSelectionCriteria(
                authenticator_attachment=AuthenticatorAttachment.PLATFORM, resident_key=ResidentKeyRequirement.REQUIRED,
                require_resident_key=True, user_verification=UserVerificationRequirement.REQUIRED))
    else:
        if not rows:
            return _error("Für diese Adresse ist kein Fingerabdruck eingerichtet.", 404)
        opts = webauthn.generate_authentication_options(rp_id=rp_id, allow_credentials=_descriptors(rows),
                                                        user_verification=UserVerificationRequirement.REQUIRED)
    _challenge(u.id, kind, opts.challenge)
    return Response(webauthn.options_to_json(opts), media_type="application/json")


def _lock_session(request: Request, s: Session, u: User, pid: int, unlock: bool) -> JSONResponse:
    """Sitzung und Gerät an den Passkey binden; offen erst nach einem Scan."""
    from .accounts import _renew_cookie

    resp = JSONResponse({"ok": True})
    _renew_cookie(resp, request, s, u, lock=pid)
    remember_device(resp, request, s, u.id, pid)
    if unlock:
        open_for(resp, request, s, u.id, pid)
    else:
        resp.delete_cookie(UNLOCK, path="/")
    return resp


@router.post("/account/passkey/register")
async def register(request: Request, s: Session = Depends(get_session)):
    u = _me(request, s)
    if u is None:
        return _error("Anmeldung erforderlich", 401)
    pid = lock_of(s, request, u.id)
    if pid and not unlocked(s, request, u.id, pid):
        return _error("Bitte zuerst entsperren.", 403)
    rp_id, origin = _rp(request)
    try:
        body = await request.json()
        challenge = _take_challenge(u.id, "create", body)
        if challenge is None:
            return _error("Zeit abgelaufen, bitte noch einmal versuchen.")
        done = webauthn.verify_registration_response(credential=body, expected_challenge=challenge, expected_rp_id=rp_id,
                                                     expected_origin=origin, require_user_verification=True)
    except (WebAuthnException, ValueError, TypeError, KeyError, AttributeError):
        return _error("Der Fingerabdruck konnte nicht geprüft werden.")
    cid = webauthn.helpers.bytes_to_base64url(done.credential_id)
    if s.query(Passkey.id).filter(Passkey.credential_id == cid).first():
        return _error("Dieses Gerät ist schon eingerichtet.")
    row = Passkey(user_id=u.id, rp_id=rp_id, credential_id=cid, sign_count=done.sign_count,
                  public_key=webauthn.helpers.bytes_to_base64url(done.credential_public_key),
                  transports=[str(t)[:20] for t in (body.get("response") or {}).get("transports") or []][:6],
                  name=device_name(request.headers.get("user-agent", "")))
    s.add(row)
    s.commit()
    return _lock_session(request, s, u, row.id, unlock=False)


@router.post("/account/passkey/verify")
async def verify(request: Request, s: Session = Depends(get_session)):
    u = _me(request, s)
    if u is None:
        return _error("Anmeldung erforderlich", 401)
    rp_id, origin = _rp(request)
    try:
        body = await request.json()
        challenge = _take_challenge(u.id, "get", body)
        if challenge is None:
            return _error("Zeit abgelaufen, bitte noch einmal versuchen.")
        row = s.query(Passkey).filter(Passkey.credential_id == str(body.get("id")), Passkey.user_id == u.id,
                                      Passkey.rp_id == rp_id).first()
        if row is None:
            return _error("Dieser Fingerabdruck ist hier nicht mehr eingerichtet.", 404)
        done = webauthn.verify_authentication_response(
            credential=body, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
            credential_public_key=webauthn.base64url_to_bytes(row.public_key), credential_current_sign_count=row.sign_count or 0,
            require_user_verification=True)
    except (WebAuthnException, ValueError, TypeError, KeyError, AttributeError):
        return _error("Der Fingerabdruck konnte nicht geprüft werden.")
    row.sign_count, row.last_used = done.new_sign_count, datetime.now()
    s.commit()
    return _lock_session(request, s, u, row.id, unlock=True)


@router.post("/account/passkey/{pid}/delete")
def delete(request: Request, pid: int, s: Session = Depends(get_session)):
    u = _me(request, s)
    if u is None:
        return RedirectResponse("/login", status_code=303)
    mine = lock_of(s, request, u.id)
    if mine and not unlocked(s, request, u.id, mine):
        return RedirectResponse(f"{PAGE}?next=/account", status_code=303)
    row = s.get(Passkey, pid)
    if row is not None and row.user_id == u.id:
        s.delete(row)
        s.commit()
    return RedirectResponse("/account?msg=" + quote("Entfernt. Auf diesem Gerät sind die Finanzen nicht mehr gesperrt."
                                                    if pid == mine else "Gerät entfernt"), status_code=303)


def device_name(agent: str) -> str:
    """Grober Gerätename für die Liste unter „Mein Konto“."""
    for key, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android-Gerät"), ("Windows", "Windows-PC"),
                       ("Macintosh", "Mac"), ("Linux", "Linux-PC")):
        if key in agent:
            return label
    return "Gerät"


def drop_all(s: Session, uid: int) -> None:
    s.query(Passkey).filter(Passkey.user_id == uid).delete()
