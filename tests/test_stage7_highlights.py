"""7단계 완료 기준 T7-8~T7-14 (형광펜). LLM은 가짜, DB는 임시 파일."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main, prompts
from app.db import Database
from app.schemas import LearnerProfile, Material, MaterialRequest
from tests.conftest import (S3_ORIG, S3_PROFILE_KW, S3_TOPIC, Stage3Gen, count_rows, insert_question,
                            s3_material_dict, use_gen)
from tests.stage7_helpers import GMETA, detail, hl, para, raw


@pytest.fixture
def client():
    return TestClient(main.app)


def _second_material(db) -> int:
    profile = LearnerProfile(**S3_PROFILE_KW)
    req = MaterialRequest(topic=S3_TOPIC)
    mid, _ = db.save_material(req, profile, Material.model_validate(s3_material_dict()), GMETA,
                              prompts.build_prompt(req, profile, [], papers=None))
    return mid


def _hl_texts(items):
    return [h["text"] for h in items]


def _check_positions(items, text):
    for h in items:
        assert text[h["start"]:h["end"]] == h["text"], h


# ---------------------------------------------------------------- T7-8
def test_t7_8_highlight_saved_and_restored_after_restart(client, db, db_path, material_saved, monkeypatch):
    mid = material_saved
    before_updated = detail(client, mid)["updated_at"]
    r = hl(client, mid, "s1p2", "소프트맥스", 9)
    assert r.status_code == 201, r.text
    h = r.json()["highlight"]
    assert (h["paragraph_id"], h["text"], h["start"], h["end"]) == ("s1p2", "소프트맥스", 9, 14)
    assert S3_ORIG["s1p2"][9:14] == "소프트맥스"
    assert r.json()["merged"] == 0 and _hl_texts(r.json()["highlights"]) == ["소프트맥스"]
    d = detail(client, mid)
    assert d["updated_at"] != before_updated  # D7-13: 활동 취급
    # 서버 재시작 흉내: 같은 파일로 새 Database
    db2 = Database(db_path)
    monkeypatch.setattr(main, "_db", db2, raising=False)
    main.app.dependency_overrides[main.get_db] = lambda: db2
    d2 = TestClient(main.app).get(f"/api/materials/{mid}").json()
    assert d2["highlights"] == d["highlights"]
    assert [(x["paragraph_id"], x["text"], x["start"], x["end"]) for x in d2["highlights"]] == \
        [("s1p2", "소프트맥스", 9, 14)]


def test_t7_8_start_hint_picks_nearest(client, material_saved):
    # s1p2에 "확률"은 한 번, 위치 힌트가 틀려도 글로 찾는다
    r = hl(client, material_saved, "s1p2", "확률", 0)
    h = r.json()["highlight"]
    assert S3_ORIG["s1p2"][h["start"]:h["end"]] == "확률"


# ---------------------------------------------------------------- T7-9
def test_t7_9_overlap_merges_into_one(client, material_saved):
    mid = material_saved
    hl(client, mid, "s1p2", "가중치는 소프트", 4)
    r = hl(client, mid, "s1p2", "소프트맥스로", 9)
    j = r.json()
    assert j["merged"] == 1 and len(j["highlights"]) == 1
    assert j["highlight"]["text"] == "가중치는 소프트맥스로"
    _check_positions(j["highlights"], S3_ORIG["s1p2"])


def test_t7_9_touching_merges(client, material_saved):
    mid = material_saved
    hl(client, mid, "s1p2", "어텐션 가", 0)
    j = hl(client, mid, "s1p2", "중치", 5).json()
    assert j["merged"] == 1 and _hl_texts(j["highlights"]) == ["어텐션 가중치"]


def test_t7_9_separate_not_merged(client, material_saved):
    mid = material_saved
    hl(client, mid, "s1p2", "어텐션", 0)
    j = hl(client, mid, "s1p2", "확률", 0).json()
    assert j["merged"] == 0 and _hl_texts(j["highlights"]) == ["어텐션", "확률"]


# ---------------------------------------------------------------- T7-10
def test_t7_10_stale_and_not_found(client, material_saved):
    mid = material_saved
    r = hl(client, mid, "s1p2", "없는 글")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "HIGHLIGHT_STALE"
    assert r.json()["detail"]["message"] == main.MSG_HIGHLIGHT_STALE
    r = hl(client, mid, "s9p9", "x")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "PARAGRAPH_NOT_FOUND"
    r = hl(client, 999, "s1p1", "RNN")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"


@pytest.mark.parametrize("body", [
    {"paragraph_id": "x1", "text": "RNN", "start": 0},
    {"paragraph_id": "s1p1", "text": "   ", "start": 0},
    {"paragraph_id": "s1p1", "text": "가" * 2001, "start": 0},
    {"paragraph_id": "s1p1", "text": "RNN", "start": -1},
])
def test_t7_10_highlight_422(client, db, material_saved, body):
    assert client.post(f"/api/materials/{material_saved}/highlights", json=body).status_code == 422
    assert count_rows(db, "highlights") == 0


def test_t7_10_stale_after_text_changed(client, material_saved):
    """다른 탭에서 고쳐 글이 바뀐 뒤 옛 글로 칠하면 409."""
    mid = material_saved
    client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s2p1", "text": "완전히 새로 쓴 문단이에요."})
    assert hl(client, mid, "s2p1", "내적").status_code == 409


# ---------------------------------------------------------------- T7-11
def test_t7_11_delete(client, db, material_saved):
    mid = material_saved
    other = _second_material(db)
    hid = hl(client, mid, "s1p2", "토큰").json()["highlight"]["id"]
    ohid = hl(client, other, "s1p2", "토큰").json()["highlight"]["id"]
    r = client.delete(f"/api/materials/{mid}/highlights/{ohid}")  # 다른 자료의 hid
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"
    assert client.delete(f"/api/materials/{mid}/highlights/{hid}").status_code == 204
    assert client.delete(f"/api/materials/{mid}/highlights/{hid}").status_code == 404
    assert detail(client, mid)["highlights"] == []
    assert _hl_texts(detail(client, other)["highlights"]) == ["토큰"]


# ---------------------------------------------------------------- T7-12
def test_t7_12_rewrite_moves_and_removes(client, material_saved):
    mid = material_saved
    hl(client, mid, "s1p2", "소프트맥스", 9)
    hl(client, mid, "s1p2", "토큰")
    new = "쉽게 말해 소프트맥스는 점수를 확률로 바꿔요. 여러 단어를 같이 비교해요."
    use_gen(Stage3Gen([raw(new)], meta=GMETA))
    r = client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["highlights_removed"] == 1 and _hl_texts(j["highlights"]) == ["소프트맥스"]
    _check_positions(j["highlights"], new)
    assert j["highlights"][0]["start"] == new.index("소프트맥스")
    # GET도 같은 상태
    d = detail(client, mid)
    assert _hl_texts(d["highlights"]) == ["소프트맥스"]
    _check_positions(d["highlights"], para(d, "s1p2"))


def test_t7_12_apply_term_moves_and_removes(client, db, material_saved):
    mid = material_saved
    qid = insert_question(db, mid, paragraph_id="s1p2", selected_text="소프트맥스", tag="term",
                          answer="점수를 확률로 바꾸는 함수예요.")
    hl(client, mid, "s1p2", "만든 확률")
    hl(client, mid, "s1p2", "한 번에")
    new = "어텐션 가중치는 소프트맥스(점수를 확률로 바꾸는 함수)로 만든 확률이에요. 모든 토큰을 함께 비교해요."
    use_gen(Stage3Gen([raw(new)], meta=GMETA))
    r = client.post(f"/api/materials/{mid}/apply-term", json={"question_id": qid})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["highlights_removed"] == 1 and _hl_texts(j["highlights"]) == ["만든 확률"]
    _check_positions(j["highlights"], new)


def test_t7_12_edit_and_revert(client, material_saved):
    mid = material_saved
    orig = S3_ORIG["s2p1"]  # "Query와 Key의 내적으로 점수를 구해요."
    hl(client, mid, "s2p1", "내적")
    hl(client, mid, "s2p1", "Query")
    new = "내적이 바로 점수예요."
    r = client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s2p1", "text": new})
    j = r.json()
    assert j["highlights_removed"] == 1 and _hl_texts(j["highlights"]) == ["내적"]
    assert j["highlights"][0]["start"] == 0
    # 고친 글에만 있는 글을 칠한 뒤 되돌리면 그 형광펜은 지워지고 "내적"은 원문 위치로
    hl(client, mid, "s2p1", "점수예요")
    r = client.post(f"/api/materials/{mid}/revert", json={"paragraph_id": "s2p1"})
    j = r.json()
    assert r.status_code == 200 and j["text"] == orig
    assert j["highlights_removed"] == 1 and _hl_texts(j["highlights"]) == ["내적"]
    _check_positions(j["highlights"], orig)


def test_t7_12_unchanged_position_kept(client, material_saved):
    """같은 위치에 같은 글이 남으면 그대로(① 규칙)."""
    mid = material_saved
    h = hl(client, mid, "s2p1", "Query").json()["highlight"]
    j = client.post(f"/api/materials/{mid}/edit",
                    json={"paragraph_id": "s2p1", "text": "Query와 Key를 곱해 점수를 얻어요."}).json()
    assert j["highlights_removed"] == 0
    assert [(x["id"], x["start"], x["end"]) for x in j["highlights"]] == [(h["id"], 0, 5)]


# ---------------------------------------------------------------- T7-13
@pytest.mark.parametrize("op", ["edit", "rewrite"])
def test_t7_13_save_failure_keeps_highlights(client, db, material_saved, op):
    mid = material_saved
    hl(client, mid, "s1p2", "토큰")  # 새 글에 없어서 원래라면 지워질 형광펜
    before = detail(client, mid)["highlights"]
    # 형광펜 다시 찾기 뒤의 materials.updated_at 갱신에서 실패하게 → 같은 트랜잭션이면 전부 롤백
    with db.connect() as conn:
        conn.execute("CREATE TRIGGER t_fail AFTER UPDATE OF updated_at ON materials "
                     "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    new = "쉽게 말해 소프트맥스는 점수를 확률로 바꿔요. 여러 단어를 같이 비교해요."
    if op == "edit":
        r = client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s1p2", "text": new})
    else:
        use_gen(Stage3Gen([raw(new)], meta=GMETA))
        r = client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2"})
    assert r.status_code == 500 and r.json()["detail"]["code"] == "SAVE_FAILED"
    assert count_rows(db, "paragraph_edits") == 0
    with db.connect() as conn:
        conn.execute("DROP TRIGGER t_fail")
    assert detail(client, mid)["highlights"] == before


# ---------------------------------------------------------------- T7-14
def test_t7_14_delete_material_cascades(client, db, material_saved):
    mid = material_saved
    other = _second_material(db)
    hl(client, mid, "s1p2", "토큰")
    hl(client, mid, "s2p1", "내적")
    hl(client, other, "s2p1", "내적")
    assert count_rows(db, "highlights") == 3
    assert client.delete(f"/api/materials/{mid}").status_code == 204
    assert count_rows(db, "highlights") == 1
