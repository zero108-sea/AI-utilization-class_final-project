"""Gemini thinkingConfig(GEMINI_THINKING_LEVEL) 전달 규칙 + 타임아웃 60초 유지 (실제 호출 없음)."""

from __future__ import annotations

import dataclasses
import json

import pytest

from app import config, llm
from app.schemas import parse_material
from tests.conftest import FakeLLMServer, error_resp, gemini_ok, groq_ok


def run(server: FakeLLMServer, settings, sleep, prefer="gemini"):
    with server.client() as http:
        return llm.generate_json("프롬프트 JSON", parse_material, settings=settings,
                                 http=http, sleep=sleep, prefer=prefer)


def gemini_gen_config(server: FakeLLMServer, i: int = 0) -> dict:
    return json.loads(server.requests["gemini"][i].content)["generationConfig"]


# ---------------------------------------------------------------------------
# _call_gemini 요청 본문
# ---------------------------------------------------------------------------
def test_thinking_level_low_sent(settings, fake_sleep, material_text):
    s = dataclasses.replace(settings, gemini_thinking_level="low")
    srv = FakeLLMServer(gemini=[gemini_ok(material_text)])
    run(srv, s, fake_sleep)
    assert gemini_gen_config(srv)["thinkingConfig"] == {"thinkingLevel": "low"}


def test_default_settings_thinking_level_is_low(settings, fake_sleep, material_text):
    assert settings.gemini_thinking_level == "low"
    srv = FakeLLMServer(gemini=[gemini_ok(material_text)])
    run(srv, settings, fake_sleep)
    assert gemini_gen_config(srv)["thinkingConfig"] == {"thinkingLevel": "low"}


def test_thinking_level_empty_omits_thinking_config(settings, fake_sleep, material_text):
    s = dataclasses.replace(settings, gemini_thinking_level="")
    srv = FakeLLMServer(gemini=[gemini_ok(material_text)])
    run(srv, s, fake_sleep)
    assert "thinkingConfig" not in gemini_gen_config(srv)


@pytest.mark.parametrize("level", ["high", "medium", "weird-value"])
def test_thinking_level_passed_through_without_validation(settings, fake_sleep, material_text, level):
    s = dataclasses.replace(settings, gemini_thinking_level=level)
    srv = FakeLLMServer(gemini=[gemini_ok(material_text)])
    run(srv, s, fake_sleep)
    assert gemini_gen_config(srv)["thinkingConfig"] == {"thinkingLevel": level}


@pytest.mark.parametrize("level", ["low", ""])
def test_existing_generation_config_keys_kept(settings, fake_sleep, material_text, level):
    s = dataclasses.replace(settings, gemini_thinking_level=level)
    srv = FakeLLMServer(gemini=[gemini_ok(material_text)])
    run(srv, s, fake_sleep)
    gc = gemini_gen_config(srv)
    assert gc["responseMimeType"] == "application/json"
    assert gc["temperature"] == s.temperature
    assert gc["maxOutputTokens"] == s.gemini_max_output_tokens
    expected = {"responseMimeType", "temperature", "maxOutputTokens"} | ({"thinkingConfig"} if level else set())
    assert set(gc) == expected


def test_thinking_config_sent_on_every_retry(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE"), gemini_ok(material_text)])
    run(srv, settings, fake_sleep)
    assert srv.count("gemini") == 2
    for i in range(2):
        assert gemini_gen_config(srv, i)["thinkingConfig"] == {"thinkingLevel": "low"}


# ---------------------------------------------------------------------------
# Groq 요청에는 섞이지 않음
# ---------------------------------------------------------------------------
def _assert_no_thinking(obj):
    text = json.dumps(obj).lower()
    assert "thinking" not in text
    assert "generationconfig" not in text


def test_groq_fallback_request_has_no_thinking_config(settings, fake_sleep, material_text):
    s = dataclasses.replace(settings, gemini_thinking_level="high")
    srv = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE")], groq=[groq_ok(material_text)])
    run(srv, s, fake_sleep)
    assert srv.count("groq") == 1
    body = json.loads(srv.requests["groq"][0].content)
    _assert_no_thinking(body)
    assert set(body) == {"model", "messages", "response_format", "temperature", "max_tokens"}


def test_groq_preferred_request_has_no_thinking_config(settings, fake_sleep, material_text):
    srv = FakeLLMServer(groq=[groq_ok(material_text)])
    run(srv, settings, fake_sleep, prefer="groq")
    _assert_no_thinking(json.loads(srv.requests["groq"][0].content))


# ---------------------------------------------------------------------------
# 타임아웃 60초 유지
# ---------------------------------------------------------------------------
def test_timeout_constants_are_60():
    assert config.GEMINI_TIMEOUT_SEC == 60
    assert config.GROQ_TIMEOUT_SEC == 60
    s = config.Settings()
    assert s.gemini_timeout_sec == 60
    assert s.groq_timeout_sec == 60


def test_requests_use_60s_timeout(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE")], groq=[groq_ok(material_text)])
    run(srv, settings, fake_sleep)
    for p in ("gemini", "groq"):
        for req in srv.requests[p]:
            t = req.extensions["timeout"]
            assert t["read"] == 60
            assert t["connect"] == 60


# ---------------------------------------------------------------------------
# get_settings(): GEMINI_THINKING_LEVEL 읽기
# ---------------------------------------------------------------------------
def test_get_settings_missing_env_defaults_low(monkeypatch):
    # .env 파일 내용이 섞이지 않게 dotenv 로드를 막는다.
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: False)
    monkeypatch.delenv("GEMINI_THINKING_LEVEL", raising=False)
    assert config.get_settings().gemini_thinking_level == "low"


def test_get_settings_empty_env_is_empty(monkeypatch):
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "")
    assert config.get_settings().gemini_thinking_level == ""


def test_get_settings_whitespace_only_is_empty(monkeypatch):
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "   ")
    assert config.get_settings().gemini_thinking_level == ""


@pytest.mark.parametrize("raw,expected", [("  high  ", "high"), ("\tmedium\n", "medium"), ("low", "low")])
def test_get_settings_strips_whitespace(monkeypatch, raw, expected):
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", raw)
    assert config.get_settings().gemini_thinking_level == expected
