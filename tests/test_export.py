"""T-EX1~T-EX7: Markdown 내보내기 (GET /api/materials/{id}/export)."""

from __future__ import annotations

import json
import re
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from app import main
from app.schemas import LLMMeta
from tests.conftest import insert_edit


class FakeGen:
    def __init__(self, text, meta=None):
        self.text = text
        self.meta = meta or LLMMeta(provider="gemini", model="gemini-test-model")

    def __call__(self, prompt, validate, **kw):
        return validate(self.text), self.meta


@pytest.fixture
def client():
    return TestClient(main.app)


def make(client, material_dict, meta=None):
    main.app.dependency_overrides[main.get_generator] = lambda: FakeGen(
        json.dumps(material_dict, ensure_ascii=False), meta)
    r = client.post("/api/materials", json={"topic": "트랜스포머", "scope": "셀프 어텐션", "level": "intermediate"})
    assert r.status_code == 200, r.text
    return r.json()


def md(client, mid, **params):
    r = client.get(f"/api/materials/{mid}/export", params=params or {"fmt": "md"})
    assert r.status_code == 200, r.text
    return r


# T-EX1
def test_headers(client, profile_saved, material_dict):
    d = make(client, material_dict)
    r = md(client, d["id"])
    assert "text/markdown" in r.headers["content-type"]
    cd = r.headers["content-disposition"]
    assert "attachment" in cd
    assert f'filename="material-{d["id"]}.md"' in cd
    assert "filename*=UTF-8''" in cd
    encoded = cd.split("filename*=UTF-8''", 1)[1]
    assert unquote(encoded) == "트랜스포머_ 셀프 어텐션 이해하기.md"


# T-EX2
def test_order(client, profile_saved, material_dict):
    d = make(client, material_dict)
    text = md(client, d["id"]).text
    marks = [f"# {material_dict['title']}", "## 시작하기 전에", "```mermaid\nmindmap", "## 핵심 용어",
             "## 1. 왜 어텐션인가", "## 2. Q·K·V", "## 퀴즈", "## 정답과 해설"]
    pos = [text.index(m) for m in marks]
    assert pos == sorted(pos)
    assert text.startswith(f"# {material_dict['title']}\n")
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert "생성 모델: gemini-test-model" in text
    assert "수준: 중급" in text
    assert "## 참고문헌" not in text
    assert "## 고쳐 쓴 문단의 원문" not in text
    # 퀴즈 문제와 정답은 분리
    quiz_part = text[text.index("## 퀴즈"):text.index("## 정답과 해설")]
    assert "정답" not in quiz_part
    assert "(단답형)" in quiz_part
    ans = text[text.index("## 정답과 해설"):]
    assert "1. 정답: ③ Query와 Key" in ans
    assert "(다시 읽기: 2. Q·K·V)" in ans
    assert "2. 정답: 다양한 관계" in ans


def test_fallback_model_marked(client, profile_saved, material_dict):
    d = make(client, material_dict, LLMMeta(provider="groq", model="openai/gpt-oss-120b", fallback=True))
    assert "생성 모델: openai/gpt-oss-120b (대체 모델)" in md(client, d["id"]).text


# T-EX3
def test_diagram_after_position(client, profile_saved, material_dict):
    material_dict["sections"][0]["diagram_after"] = "s1p1"
    d = make(client, material_dict)
    text = md(client, d["id"]).text
    p1 = material_dict["sections"][0]["paragraphs"][0]["text"]
    p2 = material_dict["sections"][0]["paragraphs"][1]["text"]
    diagram = material_dict["sections"][0]["diagram_mermaid"]
    assert f"{p1}\n\n```mermaid\n{diagram}\n```\n\n{p2}" in text
    # s2는 도식 없음 → 코드블록 없음: mermaid 블록은 마인드맵 + s1 도식 = 2개
    assert text.count("```mermaid") == 2


def test_diagram_default_after_last_paragraph(client, profile_saved, material_dict):
    d = make(client, material_dict)  # diagram_after 없음
    text = md(client, d["id"]).text
    p2 = material_dict["sections"][0]["paragraphs"][1]["text"]
    diagram = material_dict["sections"][0]["diagram_mermaid"]
    assert f"{p2}\n\n```mermaid\n{diagram}\n```" in text


def test_diagram_with_backticks_uses_4_fence(client, profile_saved, material_dict):
    material_dict["sections"][0]["diagram_mermaid"] = "flowchart LR\n  A[```] --> B"
    d = make(client, material_dict)
    assert "````mermaid\nflowchart LR" in md(client, d["id"]).text


# T-EX4
def test_no_paragraph_ids(client, db, profile_saved, material_dict):
    material_dict["sections"][0]["diagram_after"] = "s1p1"
    d = make(client, material_dict)
    insert_edit(db, d["id"], "s1p2", material_dict["sections"][0]["paragraphs"][1]["text"], "고친 글")
    text = md(client, d["id"]).text
    assert re.search(r"\bs\d+p\d+\b", text) is None


# T-EX5
def test_edits_in_export(client, db, profile_saved, material_dict):
    d = make(client, material_dict)
    orig = material_dict["sections"][0]["paragraphs"][1]["text"]
    insert_edit(db, d["id"], "s1p2", orig, "더 쉽게 고친 글이에요")
    text = md(client, d["id"]).text
    body = text[:text.index("## 퀴즈")]
    assert "더 쉽게 고친 글이에요" in body
    assert orig not in body
    sec = text[text.index("## 고쳐 쓴 문단의 원문"):]
    assert orig in sec
    assert "1. 왜 어텐션인가의 2번째 문단 원문" in sec


def test_references_section(client, profile_saved, material_dict):
    """4단계 D4-8: references는 서버가 찾은 논문으로 채운다(LLM 값 무시) → 가짜 finder로 주입."""
    from app.schemas import Paper, PaperSearchInfo
    from tests.conftest import FakeFinder, use_finder
    p = Paper(n=1, openalex_id="https://openalex.org/W1", title="Attention Is All You Need",
              url="https://arxiv.org/abs/1706.03762", year=2017, abstract="The dominant models.")
    use_finder(FakeFinder(PaperSearchInfo(status="ok", papers=[p], count=1)))
    material_dict["references"] = [{"n": 1, "title": "LLM이 지어낸 제목", "url": "https://fake.example/x"}]
    main.app.dependency_overrides[main.get_generator] = lambda: FakeGen(
        json.dumps(material_dict, ensure_ascii=False))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "include_papers": True, "level": "intermediate"})
    assert r.status_code == 200, r.text
    text = md(client, r.json()["id"]).text
    assert "## 참고문헌\n\n1. [Attention Is All You Need](https://arxiv.org/abs/1706.03762)" in text
    assert "fake.example" not in text and "LLM이 지어낸 제목" not in text


def test_numbered_heading_not_double_numbered(client, profile_saved, material_dict):
    material_dict["sections"][0]["heading"] = "1. 왜 어텐션인가"
    d = make(client, material_dict)
    text = md(client, d["id"]).text
    assert "## 1. 왜 어텐션인가" in text and "## 1. 1." not in text


# T-EX6
def test_errors_and_default(client, profile_saved, material_dict):
    d = make(client, material_dict)
    r = client.get(f"/api/materials/{d['id']}/export", params={"fmt": "html"})
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "UNSUPPORTED_FORMAT"
    r = client.get("/api/materials/999/export", params={"fmt": "md"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"
    r = client.get(f"/api/materials/{d['id']}/export")
    assert r.status_code == 200 and "text/markdown" in r.headers["content-type"]
    assert r.text == md(client, d["id"]).text


# T-EX7
def test_filename_with_unsafe_chars(client, profile_saved, material_dict):
    d = make(client, material_dict)
    client.patch(f"/api/materials/{d['id']}", json={"title": 'A/B: C*D?"<>|\\' + "가" * 80})
    r = md(client, d["id"])
    cd = r.headers["content-disposition"]
    name = unquote(cd.split("filename*=UTF-8''", 1)[1])
    assert name.endswith(".md")
    assert not re.search(r'[/\\:*?"<>|]', name)
    assert len(name) <= 63
    assert r.text.startswith('# A/B: C*D?"<>|\\')  # 본문 제목은 그대로
    cd.encode("latin-1")  # 헤더는 ASCII/latin-1로 인코딩 가능해야 함


# ---------------------------------------------------------------------------
# 4단계 (설계 9.2절 T-EX10~12)
# ---------------------------------------------------------------------------
def make_with_papers(client, material_dict, k=3):
    from tests.conftest import FakeFinder, fake_ok_info, use_finder
    use_finder(FakeFinder(fake_ok_info(k)))
    main.app.dependency_overrides[main.get_generator] = lambda: FakeGen(
        json.dumps(material_dict, ensure_ascii=False))
    r = client.post("/api/materials", json={"topic": "트랜스포머", "include_papers": True, "level": "intermediate"})
    assert r.status_code == 200, r.text
    return r.json()


# T-EX10
def test_ex10_references_cited_mark(client, profile_saved, material_dict):
    material_dict["sections"][0]["paragraphs"][0]["text"] += " [1]"
    d = make_with_papers(client, material_dict, 3)
    text = md(client, d["id"]).text
    sec = text[text.index("## 참고문헌"):].split("\n## ")[0]
    lines = [ln for ln in sec.splitlines() if re.match(r"^\d+\. \[", ln)]
    assert len(lines) == 3
    assert lines[0] == "1. [Paper Title 1](https://doi.org/10.1234/fake.1) — 본문 인용"
    assert "본문 인용" not in lines[1] and "본문 인용" not in lines[2]
    assert "[1]" in text[:text.index("## 퀴즈")]  # 문단 글의 [n]은 그대로


def test_ex10_no_references_section_without_papers(client, profile_saved, material_dict):
    d = make(client, material_dict)
    assert "## 참고문헌" not in md(client, d["id"]).text


# T-EX11
def test_ex11_pid_in_explanation_replaced(client, profile_saved, material_dict):
    material_dict["quiz"][0]["explanation"] = "s2p1처럼 Q와 K의 내적이에요. s9p9도 보세요."
    d = make(client, material_dict)
    text = md(client, d["id"]).text
    assert re.search(r"(?<![A-Za-z0-9])s\d+p\d+(?![0-9])", text) is None
    assert "'2. Q·K·V' 부분처럼" in text
    assert "이 자료의 관련 부분도" in text


# T-EX12
def test_ex12_recall_answers_section(client, profile_saved, material_dict):
    material_dict["sections"][0]["recall_answer"] = "멀리 떨어진 단어를 잊기 쉬워서예요."
    d = make(client, material_dict)
    text = md(client, d["id"]).text
    assert "## 떠올려 보기 답" in text
    sec = text[text.index("## 떠올려 보기 답"):text.index("## 정답과 해설")]
    assert "1. 왜 어텐션인가: 멀리 떨어진 단어를 잊기 쉬워서예요." in sec
    assert "2. Q·K·V:" not in sec  # recall_answer 없는 섹션은 빠짐
    body = text[:text.index("## 퀴즈")]
    assert "멀리 떨어진 단어를 잊기 쉬워서예요." not in body
    i = body.index("**잠깐 떠올려 보기:**")
    nxt = body[i:].split("\n\n")[1]
    assert nxt.startswith("**한 줄 요약:**")
    assert text.index("## 떠올려 보기 답") < text.index("## 정답과 해설")


def test_ex12_no_recall_section_when_empty(client, profile_saved, material_dict):
    d = make(client, material_dict)
    assert "## 떠올려 보기 답" not in md(client, d["id"]).text
