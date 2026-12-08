"""7단계 완료 기준 T7-17~T7-28 (용어 뜻 반영, 직접 편집). 실제 LLM 호출 없음(가짜 생성기·MockTransport)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import llm, main, prompts
from app.config import settings_for
from app.schemas import LearnerProfile, LLMMeta, Material, MaterialRequest, make_term_insert_validator
from tests.conftest import (S3_ORIG, S3_PROFILE_KW, S3_TOPIC, TEST_GROQ_MODEL, FakeLLMServer, Stage3Gen,
                            count_rows, error_resp, gemini_ok, groq_ok, insert_question, insert_weakness,
                            s3_material_dict, use_gen)
from tests.stage7_helpers import GMETA, RealGen, detail, para, raw

TERM_ANSWER = "점수를 확률로 바꾸는 함수예요."
TERM_NEW = "어텐션 가중치는 소프트맥스(점수를 확률로 바꾸는 함수)로 만든 확률이에요. 모든 토큰을 한 번에 비교해요."


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def term_q(db, material_saved):
    return insert_question(db, material_saved, paragraph_id="s1p2", selected_text="소프트맥스", tag="term",
                           answer=TERM_ANSWER)


def apply(client, mid, qid, **extra):
    return client.post(f"/api/materials/{mid}/apply-term", json={"question_id": qid, **extra})


def _weakness_state(db):
    with db.connect() as conn:
        return conn.execute("SELECT id, count, resolved FROM weaknesses ORDER BY id").fetchall()


class NoGen:
    def __init__(self):
        self.calls = 0

    def __call__(self, *a, **k):
        self.calls += 1
        raise AssertionError("LLM이 불리면 안 됨")


# ---------------------------------------------------------------- T7-17
def test_t7_17_apply_term_default_paragraph(client, db, material_saved, term_q):
    mid = material_saved
    insert_weakness(db, "소프트맥스", count=2, material_id=mid)
    before_w = [tuple(r) for r in _weakness_state(db)]
    gen = use_gen(Stage3Gen([raw(TERM_NEW)], meta=GMETA))
    r = apply(client, mid, term_q)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["paragraph_id"] == "s1p2" and j["text"] == TERM_NEW
    assert j["question_id"] == term_q
    assert j["edit"]["kind"] == "term" and j["edit"]["question_id"] == term_q
    assert j["original_text"] == S3_ORIG["s1p2"] and j["previous_text"] == S3_ORIG["s1p2"]
    assert gen.calls[0]["prefer"] == "gemini"
    with db.connect() as conn:
        row = conn.execute("SELECT kind, question_id, new_text FROM paragraph_edits").fetchone()
    assert tuple(row) == ("term", term_q, TERM_NEW)
    assert [tuple(r) for r in _weakness_state(db)] == before_w  # 약점 행 수·횟수 불변
    d = detail(client, mid)
    assert para(d, "s1p2") == TERM_NEW and d["edits"]["s1p2"]["kind"] == "term"


# ---------------------------------------------------------------- T7-18
def test_t7_18_apply_term_other_paragraph(client, db, material_saved, term_q):
    mid = material_saved
    new = "Query와 Key의 내적으로 점수를 구해요. 그 점수를 소프트맥스(점수를 확률로 바꾸는 함수)에 넣어요."
    use_gen(Stage3Gen([raw(new)], meta=GMETA))
    r = apply(client, mid, term_q, paragraph_id="s2p1")
    assert r.status_code == 200, r.text
    assert r.json()["paragraph_id"] == "s2p1"
    d = detail(client, mid)
    assert para(d, "s2p1") == new and para(d, "s1p2") == S3_ORIG["s1p2"]
    assert next(q for q in d["questions"] if q["id"] == term_q)["applied_pids"] == ["s2p1"]


# ---------------------------------------------------------------- T7-19
def test_t7_19_errors(client, db, material_saved):
    mid = material_saved
    use_gen(NoGen())
    why = insert_question(db, mid, tag="why")
    r = apply(client, mid, why)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "QUESTION_NOT_TERM"
    r = apply(client, mid, 999)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "QUESTION_NOT_FOUND"
    # 다른 자료의 질문
    profile = LearnerProfile(**S3_PROFILE_KW)
    req = MaterialRequest(topic=S3_TOPIC)
    other, _ = db.save_material(req, profile, Material.model_validate(s3_material_dict()), GMETA,
                                prompts.build_prompt(req, profile, [], papers=None))
    oq = insert_question(db, other, tag="term", selected_text="토큰")
    r = apply(client, mid, oq)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "QUESTION_NOT_FOUND"
    # 없는 문단
    tq = insert_question(db, mid, tag="term", selected_text="토큰")
    r = apply(client, mid, tq, paragraph_id="s9p9")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "PARAGRAPH_NOT_FOUND"
    assert count_rows(db, "paragraph_edits") == 0


# ---------------------------------------------------------------- T7-20
def test_t7_20_gemini_503_retries_then_groq(client, store, material_saved, term_q, fake_sleep):
    server = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE")], groq=[groq_ok(raw(TERM_NEW))])
    gen = use_gen(RealGen(server, fake_sleep))
    jid = "job-term-fallback-01"
    r = apply(client, material_saved, term_q, job_id=jid)
    assert r.status_code == 200, r.text
    assert server.count("gemini") == 4 and server.count("groq") == 1
    assert fake_sleep.calls == [2, 4, 8]
    j = r.json()
    assert j["llm"]["fallback"] is True and j["llm"]["model"] == TEST_GROQ_MODEL
    assert j["edit"]["llm_fallback"] is True and j["edit"]["llm_model"] == TEST_GROQ_MODEL
    hist = store.history(jid)
    assert all(h.kind == "apply_term" for h in hist)
    stages = [h.stage for h in hist]
    assert stages.count("waiting_retry") == 3 and "fallback" in stages
    assert hist[-1].state == "done"
    # settings_for("rewrite")의 30초가 넘어감
    rw = settings_for("rewrite")
    assert rw.gemini_timeout_sec == 30
    assert gen.settings_seen[0].gemini_timeout_sec == rw.gemini_timeout_sec
    assert gen.settings_seen[0].groq_timeout_sec == rw.groq_timeout_sec
    assert server.requests["gemini"][0].extensions["timeout"]["read"] == 30
    assert client.get(f"/api/jobs/{jid}").json()["kind"] == "apply_term"


# ---------------------------------------------------------------- T7-21
S1P1 = S3_ORIG["s1p1"]  # "RNN은 단어를 순서대로 처리해서 먼 단어를 잊기 쉬워요 [1]."
GOOD_S1P1 = "RNN(순환 신경망)은 단어를 순서대로 처리해서 먼 단어를 잊기 쉬워요 [1]."
BAD_S1P1 = [
    "RNN(순환 신경망)은 s1p2처럼 단어를 순서대로 처리해서 먼 단어를 잊기 쉬워요 [1].",  # 문단 id
    "RNN(순환 신경망)은 단어를 순서대로 처리해서 먼 단어를 잊기 쉬워요.",              # [1] 사라짐
    "순환 신경망은 단어를 순서대로 처리해서 먼 단어를 잊기 쉬워요 [1].",                # 용어 빠짐
]


@pytest.mark.parametrize("bad", BAD_S1P1)
def test_t7_21_validator_rejects(bad):
    v = make_term_insert_validator(S1P1, "RNN")
    with pytest.raises(ValueError):
        v(raw(bad))
    assert v(raw(GOOD_S1P1)).text == GOOD_S1P1


@pytest.mark.parametrize("bad", BAD_S1P1)
def test_t7_21_rejected_goes_to_other_model(client, db, material_saved, fake_sleep, bad):
    mid = material_saved
    qid = insert_question(db, mid, paragraph_id="s1p1", selected_text="RNN", tag="term", answer="순환 신경망이에요.")
    server = FakeLLMServer(gemini=[gemini_ok(raw(bad))], groq=[groq_ok(raw(GOOD_S1P1))])
    use_gen(RealGen(server, fake_sleep))
    r = apply(client, mid, qid)
    assert r.status_code == 200, r.text
    assert server.count("gemini") == 1 and server.count("groq") == 1 and fake_sleep.calls == []
    assert r.json()["text"] == GOOD_S1P1
    assert r.json()["llm"]["fallback_reason"] == "gemini_invalid_output"


def test_t7_21_both_rejected_502(client, db, material_saved, fake_sleep):
    mid = material_saved
    qid = insert_question(db, mid, paragraph_id="s1p1", selected_text="RNN", tag="term", answer="순환 신경망이에요.")
    server = FakeLLMServer(gemini=[gemini_ok(raw(BAD_S1P1[0]))], groq=[groq_ok(raw(BAD_S1P1[1]))])
    use_gen(RealGen(server, fake_sleep))
    r = apply(client, mid, qid)
    assert r.status_code == 502 and r.json()["detail"]["code"] == "INVALID_OUTPUT"
    assert r.json()["detail"]["message"] == main.MSG_TERM_INVALID
    assert count_rows(db, "paragraph_edits") == 0


def test_t7_21_both_unavailable_503(client, db, material_saved, term_q):
    use_gen(Stage3Gen(exc=llm.LLMUnavailableError(
        LLMMeta(fallback_reason="gemini_timeout", secondary_failure_reason="groq_timeout"))))
    r = apply(client, material_saved, term_q)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "LLM_UNAVAILABLE"
    assert count_rows(db, "paragraph_edits") == 0


# ---------------------------------------------------------------- T7-22
def test_t7_22_applied_pids_and_original(client, db, material_saved, term_q):
    mid = material_saved
    # 먼저 "더 쉽게"로 한 번 고친 뒤 용어 뜻 반영 → 원문 비교의 original_text는 여전히 생성 원문
    easier = "어텐션 가중치는 소프트맥스로 만든 확률이에요. 모든 토큰을 한꺼번에 서로 비교해요."
    use_gen(Stage3Gen([raw(easier)], meta=GMETA))
    assert client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2"}).status_code == 200
    use_gen(Stage3Gen([raw(TERM_NEW)], meta=GMETA))
    j = apply(client, mid, term_q).json()
    assert j["previous_text"] == easier and j["original_text"] == S3_ORIG["s1p2"]
    d = detail(client, mid)
    assert next(q for q in d["questions"] if q["id"] == term_q)["applied_pids"] == ["s1p2"]
    assert d["edits"]["s1p2"]["original_text"] == S3_ORIG["s1p2"]
    assert d["edits"]["s1p2"]["edit_count"] == 2
    client.post(f"/api/materials/{mid}/revert", json={"paragraph_id": "s1p2"})
    d = detail(client, mid)
    assert next(q for q in d["questions"] if q["id"] == term_q)["applied_pids"] == []
    assert para(d, "s1p2") == S3_ORIG["s1p2"]


# ---------------------------------------------------------------- T7-23
def test_t7_23_term_prompt_blocks(client, db, material_saved, term_q):
    mid = material_saved
    gen = use_gen(Stage3Gen([raw(TERM_NEW)], meta=GMETA))
    apply(client, mid, term_q)
    p = gen.prompts[0]
    d = db.get_material_detail(mid)
    ctx = main._find_paragraph(d, "s1p2")
    built = prompts.build_term_insert_prompt("소프트맥스", TERM_ANSWER, ctx, d.topic,
                                             [t.term for t in d.material.terms], main._learner_for(d))
    # 조립 직전 상태(고치기 전)로 다시 만들 수 없으니 블록 구조와 문구로 확인
    assert [b.key for b in built.blocks] == ["principles", "learner", "request", "output"]
    assert built.blocks[3].text == prompts.REWRITE_OUTPUT_FORMAT_TEXT
    assert p.endswith(prompts.REWRITE_OUTPUT_FORMAT_TEXT)
    assert prompts.TERM_INSERT_PRINCIPLES_HEADER in p and prompts.TERM_INSERT_RULE in p
    assert "넣을 용어: «소프트맥스»" in p and f"용어 뜻(학습자가 받은 설명): {TERM_ANSWER}" in p
    assert f"요청: {prompts.TERM_INSERT_REQUEST}" in p
    for title in prompts.BLOCK_TITLES.values():
        assert title in p
    with db.connect() as conn:
        saved = conn.execute("SELECT prompt_text FROM paragraph_edits").fetchone()[0]
    assert saved == p


# ---------------------------------------------------------------- T7-24
def test_t7_24_manual_edit_saved(client, db, material_saved):
    mid = material_saved
    insert_weakness(db, "RNN", material_id=mid)
    before_w = [tuple(r) for r in _weakness_state(db)]
    gen = use_gen(NoGen())
    new = "내가 직접 고친 문단이에요 [1]."
    r = client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s1p1", "text": new})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["changed"] is True and j["text"] == new and j["removed_citations"] == 0
    assert j["original_text"] == S1P1 and j["previous_text"] == S1P1
    assert j["edit"]["kind"] == "manual" and j["edit"]["llm_model"] is None
    assert j["edit"]["llm_fallback"] is False and j["edit"]["question_id"] is None
    assert gen.calls == 0
    d = detail(client, mid)
    assert para(d, "s1p1") == new
    assert d["edits"]["s1p1"]["kind"] == "manual" and d["edits"]["s1p1"]["llm_model"] is None
    with db.connect() as conn:
        row = conn.execute("SELECT kind, llm_provider, llm_model, prompt_text FROM paragraph_edits").fetchone()
    assert tuple(row) == ("manual", None, None, None)
    assert [tuple(r) for r in _weakness_state(db)] == before_w


def test_t7_24_manual_edit_squashes_newlines(client, material_saved):
    r = client.post(f"/api/materials/{material_saved}/edit",
                    json={"paragraph_id": "s1p1", "text": "  줄을\n바꾼   글이에요 [1].  "})
    assert r.json()["text"] == "줄을 바꾼 글이에요 [1]."


def test_t7_24_manual_edit_404(client, material_saved):
    r = client.post(f"/api/materials/{material_saved}/edit", json={"paragraph_id": "s9p9", "text": "글"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "PARAGRAPH_NOT_FOUND"
    r = client.post("/api/materials/999/edit", json={"paragraph_id": "s1p1", "text": "글"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------- T7-25
@pytest.mark.parametrize("text", ["", "   \n\t ", "가" * 2001])
def test_t7_25_manual_edit_422(client, db, material_saved, text):
    r = client.post(f"/api/materials/{material_saved}/edit", json={"paragraph_id": "s1p1", "text": text})
    assert r.status_code == 422
    assert any(d["loc"][-1] == "text" for d in r.json()["detail"])
    assert count_rows(db, "paragraph_edits") == 0


def test_t7_25_manual_edit_2000_ok(client, material_saved):
    r = client.post(f"/api/materials/{material_saved}/edit", json={"paragraph_id": "s1p1", "text": "가" * 2000})
    assert r.status_code == 200


def test_t7_25_same_text_no_row(client, db, material_saved):
    mid = material_saved
    r = client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s1p1", "text": S1P1})
    assert r.status_code == 200 and r.json()["changed"] is False and r.json()["text"] == S1P1
    assert count_rows(db, "paragraph_edits") == 0
    client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s1p1", "text": "바꾼 글 [1]."})
    n = count_rows(db, "paragraph_edits")
    r = client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s1p1", "text": "바꾼  글\n[1]."})
    assert r.json()["changed"] is False and count_rows(db, "paragraph_edits") == n == 1


# ---------------------------------------------------------------- T7-26
def test_t7_26_unknown_citation_removed(client, db):
    d = s3_material_dict()
    d["references"] = [{"n": 1, "title": "A", "url": "https://example.org/1"},
                       {"n": 2, "title": "B", "url": "https://example.org/2"}]
    profile = LearnerProfile(**S3_PROFILE_KW)
    db.save_profile(profile)
    req = MaterialRequest(topic=S3_TOPIC)
    mid, _ = db.save_material(req, profile, Material.model_validate(d), GMETA,
                              prompts.build_prompt(req, profile, [], papers=None))
    r = client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s1p1", "text": "고친 글이에요 [1] [5]. 또 [2]."})
    j = r.json()
    assert j["removed_citations"] == 1
    assert "[5]" not in j["text"] and "[1]" in j["text"] and "[2]" in j["text"]
    assert para(detail(client, mid), "s1p1") == j["text"]


# ---------------------------------------------------------------- T7-27
def test_t7_27_rewrite_after_citation_removed_by_user(client, material_saved):
    mid = material_saved
    r = client.post(f"/api/materials/{mid}/edit",
                    json={"paragraph_id": "s1p1", "text": "RNN은 단어를 차례로 읽어서 먼 단어를 잊어요."})
    assert r.json()["changed"] is True
    easier = "RNN은 단어를 하나씩 읽어서 앞 단어를 잊기 쉬워요."  # [1] 없음
    use_gen(Stage3Gen([raw(easier)], meta=GMETA))  # 진짜 make_rewrite_validator가 돈다
    r = client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p1"})
    assert r.status_code == 200, r.text
    assert r.json()["text"] == easier


# ---------------------------------------------------------------- T7-28
def test_t7_28_revert_restores_original_after_manual(client, material_saved):
    mid = material_saved
    client.post(f"/api/materials/{mid}/edit",
                json={"paragraph_id": "s1p1", "text": "RNN은 단어를 차례로 읽어서 먼 단어를 잊어요."})
    use_gen(Stage3Gen([raw("RNN은 단어를 하나씩 읽어서 앞 단어를 잊기 쉬워요.")], meta=GMETA))
    client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p1"})
    r = client.post(f"/api/materials/{mid}/revert", json={"paragraph_id": "s1p1"})
    assert r.json()["text"] == S1P1 and r.json()["reverted_count"] == 2
    d = detail(client, mid)
    assert para(d, "s1p1") == S1P1 and "s1p1" not in d["edits"]


def test_t7_28_revert_only_manual(client, material_saved):
    mid = material_saved
    client.post(f"/api/materials/{mid}/edit", json={"paragraph_id": "s2p1", "text": "내 글이에요."})
    r = client.post(f"/api/materials/{mid}/revert", json={"paragraph_id": "s2p1"})
    assert r.json()["text"] == S3_ORIG["s2p1"] and r.json()["reverted_count"] == 1
    assert para(detail(client, mid), "s2p1") == S3_ORIG["s2p1"]

