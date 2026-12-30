"""KI-Zugänge: mehrere Anbieter, Zwecke, Ausfall, Protokoll ohne Inhalte."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import ai, check, secretbox
from app.db import AiAccess, AiUsage, SessionLocal, get_settings, save_settings
from app.main import app

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["x"], "properties": {"x": {"type": "string"}}}


@pytest.fixture
def client():
    def clean():
        with SessionLocal() as s:
            s.query(AiAccess).delete()
            s.query(AiUsage).delete()
            s.commit()

    with TestClient(app) as c:
        clean()
        yield c
        clean()


def openai_ok(x="o"):
    return httpx.Response(200, json={"output": [{"type": "web_search_call"}, {"content": [{"type": "output_text", "text": json.dumps({"x": x})}]}],
                                     "usage": {"input_tokens": 100, "output_tokens": 20}})


def gemini_ok(x="g"):
    return httpx.Response(200, json={"status": "completed", "steps": [{"type": "thought", "content": [{"type": "text", "text": "hm"}]},
                                                                      {"type": "model_output", "content": [{"type": "text", "text": json.dumps({"x": x})}]}],
                                     "usage": {"total_input_tokens": 50, "total_output_tokens": 5, "total_thought_tokens": 7, "total_tool_use_tokens": 0}})


def add(c, **data):
    return c.post("/admin/pruefung/ki", data=data).text


def test_uses_order_and_fallback(client, monkeypatch):
    assert "beginnt mit" in add(client, provider="openai", key="AIza-falsch-123456")
    assert "Google Gemini aus" in add(client, provider="gemini", key="sk-openai-1234567")
    assert "eintragen" in add(client, provider="openai")
    page = add(client, provider="openai", name="Haupt", key="sk-geheim-1234567", uses=["pruefung", "symbole"])
    assert "Haupt gespeichert" in page and "sk-geheim" not in page and "…4567" in page
    add(client, provider="gemini", name="Zweit", key="AIzaGeheim7654321", uses=["symbole"])
    calls = []

    def post(url, json=None, headers=None, timeout=None):
        calls.append((url, dict(json), headers))
        if "openai" in url:
            return httpx.Response(429, json={"error": {"code": "insufficient_quota"}})
        return gemini_ok()

    monkeypatch.setattr(ai.httpx, "post", post)
    with SessionLocal() as s:
        assert ai.ask(s, "symbole", "sys", {"geheim": "INHALT"}, "n", SCHEMA, web=True, limit=500) == ({"x": "g"}, "gemini-3.5-flash-lite")
        url, body, headers = calls[1]
        assert url.endswith("/v1beta/interactions") and headers["x-goog-api-key"] == "AIzaGeheim7654321" and "Authorization" not in headers
        assert body["store"] is False and "tools" not in body and body["response_format"]["schema"] == SCHEMA and body["generation_config"] == {"max_output_tokens": 500}
        assert calls[0][1]["tools"] == [{"type": "web_search"}] and calls[0][1]["max_output_tokens"] == 500
        with pytest.raises(ai.AiError, match="Kontingent aufgebraucht"):  # Gemini ist für die Prüfung nicht freigegeben
            ai.ask(s, "pruefung", "sys", {}, "n", SCHEMA)
        assert len(calls) == 3
        with pytest.raises(ai.AiError, match="Kein KI-Zugang für „Kategorien"):
            ai.ask(s, "kategorien", "sys", {}, "n", SCHEMA)
        rows = s.query(AiUsage).order_by(AiUsage.id).all()
        assert [(r.access, r.purpose, r.ok, r.tokens_in, r.tokens_out) for r in rows] == [
            ("Haupt", "symbole", False, 0, 0), ("Zweit", "symbole", True, 50, 12), ("Haupt", "pruefung", False, 0, 0)]
        assert "INHALT" not in str([vars(r) for r in rows])
        rep = check.report(s, [])
        assert rep["ki"]["verbrauch_30_tage"]["symbole"] == {"anfragen": 2, "fehler": 1, "tokens": 62} and "Geheim" not in json.dumps(rep) and "Zweit" not in json.dumps(rep)
    page = client.get("/admin/pruefung/ki").text
    assert "62 Tokens, 3 Anfragen" in page and "Kontingent aufgebraucht" in page


def test_openai_usage_and_bad_answers(client, monkeypatch):
    add(client, provider="openai", key="sk-geheim-1234567", uses=["symbole"])
    answers = [openai_ok(), httpx.Response(200, json={"output": [{"content": [{"type": "output_text", "text": '{"x": "ab'}]}], "usage": {"input_tokens": 9, "output_tokens": 9}}),
               httpx.Response(200, json={"output": [{"content": [{"type": "refusal", "refusal": "nein"}]}]}), httpx.Response(502, text="<html>")]
    monkeypatch.setattr(ai.httpx, "post", lambda *a, **k: answers.pop(0))
    with SessionLocal() as s:
        assert ai.ask(s, "symbole", "", {}, "n", SCHEMA)[0] == {"x": "o"}
        for why in ("unvollständig", "abgelehnt: nein", "HTTP 502"):
            with pytest.raises(ai.AiError, match=why):
                ai.ask(s, "symbole", "", {}, "n", SCHEMA)
        rows = s.query(AiUsage).order_by(AiUsage.id).all()
        assert (rows[0].tokens_in, rows[0].tokens_out, rows[0].searches) == (100, 20, 1) and rows[1].tokens_in == 9 and not rows[1].ok


def test_edit_keeps_key_and_can_switch_off(client):
    add(client, provider="openai", key="sk-geheim-1234567", uses=["symbole"])
    with SessionLocal() as s:
        aid = s.query(AiAccess).one().id
    add(client, id=aid, name="Neu", model="gpt-x", uses=["pruefung"], active="on", provider="gemini", sort="3")
    with SessionLocal() as s:
        a = s.get(AiAccess, aid)
        assert (a.name, a.model, a.uses, a.provider, a.sort) == ("Neu", "gpt-x", ["pruefung"], "openai", 3) and secretbox.maybe_decrypt(a.key) == "sk-geheim-1234567"
        assert ai.available(s, "pruefung") and not ai.available(s, "symbole")
    add(client, id=aid, name="Neu", uses=["pruefung"])
    with SessionLocal() as s:
        assert not ai.available(s, "pruefung")
    assert "gelöscht" in add(client, id=aid, delete="1")
    with SessionLocal() as s:
        assert s.query(AiAccess).count() == 0


def test_gemini_test_lists_models(client, monkeypatch):
    names = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-embedding-1", "imagen-4"]
    monkeypatch.setattr(ai.httpx, "get", lambda url, **k: httpx.Response(200, json={"models": [{"name": "models/" + n} for n in names]}))

    def post(url, json=None, **k):
        if json["model"] != "gemini-3.8-flash":
            return httpx.Response(404, json={"error": {"code": 404, "message": "not found", "status": "NOT_FOUND"}})
        r = gemini_ok()
        return httpx.Response(200, json={**r.json(), "steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"ok": true}'}]}]})

    monkeypatch.setattr(ai.httpx, "post", post)
    page = add(client, provider="gemini", key="AIzaGeheim7654321", uses=["symbole"], test="1")
    assert "„gemini-3.8-flash“ eingestellt" in page
    with SessionLocal() as s:
        a = s.query(AiAccess).one()
        assert a.model == "gemini-3.8-flash" and "embedding" not in a.models


def test_old_key_is_migrated_once(client):
    with SessionLocal() as s:
        save_settings(s, {"openai_key": secretbox.encrypt("sk-alt-123456789"), "openai_model": "gpt-alt"})
        s.commit()
        ai.migrate(s)
        ai.migrate(s)
        a = s.query(AiAccess).one()
        assert a.model == "gpt-alt" and set(a.uses) == set(ai.USES) and ai.available(s, "pruefung") and not get_settings(s).get("openai_key")
