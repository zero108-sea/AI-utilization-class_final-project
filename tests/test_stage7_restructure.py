"""7단계 완료 기준 T7-29~T7-38 (재구성). 실제 LLM·OpenAlex 호출 없음, DB는 임시 파일."""

from __future__ import annotations

import json
import threading

import pytest
from fastapi.testclient import TestClient

from app import llm, main, prompts
from app.config import settings_for
from app.schemas import LearnerProfile, LLMMeta, Material, MaterialRequest
from tests.conftest import (S3_PROFILE_KW, S3_TOPIC, TEST_GROQ_MODEL, FakeFinder, FakeLLMServer, Stage3Gen,
                            count_rows, error_resp, groq_ok, insert_question, insert_quiz, insert_weakness,
                            s3_material_dict, use_finder, use_gen)
from tests.stage7_helpers import GMETA, FakeChecker, RealGen, detail, hl, para, raw, restructured_material

CHILD_TABLES = ("questions", "paragraph_edits", "quiz_results", "highlights")


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def checker():
    c = FakeChecker()
    main.app.dependency_overrides[main.get_quiz_checker] = lambda: c
    return c


@pytest.fixture
def finder():
    return use_finder(FakeFinder())


def restructure(client, mid, **body):
    return client.post(f"/api/materials/{mid}/restructure", json=body)


def _counts(db):
    return {t: count_rows(db, t) for t in ("materials", *CHILD_TABLES, "weaknesses")}


def _fill_records(client, db, mid):
    """질문 2개(용어·왜), 퀴즈 1회, 약점 1개, 형광펜 1개, 직접 편집 1개, 더 쉽게 1개."""
    insert_question(db, mid, paragraph_id="s1p2", selected_text="소프트맥스", tag="term",
                    answer="확률로 바꾸는 함수", created_at="2026-12-03T10:00:00")
    insert_question(db, mid, paragraph_id="s1p1", selected_text="먼 단어", tag="why",
                    answer="순서대로 읽어서예요", created_at="2026-12-03T10:05:00")
    insert_quiz(db, mid, 1, [(0, False)])
    wid = insert_weakness(db, "소프트맥스", material_id=mid)
    assert hl(client, mid, "s2p1", "내적").status_code == 201
    r = client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s2p1", "text": "내가 쓴 내적 설명이에요."})
    assert r.status_code == 200
    easier = "어텐션 가중치는 소프트맥스로 만든 확률이에요. 모든 토큰을 한꺼번에 서로 비교해요."
    use_gen(Stage3Gen([raw(easier)], meta=GMETA))
    assert client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2"}).status_code == 200
    return wid, easier


# ---------------------------------------------------------------- T7-29
def test_t7_29_success_replaces_original(client, db, material_saved, checker, finder):
    mid = material_saved
    wid, _ = _fill_records(client, db, mid)
    before = _counts(db)
    assert all(before[t] >= 1 for t in CHILD_TABLES)
    use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    r = restructure(client, mid, job_id="job-restr-0001")
    assert r.status_code == 200, r.text
    j = r.json()
    nid = j["id"]
    assert nid != mid and j["old_id"] == mid and j["replaced"] is True and j["changed_during"] is False
    assert client.get(f"/api/materials/{mid}").status_code == 404
    after = _counts(db)
    assert after["materials"] == 1
    for t in CHILD_TABLES:
        assert after[t] == 0, t
    assert after["weaknesses"] == before["weaknesses"]
    with db.connect() as conn:
        assert conn.execute("SELECT material_id FROM weaknesses WHERE id=?", (wid,)).fetchone()[0] == nid
    d = detail(client, nid)
    assert d["restructured_from"] == mid
    assert client.get("/api/materials").json()["items"][0]["restructured_from"] == mid


# ---------------------------------------------------------------- T7-30
def test_t7_30_keeps_original_settings(client, db, material_saved, checker, finder):
    # 현재 DB 프로필: 입문·시험(material_saved). 원본 자료는 심화·실무·나이 23으로 만든 것
    snap = LearnerProfile(role="worker", major="백엔드 개발", level="advanced", goal="work",
                          preferred_format="text", daily_minutes=60, age=23, gender="female")
    req = MaterialRequest(topic="트랜스포머 심화", scope="셀프 어텐션", length="short", include_papers=True)
    orig_id, _ = db.save_material(req, snap, Material.model_validate(s3_material_dict()), GMETA,
                                  prompts.build_prompt(req, snap, [], papers=None))
    with db.connect() as conn:
        prof_before = tuple(conn.execute("SELECT level, goal, updated_at FROM profile").fetchone())
    o = detail(client, orig_id)
    gen = use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    j = restructure(client, orig_id).json()
    n = detail(client, j["id"])
    for k in ("level", "topic", "scope", "length", "include_papers"):
        assert n[k] == o[k], k
    assert (n["level"], n["scope"], n["length"], n["include_papers"]) == ("advanced", "셀프 어텐션", "short", True)
    assert n["profile"] == o["profile"]
    assert (n["profile"]["goal"], n["profile"]["age"]) == ("work", 23)
    with db.connect() as conn:
        assert tuple(conn.execute("SELECT level, goal, updated_at FROM profile").fetchone()) == prof_before
    # 프롬프트 학습자 블록도 원본 값(심화·실무·나이·성별)
    p = gen.prompts[0]
    assert "수준: 심화" in p and "목적: 실무" in p and "나이: 23세" in p and "성별: 여성" in p
    assert finder.calls == []


# ---------------------------------------------------------------- T7-31
def test_t7_31_bookmark_and_ai_title(client, db, material_saved, checker):
    mid = material_saved
    client.put(f"/api/materials/{mid}/bookmark", json={"bookmarked": True})
    use_gen(Stage3Gen([restructured_material("AI 새 제목")], meta=GMETA))
    j = restructure(client, mid).json()
    assert j["bookmarked"] is True and j["title"] == "AI 새 제목"
    d = detail(client, j["id"])
    assert d["bookmarked"] is True and d["title"] == "AI 새 제목"


def test_t7_31_renamed_title_kept_and_no_bookmark(client, db, material_saved, checker):
    mid = material_saved
    client.patch(f"/api/materials/{mid}", json={"title": "내가 붙인 이름"})
    use_gen(Stage3Gen([restructured_material("AI 새 제목")], meta=GMETA))
    j = restructure(client, mid).json()
    assert j["title"] == "내가 붙인 이름" and j["bookmarked"] is False
    d = detail(client, j["id"])
    assert d["title"] == "내가 붙인 이름" and d["material"]["title"] == "AI 새 제목"
    assert d["bookmarked"] is False


# ---------------------------------------------------------------- T7-32
def test_t7_32_prompt_structure(client, db, material_saved, checker):
    mid = material_saved
    _, easier = _fill_records(client, db, mid)
    d0 = db.get_material_detail(mid)
    prof = main._learner_for(d0)
    weak = db.list_open_weaknesses()
    rp = prompts.build_restructure_prompt(d0, prof, weak)
    gen = use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    j = restructure(client, mid).json()
    p = gen.prompts[0]
    assert p == rp.built.full_text
    blocks = {b.key: b.text for b in rp.built.blocks}
    assert list(blocks) == ["principles", "learner", "request", "output"]
    assert blocks["principles"] == prompts._principles_block(prof, None)
    assert blocks["learner"] == prompts._learner_block(prof, weak)
    assert blocks["output"] == prompts.OUTPUT_FORMAT_TEXT
    req = blocks["request"]
    assert req.startswith(prompts.RESTRUCTURE_REQUEST_HEAD)
    assert "학습자가 직접 고친 문단 (1개):\n- s2p1 내가 쓴 내적 설명이에요." in req
    assert "학습자가 물어본 것 (2개, 오래된 것부터):" in req
    assert req.index("«소프트맥스» → 확률로 바꾸는 함수") < req.index("«먼 단어» → 순서대로 읽어서예요")
    assert "[용어 뜻] «소프트맥스» → 확률로 바꾸는 함수" in req
    assert prompts.RESTRUCTURE_CITE_RULE in req  # 원본 참고문헌 1편
    # 지금 자료 JSON: 고친 글(더 쉽게·직접 편집) 반영, quiz·references 없음
    cur = json.loads(req.split("지금 자료(JSON, 고친 문단 반영, 퀴즈·참고문헌 제외):\n")[1].split("\n")[0])
    assert "quiz" not in cur and "references" not in cur
    texts = {pp["id"]: pp["text"] for s in cur["sections"] for pp in s["paragraphs"]}
    assert texts["s1p2"] == easier and texts["s2p1"] == "내가 쓴 내적 설명이에요."
    with db.connect() as conn:
        saved = conn.execute("SELECT prompt_text FROM materials WHERE id=?", (j["id"],)).fetchone()[0]
    assert saved == p


def test_t7_32_no_papers_line_when_no_references(client, db, checker):
    d = s3_material_dict()
    d["references"] = []
    d["sections"][0]["paragraphs"][0]["text"] = "RNN은 단어를 순서대로 처리해요."
    prof = LearnerProfile(**S3_PROFILE_KW)
    db.save_profile(prof)
    req = MaterialRequest(topic=S3_TOPIC)
    mid, _ = db.save_material(req, prof, Material.model_validate(d), GMETA,
                              prompts.build_prompt(req, prof, [], papers=None))
    gen = use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    j = restructure(client, mid).json()
    assert prompts.NO_PAPERS_LINE in gen.prompts[0] and prompts.RESTRUCTURE_CITE_RULE not in gen.prompts[0]
    assert "학습자가 직접 고친 문단 (" not in gen.prompts[0] and "학습자가 물어본 것 (" not in gen.prompts[0]
    # 참고문헌이 없으면 [1]·[3] 모두 지워짐
    assert detail(client, j["id"])["material"]["references"] == []
    assert j["removed_citations"] == 2


# ---------------------------------------------------------------- T7-33
def test_t7_33_question_limit_40(client, db, material_saved, checker):
    mid = material_saved
    for i in range(50):
        insert_question(db, mid, tag="why", selected_text=f"q{i:02d}", created_at=f"2026-12-03T10:{i:02d}:00")
    gen = use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    j = restructure(client, mid).json()
    assert j["used_questions"] == 40 and j["dropped_questions"] == 10
    p = gen.prompts[0]
    assert "학습자가 물어본 것 (40개, 오래된 것부터):" in p
    assert "«q09»" not in p and "«q10»" in p and p.index("«q10»") < p.index("«q49»")


def test_t7_33_char_limit_drops_oldest(db, material_saved, monkeypatch):
    mid = material_saved
    for i in range(10):
        insert_question(db, mid, tag="why", selected_text=f"q{i:02d}", answer="답" * 50,
                        created_at=f"2026-12-03T10:{i:02d}:00")
    d = db.get_material_detail(mid)
    prof = main._learner_for(d)
    # 최근 4개만 들어갈 길이로 상한을 맞춘다
    chosen4 = list(reversed(d.questions[:4]))
    limit = len(prompts._restructure_request(d, chosen4))
    monkeypatch.setattr(prompts, "RESTRUCTURE_INPUT_MAX_CHARS", limit)
    rp = prompts.build_restructure_prompt(d, prof, [])
    assert rp.used_questions == 4 and rp.dropped_questions == 6
    req = rp.built.blocks[2].text
    assert len(req) <= limit
    assert "«q05»" not in req and all(f"«q0{i}»" in req for i in range(6, 10))


def test_t7_33_too_long_413(client, db, material_saved, checker, monkeypatch):
    mid = material_saved
    monkeypatch.setattr(prompts, "RESTRUCTURE_INPUT_MAX_CHARS", 100)
    gen = use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    r = restructure(client, mid)
    assert r.status_code == 413 and r.json()["detail"]["code"] == "INPUT_TOO_LONG"
    assert gen.calls == [] and main._restructuring == set()
    assert client.get(f"/api/materials/{mid}").status_code == 200


# ---------------------------------------------------------------- T7-34
def test_t7_34_no_paper_search_and_citations(client, db, material_saved, checker):
    mid = material_saved

    class Boom(FakeFinder):
        def find(self, *a):
            raise AssertionError("재구성은 논문을 다시 찾지 않음")

    finder = use_finder(Boom())
    refs = detail(client, mid)["material"]["references"]
    use_gen(Stage3Gen([restructured_material(first_text="RNN은 순서대로 읽어요 [1] [3].")], meta=GMETA))
    j = restructure(client, mid).json()
    assert finder.calls == []
    d = detail(client, j["id"])
    assert d["material"]["references"] == refs == s3_material_dict()["references"]
    assert para(d, "s1p1") == "RNN은 순서대로 읽어요 [1]."
    assert j["removed_citations"] == 1


# ---------------------------------------------------------------- T7-35
def test_t7_35_gemini_503_then_groq(client, db, material_saved, checker, fake_sleep):
    mid = material_saved
    server = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE")], groq=[groq_ok(restructured_material())])
    gen = use_gen(RealGen(server, fake_sleep))
    r = restructure(client, mid)
    assert r.status_code == 200, r.text
    assert server.count("gemini") == 4 and server.count("groq") == 1
    assert fake_sleep.calls == [2, 4, 8]
    j = r.json()
    assert j["llm"]["fallback"] is True and j["llm"]["model"] == TEST_GROQ_MODEL
    d = detail(client, j["id"])
    assert d["llm"]["fallback"] is True and d["llm"]["model"] == TEST_GROQ_MODEL
    item = client.get("/api/materials").json()["items"][0]
    assert item["llm_fallback"] is True and item["llm_model"] == TEST_GROQ_MODEL  # S5 카드 "대체 모델" 뱃지 재료
    rs = settings_for("restructure")
    assert gen.settings_seen[0].gemini_timeout_sec == rs.gemini_timeout_sec
    assert server.requests["gemini"][0].extensions["timeout"]["read"] == rs.gemini_timeout_sec


@pytest.mark.parametrize("case", ["503", "502", "500"])
def test_t7_35_failures_keep_original(client, db, material_saved, checker, case):
    mid = material_saved
    _fill_records(client, db, mid)
    before = _counts(db)
    before_detail = detail(client, mid)
    if case == "503":
        use_gen(Stage3Gen(exc=llm.LLMUnavailableError(
            LLMMeta(fallback_reason="gemini_timeout", secondary_failure_reason="groq_timeout"))))
    elif case == "502":
        use_gen(Stage3Gen(exc=llm.LLMInvalidOutputError(LLMMeta(), "{}")))
    else:
        use_gen(Stage3Gen([restructured_material()], meta=GMETA))
        # 새 행 INSERT 뒤 원본 DELETE에서 실패 → 한 트랜잭션이라 새 행도 롤백돼야 함
        with db.connect() as conn:
            conn.execute("CREATE TRIGGER t_fail BEFORE DELETE ON materials "
                         "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    r = restructure(client, mid, job_id="job-restr-fail1")
    assert r.status_code == int(case), r.text
    msg = r.json()["detail"]["message"]
    assert "지금 자료는 그대로 있어요" in msg
    assert _counts(db) == before
    assert detail(client, mid) == before_detail
    assert main._restructuring == set()


# ---------------------------------------------------------------- T7-36
def test_t7_36_progress(client, store, material_saved, checker, fake_sleep):
    mid = material_saved
    server = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE")], groq=[groq_ok(restructured_material())])
    use_gen(RealGen(server, fake_sleep))
    jid = "job-restr-progress"
    j = restructure(client, mid, job_id=jid).json()
    hist = store.history(jid)
    assert all(h.kind == "restructure" for h in hist)
    stages = [h.stage for h in hist]
    for s in ("starting", "calling", "waiting_retry", "fallback", "checking_quiz", "saving"):
        assert s in stages, s
    assert stages.index("calling") < stages.index("checking_quiz") < stages.index("saving")
    assert hist[-1].state == "done" and hist[-1].material_id == j["id"]
    g = client.get(f"/api/jobs/{jid}").json()
    assert g["kind"] == "restructure" and g["material_id"] == j["id"]


# ---------------------------------------------------------------- T7-37
def test_t7_37_concurrent_restructure_409(material_saved, checker):
    mid = material_saved
    started, release = threading.Event(), threading.Event()

    class Blocking(Stage3Gen):
        def __call__(self, *a, **k):
            started.set()
            assert release.wait(10)
            return super().__call__(*a, **k)

    use_gen(Blocking([restructured_material()], meta=GMETA))
    results = []
    t = threading.Thread(target=lambda: results.append(TestClient(main.app).post(
        f"/api/materials/{mid}/restructure", json={})))
    t.start()
    try:
        assert started.wait(10)
        r2 = TestClient(main.app).post(f"/api/materials/{mid}/restructure", json={})
        assert r2.status_code == 409 and r2.json()["detail"]["code"] == "RESTRUCTURE_RUNNING"
        assert r2.json()["detail"]["message"] == main.MSG_RESTRUCTURE_RUNNING
    finally:
        release.set()
        t.join(15)
    assert results and results[0].status_code == 200
    assert main._restructuring == set()


def test_t7_37_lock_released_after_failure(client, db, material_saved, checker):
    mid = material_saved
    use_gen(Stage3Gen(exc=llm.LLMInvalidOutputError(LLMMeta(), "{}")))
    assert restructure(client, mid).status_code == 502
    assert main._restructuring == set()
    use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    assert restructure(client, mid).status_code == 200


def test_t7_37_extra_replaced_false_and_changed_during(client, db, material_saved, checker):
    mid = material_saved

    class DeleteMidway(Stage3Gen):
        def __call__(self, *a, **k):
            db.delete_material(mid)
            return super().__call__(*a, **k)

    use_gen(DeleteMidway([restructured_material()], meta=GMETA))
    j = restructure(client, mid).json()
    assert j["replaced"] is False and client.get(f"/api/materials/{j['id']}").status_code == 200

    mid2 = j["id"]

    class TouchMidway(Stage3Gen):
        def __call__(self, *a, **k):
            with db.connect() as c:
                c.execute("UPDATE materials SET updated_at='2099-01-01T00:00:00' WHERE id=?", (mid2,))
            return super().__call__(*a, **k)

    use_gen(TouchMidway([restructured_material()], meta=GMETA))
    j2 = restructure(client, mid2).json()
    assert j2["replaced"] is True and j2["changed_during"] is True


def test_t7_37_not_found(client, checker):
    use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    r = restructure(client, 999)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------- T7-38
def test_t7_38_quiz_check_saved(client, db, material_saved, checker):
    mid = material_saved
    use_gen(Stage3Gen([restructured_material()], meta=GMETA))
    j = restructure(client, mid).json()
    assert checker.calls == 1
    assert j["llm"]["quiz_check"]["status"] == "checked"
    assert detail(client, j["id"])["llm"]["quiz_check"]["status"] == "checked"
