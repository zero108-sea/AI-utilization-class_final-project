"""T-RW1~T-RW9: POST /api/materials/{id}/rewrite, /revert (더 쉽게·되돌리기). 실제 LLM 호출 없음."""

from __future__ import annotations

import dataclasses
import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from app import llm, main, prompts
from app.db import Database
from app.schemas import LLMAttempt, LLMMeta, ProgressEvent, make_rewrite_validator
from tests.conftest import (
    S3_ORIG,
    TEST_GEMINI_KEY,
    TEST_GEMINI_MODEL,
    TEST_GROQ_KEY,
    TEST_GROQ_MODEL,
    FakeLLMServer,
    Stage3Gen,
    count_rows,
    error_resp,
    gemini_ok,
    groq_ok,
    use_gen,
)

ORIG = S3_ORIG["s1p2"]
NEW1 = "어텐션 가중치는 소프트맥스로 만든 확률이에요. 모든 토큰을 한꺼번에 서로 비교해요."
NEW2 = "어텐션 가중치는 확률이에요. 소프트맥스로 만들어요. 모든 토큰을 한꺼번에 비교해요."
GMETA = LLMMeta(provider="gemini", model="gemini-test-model", elapsed_ms=2000)


def raw(text):
    return json.dumps({"text": text}, ensure_ascii=False)


@pytest.fixture
def client():
    return TestClient(main.app)


def rewrite(client, mid, pid="s1p2", sel="", **extra):
    return client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": pid, "selected_text": sel, **extra})


def revert(client, mid, pid="s1p2"):
    return client.post(f"/api/materials/{mid}/revert", json={"paragraph_id": pid})


def para(detail, pid):
    return next(p["text"] for s in detail["material"]["sections"] for p in s["paragraphs"] if p["id"] == pid)


# T-RW1
def test_rewrite_ok(client, db, material_saved):
    mid = material_saved
    gen = use_gen(Stage3Gen([raw(NEW1)], meta=GMETA))
    r = rewrite(client, mid)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["paragraph_id"] == "s1p2"
    assert d["text"] == NEW1 and d["original_text"] == ORIG and d["previous_text"] == ORIG
    assert d["edit"]["edit_count"] == 1 and d["edit"]["original_text"] == ORIG
    assert d["edit"]["llm_model"] == "gemini-test-model" and d["edit"]["llm_fallback"] is False
    assert d["llm"]["provider"] == "gemini"
    c = gen.calls[0]
    assert c["prefer"] == "gemini"
    assert c["settings"].gemini_timeout_sec == 30
    assert c["settings"].groq_reasoning_effort == ""
    assert tuple(c["settings"].retry_delays) == (2, 4, 8)
    with db.connect() as conn:
        stored = conn.execute("SELECT prompt_text FROM paragraph_edits").fetchone()[0]
    assert stored == c["prompt"]
    det = client.get(f"/api/materials/{mid}").json()
    assert para(det, "s1p2") == NEW1
    assert det["edits"]["s1p2"]["original_text"] == ORIG
    assert det["edits"]["s1p2"] == d["edit"]
    assert client.get("/api/materials").json()["items"][0]["edit_count"] == 1


# T-RW2
def test_second_rewrite_keeps_first_original(client, db, material_saved):
    mid = material_saved
    use_gen(Stage3Gen([raw(NEW1)], meta=GMETA))
    rewrite(client, mid)
    gen = use_gen(Stage3Gen([raw(NEW2)], meta=GMETA))
    r = rewrite(client, mid)
    assert r.status_code == 200, r.text
    d = r.json()
    p = gen.calls[0]["prompt"]
    assert f"처음 원문(사실 기준): {ORIG}" in p.splitlines()
    assert f"고칠 글(지금 보이는 글): {NEW1}" in p.splitlines()
    assert d["previous_text"] == NEW1 and d["original_text"] == ORIG
    assert d["edit"]["edit_count"] == 2 and d["edit"]["original_text"] == ORIG
    det = client.get(f"/api/materials/{mid}").json()
    assert para(det, "s1p2") == NEW2 and det["edits"]["s1p2"]["original_text"] == ORIG
    # 첫 고침 프롬프트는 '고칠 글(처음 원문, 사실 기준)' 한 줄 형식
    with db.connect() as conn:
        first = conn.execute("SELECT prompt_text FROM paragraph_edits ORDER BY id").fetchone()[0]
    assert f"고칠 글(처음 원문, 사실 기준): {ORIG}" in first.splitlines()


# T-RW3
def test_revert(client, db, material_saved):
    mid = material_saved
    use_gen(Stage3Gen([raw(NEW1), raw(NEW2)], meta=GMETA))
    rewrite(client, mid)
    rewrite(client, mid)
    r = revert(client, mid)
    assert r.status_code == 200
    # 7단계 3.7절: 응답에 그 문단 형광펜 목록과 지운 개수가 더해짐(형광펜 없으면 [], 0)
    assert r.json() == {"paragraph_id": "s1p2", "text": ORIG, "reverted_count": 2,
                        "highlights": [], "highlights_removed": 0}
    det = client.get(f"/api/materials/{mid}").json()
    assert det["edits"] == {} and para(det, "s1p2") == ORIG
    assert client.get("/api/materials").json()["items"][0]["edit_count"] == 0
    assert count_rows(db, "paragraph_edits") == 2
    r2 = revert(client, mid)
    assert r2.status_code == 200 and r2.json()["reverted_count"] == 0 and r2.json()["text"] == ORIG
    # 되돌린 뒤 다시 고치면 원문에서 시작, edit_count 1
    gen = use_gen(Stage3Gen([raw(NEW1)], meta=GMETA))
    d = rewrite(client, mid).json()
    assert d["previous_text"] == ORIG and d["edit"]["edit_count"] == 1
    assert f"고칠 글(처음 원문, 사실 기준): {ORIG}" in gen.calls[0]["prompt"].splitlines()


def test_revert_errors(client, material_saved):
    r = revert(client, material_saved, "s9p9")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "PARAGRAPH_NOT_FOUND"
    r = revert(client, 9999)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"
    assert client.post(f"/api/materials/{material_saved}/revert", json={}).status_code == 422
    assert revert(client, material_saved, "x1").status_code == 422


def test_revert_never_edited_is_zero(client, material_saved):
    r = revert(client, material_saved, "s2p1")
    assert r.status_code == 200 and r.json()["reverted_count"] == 0
    assert r.json()["text"] == S3_ORIG["s2p1"]


def test_revert_save_failed(client, db, material_saved, monkeypatch):
    def boom(*a, **kw):
        raise sqlite3.OperationalError("locked")
    # 7단계: main은 형광펜 다시 찾기까지 한 트랜잭션인 revert_paragraph_full을 부름 → 둘 다 막음
    monkeypatch.setattr(db, "revert_paragraph", boom)
    monkeypatch.setattr(db, "revert_paragraph_full", boom)
    r = revert(client, material_saved)
    assert r.status_code == 500
    assert r.json()["detail"] == {**r.json()["detail"], "code": "SAVE_FAILED", "message": main.MSG_REVERT_FAILED}


# T-RW4
CITED = "RNN은 단어를 순서대로 처리해서 먼 단어를 잊기 쉬워요 [1]."


@pytest.mark.parametrize("out, why", [
    ("RNN은 단어를 하나씩 읽어서 먼 단어를 잘 잊어버려요.", "인용 누락"),
    (CITED, "지금 글과 같음"),
    ("RNN은 s1p2 문단처럼 단어를 하나씩 읽어서 잊어요 [1].", "문단 id"),
    ("짧은글이에요[1]", "9자"),
    ("가" * 400 + " [1]", "너무 김"),
])
def test_rewrite_validator_rejects(out, why):
    v = make_rewrite_validator(CITED, CITED)
    assert len("짧은글이에요[1]") == 9
    with pytest.raises(ValueError):
        v(raw(out))


@pytest.mark.parametrize("out", [
    "RNN은 s1p2처럼 단어를 하나씩 읽어서 잊어요 [1].",
    "RNN은 단어를 하나씩 읽어서 잊어요(문단s1p2) [1].",
])
def test_rewrite_validator_rejects_pid_attached_to_korean(out):
    """문단 id 뒤에 조사가 바로 붙어도(예: 's1p2처럼') 거부해야 한다(설계 4.3절 ③의 의도)."""
    v = make_rewrite_validator(CITED, CITED)
    with pytest.raises(ValueError):
        v(raw(out))


def test_rewrite_validator_newlines_squashed():
    v = make_rewrite_validator(CITED, CITED)
    out = v(raw("RNN은 단어를 하나씩\n읽어서 먼 단어를\r\n잘 잊어요 [1]."))
    assert out.text == "RNN은 단어를 하나씩 읽어서 먼 단어를 잘 잊어요 [1]."


def test_rewrite_validator_bad_json():
    v = make_rewrite_validator(CITED, CITED)
    for bad in ["not json", "[1]", '{"txt": "x"}', '{"text": ""}']:
        with pytest.raises(Exception):
            v(bad)


def test_rewrite_validator_same_after_squash_rejected():
    v = make_rewrite_validator(CITED, CITED)
    with pytest.raises(ValueError):
        v(raw("  RNN은 단어를 순서대로\n처리해서 먼 단어를 잊기 쉬워요 [1].  "))


def test_rewrite_validator_compares_with_current_not_original():
    """두 번째 고침: 처음 원문과 같은 글로 '되돌아가는' 것은 지금 글과 다르므로 허용."""
    cur = "RNN은 단어를 하나씩 읽어서 먼 단어를 잊어요 [1]."
    v = make_rewrite_validator(CITED, cur)
    assert v(raw(CITED)).text == CITED
    with pytest.raises(ValueError):
        v(raw(cur))


# T-RW5
def test_rewrite_prompt_contents(client, material_saved):
    mid = material_saved
    client.put("/api/profile", json={"role": "worker", "major": "마케터", "level": "advanced",
                                     "daily_minutes": 15})
    gen = use_gen(Stage3Gen([raw(NEW1)], meta=GMETA))
    rewrite(client, mid, sel="소프트맥스로 만든 확률")
    p = gen.calls[0]["prompt"]
    lines = p.splitlines()
    assert next(x for x in prompts.PRINCIPLES if x.startswith("P7.")) in lines
    assert "원문의 사실은 바꾸지 말 것" in p
    assert "인용 번호 [n]은 그대로" in p
    assert "수준: 입문" in lines and "마케터" not in p
    assert f"고쳐 쓰기 수준 규칙: {prompts.REWRITE_LEVEL_RULES['beginner']}" in lines
    assert "학습자가 특히 어려워한 부분: «소프트맥스로 만든 확률»" in lines
    out = p.split("## [4. 출력 형식 블록]\n", 1)[1]
    assert '"text"' in out and "JSON" in out
    assert "신분별 강조" not in p and "분량 규칙" not in p and "약점" not in p
    # selected_text 없으면 그 줄 없음
    gen2 = use_gen(Stage3Gen([raw(NEW2)], meta=GMETA))
    rewrite(client, mid, pid="s2p1")
    assert "특히 어려워한 부분" not in gen2.calls[0]["prompt"]


def _meta(fr, sr):
    return LLMMeta(fallback=True, fallback_reason=fr, secondary_failure_reason=sr, attempts=[
        LLMAttempt(provider="gemini", model="m", status_code=503, outcome="retryable_error"),
        LLMAttempt(provider="groq", model="m", status_code=503, outcome="retryable_error"),
    ])


def _boom(*a, **kw):
    raise sqlite3.OperationalError("disk I/O error")


# T-RW6
@pytest.mark.parametrize("case", ["503", "502", "422", "404pid", "404mat", "save"])
def test_rewrite_failures_leave_no_rows(client, db, material_saved, monkeypatch, case):
    mid = material_saved
    exc = None
    if case == "503":
        exc = llm.LLMUnavailableError(_meta("gemini_unavailable_after_retries", "groq_unavailable"))
    if case == "502":
        exc = llm.LLMInvalidOutputError(LLMMeta(), "{}")
    if case == "save":
        # 7단계: main은 save_paragraph_edit(고침+형광펜 한 트랜잭션)을 부름 → 옛 이름과 함께 막음
        monkeypatch.setattr(db, "add_paragraph_edit", _boom)
        monkeypatch.setattr(db, "save_paragraph_edit", _boom)
    gen = use_gen(Stage3Gen([raw(NEW1)], meta=GMETA, exc=exc))
    pid = {"422": "x1", "404pid": "s9p9"}.get(case, "s1p2")
    r = rewrite(client, 9999 if case == "404mat" else mid, pid=pid)
    expected = {"503": (503, "LLM_UNAVAILABLE", main.MSG_REWRITE_BY_CAUSE["busy"]),
                "502": (502, "INVALID_OUTPUT", main.MSG_REWRITE_INVALID),
                "404pid": (404, "PARAGRAPH_NOT_FOUND", main.MSG_PARAGRAPH_NOT_FOUND),
                "404mat": (404, "NOT_FOUND", main.MSG_NOT_FOUND_MATERIAL),
                "save": (500, "SAVE_FAILED", main.MSG_SAVE_FAILED_REWRITE)}
    if case == "422":
        assert r.status_code == 422
        assert gen.calls == []
    else:
        st, code, msg = expected[case]
        assert r.status_code == st
        assert (r.json()["detail"]["code"], r.json()["detail"]["message"]) == (code, msg)
    if case.startswith("404"):
        assert gen.calls == []
    assert count_rows(db, "paragraph_edits") == 0
    det = client.get(f"/api/materials/{mid}").json()
    assert para(det, "s1p2") == ORIG and det["edits"] == {}


@pytest.mark.parametrize("cause, meta", [
    ("timeout", _meta("gemini_timeout", "groq_timeout")),
    ("config", _meta("gemini_auth_error", "groq_unavailable")),
])
def test_rewrite_503_cause_messages(client, material_saved, cause, meta):
    use_gen(Stage3Gen([raw(NEW1)], exc=llm.LLMUnavailableError(meta)))
    d = rewrite(client, material_saved).json()["detail"]
    assert d["cause"] == cause and d["message"] == main.MSG_REWRITE_BY_CAUSE[cause]


# T-RW7
def test_rewrite_job_progress(client, store, material_saved):
    G, Q = "gemini-test-model", "groq-test-model"
    ev = [
        ProgressEvent(stage="calling", provider="gemini", model=G, attempt=1, max_retries=3),
        ProgressEvent(stage="waiting_retry", provider="gemini", model=G, attempt=1, retry_no=1,
                      max_retries=3, wait_sec=2),
        ProgressEvent(stage="calling", provider="gemini", model=G, attempt=2, max_retries=3),
        ProgressEvent(stage="fallback", provider="groq", model=Q, max_retries=3, is_fallback=True,
                      reason="gemini_unavailable_after_retries"),
        ProgressEvent(stage="calling", provider="groq", model=Q, attempt=1, max_retries=3, is_fallback=True),
    ]
    use_gen(Stage3Gen([raw(NEW1)], meta=LLMMeta(provider="groq", model=Q, fallback=True), events=ev))
    jid = "rewrite-job-001"
    r = rewrite(client, material_saved, job_id=jid)
    assert r.status_code == 200, r.text
    hist = store.history(jid)
    assert all(h.kind == "rewrite" for h in hist)
    msgs = [h.message for h in hist]
    assert msgs[0] == "고쳐 쓸 준비를 하고 있어요"
    assert f"Gemini({G})로 문단을 쉽게 고쳐 쓰고 있어요" in msgs
    wait = next(h for h in hist if h.stage == "waiting_retry")
    assert "다시 시도 중 (1/3)" in wait.message
    assert any(h.stage == "fallback" and h.message.startswith(f"대체 모델(Groq · {Q})로 넘어가요") for h in hist)
    assert any(h.stage == "calling" and h.fallback and "대체 모델" in h.message for h in hist)
    assert "고친 문단을 저장하고 있어요" in msgs
    assert hist[-1].state == "done" and hist[-1].message == "고쳐 썼어요"
    assert client.get(f"/api/jobs/{jid}").json()["kind"] == "rewrite"
    # 응답·저장에 대체 모델 표시
    assert r.json()["edit"]["llm_fallback"] is True and r.json()["edit"]["llm_model"] == Q


# T-RW8 (완료 기준 ④ 자동): 서버 재시작 흉내 = 같은 파일로 새 Database
def test_restore_after_restart(client, db, db_path, material_saved, monkeypatch):
    mid = material_saved
    use_gen(Stage3Gen([json.dumps({"answer": "답이에요. 두 문장이에요.", "concept": "장기 의존성"})]))
    assert client.post(f"/api/materials/{mid}/ask",
                       json={"paragraph_id": "s1p1", "selected_text": "먼 단어", "tag": "why"}).status_code == 200
    use_gen(Stage3Gen([raw(NEW1)], meta=GMETA))
    assert rewrite(client, mid).status_code == 200
    before = client.get(f"/api/materials/{mid}").json()

    db2 = Database(db_path)
    assert db2 is not db
    monkeypatch.setattr(main, "_db", db2, raising=False)
    main.app.dependency_overrides[main.get_db] = lambda: db2
    client2 = TestClient(main.app)
    after = client2.get(f"/api/materials/{mid}").json()
    assert after["questions"] == before["questions"] and len(after["questions"]) == 1
    assert after["edits"] == before["edits"] and after["edits"]["s1p2"]["original_text"] == ORIG
    assert para(after, "s1p2") == NEW1
    assert after["material"] == before["material"]
    item = client2.get("/api/materials").json()["items"][0]
    assert (item["question_count"], item["edit_count"]) == (1, 1)


# T-RW9
def test_rewrite_does_not_create_weakness(client, db, material_saved):
    use_gen(Stage3Gen([raw(NEW1)], meta=GMETA))
    before = count_rows(db, "weaknesses")
    assert rewrite(client, material_saved, sel="소프트맥스").status_code == 200
    assert count_rows(db, "weaknesses") == before == 0


# ---------------------------------------------------------------------------
# 실제 generate_json + MockTransport: Gemini 우선, 재시도, 결과 거부 → 다른 모델
# ---------------------------------------------------------------------------
class RealGen:
    def __init__(self, server, sleep):
        self.server, self.sleep = server, sleep

    def __call__(self, prompt, validate, *, prefer="gemini", settings=None, on_progress=None):
        s = dataclasses.replace(settings, gemini_api_key=TEST_GEMINI_KEY, groq_api_key=TEST_GROQ_KEY,
                                gemini_model=TEST_GEMINI_MODEL, groq_model=TEST_GROQ_MODEL)
        return llm.generate_json(prompt, validate, settings=s, http=self.server.client(),
                                 sleep=self.sleep, prefer=prefer, on_progress=on_progress)


def test_rewrite_real_gemini_503_retries_then_groq(client, material_saved, fake_sleep):
    server = FakeLLMServer(gemini=[error_resp(503, "UNAVAILABLE")], groq=[groq_ok(raw(NEW1))])
    use_gen(RealGen(server, fake_sleep))
    r = rewrite(client, material_saved)
    assert r.status_code == 200, r.text
    assert server.count("gemini") == 4 and server.count("groq") == 1
    assert fake_sleep.calls == [2, 4, 8]
    d = r.json()
    assert d["llm"]["provider"] == "groq" and d["llm"]["model"] == TEST_GROQ_MODEL and d["llm"]["fallback"] is True
    assert d["edit"]["llm_model"] == TEST_GROQ_MODEL and d["edit"]["llm_fallback"] is True
    det = client.get(f"/api/materials/{material_saved}").json()
    assert det["edits"]["s1p2"]["llm_model"] == TEST_GROQ_MODEL
    assert "reasoning_effort" not in json.loads(server.requests["groq"][0].content)
    assert server.requests["gemini"][0].extensions["timeout"]["read"] == 30


@pytest.mark.parametrize("bad_text", [
    "RNN은 단어를 하나씩 읽어서 먼 단어를 잘 잊어버려요.",      # [1] 누락
    "RNN은 s1p1 문단에서 말했듯 단어를 하나씩 읽어서 잊어요 [1].",  # 문단 id 포함
    S3_ORIG["s1p1"],                                            # 지금 글과 같음
])
def test_rewrite_rejected_output_goes_to_other_model(client, db, material_saved, fake_sleep, bad_text):
    good = "RNN은 단어를 하나씩 읽어서 먼 단어를 잘 잊어버려요 [1]."
    server = FakeLLMServer(gemini=[gemini_ok(raw(bad_text))], groq=[groq_ok(raw(good))])
    use_gen(RealGen(server, fake_sleep))
    r = rewrite(client, material_saved, pid="s1p1")
    assert r.status_code == 200, r.text
    assert server.count("gemini") == 1 and fake_sleep.calls == []
    assert r.json()["text"] == good
    assert r.json()["llm"]["fallback_reason"] == "gemini_invalid_output"


def test_rewrite_both_rejected_502(client, db, material_saved, fake_sleep):
    bad = raw("RNN은 단어를 하나씩 읽어서 먼 단어를 잘 잊어버려요.")
    server = FakeLLMServer(gemini=[gemini_ok(bad)], groq=[groq_ok(bad)])
    use_gen(RealGen(server, fake_sleep))
    r = rewrite(client, material_saved, pid="s1p1")
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == main.MSG_REWRITE_INVALID
    assert count_rows(db, "paragraph_edits") == 0
