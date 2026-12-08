"""T-A1~T-A8: FastAPI 라우트 (TestClient + 가짜 생성기, 실제 LLM 호출 없음).

2단계: preview/materials는 프로필이 있어야 하므로 profile_saved 픽스처 사용(설계 9.1).
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app import llm, main
from app.schemas import LLMAttempt, LLMMeta, parse_material
from tests.conftest import FakeLLMServer, error_resp, groq_ok


# 6단계 D6-2: 미리보기·생성 요청에 level 필수. 프로필(SAMPLE_PROFILE) 수준·목적과 같은 값을 넣어 기존 의도 유지
class FakeGen:
    def __init__(self, material_text, meta=None, exc=None):
        self.material_text = material_text
        self.meta = meta or LLMMeta(provider="gemini", model="gemini-test-model")
        self.exc = exc
        self.prompts: list[str] = []

    def __call__(self, prompt, validate, **kwargs):
        self.prompts.append(prompt)
        if self.exc:
            raise self.exc
        return validate(self.material_text), self.meta


@pytest.fixture
def client():
    c = TestClient(main.app)
    yield c
    main.app.dependency_overrides.clear()


def use(gen):
    main.app.dependency_overrides[main.get_generator] = lambda: gen
    return gen


def _no_real_generator():
    raise AssertionError("실제 생성기가 호출됨")


# T-A1
def test_index_html(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert 'id="topic"' in r.text
    assert 'id="btn-create"' in r.text


# T-A2
def test_preview(client, profile_saved):
    r = client.post("/api/prompt/preview", json={"topic": "트랜스포머", "level": "intermediate"})
    assert r.status_code == 200
    data = r.json()
    assert "트랜스포머" in data["prompt"]
    assert len(data["blocks"]) == 4
    assert [b["key"] for b in data["blocks"]] == ["principles", "learner", "request", "output"]


# T-A3: 생성 프롬프트 == 미리보기
@pytest.mark.parametrize("body", [
    {"topic": "트랜스포머", "level": "intermediate"},
    {"topic": "  B-트리 ", "level": "intermediate", "scope": "삽입·삭제", "length": "short", "include_papers": True},
])
def test_preview_equals_generation_prompt(client, profile_saved, material_text, body):
    gen = use(FakeGen(material_text))
    p = client.post("/api/prompt/preview", json=body).json()["prompt"]
    r = client.post("/api/materials", json=body)
    assert r.status_code == 200
    assert gen.prompts == [p]


def test_preview_equals_prompt_sent_over_http(client, profile_saved, material_text, settings, fake_sleep):
    """실제 llm.generate_json을 MockTransport로 돌려, 네트워크로 나간 본문 == preview."""
    import json as _json
    srv = FakeLLMServer(gemini=[error_resp(503)], groq=[groq_ok(material_text)])
    http = srv.client()

    def gen(prompt, validate, **kw):
        return llm.generate_json(prompt, validate, settings=settings, http=http, sleep=fake_sleep)

    use(gen)
    body = {"topic": "트랜스포머", "scope": "셀프 어텐션", "level": "intermediate"}
    p = client.post("/api/prompt/preview", json=body).json()["prompt"]
    r = client.post("/api/materials", json=body)
    assert r.status_code == 200
    sent_gemini = _json.loads(srv.requests["gemini"][0].content)["contents"][0]["parts"][0]["text"]
    sent_groq = _json.loads(srv.requests["groq"][0].content)["messages"][0]["content"]
    assert sent_gemini == p
    assert sent_groq == p
    # 완료 기준: 503 → 2·4·8 → Groq 대체, 응답에 대체 모델명
    meta = r.json()["llm"]
    assert fake_sleep.calls == [2, 4, 8]
    assert meta["provider"] == "groq"
    assert meta["model"] == "groq-test-model"
    assert meta["fallback"] is True
    assert meta["retries"] == 3
    assert meta["fallback_reason"] == "gemini_unavailable_after_retries"


def test_invalid_gemini_key_api_level(client, profile_saved, material_text, settings, fake_sleep):
    """완료 기준 2 (mock): Gemini 키 오류 400 → 재시도 없이 Groq 응답, 200."""
    import httpx
    srv = FakeLLMServer(
        gemini=[httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                                    "message": "API key not valid. API_KEY_INVALID"}})],
        groq=[groq_ok(material_text)])
    http = srv.client()
    use(lambda prompt, validate, **kw: llm.generate_json(prompt, validate, settings=settings,
                                                         http=http, sleep=fake_sleep))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "intermediate"})
    assert r.status_code == 200
    data = r.json()
    assert data["material"]["title"]
    assert data["llm"]["provider"] == "groq"
    assert data["llm"]["fallback_reason"] == "gemini_auth_error"
    assert fake_sleep.calls == []
    assert settings.gemini_api_key not in r.text and settings.groq_api_key not in r.text


# T-A4
def test_create_material_ok(client, profile_saved, material_text):
    use(FakeGen(material_text))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "intermediate"})
    assert r.status_code == 200
    data = r.json()
    # 2단계: 생성 즉시 저장 → id 정수, saved True
    assert isinstance(data["id"], int)
    assert data["saved"] is True
    assert re.fullmatch(r"s\d+p\d+", data["material"]["sections"][0]["paragraphs"][0]["id"])
    assert data["llm"]["model"]
    assert data["material"]["quiz"][0]["answer"] == 2


def test_create_material_short_answer_42_stays_string(client, profile_saved, material_dict):
    import json as _json
    material_dict["quiz"][1]["answer"] = "42"
    use(FakeGen(_json.dumps(material_dict, ensure_ascii=False)))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "intermediate"})
    assert r.status_code == 200
    assert r.json()["material"]["quiz"][1]["answer"] == "42"


# T-A5
@pytest.mark.parametrize("body", [
    {"topic": ""}, {"topic": "    "}, {"topic": "트랜스포머", "length": "long"}, {}, {"topic": "a" * 101},
])
def test_validation_422(client, profile_saved, body):
    main.app.dependency_overrides[main.get_generator] = lambda: _no_real_generator
    assert client.post("/api/materials", json=body).status_code == 422
    assert client.post("/api/prompt/preview", json=body).status_code == 422


# T-A6
def test_llm_unavailable_503(client, profile_saved, material_text):
    meta = LLMMeta(retries=3, fallback=True, fallback_reason="gemini_unavailable_after_retries",
                   attempts=[LLMAttempt(provider="gemini", model="g", status_code=503,
                                        outcome="retryable_error")])
    use(FakeGen(material_text, exc=llm.LLMUnavailableError(meta)))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "intermediate"})
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["code"] == "LLM_UNAVAILABLE"
    assert re.search(r"[가-힣]", d["message"])
    assert d["llm"]["provider"] is None
    assert d["raw_output"] is None


# T-A7: LLM 응답 JSON이 스키마에 안 맞을 때 (API 수준)
def test_invalid_output_502(client, profile_saved, material_text):
    use(FakeGen(material_text, exc=llm.LLMInvalidOutputError(LLMMeta(fallback=True), '{"title": "깨짐"')))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "intermediate"})
    assert r.status_code == 502
    d = r.json()["detail"]
    assert d["code"] == "INVALID_OUTPUT"
    assert d["raw_output"]
    assert re.search(r"[가-힣]", d["message"])


def test_invalid_output_end_to_end(client, profile_saved, settings, fake_sleep):
    """Gemini·Groq 모두 스키마 위반 JSON → 502 INVALID_OUTPUT."""
    from tests.conftest import gemini_ok
    srv = FakeLLMServer(gemini=[gemini_ok('{"title": "필드 부족"}')], groq=[groq_ok('{"title": "또 부족"}')])
    http = srv.client()
    use(lambda prompt, validate, **kw: llm.generate_json(prompt, validate, settings=settings,
                                                         http=http, sleep=fake_sleep))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "intermediate"})
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "INVALID_OUTPUT"
    assert "또 부족" in r.json()["detail"]["raw_output"]


# T-A8 (2단계 갱신): GET /api/profile·/api/materials 등은 이제 구현됨 → 3단계 라우트만 없음
def test_stage2_routes_now_exist(client):
    r = client.get("/api/profile")
    assert r.status_code == 200
    assert r.json()["exists"] is False
    assert client.get("/api/materials").json() == {"items": []}
    assert client.get("/api/materials/1").status_code == 404


# 4단계 설계 9.1: test_stage3_routes_absent 삭제 → /quiz-result는 이제 있음(빈 본문이면 422)
def test_stage4_quiz_route_exists(client):
    assert client.post("/api/materials/1/quiz-result", json={}).status_code == 422


def test_get_generator_returns_real_function():
    assert main.get_generator() is llm.generate_json


def test_preview_does_not_call_generator(client, profile_saved):
    main.app.dependency_overrides[main.get_generator] = lambda: _no_real_generator
    assert client.post("/api/prompt/preview", json={"topic": "트랜스포머", "level": "intermediate"}).status_code == 200


def test_parse_material_is_the_validator(client, profile_saved, material_text):
    seen = {}

    def gen(prompt, validate, **kw):
        seen["validate"] = validate
        return validate(material_text), LLMMeta(provider="gemini", model="m")

    use(gen)
    client.post("/api/materials", json={"topic": "트랜스포머", "level": "intermediate"})
    assert seen["validate"] is parse_material
