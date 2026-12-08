"""T-DB1~T-DB8: SQLite 저장소 (app/db.py). 모두 tmp_path 임시 DB."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import pytest

from app import prompts
from app.db import Database
from app.schemas import LearnerProfile, LLMMeta, Material, MaterialRequest, parse_material
from tests.conftest import (
    FakeClock,
    insert_edit,
    insert_question,
    insert_quiz,
    insert_weakness,
)

# 7단계 4.2: highlights 테이블 추가
TABLES = {"profile", "materials", "weaknesses", "paragraph_edits", "questions", "quiz_results", "highlights"}


def save(db, material_text, *, topic="트랜스포머", profile=None, meta=None):
    profile = profile or prompts.SAMPLE_PROFILE
    req = MaterialRequest(topic=topic, scope="셀프 어텐션")
    material = parse_material(material_text)
    meta = meta or LLMMeta(provider="gemini", model="gemini-test-model")
    built = prompts.build_prompt(req, profile, [], papers=None)
    mid, created = db.save_material(req, profile, material, meta, built)
    return mid, created, material, built


def row(db, sql, *args):
    with db.connect() as conn:
        return conn.execute(sql, args).fetchone()


# T-DB1
def test_schema_created_and_reopen_keeps_data(db_path, material_text):
    db = Database(db_path)
    with db.connect() as conn:
        names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert TABLES <= names
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2  # 7단계: SCHEMA_VERSION 1 → 2
    mid, *_ = save(db, material_text)
    db2 = Database(db_path)  # 두 번 만들어도 오류 없음
    assert [m.id for m in db2.list_materials()] == [mid]


def test_db_creates_parent_folder(tmp_path):
    p = tmp_path / "new" / "sub" / "x.db"
    Database(p)
    assert p.exists()


# T-DB2
def test_foreign_keys_on_each_connection(db):
    for _ in range(2):
        with db.connect() as conn:
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


# T-DB3
def test_save_profile_twice_single_row(db_path):
    db = Database(db_path, now=FakeClock(step=60))
    p1 = LearnerProfile(role="student", major="경영학과 2학년", level="beginner")
    p2 = LearnerProfile(role="worker", major="백엔드 개발자", level="advanced", goal="work",
                        preferred_format="text", daily_minutes=20)
    db.save_profile(p1)
    r1 = row(db, "SELECT * FROM profile")
    db.save_profile(p2)
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM profile").fetchone()[0] == 1
    r2 = row(db, "SELECT * FROM profile")
    assert r2["created_at"] == r1["created_at"]
    assert r2["updated_at"] > r1["updated_at"]
    got, _ = db.get_profile()
    assert got == p2


def test_get_profile_none_when_empty(db):
    assert db.get_profile() is None


# T-DB4
def test_save_material_roundtrip(db, material_text):
    profile = LearnerProfile(role="worker", major="백엔드 개발자", level="advanced")
    meta = LLMMeta(provider="groq", model="groq-test-model", fallback=True,
                   fallback_reason="gemini_unavailable_after_retries", retries=3)
    mid, created, material, built = save(db, material_text, profile=profile, meta=meta)
    r = row(db, "SELECT * FROM materials WHERE id = ?", mid)
    assert Material.model_validate_json(r["material_json"]) == material
    assert r["prompt_text"] == built.full_text
    assert r["llm_model"] == "groq-test-model"
    assert r["llm_provider"] == "groq"
    assert r["llm_fallback"] == 1
    assert r["level"] == "advanced"
    assert LearnerProfile.model_validate_json(r["profile_json"]) == profile
    assert r["title"] == material.title
    assert r["created_at"] == created
    assert len(json.loads(r["prompt_blocks_json"])) == 4
    assert LLMMeta.model_validate_json(r["llm_meta_json"]) == meta


# T-DB5
def test_delete_cascades_and_keeps_weaknesses(db, material_text):
    m1, *_ = save(db, material_text)
    m2, *_ = save(db, material_text)
    for mid in (m1, m2):
        insert_edit(db, mid, "s1p1", "원문", "고침")
        insert_question(db, mid)
        insert_quiz(db, mid, 1, [(0, True)])
    wid = insert_weakness(db, "Q·K·V", material_id=m1)
    assert db.delete_material(m1) is True
    for table in ("paragraph_edits", "questions", "quiz_results"):
        assert row(db, f"SELECT COUNT(*) FROM {table} WHERE material_id = ?", m1)[0] == 0
        assert row(db, f"SELECT COUNT(*) FROM {table} WHERE material_id = ?", m2)[0] == 1
    w = row(db, "SELECT * FROM weaknesses WHERE id = ?", wid)
    assert w is not None and w["material_id"] is None
    assert db.delete_material(m1) is False


# T-DB6
def test_apply_edits(db, material_text):
    mid, _, material, _ = save(db, material_text)
    orig_s1p2 = material.sections[0].paragraphs[1].text
    orig_s2p1 = material.sections[1].paragraphs[0].text
    insert_edit(db, mid, "s1p2", orig_s1p2, "첫 고침", created_at="2026-12-03T10:00:00")
    e2 = insert_edit(db, mid, "s1p2", "첫 고침", "두 번째 고침", created_at="2026-12-03T10:05:00")
    insert_edit(db, mid, "s2p1", orig_s2p1, "되돌린 고침", created_at="2026-12-03T10:06:00",
                reverted_at="2026-12-03T10:07:00")
    d = db.get_material_detail(mid)
    paras = {p.id: p.text for s in d.material.sections for p in s.paragraphs}
    assert paras["s1p2"] == "두 번째 고침"
    assert paras["s2p1"] == orig_s2p1
    assert set(d.edits) == {"s1p2"}
    assert d.edits["s1p2"].original_text == orig_s1p2
    assert d.edits["s1p2"].edit_count == 2
    assert d.edits["s1p2"].edit_id == e2
    # 원본 불변
    r = row(db, "SELECT material_json FROM materials WHERE id = ?", mid)
    assert Material.model_validate_json(r["material_json"]) == material


def test_apply_edits_static_does_not_mutate_input(material_text):
    material = parse_material(material_text)
    before = material.model_copy(deep=True)
    rows = [{"id": 1, "paragraph_id": "s1p1", "new_text": "새 글", "created_at": "2026-12-03T10:00:00"}]
    cur, edits = Database._apply_edits(material, rows)
    assert material == before
    assert cur.sections[0].paragraphs[0].text == "새 글"
    assert edits["s1p1"].original_text == before.sections[0].paragraphs[0].text


# T-DB7
def test_list_materials_aggregates(db, material_text):
    mid, *_ = save(db, material_text)
    for _ in range(3):
        insert_question(db, mid)
    insert_edit(db, mid, "s1p1", "a", "b")
    insert_edit(db, mid, "s1p1", "b", "c", created_at="2026-12-03T10:01:00")
    insert_edit(db, mid, "s2p1", "a", "b", reverted_at="2026-12-03T10:02:00")
    # T-DB7 (4단계 갱신): 픽스처 자료(material_ok.json)의 퀴즈는 2문항.
    # last_quiz는 "끝까지 푼(answered == 2) full 시도"만 센다(D4-4).
    insert_quiz(db, mid, 1, [(0, True), (1, False)], created_at="2026-12-03T11:00:00")
    insert_quiz(db, mid, 2, [(1, True)], mode="review", created_at="2026-12-03T12:00:00")
    insert_quiz(db, mid, 3, [(0, False)], created_at="2026-12-03T13:00:00")  # 중간에 멈춘 full
    [s] = db.list_materials()
    assert s.question_count == 3
    assert s.edit_count == 1
    assert s.last_quiz is not None
    assert (s.last_quiz.attempt_no, s.last_quiz.score, s.last_quiz.total) == (1, 1, 2)
    assert s.quiz_attempt_count == 3
    # 문항별 최신 답: 0 → 시도3 오답, 1 → 시도2 정답 → 복습 대상 1개
    assert s.review_count == 1


def test_list_materials_empty_aggregates(db, material_text):
    save(db, material_text)
    [s] = db.list_materials()
    assert (s.question_count, s.edit_count, s.last_quiz) == (0, 0, None)


# T-DB8
def test_ordering(db_path, material_text):
    db = Database(db_path, now=FakeClock(start=datetime(2026, 12, 1), step=3600))
    ids = [save(db, material_text, topic=f"주제{i}")[0] for i in range(3)]
    assert [m.id for m in db.list_materials()] == list(reversed(ids))

    insert_weakness(db, "A", updated_at="2026-12-01T10:00:00")
    insert_weakness(db, "B", updated_at="2026-12-03T10:00:00")
    insert_weakness(db, "C", updated_at="2026-12-02T10:00:00")
    insert_weakness(db, "D", updated_at="2026-12-09T10:00:00", resolved=True)
    assert [w.concept for w in db.list_open_weaknesses()] == ["B", "C", "A"]


def test_same_created_at_orders_by_id_desc(db_path, material_text):
    db = Database(db_path, now=lambda: datetime(2026, 12, 2, 10, 0, 0))
    ids = [save(db, material_text)[0] for _ in range(3)]
    assert [m.id for m in db.list_materials()] == sorted(ids, reverse=True)


def test_set_weakness_resolved_keeps_updated_at(db):
    wid = insert_weakness(db, "A", updated_at="2026-12-01T10:00:00")
    w = db.set_weakness_resolved(wid, True)
    assert w.resolved is True and w.updated_at == "2026-12-01T10:00:00"
    assert row(db, "SELECT resolved_at FROM weaknesses WHERE id=?", wid)[0] is not None
    assert db.set_weakness_resolved(9999, True) is None
    w = db.set_weakness_resolved(wid, False)
    assert w.resolved is False


def test_rename_keeps_material_json_title(db, material_text):
    mid, _, material, _ = save(db, material_text)
    s = db.rename_material(mid, "새 이름")
    assert s.title == "새 이름"
    assert db.get_material_detail(mid).material.title == material.title
    assert db.rename_material(9999, "x") is None


def test_check_constraint_rejects_bad_level(db):
    with pytest.raises(sqlite3.IntegrityError):
        with db.connect() as conn:
            conn.execute("""INSERT INTO profile (id, role, major, level, created_at, updated_at)
                            VALUES (1, 'student', 'x', 'expert', 't', 't')""")


def test_isolation_never_points_at_real_db(db, tmp_path):
    """conftest autouse 픽스처: DB_PATH·get_db 모두 임시 경로."""
    from app import main
    from app.config import get_settings
    from tests.conftest import REAL_DB_PATH
    assert get_settings().db_path == tmp_path / "unused.db"
    assert get_settings().db_path != REAL_DB_PATH
    assert main.app.dependency_overrides[main.get_db]() is db
    assert main.get_db() is db
    assert db.path != REAL_DB_PATH


# ===========================================================================
# 3단계: T-DB9~T-DB16 (질문·약점·고친 문단)
# ===========================================================================
from tests.conftest import S3_ORIG  # noqa: E402

META_Q = LLMMeta(provider="groq", model="groq-test-model", elapsed_ms=1500)


def ask(db, mid, concept, *, key=None, pid="s1p2", tag="why", meta=META_Q):
    from app.concepts import normalize_key
    return db.add_question(mid, pid, "고른 글이에요", tag, "답이에요", concept,
                           key or normalize_key(concept), meta, "PROMPT")


def wrows(db):
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM weaknesses ORDER BY id")]


def mat_row(db, mid):
    return row(db, "SELECT updated_at, material_json FROM materials WHERE id=?", mid)


# T-DB9
def test_add_question_new_concept(db, material_saved):
    mid = material_saved
    before = mat_row(db, mid)
    rec, w, status = ask(db, mid, "장기 의존성")
    assert status == "created"
    ws = wrows(db)
    assert len(ws) == 1
    assert (ws[0]["source"], ws[0]["count"], ws[0]["resolved"], ws[0]["material_id"]) == ("question", 1, 0, mid)
    assert ws[0]["concept"] == "장기 의존성" and ws[0]["concept_key"] == "장기의존성"
    q = row(db, "SELECT * FROM questions WHERE id=?", rec.id)
    assert q["weakness_id"] == w.id == ws[0]["id"]
    assert q["concept"] == "장기 의존성"
    after = mat_row(db, mid)
    assert after["updated_at"] > before["updated_at"]
    assert after["material_json"] == before["material_json"]


# T-DB10
def test_same_key_other_spelling_increments(db, material_saved):
    mid = material_saved
    _, w1, s1 = ask(db, mid, "LSTM 게이트")
    _, w2, s2 = ask(db, mid, "lstm게이트")
    assert (s1, s2) == ("created", "incremented")
    ws = wrows(db)
    assert len(ws) == 1
    assert ws[0]["count"] == 2
    assert ws[0]["concept"] == "LSTM 게이트"
    assert w2.id == w1.id and w2.updated_at > w1.updated_at


# T-DB11
def test_resolved_weakness_reopened(db, material_saved):
    mid = material_saved
    _, w, _ = ask(db, mid, "소프트맥스")
    db.set_weakness_resolved(w.id, True)
    ask(db, mid, "다른 개념")  # 더 최근의 다른 약점
    assert [x.concept for x in db.list_open_weaknesses()] == ["다른 개념"]
    _, w2, status = ask(db, mid, "소프트맥스")
    assert status == "reopened"
    r = row(db, "SELECT * FROM weaknesses WHERE id=?", w.id)
    assert r["resolved"] == 0 and r["resolved_at"] is None and r["count"] == 2
    assert w2.id == w.id
    assert db.list_open_weaknesses()[0].id == w.id


# T-DB12
def test_question_does_not_merge_with_quiz_weakness(db, material_saved):
    mid = material_saved
    insert_weakness(db, "소프트맥스", source="quiz")
    _, w, status = ask(db, mid, "소프트맥스")
    assert status == "created" and w.source == "question"
    ws = wrows(db)
    assert sorted(x["source"] for x in ws) == ["question", "quiz"]
    assert all(x["count"] == 1 for x in ws)


def edit(db, mid, prev, new, pid="s1p2", meta=None):
    meta = meta or LLMMeta(provider="gemini", model="gemini-test-model")
    return db.add_paragraph_edit(mid, pid, prev, new, "", meta, "PROMPT", original_text=S3_ORIG[pid])


def para_text(detail, pid):
    return next(p.text for s in detail.material.sections for p in s.paragraphs if p.id == pid)


# T-DB13
def test_two_edits(db, material_saved):
    mid = material_saved
    orig = S3_ORIG["s1p2"]
    e1 = edit(db, mid, orig, "첫 번째로 쉽게 고친 글이에요.")
    e2 = edit(db, mid, "첫 번째로 쉽게 고친 글이에요.", "두 번째로 더 쉽게 고친 글이에요.")
    assert (e1.edit_count, e2.edit_count) == (1, 2)
    det = db.get_material_detail(mid)
    assert para_text(det, "s1p2") == "두 번째로 더 쉽게 고친 글이에요."
    assert det.edits["s1p2"].original_text == orig
    assert det.edits["s1p2"].edit_count == 2
    with db.connect() as conn:
        cols = [r["original_text"] for r in conn.execute(
            "SELECT original_text FROM paragraph_edits WHERE material_id=? ORDER BY id", (mid,))]
    assert cols == [orig, "첫 번째로 쉽게 고친 글이에요."]
    # material_json 원본 불변
    assert Material.model_validate_json(mat_row(db, mid)["material_json"]).sections[0].paragraphs[1].text == orig


# T-DB14
def test_revert_paragraph(db, material_saved):
    mid = material_saved
    orig = S3_ORIG["s1p2"]
    edit(db, mid, orig, "첫 번째로 쉽게 고친 글이에요.")
    edit(db, mid, "첫 번째로 쉽게 고친 글이에요.", "두 번째로 더 쉽게 고친 글이에요.")
    assert db.revert_paragraph(mid, "s1p2") == 2
    det = db.get_material_detail(mid)
    assert para_text(det, "s1p2") == orig
    assert "s1p2" not in det.edits
    with db.connect() as conn:
        rs = conn.execute("SELECT reverted_at FROM paragraph_edits WHERE material_id=?", (mid,)).fetchall()
    assert len(rs) == 2 and all(r["reverted_at"] for r in rs)
    assert db.revert_paragraph(mid, "s1p2") == 0
    e = edit(db, mid, orig, "되돌린 뒤 새로 고친 글이에요.")
    assert e.edit_count == 1
    assert db.get_material_detail(mid).edits["s1p2"].edit_count == 1


# T-DB15
def test_add_question_atomic_on_failure(db, material_saved):
    mid = material_saved
    ask(db, mid, "소프트맥스")
    before = wrows(db)
    with pytest.raises(sqlite3.IntegrityError):
        ask(db, 9999, "소프트맥스")  # 없는 자료 → 질문 INSERT 외래키 오류
    with pytest.raises(sqlite3.IntegrityError):
        ask(db, 9999, "완전히 새 개념")
    assert wrows(db) == before
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 1


# T-DB16
def test_question_record_fields_restored(db, material_saved):
    mid = material_saved
    meta = LLMMeta(provider="gemini", model="gemini-test-model", fallback=True,
                   fallback_reason="groq_timeout", elapsed_ms=4210)
    rec, w, _ = ask(db, mid, "소프트맥스", meta=meta)
    insert_question(db, mid, created_at="2000-01-01T00:00:00")  # llm_meta_json NULL 행
    det = db.get_material_detail(mid)
    assert len(det.questions) == 2
    q = next(x for x in det.questions if x.id == rec.id)
    assert (q.llm_provider, q.llm_fallback, q.elapsed_ms, q.weakness_id) == ("gemini", True, 4210, w.id)
    old = next(x for x in det.questions if x.id != rec.id)
    assert old.llm_fallback is False and old.llm_provider is None and old.elapsed_ms is None


# ---------------------------------------------------------------------------
# 4단계 (설계 9.2절 T-QD8·T-QD9)
# ---------------------------------------------------------------------------
# T-QD8: json_array_length를 쓰는 _last_quizzes가 실제 SQLite에서 동작
def test_qd8_json_array_length_available(db, material_text):
    mid, *_ = save(db, material_text)  # 퀴즈 2문항
    with db.connect() as conn:
        assert conn.execute("SELECT json_array_length('[1,2,3]')").fetchone()[0] == 3
        assert conn.execute("SELECT json_array_length(material_json, '$.quiz') FROM materials WHERE id=?",
                            (mid,)).fetchone()[0] == 2
        assert Database._last_quizzes(conn) == {}
    insert_quiz(db, mid, 1, [(0, True)])  # 미완료
    assert db.list_materials()[0].last_quiz is None
    insert_quiz(db, mid, 2, [(0, True), (1, True)], created_at="2026-12-03T12:00:00")
    lq = db.list_materials()[0].last_quiz
    assert (lq.attempt_no, lq.score, lq.total) == (2, 2, 2)
    with db.connect() as conn:
        assert Database._last_quizzes(conn, mid)[mid].attempt_no == 2


# T-QD9: 깨진 given_answer도 복원을 실패시키지 않음
def test_qd9_broken_given_answer(db, material_text):
    mid, *_ = save(db, material_text)
    with db.connect() as conn:
        conn.execute("""INSERT INTO quiz_results (material_id, attempt_no, mode, quiz_index, given_answer,
                                                  is_correct, created_at)
                        VALUES (?, 1, 'full', 0, 'not json{', 0, '2026-12-03T11:00:00')""", (mid,))
    det = db.get_material_detail(mid)
    item = det.quiz_attempts[0].items[0]
    assert item.given_answer == "not json{" and item.self_marked is False


def test_material_version_3_and_include_papers(db, material_text):
    # 8단계 D8-9: 시각화 블록 도입으로 MATERIAL_VERSION 2 → 3
    from app import db as dbmod
    assert dbmod.MATERIAL_VERSION == 3
    mid, *_ = save(db, material_text)
    assert row(db, "SELECT material_version FROM materials WHERE id=?", mid)[0] == 3
    assert db.get_material_detail(mid).include_papers is False


def test_old_material_without_recall_answer_loads(db, material_text):
    """옛 자료(version 1, recall_answer 키 없음)도 같은 모델로 읽힘(recall_answer="")."""
    mid, *_ = save(db, material_text)
    d = json.loads(row(db, "SELECT material_json FROM materials WHERE id=?", mid)[0])
    for s in d["sections"]:
        s.pop("recall_answer", None)
    with db.connect() as conn:
        conn.execute("UPDATE materials SET material_json=?, material_version=1 WHERE id=?",
                     (json.dumps(d, ensure_ascii=False), mid))
    det = db.get_material_detail(mid)
    assert all(s.recall_answer == "" for s in det.material.sections)


def test_set_weakness_resolved_by_concept_key(db):
    a = insert_weakness(db, "소프트맥스", source="question")
    b = insert_weakness(db, "소프트맥스", source="quiz")
    c = insert_weakness(db, "토큰")
    w = db.set_weakness_resolved(b, True)
    assert w.id == b and w.resolved
    assert {x.id for x in db.list_open_weaknesses()} == {c}
    db.set_weakness_resolved(a, False)
    assert {x.id for x in db.list_open_weaknesses()} == {a, b, c}
    assert db.set_weakness_resolved(999, True) is None
