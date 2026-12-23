"""Pruebas del tutor con respuestas HTTP simuladas (no usan red ni clave real)."""

import io
import json
import urllib.error

import pytest

from app.core.config import settings
from app.core.models import TutorChatRequest
from app.engine.rule_engine import rule_engine
from app.sample_labs.sample_data import get_sample_intervlan_lab
from app.tutor import ai_tutor_service as module


@pytest.fixture
def gemini(monkeypatch):
    """Devuelve (service, calls, outcomes); cada petición consume un resultado de `outcomes`."""
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "clave-de-prueba")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "modelo-configurado")
    calls, outcomes = [], []

    def fake_urlopen(req, timeout):
        calls.append((req.full_url, json.loads(req.data)))
        outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(outcome, tuple):
            raise urllib.error.HTTPError(req.full_url, outcome[0], "", {}, io.BytesIO(outcome[1].encode()))
        if isinstance(outcome, Exception):
            raise outcome
        return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": outcome}]}}]}).encode())

    monkeypatch.setattr(module.urllib.request, "urlopen", fake_urlopen)
    return module.AITutorService(), calls, outcomes


def ask(service, message="¿Y ahora qué?", history=()):
    lab = get_sample_intervlan_lab()
    request = TutorChatRequest(user_message=message, chat_history=list(history))
    return service.generate_response(request, lab, rule_engine.analyze(lab))


def test_uses_configured_model_and_history(gemini):
    service, calls, outcomes = gemini
    outcomes.append("Respuesta de Gemini")
    response = ask(service, history=[
        {"role": "user", "content": "No entiendo el troncal"},
        {"role": "tutor", "content": "¿Cuántas VLANs cruzan ese cable?"},
        {"role": "user", "content": "¿Y ahora qué?"}, # el frontend incluye el mensaje actual
    ])
    url, body = calls[0]
    assert response.tutor_reply == "Respuesta de Gemini" and response.notice is None
    assert "/modelo-configurado:" in url
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["contents"][-1]["parts"][0]["text"].count("¿Y ahora qué?") == 1


def test_falls_back_to_another_model(gemini):
    service, calls, outcomes = gemini
    outcomes.extend([(404, "not found"), "Hola"])
    response = ask(service)
    assert response.tutor_reply == "Hola" and response.notice is None and len(calls) == 2


@pytest.mark.parametrize("outcome,text,attempts", [
    ((400, "API key not valid"), "GEMINI_API_KEY", 1),
    ((404, "not found"), "GEMINI_MODEL", 3),
    ((429, "quota"), "límite de uso", 3),
    (TimeoutError(), "No se pudo obtener respuesta", 3),
])
def test_failure_explains_why_and_answers_offline(gemini, outcome, text, attempts):
    service, calls, outcomes = gemini
    outcomes.append(outcome)
    response = ask(service)
    assert text in response.notice and "modo offline" in response.notice
    assert "clave-de-prueba" not in response.notice
    assert "Pista conceptual" in response.tutor_reply
    assert len(calls) == attempts


def test_offline_without_key_has_no_notice(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    response = ask(module.AITutorService())
    assert response.notice is None and response.tutor_reply


# ---------- Los niveles 1 y 2 no revelan la causa ni la solución ----------

def trunk_finding():
    lab = get_sample_intervlan_lab()
    report = rule_engine.analyze(lab)
    return lab, report, next(f for f in report.findings if f.rule_id == "RULE_L2_TRUNK_REQUIRED_FOR_SUBIFS")


def ask_level(service, level):
    lab, report, finding = trunk_finding()
    request = TutorChatRequest(user_message="ayuda", hint_level=level, selected_finding_id=finding.id)
    return service.generate_response(request, lab, report), finding


def test_offline_hints_reveal_gradually(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    service = module.AITutorService()
    replies = {level: ask_level(service, level)[0].tutor_reply for level in (1, 2, 3)}
    finding = trunk_finding()[2]
    assert finding.hint_level1 in replies[1] and finding.interface_name not in replies[1]
    assert finding.hint_level2 in replies[2]
    for level in (1, 2):
        assert finding.title not in replies[level]
        assert finding.description not in replies[level]
        assert finding.technical_solution not in replies[level]
    assert finding.description in replies[3] and finding.technical_solution in replies[3]


@pytest.mark.parametrize("level", [1, 2, 3])
def test_gemini_only_receives_the_hints_of_its_level(gemini, level):
    service, calls, outcomes = gemini
    outcomes.append("ok")
    _, finding = ask_level(service, level)
    prompt = calls[0][1]["contents"][-1]["parts"][0]["text"]
    assert f"REGLAS DEL NIVEL {level}" in prompt
    assert (finding.hint_level2 in prompt) == (level == 2)
    assert (finding.description in prompt) == (level == 3)
    assert (finding.technical_solution in prompt) == (level == 3)
    assert ("access(vlan=" in prompt and "GW=" in prompt) == (level > 1) # la configuración delata la causa
    assert "S1" in prompt and "R1" in prompt
