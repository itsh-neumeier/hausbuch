"""KI-Zugänge: mehrere Schlüssel (OpenAI, Google Gemini), je Zugang wählbar wofür, mit Protokoll des Token-Verbrauchs.

Alle KI-Anfragen der App laufen über ``ask``. Welche Daten hineingehen, entscheidet und prüft der Aufrufer (Prüfung:
pseudonymisiert, Kategorien und Symbole: nur Firmennamen). Protokolliert werden nur Zeit, Zweck, Modell und Zähler, nie Inhalte.
Fällt ein Zugang aus (Kontingent, Störung), übernimmt der nächste für denselben Zweck freigegebene.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from . import secretbox
from .accounts import _page, _redirect
from .db import AiAccess, AiUsage, get_session, get_settings, save_settings

router = APIRouter()
URL = "/admin/pruefung/ki"
TIMEOUT = 180
OPENAI_URL = "https://api.openai.com/v1"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
PROVIDERS = {"openai": "OpenAI", "gemini": "Google Gemini"}
DEFAULTS = {"openai": "gpt-5-mini", "gemini": "gemini-3.5-flash-lite"}
CHEAP = {"openai": ("mini", "luna", "terra", "nano"), "gemini": ("flash-lite", "flash")}  # bevorzugt in dieser Reihenfolge
USES = {"pruefung": "Finanzprüfung", "kategorien": "Kategorien vorschlagen", "symbole": "Firmensymbole suchen"}
KEEP = timedelta(days=400)


class AiError(RuntimeError):
    """Verständliche Meldung für die Oberfläche; ``status`` = HTTP-Status des Anbieters."""

    def __init__(self, text: str, status: int = 0):
        super().__init__(text)
        self.status = status


# --------------------------------------------------------------------------- Zugänge
def migrate(s: Session) -> None:
    """Bisheriger einzelner OpenAI-Schlüssel → erster Zugang für alle Zwecke."""
    st = get_settings(s)
    if not st.get("openai_key"):
        return
    if s.query(AiAccess).first() is None:
        s.add(AiAccess(name="OpenAI", provider="openai", key=st["openai_key"], model=st.get("openai_model") or DEFAULTS["openai"],
                       models=st.get("openai_models") or "", uses=list(USES)))
    save_settings(s, {"openai_key": "", "openai_model": "", "openai_models": ""})
    s.commit()


def accesses(s: Session, use: str) -> list[AiAccess]:
    rows = s.query(AiAccess).filter(AiAccess.active.is_(True)).order_by(AiAccess.sort, AiAccess.id)
    return [a for a in rows if use in (a.uses or []) and secretbox.maybe_decrypt(a.key)]


def available(s: Session, use: str) -> bool:
    return bool(accesses(s, use))


# --------------------------------------------------------------------------- Anbieter
def explain(provider: str, status: int, data, model: str = "") -> str:
    """Fehler des Anbieters verständlich (v. a. Grenzen kostenloser Zugänge)."""
    who = PROVIDERS[provider]
    err = data.get("error") if isinstance(data, dict) else None
    err = err if isinstance(err, dict) else {}
    code, msg = str(err.get("code") or err.get("type") or ""), str(err.get("message") or "")[:200]
    if status == 401 or "api key not valid" in msg.lower():
        return f"{who}: API-Schlüssel ungültig oder widerrufen."
    if code == "insufficient_quota":
        return f"{who}: Kontingent aufgebraucht oder kein Guthaben. Ein günstigeres Modell wählen oder später erneut versuchen."
    if status == 429:
        return f"{who}: zu viele Anfragen oder Tageskontingent erreicht, bitte später erneut versuchen."
    if status in (403, 404) or code in ("model_not_found", "unsupported_model"):
        return f"{who}: Modell „{model}“ ist für diesen Zugang nicht freigegeben. „Testen“ schlägt ein passendes vor."
    return f"{who}: Fehler (HTTP {status}) {msg}".strip()


def _send(provider: str, model: str, method, url: str, **kw) -> dict:
    try:
        r = method(url, **kw)
    except httpx.HTTPError as e:
        raise AiError(f"{PROVIDERS[provider]} nicht erreichbar ({type(e).__name__})") from e
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400:
        raise AiError(explain(provider, r.status_code, data, model), r.status_code)
    return data if isinstance(data, dict) else {}


def _headers(provider: str, key: str) -> dict:
    auth = {"Authorization": f"Bearer {key}"} if provider == "openai" else {"x-goog-api-key": key}
    return {**auth, "Content-Type": "application/json"}


def _openai(key: str, model: str, system: str, text: str, name: str, schema: dict, web: bool, limit: Optional[int]) -> tuple[str, dict]:
    body = {"model": model, "store": False,
            "input": [{"role": "system", "content": system}, {"role": "user", "content": text}],
            "text": {"format": {"type": "json_schema", "name": name, "strict": True, "schema": schema}}}
    if limit:
        body["max_output_tokens"] = limit
    if web:
        body["tools"] = [{"type": "web_search"}]
    args = {"headers": _headers("openai", key), "timeout": TIMEOUT}
    try:
        data = _send("openai", model, httpx.post, f"{OPENAI_URL}/responses", json=body, **args)
    except AiError as e:
        if not web or e.status != 400:
            raise
        body = {k: v for k, v in body.items() if k != "tools"}  # Modell ohne Websuche: aus seinem Wissen
        data = _send("openai", model, httpx.post, f"{OPENAI_URL}/responses", json=body, **args)
    u, parts = data.get("usage") or {}, [c for o in data.get("output", []) for c in (o.get("content") or [])]
    usage = {"tokens_in": u.get("input_tokens") or 0, "tokens_out": u.get("output_tokens") or 0,
             "searches": sum(o.get("type") == "web_search_call" for o in data.get("output", []))}
    if no := next((c.get("refusal") for c in parts if c.get("type") == "refusal"), None):
        return f"!Das Modell hat abgelehnt: {str(no)[:200]}", usage
    return "".join(c.get("text") or "" for c in parts if c.get("type") == "output_text"), usage


def _gemini(key: str, model: str, system: str, text: str, name: str, schema: dict, web: bool, limit: Optional[int]) -> tuple[str, dict]:
    """Interactions-API. Ohne Google-Suche: deren Bedingungen erlauben nicht, Ergebnisse auszuwerten und zu speichern."""
    body = {"model": model, "store": False, "system_instruction": system, "input": text,
            "response_format": {"type": "text", "mime_type": "application/json", "schema": schema}}
    if limit:
        body["generation_config"] = {"max_output_tokens": limit}
    data = _send("gemini", model, httpx.post, f"{GEMINI_URL}/interactions", json=body, headers=_headers("gemini", key), timeout=TIMEOUT)
    u = data.get("usage") or {}
    usage = {"tokens_in": (u.get("total_input_tokens") or 0) + (u.get("total_tool_use_tokens") or 0),
             "tokens_out": (u.get("total_output_tokens") or 0) + (u.get("total_thought_tokens") or 0), "searches": 0}
    return "".join(c.get("text") or "" for x in data.get("steps", []) if x.get("type") == "model_output"
                   for c in (x.get("content") or []) if c.get("type") == "text"), usage


def _call(s: Session, a: AiAccess, use: str, system: str, text: str, name: str, schema: dict, web: bool, limit: Optional[int]) -> dict:
    """Eine Anfrage an einen Zugang; Verbrauch und Ausgang werden immer protokolliert."""
    log = AiUsage(access=a.name, provider=a.provider, model=a.model, purpose=use, ok=False)
    try:
        key = secretbox.maybe_decrypt(a.key) or ""
        answer, usage = (_gemini if a.provider == "gemini" else _openai)(key, a.model, system, text, name, schema, web, limit)
        log.tokens_in, log.tokens_out, log.searches = usage["tokens_in"], usage["tokens_out"], usage["searches"]
        if answer.startswith("!"):
            raise AiError(answer[1:])
        try:
            out = json.loads(answer)
        except ValueError as e:
            raise AiError(f"{PROVIDERS[a.provider]}: Antwort leer oder unvollständig.") from e
        if not isinstance(out, dict):
            raise AiError(f"{PROVIDERS[a.provider]}: unerwartete Antwort.")
        log.ok = True
        return out
    except AiError as e:
        log.error = str(e)[:300]
        raise
    finally:
        s.add(log)
        s.query(AiUsage).filter(AiUsage.at < datetime.now() - KEEP).delete(synchronize_session=False)
        s.commit()


def ask(s: Session, use: str, system: str, payload: dict, name: str, schema: dict, web: bool = False,
        limit: Optional[int] = None) -> tuple[dict, str]:
    """Strukturierte Antwort (JSON-Schema) vom ersten Zugang, der sie liefert → (Antwort, Modell)."""
    rows = accesses(s, use)
    if not rows:
        raise AiError(f"Kein KI-Zugang für „{USES[use]}“ hinterlegt (Finanzen → Einstellungen → KI-Zugänge).")
    text, errors = json.dumps(payload, ensure_ascii=False), []
    for a in rows:
        try:
            return _call(s, a, use, system, text, name, schema, web, limit), a.model
        except AiError as e:
            errors.append(str(e))
    raise AiError(" · ".join(dict.fromkeys(errors)))


# --------------------------------------------------------------------------- Modelle und Test
def suggest(provider: str, models: list[str]) -> list[str]:
    """Günstige Kandidaten, jeweils neueste zuerst; ohne datierte Stände und Vorschauen."""
    cheap = CHEAP[provider]
    plain = sorted((m for m in models if not re.search(r"-\d{4}-\d{2}-\d{2}$|preview|-\d{3}$", m) and any(c in m for c in cheap)), reverse=True)
    return sorted(plain, key=lambda m: (next(i for i, c in enumerate(cheap) if c in m), not m.startswith(("gpt", "gemini"))))


def list_models(provider: str, key: str) -> list[str]:
    url = f"{OPENAI_URL}/models" if provider == "openai" else f"{GEMINI_URL}/models?pageSize=1000"
    data = _send(provider, "", httpx.get, url, headers=_headers(provider, key), timeout=30)
    if provider == "openai":
        ids = [m.get("id", "") for m in data.get("data", [])]
        ids = [i for i in ids if re.match(r"^(gpt|o\d)", i)]
    else:
        ids = [m.get("name", "").removeprefix("models/") for m in data.get("models", [])]
        ids = [i for i in ids if i.startswith("gemini")]
    return sorted(i for i in ids if not re.search(r"audio|realtime|live|tts|image|transcribe|search|embedding|robotics|computer", i))


def probe(s: Session, a: AiAccess) -> str:
    """Mini-Anfrage; leer = Modell und Schlüssel funktionieren, sonst der Grund."""
    schema = {"type": "object", "additionalProperties": False, "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
    try:
        _call(s, a, "test", "Antworte mit ok = true.", "{}", "test", schema, False, 2000)
        return ""
    except AiError as e:
        return str(e)


def test(s: Session, a: AiAccess) -> str:
    """Zugang prüfen; funktioniert das Modell nicht, ein günstiges einstellen, das mit diesem Zugang läuft."""
    try:
        models = list_models(a.provider, secretbox.maybe_decrypt(a.key) or "")
    except AiError as e:
        return f"Test fehlgeschlagen: {e}"
    a.models = ",".join(models)
    if not (why := probe(s, a)):
        return f"Schlüssel gültig, Modell „{a.model}“ funktioniert ✓"
    old = a.model
    for cand in [m for m in suggest(a.provider, models) if m != old][:4]:
        a.model = cand
        if not probe(s, a):
            s.commit()
            return f"{why} → stattdessen „{cand}“ eingestellt, das funktioniert ✓"
    a.model = old
    s.commit()
    return f"{why} · Kein günstiges Modell gefunden, das mit diesem Zugang funktioniert."


# --------------------------------------------------------------------------- Verbrauch
def usage(s: Session, today: Optional[date] = None) -> dict:
    """Verbrauch im laufenden und letzten Monat je Zugang und Zweck."""
    today = today or date.today()
    this = datetime(today.year, today.month, 1)
    last = (this - timedelta(days=1)).replace(day=1)
    label = {**USES, "test": "Test"}

    def month(start: datetime, end: datetime) -> dict:
        q = s.query(AiUsage.access, AiUsage.model, AiUsage.purpose, func.count(), func.sum(AiUsage.tokens_in), func.sum(AiUsage.tokens_out),
                    func.sum(AiUsage.searches), func.sum(case((AiUsage.ok.is_(True), 0), else_=1)))
        q = q.filter(AiUsage.at >= start, AiUsage.at < end).group_by(AiUsage.access, AiUsage.model, AiUsage.purpose)
        rows = [{"access": a, "model": m, "purpose": label.get(p, p), "n": n, "in": i or 0, "out": o or 0, "web": w or 0, "errors": e or 0}
                for a, m, p, n, i, o, w, e in q]
        rows.sort(key=lambda r: -(r["in"] + r["out"]))
        return {"rows": rows, "n": sum(r["n"] for r in rows), "tokens": sum(r["in"] + r["out"] for r in rows)}

    return {"this": month(this, datetime.max), "last": month(last, this), "label": label,
            "log": s.query(AiUsage).order_by(AiUsage.id.desc()).limit(50).all()}


# --------------------------------------------------------------------------- Web
def thousands(n) -> str:
    return f"{int(n or 0):,}".replace(",", ".")


@router.get(URL, response_class=HTMLResponse)
def ai_page(request: Request, s: Session = Depends(get_session)):
    rows = []
    for a in s.query(AiAccess).order_by(AiAccess.sort, AiAccess.id):
        key, models = secretbox.maybe_decrypt(a.key) or "", [m for m in (a.models or "").split(",") if m]
        good = suggest(a.provider, models)
        rows.append({"a": a, "hint": "…" + key[-4:] if len(key) > 8 else "", "models": good + [m for m in models if m not in good]})
    return _page(request, "ki.html", rows=rows, providers=PROVIDERS, uses=USES, defaults=DEFAULTS, usage=usage(s), th=thousands)


@router.post(URL)
async def ai_save(request: Request, s: Session = Depends(get_session)):
    form = await request.form()
    raw = str(form.get("id", ""))
    a = s.get(AiAccess, int(raw)) if raw.isdecimal() else None
    if form.get("delete"):
        if a is not None:
            s.delete(a)
            s.commit()
        return _redirect(URL, "Zugang gelöscht")
    key = str(form.get("key", "")).strip()
    provider = a.provider if a is not None else str(form.get("provider", ""))
    if provider not in PROVIDERS:
        return _redirect(URL, "Bitte einen Anbieter wählen")
    if key and (len(key) < 12 or not key.isascii() or re.search(r"\s", key) or (provider == "openai") != key.startswith("sk-")):
        return _redirect(URL, f"Das sieht nicht nach einem Schlüssel von {PROVIDERS[provider]} aus" + (" (beginnt mit „sk-“)." if provider == "openai" else "."))
    if a is None:
        if not key:
            return _redirect(URL, "Bitte den API-Schlüssel eintragen")
        s.add(a := AiAccess(provider=provider, sort=(s.query(func.max(AiAccess.sort)).scalar() or 0) + 1))
    if key:
        a.key = secretbox.encrypt(key)
    a.name = " ".join(str(form.get("name", "")).split())[:60] or PROVIDERS[provider]
    a.model = re.sub(r"[^A-Za-z0-9._:-]", "", str(form.get("model", "")))[:60] or DEFAULTS[provider]
    a.uses = [u for u in USES if u in form.getlist("uses")]
    a.active = bool(form.get("active")) or not raw
    if str(form.get("sort", "")).isdecimal():
        a.sort = min(int(form["sort"]), 99)
    s.commit()
    msg = f"{a.name} gespeichert"
    if form.get("test"):
        import asyncio

        from .db import SessionLocal

        def run(aid: int) -> str:
            with SessionLocal() as own:
                return test(own, own.get(AiAccess, aid))

        msg += " · " + await asyncio.to_thread(run, a.id)
    return _redirect(URL, msg)
