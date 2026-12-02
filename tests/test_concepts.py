"""T-CN1~T-CN6: 약점 개념 이름 정하기 (app/concepts.py, 3단계 설계 5.1절)."""

from __future__ import annotations

import pytest

from app.concepts import normalize_key, resolve_concept

TERMS = ["토큰", "소프트맥스", "어텐션 가중치"]
HEADING = "왜 어텐션인가"


def concept(tag, sel, llm="", terms=TERMS, heading=HEADING):
    return resolve_concept(tag, sel, llm, terms, heading)


# T-CN1
def test_normalize_key():
    assert normalize_key("Q·K·V 역할") == normalize_key("qkv  역할") == "qkv역할"
    assert normalize_key("ＬＳＴＭ") == "lstm"
    assert normalize_key("LSTM 게이트") == normalize_key("lstm게이트") == "lstm게이트"


# T-CN2
@pytest.mark.parametrize("sel, expected", [
    ("소프트맥스", "소프트맥스"),
    ("소프트맥스는", "소프트맥스"),
    ("  '토큰'. ", "토큰"),
    ("그래디언트", "그래디언트"),
])
def test_term_tag_uses_selection(sel, expected):
    name, key = concept("term", sel, llm="엉뚱한 개념")
    assert name == expected
    assert key == normalize_key(expected)


# T-CN3
def test_term_tag_long_selection_uses_llm_concept():
    sel = "가" * 31
    name, _ = concept("term", sel, llm="장기 의존성")
    assert name == "장기 의존성"


# T-CN4
@pytest.mark.parametrize("tag", ["why", "example"])
def test_llm_concept_matched_to_terms(tag):
    assert concept(tag, "아무 문장이에요", llm="어텐션  가중치")[0] == "어텐션 가중치"
    assert concept(tag, "아무 문장이에요", llm="장기 의존성")[0] == "장기 의존성"


# T-CN5
@pytest.mark.parametrize("bad", ["", "가" * 31, "왜 그런가?"])
def test_bad_llm_concept_falls_back_to_longest_term_in_selection(bad):
    sel = "어텐션 가중치는 소프트맥스로 만든 확률이에요"
    assert concept("why", sel, llm=bad)[0] == "어텐션 가중치"


@pytest.mark.parametrize("bad", ["", "가" * 31, "왜 그런가?"])
def test_bad_llm_concept_no_term_falls_back_to_heading(bad):
    sel = "전혀 관계없는 문장이에요"
    assert concept("why", sel, llm=bad)[0] == HEADING
    long_heading = "아주 긴 섹션 제목" * 5  # 30자 초과
    name, _ = concept("why", sel, llm=bad, heading=long_heading)
    assert len(name) == 30 and name.endswith("…")
    assert name[:-1] == long_heading[:29]


# T-CN6
@pytest.mark.parametrize("sel", ["정의", "자료구조를"])
def test_particle_not_stripped_when_not_a_term(sel):
    assert concept("term", sel)[0] == sel


# T-CN7: LLM concept가 문단 id 모양(s1p2)이면 2번 규칙을 건너뜀
PID_TERMS = ["토큰", "셀프 어텐션", "어텐션"]


@pytest.mark.parametrize("tag", ["why", "example"])
def test_pid_like_llm_concept_falls_back_to_term_in_selection(tag):
    sel = "셀프 어텐션은 모든 토큰을 서로 비교해요"
    name, key = concept(tag, sel, llm="s1p2", terms=PID_TERMS)
    assert (name, key) == ("셀프 어텐션", normalize_key("셀프 어텐션"))


def test_pid_like_llm_concept_no_term_falls_back_to_heading():
    name, key = concept("why", "전혀 관계없는 문장이에요", llm="s1p2", terms=PID_TERMS)
    assert (name, key) == (HEADING, normalize_key(HEADING))
    assert name != "s1p2"


@pytest.mark.parametrize("llm", ["s3p10 참고", "s3p10을 보세요", "(s12p3)", "S1P2 아님 s1p2"])
def test_llm_concept_mixed_with_pid_is_skipped(llm):
    assert concept("why", "전혀 관계없는 문장이에요", llm=llm)[0] == HEADING
    sel = "어텐션 가중치는 소프트맥스로 만든 확률이에요"
    assert concept("why", sel, llm=llm)[0] == "어텐션 가중치"


@pytest.mark.parametrize("llm, expected", [("스케일링", "스케일링"), ("어텐션  가중치", "어텐션 가중치"),
                                           ("GPT4 구조", "GPT4 구조")])
def test_normal_llm_concept_unchanged(llm, expected):
    name, key = concept("why", "셀프 어텐션은 모든 토큰을 서로 비교해요", llm=llm)
    assert (name, key) == (expected, normalize_key(expected))


@pytest.mark.parametrize("sel", ["소프트맥스", "그래디언트"])
def test_term_tag_unaffected_by_pid_like_llm_concept(sel):
    assert concept("term", sel, llm="s1p2") == (sel, normalize_key(sel))


# T-CN8: /ask API 수준 — LLM concept가 "s1p2"여도 약점 이름은 문단 id가 아님
def test_ask_api_pid_like_concept_not_saved_as_weakness(db, material_saved):
    import json

    from fastapi.testclient import TestClient

    from app import main
    from tests.conftest import S3_HEADINGS, Stage3Gen, use_gen

    raw = json.dumps({"answer": "점수를 확률로 바꿔 줘요.", "concept": "s1p2"}, ensure_ascii=False)
    use_gen(Stage3Gen([raw]))
    client = TestClient(main.app)

    # 선택 글에 용어(소프트맥스) 포함 → 3번 규칙
    r = client.post(f"/api/materials/{material_saved}/ask",
                    json={"paragraph_id": "s1p2", "selected_text": "소프트맥스로 만든 확률이에요", "tag": "why"})
    assert r.status_code == 200, r.text
    w = r.json()["weakness"]
    assert w["concept"] == "소프트맥스" and "s1p2" not in w["concept"]

    # 용어 없음 → 4번 규칙(섹션 제목)
    r = client.post(f"/api/materials/{material_saved}/ask",
                    json={"paragraph_id": "s1p1", "selected_text": "순서대로 처리해서", "tag": "why"})
    assert r.status_code == 200, r.text
    assert r.json()["weakness"]["concept"] == S3_HEADINGS["s1"]

    names = [x["concept"] for x in client.get("/api/profile").json()["weaknesses"]]
    assert names and all("s1p2" not in n for n in names)
