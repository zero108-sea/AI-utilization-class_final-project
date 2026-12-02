"""T-L1~T-L17: llm.generate_json 재시도·대체 규칙 (실제 네트워크·대기 없음)."""

from __future__ import annotations

import dataclasses
import json

import httpx
import pytest

from app import llm
from app.schemas import Material, parse_material
from tests.conftest import (
    TEST_GEMINI_KEY,
    TEST_GEMINI_MODEL,
    TEST_GROQ_KEY,
    TEST_GROQ_MODEL,
    FakeLLMServer,
    error_resp,
    gemini_ok,
    groq_ok,
)


def run(server: FakeLLMServer, settings, sleep, prefer="gemini"):
    with server.client() as http:
        return llm.generate_json("프롬프트 JSON", parse_material, settings=settings,
                                 http=http, sleep=sleep, prefer=prefer)


# T-L1
def test_gemini_ok_first_try(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[gemini_ok(material_text)])
    material, meta = run(srv, settings, fake_sleep)
    assert isinstance(material, Material)
    assert meta.provider == "gemini"
    assert meta.model == TEST_GEMINI_MODEL
    assert meta.retries == 0
    assert meta.fallback is False
    assert meta.fallback_reason is None
    assert fake_sleep.calls == []
    assert srv.count("gemini") == 1
    assert srv.count("groq") == 0


# T-L2
def test_gemini_503_twice_then_ok(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE"), error_resp(503, "UNAVAILABLE"),
                                gemini_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert meta.provider == "gemini"
    assert meta.retries == 2
    assert fake_sleep.calls == [2, 4]
    assert meta.fallback is False
    assert srv.count("gemini") == 3
    assert srv.count("groq") == 0
    assert [a.wait_before_sec for a in meta.attempts] == [0, 2, 4]


# T-L3: 완료 기준 "503 → 2·4·8초 3회 재시도 → Groq 대체, 대체 모델명 표시"
def test_gemini_503_four_times_falls_back_to_groq(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE")], groq=[groq_ok(material_text)])
    material, meta = run(srv, settings, fake_sleep)
    assert isinstance(material, Material)
    assert fake_sleep.calls == [2, 4, 8]
    assert srv.count("gemini") == 4
    assert srv.count("groq") == 1
    assert meta.provider == "groq"
    assert meta.model == TEST_GROQ_MODEL
    assert meta.retries == 3
    assert meta.fallback is True
    assert meta.fallback_reason == "gemini_unavailable_after_retries"
    assert [(a.provider, a.outcome) for a in meta.attempts] == [
        ("gemini", "retryable_error")] * 4 + [("groq", "ok")]


@pytest.mark.parametrize("status", [500, 502, 504])
def test_other_5xx_are_retried(settings, fake_sleep, material_text, status):
    srv = FakeLLMServer(gemini=[error_resp(status)], groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert fake_sleep.calls == [2, 4, 8]
    assert meta.fallback_reason == "gemini_unavailable_after_retries"


# T-L4: 완료 기준 "Gemini 키를 틀리게 넣어도 Groq로 응답"
def test_gemini_invalid_key_400_goes_to_groq_immediately(settings, fake_sleep, material_text):
    srv = FakeLLMServer(
        gemini=[httpx.Response(400, json={"error": {
            "code": 400, "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}]}})],
        groq=[groq_ok(material_text)])
    material, meta = run(srv, settings, fake_sleep)
    assert isinstance(material, Material)
    assert fake_sleep.calls == []
    assert srv.count("gemini") == 1
    assert srv.count("groq") == 1
    assert meta.provider == "groq"
    assert meta.model == TEST_GROQ_MODEL
    assert meta.fallback is True
    assert meta.retries == 0
    assert meta.fallback_reason == "gemini_auth_error"
    assert meta.attempts[0].outcome == "fatal_error"
    assert meta.attempts[0].status_code == 400


def test_gemini_400_without_key_error_is_bad_request(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(400, "INVALID_ARGUMENT", "bad field")],
                        groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert fake_sleep.calls == []
    assert meta.fallback_reason == "gemini_bad_request"


# T-L5
@pytest.mark.parametrize("status", [401, 403])
def test_gemini_401_403_goes_to_groq_immediately(settings, fake_sleep, material_text, status):
    srv = FakeLLMServer(gemini=[error_resp(status, "PERMISSION_DENIED")], groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert fake_sleep.calls == []
    assert srv.count("gemini") == 1
    assert srv.count("groq") == 1
    assert meta.provider == "groq"
    assert meta.fallback_reason == "gemini_auth_error"


# T-L6
def test_gemini_429_no_retry(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(429, "RESOURCE_EXHAUSTED")], groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert fake_sleep.calls == []
    assert srv.count("gemini") == 1
    assert meta.provider == "groq"
    assert meta.fallback_reason == "gemini_rate_limited"


# T-L7
def test_gemini_404_model_not_found(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(404, "NOT_FOUND")], groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert fake_sleep.calls == []
    assert srv.count("gemini") == 1
    assert meta.fallback_reason == "gemini_model_not_found"


# T-L8
def test_gemini_timeout_no_retry(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[httpx.ReadTimeout], groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert fake_sleep.calls == []
    assert srv.count("gemini") == 1
    assert meta.provider == "groq"
    assert meta.fallback_reason == "gemini_timeout"
    assert meta.attempts[0].outcome == "timeout"
    assert meta.attempts[0].status_code is None


# T-L9
def test_gemini_connect_error_is_retried(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[httpx.ConnectError], groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert fake_sleep.calls == [2, 4, 8]
    assert srv.count("gemini") == 4
    assert meta.retries == 3
    assert meta.provider == "groq"
    assert meta.fallback_reason == "gemini_unavailable_after_retries"
    assert all(a.status_code is None for a in meta.attempts if a.provider == "gemini")


# T-L10
def test_gemini_no_key_skips_to_groq(settings, fake_sleep, material_text):
    s = dataclasses.replace(settings, gemini_api_key="")
    srv = FakeLLMServer(groq=[groq_ok(material_text)])
    _, meta = run(srv, s, fake_sleep)
    assert srv.count("gemini") == 0
    assert meta.attempts[0].provider == "gemini"
    assert meta.attempts[0].outcome == "skipped"
    assert meta.provider == "groq"
    assert meta.fallback is True
    assert meta.fallback_reason == "gemini_no_key"
    assert fake_sleep.calls == []


# T-L11: LLM 응답 JSON이 스키마에 안 맞을 때
@pytest.mark.parametrize("bad", ['{"title": "잘림", "sections": [', '{"title": "필드 부족"}', "그냥 문장"])
def test_gemini_invalid_json_goes_to_groq_without_retry(settings, fake_sleep, material_text, bad):
    srv = FakeLLMServer(gemini=[gemini_ok(bad)], groq=[groq_ok(material_text)])
    material, meta = run(srv, settings, fake_sleep)
    assert isinstance(material, Material)
    assert srv.count("gemini") == 1
    assert srv.count("groq") == 1
    assert fake_sleep.calls == []
    assert meta.fallback_reason == "gemini_invalid_output"
    assert meta.attempts[0].outcome == "invalid_output"


def test_gemini_blocked_empty_candidates_goes_to_groq(settings, fake_sleep, material_text):
    srv = FakeLLMServer(
        gemini=[httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})],
        groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    assert srv.count("gemini") == 1
    assert meta.fallback_reason == "gemini_invalid_output"
    assert meta.provider == "groq"


# T-L12
def test_all_fail_raises_unavailable(settings, fake_sleep):
    srv = FakeLLMServer(gemini=[error_resp(503)], groq=[error_resp(500)])
    with pytest.raises(llm.LLMUnavailableError) as ei:
        run(srv, settings, fake_sleep)
    meta = ei.value.meta
    assert meta.provider is None
    assert meta.model is None
    assert meta.fallback is True
    assert meta.retries == 3
    assert srv.count("groq") == 1  # Groq 재시도 없음


def test_gemini_invalid_then_groq_http_error_is_unavailable(settings, fake_sleep):
    """설계 6.1: Gemini invalid_output + Groq HTTP 오류 → 503(Unavailable)."""
    srv = FakeLLMServer(gemini=[gemini_ok("not json")], groq=[error_resp(500)])
    with pytest.raises(llm.LLMUnavailableError):
        run(srv, settings, fake_sleep)


def test_both_keys_missing_is_unavailable(fake_sleep):
    from app.config import Settings
    srv = FakeLLMServer()
    with pytest.raises(llm.LLMUnavailableError) as ei:
        run(srv, Settings(), fake_sleep)
    assert [a.outcome for a in ei.value.meta.attempts] == ["skipped", "skipped"]
    assert srv.count("gemini") == 0 and srv.count("groq") == 0


# T-L13
def test_groq_invalid_json_raises_invalid_output(settings, fake_sleep):
    srv = FakeLLMServer(gemini=[error_resp(503)], groq=[groq_ok('{"title": "깨진 JSON"')])
    with pytest.raises(llm.LLMInvalidOutputError) as ei:
        run(srv, settings, fake_sleep)
    assert ei.value.raw_output
    assert "깨진 JSON" in ei.value.raw_output
    assert ei.value.meta.provider is None


def test_raw_output_truncated_to_2000(settings, fake_sleep):
    long_bad = "x" * 5000
    srv = FakeLLMServer(gemini=[error_resp(404)], groq=[groq_ok(long_bad)])
    with pytest.raises(llm.LLMInvalidOutputError) as ei:
        run(srv, settings, fake_sleep)
    assert len(ei.value.raw_output) == 2000


# T-L14
def test_gemini_request_shape(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[gemini_ok(material_text)])
    run(srv, settings, fake_sleep)
    req = srv.requests["gemini"][0]
    assert req.method == "POST"
    assert "key=" not in str(req.url)
    assert TEST_GEMINI_KEY not in str(req.url)
    assert req.headers.get("x-goog-api-key") == TEST_GEMINI_KEY
    assert f"/models/{TEST_GEMINI_MODEL}:generateContent" in req.url.path
    body = json.loads(req.content)
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["contents"] == [{"role": "user", "parts": [{"text": "프롬프트 JSON"}]}]
    assert "systemInstruction" not in body and "system_instruction" not in body


# T-L15
def test_groq_request_shape(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(401)], groq=[groq_ok(material_text)])
    run(srv, settings, fake_sleep)
    req = srv.requests["groq"][0]
    assert req.url.host == "api.groq.com"
    assert req.headers.get("authorization") == f"Bearer {TEST_GROQ_KEY}"
    body = json.loads(req.content)
    assert body["response_format"]["type"] == "json_object"
    assert body["model"] == TEST_GROQ_MODEL
    assert body["messages"] == [{"role": "user", "content": "프롬프트 JSON"}]


# T-L16: 어떤 실패에도 meta에 키 문자열 없음
def _echo_key_error(status):
    # 서버가 오류 메시지에 키를 되돌려 주는 최악의 경우
    return httpx.Response(status, json={"error": {"status": "X", "message":
                                                  f"bad key {TEST_GEMINI_KEY} / {TEST_GROQ_KEY}"}})


@pytest.mark.parametrize("gemini_plan,groq_plan,exc", [
    ([_echo_key_error(503)], [_echo_key_error(500)], llm.LLMUnavailableError),
    ([_echo_key_error(400)], [_echo_key_error(401)], llm.LLMUnavailableError),
    ([httpx.ReadTimeout], [httpx.ConnectError], llm.LLMUnavailableError),
    ([gemini_ok("bad")], [groq_ok("bad")], llm.LLMInvalidOutputError),
])
def test_meta_never_contains_keys(settings, fake_sleep, gemini_plan, groq_plan, exc):
    srv = FakeLLMServer(gemini=gemini_plan, groq=groq_plan)
    with pytest.raises(exc) as ei:
        run(srv, settings, fake_sleep)
    dumped = ei.value.meta.model_dump_json()
    assert TEST_GEMINI_KEY not in dumped
    assert TEST_GROQ_KEY not in dumped
    assert TEST_GEMINI_KEY not in repr(settings)


def test_meta_success_has_no_keys(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[_echo_key_error(403)], groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep)
    dumped = meta.model_dump_json()
    assert TEST_GEMINI_KEY not in dumped and TEST_GROQ_KEY not in dumped


# T-L17: /ask 경로 준비 — Groq 우선
def test_prefer_groq_success_skips_gemini(settings, fake_sleep, material_text):
    srv = FakeLLMServer(groq=[groq_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep, prefer="groq")
    assert srv.count("gemini") == 0
    assert srv.count("groq") == 1
    assert meta.provider == "groq"
    assert meta.fallback is False


def test_prefer_groq_fail_then_gemini_once_no_retry(settings, fake_sleep, material_text):
    srv = FakeLLMServer(groq=[error_resp(503)], gemini=[gemini_ok(material_text)])
    _, meta = run(srv, settings, fake_sleep, prefer="groq")
    assert srv.count("groq") == 1
    assert srv.count("gemini") == 1
    assert fake_sleep.calls == []
    assert meta.provider == "gemini"
    assert meta.fallback is True


# 추가 요청: 단답 answer "42"가 Gemini 경로를 거쳐도 문자열 유지
def test_short_answer_numeric_string_stays_string(settings, fake_sleep, material_dict):
    material_dict["quiz"][1]["answer"] = "42"
    srv = FakeLLMServer(gemini=[gemini_ok(json.dumps(material_dict, ensure_ascii=False))])
    material, _ = run(srv, settings, fake_sleep)
    assert material.quiz[1].answer == "42"
    assert isinstance(material.quiz[1].answer, str)


# ===========================================================================
# 2단계 추가: T-LL1~T-LL6 (진행 콜백, 실패 사유, failure_cause)
# ===========================================================================
from app.schemas import LLMAttempt, LLMMeta  # noqa: E402


def run_p(server, settings, sleep, prefer="gemini"):
    events = []
    with server.client() as http:
        try:
            result = llm.generate_json("프롬프트 JSON", parse_material, settings=settings, http=http,
                                       sleep=sleep, prefer=prefer, on_progress=events.append)
            return result, events, None
        except (llm.LLMUnavailableError, llm.LLMInvalidOutputError) as e:
            return None, events, e


def _sig(e):
    return (e.stage, e.provider, e.attempt, e.retry_no, e.wait_sec)


# T-LL1
def test_progress_events_503_503_200(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(503), error_resp(503), gemini_ok(material_text)])
    res, events, err = run_p(srv, settings, fake_sleep)
    assert err is None
    assert [_sig(e) for e in events] == [
        ("calling", "gemini", 1, 0, 0),
        ("waiting_retry", "gemini", 1, 1, 2),
        ("calling", "gemini", 2, 0, 0),
        ("waiting_retry", "gemini", 2, 2, 4),
        ("calling", "gemini", 3, 0, 0),
    ]
    assert all(e.max_retries == 3 for e in events)
    assert all(e.model == TEST_GEMINI_MODEL for e in events)
    assert all(e.is_fallback is False for e in events)


# T-LL2
def test_progress_events_auth_error_fallback(settings, fake_sleep, material_text):
    srv = FakeLLMServer(
        gemini=[httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                                    "message": "API key not valid. API_KEY_INVALID"}})],
        groq=[groq_ok(material_text)])
    res, events, err = run_p(srv, settings, fake_sleep)
    assert err is None
    assert [(e.stage, e.provider) for e in events] == [
        ("calling", "gemini"), ("fallback", "groq"), ("calling", "groq")]
    assert events[1].reason == "gemini_auth_error"
    assert events[1].model == TEST_GROQ_MODEL
    assert events[2].is_fallback is True
    assert not any(e.stage == "waiting_retry" for e in events)
    assert fake_sleep.calls == []


# T-LL3
def test_secondary_failure_reason_groq_auth(settings, fake_sleep):
    srv = FakeLLMServer(gemini=[error_resp(503)] * 4, groq=[error_resp(401, "UNAUTHENTICATED")])
    _, _, err = run_p(srv, settings, fake_sleep)
    assert isinstance(err, llm.LLMUnavailableError)
    assert err.meta.fallback_reason == "gemini_unavailable_after_retries"
    assert err.meta.secondary_failure_reason == "groq_auth_error"


def test_secondary_failure_reason_groq_no_key(settings, fake_sleep):
    s = dataclasses.replace(settings, groq_api_key="")
    srv = FakeLLMServer(gemini=[error_resp(503)] * 4)
    _, _, err = run_p(srv, s, fake_sleep)
    assert isinstance(err, llm.LLMUnavailableError)
    assert err.meta.secondary_failure_reason == "groq_no_key"
    assert srv.count("groq") == 0


def test_secondary_failure_reason_none_when_groq_ok(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(503)] * 4, groq=[groq_ok(material_text)])
    (m, meta), _, err = run_p(srv, settings, fake_sleep)
    assert err is None
    assert meta.secondary_failure_reason is None
    assert meta.fallback_reason == "gemini_unavailable_after_retries"


# T-LL4
def test_prefer_groq_503_reason_not_after_retries(settings, fake_sleep, material_text):
    srv = FakeLLMServer(groq=[error_resp(503)], gemini=[gemini_ok(material_text)])
    (m, meta), events, err = run_p(srv, settings, fake_sleep, prefer="groq")
    assert meta.fallback_reason == "groq_unavailable"
    assert fake_sleep.calls == []
    assert srv.count("groq") == 1
    assert not any(e.stage == "waiting_retry" for e in events)


def test_prefer_groq_429_reason(settings, fake_sleep, material_text):
    srv = FakeLLMServer(groq=[error_resp(429)], gemini=[gemini_ok(material_text)])
    (m, meta), _, _ = run_p(srv, settings, fake_sleep, prefer="groq")
    assert meta.fallback_reason == "groq_rate_limited"


def test_prefer_groq_both_fail_secondary_gemini(settings, fake_sleep):
    srv = FakeLLMServer(groq=[error_resp(503)], gemini=[error_resp(503)])
    _, _, err = run_p(srv, settings, fake_sleep, prefer="groq")
    assert isinstance(err, llm.LLMUnavailableError)
    assert err.meta.fallback_reason == "groq_unavailable"
    assert err.meta.secondary_failure_reason.startswith("gemini_")
    assert srv.count("gemini") == 1 and fake_sleep.calls == []


# T-LL5: failure_cause 6.2절 표 6가지
def _meta(fr, sr, g_status=503, q_status=503):
    attempts = []
    if fr and fr.startswith("gemini") or sr and sr.startswith("gemini"):
        attempts.append(LLMAttempt(provider="gemini", model="g", status_code=g_status, outcome="retryable_error"))
    if fr and fr.startswith("groq") or sr and sr.startswith("groq"):
        attempts.append(LLMAttempt(provider="groq", model="q", status_code=q_status, outcome="retryable_error"))
    return LLMMeta(fallback=True, fallback_reason=fr, secondary_failure_reason=sr, attempts=attempts)


@pytest.mark.parametrize("meta,cause", [
    (_meta("gemini_no_key", "groq_no_key"), "config"),
    (_meta("gemini_unavailable_after_retries", "groq_auth_error"), "config"),
    (_meta("gemini_model_not_found", "groq_rate_limited"), "config"),
    (_meta("gemini_rate_limited", "groq_rate_limited", 429, 429), "rate_limit"),
    (_meta("gemini_timeout", "groq_timeout", None, None), "timeout"),
    (_meta("gemini_unavailable_after_retries", "groq_unavailable", None, None), "network"),
    (_meta("gemini_unavailable_after_retries", "groq_unavailable", 503, 503), "busy"),
    (_meta("gemini_unavailable_after_retries", "groq_unavailable", None, 503), "busy"),
    (_meta("gemini_rate_limited", "groq_timeout", 429, None), "busy"),
    (_meta("gemini_bad_request", "groq_unavailable"), "unknown"),
    (_meta("gemini_error_418", "groq_error_418"), "unknown"),
    (LLMMeta(), "unknown"),
])
def test_failure_cause_table(meta, cause):
    assert llm.failure_cause(meta) == cause


def test_failure_cause_from_real_runs(settings, fake_sleep):
    cases = [
        (FakeLLMServer(gemini=[error_resp(429)], groq=[error_resp(429)]), "rate_limit"),
        (FakeLLMServer(gemini=[httpx.ReadTimeout], groq=[httpx.ReadTimeout]), "timeout"),
        (FakeLLMServer(gemini=[httpx.ConnectError], groq=[httpx.ConnectError]), "network"),
        (FakeLLMServer(gemini=[error_resp(503)] * 4, groq=[error_resp(503)]), "busy"),
        (FakeLLMServer(gemini=[error_resp(404)], groq=[error_resp(503)]), "config"),
    ]
    for srv, cause in cases:
        _, _, err = run_p(srv, settings, fake_sleep)
        assert isinstance(err, llm.LLMUnavailableError)
        assert llm.failure_cause(err.meta) == cause, cause


# T-LL6 (Groq json_validate_failed 본문 모양은 설계 가정 — 실제 Groq 응답으로 미확인)
def _groq_json_validate_failed(gen="{\"title\": \"반쪽"):
    return httpx.Response(400, json={"error": {
        "message": "Failed to generate JSON. Please adjust your prompt.",
        "type": "invalid_request_error", "code": "json_validate_failed",
        "failed_generation": gen}})


def test_groq_json_validate_failed_is_invalid_output(settings, fake_sleep):
    srv = FakeLLMServer(gemini=[error_resp(503)] * 4, groq=[_groq_json_validate_failed()])
    _, _, err = run_p(srv, settings, fake_sleep)
    assert isinstance(err, llm.LLMInvalidOutputError)
    assert err.meta.secondary_failure_reason == "groq_invalid_output"
    assert err.raw_output == "{\"title\": \"반쪽"
    assert err.meta.attempts[-1].outcome == "invalid_output"
    assert err.meta.attempts[-1].status_code == 400


def test_groq_json_validate_failed_raw_truncated(settings, fake_sleep):
    srv = FakeLLMServer(gemini=[error_resp(503)] * 4, groq=[_groq_json_validate_failed("가" * 5000)])
    _, _, err = run_p(srv, settings, fake_sleep)
    assert isinstance(err, llm.LLMInvalidOutputError)
    assert len(err.raw_output) == 2000


def test_groq_plain_400_is_bad_request(settings, fake_sleep):
    srv = FakeLLMServer(gemini=[error_resp(503)] * 4,
                        groq=[httpx.Response(400, json={"error": {"code": "other", "message": "bad"}})])
    _, _, err = run_p(srv, settings, fake_sleep)
    assert isinstance(err, llm.LLMUnavailableError)
    assert err.meta.secondary_failure_reason == "groq_bad_request"


def test_prefer_groq_json_validate_failed_then_gemini(settings, fake_sleep, material_text):
    srv = FakeLLMServer(groq=[_groq_json_validate_failed()], gemini=[gemini_ok(material_text)])
    (m, meta), _, err = run_p(srv, settings, fake_sleep, prefer="groq")
    assert err is None
    assert meta.fallback_reason == "groq_invalid_output"
    assert meta.provider == "gemini"


# ===========================================================================
# 3단계: T-LL7·T-LL8
# ===========================================================================
from app import config  # noqa: E402


# T-LL7
def test_groq_reasoning_effort_only_when_set(settings, fake_sleep, material_text):
    assert settings.groq_reasoning_effort == ""
    server = FakeLLMServer(gemini=[error_resp(401, "UNAUTHENTICATED")], groq=[groq_ok(material_text)])
    run(server, settings, fake_sleep)
    assert "reasoning_effort" not in json.loads(server.requests["groq"][0].content)

    low = dataclasses.replace(settings, groq_reasoning_effort="low")
    server2 = FakeLLMServer(groq=[groq_ok(material_text)])
    run(server2, low, fake_sleep, prefer="groq")
    assert json.loads(server2.requests["groq"][0].content)["reasoning_effort"] == "low"


def test_material_route_groq_request_has_no_reasoning_effort(material_text):
    """생성(material) 경로의 실제 설정(get_settings)에도 reasoning_effort가 비어 있어야 함."""
    assert config.settings_for("material").groq_reasoning_effort == ""
    assert config.get_settings().groq_reasoning_effort == ""


# T-LL8
def test_settings_for_purposes(settings):
    assert config.settings_for("material", settings) == settings
    ask = config.settings_for("ask", settings)
    assert (ask.groq_timeout_sec, ask.gemini_timeout_sec, ask.groq_max_tokens, ask.gemini_max_output_tokens,
            ask.groq_reasoning_effort, ask.temperature) == (10, 20, 2048, 4096, "low", 0.5)
    rw = config.settings_for("rewrite", settings)
    assert (rw.gemini_timeout_sec, rw.groq_timeout_sec, rw.gemini_max_output_tokens, rw.groq_max_tokens,
            rw.groq_reasoning_effort, rw.temperature) == (30, 30, 8192, 4096, "", 0.3)
    for s in (settings, ask, rw):
        assert tuple(s.retry_delays) == (2, 4, 8)
        # 키·모델은 그대로
        assert (s.gemini_api_key, s.groq_api_key, s.gemini_model, s.groq_model) == \
            (TEST_GEMINI_KEY, TEST_GROQ_KEY, TEST_GEMINI_MODEL, TEST_GROQ_MODEL)
    # 원본 불변
    assert settings.groq_timeout_sec == 60 and settings.gemini_timeout_sec == 60


def test_ask_settings_timeouts_reach_http(settings, fake_sleep, material_text):
    ask = config.settings_for("ask", settings)
    server = FakeLLMServer(groq=[error_resp(503)], gemini=[gemini_ok(material_text)])
    run(server, ask, fake_sleep, prefer="groq")
    assert server.requests["groq"][0].extensions["timeout"]["read"] == 10
    assert server.requests["gemini"][0].extensions["timeout"]["read"] == 20
    assert fake_sleep.calls == []


def test_prefer_groq_progress_has_no_waiting_retry(settings, fake_sleep, material_text):
    events = []
    server = FakeLLMServer(groq=[error_resp(503)], gemini=[gemini_ok(material_text)])
    with server.client() as http:
        llm.generate_json("p", parse_material, settings=config.settings_for("ask", settings), http=http,
                          sleep=fake_sleep, prefer="groq", on_progress=events.append)
    assert [e.stage for e in events] == ["calling", "fallback", "calling"]
    assert all(e.max_retries == 3 for e in events)


# ---------------------------------------------------------------------------
# T-LL1 (4단계 D4-13): allow_fallback=False → 1차 제공자만, 대체·재시도 없음
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("plan", [[error_resp(503)], [error_resp(429)], [httpx.ReadTimeout]])
def test_ll1_groq_only_no_fallback(settings, fake_sleep, plan):
    srv = FakeLLMServer(groq=plan, gemini=[gemini_ok("{}")])
    with srv.client() as http:
        with pytest.raises(llm.LLMUnavailableError) as ei:
            llm.generate_json("검색어 JSON", lambda t: t, settings=settings, http=http,
                              sleep=fake_sleep, prefer="groq", allow_fallback=False)
    assert srv.count("groq") == 1
    assert srv.count("gemini") == 0
    assert fake_sleep.calls == []
    meta = ei.value.meta
    assert meta.fallback is False and meta.fallback_reason


def test_ll1_invalid_output_no_fallback(settings, fake_sleep):
    from app.schemas import parse_paper_query
    srv = FakeLLMServer(groq=[groq_ok('{"query": "트랜스포머"}')], gemini=[gemini_ok('{"query": "x y"}')])
    with srv.client() as http:
        with pytest.raises(llm.LLMInvalidOutputError):
            llm.generate_json("검색어 JSON", parse_paper_query, settings=settings, http=http,
                              sleep=fake_sleep, prefer="groq", allow_fallback=False)
    assert srv.count("gemini") == 0


def test_ll1_groq_ok_with_no_fallback(settings, fake_sleep):
    from app.schemas import parse_paper_query
    srv = FakeLLMServer(groq=[groq_ok('{"query": "transformer attention"}')])
    with srv.client() as http:
        out, meta = llm.generate_json("검색어 JSON", parse_paper_query, settings=settings, http=http,
                                      sleep=fake_sleep, prefer="groq", allow_fallback=False)
    assert out.query == "transformer attention" and meta.provider == "groq" and meta.fallback is False


def test_ll1_default_still_falls_back(settings, fake_sleep):
    srv = FakeLLMServer(groq=[error_resp(503)], gemini=[gemini_ok('{"a": 1}')])
    with srv.client() as http:
        _, meta = llm.generate_json("JSON", lambda t: t, settings=settings, http=http,
                                    sleep=fake_sleep, prefer="groq")
    assert meta.provider == "gemini" and meta.fallback is True
