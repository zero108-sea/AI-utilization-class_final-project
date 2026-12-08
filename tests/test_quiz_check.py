"""T-QC1~T-QC18: 퀴즈 정답 검산 (5단계 설계 9.2.1, 14절). Groq는 가짜, DB는 임시 파일.

config.QUIZ_CHECK_DROP은 2026-12-03에 사용자가 True로 켰다(설계 문서의 "기본 False"는 옛 내용).
빼기·표시 두 경로는 monkeypatch로 각각 확인한다.
"""

from __future__ import annotations

import functools
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, db as dbmod, llm, main, quiz_check as qc
from app.config import Settings
from app.db import Database
from app.schemas import LLMMeta, Material, ProgressEvent
from tests.conftest import (
    S3_PROFILE_KW, TEST_GEMINI_KEY, TEST_GROQ_KEY, TEST_GROQ_MODEL, FakeClock, FakeLLMServer, Stage3Gen,
    count_rows, error_resp, groq_ok, s3_material_dict, use_gen,
)

NEG = 1  # 부정형 문항 번호(0부터)
SHORT = 2  # 단답 문항 번호(0부터)
QUIZ = [
    {"q": "첫째 질문?", "choices": ["가1", "나1", "다1", "라1"], "answer": 1, "explanation": "해설표식1",
     "source_paragraph": "s1p2"},
    {"q": "점수 설명으로 알맞지 않은 것은?", "choices": ["가2", "나2", "다2", "라2"], "answer": 2,
     "explanation": "해설표식2", "source_paragraph": "s2p1"},
    {"q": "단답질문표식?", "choices": [], "answer": "단답정답표식", "explanation": "해설표식3",
     "source_paragraph": "s1p1"},
    {"q": "넷째 질문?", "choices": ["가4", "나4", "다4", "라4"], "answer": 0, "explanation": "해설표식4",
     "source_paragraph": "s1p2"},
    {"q": "다섯째 질문?", "choices": ["가5", "나5", "다5", "라5"], "answer": 3, "explanation": "해설표식5",
     "source_paragraph": "s2p1"},
]
RIGHT = {1: "B", 2: "C", 4: "A", 5: "D"}  # 문항 번호(1부터) → 표시된 정답. 3번은 단답이라 없음
LABELS = {1: "ABCD", 2: "ABCD", 4: "ABCD"}
META = LLMMeta(provider="gemini", model="gemini-test-model", elapsed_ms=5000)
JOB = "quizcheck-0001"
BODY = {"topic": "트랜스포머", "level": "beginner"}  # 6단계: level 필수
PARAS = {"s1p1": "문단가", "s1p2": "문단나", "s2p1": "문단다"}


def material_dict(quiz=None) -> dict:
    return {**s3_material_dict(), "quiz": json.loads(json.dumps(quiz or QUIZ))}


def make_material(quiz=None) -> Material:
    return Material.model_validate(material_dict(quiz))


def answers(**wrong) -> str:
    """answers(n1="A") → 1번만 A, 나머지는 표시된 정답인 검산 응답."""
    picked = {**RIGHT, **{int(k[1:]): v for k, v in wrong.items()}}
    return json.dumps({"answers": [{"no": n, "choice": c} for n, c in picked.items()]})


def check(raw=None, *, exc=None, quiz=None, meta=META, settings=None, on_start=None):
    gen = Stage3Gen([raw if raw is not None else answers()], exc=exc)
    m = make_material(quiz)
    out, info = qc.check_quiz(m, meta, on_start, gen=gen, settings=settings or Settings(groq_api_key="K"))
    return m, out, info, gen


def server_gen(server, sleep=None):
    """실제 llm.generate_json을 가짜 HTTP 서버에 연결."""
    def no_sleep(sec):
        raise AssertionError("검산은 재시도 대기를 하지 않아야 함")
    return functools.partial(llm.generate_json, http=server.client(), sleep=sleep or no_sleep)


def drop(monkeypatch, on: bool):
    monkeypatch.setattr(config, "QUIZ_CHECK_DROP", on)


# ---------------------------------------------------------------------------
# 프롬프트·호출
# ---------------------------------------------------------------------------
# T-QC1
def test_qc1_prompt_has_no_answers():
    built = qc.build_quiz_check_prompt(make_material().quiz, PARAS)
    text = built.full_text
    assert [b.key for b in built.blocks] == ["principles", "learner", "request", "output"]
    for i in range(1, 5):
        assert f"## [{i}. " in text
    for q in (QUIZ[0], QUIZ[NEG], QUIZ[3], QUIZ[4]):
        assert q["q"] in text and all(c in text for c in q["choices"])
    for bad in ("해설표식", "단답질문표식", "단답정답표식", "explanation", '"answer"', "source_paragraph",
                "s1p1", "s1p2", "s2p1", "입문", "심화"):
        assert bad not in text, bad
    request = {b.key: b.text for b in built.blocks}["request"]
    assert request.split("\n\n")[0] == "문항 1\n근거 글: 문단나\n질문: 첫째 질문?\nA. 가1\nB. 나1\nC. 다1\nD. 라1"
    assert [p.split("\n")[0] for p in request.split("\n\n")] == ["문항 1", "문항 2", "문항 4", "문항 5"]
    assert "문단가" not in text  # 단답의 근거 글은 보내지 않음


def test_qc1_prompt_same_when_only_answers_differ():
    other = json.loads(json.dumps(QUIZ))
    for q in other:
        q["answer"] = (q["answer"] + 1) % 4 if q["choices"] else "다른 단답"
        q["explanation"] = "다른 해설"
    a, b = (qc.build_quiz_check_prompt(make_material(q).quiz, PARAS).full_text for q in (QUIZ, other))
    assert a == b


# T-QC2
def test_qc2_call_args():
    _, _, info, gen = check()
    assert len(gen.calls) == 1 and info.asked == 4
    c = gen.calls[0]
    assert c["prefer"] == "groq" and c["allow_fallback"] is False
    s = c["settings"]
    assert (s.groq_timeout_sec, s.groq_max_tokens, s.temperature, s.groq_reasoning_effort) == (15, 2048, 0, "low")


def test_qc2_real_generate_json_success(settings):
    server = FakeLLMServer(groq=[groq_ok(answers())])  # gemini가 불리면 AssertionError
    _, info = qc.check_quiz(make_material(), META, gen=server_gen(server), settings=settings)
    assert (info.status, info.model) == ("checked", TEST_GROQ_MODEL)
    assert (server.count("groq"), server.count("gemini")) == (1, 0)
    body = json.loads(server.requests["groq"][0].content)
    assert body["reasoning_effort"] == "low" and body["temperature"] == 0
    assert "해설표식" not in json.dumps(body, ensure_ascii=False)


# T-QC2 + T-QC8: 실제 llm.generate_json이 만드는 실패 사유 이름까지
@pytest.mark.parametrize("resp,reason", [
    (error_resp(503), "groq_unavailable"), (error_resp(429), "groq_rate_limited"),
    (error_resp(401), "groq_auth_error"), (httpx.ReadTimeout, "groq_timeout"),
    (groq_ok("JSON이 아님"), "groq_invalid_output"),
    (groq_ok('{"answers": [{"no": 1, "choice": "B"}]}'), "groq_invalid_output"),
])
def test_qc2_failures_groq_once_gemini_zero(settings, caplog, resp, reason):
    caplog.set_level("DEBUG")
    server = FakeLLMServer(groq=[resp])
    m = make_material()
    out, info = qc.check_quiz(m, META, gen=server_gen(server), settings=settings)
    assert (server.count("groq"), server.count("gemini")) == (1, 0)
    assert (info.status, info.reason, info.message) == ("failed", reason, qc.MSG_FAILED)
    assert out == m and info.dropped == [] and info.flagged == []
    assert TEST_GROQ_KEY not in caplog.text and TEST_GEMINI_KEY not in caplog.text


# T-QC3 (make_solver_validator는 14.3절대로 {번호: 글자들})
def _ans(*pairs) -> str:
    return json.dumps({"answers": [{"no": n, "choice": c} for n, c in pairs]})


@pytest.mark.parametrize("raw,expected", [
    (_ans((1, "A"), (2, "D"), (4, "C")), {1: "A", 2: "D", 4: "C"}),
    (_ans((4, "c."), (1, "b"), (2, " B) ")), {1: "B", 2: "B", 4: "C"}),
    (_ans((1, "?"), (2, "A"), (4, "?")), {1: "?", 2: "A", 4: "?"}),
    ("```json\n" + _ans((1, "A"), (2, "A"), (4, "A")) + "\n```", {1: "A", 2: "A", 4: "A"}),
])
def test_qc3_validator_ok(raw, expected):
    assert qc.make_solver_validator(LABELS)(raw) == expected


@pytest.mark.parametrize("raw", [
    _ans((1, "A"), (2, "A")),  # 빠짐
    _ans((1, "A"), (2, "A"), (4, "A"), (4, "A")),  # 중복
    _ans((1, "A"), (2, "A"), (3, "A"), (4, "A")),  # 묻지 않은 번호
    _ans((1, "A"), (2, "A"), (4, "E")),  # 보기 밖 글자
    _ans((1, 1), (2, "A"), (4, "A")),  # 숫자 답
    _ans((1, "AB"), (2, "A"), (4, "A")),
    _ans((1, ""), (2, "A"), (4, "A")),
    _ans((1, None), (2, "A"), (4, "A")),
    _ans(("1", "A"), (2, "A"), (4, "A")),
    _ans((True, "A"), (2, "A"), (4, "A")),
    '{"answers": {"1": "A"}}', '{"answers": ["A", "B", "C"]}', "{}", "[]", "A, B, C", "",
])
def test_qc3_validator_rejects(raw):
    with pytest.raises(ValueError):
        qc.make_solver_validator(LABELS)(raw)


def test_qc3_labels_follow_choice_count():
    """보기가 2개인 문항에 C라고 답하면 형식 오류."""
    with pytest.raises(ValueError):
        qc.make_solver_validator({1: "AB"})(_ans((1, "C")))


# ---------------------------------------------------------------------------
# 빼기·표시 규칙
# ---------------------------------------------------------------------------
# T-QC4
@pytest.mark.parametrize("on", [True, False])
def test_qc4_all_match(monkeypatch, on):
    drop(monkeypatch, on)
    m, out, info, _ = check()
    assert out == m
    assert (info.status, info.reason, info.dropped, info.flagged, info.message) == ("checked", None, [], [], "")


# T-QC5
def test_qc5_drop_one(monkeypatch):
    drop(monkeypatch, True)
    m, out, info, _ = check(answers(n1="A"))
    assert [q.q for q in out.quiz] == [QUIZ[i]["q"] for i in (1, 2, 3, 4)]
    [d] = info.dropped
    assert (d.original_index, d.solved) == (0, 0) and d.item == m.quiz[0]
    assert info.flagged == [] and info.message == "정답을 다시 풀어 본 결과가 달랐던 1문항은 뺐어요."


def test_qc5_drop_two_boundary(monkeypatch):
    drop(monkeypatch, True)
    _, out, info, _ = check(answers(n1="A", n5="A"))
    assert [q.q for q in out.quiz] == [QUIZ[i]["q"] for i in (1, 2, 3)]  # 단답 포함 3문항
    assert [(d.original_index, d.solved) for d in info.dropped] == [(0, 0), (4, 0)] and info.flagged == []
    assert "2문항은 뺐어요" in info.message


def test_qc5_three_mismatches_keep_all(monkeypatch):
    drop(monkeypatch, True)
    m, out, info, _ = check(answers(n1="A", n4="B", n5="A"))
    assert out == m and info.dropped == []
    assert [(f.quiz_index, f.kind, f.solved) for f in info.flagged] == [
        (0, "mismatch", 0), (3, "mismatch", 1), (4, "mismatch", 0)]
    assert info.message == ("정답이 확실하지 않은 3문항에 '정답 확인 필요'를 붙였어요. "
                            "해설과 관련 문단을 함께 읽어 주세요.")


def test_qc5_three_item_quiz_never_drops(monkeypatch):
    """원래 3문항인 자료는 하나만 빼도 2문항이라 빼지 않고 표시."""
    drop(monkeypatch, True)
    raw = _ans((1, "A"), (2, "C"))
    m, out, info, _ = check(raw, quiz=QUIZ[:3])
    assert out == m and info.dropped == [] and [f.quiz_index for f in info.flagged] == [0]


# T-QC6
@pytest.mark.parametrize("on", [True, False])
def test_qc6_unsure_flagged_not_dropped(monkeypatch, on):
    drop(monkeypatch, on)
    m, out, info, _ = check(answers(n4="?"))
    assert out == m and info.dropped == []
    assert [(f.quiz_index, f.kind, f.solved) for f in info.flagged] == [(3, "unsure", None)]


def test_qc6_flag_index_after_drop(monkeypatch):
    drop(monkeypatch, True)
    _, out, info, _ = check(answers(n1="A", n4="?"))
    [f] = info.flagged
    assert (f.quiz_index, f.kind) == (2, "unsure") and out.quiz[f.quiz_index].q == "넷째 질문?"
    assert [d.original_index for d in info.dropped] == [0]
    assert "1문항은 뺐어요. 정답이 확실하지 않은 1문항" in info.message


def test_qc6_flag_index_not_shifted_when_dropped_item_is_behind(monkeypatch):
    drop(monkeypatch, True)
    _, out, info, _ = check(answers(n2="?", n5="A"))
    assert [f.quiz_index for f in info.flagged] == [1] and out.quiz[1].q == QUIZ[1]["q"] and len(out.quiz) == 4


# T-QC7
def test_qc7_input_unchanged_rest_identical(monkeypatch):
    drop(monkeypatch, True)
    m, out, _, _ = check(answers(n1="A", n5="A"))
    assert m == make_material() and len(m.quiz) == 5
    assert out.model_dump(exclude={"quiz"}) == m.model_dump(exclude={"quiz"})
    assert out.quiz[1].answer == "단답정답표식"
    out.sections[0].paragraphs[0].text = "바꿈"
    out.quiz[0].q = "바꿈"
    assert m == make_material()  # 깊은 복사


# T-QC8
@pytest.mark.parametrize("exc,reason", [
    (llm.LLMUnavailableError(LLMMeta(fallback_reason="groq_timeout")), "groq_timeout"),
    (llm.LLMUnavailableError(LLMMeta(fallback_reason="groq_rate_limited")), "groq_rate_limited"),
    (llm.LLMUnavailableError(LLMMeta(fallback_reason="groq_unavailable")), "groq_unavailable"),
    (llm.LLMInvalidOutputError(LLMMeta(fallback_reason="groq_invalid_output"), "x"), "groq_invalid_output"),
    (RuntimeError("비밀문항글 K-SECRET"), "internal"),
])
def test_qc8_errors_do_not_escape(caplog, exc, reason):
    caplog.set_level("DEBUG")
    m, out, info, gen = check(exc=exc)
    assert len(gen.calls) == 1 and out == m
    assert (info.status, info.reason, info.asked, info.message) == ("failed", reason, 4, qc.MSG_FAILED)
    assert info.dropped == [] and info.flagged == []
    assert "비밀문항글" not in caplog.text and "K-SECRET" not in caplog.text


def test_qc8_skipped_without_call():
    m, out, info, gen = check(settings=Settings(gemini_api_key="G"))
    assert gen.calls == [] and out == m
    assert (info.status, info.reason, info.message) == ("skipped", "groq_no_key", qc.MSG_NO_KEY)
    m, out, info, gen = check(quiz=[QUIZ[SHORT]])
    assert gen.calls == [] and out == m
    assert (info.status, info.reason, info.message) == ("skipped", "no_choice_items", "")


def test_qc8_on_start_only_when_calling():
    seen = []
    check(on_start=lambda: seen.append(1))
    assert seen == [1]
    check(on_start=lambda: seen.append(1), settings=Settings())
    check(on_start=lambda: seen.append(1), quiz=[QUIZ[SHORT]])
    assert seen == [1]

    def boom():
        raise RuntimeError("진행 표시 오류")
    assert check(on_start=boom)[2].status == "checked"


# T-QC15 (함수)
@pytest.mark.parametrize("provider,model,same", [
    ("groq", "openai/gpt-oss-120b", True), ("groq", "다른 모델", False), ("gemini", "openai/gpt-oss-120b", False)])
def test_qc15_same_model(provider, model, same):
    _, _, info, gen = check(meta=LLMMeta(provider=provider, model=model, fallback=True))
    assert len(gen.calls) == 1 and info.status == "checked" and info.same_model is same


# T-QC16
def test_qc16_negative_item(monkeypatch):
    drop(monkeypatch, True)
    rule = qc.build_quiz_check_prompt(make_material().quiz, PARAS).blocks[0].text
    assert '"알맞지 않은 것"' in rule and "설명이 틀린 보기가 정답" in rule
    _, out, info, _ = check()
    assert len(out.quiz) == 5 and info.flagged == []  # 일치: 뒤집지 않음
    _, out, info, _ = check(answers(n2="A"))
    assert [(d.original_index, d.solved) for d in info.dropped] == [(NEG, 0)] and len(out.quiz) == 4


# T-QC17 (설계의 기본 False → 사용자가 2026-12-03에 True로 결정)
def test_qc17_default_is_drop():
    assert config.QUIZ_CHECK_DROP is True
    _, out, info, _ = check(answers(n1="A"))
    assert len(out.quiz) == 4 and len(info.dropped) == 1


def test_qc17_flag_only_mode(monkeypatch):
    drop(monkeypatch, False)
    m, out, info, _ = check(answers(n1="A"))
    assert out == m and info.dropped == []
    assert [(f.quiz_index, f.kind, f.solved) for f in info.flagged] == [(0, "mismatch", 0)]
    _, out, info, _ = check(answers(n1="A", n2="A", n4="B", n5="A"))
    assert out == m and len(info.flagged) == 4


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def use_checker(raw=None, *, exc=None, settings=None):
    gen = Stage3Gen([raw if raw is not None else answers()], exc=exc)
    main.app.dependency_overrides[main.get_quiz_checker] = lambda: functools.partial(
        qc.check_quiz, gen=gen, settings=settings or Settings(groq_api_key="K"))
    return gen


@pytest.fixture
def client(db):
    from app.schemas import LearnerProfile
    db.save_profile(LearnerProfile(**S3_PROFILE_KW))
    return TestClient(main.app)


def body_gen(quiz=None, meta=META):
    ev = ProgressEvent(stage="calling", provider="gemini", model="gemini-test-model", max_retries=3, attempt=1)
    return use_gen(Stage3Gen([json.dumps(material_dict(quiz), ensure_ascii=False)], meta=meta, events=[ev]))


def create(client, **kw):
    r = client.post("/api/materials", json={**BODY, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def stored(db, mid) -> dict:
    with db.connect() as conn:
        return dict(conn.execute("SELECT * FROM materials WHERE id=?", (mid,)).fetchone())


def post_quiz(client, mid, qi, answer, attempt_no=None, mode="full", **kw):
    return client.post(f"/api/materials/{mid}/quiz-result",
                       json={"attempt_no": attempt_no, "mode": mode, "quiz_index": qi, "answer": answer, **kw})


def restart(db_path):
    main.app.dependency_overrides[main.get_db] = lambda: Database(db_path, now=FakeClock())


# T-QC9
@pytest.mark.parametrize("on,n,dropped,flagged", [(True, 4, 1, 0), (False, 5, 0, 1)])
def test_qc9_create_saves_and_restores(client, db, db_path, monkeypatch, on, n, dropped, flagged):
    drop(monkeypatch, on)
    gen = body_gen()
    cgen = use_checker(answers(n1="A"))
    preview = client.post("/api/prompt/preview", json=BODY).json()["prompt"]
    assert cgen.calls == []  # 미리보기는 검산하지 않음
    d = create(client)
    assert len(gen.calls) == 1 and len(cgen.calls) == 1
    for bad in ("경영학과 2학년", "해설표식", "단답정답표식"):
        assert bad not in cgen.prompts[0]
    assert d["material"]["sections"][0]["paragraphs"][1]["text"] in cgen.prompts[0]
    row = stored(db, d["id"])
    assert preview == gen.prompts[0] == row["prompt_text"]  # 미리보기 == 생성 그대로
    assert json.loads(row["material_json"])["quiz"] == d["material"]["quiz"] and len(d["material"]["quiz"]) == n
    check_info = d["llm"]["quiz_check"]
    assert (len(check_info["dropped"]), len(check_info["flagged"])) == (dropped, flagged)
    assert check_info["status"] == "checked" and check_info["asked"] == 4 and check_info["message"]
    # 본문 모델 기록에는 섞이지 않음
    assert (d["llm"]["provider"], d["llm"]["model"], d["llm"]["elapsed_ms"], d["llm"]["fallback"]) == (
        "gemini", "gemini-test-model", 5000, False)
    assert client.get(f"/api/materials/{d['id']}").json()["llm"]["quiz_check"] == check_info
    restart(db_path)
    again = client.get(f"/api/materials/{d['id']}").json()
    assert again["llm"]["quiz_check"] == check_info and again["material"]["quiz"] == d["material"]["quiz"]


# T-QC10
@pytest.mark.parametrize("exc,reason", [
    (llm.LLMUnavailableError(LLMMeta(fallback_reason="groq_timeout")), "groq_timeout"),
    (llm.LLMInvalidOutputError(LLMMeta(fallback_reason="groq_invalid_output"), "x"), "groq_invalid_output"),
    (RuntimeError("x"), "internal")])
def test_qc10_check_failure_still_saves(client, db, exc, reason):
    body_gen()
    use_checker(exc=exc)
    d = create(client, job_id=JOB)
    assert d["saved"] is True and len(d["material"]["quiz"]) == 5 and count_rows(db, "materials") == 1
    q = client.get(f"/api/materials/{d['id']}").json()["llm"]["quiz_check"]
    assert (q["status"], q["reason"], q["message"]) == ("failed", reason, qc.MSG_FAILED)
    assert client.get(f"/api/jobs/{JOB}").json()["state"] == "done"


def test_qc10_checker_bug_still_saves(client, db):
    body_gen()

    def boom(*a, **kw):
        raise RuntimeError("검산기 버그")
    main.app.dependency_overrides[main.get_quiz_checker] = lambda: boom
    d = create(client)
    assert (d["llm"]["quiz_check"]["status"], d["llm"]["quiz_check"]["reason"]) == ("failed", "internal")
    assert len(json.loads(stored(db, d["id"])["material_json"])["quiz"]) == 5


def test_qc10_default_checker_without_key(client):
    """override하지 않은 기본 검산기: 테스트 환경은 Groq 키가 비어 있어 호출 없이 skipped."""
    gen = body_gen()
    assert main.get_quiz_checker() is qc.check_quiz
    d = create(client)
    assert len(gen.calls) == 1 and d["llm"]["quiz_check"]["reason"] == "groq_no_key"


# T-QC11
def test_qc11_progress(client, store):
    body_gen()
    use_checker(answers(n1="A"))
    create(client, job_id=JOB)
    hist = store.history(JOB)
    assert [h.stage for h in hist] == ["starting", "calling", "checking_quiz", "saving", "done"]
    assert hist[2].message == "퀴즈 정답을 다시 풀어 확인하고 있어요"


@pytest.mark.parametrize("quiz,settings", [(None, Settings()), ([QUIZ[SHORT]], Settings(groq_api_key="K"))])
def test_qc11_no_stage_when_skipped(client, store, quiz, settings):
    body_gen(quiz)
    cgen = use_checker(settings=settings)
    create(client, job_id=JOB)
    assert cgen.calls == [] and [h.stage for h in store.history(JOB)] == ["starting", "calling", "saving", "done"]


# T-QC12
def test_qc12_old_row_without_quiz_check(client, db, db_path):
    body_gen()
    use_checker()
    mid = create(client)["id"]
    with db.connect() as conn:
        meta = json.loads(conn.execute("SELECT llm_meta_json FROM materials WHERE id=?", (mid,)).fetchone()[0])
        del meta["quiz_check"]
        conn.execute("UPDATE materials SET llm_meta_json=? WHERE id=?", (json.dumps(meta), mid))
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2  # 7단계: SCHEMA_VERSION 2
    # 8단계 D8-9: MATERIAL_VERSION 3. quiz_check 없는 옛 행도 읽힘(이 테스트의 의도)
    assert dbmod.MATERIAL_VERSION == 3 and stored(db, mid)["material_version"] == 3
    restart(db_path)
    det = client.get(f"/api/materials/{mid}")
    assert det.status_code == 200 and det.json()["llm"]["quiz_check"] is None
    assert [i["id"] for i in client.get("/api/materials").json()["items"]] == [mid]
    r = post_quiz(client, mid, 0, 0).json()
    assert r["is_correct"] is False and r["weakness"] is not None and r["weakness_skipped"] is False
    assert "(정답 확인 필요)" not in client.get(f"/api/materials/{mid}/export").text


# T-QC13
def test_qc13_flagged_wrong_no_weakness(client, db, db_path, monkeypatch):
    drop(monkeypatch, False)
    body_gen()
    use_checker(answers(n1="A", n4="?"))
    mid = create(client)["id"]
    r = post_quiz(client, mid, 0, 0)  # 불일치 표시 문항을 틀림
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["status"], d["is_correct"], d["weakness"], d["weakness_status"], d["weakness_skipped"]) == (
        "saved", False, None, None, True)
    no = d["attempt_no"]
    d = post_quiz(client, mid, 3, 1, no).json()  # "?" 표시 문항을 틀림
    assert d["weakness"] is None and d["weakness_skipped"] is True
    assert d["review_indices"] == [0, 3]  # 점수·복습에는 들어감
    assert count_rows(db, "weaknesses") == 0 and count_rows(db, "quiz_results") == 2
    with db.connect() as conn:
        rows = conn.execute("SELECT is_correct, weakness_id FROM quiz_results").fetchall()
    assert [tuple(r) for r in rows] == [(0, None), (0, None)]
    d = post_quiz(client, mid, 0, 0, no).json()  # 같은 답 다시 보내기
    assert d["status"] == "already_answered" and d["weakness_skipped"] is True
    d = post_quiz(client, mid, 1, 0, no).json()  # 표시 없는 문항은 지금처럼
    assert d["weakness"] is not None and d["weakness_status"] == "created" and d["weakness_skipped"] is False
    assert count_rows(db, "weaknesses") == 1
    # 서버 재시작 뒤 복습에서도 같은 규칙
    restart(db_path)
    assert [f["quiz_index"] for f in
            client.get(f"/api/materials/{mid}").json()["llm"]["quiz_check"]["flagged"]] == [0, 3]
    d = post_quiz(client, mid, 0, 0, mode="review").json()
    assert d["weakness_skipped"] is True and count_rows(db, "weaknesses") == 1


def test_qc13_flagged_right_is_not_skipped(client, db, monkeypatch):
    drop(monkeypatch, False)
    body_gen()
    use_checker(answers(n1="A"))
    d = post_quiz(client, create(client)["id"], 0, 1).json()
    assert d["is_correct"] is True and d["weakness_skipped"] is False and d["weakness"] is None


def test_qc13_uses_saved_index_after_drop(client, db, monkeypatch):
    """1번이 빠지고 원래 4번이 '?' → 저장된 번호 2만 약점을 건너뛰고 원래 번호 3은 기록한다."""
    drop(monkeypatch, True)
    body_gen()
    use_checker(answers(n1="A", n4="?"))
    d = create(client)
    assert d["material"]["quiz"][2]["q"] == "넷째 질문?"
    r = post_quiz(client, d["id"], 2, 1).json()
    assert r["weakness_skipped"] is True and count_rows(db, "weaknesses") == 0
    r = post_quiz(client, d["id"], 3, 0, r["attempt_no"]).json()
    assert r["weakness_skipped"] is False and count_rows(db, "weaknesses") == 1


# T-QC14
def test_qc14_four_item_score_and_other_material(client, db, monkeypatch):
    drop(monkeypatch, True)
    body_gen()
    use_checker()
    old = create(client)["id"]
    post_quiz(client, old, 0, 0)

    def snapshot():
        with db.connect() as conn:
            return (tuple(conn.execute("SELECT * FROM materials WHERE id=?", (old,)).fetchone()),
                    [tuple(r) for r in conn.execute("SELECT * FROM quiz_results WHERE material_id=?", (old,))])
    before = snapshot()
    use_checker(answers(n1="A"))
    d = create(client)
    assert snapshot() == before
    no = None
    for qi, a in enumerate([2, "단답정답표식", 0, 3]):
        r = post_quiz(client, d["id"], qi, a, no)
        assert r.status_code == 200, r.text
        no = r.json()["attempt_no"]
    assert r.json()["attempt"]["complete"] is True and r.json()["attempt"]["score"] == 4
    card = next(i for i in client.get("/api/materials").json()["items"] if i["id"] == d["id"])
    assert (card["last_quiz"]["score"], card["last_quiz"]["total"]) == (4, 4)
    r = post_quiz(client, d["id"], 4, 0, no)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "QUIZ_ITEM_NOT_FOUND"


# T-QC15 (API)
def test_qc15_groq_fallback_body(client):
    body_gen(meta=LLMMeta(provider="groq", model="openai/gpt-oss-120b", fallback=True,
                          fallback_reason="gemini_unavailable_after_retries"))
    cgen = use_checker()
    d = create(client)
    assert len(cgen.calls) == 1
    assert d["llm"]["quiz_check"]["status"] == "checked" and d["llm"]["quiz_check"]["same_model"] is True
    assert d["llm"]["fallback_reason"] == "gemini_unavailable_after_retries"


# T-QC18
def test_qc18_export(client, db, monkeypatch):
    drop(monkeypatch, False)
    body_gen()
    use_checker(answers(n4="?"))
    flagged = client.get(f"/api/materials/{create(client)['id']}/export").text
    use_checker(settings=Settings())
    plain_id = create(client)["id"]
    with db.connect() as conn:  # 옛 자료: quiz_check 키 없음
        meta = json.loads(stored(db, plain_id)["llm_meta_json"])
        del meta["quiz_check"]
        conn.execute("UPDATE materials SET llm_meta_json=? WHERE id=?", (json.dumps(meta), plain_id))
        conn.commit()
    old = client.get(f"/api/materials/{plain_id}/export").text
    assert old[old.index("## 정답과 해설"):].split("\n\n")[1].rstrip("\n") == (
        "1. 정답: ② 나1 — 해설표식1 (다시 읽기: 1. 왜 어텐션인가)\n"
        "2. 정답: ③ 다2 — 해설표식2 (다시 읽기: 2. Q·K·V 계산)\n"
        "3. 정답: 단답정답표식 — 해설표식3 (다시 읽기: 1. 왜 어텐션인가)\n"
        "4. 정답: ① 가4 — 해설표식4 (다시 읽기: 1. 왜 어텐션인가)\n"
        "5. 정답: ④ 라5 — 해설표식5 (다시 읽기: 2. Q·K·V 계산)")
    diff = [(a, b) for a, b in zip(old.splitlines(), flagged.splitlines()) if a != b]
    [(a, b)] = diff
    assert a.startswith("4. 정답:") and b == a + " (정답 확인 필요)"
    assert len(old.splitlines()) == len(flagged.splitlines())
