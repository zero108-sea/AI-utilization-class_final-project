"""T-JB1~T-JB8: 생성 진행 상태 (ProgressStore + GET /api/jobs/{id})."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import llm, main
from app.progress import JobConflictError, ProgressStore, describe
from app.schemas import LLMAttempt, LLMMeta, ProgressEvent, parse_material
from tests.conftest import (
    TEST_GROQ_MODEL,
    FakeLLMServer,
    error_resp,
    groq_ok,
)

GEM = "gemini-test-model"
GROQ = "openai/gpt-oss-120b"
BODY = {"topic": "트랜스포머", "level": "intermediate"}  # 6단계: level 필수


class Clock:
    def __init__(self, t=1_000_000):
        self.t = t

    def __call__(self):
        self.t += 100
        return self.t


def ev(stage, provider="gemini", model=GEM, **kw):
    return ProgressEvent(stage=stage, provider=provider, model=model, max_retries=3, **kw)


EVENTS = [
    ev("calling", attempt=1),
    ev("waiting_retry", attempt=1, retry_no=1, wait_sec=2),
    ev("calling", attempt=2),
    ev("fallback", provider="groq", model=GROQ, is_fallback=True,
       reason="gemini_unavailable_after_retries"),
    ev("calling", provider="groq", model=GROQ, attempt=1, is_fallback=True),
]


class FakeGen:
    def __init__(self, material_text, events=(), exc=None, meta=None):
        self.material_text, self.events, self.exc = material_text, list(events), exc
        self.meta = meta or LLMMeta(provider="groq", model=GROQ, fallback=True)
        self.calls = []

    def __call__(self, prompt, validate, on_progress=None, **kw):
        self.calls.append(on_progress)
        for e in self.events:
            if on_progress:
                on_progress(e)
        if self.exc:
            raise self.exc
        return validate(self.material_text), self.meta


@pytest.fixture
def cstore():
    s = ProgressStore(clock_ms=Clock())
    main.app.dependency_overrides[main.get_progress] = lambda: s
    return s


@pytest.fixture
def client():
    return TestClient(main.app)


def use(gen):
    main.app.dependency_overrides[main.get_generator] = lambda: gen
    return gen


# T-JB1
def test_history_order(client, cstore, profile_saved, material_text):
    use(FakeGen(material_text, EVENTS))
    r = client.post("/api/materials", json={**BODY, "job_id": "job-0001"})
    assert r.status_code == 200
    hist = cstore.history("job-0001")
    assert [h.stage for h in hist] == ["starting", "calling", "waiting_retry", "calling", "fallback",
                                       "calling", "saving", "done"]
    assert hist[-1].state == "done"
    assert hist[-1].material_id == r.json()["id"]
    assert hist[0].message == "생성을 준비하고 있어요"
    assert hist[1].message == f"Gemini({GEM})로 본문을 만들고 있어요"
    assert hist[3].message == "Gemini에 다시 요청했어요 (재시도 1/3)"
    assert hist[6].message == "만든 자료를 저장하고 있어요"
    assert hist[7].message == "다 만들었어요"


# T-JB2
def test_waiting_retry_message(client, cstore, profile_saved, material_text):
    use(FakeGen(material_text, EVENTS))
    client.post("/api/materials", json={**BODY, "job_id": "job-0002"})
    w = next(h for h in cstore.history("job-0002") if h.stage == "waiting_retry")
    assert "다시 시도 중 (1/3)" in w.message
    assert "2초" in w.message
    assert w.message == "Gemini가 혼잡해서 다시 시도 중 (1/3) · 2초 후"
    assert w.wait_until_ms - w.updated_at_ms == 2000
    # 다음 단계로 가면 wait_until_ms는 지워짐
    after = cstore.history("job-0002")[3]
    assert after.wait_until_ms is None


# T-JB3
def test_fallback_state(client, cstore, profile_saved, material_text):
    use(FakeGen(material_text, EVENTS))
    client.post("/api/materials", json={**BODY, "job_id": "job-0003"})
    hist = cstore.history("job-0003")
    i = [h.stage for h in hist].index("fallback")
    fb = hist[i]
    assert fb.fallback is True
    assert "대체 모델" in fb.message and GROQ in fb.message
    assert "이유: Gemini가 혼잡해 3회 다시 시도했지만 실패했어요" in fb.message
    assert all(h.fallback for h in hist[i:])
    assert hist[i + 1].message == f"대체 모델(Groq · {GROQ})로 만들고 있어요"
    assert hist[i - 1].fallback is False


# T-JB4
def test_failure_state(client, cstore, profile_saved, material_text):
    meta = LLMMeta(fallback=True, fallback_reason="gemini_unavailable_after_retries",
                   secondary_failure_reason="groq_unavailable",
                   attempts=[LLMAttempt(provider="gemini", model=GEM, status_code=503, outcome="retryable_error"),
                             LLMAttempt(provider="groq", model=GROQ, status_code=503, outcome="retryable_error")])
    use(FakeGen(material_text, EVENTS[:2], exc=llm.LLMUnavailableError(meta)))
    r = client.post("/api/materials", json={**BODY, "job_id": "job-0004"})
    assert r.status_code == 503
    st = client.get("/api/jobs/job-0004").json()
    assert st["state"] == "failed"
    assert st["stage"] == "failed"
    assert st["error_code"] == "LLM_UNAVAILABLE"
    assert st["message"] == r.json()["detail"]["message"]
    assert st["material_id"] is None


def test_failure_state_invalid_output(client, cstore, profile_saved, material_text):
    use(FakeGen(material_text, exc=llm.LLMInvalidOutputError(LLMMeta(), "x")))
    r = client.post("/api/materials", json={**BODY, "job_id": "job-0004b"})
    assert r.status_code == 502
    st = cstore.get("job-0004b")
    assert st.state == "failed" and st.error_code == "INVALID_OUTPUT"
    assert st.message == r.json()["detail"]["message"]


def test_failure_profile_required_job(client, cstore, material_text):
    use(FakeGen(material_text))
    r = client.post("/api/materials", json={**BODY, "job_id": "job-0004c"})
    assert r.status_code == 409
    st = cstore.get("job-0004c")
    assert st.state == "failed" and st.error_code == "PROFILE_REQUIRED"


# T-JB5
def test_get_job(client, cstore, profile_saved, material_text):
    r = client.get("/api/jobs/nope-nope-nope")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "JOB_NOT_FOUND"
    assert r.json()["detail"]["message"] == main.MSG_JOB_NOT_FOUND
    use(FakeGen(material_text))
    mid = client.post("/api/materials", json={**BODY, "job_id": "job-0005"}).json()["id"]
    st = client.get("/api/jobs/job-0005").json()
    assert st["state"] == "done" and st["material_id"] == mid
    assert st["job_id"] == "job-0005"


def test_running_job_visible_via_get(client, cstore):
    cstore.start("job-run-1")
    cstore.update("job-run-1", EVENTS[1])
    st = client.get("/api/jobs/job-run-1").json()
    assert st["state"] == "running" and st["stage"] == "waiting_retry"
    assert st["retry_no"] == 1 and st["max_retries"] == 3 and st["wait_until_ms"] is not None


# T-JB6
def test_job_conflict(client, cstore, profile_saved, material_text):
    cstore.start("job-0006")
    with pytest.raises(JobConflictError):
        cstore.start("job-0006")
    gen = use(FakeGen(material_text))
    r = client.post("/api/materials", json={**BODY, "job_id": "job-0006"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "JOB_CONFLICT"
    assert gen.calls == []
    # 끝난 같은 id는 다시 쓸 수 있음
    cstore.finish("job-0006", 1)
    cstore.start("job-0006")
    assert [h.stage for h in cstore.history("job-0006")] == ["starting"]


# T-JB7
def test_no_job_id(client, cstore, db, profile_saved, material_text):
    gen = use(FakeGen(material_text, EVENTS))
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 200
    assert gen.calls == [None]
    assert cstore._jobs == {}


@pytest.mark.parametrize("job_id", ["a b", "short", "x" * 65, "한글아이디입니다요", "abc_defgh"])
def test_bad_job_id_422(client, cstore, profile_saved, material_text, job_id):
    gen = use(FakeGen(material_text))
    assert client.post("/api/materials", json={**BODY, "job_id": job_id}).status_code == 422
    assert gen.calls == []


def test_preview_ignores_job_id(client, profile_saved):
    a = client.post("/api/prompt/preview", json=BODY).json()["prompt"]
    b = client.post("/api/prompt/preview", json={**BODY, "job_id": "job-0007x"}).json()["prompt"]
    assert a == b


# T-JB8
def test_callback_exception_ignored(settings, fake_sleep, material_text):
    srv = FakeLLMServer(gemini=[error_resp(503), error_resp(503)] + [error_resp(503)] * 2,
                        groq=[groq_ok(material_text)])
    calls = []

    def bad(e):
        calls.append(e.stage)
        raise RuntimeError("진행 표시 오류")

    with srv.client() as http:
        material, meta = llm.generate_json("p", parse_material, settings=settings, http=http,
                                           sleep=fake_sleep, on_progress=bad)
    assert material.title
    assert meta.provider == "groq" and meta.model == TEST_GROQ_MODEL
    assert "fallback" in calls


def test_store_update_ignored_after_finish_and_unknown():
    s = ProgressStore(clock_ms=Clock())
    s.update("unknown", EVENTS[0])  # 오류 없이 무시
    assert s.get("unknown") is None
    s.start("job-x-1")
    s.finish("job-x-1", 5)
    s.update("job-x-1", EVENTS[0])
    assert s.get("job-x-1").stage == "done"


def test_ttl_cleanup():
    s = ProgressStore(clock_ms=lambda: 1_000_000, ttl_sec=600)
    s.start("job-old-1", now_ms=0)
    s.finish("job-old-1", 1)  # updated_at_ms = 1_000_000
    s.start("job-new-1", now_ms=1_000_000 + 600_001)
    assert s.get("job-old-1") is None
    assert s.history("job-old-1") == []
    # running 작업은 청소하지 않음
    s2 = ProgressStore(clock_ms=lambda: 0)
    s2.start("job-run-2", now_ms=0)
    s2.start("job-new-2", now_ms=10_000_000)
    assert s2.get("job-run-2") is not None


def test_end_to_end_real_generate_json_progress(client, cstore, profile_saved, settings, fake_sleep,
                                                material_text):
    """실제 generate_json + MockTransport: Gemini 503×4 → Groq. 진행 기록이 설계 5.2절 순서."""
    srv = FakeLLMServer(gemini=[error_resp(503)] * 4, groq=[groq_ok(material_text)])
    http = srv.client()
    use(lambda prompt, validate, **kw: llm.generate_json(prompt, validate, settings=settings, http=http,
                                                         sleep=fake_sleep, on_progress=kw.get("on_progress")))
    r = client.post("/api/materials", json={**BODY, "job_id": "job-e2e-01"})
    assert r.status_code == 200
    hist = cstore.history("job-e2e-01")
    assert [h.stage for h in hist] == [
        "starting", "calling", "waiting_retry", "calling", "waiting_retry", "calling",
        "waiting_retry", "calling", "fallback", "calling", "saving", "done"]
    waits = [h for h in hist if h.stage == "waiting_retry"]
    assert [(w.retry_no, w.wait_sec) for w in waits] == [(1, 2), (2, 4), (3, 8)]
    assert [w.wait_until_ms - w.updated_at_ms for w in waits] == [2000, 4000, 8000]
    assert hist[-1].fallback is True and hist[-1].material_id == r.json()["id"]
    assert fake_sleep.calls == [2, 4, 8]
    assert r.json()["llm"]["model"] == TEST_GROQ_MODEL
    # S3 상단용: 저장된 자료에도 대체 모델명
    det = client.get(f"/api/materials/{r.json()['id']}").json()
    assert det["llm"]["model"] == TEST_GROQ_MODEL and det["llm"]["fallback"] is True
    item = client.get("/api/materials").json()["items"][0]
    assert item["llm_model"] == TEST_GROQ_MODEL and item["llm_fallback"] is True


def test_describe_fallback_reason_variants():
    from app.schemas import JobStatus
    st = JobStatus(job_id="j", stage="fallback", provider="groq", model=GROQ,
                   fallback_reason="gemini_timeout", started_at_ms=0, updated_at_ms=0, max_retries=3)
    assert describe(st) == f"대체 모델(Groq · {GROQ})로 넘어가요 · 이유: Gemini가 제시간에 답하지 않았어요"


# ===========================================================================
# 3단계: T-JB9·T-JB10
# ===========================================================================
from app.progress import reason_text  # noqa: E402


# T-JB9
@pytest.mark.parametrize("kind, starting, calling, saving, done", [
    ("ask", "질문을 보내고 있어요", f"Groq({GROQ})로 답을 만들고 있어요", "질문 기록을 저장하고 있어요", "답했어요"),
    ("rewrite", "고쳐 쓸 준비를 하고 있어요", f"Groq({GROQ})로 문단을 쉽게 고쳐 쓰고 있어요",
     "고친 문단을 저장하고 있어요", "고쳐 썼어요"),
    (None, "생성을 준비하고 있어요", f"Groq({GROQ})로 본문을 만들고 있어요", "만든 자료를 저장하고 있어요", "다 만들었어요"),
])
def test_kind_messages(kind, starting, calling, saving, done):
    s = ProgressStore(clock_ms=Clock())
    if kind is None:
        s.start("job-kind-1")
    else:
        s.start("job-kind-1", kind=kind)
    st = s.get("job-kind-1")
    assert st.kind == (kind or "material") and st.message == starting
    s.update("job-kind-1", ProgressEvent(stage="calling", provider="groq", model=GROQ, attempt=1, max_retries=3))
    assert s.get("job-kind-1").message == calling
    s.update("job-kind-1", ProgressEvent(stage="calling", provider="groq", model=GROQ, attempt=2, max_retries=3))
    assert s.get("job-kind-1").message == "Groq에 다시 요청했어요 (재시도 1/3)"
    s.set_stage("job-kind-1", "saving")
    assert s.get("job-kind-1").message == saving
    s.finish("job-kind-1", 7)
    st = s.get("job-kind-1")
    assert st.message == done and st.material_id == 7 and st.kind == (kind or "material")


# T-JB10
def test_reason_text_timeout_wording():
    t = reason_text("groq_timeout", 0)
    assert "60초" not in t and "제시간에" in t
    assert t == "Groq가 제시간에 답하지 않았어요"


# T-PG1 (4단계): searching_papers 문구, set_papers 뒤 papers_note 유지
def test_pg1_searching_papers_and_note_persists():
    from app.schemas import JobStatus
    st = JobStatus(job_id="j", stage="searching_papers", started_at_ms=0, updated_at_ms=0)
    assert describe(st) == "관련 논문을 찾고 있어요 (OpenAlex)"
    s = ProgressStore(clock_ms=Clock())
    s.start("job-pg1-0001")
    s.set_stage("job-pg1-0001", "searching_papers")
    assert s.get("job-pg1-0001").message == "관련 논문을 찾고 있어요 (OpenAlex)"
    s.set_papers("job-pg1-0001", "ok", "논문 5편 찾음")
    cur = s.get("job-pg1-0001")
    assert cur.papers_status == "ok" and cur.papers_note == "논문 5편 찾음" and cur.message == "논문 5편 찾음"
    s.update("job-pg1-0001", ev("calling", attempt=1))
    cur = s.get("job-pg1-0001")
    assert cur.stage == "calling" and cur.papers_note == "논문 5편 찾음" and cur.papers_status == "ok"
    s.set_stage("job-pg1-0001", "saving")
    s.finish("job-pg1-0001", 7)
    cur = s.get("job-pg1-0001")
    assert cur.papers_note == "논문 5편 찾음" and cur.state == "done"


def test_pg1_set_papers_ignored_when_not_running():
    s = ProgressStore(clock_ms=Clock())
    s.set_papers("nope-0000001", "ok", "x")  # 없는 작업: 예외 없음
    s.start("job-pg1-0002")
    s.fail("job-pg1-0002", "E", "실패")
    s.set_papers("job-pg1-0002", "ok", "x")
    assert s.get("job-pg1-0002").papers_note == ""


def test_pg1_default_fields_null():
    s = ProgressStore(clock_ms=Clock())
    s.start("job-pg1-0003")
    cur = s.get("job-pg1-0003")
    assert cur.papers_status is None and cur.papers_note == ""
