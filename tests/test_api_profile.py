"""T-PR1~T-PR6: S1 프로필·약점 API."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app import main
from tests.conftest import insert_weakness

FULL = {"role": "worker", "major": "백엔드 개발자 3년차", "level": "advanced",
        "goal": "work", "preferred_format": "text", "daily_minutes": 20}


@pytest.fixture
def client():
    return TestClient(main.app)


def learner_block(client, topic="트랜스포머"):
    # 6단계 D6-2: level 필수. 저장된 프로필 수준·목적(= 예전 S1 값)을 그대로 보내 약점 줄만 본다
    prof = client.get("/api/profile").json()["profile"]
    r = client.post("/api/prompt/preview", json={"topic": topic, "level": prof["level"], "goal": prof["goal"]})
    assert r.status_code == 200
    return next(b["text"] for b in r.json()["blocks"] if b["key"] == "learner")


def weakness_lines(block: str) -> list[str]:
    lines = block.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("최근 약점"))
    out = []
    for ln in lines[start + 1:]:
        if not ln.startswith("- "):
            break
        out.append(ln)
    return out


# T-PR1
def test_empty_profile(client):
    r = client.get("/api/profile")
    assert r.status_code == 200
    d = r.json()
    assert d["exists"] is False
    assert d["profile"] is None
    assert d["weaknesses"] == []
    assert d["labels"]["level"]["beginner"] == "입문"


# T-PR2
def test_put_then_get(client):
    r = client.put("/api/profile", json=FULL)
    assert r.status_code == 200
    assert r.json()["exists"] is True
    g = client.get("/api/profile").json()
    assert g["exists"] is True
    # 7단계 D7-1: 응답 profile에 age·gender가 생김(보내지 않으면 None)
    assert g["profile"] == {**FULL, "age": None, "gender": None}
    assert g["updated_at"]


def test_put_required_only_defaults(client):
    r = client.put("/api/profile", json={"role": "student", "major": "경영학과 2학년", "level": "beginner"})
    assert r.status_code == 200
    p = client.get("/api/profile").json()["profile"]
    assert p["level"] == "beginner"
    assert p["goal"] == "general"  # 6단계 D6-5: 처음 PUT에서 goal이 없으면 general(교양)
    assert p["preferred_format"] == "diagram"
    assert p["daily_minutes"] == 30


def test_put_replaces_whole_profile(client):
    client.put("/api/profile", json=FULL)
    client.put("/api/profile", json={"role": "student", "major": "경영", "level": "beginner"})
    p = client.get("/api/profile").json()["profile"]
    # 6단계 D6-8: 나머지 칸은 전체 교체, goal은 빠지면 기존 값(work) 유지. 7단계: age·gender 추가
    assert p == {"role": "student", "major": "경영", "level": "beginner", "goal": "work",
                 "preferred_format": "diagram", "daily_minutes": 30, "age": None, "gender": None}
    # level·goal 둘 다 빠지면 기존 값 유지
    client.put("/api/profile", json={"role": "worker", "major": "개발"})
    p = client.get("/api/profile").json()["profile"]
    assert (p["role"], p["major"], p["level"], p["goal"]) == ("worker", "개발", "beginner", "work")


# T-PR3
@pytest.mark.parametrize("patch", [
    {"major": "   "}, {"major": "가" * 51}, {"role": "teacher"}, {"daily_minutes": 0},
    {"daily_minutes": 601}, {"level": "expert"}, {"goal": "fun"}, {"preferred_format": "video"},
])
def test_put_422(client, patch):
    body = {**FULL, **patch}
    assert client.put("/api/profile", json=body).status_code == 422
    assert client.get("/api/profile").json()["exists"] is False


# 6단계 D6-8: level은 선택 항목이 됨 → role·major만 필수
@pytest.mark.parametrize("missing", ["role", "major"])
def test_put_missing_required_422(client, missing):
    body = {k: v for k, v in FULL.items() if k != missing}
    assert client.put("/api/profile", json=body).status_code == 422


@pytest.mark.parametrize("missing", ["level", "goal"])
def test_put_missing_level_goal_ok(client, missing):
    body = {k: v for k, v in FULL.items() if k != missing}
    assert client.put("/api/profile", json=body).status_code == 200


def test_major_50_chars_ok_and_stripped(client):
    r = client.put("/api/profile", json={**FULL, "major": "  " + "가" * 50 + "  "})
    assert r.status_code == 200
    assert r.json()["profile"]["major"] == "가" * 50


# T-PR4
def test_weaknesses_list_and_in_prompt_match_preview(client, db, profile_saved):
    ids = []
    for i in range(6):
        ids.append(insert_weakness(db, f"개념{i}", count=i + 1, updated_at=f"2026-12-0{i + 1}T10:00:00"))
    insert_weakness(db, "해결된개념", resolved=True, updated_at="2026-12-09T10:00:00")
    d = client.get("/api/profile").json()
    ws = d["weaknesses"]
    assert len(ws) == 6
    assert [w["concept"] for w in ws] == [f"개념{i}" for i in range(5, -1, -1)]
    assert all(w["resolved"] is False for w in ws)
    in_prompt = [w["concept"] for w in ws if w["in_prompt"]]
    assert len(in_prompt) == 5
    lines = weakness_lines(learner_block(client))
    assert len(lines) == 5
    concepts_in_block = [re.match(r"^- (\S+) \(", ln).group(1) for ln in lines]
    assert concepts_in_block == in_prompt
    assert "해결된개념" not in learner_block(client)


def test_quiz_weakness_line_format(client, db, profile_saved):
    insert_weakness(db, "Q·K·V 역할", source="quiz")
    insert_weakness(db, "LSTM 게이트", source="question", count=2, updated_at="2026-11-01T00:00:00")
    lines = weakness_lines(learner_block(client))
    assert lines == ["- Q·K·V 역할 (퀴즈 오답)", "- LSTM 게이트 (질문 2회)"]


def test_no_weakness_shows_none(client, profile_saved):
    assert weakness_lines(learner_block(client)) == ["- 없음"]


# T-PR5
def test_patch_weakness_resolved(client, db, profile_saved):
    wid = insert_weakness(db, "LSTM게이트")
    keep = insert_weakness(db, "B트리", updated_at="2026-11-01T00:00:00")
    assert "LSTM게이트" in learner_block(client)
    r = client.patch(f"/api/weaknesses/{wid}", json={"resolved": True})
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == wid and body["resolved"] is True and body["in_prompt"] is False
    assert body["updated_at"] == "2026-12-01T10:00:00"
    ws = client.get("/api/profile").json()["weaknesses"]
    assert [w["id"] for w in ws] == [keep]
    assert "LSTM게이트" not in learner_block(client)
    # 되돌리기
    r = client.patch(f"/api/weaknesses/{wid}", json={"resolved": False})
    assert r.status_code == 200 and r.json()["in_prompt"] is True
    assert "LSTM게이트" in learner_block(client)


def test_patch_weakness_404_and_422(client, db):
    r = client.patch("/api/weaknesses/9999", json={"resolved": True})
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "NOT_FOUND"
    wid = insert_weakness(db, "x")
    assert client.patch(f"/api/weaknesses/{wid}", json={}).status_code == 422
    assert client.patch(f"/api/weaknesses/{wid}", json={"resolved": "maybe"}).status_code == 422


# T-PR6
def test_no_learning_style_wording(client, db, profile_saved):
    insert_weakness(db, "x")
    r = client.get("/api/profile")
    assert "학습 스타일" not in r.text
    r2 = client.put("/api/profile", json=FULL)
    assert "학습 스타일" not in r2.text
    assert "학습 스타일" not in client.post("/api/prompt/preview", json={"topic": "t", "level": "beginner"}).text
    assert r.json()["labels"]["preferred_format"] == {"diagram": "도식 많이", "text": "글 위주"}


# T-WK4 (4단계 D4-6): 같은 개념의 질문·퀴즈 행 → 한 줄, 해결은 개념 전체
def test_wk4_resolve_by_concept(client, db, profile_saved):
    qid = insert_weakness(db, "소프트맥스", source="question", count=2, updated_at="2026-12-01T10:00:00")
    zid = insert_weakness(db, "소프트맥스", source="quiz", count=1, updated_at="2026-12-02T10:00:00")
    other = insert_weakness(db, "토큰", source="question", updated_at="2026-11-30T10:00:00")
    ws = client.get("/api/profile").json()["weaknesses"]
    assert len(ws) == 2
    soft = next(w for w in ws if w["concept"] == "소프트맥스")
    assert soft["sources"] == {"question": 2, "quiz": 1} and soft["count"] == 3
    assert sorted(soft["ids"]) == sorted([qid, zid]) and soft["id"] == zid
    assert soft["concept_key"] == "소프트맥스" and soft["in_prompt"] is True
    assert "- 소프트맥스 (질문 2회 · 퀴즈 오답 1회)" in weakness_lines(learner_block(client))

    r = client.patch(f"/api/weaknesses/{zid}", json={"resolved": True})
    assert r.status_code == 200
    assert r.json()["in_prompt"] is False and r.json()["resolved"] is True
    with db.connect() as conn:
        rows = dict(conn.execute("SELECT id, resolved FROM weaknesses").fetchall())
    assert rows[qid] == 1 and rows[zid] == 1 and rows[other] == 0
    ws = client.get("/api/profile").json()["weaknesses"]
    assert [w["concept"] for w in ws] == ["토큰"]
    assert not any("소프트맥스" in ln for ln in weakness_lines(learner_block(client)))

    r = client.patch(f"/api/weaknesses/{qid}", json={"resolved": False})
    assert r.status_code == 200
    body = r.json()
    assert body["resolved"] is False and body["in_prompt"] is True
    assert body["sources"] == {"question": 2, "quiz": 1}
    ws = client.get("/api/profile").json()["weaknesses"]
    assert {w["concept"] for w in ws} == {"소프트맥스", "토큰"}
    assert any("소프트맥스 (질문 2회 · 퀴즈 오답 1회)" in ln for ln in weakness_lines(learner_block(client)))
