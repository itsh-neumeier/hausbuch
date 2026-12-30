"""Firmensymbole an den Umsätzen (Amazon, Shell, REWE …).

1. Welche Website gehört zum Empfänger? Eingebaute Liste bekannter Firmen → eigene Angabe → auf Wunsch KI mit Websuche.
2. Das Symbol kommt direkt von der Website der Firma (Touch-Icon/Favicon) und liegt danach in der eigenen Datenbank;
   kein Symboldienst sieht mit, wo eingekauft wurde. Sperrt sich eine Website, lässt sich ein Bild hochladen.

An die KI gehen nur Firmennamen – keine Personen, Beträge, Daten, IBANs oder Verwendungszwecke. Im Repo liegen keine Logos
(Markenrechte), nur Internetadressen.
"""

from __future__ import annotations

import io
import ipaddress
import logging
import re
import socket
import threading
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from . import payee, sepa
from .accounts import _page, _redirect
from .db import AccountTxn, Logo, LogoImage, SessionLocal, get_session, get_settings, save_settings

log = logging.getLogger("logos")
router = APIRouter()

# Muster auf dem normalisierten Namen (Großbuchstaben, „&“ → Leerzeichen). „MUELLER“ allein ist meist ein Nachname.
KNOWN = [(re.compile(p), d) for p, d in (line.rsplit(None, 1) for line in r"""
\bAMAZON|\bAMZN amazon.de
\bAUDIBLE audible.de
^MUELLER( (SAGT|DROGERIE|HANDELS\w*|LTD|GMBH|FIL\w*|\d+)\b.*)?$|DROGERIE MUELLER mueller.de
^H M( |$)|HENNES hm.com
\bOPENAI|\bCHATGPT openai.com
\bANTHROPIC|\bCLAUDE AI anthropic.com
^JET( |$) jet.de
\bSHELL\b shell.de
\bARAL\b aral.de
\bESSO\b esso.de
\bTOTALENERGIES|^TOTAL( |$) totalenergies.de
\bREWE\b rewe.de
\bEDEKA\b edeka.de
\bALDI NORD aldi-nord.de
\bALDI\b aldi-sued.de
\bLIDL\b lidl.de
\bKAUFLAND\b kaufland.de
\bPENNY\b penny.de
\bNETTO\b netto-online.de
\bNORMA\b norma-online.de
^DM( |$)|DM DROGERIE dm.de
\bROSSMANN\b rossmann.de
\bIKEA\b ikea.com
^OBI( |$) obi.de
\bHORNBACH\b hornbach.de
\bBAUHAUS\b bauhaus.info
\bTOOM\b toom.de
\bMEDIA ?MARKT mediamarkt.de
\bSATURN\b saturn.de
^OTTO (GMBH|PAYMENTS|DE|VERSAND) otto.de
\bZALANDO\b zalando.de
\bEBAY\b ebay.de
\bKLARNA\b klarna.com
\bPAYPAL\b paypal.com
\bSPOTIFY\b spotify.com
\bNETFLIX\b netflix.com
\bDISNEY disneyplus.com
^APPLE( |$)|\bITUNES\b apple.com
\bGOOGLE\b google.com
\bMICROSOFT\b microsoft.com
\bGITHUB\b github.com
\bTELEKOM DEUTSCHLAND|DEUTSCHE TELEKOM telekom.de
\bVODAFONE\b vodafone.de
^O2( |$)|TELEFONICA o2online.de
^1 1( |$)|\b1UND1\b 1und1.de
\bDEUTSCHE BAHN|\bDB (VERTRIEB|FERNVERKEHR) bahn.de
\bDHL\b dhl.de
\bDEUTSCHE POST deutschepost.de
\bHUK\b huk.de
\bALLIANZ\b allianz.de
^LBS( |$) lbs.de
\bSIGNAL IDUNA signal-iduna.de
\bDEVK\b devk.de
\bAXA\b axa.de
\bDEBEKA\b debeka.de
\bGENERALI\b generali.de
\bVERSICHERUNGSKAMMER\b vkb.de
^R V (VERSICHERUNG|ALLGEMEINE|LEBENS) ruv.de
\bGOTHAER\b gothaer.de
\bWUESTENROT\b wuestenrot.de
\bLVM\b lvm.de
\bBARMENIA\b barmenia.de
\bHANSEMERKUR|\bHANSE MERKUR hansemerkur.de
\bTECHNIKER KRANKENKASSE tk.de
\bAOK\b aok.de
\bBARMER\b barmer.de
\bDAK\b dak.de
\bXXXL xxxlutz.de
\bADAC\b adac.de
\bMCDONALD|\bMC DONALD mcdonalds.de
\bBURGER KING\b burgerking.de
\bDECATHLON\b decathlon.de
\bDEICHMANN\b deichmann.com
\bFRESSNAPF\b fressnapf.de
^C A( |$) c-and-a.com
\bTCHIBO\b tchibo.de
\bTHALIA\b thalia.de
^ACTION( |$) action.com
\bTEDI\b tedi.com
^KIK( |$) kik.de
\bTAKKO\b takko.com
\bNINTENDO\b nintendo.de
\bAIRBNB\b airbnb.de
\bBOOKING COM booking.com
\bLIEFERANDO\b lieferando.de
\bLUFTHANSA\b lufthansa.com
\bRYANAIR\b ryanair.com
^E ON( |$) eon.de
\bSPARKASSE\b sparkasse.de
""".strip().splitlines())]

DOMAIN = re.compile(r"(?=.{4,100}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")
# Verzeichnisse und Netzwerke sind nie die Website der gesuchten Firma
GENERIC = re.compile(r"(^|\.)(wikipedia\.org|facebook\.com|instagram\.com|linkedin\.com|xing\.com|youtube\.com|tiktok\.com|yelp\.[a-z]+|"
                     r"northdata\.[a-z]+|gelbeseiten\.de|dasoertliche\.de|11880\.com|tripadvisor\.[a-z]+)$")
PRIVATE = re.compile(r"PRAXIS|KLINIK|KRANKENHAUS|APOTHEKE|ARZT|AERZT|THERAP|KANZLEI|ANWALT|NOTAR")  # Heikles nie an die KI
AGENT = "Mozilla/5.0 (compatible; icon-fetcher/1.0)"
SIZE, MAX_IMAGE, MAX_PAGE = 96, 1_500_000, 1_500_000
RETRY = timedelta(days=30)
_lock = threading.Lock()


def key(name: str) -> str:
    from .learn import norm

    base = re.sub(r"\b\w*\d\w*\b", " ", norm(re.sub(r"\s\([^()]*\)$", "", name or "")))  # „Spotify AB (PayPal)“, Filialnummern
    return " ".join(base.split())[:120]


def known(name: str) -> str:
    from .learn import norm

    n = norm(re.sub(r"\s\([^()]*\)$", "", name or ""))
    return next((d for rx, d in KNOWN if rx.search(n)), "") if n else ""


def clean_domain(text: str) -> str:
    """„https://www.firma.de/start“ → „firma.de“; ungültig → leer."""
    t = (text or "").strip().lower()
    host = (urlsplit(t if "//" in t else "//" + t).hostname or "").removeprefix("www.").rstrip(".")
    return host if DOMAIN.fullmatch(host) and not host.endswith((".local", ".internal", ".lan", ".home", ".localhost")) else ""


# --------------------------------------------------------------------------- Anzeige
_state: Optional[tuple[dict, dict]] = None


def invalidate() -> None:
    global _state
    _state = None


def _load(s: Session) -> tuple[dict, dict]:
    global _state
    if _state is None:
        mapped = {x.key: x.domain for x in s.query(Logo)}
        have = {d: f"/admin/finanzen/symbol/{i}?v={int(at.timestamp()) if at else 0}"
                for i, d, at in s.query(LogoImage.id, LogoImage.domain, LogoImage.fetched_at).filter(LogoImage.image.isnot(None))}
        _state = mapped, have
    return _state


def domain(name: str, mapped: dict) -> str:
    """Eigene bzw. gefundene Zuordnung vor der eingebauten Liste."""
    return mapped.get(key(name)) or known(name)


def url(name: str) -> str:
    """Adresse des Symbols für einen Empfänger oder leer (Template-Funktion ``logo``)."""
    try:
        if _state is None:
            with SessionLocal() as s:
                _load(s)
        mapped, have = _state or ({}, {})
        return have.get(domain(name, mapped), "") if name else ""
    except Exception:  # noqa: BLE001 – ein fehlendes Symbol darf keine Seite stören
        return ""


# --------------------------------------------------------------------------- Abruf von der Firmenseite
class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        rel = a.get("rel", "").lower()
        if tag != "link" or "icon" not in rel or "mask" in rel or not a.get("href") or ".svg" in a["href"].lower() or a["href"].startswith("data:"):
            return
        m = re.match(r"(\d+)x\d+", a.get("sizes", "").lower())
        self.found.append((int(m[1]) if m else 180 if "apple" in rel else 32, a["href"]))


def _public(host: str) -> bool:
    """Nur öffentliche Adressen – eine Domain darf nie ins Heimnetz führen."""
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return bool(ips) and all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in ips)


def _get(client: httpx.Client, link: str, limit: int) -> tuple[bytes, str]:
    """GET über https mit Größengrenze; jede Weiterleitung wird neu geprüft."""
    for _ in range(5):
        u = urlsplit(link)
        if u.scheme != "https" or u.port not in (None, 443) or not clean_domain(u.hostname or "") or not _public(u.hostname):
            raise ValueError("Adresse nicht erlaubt")
        with client.stream("GET", link) as r:
            if r.is_redirect:
                link = urljoin(link, r.headers.get("location", ""))
                continue
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            data = b""
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) > limit:
                    raise ValueError("zu groß")
            return data, link
    raise ValueError("zu viele Weiterleitungen")


def to_png(raw: bytes, smallest: int = 16) -> Optional[bytes]:
    """Bild prüfen und als quadratisches PNG ablegen (nie das Original ausliefern)."""
    from PIL import Image

    try:
        im = Image.open(io.BytesIO(raw), formats=["PNG", "JPEG", "ICO", "GIF", "WEBP"])
        if max(im.size) > 4096 or min(im.size) < smallest:
            return None
        im = im.convert("RGBA")
    except Exception:  # noqa: BLE001 – Pillow meldet kaputte Dateien mit vielen Fehlerarten
        return None
    if im.getchannel("A").getextrema()[1] == 0:  # vollständig durchsichtig
        return None
    im.thumbnail((SIZE, SIZE))
    side = max(im.size)
    out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    out.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def fetch(dom: str) -> tuple[Optional[bytes], str]:
    """Bestes Symbol der Website → (PNG, Fehlertext)."""
    from PIL import Image

    best, size, error = None, 0, "kein Symbol gefunden"
    with httpx.Client(timeout=8, follow_redirects=False, headers={"User-Agent": AGENT, "Accept-Language": "de"}) as c:
        for host in (f"www.{dom}", dom):
            links, base = [], f"https://{host}/"
            try:
                page, base = _get(c, base, MAX_PAGE)
                p = _Links()
                p.feed(page.decode("utf-8", "replace"))
                links = [urljoin(base, h) for _, h in sorted(p.found, key=lambda x: -x[0])[:4]]
            except (ValueError, httpx.HTTPError, httpx.InvalidURL) as e:
                error = str(e)[:100] or type(e).__name__
            for link in dict.fromkeys([*links, urljoin(base, "/apple-touch-icon.png"), urljoin(base, "/favicon.ico")]):
                try:
                    png = to_png(_get(c, link, MAX_IMAGE)[0])
                except (ValueError, httpx.HTTPError, httpx.InvalidURL) as e:
                    error = str(e)[:100] or type(e).__name__
                    continue
                if png:
                    w = Image.open(io.BytesIO(png)).width
                    if w > size:
                        best, size = png, w
                    if size >= 64:
                        return best, ""
            if best:
                return best, ""
    return None, error


# --------------------------------------------------------------------------- Empfänger und KI
def in_house(k: str, person_words: set[str]) -> bool:
    """Besteht der Name nur aus Namen von Bewohnern und Benutzern? Die haben kein Firmensymbol („Musterfrau Bau GmbH“ schon)."""
    words = [w for w in k.split() if len(w) >= 4 and w not in {"FAMILIE", "HERR", "FRAU"}]
    return bool(words) and all(w in person_words for w in words)


def merchants(s: Session, days: int = 400) -> list[dict]:
    """Empfänger der letzten Monate, häufigste zuerst. ``ask`` = Name geht an die KI, sonst steht in ``why`` der Grund."""
    from .konten import own_ibans
    from .learn import persons, sanitize

    own, pw, out = own_ibans(s), persons(s), {}
    q = s.query(AccountTxn.name, AccountTxn.purpose, AccountTxn.iban).filter(AccountTxn.booking_date >= date.today() - timedelta(days=days))
    for t in q:
        if sepa.normalize_iban(t.iban) in own:
            continue
        name = payee.name(t)
        if not (k := key(name)):
            continue
        g = out.setdefault(k, {"key": k, "name": name, "n": 0, "ask": False})
        g["n"] += 1
        if PRIVATE.search(k):
            g["why"] = "nicht an die KI gegeben, Praxis oder Kanzlei"
        elif in_house(k, pw):
            g["why"] = "Name aus dem Haus, keine Firma"
        elif not payee.merchant(t) and sanitize(name):
            g["ask"] = True
        else:
            g.setdefault("why", "nicht an die KI gegeben, steht nur im Verwendungszweck")
        # Händler hinter PayPal & Co. stehen nur im Verwendungszweck – der geht nie an die KI
    return sorted(out.values(), key=lambda g: -g["n"])


SYSTEM = ("Du findest zu Firmennamen aus deutschen Kontoumsätzen die offizielle Website. Nutze die Websuche, wenn du die Firma nicht "
          "sicher kennst. „domain“ ist nur die Hauptdomain der Firma oder Kette (z. B. beispiel.de), keine Verzeichnisse, sozialen "
          "Netzwerke oder Wikipedia. Ist es der Name einer Privatperson, suche nicht und lass domain leer. Nicht eindeutig oder keine Website: domain leer. „sicher“ = Wahrscheinlichkeit 0–1.")


def ai_domains(s: Session, names: list[str]) -> dict[str, str]:
    """Firmenname → Domain (leer = keine gefunden)."""
    from . import ai
    from .learn import sanitize

    ids = {f"F{i}": n for i, n in enumerate(names, 1)}
    payload = {"firmen": [{"id": i, "name": sanitize(n)} for i, n in ids.items()]}
    schema = {"type": "object", "additionalProperties": False, "required": ["firmen"], "properties": {"firmen": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "domain", "sicher"],
        "properties": {"id": {"type": "string"}, "domain": {"type": "string"}, "sicher": {"type": "number"}}}}}}
    answer, _ = ai.ask(s, "symbole", SYSTEM, payload, "websites", schema, web=True, limit=12000)
    rows = answer.get("firmen") or []
    out = dict.fromkeys(names, "") if rows else {}  # in der Antwort ausgelassen = nicht gefunden, sonst morgen wieder gefragt
    for z in rows:
        if n := ids.get(z.get("id")):
            d = clean_domain(str(z.get("domain") or ""))
            out[n] = d if d and not GENERIC.search(d) and float(z.get("sicher") or 0) >= 0.7 else ""
    return out


def ai_max(st: dict) -> int:
    raw = str(st.get("fin_logo_ai_max") or "20")
    return min(max(int(raw), 1), 50) if raw.isdecimal() else 20


def tick(s: Session, now: Optional[datetime] = None, manual: bool = False) -> int:
    """Neue Empfänger nachschlagen und fehlende Symbole laden (alle paar Minuten, KI höchstens eine Anfrage am Tag)."""
    from . import ai

    now = now or datetime.now()
    st, groups = get_settings(s), merchants(s)
    if not groups or st.get("fin_logos") == "0":
        return 0
    mapped = {x.key: x.domain for x in s.query(Logo)}
    if st.get("fin_logo_ai") == "1" and ai.available(s, "symbole") and (manual or st.get("fin_logo_ai_day") != now.date().isoformat()):
        ask = [g for g in groups if g["ask"] and g["key"] not in mapped and not known(g["name"])][:ai_max(st)]
        if ask:
            save_settings(s, {"fin_logo_ai_day": now.date().isoformat()})
            try:
                found = ai_domains(s, [g["name"] for g in ask])
                for g in ask:
                    if g["name"] in found:
                        s.add(Logo(key=g["key"], name=g["name"][:200], domain=found[g["name"]], source="ki"))
                        mapped[g["key"]] = found[g["name"]]
                msg = f"{now:%d.%m.%Y %H:%M}: {len(ask)} Firmen gesucht, {sum(bool(d) for d in found.values())} gefunden"
            except ai.AiError as e:
                msg = f"{now:%d.%m.%Y %H:%M}: {e}"
            save_settings(s, {"fin_logo_msg": msg})
            s.commit()
    rows = {x.domain: x for x in s.query(LogoImage)}
    todo = [d for d in dict.fromkeys(domain(g["name"], mapped) for g in groups)
            if d and not d.startswith("upload:") and (d not in rows or (rows[d].image is None and (manual or now - rows[d].fetched_at > RETRY)))]
    n = 0
    for d in todo[:40 if manual else 10]:
        png, error = fetch(d)
        x = rows.get(d)
        if x is None:
            s.add(x := LogoImage(domain=d))
        x.image, x.error, x.fetched_at = png, error, now
        s.commit()
        n += bool(png)
        invalidate()
    invalidate()
    return n


def background(manual: bool = False) -> bool:
    if _lock.locked():
        return False

    def go():
        if not _lock.acquire(blocking=False):
            return
        try:
            with SessionLocal() as s:
                tick(s, manual=manual)
        except Exception:  # noqa: BLE001
            log.exception("Firmensymbole")
        finally:
            _lock.release()

    threading.Thread(target=go, daemon=True, name="logos").start()
    return True


# --------------------------------------------------------------------------- Web
PAGE = "/admin/finanzen/symbole"


@router.get("/admin/finanzen/symbol/{lid}")
def image(lid: int, s: Session = Depends(get_session)):
    x = s.get(LogoImage, lid)
    if x is None or not x.image:
        raise HTTPException(404)
    return Response(x.image, media_type="image/png", headers={"Cache-Control": "private, max-age=2592000", "X-Content-Type-Options": "nosniff"})


@router.get(PAGE, response_class=HTMLResponse)
def page(request: Request, s: Session = Depends(get_session)):
    from . import ai

    mapped, have = _load(s)
    src = {x.key: x.source for x in s.query(Logo)}
    errors = {d: e for d, e in s.query(LogoImage.domain, LogoImage.error).filter(LogoImage.image.is_(None))}
    rows = merchants(s)
    for g in rows:
        d = domain(g["name"], mapped)
        g.update(domain="" if d.startswith("upload:") else d, url=have.get(d, ""), error=errors.get(d, ""),
                 source={"ki": "KI", "hand": "von Hand"}.get(src.get(g["key"], ""), "bekannt" if d else ""))
        g["next"] = g["ask"] and g["key"] not in mapped and not d
        if not d and not g["next"]:
            g["error"] = "KI fand keine Website" if g["key"] in mapped else g.get("why", "")
    return _page(request, "logos.html", st=get_settings(s), has_key=ai.available(s, "symbole"), ai_max=ai_max(get_settings(s)), running=_lock.locked(),
                 done=[g for g in rows if g["url"]], open=[g for g in rows if not g["url"]], ask=[g for g in rows if g["next"]])


@router.post(PAGE + "/optionen")
async def options(request: Request, s: Session = Depends(get_session)):
    form = await request.form()
    save_settings(s, {"fin_logos": "1" if form.get("fin_logos") else "0", "fin_logo_ai": "1" if form.get("fin_logo_ai") else "0",
                      "fin_logo_ai_max": str(ai_max({"fin_logo_ai_max": str(form.get("fin_logo_ai_max", "")).strip()}))})
    s.commit()
    return _redirect(PAGE, "Gespeichert")


@router.post(PAGE + "/laden")
def load_now():
    return _redirect(PAGE, "Suche läuft, die Symbole erscheinen in ein paar Minuten" if background(manual=True) else "Suche läuft bereits")


@router.post(PAGE)
async def assign(request: Request, s: Session = Depends(get_session)):
    """Website oder eigenes Bild für einen Empfänger festlegen; leer = kein eigener Eintrag mehr."""
    form = await request.form()
    k = str(form.get("key", ""))[:120]
    if not k:
        return _redirect(PAGE, "Empfänger fehlt")
    row = s.query(Logo).filter(Logo.key == k).first()
    file, now = form.get("file"), datetime.now()
    raw = await file.read(MAX_IMAGE + 1) if getattr(file, "filename", "") else b""
    text = str(form.get("domain", "")).strip()
    if raw:
        png = to_png(raw) if len(raw) <= MAX_IMAGE else None
        if png is None:
            return _redirect(PAGE, "Bild nicht lesbar (PNG, JPEG, WebP, GIF oder ICO bis 1,5 MB)")
        dom, msg = f"upload:{k}"[:130], "Eigenes Symbol gespeichert"
        error = ""
    elif text:
        if not (dom := clean_domain(text)):
            return _redirect(PAGE, "Das ist keine gültige Internetadresse")
        import asyncio

        png, error = await asyncio.to_thread(fetch, dom)
        msg = "Symbol geladen" if png else f"{dom} liefert kein Symbol ({error}). Du kannst ein Bild hochladen."
    else:
        if row:
            s.delete(row)
        s.commit()
        invalidate()
        return _redirect(PAGE, "Eigene Angabe entfernt")
    if row is None:
        s.add(row := Logo(key=k))
    row.name, row.domain, row.source = str(form.get("name", ""))[:200], dom, "hand"
    img = s.query(LogoImage).filter(LogoImage.domain == dom).first()
    if img is None:
        s.add(img := LogoImage(domain=dom))
    if png or not img.image:
        img.image, img.error, img.fetched_at = png, error, now
    s.commit()
    invalidate()
    return _redirect(PAGE, msg)
