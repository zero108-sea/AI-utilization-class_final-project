"""T-MA1~T-MA12: 자료 생성·저장·조회·이름 바꾸기·삭제 API (가짜 생성기, 실제 LLM 호출 없음)."""

from __future__ import annotations

import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from app import llm, main
from app.db import Database
from app.schemas import LLMMeta, Material
from tests.conftest import FakeLLMServer, error_resp, insert_edit, insert_question, insert_quiz

# 6단계 D6-2: 미리보기·생성 요청에 level 필수. 프로필(SAMPLE_PROFILE) 수준·목적과 같은 값을 넣어 기존 의도 유지
BODY = {"topic": "트랜스포머", "scope": "셀프 어텐션 위주로", "length": "normal", "include_papers": False,
        "level": "intermediate", "goal": "exam"}


class FakeGen:
    def __init__(self, material_text, meta=None, exc=None, events=None):
        self.material_text = material_text
        self.meta = meta or LLMMeta(provider="gemini", model="gemini-test-model")
        self.exc = exc
        self.events = events or []
        self.prompts: list[str] = []
        self.on_progress_args: list = []

    def __call__(self, prompt, validate, on_progress=None, **kw):
        self.prompts.append(prompt)
        self.on_progress_args.append(on_progress)
        if on_progress:
            for e in self.events:
                on_progress(e)
        if self.exc:
            raise self.exc
        return validate(self.material_text), self.meta


@pytest.fixture
def client():
    return TestClient(main.app)


def use(gen):
    main.app.dependency_overrides[main.get_generator] = lambda: gen
    return gen


def count_materials(db) -> int:
    with db.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0]


def create(client, material_text, body=BODY):
    use(FakeGen(material_text))
    r = client.post("/api/materials", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# T-MA1
def test_profile_required(client, db, material_text):
    gen = use(FakeGen(material_text))
    for path in ("/api/prompt/preview", "/api/materials"):
        r = client.post(path, json=BODY)
        assert r.status_code == 409
        d = r.json()["detail"]
        assert d["code"] == "PROFILE_REQUIRED"
        assert d["message"] == main.MSG_PROFILE_REQUIRED
    assert gen.prompts == []
    assert count_materials(db) == 0


# T-MA2: 생성 프롬프트 == 미리보기 == DB prompt_text
@pytest.mark.parametrize("body", [BODY, {"topic": " B-트리 ", "length": "short", "include_papers": True, "level": "intermediate",
                                         "job_id": "abcdef12-3456"}])
def test_prompt_equal_preview_and_db(client, db, profile_saved, material_text, body):
    from tests.conftest import insert_weakness
    insert_weakness(db, "LSTM 게이트", count=2)
    preview = client.post("/api/prompt/preview", json=body).json()["prompt"]
    gen = use(FakeGen(material_text))
    r = client.post("/api/materials", json=body)
    assert r.status_code == 200
    with db.connect() as conn:
        stored = conn.execute("SELECT prompt_text FROM materials WHERE id=?", (r.json()["id"],)).fetchone()[0]
    assert gen.prompts == [preview]
    assert stored == preview
    assert "LSTM 게이트" in preview
    assert profile_saved.major in preview
    assert "job_id" not in preview and "abcdef12" not in preview


# T-MA3
def test_create_saves(client, profile_saved, material_text, material_dict):
    d = create(client, material_text)
    assert isinstance(d["id"], int)
    assert d["saved"] is True
    assert d["title"] == material_dict["title"]
    assert d["created_at"]
    items = client.get("/api/materials").json()["items"]
    assert len(items) == 1
    it = items[0]
    assert it["id"] == d["id"]
    assert it["llm_model"] == "gemini-test-model"
    assert it["llm_provider"] == "gemini"
    assert it["llm_fallback"] is False
    assert it["level"] == BODY["level"]  # 6단계: 자료 수준 = 요청 level
    assert (it["question_count"], it["edit_count"], it["last_quiz"]) == (0, 0, None)


# T-MA4
def test_get_detail(client, db, profile_saved, material_text):
    d = create(client, material_text)
    # 생성 뒤 프로필을 바꿔도 상세의 profile은 생성 당시 값
    client.put("/api/profile", json={"role": "worker", "major": "개발자", "level": "advanced"})
    r = client.get(f"/api/materials/{d['id']}")
    assert r.status_code == 200
    det = r.json()
    assert det["material"] == d["material"]
    assert det["edits"] == {}
    assert det["questions"] == []
    assert det["quiz_attempts"] == []
    assert det["llm"]["model"] == "gemini-test-model"
    assert det["profile"] == profile_saved.model_dump()
    assert det["level"] == "intermediate"
    assert det["topic"] == "트랜스포머" and det["scope"] == "셀프 어텐션 위주로"
    assert "prompt_text" not in det
    # diagram_after 정규화 결과가 포함됨
    assert all("diagram_after" in s for s in det["material"]["sections"])


def test_detail_404_422(client):
    r = client.get("/api/materials/999")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "NOT_FOUND"
    assert client.get("/api/materials/abc").status_code == 422


def test_load_failed_500(client, db, profile_saved, material_text):
    d = create(client, material_text)
    with db.connect() as conn:
        conn.execute("UPDATE materials SET material_json = '{\"title\": \"깨짐\"}' WHERE id=?", (d["id"],))
    r = client.get(f"/api/materials/{d['id']}")
    assert r.status_code == 500
    assert r.json()["detail"]["code"] == "LOAD_FAILED"


# T-MA5: 서버 재시작 흉내 (완료 기준 ③ 자동 부분)
def test_restart_restore(client, db_path, profile_saved, material_text):
    a = create(client, material_text)
    b = create(client, material_text, body={"topic": "B-트리", "level": "beginner"})  # 6단계: level 필수
    before_list = client.get("/api/materials").json()
    before_a = client.get(f"/api/materials/{a['id']}").json()
    before_b = client.get(f"/api/materials/{b['id']}").json()

    new_db = Database(db_path)  # 같은 파일, 새 인스턴스
    main.app.dependency_overrides[main.get_db] = lambda: new_db
    c2 = TestClient(main.app)
    assert c2.get("/api/materials").json() == before_list
    assert c2.get(f"/api/materials/{a['id']}").json() == before_a
    assert c2.get(f"/api/materials/{b['id']}").json() == before_b
    assert c2.get("/api/profile").json()["exists"] is True


def test_restart_restores_edits_questions_quiz(client, db, db_path, profile_saved, material_text):
    """핵심 규칙: 고친 문단(원문 포함)·질문 기록·퀴즈 결과가 다시 열 때 복원 (행은 SQL로 직접)."""
    d = create(client, material_text)
    mid = d["id"]
    orig = d["material"]["sections"][0]["paragraphs"][0]["text"]
    insert_edit(db, mid, "s1p1", orig, "더 쉬운 글이에요")
    qid = insert_question(db, mid, paragraph_id="s1p1", selected_text="RNN", tag="why", answer="순서대로라서요")
    insert_quiz(db, mid, 1, [(0, True), (1, False)])

    new_db = Database(db_path)
    main.app.dependency_overrides[main.get_db] = lambda: new_db
    det = TestClient(main.app).get(f"/api/materials/{mid}").json()
    assert det["material"]["sections"][0]["paragraphs"][0]["text"] == "더 쉬운 글이에요"
    assert det["edits"]["s1p1"]["original_text"] == orig
    assert det["questions"][0]["id"] == qid
    assert det["questions"][0]["answer"] == "순서대로라서요"
    # 4단계: complete·items 추가 (픽스처 자료의 퀴즈는 2문항 → 2문항 답한 full 시도는 complete)
    items = [{"quiz_index": 0, "given_answer": 0, "self_marked": False, "is_correct": True,
              "weakness_id": None, "created_at": "2026-12-03T11:00:00"},
             {"quiz_index": 1, "given_answer": 0, "self_marked": False, "is_correct": False,
              "weakness_id": None, "created_at": "2026-12-03T11:00:00"}]
    assert det["quiz_attempts"] == [{"attempt_no": 1, "mode": "full", "score": 1, "total": 2,
                                     "wrong_indices": [1], "taken_at": "2026-12-03T11:00:00",
                                     "complete": True, "items": items}]
    assert det["review_indices"] == [1]


# T-MA6
def test_detail_with_edit(client, db, profile_saved, material_text):
    d = create(client, material_text)
    orig = d["material"]["sections"][0]["paragraphs"][1]["text"]
    insert_edit(db, d["id"], "s1p2", orig, "고친 글이에요")
    det = client.get(f"/api/materials/{d['id']}").json()
    assert det["material"]["sections"][0]["paragraphs"][1]["text"] == "고친 글이에요"
    assert det["edits"]["s1p2"]["original_text"] == orig
    assert det["edits"]["s1p2"]["edit_count"] == 1
    assert client.get("/api/materials").json()["items"][0]["edit_count"] == 1


# T-MA7
def test_rename(client, profile_saved, material_text, material_dict):
    d = create(client, material_text)
    r = client.patch(f"/api/materials/{d['id']}", json={"title": " 어텐션 복습용 "})
    assert r.status_code == 200
    assert r.json()["title"] == "어텐션 복습용"
    assert client.get("/api/materials").json()["items"][0]["title"] == "어텐션 복습용"
    det = client.get(f"/api/materials/{d['id']}").json()
    assert det["title"] == "어텐션 복습용"
    assert det["material"]["title"] == material_dict["title"]
    for bad in ({"title": "   "}, {"title": "a" * 101}, {}):
        assert client.patch(f"/api/materials/{d['id']}", json=bad).status_code == 422
    assert client.patch(f"/api/materials/{d['id']}", json={"title": "a" * 100}).status_code == 200
    r = client.patch("/api/materials/999", json={"title": "x"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"


# T-MA8
def test_delete(client, profile_saved, material_text):
    a = create(client, material_text)
    b = create(client, material_text)
    r = client.delete(f"/api/materials/{a['id']}")
    assert r.status_code == 204
    assert r.content == b""
    assert client.get(f"/api/materials/{a['id']}").status_code == 404
    assert [i["id"] for i in client.get("/api/materials").json()["items"]] == [b["id"]]
    r = client.delete(f"/api/materials/{a['id']}")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"


# T-MA9: LLMUnavailableError → 503 + cause별 문구 (실제 generate_json + MockTransport)
def _gen_with(settings, srv, fake_sleep):
    http = srv.client()
    return lambda prompt, validate, **kw: llm.generate_json(
        prompt, validate, settings=settings, http=http, sleep=fake_sleep,
        on_progress=kw.get("on_progress"))


@pytest.mark.parametrize("case,cause", [
    ("no_keys", "config"),
    ("both_429", "rate_limit"),
    ("both_timeout", "timeout"),
    ("both_connect", "network"),
    ("busy", "busy"),
])
def test_llm_unavailable_causes(client, db, profile_saved, settings, fake_sleep, case, cause):
    import dataclasses
    s = settings
    if case == "no_keys":
        s = dataclasses.replace(settings, gemini_api_key="", groq_api_key="")
        srv = FakeLLMServer()
    elif case == "both_429":
        srv = FakeLLMServer(gemini=[error_resp(429)], groq=[error_resp(429)])
    elif case == "both_timeout":
        srv = FakeLLMServer(gemini=[httpx.ReadTimeout], groq=[httpx.ReadTimeout])
    elif case == "both_connect":
        srv = FakeLLMServer(gemini=[httpx.ConnectError], groq=[httpx.ConnectError])
    else:
        srv = FakeLLMServer(gemini=[error_resp(503)] * 4, groq=[error_resp(503)])
    use(_gen_with(s, srv, fake_sleep))
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["code"] == "LLM_UNAVAILABLE"
    assert d["cause"] == cause
    assert d["message"] == main.MSG_BY_CAUSE[cause]
    assert count_materials(db) == 0
    if case == "busy":
        assert srv.count("gemini") == 4 and fake_sleep.calls == [2, 4, 8]


def test_invalid_output_not_saved(client, db, profile_saved, material_text):
    use(FakeGen(material_text, exc=llm.LLMInvalidOutputError(LLMMeta(), '{"title": "x"')))
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "INVALID_OUTPUT"
    assert count_materials(db) == 0


# T-MA10
def test_save_failed_500(client, db, store, profile_saved, material_text, monkeypatch):
    def boom(*a, **kw):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "save_material", boom)
    use(FakeGen(material_text))
    r = client.post("/api/materials", json={**BODY, "job_id": "job-save-fail-1"})
    assert r.status_code == 500
    d = r.json()["detail"]
    assert d["code"] == "SAVE_FAILED"
    assert d["message"] == main.MSG_SAVE_FAILED
    st = store.get("job-save-fail-1")
    assert st.state == "failed" and st.error_code == "SAVE_FAILED"
    assert count_materials(db) == 0


# T-MA11: 4단계 설계 9.1 — test_stage3_routes_absent 삭제(/quiz-result 구현됨)


# T-MA12
def test_index_has_ids(client):
    r = client.get("/")
    assert r.status_code == 200
    for i in ('id="topic"', 'id="btn-create"', 'id="profile-form"'):
        assert i in r.text, i
    assert "학습 스타일" not in r.text


def test_material_json_is_immutable_after_rename(client, db, profile_saved, material_text):
    d = create(client, material_text)
    client.patch(f"/api/materials/{d['id']}", json={"title": "새 제목"})
    with db.connect() as conn:
        mj = conn.execute("SELECT material_json FROM materials WHERE id=?", (d["id"],)).fetchone()[0]
    assert Material.model_validate_json(mj).title == d["material"]["title"]
    assert json.loads(mj)["title"] == d["material"]["title"]


# ---------------------------------------------------------------------------
# 4단계: 논문 연결 (4단계 설계 9.2절 T-MA2 확장, T-MA12~16). 가짜 finder → 실제 OpenAlex 0회
# ---------------------------------------------------------------------------
from tests.conftest import FakeFinder, fake_ok_info, use_finder  # noqa: E402
from app import papers as papers_mod, prompts as prompts_mod  # noqa: E402
from app.schemas import PaperSearchInfo  # noqa: E402

PBODY = {**BODY, "include_papers": True}  # 6단계: level·goal 포함


def _with_cites(material_dict, text="트랜스포머는 어텐션을 써요 [1]. 틀린 번호예요 [7]. 범위 [1-3]."):
    material_dict["sections"][0]["paragraphs"][0]["text"] = text
    material_dict["references"] = [{"n": 1, "title": "LLM 가짜", "url": "https://fake.example/1"}]
    return json.dumps(material_dict, ensure_ascii=False)


# T-MA2 (확장): include_papers=true + 가짜 finder(3편) → 미리보기 == 생성 프롬프트 == DB
def test_prompt_equal_with_papers(client, db, profile_saved, material_text):
    f = use_finder(FakeFinder(fake_ok_info(3)))
    pr = client.post("/api/prompt/preview", json=PBODY).json()
    gen = use(FakeGen(material_text))
    r = client.post("/api/materials", json={**PBODY, "job_id": "job-papers-equal-1"})
    assert r.status_code == 200, r.text
    with db.connect() as conn:
        stored = conn.execute("SELECT prompt_text FROM materials WHERE id=?", (r.json()["id"],)).fetchone()[0]
    assert gen.prompts == [pr["prompt"]] and stored == pr["prompt"]
    assert len(f.calls) == 2 and f.calls[0] == f.calls[1] == ("트랜스포머", "셀프 어텐션 위주로", "intermediate")
    assert prompts_mod.CITATION_RULE in pr["prompt"]
    assert "[1] Paper Title 1 (2021)" in pr["prompt"] and "초록: Abstract number 1" in pr["prompt"]
    assert "https://doi.org" not in pr["prompt"]  # URL은 프롬프트에 넣지 않음(D4-8)
    assert pr["papers"]["status"] == "ok" and pr["papers"]["count"] == 3


# T-MA12
def test_no_papers_finder_not_called(client, profile_saved, material_text, fake_finder):
    pr = client.post("/api/prompt/preview", json=BODY).json()
    assert pr["papers"] is None and "관련 논문: 없음" in pr["prompt"]
    gen = use(FakeGen(material_text))
    d = client.post("/api/materials", json=BODY).json()
    assert d["papers"] is None
    assert fake_finder.calls == []
    assert "관련 논문: 없음" in gen.prompts[0]
    assert prompts_mod.CITATION_RULE not in gen.prompts[0]


# T-MA13: 논문 검색 실패해도 자료 생성 성공 (완료 기준 "논문 API 실패해도 자료 생성 성공")
@pytest.mark.parametrize("reason", ["timeout", "rate_limited", "network", "auth_required", "http_500",
                                    "invalid_response", "internal"])
def test_papers_failed_still_creates(client, db, profile_saved, material_dict, reason):
    use_finder(FakeFinder(PaperSearchInfo(status="failed", reason=reason,
                                          message=papers_mod.failure_message(reason))))
    gen = use(FakeGen(_with_cites(material_dict)))
    r = client.post("/api/materials", json=PBODY)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["saved"] is True and count_materials(db) == 1
    assert d["material"]["references"] == []
    assert d["papers"]["status"] == "failed" and d["papers"]["reason"] == reason
    assert "관련 논문: 없음" in gen.prompts[0]
    text = d["material"]["sections"][0]["paragraphs"][0]["text"]
    assert "[1]" not in text and "[7]" not in text  # 논문 0편 → [n] 전부 지움
    assert d["papers"]["removed_citations"] == 5


def test_finder_raising_still_creates(client, db, profile_saved, material_text):
    class Boom:
        def find(self, *a):
            raise RuntimeError("boom")

    use_finder(Boom())
    use(FakeGen(material_text))
    r = client.post("/api/materials", json=PBODY)
    assert r.status_code == 200
    assert r.json()["papers"]["status"] == "failed"
    assert client.post("/api/prompt/preview", json=PBODY).status_code == 200


def test_papers_empty_still_creates(client, db, profile_saved, material_text):
    use_finder(FakeFinder(PaperSearchInfo(status="empty", message=papers_mod.MSG_EMPTY)))
    use(FakeGen(material_text))
    d = client.post("/api/materials", json=PBODY).json()
    assert d["papers"]["status"] == "empty" and d["material"]["references"] == []


# T-MA14
def test_saved_references_from_finder(client, db, profile_saved, material_dict):
    info = fake_ok_info(3)
    use_finder(FakeFinder(info))
    use(FakeGen(_with_cites(material_dict)))
    d = client.post("/api/materials", json=PBODY).json()
    assert d["papers"]["cited"] == [1, 2, 3] and d["papers"]["removed_citations"] == 1
    det = client.get(f"/api/materials/{d['id']}").json()
    assert det["include_papers"] is True
    assert det["material"]["references"] == [{"n": p.n, "title": p.title, "url": p.url} for p in info.papers]
    text = det["material"]["sections"][0]["paragraphs"][0]["text"]
    assert text == "트랜스포머는 어텐션을 써요 [1]. 틀린 번호예요. 범위 [1][2][3]."
    assert "fake.example" not in json.dumps(det, ensure_ascii=False)
    with db.connect() as conn:
        mv = conn.execute("SELECT material_version FROM materials WHERE id=?", (d["id"],)).fetchone()[0]
    assert mv == 3  # 8단계 D8-9: MATERIAL_VERSION 2 → 3


# T-MA15: 진행 상태 searching_papers → calling, papers_note 유지
def test_progress_searching_papers(client, store, profile_saved, material_text):
    from app.schemas import ProgressEvent
    use_finder(FakeFinder(fake_ok_info(3)))
    use(FakeGen(material_text, events=[ProgressEvent(stage="calling", provider="gemini",
                                                     model="gemini-test-model", attempt=1)]))
    r = client.post("/api/materials", json={**PBODY, "job_id": "job-papers-prog-1"})
    assert r.status_code == 200
    hist = store.history("job-papers-prog-1")
    stages = [h.stage for h in hist]
    assert "searching_papers" in stages and "calling" in stages
    assert stages.index("searching_papers") < stages.index("calling")
    searching = hist[stages.index("searching_papers")]
    assert searching.message == "관련 논문을 찾고 있어요 (OpenAlex)"
    after = hist[stages.index("calling")]
    assert after.papers_note == "논문 3편 찾음" and after.papers_status == "ok"
    final = client.get("/api/jobs/job-papers-prog-1").json()
    assert final["papers_note"] == "논문 3편 찾음" and final["papers_status"] == "ok"
    assert final["state"] == "done"


def test_progress_papers_failed_note(client, store, profile_saved, material_text):
    use_finder(FakeFinder(PaperSearchInfo(status="failed", reason="timeout")))
    use(FakeGen(material_text))
    client.post("/api/materials", json={**PBODY, "job_id": "job-papers-fail-1"})
    st = store.get("job-papers-fail-1")
    assert st.papers_status == "failed" and st.papers_note == "논문을 찾지 못해 인용 없이 만들어요"


# T-MA16
def test_no_profile_409_before_search(client, db, material_text):
    f = use_finder(FakeFinder(fake_ok_info(3)))
    use(FakeGen(material_text))
    for path in ("/api/prompt/preview", "/api/materials"):
        r = client.post(path, json=PBODY)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "PROFILE_REQUIRED"
    assert f.calls == []


# 실제 PaperFinder + MockTransport: 미리보기 → 생성이 캐시 공유(cached=True), 프롬프트 글자까지 같음,
# OpenAlex로 나간 요청에 프로필 정보(전공·약점)·mailto 없음 (T-PA5·T-PA11 API 수준)
def test_real_finder_cache_shared_and_no_profile_leak(client, db, profile_saved, material_text):
    from pathlib import Path
    from datetime import date
    from tests.conftest import insert_weakness
    insert_weakness(db, "LSTM 게이트", count=2)
    fx = json.loads((Path(__file__).parent / "fixtures" / "openalex_works.json").read_text("utf-8"))
    oa_reqs, q_calls = [], []

    def handler(request):
        assert request.url.host == "api.openalex.org"
        oa_reqs.append(request)
        return httpx.Response(200, json=fx)

    def qgen(prompt, validate=None, **kw):
        q_calls.append((prompt, kw))
        return validate('{"query": "transformer self-attention"}'), LLMMeta(provider="groq", model="g")

    real = papers_mod.PaperFinder(http_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
                                  gen=qgen, today=lambda: date(2026, 12, 2), api_key=lambda: "")
    use_finder(real)
    pr = client.post("/api/prompt/preview", json=PBODY).json()
    assert pr["papers"]["status"] == "ok" and pr["papers"]["cached"] is False
    assert pr["papers"]["query"] == "transformer self-attention" and pr["papers"]["query_source"] == "llm"
    gen = use(FakeGen(material_text))
    d = client.post("/api/materials", json=PBODY).json()
    assert d["papers"]["cached"] is True
    assert gen.prompts == [pr["prompt"]]
    assert len(oa_reqs) == 1 and len(q_calls) == 1
    url = str(oa_reqs[0].url)
    for secret in (profile_saved.major, "LSTM", "mailto", "@"):
        assert secret not in url
    qprompt, qkw = q_calls[0]
    assert profile_saved.major not in qprompt and "LSTM" not in qprompt
    assert qkw["prefer"] == "groq" and qkw["allow_fallback"] is False
    assert [r["n"] for r in d["material"]["references"]] == [1, 2, 3, 4, 5]
