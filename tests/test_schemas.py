"""T-S1~T-S9: 자료 JSON 검증 (parse_material)."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.schemas import Material, MaterialRequest, parse_material


def dump(d) -> str:
    return json.dumps(d, ensure_ascii=False)


# T-S1
def test_ok(material_text):
    m = parse_material(material_text)
    assert isinstance(m, Material)
    assert m.sections[0].paragraphs[0].id == "s1p1"
    assert m.quiz[0].answer == 2
    assert m.quiz[1].answer == "다양한 관계"


# T-S2
@pytest.mark.parametrize("fence", ["```json\n{}\n```", "```\n{}\n```", "  ```json\n{}\n```  \n"])
def test_code_fence(material_text, fence):
    m = parse_material(fence.replace("{}", material_text))
    assert m.title


def test_broken_json_raises_value_error():
    with pytest.raises(ValueError):
        parse_material('{"title": "잘림"')


# T-S3
def test_missing_title(material_dict):
    del material_dict["title"]
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


# T-S4
def test_bad_paragraph_id(material_dict):
    material_dict["sections"][0]["paragraphs"][0]["id"] = "p1"
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


# T-S5
def test_paragraph_in_wrong_section(material_dict):
    material_dict["sections"][0]["paragraphs"][1]["id"] = "s2p9"
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


def test_duplicate_paragraph_id(material_dict):
    material_dict["sections"][0]["paragraphs"][1]["id"] = "s1p1"
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


def test_duplicate_section_id(material_dict):
    material_dict["sections"][1]["id"] = "s1"
    material_dict["sections"][1]["paragraphs"][0]["id"] = "s1p3"
    material_dict["quiz"][0]["source_paragraph"] = "s1p1"
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


# T-S6
def test_unknown_source_paragraph(material_dict):
    material_dict["quiz"][0]["source_paragraph"] = "s9p9"
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


# T-S7
def test_mc_answer_out_of_range(material_dict):
    material_dict["quiz"][0]["answer"] = 4
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


def test_short_answer_int_rejected(material_dict):
    material_dict["quiz"][1]["answer"] = 0
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


def test_mc_answer_string_rejected(material_dict):
    material_dict["quiz"][0]["answer"] = "Query와 Key"
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


def test_short_answer_blank_rejected(material_dict):
    material_dict["quiz"][1]["answer"] = "   "
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


# 추가 요청: 숫자처럼 생긴 단답 "42"는 문자열로 유지
def test_short_answer_numeric_string_stays_str(material_dict):
    material_dict["quiz"][1]["answer"] = "42"
    m = parse_material(dump(material_dict))
    assert m.quiz[1].answer == "42"
    assert isinstance(m.quiz[1].answer, str)
    assert json.loads(m.model_dump_json())["quiz"][1]["answer"] == "42"


def test_mc_answer_numeric_string_rejected(material_dict):
    """객관식 answer가 "2"(문자열)로 오면 정수로 바꾸지 않고 실패해야 한다(설계 4.2 규칙 4)."""
    material_dict["quiz"][0]["answer"] = "2"
    with pytest.raises(ValidationError):
        parse_material(dump(material_dict))


# T-S8
def test_diagram_optional_and_references_default(material_dict):
    del material_dict["sections"][0]["diagram_mermaid"]
    material_dict["sections"][1]["diagram_mermaid"] = ""
    del material_dict["references"]
    m = parse_material(dump(material_dict))
    assert m.sections[0].diagram_mermaid == ""
    assert m.references == []


def test_extra_fields_ignored(material_dict):
    material_dict["unknown"] = 1
    material_dict["sections"][0]["extra"] = "x"
    parse_material(dump(material_dict))


# T-S9
def test_counts_not_validated(material_dict):
    assert len(material_dict["sections"]) == 2 and len(material_dict["quiz"]) == 2
    parse_material(dump(material_dict))


# MaterialRequest 제약 (T-A5 보조)
def test_material_request_strips_and_validates():
    assert MaterialRequest(topic="  트랜스포머  ").topic == "트랜스포머"
    for bad in [{"topic": ""}, {"topic": "   "}, {"topic": "a" * 101},
                {"topic": "x", "length": "long"}, {"topic": "x", "scope": "a" * 301}]:
        with pytest.raises(ValidationError):
            MaterialRequest(**bad)


# ===========================================================================
# 2단계 추가: T-SC1~T-SC4
# ===========================================================================
from app import export  # noqa: E402
from app.schemas import LearnerProfile  # noqa: E402


# T-SC1
def test_diagram_after_missing_defaults_empty(material_dict):
    assert all("diagram_after" not in s for s in material_dict["sections"])
    m = parse_material(dump(material_dict))
    assert [s.diagram_after for s in m.sections] == ["", ""]


# T-SC2
@pytest.mark.parametrize("value", ["s9p9", "s2p1", "엉뚱", "s1"])
def test_diagram_after_invalid_normalized(material_dict, value):
    material_dict["sections"][0]["diagram_after"] = value
    m = parse_material(dump(material_dict))
    assert m.sections[0].diagram_after == ""


def test_diagram_after_valid_kept(material_dict):
    material_dict["sections"][0]["diagram_after"] = "s1p1"
    assert parse_material(dump(material_dict)).sections[0].diagram_after == "s1p1"


def test_diagram_after_cleared_when_no_diagram(material_dict):
    material_dict["sections"][1]["diagram_after"] = "s2p1"  # s2 diagram_mermaid == ""
    assert parse_material(dump(material_dict)).sections[1].diagram_after == ""
    material_dict["sections"][0]["diagram_mermaid"] = "   "
    material_dict["sections"][0]["diagram_after"] = "s1p1"
    assert parse_material(dump(material_dict)).sections[0].diagram_after == ""


# T-SC3
def test_diagram_anchor(material_dict):
    material_dict["sections"][0]["diagram_after"] = "s1p1"
    m = parse_material(dump(material_dict))
    assert export.diagram_anchor(m.sections[0]) == "s1p1"
    m.sections[0].diagram_after = ""
    assert export.diagram_anchor(m.sections[0]) == "s1p2"
    assert export.diagram_anchor(m.sections[1]) == "s2p1"


# T-SC4
def test_major_stripped():
    p = LearnerProfile(role="student", major="  경영학과 2학년 \n", level="beginner")
    assert p.major == "경영학과 2학년"
    with pytest.raises(ValidationError):
        LearnerProfile(role="student", major="   ", level="beginner")
    with pytest.raises(ValidationError):
        LearnerProfile(role="student", major="가" * 51, level="beginner")


# 4단계 D4-1: recall_answer는 선택 필드(없음·null → ""), 있으면 그대로
def test_recall_answer_optional(material_dict):
    import json as _json
    from app.schemas import parse_material as _pm
    m = _pm(_json.dumps(material_dict, ensure_ascii=False))
    assert all(s.recall_answer == "" for s in m.sections)
    material_dict["sections"][0]["recall_answer"] = None
    material_dict["sections"][1]["recall_answer"] = "답이에요."
    m = _pm(_json.dumps(material_dict, ensure_ascii=False))
    assert [s.recall_answer for s in m.sections] == ["", "답이에요."]


def test_quiz_result_request_validation():
    import pytest as _pt
    from pydantic import ValidationError
    from app.schemas import QuizResultRequest
    assert QuizResultRequest(mode="full", quiz_index=0, answer=" 키 ").answer == "키"
    assert QuizResultRequest(mode="review", quiz_index=1, answer=2, attempt_no=3).answer == 2
    for bad in ({"mode": "full", "quiz_index": 0, "answer": True},
                {"mode": "full", "quiz_index": 0, "answer": "  "},
                {"mode": "full", "quiz_index": 0, "answer": "a" * 101},
                {"mode": "x", "quiz_index": 0, "answer": 0},
                {"mode": "full", "quiz_index": -1, "answer": 0},
                {"mode": "full", "quiz_index": 0, "answer": 0, "attempt_no": 0}):
        with _pt.raises(ValidationError):
            QuizResultRequest(**bad)
