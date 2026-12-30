"""Firmensymbole: Zuordnung, Abruf nur aus dem öffentlichen Netz, KI nur mit Firmennamen."""

import io
import json
from datetime import date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import ai, logos, secretbox
from app.db import AccountTxn, AiAccess, AiUsage, Logo, LogoImage, Party, SessionLocal, get_settings, save_settings
from app.main import app


def png(size=128, color=(200, 30, 30, 255), fmt="PNG"):
    b = io.BytesIO()
    Image.new("RGBA", (size, size), color).save(b, fmt)
    return b.getvalue()


@pytest.fixture
def client():
    with TestClient(app) as c:
        with SessionLocal() as s:
            for m in (AccountTxn, Logo, LogoImage, AiAccess, AiUsage):
                s.query(m).delete()
            save_settings(s, {"fin_logos": "1", "fin_logo_ai": "0", "fin_logo_ai_day": "", "fin_logo_msg": ""})
            s.commit()
        logos.invalidate()
        yield c
    logos.invalidate()


def add(*names, purpose="Einkauf"):
    with SessionLocal() as s:
        for i, n in enumerate(names):
            s.add(AccountTxn(account_iban="DE1", booking_date=date.today(), amount=-5, name=n, purpose=purpose, digest=f"{n}{i}"))
        s.commit()


def access(uses=("symbole",), provider="openai", name="A", sort=0):
    with SessionLocal() as s:
        s.add(AiAccess(name=name, provider=provider, key=secretbox.encrypt("sk-test-1234567890"), model="m-" + name, uses=list(uses), sort=sort))
        s.commit()


def test_known_companies():
    for name, want in (("AMAZON PAYMENTS EUROPE S.C.A.", "amazon.de"), ("MUELLER SAGT DANKE", "mueller.de"), ("Müller GmbH & Co. KG", "mueller.de"),
                       ("Müller Hans", ""), ("Peter Müller", ""), ("H&M 0123", "hm.com"), ("OPENAI *CHATGPT SUBSCR", "openai.com"), ("JET TANKSTELLE", "jet.de"),
                       ("SHELL 4711", "shell.de"), ("Spotify AB (PayPal)", "spotify.com"), ("Otto Beispiel", ""), ("ALDI NORD", "aldi-nord.de"), ("", "")):
        assert logos.known(name) == want, name
    assert logos.key("Bäckerei Muster 0815 (PayPal)") == "BAECKEREI MUSTER"


def test_domains_and_private_network(monkeypatch):
    for text, want in (("https://www.Firma.de/start?x=1", "firma.de"), ("shop.firma.de", "shop.firma.de"), ("localhost", ""), ("192.168.1.1", ""),
                       ("ha.local", ""), ("firma", ""), ("javascript:alert(1)", ""), ("", "")):
        assert logos.clean_domain(text) == want, text
    for ip, ok in (("192.168.1.5", False), ("127.0.0.1", False), ("169.254.169.254", False), ("::1", False), ("93.184.216.34", True)):
        monkeypatch.setattr(logos.socket, "getaddrinfo", lambda *a, ip=ip, **k: [(0, 0, 0, "", (ip, 443))])
        assert logos._public("firma.de") is ok, ip


REAL = httpx.Client


def serve(monkeypatch, handler):
    monkeypatch.setattr(logos, "_public", lambda host: not host.startswith("intern"))
    monkeypatch.setattr(logos.httpx, "Client", lambda **k: REAL(transport=httpx.MockTransport(handler), **k))


def test_fetch_prefers_large_icon_and_checks_redirects(monkeypatch):
    seen = []

    def handler(r):
        seen.append(str(r.url))
        if r.url.path == "/":
            return httpx.Response(200, html='<link rel="icon" href="/f.svg"><link rel="icon" sizes="32x32" href="/klein.png"><link rel="apple-touch-icon" href="/gross.png">')
        return httpx.Response(200, content=png(180 if "gross" in r.url.path else 32))

    serve(monkeypatch, handler)
    raw, err = logos.fetch("firma.de")
    assert Image.open(io.BytesIO(raw)).size == (96, 96) and err == "" and seen == ["https://www.firma.de/", "https://www.firma.de/gross.png"]

    seen.clear()
    serve(monkeypatch, lambda r: seen.append(str(r.url)) or httpx.Response(302, headers={"location": "https://intern.firma.de/x"}))
    assert logos.fetch("firma.de") == (None, "Adresse nicht erlaubt") and not any("intern" in u for u in seen)
    serve(monkeypatch, lambda r: httpx.Response(200, content=b"<html>kein Bild</html>"))
    assert logos.fetch("firma.de")[0] is None


def test_tick_loads_new_merchants_and_shows_them(client, monkeypatch):
    calls = []
    monkeypatch.setattr(logos, "fetch", lambda d: calls.append(d) or ((logos.to_png(png()), "") if d == "shell.de" else (None, "HTTP 403")))
    add("SHELL 4711", "MUELLER SAGT DANKE", "Unbekannt GmbH")
    with SessionLocal() as s:
        assert logos.tick(s) == 1 and sorted(calls) == ["mueller.de", "shell.de"]
        assert logos.tick(s) == 0 and len(calls) == 2  # Fehlschläge erst nach 30 Tagen wieder
        logos.tick(s, now=datetime.now() + timedelta(days=31))
        assert calls[2:] == ["mueller.de"]
    link = logos.url("SHELL 0815")
    r = client.get(link)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and link in client.get("/admin/finanzen/umsaetze").text
    assert client.get("/admin/finanzen/symbol/99999").status_code == 404
    page = client.get("/admin/finanzen/symbole").text
    assert "Mit Symbol (1)" in page and "HTTP 403" in page


def test_ai_gets_recipient_names_only(client, monkeypatch):
    add("Muster Holzbau GmbH", "Erika Fremd", "Praxis Dr. Test GmbH")
    add("PayPal Europe", purpose="1048/. Geheimladen GmbH, Ihr Einkauf bei Geheimladen GmbH")
    with SessionLocal() as s:
        s.add(Party(name="Familie Musterfrau", building_id=1))
        s.commit()
    add("Familie Musterfrau", "Musterfrau Bau GmbH", purpose="geheimer Zweck")  # Bewohner nicht, gleichnamige Firma schon
    monkeypatch.setattr(logos, "fetch", lambda d: (logos.to_png(png()), ""))
    access()
    sent = []

    def post(url, json=None, **k):
        sent.append(dict(json))
        if "tools" in json:
            return httpx.Response(400, json={"error": {"message": "web_search not supported"}})
        text = '{"firmen":[{"id":"F1","domain":"https://www.muster-holzbau.de/","sicher":0.95}]}'
        return httpx.Response(200, json={"output": [{"type": "web_search_call"}, {"content": [{"type": "output_text", "text": text}]}]})

    monkeypatch.setattr(ai.httpx, "post", post)
    with SessionLocal() as s:
        logos.tick(s)
        assert not sent  # erst nach Freigabe
        save_settings(s, {"fin_logo_ai": "1"})
        s.commit()
        logos.tick(s)
        assert json.loads(sent[0]["input"][1]["content"]) == {"firmen": [
            {"id": "F1", "name": "Muster Holzbau GmbH"}, {"id": "F2", "name": "Erika Fremd"}, {"id": "F3", "name": "Musterfrau Bau GmbH"}]}
        assert sent[0]["tools"] == [{"type": "web_search"}] and "tools" not in sent[1]  # Modell ohne Websuche
        assert len(sent) == 2 and [x.domain for x in s.query(Logo).order_by(Logo.id)] == ["muster-holzbau.de", "", ""] and "1 gefunden" in get_settings(s)["fin_logo_msg"]
        logos.tick(s, manual=True)
        assert len(sent) == 2  # bekannte Firmen werden nicht erneut gefragt
    assert logos.url("Muster Holzbau GmbH")


def test_ai_answer_is_checked(client, monkeypatch):
    access()
    rows = [{"id": "F1", "domain": "de.wikipedia.org", "sicher": 1}, {"id": "F2", "domain": "x.de", "sicher": 0.3}, {"id": "F3", "domain": "192.168.0.1", "sicher": 1},
            {"id": "F9", "domain": "y.de", "sicher": 1}]
    monkeypatch.setattr(ai.httpx, "post", lambda *a, **k: httpx.Response(200, json={"output": [{"content": [{"type": "output_text", "text": json.dumps({"firmen": rows})}]}]}))
    with SessionLocal() as s:
        assert logos.ai_domains(s, ["A GmbH", "B GmbH", "C GmbH"]) == {"A GmbH": "", "B GmbH": "", "C GmbH": ""}


def test_own_image_and_removal(client, monkeypatch):
    add("Hofladen Beispiel")
    k = logos.key("Hofladen Beispiel")
    assert "nicht lesbar" in client.post("/admin/finanzen/symbole", data={"key": k}, files={"file": ("x.png", b"<svg onload=1>")}).text
    assert "Eigenes Symbol gespeichert" in client.post("/admin/finanzen/symbole", data={"key": k, "name": "Hofladen"}, files={"file": ("x.jpg", png())}).text
    assert logos.url("Hofladen Beispiel")
    assert "keine gültige" in client.post("/admin/finanzen/symbole", data={"key": k, "domain": "http://192.168.1.1"}).text
    monkeypatch.setattr(logos, "fetch", lambda d: (None, "HTTP 403"))
    assert "Bild hochladen" in client.post("/admin/finanzen/symbole", data={"key": k, "domain": "hofladen.de"}).text
    assert "entfernt" in client.post("/admin/finanzen/symbole", data={"key": k, "domain": ""}).text
    assert logos.url("Hofladen Beispiel") == ""


def test_names_kept_from_the_ai_say_why(client):
    from app import learn

    assert logos.known("LBS SUED") == "lbs.de" and logos.known("SIGNAL IDUNA Gruppe") == "signal-iduna.de" and logos.known("98068 XXXL") == "xxxlutz.de"
    assert not logos.known("Max Muster") and learn.is_merchant("Beispiel Gruppe", set()) and not learn.is_merchant("Max Muster", set())
    with SessionLocal() as s:
        s.add(AccountTxn(account_iban="DE1", booking_date=date.today(), amount=-5, name="Praxis Unbekannt", purpose="x", digest="lg-why"))
        s.commit()
    try:
        page = client.get("/admin/finanzen/symbole").text
        assert 'data-row="PRAXIS UNBEKANNT"' in page and "Praxis oder Kanzlei" in page and "data-inplace" in page
    finally:
        with SessionLocal() as s:
            s.query(AccountTxn).filter(AccountTxn.digest == "lg-why").delete()
            s.commit()
