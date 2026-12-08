"""T-QA1~T-QA13: POST /api/materials/{id}/quiz-result (4단계 설계 2.5, 9.2절).

LLM은 부르지 않는다(가짜 생성기가 불리면 실패). 임시 DB만 사용.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import main, prompts
from app.db import Database
from app.schemas import LearnerProfile, LLMMeta, Material, MaterialRequest
from tests.conftest import (
    S3_PROFILE_KW,
    count_rows,
    insert_edit,
    insert_weakness,
    s3_material_dict,
)

QUIZ5 = [
    {"q": "확률을 만드는 함수는?", "choices": ["소프트맥스", "ReLU"], "answer": 0,
     "explanation": "s1p2처럼 확률이에요.", "source_paragraph": "s1p2"},
    {"q": "점수는?", "choices": ["QK", "KV"], "answer": 0, "explanation": "QK예요.", "source_paragraph": "s2p1"},
    {"q": "RNN의 약점은?", "choices": ["먼 단어를 잊음", "너무 빠름"], "answer": 0,
     "explanation": "멀면 잊어요.", "source_paragraph": "s1p1"},
    {"q": "토큰을 비교하는 방식은?", "choices": ["한 번에", "순서대로"], "answer": 0,
     "explanation": "한 번에 비교해요.", "source_paragraph": "s1p2"},
    {"q": "점수 계산에 쓰는 두 벡터는?", "choices": [], "answer": "Query와 Key",
     "explanation": "Q와 K예요.", "source_paragraph": "s2p1"},
]
WRONG = {0: 1, 1: 1, 2: 1, 3: 1, 4: "Value"}
RIGHT = {0: 0, 1: 0, 2: 0, 3: 0, 4: "query와 key"}


class NoGen:
    calls = 0

    def __call__(self, *a, **kw):
        NoGen.calls += 1
        raise AssertionError("퀴즈 API가 LLM 생성기를 불렀음")


@pytest.fixture
def client():
    main.app.dependency_overrides[main.get_generator] = lambda: NoGen()
    NoGen.calls = 0
    return TestClient(main.app)


@pytest.fixture
def mid(db) -> int:
    profile = LearnerProfile(**S3_PROFILE_KW)
    db.save_profile(profile)
    d = s3_material_dict()
    d["quiz"] = QUIZ5
    req = MaterialRequest(topic="트랜스포머")
    material = Material.model_validate(d)
    built = prompts.build_prompt(req, profile, [], papers=None)
    m, _ = db.save_material(req, profile, material, LLMMeta(provider="gemini", model="g"), built)
    return m


def post(client, mid, qi, answer, attempt_no=None, mode="full", self_marked=None):
    body = {"attempt_no": attempt_no, "mode": mode, "quiz_index": qi, "answer": answer}
    if self_marked is not None:
        body["self_marked"] = self_marked
    return client.post(f"/api/materials/{mid}/quiz-result", json=body)


def weakness_rows(db):
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM weaknesses ORDER BY id").fetchall()]


def quiz_rows(db):
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM quiz_results ORDER BY id").fetchall()]


def answer_all(client, mid, answers: dict, mode="full", attempt_no=None):
    last = None
    for qi, a in answers.items():
        r = post(client, mid, qi, a, attempt_no=attempt_no, mode=mode,
                 self_marked=False if isinstance(a, str) else None)
        assert r.status_code == 200, r.text
        last = r.json()
        attempt_no = last["attempt_no"]
    return last


# T-QA1
def test_first_wrong_answer_saves_and_records_weakness(client, db, mid):
    r = post(client, mid, 0, 1)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "saved" and d["attempt_no"] == 1
    assert d["is_correct"] is False and d["correct_answer"] == 0
    assert d["source_paragraph"] == "s1p2"
    assert d["result"]["given_answer"] == 1 and d["result"]["weakness_id"] is not None
    assert d["weakness"]["concept"] == "소프트맥스"
    assert d["weakness"]["sources"] == {"quiz": 1}
    assert d["weakness_status"] == "created"
    assert d["attempt"]["complete"] is False and d["attempt"]["total"] == 1
    assert d["review_indices"] == [0]
    [row] = quiz_rows(db)
    assert row["is_correct"] == 0 and row["weakness_id"] == d["result"]["weakness_id"]
    assert row["mode"] == "full" and row["given_answer"] == "1"
    [w] = weakness_rows(db)
    assert w["source"] == "quiz" and w["material_id"] == mid
    prof = client.get("/api/profile").json()
    [line] = prof["weaknesses"]
    assert line["concept"] == "소프트맥스" and line["sources"]["quiz"] == 1 and line["in_prompt"]
    preview = client.post("/api/prompt/preview", json={"topic": "다른 주제", "level": "beginner"}).json()["prompt"]
    assert "- 소프트맥스 (퀴즈 오답)" in preview


def test_correct_answer_no_weakness(client, db, mid):
    d = post(client, mid, 0, 0).json()
    assert d["status"] == "saved" and d["is_correct"] is True
    assert d["weakness"] is None and d["weakness_status"] is None
    assert d["result"]["weakness_id"] is None
    assert weakness_rows(db) == []


def test_updates_material_updated_at(client, db, mid):
    with db.connect() as conn:
        before = conn.execute("SELECT updated_at FROM materials WHERE id=?", (mid,)).fetchone()[0]
    post(client, mid, 0, 0)
    with db.connect() as conn:
        after = conn.execute("SELECT updated_at FROM materials WHERE id=?", (mid,)).fetchone()[0]
    assert after > before


# 질문 약점과 퀴즈 약점은 같은 개념이면 한 줄(D4-6), DB 행은 따로
def test_quiz_and_question_weakness_merged_line(client, db, mid):
    insert_weakness(db, "소프트맥스", source="question", count=2, updated_at="2026-12-01T09:00:00")
    d = post(client, mid, 0, 1).json()
    assert d["weakness"]["sources"] == {"question": 2, "quiz": 1}
    assert d["weakness"]["count"] == 3 and len(d["weakness"]["ids"]) == 2
    assert len(weakness_rows(db)) == 2  # 저장은 출처별
    lines = client.get("/api/profile").json()["weaknesses"]
    assert len(lines) == 1 and lines[0]["sources"] == {"question": 2, "quiz": 1}
    preview = client.post("/api/prompt/preview", json={"topic": "x", "level": "beginner"}).json()["prompt"]
    assert "- 소프트맥스 (질문 2회 · 퀴즈 오답 1회)" in preview
    assert preview.count("소프트맥스 (") == 1


# T-QA2
def test_already_answered_idempotent(client, db, mid):
    a = post(client, mid, 0, 1).json()
    b = post(client, mid, 0, 0, attempt_no=a["attempt_no"])
    assert b.status_code == 200
    d = b.json()
    assert d["status"] == "already_answered"
    assert d["is_correct"] is False  # 처음 저장한 행 그대로
    assert d["result"] == a["result"]
    assert d["weakness"] is None
    assert len(quiz_rows(db)) == 1
    [w] = weakness_rows(db)
    assert w["count"] == 1


# T-QA3
def test_complete_attempt_and_library(client, db, mid):
    answers = {0: 0, 1: 1, 2: 0, 3: 1, 4: "query와 key"}  # 정답 3개
    last = answer_all(client, mid, answers)
    assert last["attempt"]["complete"] is True
    assert last["attempt"]["score"] == 3 and last["attempt"]["total"] == 5
    assert last["attempt"]["wrong_indices"] == [1, 3]
    [card] = client.get("/api/materials").json()["items"]
    lq = card["last_quiz"]
    assert (lq["attempt_no"], lq["score"], lq["total"]) == (1, 3, 5)
    assert card["review_count"] == 2 and card["quiz_attempt_count"] == 1
    det = client.get(f"/api/materials/{mid}").json()
    assert det["review_indices"] == [1, 3]
    [att] = det["quiz_attempts"]
    assert att["complete"] is True and [i["quiz_index"] for i in att["items"]] == [0, 1, 2, 3, 4]
    assert att["items"][4]["given_answer"] == "query와 key"


# T-QA4
def test_incomplete_full_attempt_not_last_quiz(client, db, mid):
    post_a = post(client, mid, 0, 0).json()
    post(client, mid, 1, 1, attempt_no=post_a["attempt_no"])
    [card] = client.get("/api/materials").json()["items"]
    assert card["last_quiz"] is None
    assert card["quiz_attempt_count"] == 1
    det = client.get(f"/api/materials/{mid}").json()
    assert det["quiz_attempts"][0]["complete"] is False
    # 완료 시도 하나 → 그 뒤 미완료 시도가 있어도 last_quiz는 완료 시도
    answer_all(client, mid, RIGHT)
    post(client, mid, 0, 1)  # 시도 3, 1문항만
    [card] = client.get("/api/materials").json()["items"]
    assert card["last_quiz"]["attempt_no"] == 2 and card["last_quiz"]["score"] == 5
    assert card["quiz_attempt_count"] == 3


# T-QA5
def test_review_attempt_removes_from_review(client, db, mid):
    answer_all(client, mid, {0: 0, 1: 1, 2: 0, 3: 1, 4: "query와 key"})
    r = post(client, mid, 1, 0, mode="review").json()
    assert r["attempt_no"] == 2 and r["attempt"]["mode"] == "review"
    assert r["attempt"]["complete"] is True
    assert r["review_indices"] == [3]
    det = client.get(f"/api/materials/{mid}").json()
    assert det["review_indices"] == [3]
    [card] = client.get("/api/materials").json()["items"]
    assert card["last_quiz"]["attempt_no"] == 1 and card["last_quiz"]["score"] == 3
    assert card["review_count"] == 1 and card["quiz_attempt_count"] == 2


# T-QA6
def test_short_answer_needs_confirm_then_self_mark(client, db, mid):
    a = post(client, mid, 0, 0).json()  # 시도 1 시작
    r = post(client, mid, 4, "쿼리, 키", attempt_no=a["attempt_no"])
    d = r.json()
    assert r.status_code == 200
    assert d["status"] == "needs_confirm"
    assert d["correct_answer"] == "Query와 Key" and d["attempt_no"] == a["attempt_no"]
    assert d["result"] is None and d["attempt"] is None and d["weakness"] is None
    assert d["review_indices"] is None
    assert len(quiz_rows(db)) == 1 and weakness_rows(db) == []
    r2 = post(client, mid, 4, "쿼리, 키", attempt_no=a["attempt_no"], self_marked=True).json()
    assert r2["status"] == "saved" and r2["is_correct"] is True
    assert r2["result"]["self_marked"] is True
    row = quiz_rows(db)[-1]
    assert json.loads(row["given_answer"]) == {"text": "쿼리, 키", "self_marked": True}
    det = client.get(f"/api/materials/{mid}").json()
    item = next(i for i in det["quiz_attempts"][0]["items"] if i["quiz_index"] == 4)
    assert item["self_marked"] is True and item["given_answer"] == "쿼리, 키"


def test_short_answer_first_needs_confirm_without_attempt(client, db, mid):
    d = post(client, mid, 4, "쿼리, 키").json()
    assert d["status"] == "needs_confirm" and d["attempt_no"] is None
    assert count_rows(db, "quiz_results") == 0


def test_short_answer_self_mark_false_is_wrong(client, db, mid):
    d = post(client, mid, 4, "쿼리, 키", self_marked=False).json()
    assert d["status"] == "saved" and d["is_correct"] is False and d["weakness"] is not None
    assert json.loads(quiz_rows(db)[0]["given_answer"]) == "쿼리, 키"


def test_short_answer_normalized_match(client, db, mid):
    d = post(client, mid, 4, " Query와Key ").json()
    assert d["status"] == "saved" and d["is_correct"] is True
    assert d["result"]["self_marked"] is False


# T-QA7
def test_wrong_again_increments_and_reopens(client, db, mid):
    a = post(client, mid, 0, 1).json()
    b = post(client, mid, 0, 1).json()  # 새 시도(attempt_no=None) → 2
    assert b["attempt_no"] == 2 and b["weakness_status"] == "incremented"
    [w] = weakness_rows(db)
    assert w["count"] == 2
    assert client.patch(f"/api/weaknesses/{w['id']}", json={"resolved": True}).status_code == 200
    c = post(client, mid, 0, 1).json()
    assert c["weakness_status"] == "reopened"
    [w] = weakness_rows(db)
    assert w["resolved"] == 0 and w["count"] == 3
    assert a["weakness"]["id"] == c["weakness"]["id"]


# T-QA8
def test_errors_change_nothing(client, db, mid):
    a = post(client, mid, 0, 1).json()
    before = (quiz_rows(db), weakness_rows(db))
    cases = [
        (post(client, 999, 0, 0), 404, "NOT_FOUND"),
        (post(client, mid, 99, 0), 404, "QUIZ_ITEM_NOT_FOUND"),
        (post(client, mid, 0, "소프트맥스"), 422, "INVALID_ANSWER"),
        (post(client, mid, 0, 5), 422, "INVALID_ANSWER"),
        (post(client, mid, 4, 1), 422, "INVALID_ANSWER"),
        (post(client, mid, 1, 0, attempt_no=42), 404, "ATTEMPT_NOT_FOUND"),
        (post(client, mid, 1, 0, attempt_no=a["attempt_no"], mode="review"), 409, "ATTEMPT_MODE_MISMATCH"),
    ]
    for r, status, code in cases:
        assert r.status_code == status, (code, r.text)
        assert r.json()["detail"]["code"] == code
    msgs = {c: post_msg for c, post_msg in [
        ("QUIZ_ITEM_NOT_FOUND", main.MSG_QUIZ_ITEM_NOT_FOUND), ("INVALID_ANSWER", main.MSG_INVALID_ANSWER),
        ("ATTEMPT_NOT_FOUND", main.MSG_ATTEMPT_NOT_FOUND),
        ("ATTEMPT_MODE_MISMATCH", main.MSG_ATTEMPT_MODE_MISMATCH)]}
    for r, _, code in cases[1:]:
        if code in msgs:
            assert r.json()["detail"]["message"] == msgs[code]
    # FastAPI 기본 422
    for body in ({"mode": "full", "quiz_index": 0, "answer": True},
                 {"mode": "full", "quiz_index": 0, "answer": False},
                 {"mode": "exam", "quiz_index": 0, "answer": 0},
                 {"mode": "full", "quiz_index": -1, "answer": 0},
                 {"mode": "full", "quiz_index": 0},
                 {"mode": "full", "quiz_index": 0, "answer": "   "},
                 {"mode": "full", "quiz_index": 4, "answer": "가" * 101},
                 {"mode": "full", "quiz_index": 0, "answer": 0, "attempt_no": 0}):
        r = client.post(f"/api/materials/{mid}/quiz-result", json=body)
        assert r.status_code == 422, body
    assert (quiz_rows(db), weakness_rows(db)) == before


# T-QA9
def test_sqlite_error_rolls_back(client, db, mid, monkeypatch):
    orig = db.upsert_weakness

    def upsert_then_fail(conn, *a, **kw):
        orig(conn, *a, **kw)  # 약점 행을 같은 트랜잭션에 쓴 뒤
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "upsert_weakness", upsert_then_fail)
    r = post(client, mid, 0, 1)
    assert r.status_code == 500
    d = r.json()["detail"]
    assert d["code"] == "SAVE_FAILED" and d["message"] == main.MSG_SAVE_FAILED_QUIZ
    assert quiz_rows(db) == [] and weakness_rows(db) == []


# T-QA10
def test_quiz_api_never_calls_llm(client, db, mid):
    answer_all(client, mid, WRONG)
    post(client, mid, 4, "쿼리, 키")
    assert NoGen.calls == 0


# T-QA11
def test_delete_material_cascades_quiz_keeps_weakness(client, db, mid):
    post(client, mid, 0, 1)
    assert client.delete(f"/api/materials/{mid}").status_code == 204
    assert count_rows(db, "quiz_results") == 0
    [w] = weakness_rows(db)
    assert w["material_id"] is None and w["count"] == 1


# T-QA12
def test_source_paragraph_survives_rewrite(client, db, mid):
    insert_edit(db, mid, "s2p1", "Query와 Key의 내적으로 점수를 구해요.", "Q와 K를 곱해서 점수를 구해요.")
    det = client.get(f"/api/materials/{mid}").json()
    assert det["material"]["quiz"][1]["source_paragraph"] == "s2p1"
    pids = {p["id"] for s in det["material"]["sections"] for p in s["paragraphs"]}
    assert "s2p1" in pids
    s2p1 = next(p for s in det["material"]["sections"] for p in s["paragraphs"] if p["id"] == "s2p1")
    assert s2p1["text"] == "Q와 K를 곱해서 점수를 구해요."
    r = post(client, mid, 1, 1).json()
    assert r["source_paragraph"] == "s2p1"


# T-QA13
def test_restart_restores_quiz(client, db, db_path, mid):
    answer_all(client, mid, {0: 0, 1: 1, 2: 0, 3: 1, 4: "query와 key"})
    post(client, mid, 1, 0, mode="review")
    before = client.get(f"/api/materials/{mid}").json()
    before_list = client.get("/api/materials").json()
    new_db = Database(db_path)
    main.app.dependency_overrides[main.get_db] = lambda: new_db
    c2 = TestClient(main.app)
    after = c2.get(f"/api/materials/{mid}").json()
    assert after["quiz_attempts"] == before["quiz_attempts"]
    assert after["review_indices"] == before["review_indices"] == [3]
    assert c2.get("/api/materials").json() == before_list


def test_review_attempt_continues_with_attempt_no(client, db, mid):
    answer_all(client, mid, WRONG)
    a = post(client, mid, 0, 0, mode="review").json()
    b = post(client, mid, 1, 0, attempt_no=a["attempt_no"], mode="review").json()
    assert b["attempt_no"] == a["attempt_no"] == 2
    assert b["attempt"]["total"] == 2 and b["attempt"]["score"] == 2
    assert b["review_indices"] == [2, 3, 4]
