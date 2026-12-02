"""parse_material 의 json.loads(strict=False): 문자열 값 안의 이스케이프 안 된 줄바꿈·탭 허용.

실사용에서 Gemini가 Mermaid 코드 등에 raw newline 을 넣어 JSONDecodeError
(Invalid control character) → Groq 대체되던 문제의 회귀 테스트. 실제 API 호출 없음.
"""

from __future__ import annotations

import json

import pytest

from app import llm
from app.schemas import Material, parse_material
from tests.conftest import (
    TEST_GEMINI_MODEL,
    FakeLLMServer,
    gemini_ok,
    groq_ok,
)

MINDMAP = "mindmap\n  root((트랜스포머))\n\t셀프 어텐션\n\t멀티헤드"
DIAGRAM = "flowchart LR\n\tA[RNN] --> B[어텐션]\n  B --> C[트랜스포머]"
PARA = "첫 줄이에요.\n둘째 줄이에요.\t탭 뒤 내용이에요."


def _raw_text(material_dict: dict) -> str:
    """값 안에 실제 \\n, \\t 문자(이스케이프 안 됨)가 들어간 JSON 원문을 만든다."""
    d = json.loads(json.dumps(material_dict))
    d["intro"]["mindmap_mermaid"] = "@@MINDMAP@@"
    d["sections"][0]["diagram_mermaid"] = "@@DIAGRAM@@"
    d["sections"][0]["paragraphs"][0]["text"] = "@@PARA@@"
    text = json.dumps(d, ensure_ascii=False, indent=2)
    for marker, value in (("@@MINDMAP@@", MINDMAP), ("@@DIAGRAM@@", DIAGRAM), ("@@PARA@@", PARA)):
        text = text.replace(marker, value)  # 이스케이프 없이 그대로 삽입
    return text


@pytest.fixture
def raw_text(material_dict) -> str:
    t = _raw_text(material_dict)
    # 전제 확인: 엄격 모드에서는 실제로 실패하는 원문이어야 함
    with pytest.raises(json.JSONDecodeError):
        json.loads(t)
    return t


def test_parse_material_accepts_raw_newline_and_tab(raw_text):
    m = parse_material(raw_text)
    assert isinstance(m, Material)
    assert m.intro.mindmap_mermaid == MINDMAP
    assert m.sections[0].diagram_mermaid == DIAGRAM
    assert m.sections[0].paragraphs[0].text == PARA
    assert "\n" in m.intro.mindmap_mermaid and "\t" in m.intro.mindmap_mermaid
    assert "\t" in m.sections[0].paragraphs[0].text


def test_parse_material_raw_newline_inside_code_fence(raw_text):
    m = parse_material("```json\n" + raw_text + "\n```")
    assert m.sections[0].diagram_mermaid == DIAGRAM


def test_generate_json_raw_newline_stays_on_gemini(settings, fake_sleep, raw_text):
    srv = FakeLLMServer(gemini=[gemini_ok(raw_text)], groq=[groq_ok("{}")])
    with srv.client() as http:
        material, meta = llm.generate_json("프롬프트", parse_material, settings=settings,
                                           http=http, sleep=fake_sleep)
    assert meta.provider == "gemini"
    assert meta.model == TEST_GEMINI_MODEL
    assert meta.fallback is False
    assert meta.retries == 0
    assert srv.count("gemini") == 1
    assert srv.count("groq") == 0
    assert material.intro.mindmap_mermaid == MINDMAP


def _missing_close_brace(material_text: str) -> str:
    return material_text.rstrip()[:-1]


def _truncated(material_text: str) -> str:
    return material_text[: len(material_text) // 2]


@pytest.mark.parametrize("broken", [_missing_close_brace, _truncated],
                         ids=["missing_close_brace", "truncated"])
def test_parse_material_still_rejects_broken_json(material_text, broken):
    with pytest.raises(ValueError):
        parse_material(broken(material_text))


@pytest.mark.parametrize("broken", [_missing_close_brace, _truncated],
                         ids=["missing_close_brace", "truncated"])
def test_generate_json_broken_json_falls_back_to_groq(settings, fake_sleep, material_text, broken):
    srv = FakeLLMServer(gemini=[gemini_ok(broken(material_text))], groq=[groq_ok(material_text)])
    with srv.client() as http:
        material, meta = llm.generate_json("프롬프트", parse_material, settings=settings,
                                           http=http, sleep=fake_sleep)
    assert isinstance(material, Material)
    assert meta.provider == "groq"
    assert meta.fallback is True
    assert srv.count("gemini") == 1
    assert srv.count("groq") == 1
    assert meta.attempts[0].outcome == "invalid_output"
