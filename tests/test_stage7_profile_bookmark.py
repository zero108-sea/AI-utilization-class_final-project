"""7단계 완료 기준 T7-1~T7-7(나이·성별, 마이그레이션), T7-15(북마크). LLM은 가짜, DB는 임시 파일."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import llm, main, prompts
from app.db import MIGRATIONS, SCHEMA_SQL, Database
from app.schemas import LearnerProfile, LLMMeta, Material, MaterialRequest
from tests.conftest import S3_PROFILE_KW, S3_TOPIC, Stage3Gen, insert_question, s3_material_dict, use_gen
from tests.stage7_helpers import GMETA

BASE = {"role": "student", "major": "CS", "preferred_format": "diagram", "daily_minutes": 30}
OLD_SQL = SCHEMA_SQL.split("CREATE TABLE IF NOT EXISTS highlights")[0]


@pytest.fixture
def client():
    return TestClient(main.app)


# ---------------------------------------------------------------- T7-1 마이그레이션
def _cols(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def test_t7_1_migration_from_v1(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SQL)
    conn.execute("PRAGMA user_version = 1")
    assert "age" not in _cols(conn, "profile") and "kind" not in _cols(conn, "paragraph_edits")
    conn.execute("""INSERT INTO profile (id, role, major, level, goal, preferred_format, daily_minutes,
                    created_at, updated_at) VALUES (1,'student','CS','beginner','exam','diagram',30,'t','t')""")
    conn.execute("""INSERT INTO materials (title, topic, scope, length, level, include_papers, profile_json,
                    material_json, material_version, llm_provider, llm_model, llm_fallback, llm_meta_json,
                    prompt_text, prompt_blocks_json, created_at, updated_at)
                    VALUES ('T','topic','','normal','beginner',0,'{}','{}',2,'gemini','m',0,'{}','p','[]','t','t')""")
    conn.execute("""INSERT INTO paragraph_edits (material_id, paragraph_id, original_text, new_text, created_at)
                    VALUES (1,'s1p1','a','b','t')""")
    conn.commit()
    conn.close()

    Database(path)
    Database(path)  # 두 번 열어도 오류 없음(멱등)

    c = sqlite3.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 2
    assert _cols(c, "profile")[-2:] == ["age", "gender"]
    assert _cols(c, "materials")[-2:] == ["bookmarked", "restructured_from"]
    assert _cols(c, "paragraph_edits")[-2:] == ["kind", "question_id"]
    assert c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='highlights'").fetchone()
    assert c.execute("SELECT role, major, level, age, gender FROM profile").fetchone() == \
        ("student", "CS", "beginner", None, None)
    assert c.execute("SELECT title, material_version, bookmarked, restructured_from FROM materials").fetchone() == \
        ("T", 2, 0, None)
    assert c.execute("SELECT original_text, new_text, kind, question_id FROM paragraph_edits").fetchone() == \
        ("a", "b", "easier", None)
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # 새 DB와 칸 순서가 같다
    fresh = sqlite3.connect(tmp_path / "new.db")
    Database(tmp_path / "new.db")
    for t in ("profile", "materials", "paragraph_edits", "highlights"):
        assert _cols(fresh, t) == _cols(c, t), t
    c.close()
    fresh.close()


def test_t7_1_migration_failure_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SQL)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    from app import db as dbmod
    # 4번째 문장이 실패(이미 있는 칸 이름 title) → 앞 3개도 롤백
    monkeypatch.setattr(dbmod, "MIGRATIONS", MIGRATIONS[:3] + [("materials", "zz", "title TEXT")])
    with pytest.raises(sqlite3.OperationalError):
        Database(path)
    c = sqlite3.connect(path)
    assert "age" not in _cols(c, "profile")
    assert c.execute("PRAGMA user_version").fetchone()[0] == 1
    c.close()


# ---------------------------------------------------------------- T7-2, T7-3
def test_t7_2_age_gender_keep_and_clear(client):
    r = client.put("/api/profile", json={**BASE, "age": 23, "gender": "female"})
    assert r.status_code == 200
    g = client.get("/api/profile").json()
    assert (g["profile"]["age"], g["profile"]["gender"]) == (23, "female")
    assert g["labels"]["gender"] == {"female": "여성", "male": "남성", "other": "기타"}
    # 키 없음 → 유지
    p = client.put("/api/profile", json=BASE).json()["profile"]
    assert (p["age"], p["gender"]) == (23, "female")
    # null → 지움 (하나씩)
    p = client.put("/api/profile", json={**BASE, "age": None}).json()["profile"]
    assert (p["age"], p["gender"]) == (None, "female")
    p = client.put("/api/profile", json={**BASE, "gender": None}).json()["profile"]
    assert (p["age"], p["gender"]) == (None, None)


@pytest.mark.parametrize("bad", [{"age": 9}, {"age": 101}, {"age": "스물"}, {"age": 1.5},
                                 {"gender": "unknown"}])
def test_t7_3_age_gender_422(client, bad):
    client.put("/api/profile", json={**BASE, "age": 30, "gender": "male"})
    r = client.put("/api/profile", json={**BASE, **bad})
    assert r.status_code == 422
    assert any(d["loc"][-1] == next(iter(bad)) for d in r.json()["detail"])
    p = client.get("/api/profile").json()["profile"]
    assert (p["age"], p["gender"]) == (30, "male")  # 실패한 요청은 저장 안 됨


@pytest.mark.parametrize("age", [10, 100])
def test_t7_3_age_bounds_ok(client, age):
    assert client.put("/api/profile", json={**BASE, "age": age}).status_code == 200


# ---------------------------------------------------------------- T7-4 ~ T7-6
BODY = {"topic": "트랜스포머", "level": "beginner"}


def test_t7_4_no_age_gender_prompt_unchanged(client):
    client.put("/api/profile", json=BASE)
    p0 = client.post("/api/prompt/preview", json=BODY).json()["prompt"]
    for s in ("나이", "성별", "나이·성별 반영", prompts.AGE_GENDER_RULE):
        assert s not in p0
    # 직접 조립한 6단계 프로필(age·gender 칸 없음과 같음)과 글자까지 같음
    prof = LearnerProfile(role="student", major="CS", level="beginner", goal="general")
    exp = prompts.build_prompt(MaterialRequest(topic="트랜스포머"), prof, [], papers=None).full_text
    assert p0 == exp


def test_t7_5_age_gender_lines_and_preview_equals_generation(client, db, material_text):
    client.put("/api/profile", json=BASE)
    p0 = client.post("/api/prompt/preview", json=BODY).json()["prompt"]
    client.put("/api/profile", json={**BASE, "age": 23, "gender": "male"})
    p1 = client.post("/api/prompt/preview", json=BODY).json()["prompt"]
    assert "전공·직무: CS\n나이: 23세\n성별: 남성\n수준: 입문" in p1
    assert f"\n나이·성별 반영: {prompts.AGE_GENDER_RULE}" in p1
    # 새 줄 세 개를 빼면 7단계 전과 같음
    stripped = p1.replace("나이: 23세\n성별: 남성\n", "").replace(f"\n나이·성별 반영: {prompts.AGE_GENDER_RULE}", "")
    assert stripped == p0
    gen = use_gen(Stage3Gen([material_text], meta=GMETA))
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 200
    with db.connect() as conn:
        saved = conn.execute("SELECT prompt_text FROM materials WHERE id=?", (r.json()["id"],)).fetchone()[0]
    assert gen.prompts == [p1] and saved == p1
    # 스냅샷에도 나이·성별
    assert client.get(f"/api/materials/{r.json()['id']}").json()["profile"]["age"] == 23


def test_t7_6_age_only(client):
    client.put("/api/profile", json={**BASE, "age": 40})
    p = client.post("/api/prompt/preview", json=BODY).json()["prompt"]
    assert "나이: 40세" in p and "성별:" not in p
    assert f"나이·성별 반영: {prompts.AGE_GENDER_RULE}" in p


def test_t7_6_gender_only(client):
    client.put("/api/profile", json={**BASE, "gender": "other"})
    p = client.post("/api/prompt/preview", json=BODY).json()["prompt"]
    assert "나이:" not in p and "성별: 기타" in p and "나이·성별 반영" in p


# ---------------------------------------------------------------- T7-7
def _save_with_snapshot(db, **snap_extra) -> int:
    profile = LearnerProfile(**S3_PROFILE_KW, **snap_extra)
    req = MaterialRequest(topic=S3_TOPIC)
    material = Material.model_validate(s3_material_dict())
    built = prompts.build_prompt(req, profile, [], papers=None)
    mid, _ = db.save_material(req, profile, material, GMETA, built)
    return mid


def _short_prompts(client, db, mid) -> list[str]:
    qid = insert_question(db, mid, paragraph_id="s1p2", selected_text="소프트맥스", tag="term", answer="확률 함수")
    gen = use_gen(Stage3Gen(exc=llm.LLMUnavailableError(LLMMeta(fallback_reason="gemini_timeout"))))
    client.post(f"/api/materials/{mid}/ask", json={"paragraph_id": "s1p2", "selected_text": "토큰", "tag": "why"})
    client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2"})
    client.post(f"/api/materials/{mid}/apply-term", json={"question_id": qid})
    assert len(gen.prompts) == 3
    return gen.prompts


def test_t7_7_short_prompts_snapshot_age(client, db):
    client.put("/api/profile", json={**BASE, "age": 50, "gender": "male"})
    mid = _save_with_snapshot(db, age=23, gender="female")
    for p in _short_prompts(client, db, mid):
        assert f"나이: 23세 ({prompts.SHORT_AGE_NOTE})" in p
        assert "나이: 23세 (비유·예시를 고를 때만 참고)" in p
        assert "50세" not in p
        assert "성별" not in p and "여성" not in p


def test_t7_7_short_prompts_no_snapshot_age(client, db):
    mid = _save_with_snapshot(db)  # 스냅샷에 나이 없음
    client.put("/api/profile", json={**BASE, "age": 50, "gender": "male"})  # 현재 프로필에는 있음
    for p in _short_prompts(client, db, mid):
        assert "나이:" not in p and "성별" not in p


# ---------------------------------------------------------------- T7-15 북마크
def test_t7_15_bookmark(client, db, material_saved):
    mid = material_saved
    mid2 = _save_with_snapshot(db)  # 더 최근 자료 → 목록 맨 앞
    order = [x["id"] for x in client.get("/api/materials").json()["items"]]
    assert order == [mid2, mid]
    before = client.get(f"/api/materials/{mid}").json()["updated_at"]
    for _ in range(2):  # 두 번 보내도 같음(멱등)
        r = client.put(f"/api/materials/{mid}/bookmark", json={"bookmarked": True})
        assert r.status_code == 200 and r.json() == {"id": mid, "bookmarked": True}
    d = client.get(f"/api/materials/{mid}").json()
    assert d["bookmarked"] is True and d["updated_at"] == before
    items = client.get("/api/materials").json()["items"]
    assert [x["id"] for x in items] == order  # 순서 불변
    assert {x["id"]: x["bookmarked"] for x in items} == {mid: True, mid2: False}
    assert client.put(f"/api/materials/{mid}/bookmark", json={"bookmarked": False}).json()["bookmarked"] is False
    assert client.get(f"/api/materials/{mid}").json()["bookmarked"] is False


@pytest.mark.parametrize("body", [{"bookmarked": "yes"}, {}, {"bookmarked": 1}])
def test_t7_15_bookmark_422(client, material_saved, body):
    assert client.put(f"/api/materials/{material_saved}/bookmark", json=body).status_code == 422


def test_t7_15_bookmark_404(client):
    r = client.put("/api/materials/999/bookmark", json={"bookmarked": True})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"
