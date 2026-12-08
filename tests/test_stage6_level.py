"""6단계 완료 기준 T6-1~T6-13 (수준·목적을 S2 요청으로 옮기기). LLM·논문은 가짜, DB는 임시 파일.

이미 기존 테스트가 다루는 항목:
- T6-10 일부: test_api_profile.py::test_put_replaces_whole_profile (level·goal 없이 PUT → 유지)
- T6-14: test_demo.py::test_dm5_level_first_then_recent (요청 level로 캐시 고르기 + last_choice 갱신)
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import llm, main, prompts
from app.schemas import LearnerProfile, LLMMeta
from tests.conftest import (S3_PROFILE_KW, FakeFinder, Stage3Gen, count_rows, fake_ok_info, use_finder,
                            use_gen)

GMETA = LLMMeta(provider="gemini", model="gemini-test-model")
# 현재 DB 프로필은 심화·실무 → 요청(입문·시험)과 일부러 다르게
PROFILE_ADV = {"role": "student", "major": "컴퓨터공학과 3학년", "level": "advanced", "goal": "work",
               "preferred_format": "diagram", "daily_minutes": 30}


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def adv_profile(client):
    r = client.put("/api/profile", json=PROFILE_ADV)
    assert r.status_code == 200
    return r.json()


def _learner(resp_json) -> str:
    return next(b["text"] for b in resp_json["blocks"] if b["key"] == "learner")


def _prompt_text(db, mid) -> str:
    with db.connect() as conn:
        return conn.execute("SELECT prompt_text FROM materials WHERE id = ?", (mid,)).fetchone()[0]


def _profile_row(db):
    with db.connect() as conn:
        r = conn.execute("SELECT level, goal, updated_at FROM profile WHERE id = 1").fetchone()
    return tuple(r)


# ---------------------------------------------------------------- T6-1
@pytest.mark.parametrize("path", ["/api/prompt/preview", "/api/materials"])
def test_t6_1_level_missing_422(client, adv_profile, path):
    use_gen(Stage3Gen(exc=AssertionError("생성기가 불리면 안 됨")))
    r = client.post(path, json={"topic": "트랜스포머"})
    assert r.status_code == 422
    assert any(d["loc"][-1] == "level" for d in r.json()["detail"])


@pytest.mark.parametrize("path", ["/api/prompt/preview", "/api/materials"])
@pytest.mark.parametrize("bad,field", [({"level": "expert"}, "level"),
                                       ({"level": "beginner", "goal": "fun"}, "goal")])
def test_t6_1_bad_level_goal_422(client, adv_profile, path, bad, field):
    use_gen(Stage3Gen(exc=AssertionError("생성기가 불리면 안 됨")))
    r = client.post(path, json={"topic": "트랜스포머", **bad})
    assert r.status_code == 422
    assert any(d["loc"][-1] == field for d in r.json()["detail"])


def test_t6_1_no_profile_missing_level_is_422_not_409(client):
    # D6-2: 본문 검증이 먼저 → 프로필이 없어도 level 빠짐은 422
    assert client.post("/api/prompt/preview", json={"topic": "x"}).status_code == 422
    r = client.post("/api/prompt/preview", json={"topic": "x", "level": "beginner"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROFILE_REQUIRED"


# ---------------------------------------------------------------- T6-2
def test_t6_2_goal_default_general(client, adv_profile):
    r = client.post("/api/prompt/preview", json={"topic": "트랜스포머", "level": "beginner"})
    assert r.status_code == 200
    learner = _learner(r.json())
    assert "목적: 교양" in learner and "목적: 실무" not in learner


# ---------------------------------------------------------------- T6-3
def test_t6_3_request_level_overrides_profile(client, adv_profile):
    r = client.post("/api/prompt/preview", json={"topic": "트랜스포머", "level": "beginner", "goal": "exam"})
    learner = _learner(r.json())
    assert "수준: 입문" in learner
    assert f"수준 규칙: {prompts.LEVEL_RULES['beginner']}" in learner
    assert "심화" not in learner
    assert "목적: 시험" in learner


# ---------------------------------------------------------------- T6-4, T6-6
def test_t6_4_and_6_saved_level_and_last_choice(client, db, adv_profile, material_text):
    before = _profile_row(db)
    use_gen(Stage3Gen([material_text], meta=GMETA))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "beginner", "goal": "exam"})
    assert r.status_code == 200, r.text
    d = client.get(f"/api/materials/{r.json()['id']}").json()
    assert d["level"] == "beginner"
    assert d["profile"]["level"] == "beginner" and d["profile"]["goal"] == "exam"
    # T6-6: last_choice = 요청 값, profile.updated_at 불변
    g = client.get("/api/profile").json()
    assert g["last_choice"] == {"level": "beginner", "goal": "exam"}
    assert g["updated_at"] == before[2]
    assert _profile_row(db) == ("beginner", "exam", before[2])
    # 나머지 프로필 칸은 그대로
    assert g["profile"]["major"] == PROFILE_ADV["major"]


# ---------------------------------------------------------------- T6-5
@pytest.mark.parametrize("include_papers", [False, True])
def test_t6_5_preview_equals_saved_prompt(client, db, adv_profile, material_text, include_papers):
    use_finder(FakeFinder(fake_ok_info(2)))
    gen = use_gen(Stage3Gen([material_text], meta=GMETA))
    body = {"topic": "트랜스포머", "scope": "셀프 어텐션", "level": "beginner", "goal": "exam",
            "include_papers": include_papers}
    p = client.post("/api/prompt/preview", json=body).json()["prompt"]
    r = client.post("/api/materials", json=body)
    assert r.status_code == 200, r.text
    assert gen.prompts == [p]
    assert _prompt_text(db, r.json()["id"]) == p
    assert ("Abstract number 1" in p) is include_papers


# ---------------------------------------------------------------- T6-7
def test_t6_7_preview_does_not_change_profile(client, db, adv_profile, material_text):
    # 자료가 1개 있어야 last_choice.level이 보임
    use_gen(Stage3Gen([material_text], meta=GMETA))
    client.post("/api/materials", json={"topic": "A", "level": "intermediate", "goal": "work"})
    before_row = _profile_row(db)
    before = client.get("/api/profile").json()
    r = client.post("/api/prompt/preview", json={"topic": "B", "level": "beginner", "goal": "exam"})
    assert r.status_code == 200
    after = client.get("/api/profile").json()
    assert after["last_choice"] == before["last_choice"] == {"level": "intermediate", "goal": "work"}
    assert after["profile"] == before["profile"]
    assert _profile_row(db) == before_row


# ---------------------------------------------------------------- T6-8
@pytest.mark.parametrize("case", ["503", "502", "500"])
def test_t6_8_failed_generation_keeps_profile(client, db, adv_profile, material_text, case):
    before = _profile_row(db)
    if case == "503":
        use_gen(Stage3Gen(exc=llm.LLMUnavailableError(
            LLMMeta(fallback_reason="gemini_timeout", secondary_failure_reason="groq_timeout"))))
    elif case == "502":
        use_gen(Stage3Gen(exc=llm.LLMInvalidOutputError(LLMMeta(), "{}")))
    else:
        use_gen(Stage3Gen([material_text], meta=GMETA))
        # 자료 INSERT 뒤 profile UPDATE 단계에서 실패 → 한 트랜잭션이라 둘 다 롤백돼야 함
        with db.connect() as conn:
            conn.execute("CREATE TRIGGER t_fail AFTER UPDATE ON profile "
                         "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    r = client.post("/api/materials", json={"topic": "트랜스포머", "level": "beginner", "goal": "exam"})
    assert r.status_code == int(case), r.text
    assert _profile_row(db) == before
    assert count_rows(db, "materials") == 0


# ---------------------------------------------------------------- T6-9
def test_t6_9_first_put_without_level_goal(client, db):
    r = client.put("/api/profile", json={"role": "student", "major": "경영학과 2학년"})
    assert r.status_code == 200
    j = r.json()
    assert j["last_choice"] == {"level": None, "goal": "general"}
    assert j["profile"]["goal"] == "general"
    # 자리값(D6-5)
    assert _profile_row(db)[:2] == ("intermediate", "general")


# ---------------------------------------------------------------- T6-10
def test_t6_10_put_keeps_or_sets_level(client, db, adv_profile):
    r = client.put("/api/profile", json={"role": "worker", "major": "개발"})
    assert (r.json()["profile"]["level"], r.json()["profile"]["goal"]) == ("advanced", "work")
    r = client.put("/api/profile", json={"role": "worker", "major": "개발", "level": "beginner"})
    assert (r.json()["profile"]["level"], r.json()["profile"]["goal"]) == ("beginner", "work")


# ---------------------------------------------------------------- T6-11
def test_t6_11_ask_rewrite_use_material_level(client, db, adv_profile, material_text):
    use_gen(Stage3Gen([material_text], meta=GMETA))
    a = client.post("/api/materials", json={"topic": "A", "level": "beginner"}).json()["id"]
    b = client.post("/api/materials", json={"topic": "B", "level": "advanced"}).json()["id"]
    assert client.get("/api/profile").json()["profile"]["level"] == "advanced"
    assert client.get(f"/api/materials/{b}").json()["level"] == "advanced"
    # 프롬프트만 확인: 가짜 생성기는 프롬프트를 기록하고 503을 던진다
    gen = use_gen(Stage3Gen(exc=llm.LLMUnavailableError(LLMMeta(fallback_reason="gemini_timeout"))))
    client.post(f"/api/materials/{a}/ask", json={"paragraph_id": "s1p1", "selected_text": "토큰", "tag": "why"})
    client.post(f"/api/materials/{a}/rewrite", json={"paragraph_id": "s1p1"})
    assert len(gen.prompts) == 2
    for p in gen.prompts:
        assert "수준: 입문" in p and "수준: 심화" not in p


# ---------------------------------------------------------------- T6-12
def test_t6_12_old_material_prompts_unchanged(client, db, material_saved):
    """예전 방식 자료(profile_json.level == materials.level): 6단계 전(_learner_for = 스냅샷 그대로)과 같다."""
    mid = material_saved
    # 현재 프로필은 심화로 바꿔도 영향 없어야 함
    client.put("/api/profile", json=PROFILE_ADV)
    snap = LearnerProfile(**S3_PROFILE_KW)
    detail = db.get_material_detail(mid)
    assert detail.level == detail.profile.level == "beginner"
    terms = [t.term for t in detail.material.terms]
    ctx = main._find_paragraph(detail, "s1p2")
    exp_ask = prompts.build_ask_prompt("why", "소프트맥스", ctx, detail.topic, terms, snap).full_text
    exp_rw = prompts.build_rewrite_prompt("", ctx, detail.topic, terms, snap).full_text
    gen = use_gen(Stage3Gen(exc=llm.LLMUnavailableError(LLMMeta(fallback_reason="gemini_timeout"))))
    client.post(f"/api/materials/{mid}/ask", json={"paragraph_id": "s1p2", "selected_text": "소프트맥스",
                                                   "tag": "why"})
    client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2"})
    assert gen.prompts == [exp_ask, exp_rw]


# ---------------------------------------------------------------- T6-13
@pytest.mark.parametrize("level", ["beginner", "advanced"])
def test_t6_13_finder_called_with_request_level(client, adv_profile, material_text, level):
    finder = use_finder(FakeFinder())
    use_gen(Stage3Gen([material_text], meta=GMETA))
    body = {"topic": "트랜스포머", "scope": "어텐션", "level": level, "include_papers": True}
    client.post("/api/prompt/preview", json=body)
    assert client.post("/api/materials", json=body).status_code == 200
    assert finder.calls == [("트랜스포머", "어텐션", level)] * 2
