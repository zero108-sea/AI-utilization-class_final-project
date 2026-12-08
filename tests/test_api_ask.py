"""T-AK1~T-AK12: POST /api/materials/{id}/ask (드래그 질문). 실제 LLM 호출 없음."""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from app import llm, main, prompts
from app.schemas import LLMAttempt, LLMMeta, ProgressEvent
from tests.conftest import (
    S3_HEADINGS,
    S3_ORIG,
    S3_TERMS,
    TEST_GEMINI_KEY,
    TEST_GEMINI_MODEL,
    TEST_GROQ_KEY,
    TEST_GROQ_MODEL,
    FakeLLMServer,
    Stage3Gen,
    count_rows,
    error_resp,
    gemini_ok,
    groq_ok,
    use_gen,
)

ANSWER = "RNN은 정보를 한 칸씩 넘겨요. 넘길수록 흐려져서 먼 단어를 잊어요."
RAW = json.dumps({"answer": ANSWER, "concept": "장기 의존성"}, ensure_ascii=False)
SEL = "먼 단어를 잊기 쉬워요"
BODY = {"paragraph_id": "s1p1", "selected_text": SEL, "tag": "why"}
HEADERS = ["## [1. 원칙 블록]", "## [2. 학습자 블록]", "## [3. 요청 블록]", "## [4. 출력 형식 블록]"]


@pytest.fixture
def client():
    return TestClient(main.app)


def post_ask(client, mid, body=None):
    return client.post(f"/api/materials/{mid}/ask", json=body or BODY)


def blocks_of(full: str) -> dict[str, str]:
    parts = re.split(r"^## \[(.+?)\]\n", full, flags=re.M)
    assert parts[0] == ""
    return {parts[i]: parts[i + 1].rstrip("\n") for i in range(1, len(parts), 2)}


# T-AK1
def test_ask_ok(client, db, material_saved):
    mid = material_saved
    gen = use_gen(Stage3Gen([RAW]))
    r = post_ask(client, mid)
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d) >= {"question", "weakness", "weakness_status", "llm"}
    q = d["question"]
    assert q["paragraph_id"] == "s1p1" and q["selected_text"] == SEL and q["tag"] == "why"
    assert q["answer"] == ANSWER and q["concept"] == "장기 의존성"
    assert q["llm_provider"] == "groq" and q["llm_model"] == "groq-test-model"
    assert q["llm_fallback"] is False and q["elapsed_ms"] == 1234
    assert q["weakness_id"] == d["weakness"]["id"]
    w = d["weakness"]
    assert (w["concept"], w["source"], w["count"], w["resolved"], w["in_prompt"]) == \
        ("장기 의존성", "question", 1, False, True)
    assert d["weakness_status"] == "created"
    assert d["llm"]["provider"] == "groq"
    # 생성기 호출 인자
    assert len(gen.calls) == 1
    c = gen.calls[0]
    assert c["prefer"] == "groq"
    s = c["settings"]
    assert s.groq_timeout_sec == 10 and s.groq_reasoning_effort == "low" and s.gemini_timeout_sec == 20
    # 생성기가 받은 프롬프트 == DB questions.prompt_text
    with db.connect() as conn:
        stored = conn.execute("SELECT prompt_text FROM questions WHERE id=?", (q["id"],)).fetchone()[0]
    assert stored == c["prompt"]


# T-AK2
def test_questions_restored_newest_first(client, material_saved):
    mid = material_saved
    use_gen(Stage3Gen([RAW]))
    a1 = post_ask(client, mid).json()["question"]
    a2 = post_ask(client, mid, {"paragraph_id": "s2p1", "selected_text": "내적", "tag": "term"}).json()["question"]
    det = client.get(f"/api/materials/{mid}").json()
    assert [q["id"] for q in det["questions"]] == [a2["id"], a1["id"]]
    assert det["questions"][0] == a2 and det["questions"][1] == a1
    item = client.get("/api/materials").json()["items"][0]
    assert item["question_count"] == 2


# T-AK3 (완료 기준 ③ 자동)
def test_weakness_added_to_profile_and_preview(client, material_saved):
    mid = material_saved
    use_gen(Stage3Gen([json.dumps({"answer": ANSWER, "concept": "x"})]))
    body = {"paragraph_id": "s1p2", "selected_text": "소프트맥스", "tag": "term"}
    assert post_ask(client, mid, body).status_code == 200
    ws = client.get("/api/profile").json()["weaknesses"]
    assert [(w["concept"], w["source"], w["count"], w["in_prompt"]) for w in ws] == \
        [("소프트맥스", "question", 1, True)]
    learner = blocks_of(client.post("/api/prompt/preview", json={"topic": "트랜스포머", "level": "beginner"}).json()["prompt"])["2. 학습자 블록"]
    assert "- 소프트맥스 (질문 1회)" in learner.splitlines()
    # 같은 개념 다시 (조사 붙은 표기)
    r = post_ask(client, mid, {"paragraph_id": "s1p2", "selected_text": "소프트맥스로", "tag": "term"})
    assert r.json()["weakness_status"] == "incremented"
    ws = client.get("/api/profile").json()["weaknesses"]
    assert len(ws) == 1 and ws[0]["count"] == 2
    learner = blocks_of(client.post("/api/prompt/preview", json={"topic": "트랜스포머", "level": "beginner"}).json()["prompt"])["2. 학습자 블록"]
    assert "- 소프트맥스 (질문 2회)" in learner.splitlines()
    assert "- 소프트맥스 (질문 1회)" not in learner.splitlines()


def test_resolved_weakness_reopened_via_api(client, material_saved):
    mid = material_saved
    use_gen(Stage3Gen([RAW]))
    body = {"paragraph_id": "s1p2", "selected_text": "소프트맥스", "tag": "term"}
    wid = post_ask(client, mid, body).json()["weakness"]["id"]
    assert client.patch(f"/api/weaknesses/{wid}", json={"resolved": True}).status_code == 200
    assert client.get("/api/profile").json()["weaknesses"] == []
    d = post_ask(client, mid, body).json()
    assert d["weakness_status"] == "reopened" and d["weakness"]["id"] == wid
    assert d["weakness"]["resolved"] is False and d["weakness"]["count"] == 2
    assert [w["id"] for w in client.get("/api/profile").json()["weaknesses"]] == [wid]


# T-AK4
@pytest.mark.parametrize("patch", [
    {"tag": "easier"},
    {"selected_text": "a"},
    {"selected_text": "   "},
    {"selected_text": "가" * 301},
    {"paragraph_id": "x1"},
    {"job_id": "a b"},
])
def test_ask_422(client, db, material_saved, patch):
    gen = use_gen(Stage3Gen([RAW]))
    r = post_ask(client, material_saved, {**BODY, **patch})
    assert r.status_code == 422
    assert gen.calls == []
    assert count_rows(db, "questions") == 0 and count_rows(db, "weaknesses") == 0


def test_selected_text_whitespace_squashed(client, material_saved):
    use_gen(Stage3Gen([RAW]))
    r = post_ask(client, material_saved, {**BODY, "selected_text": "  먼 단어를\n  잊기   쉬워요 "})
    assert r.status_code == 200
    assert r.json()["question"]["selected_text"] == "먼 단어를 잊기 쉬워요"


# T-AK5
def test_ask_404(client, db, material_saved):
    gen = use_gen(Stage3Gen([RAW]))
    r = post_ask(client, 9999)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"
    assert r.json()["detail"]["message"] == main.MSG_NOT_FOUND_MATERIAL
    r = post_ask(client, material_saved, {**BODY, "paragraph_id": "s9p9"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "PARAGRAPH_NOT_FOUND"
    assert r.json()["detail"]["message"] == main.MSG_PARAGRAPH_NOT_FOUND
    assert gen.calls == []
    assert count_rows(db, "questions") == 0 and count_rows(db, "weaknesses") == 0


def _meta(fr, sr, g_status=503, q_status=503):
    return LLMMeta(fallback=True, fallback_reason=fr, secondary_failure_reason=sr, attempts=[
        LLMAttempt(provider="groq", model="m", status_code=q_status, outcome="retryable_error"),
        LLMAttempt(provider="gemini", model="m", status_code=g_status, outcome="retryable_error"),
    ])


# T-AK6
@pytest.mark.parametrize("meta, cause", [
    (_meta("groq_timeout", "gemini_timeout"), "timeout"),
    (_meta("groq_rate_limited", "gemini_rate_limited", 429, 429), "rate_limit"),
    (_meta("groq_no_key", "gemini_unavailable"), "config"),
    (_meta("groq_unavailable", "gemini_rate_limited"), "busy"),
    (_meta("groq_unavailable", "gemini_unavailable", None, None), "network"),
    (_meta("groq_bad_request", "gemini_bad_request", 400, 400), "unknown"),
])
def test_ask_503_messages(client, db, material_saved, meta, cause):
    assert llm.failure_cause(meta) == cause
    use_gen(Stage3Gen([RAW], exc=llm.LLMUnavailableError(meta)))
    r = post_ask(client, material_saved)
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["code"] == "LLM_UNAVAILABLE" and d["cause"] == cause
    assert d["message"] == main.MSG_ASK_BY_CAUSE[cause]
    assert count_rows(db, "questions") == 0 and count_rows(db, "weaknesses") == 0


# T-AK7
def test_ask_502_invalid_output(client, db, material_saved):
    use_gen(Stage3Gen([RAW], exc=llm.LLMInvalidOutputError(LLMMeta(), "not json")))
    r = post_ask(client, material_saved)
    assert r.status_code == 502
    d = r.json()["detail"]
    assert d["code"] == "INVALID_OUTPUT" and d["message"] == main.MSG_INVALID_OUTPUT
    assert count_rows(db, "questions") == 0 and count_rows(db, "weaknesses") == 0


@pytest.mark.parametrize("bad", ["not json", "[1, 2]", '{"concept": "x"}', '{"answer": ""}'])
def test_parse_ask_answer_rejects_bad_schema(bad):
    from app.schemas import parse_ask_answer
    with pytest.raises(Exception):
        parse_ask_answer(bad)


def test_parse_ask_answer_null_concept_ok():
    from app.schemas import parse_ask_answer
    out = parse_ask_answer('```json\n{"answer": " 답이에요 ", "concept": null}\n```')
    assert out.answer == "답이에요" and out.concept == ""


def test_ask_validator_is_parse_ask_answer(client, material_saved):
    from app.schemas import parse_ask_answer
    gen = use_gen(Stage3Gen([RAW]))
    post_ask(client, material_saved)
    assert gen.calls[0]["validate"] is parse_ask_answer


# T-AK8
TAG_REQ_SNIPPETS = {
    "why": "'왜 그런가'를 2~3문장으로",
    "example": "구체적인 예를 하나 들어",
    "term": "용어(또는 표현)의 뜻을 2~3문장으로",
}


@pytest.mark.parametrize("tag", ["why", "example", "term"])
def test_ask_prompt_contents(client, db, material_saved, tag):
    mid = material_saved
    # 현재 프로필을 심화 직장인으로 바꿔도 자료 스냅샷(입문 학생)을 써야 함 (D3-5)
    client.put("/api/profile", json={"role": "worker", "major": "마케터", "level": "advanced"})
    # s1p2를 먼저 고쳐 둠 → 프롬프트의 문단은 고친 글이어야 함
    from app.schemas import LLMMeta as _M
    edited = "어텐션 가중치는 소프트맥스로 만든 확률이에요. 고친 글이에요."
    db.add_paragraph_edit(mid, "s1p2", S3_ORIG["s1p2"], edited, "", _M(provider="gemini", model="g"),
                          "P", original_text=S3_ORIG["s1p2"])
    gen = use_gen(Stage3Gen([RAW]))
    sel = "소프트맥스로 만든 확률"
    r = post_ask(client, mid, {"paragraph_id": "s1p2", "selected_text": sel, "tag": tag})
    assert r.status_code == 200, r.text
    p = gen.calls[0]["prompt"]
    lines = p.splitlines()
    p7 = next(x for x in prompts.PRINCIPLES if x.startswith("P7."))
    assert p7 in lines
    assert "원문의 사실은 바꾸지 말 것" in p
    assert "수준: 입문" in lines and "수준: 심화" not in p
    assert "신분: 학생" in lines and "마케터" not in p
    assert sel in p
    assert f"문단: {edited}" in lines and S3_ORIG["s1p2"] not in p
    assert f"섹션: {S3_HEADINGS['s1']}" in lines
    req_line = next(ln for ln in lines if ln.startswith("요청: "))
    assert TAG_REQ_SNIPPETS[tag] in req_line
    for other, snip in TAG_REQ_SNIPPETS.items():
        if other != tag:
            assert snip not in req_line
    assert req_line == "요청: " + prompts.TAG_REQUESTS[tag].replace("{major}", "경영학과 2학년")
    assert {"why": "질문 종류: 왜?", "example": "질문 종류: 예를 들면?", "term": "질문 종류: 용어 뜻"}[tag] in lines
    assert any(ln.startswith("이 자료의 핵심 용어:") and all(t in ln for t in S3_TERMS) for ln in lines)
    blocks = blocks_of(p)
    assert list(blocks) == [h[4:-1] for h in HEADERS]
    out = blocks["4. 출력 형식 블록"]
    assert '"answer"' in out and '"concept"' in out and "JSON" in out
    # 약점 줄·신분별 강조·분량 규칙 없음
    assert "약점" not in p and "(질문 " not in p
    assert "신분별 강조" not in p and "분량 규칙" not in p


def test_ask_prompt_has_no_weaknesses_even_if_exist(client, db, material_saved):
    from tests.conftest import insert_weakness
    insert_weakness(db, "LSTM 게이트", count=3)
    gen = use_gen(Stage3Gen([RAW]))
    post_ask(client, material_saved)
    assert "LSTM 게이트" not in gen.calls[0]["prompt"]


# T-AK9
def test_ask_job_progress(client, store, material_saved):
    ev = [ProgressEvent(stage="calling", provider="groq", model="groq-test-model", attempt=1, max_retries=3)]
    use_gen(Stage3Gen([RAW], events=ev))
    jid = "ask-job-0001"
    r = post_ask(client, material_saved, {**BODY, "job_id": jid})
    assert r.status_code == 200
    hist = store.history(jid)
    assert all(h.kind == "ask" for h in hist)
    assert hist[0].message == "질문을 보내고 있어요"
    calling = [h for h in hist if h.stage == "calling"]
    assert calling and "답을 만들고 있어요" in calling[0].message
    assert calling[0].message == "Groq(groq-test-model)로 답을 만들고 있어요"
    assert any(h.stage == "saving" and h.message == "질문 기록을 저장하고 있어요" for h in hist)
    assert hist[-1].state == "done" and hist[-1].message == "답했어요"
    assert hist[-1].material_id == material_saved
    js = client.get(f"/api/jobs/{jid}").json()
    assert js["kind"] == "ask" and js["state"] == "done"


def test_ask_job_failed_recorded(client, store, material_saved):
    meta = _meta("groq_timeout", "gemini_timeout")
    use_gen(Stage3Gen([RAW], exc=llm.LLMUnavailableError(meta)))
    jid = "ask-job-fail-01"
    post_ask(client, material_saved, {**BODY, "job_id": jid})
    st = store.get(jid)
    assert st.state == "failed" and st.error_code == "LLM_UNAVAILABLE"
    assert st.message == main.MSG_ASK_BY_CAUSE["timeout"]


# T-AK10
def test_ask_save_failed(client, db, material_saved, monkeypatch):
    def boom(*a, **kw):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(db, "add_question", boom)
    use_gen(Stage3Gen([RAW]))
    r = post_ask(client, material_saved)
    assert r.status_code == 500
    d = r.json()["detail"]
    assert d["code"] == "SAVE_FAILED" and d["message"] == main.MSG_SAVE_FAILED_ASK
    assert count_rows(db, "questions") == 0 and count_rows(db, "weaknesses") == 0


# ---------------------------------------------------------------------------
# T-AK11·T-AK12: 실제 generate_json + MockTransport (네트워크 없음)
# ---------------------------------------------------------------------------
class RealGen:
    """llm.generate_json을 가짜 HTTP·가짜 sleep으로 돌린다. 라우트가 준 settings(ask 용도)는 유지하고 키만 테스트 키로."""

    def __init__(self, server, sleep):
        self.server, self.sleep = server, sleep
        self.settings_seen = []

    def __call__(self, prompt, validate, *, prefer="gemini", settings=None, on_progress=None):
        self.settings_seen.append(settings)
        s = dataclasses.replace(settings, gemini_api_key=TEST_GEMINI_KEY, groq_api_key=TEST_GROQ_KEY,
                                gemini_model=TEST_GEMINI_MODEL, groq_model=TEST_GROQ_MODEL)
        return llm.generate_json(prompt, validate, settings=s, http=self.server.client(),
                                 sleep=self.sleep, prefer=prefer, on_progress=on_progress)


def _body(req: httpx.Request) -> dict:
    return json.loads(req.content)


# T-AK11
def test_ask_real_groq_first(client, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[groq_ok(RAW)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200, r.text
    assert r.json()["llm"]["provider"] == "groq"
    assert server.count("gemini") == 0 and server.count("groq") == 1
    body = _body(server.requests["groq"][0])
    assert body["reasoning_effort"] == "low"
    assert server.requests["groq"][0].extensions["timeout"]["read"] == 10
    assert fake_sleep.calls == []


def test_ask_real_groq_503_then_gemini_once(client, db, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[error_resp(503, "UNAVAILABLE")], gemini=[gemini_ok(RAW)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200, r.text
    d = r.json()
    assert server.count("groq") == 1 and server.count("gemini") == 1
    assert fake_sleep.calls == []
    assert d["llm"]["provider"] == "gemini" and d["llm"]["fallback"] is True
    assert d["llm"]["fallback_reason"] == "groq_unavailable"
    assert d["question"]["llm_fallback"] is True and d["question"]["llm_provider"] == "gemini"
    assert d["question"]["llm_model"] == TEST_GEMINI_MODEL
    with db.connect() as conn:
        assert conn.execute("SELECT llm_provider FROM questions").fetchone()[0] == "gemini"
    assert server.requests["gemini"][0].extensions["timeout"]["read"] == 20


def test_ask_real_groq_timeout_then_gemini(client, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[httpx.ReadTimeout], gemini=[gemini_ok(RAW)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200
    assert r.json()["llm"]["fallback_reason"] == "groq_timeout"
    assert fake_sleep.calls == []


def test_ask_real_both_fail_503(client, db, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[error_resp(503)], gemini=[error_resp(503)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 503
    assert server.count("gemini") == 1  # 재시도 없음
    assert fake_sleep.calls == []
    assert count_rows(db, "questions") == 0


# T-AK12
def test_ask_real_groq_json_validate_failed_falls_back(client, material_saved, fake_sleep):
    bad = httpx.Response(400, json={"error": {"message": "Failed to generate JSON", "type": "invalid_request_error",
                                              "code": "json_validate_failed", "failed_generation": "{\"answer\": "}})
    server = FakeLLMServer(groq=[bad], gemini=[gemini_ok(RAW)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200, r.text
    assert r.json()["llm"]["fallback_reason"] == "groq_invalid_output"


def test_ask_real_groq_400_generic_falls_back(client, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[error_resp(400, "invalid_request_error", "bad things")],
                           gemini=[gemini_ok(RAW)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200, r.text
    assert r.json()["llm"]["fallback_reason"] == "groq_bad_request"


def test_ask_real_groq_bad_schema_then_gemini(client, material_saved, fake_sleep):
    """LLM JSON이 스키마에 안 맞으면(answer 없음) 대체 모델로."""
    server = FakeLLMServer(groq=[groq_ok('{"concept": "x"}')], gemini=[gemini_ok(RAW)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200
    assert r.json()["llm"]["fallback_reason"] == "groq_invalid_output"


def test_ask_real_both_bad_schema_502(client, db, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[groq_ok("not json")], gemini=[gemini_ok('{"answer": ""}')])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 502 and r.json()["detail"]["code"] == "INVALID_OUTPUT"
    assert count_rows(db, "questions") == 0 and count_rows(db, "weaknesses") == 0


def test_material_route_does_not_send_reasoning_effort(client, db, material_saved, material_text):
    """생성(material) 경로는 3단계 ask 설정을 쓰지 않는다 → Groq reasoning_effort 없음."""
    seen = {}

    def gen(prompt, validate, **kw):
        seen.update(kw)
        return validate(material_text), LLMMeta(provider="gemini", model="m")

    main.app.dependency_overrides[main.get_generator] = lambda: gen
    assert client.post("/api/materials", json={"topic": "트랜스포머", "level": "beginner"}).status_code == 200
    s = seen.get("settings")
    assert s is None or s.groq_reasoning_effort == ""
    assert seen.get("prefer", "gemini") == "gemini"


# ---------------------------------------------------------------------------
# 답변 속 내부 문단 id 거부 (parse_ask_answer + _PID_RE 경계)
# ---------------------------------------------------------------------------
def _ask_raw(answer: str, concept: str = "장기 의존성") -> str:
    return json.dumps({"answer": answer, "concept": concept}, ensure_ascii=False)


@pytest.mark.parametrize("answer", [
    "s1p2 문단에서 말한 것처럼 RNN은 먼 단어를 잊어요.",
    "RNN은 s1p2처럼 단어를 하나씩 읽어서 잊어요.",
    "RNN은 먼 단어를 잊어요 (s3p10).",
    "RNN은 먼 단어를 잊어요. 문단s1p2를 다시 보세요.",
    # 의도상 'id 뒤에 영문자'는 애매하지만, 현재 regex는 뒤가 숫자만 아니면 매치 → 거부된다(실제 동작 고정).
    "RNN은 s1p2x 때문에 먼 단어를 잊어요.",
])
def test_parse_ask_answer_rejects_paragraph_id(answer):
    from app.schemas import parse_ask_answer
    with pytest.raises(ValueError):
        parse_ask_answer(_ask_raw(answer))


@pytest.mark.parametrize("answer", [
    ANSWER,                                           # id 없는 일반 답변
    "RNN은 먼 단어를 잊기 쉬워요 [1].",                 # [n] 인용만 있음
    "as1p2 같은 영문 단어 속 글자는 id가 아니에요.",      # 앞이 영문자 → 경계 아님
])
def test_parse_ask_answer_allows_no_paragraph_id(answer):
    from app.schemas import parse_ask_answer
    assert parse_ask_answer(_ask_raw(answer)).answer == answer


def test_parse_ask_answer_concept_not_checked_for_pid():
    """concept 필드는 검사하지 않는다(concepts.resolve_concept가 정리)."""
    from app.schemas import parse_ask_answer
    out = parse_ask_answer(_ask_raw(ANSWER, concept="s1p2"))
    assert out.answer == ANSWER and out.concept == "s1p2"


@pytest.mark.parametrize("text, hit", [
    ("s12p3", True),
    ("s1p23", True),
    ("s1p2", True),
    ("s1p2처럼", True),
    ("(s3p10)", True),
    ("abs1p2", False),
    ("as1p2", False),
    ("2s1p2", False),
    ("s1p", False),
])
def test_pid_re_boundaries(text, hit):
    from app.schemas import _PID_RE
    assert bool(_PID_RE.search(text)) is hit


def test_pid_re_does_not_match_partial_number():
    """'s1p23'은 's1p2'로 잘려 매치되지 않고 전체가 매치된다."""
    from app.schemas import _PID_RE
    assert _PID_RE.search("s1p23").group(0) == "s1p23"
    assert _PID_RE.search("s12p3").group(0) == "s12p3"


def test_ask_real_groq_pid_answer_falls_back_to_gemini(client, db, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[groq_ok(_ask_raw("s1p2처럼 RNN은 먼 단어를 잊어요."))],
                           gemini=[gemini_ok(RAW)])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200, r.text
    d = r.json()
    assert server.count("groq") == 1 and server.count("gemini") == 1
    assert d["llm"]["provider"] == "gemini" and d["llm"]["fallback"] is True
    assert d["llm"]["fallback_reason"] == "groq_invalid_output"
    assert d["question"]["answer"] == ANSWER
    assert d["question"]["llm_provider"] == "gemini" and d["question"]["llm_fallback"] is True
    assert count_rows(db, "questions") == 1
    with db.connect() as conn:
        assert tuple(conn.execute("SELECT answer, llm_provider FROM questions").fetchone()) == (ANSWER, "gemini")
    assert fake_sleep.calls == []


def test_ask_real_both_pid_answer_502(client, db, material_saved, fake_sleep):
    server = FakeLLMServer(groq=[groq_ok(_ask_raw("s1p2 문단을 보세요."))],
                           gemini=[gemini_ok(_ask_raw("RNN은 잊어요 (s2p1)."))])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["code"] == "INVALID_OUTPUT"
    assert server.count("groq") == 1 and server.count("gemini") == 1
    assert count_rows(db, "questions") == 0 and count_rows(db, "weaknesses") == 0


def test_ask_real_concept_with_pid_still_ok(client, db, material_saved, fake_sleep):
    """concept에만 id가 있으면 대체 없이 Groq 답변으로 성공."""
    server = FakeLLMServer(groq=[groq_ok(_ask_raw(ANSWER, concept="s1p2"))])
    use_gen(RealGen(server, fake_sleep))
    r = post_ask(client, material_saved)
    assert r.status_code == 200, r.text
    assert r.json()["llm"]["provider"] == "groq" and r.json()["llm"]["fallback"] is False
    assert server.count("gemini") == 0
    assert count_rows(db, "questions") == 1
