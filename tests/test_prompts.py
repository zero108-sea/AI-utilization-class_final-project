"""T-P1~T-P7: 프롬프트 4블록 조립."""

from __future__ import annotations

import re

from app import prompts
from app.schemas import MaterialRequest, Weakness

HEADERS = ["## [1. 원칙 블록]", "## [2. 학습자 블록]", "## [3. 요청 블록]", "## [4. 출력 형식 블록]"]

# 설계 7.1절 원문 (계획서 2절). 8단계 D8-15: P1 "Mermaid 마인드맵으로" → "개요 도식(tree)으로"(사용자 결정 Q8-7)
P_TEXTS = {
    "P1": "P1. 본문 전에 학습자의 배경(컴퓨터공학과 3학년)에서 익숙한 개념 하나와 연결하는 도입 문단을 쓰고, 전체 구조를 개요 도식(tree)으로 먼저 제시하라",
    "P2": "P2. 입문: 용어마다 정의, 풀이 예제 2개 이상, 단계별 설명. 심화: 정의 생략, 예제 대신 응용 문제·반례·한계 중심",
    "P3": "P3. 섹션은 3~6개, 섹션당 300자~600자, 각 섹션 끝에 한 줄 요약. 핵심 용어 5~8개를 본문 전에 정의하라. 본문과 무관한 역사·일화는 넣지 마라",
    "P4": "P4. 도식은 설명하는 문단 바로 뒤에 넣고, 노드 라벨은 본문 용어와 똑같이 써라",
    "P5": "P5. '~해요'체로, 독자에게 말을 걸듯 써라",
    "P6": "P6. 각 섹션 끝에 답을 바로 보여주지 않는 회상 질문 1개, 마지막에 객관식+단답 퀴즈 5문항(정답 문단 id 포함)",
    "P7": "P7. 학습자가 고른 문장에 대해 '왜 그런가'를 2~3문장으로, 학습자 수준에 맞춰 설명하라. 원문 사실은 바꾸지 마라",
    "P8": "P8. 오답 해설은 학습자가 고른 보기의 오해를 짚고, 다시 읽을 문단을 지정하라. 칭찬만 하지 마라",
}


def build(req=None, weaknesses=None):
    req = req or MaterialRequest(topic="트랜스포머", scope="셀프 어텐션 위주로")
    w = prompts.SAMPLE_WEAKNESSES if weaknesses is None else weaknesses
    return prompts.build_prompt(req, prompts.SAMPLE_PROFILE, w, papers=None)


def block(built, key):
    return next(b.text for b in built.blocks if b.key == key)


# T-P1
def test_four_headers_in_order_once():
    full = build().full_text
    positions = []
    for h in HEADERS:
        assert full.count(h) == 1, h
        positions.append(full.index(h))
    assert positions == sorted(positions)
    assert full.startswith(HEADERS[0])
    built = build()
    assert [b.key for b in built.blocks] == ["principles", "learner", "request", "output"]
    # 블록 사이 빈 줄 하나 (설계 7.0)
    expected = "\n\n".join(f"## [{b.title}]\n{b.text}" for b in built.blocks)
    assert built.full_text == expected


# T-P2
def test_principles_verbatim():
    text = block(build(), "principles")
    for k, sentence in P_TEXTS.items():
        assert sentence in text, k
    assert "{major}" not in text


# T-P3
def test_learner_block_profile_values():
    text = block(build(), "learner")
    for v in ["학생", "컴퓨터공학과 3학년", "중급", "시험", "도식 많이", "30분"]:
        assert v in text, v
    assert "학습 스타일" not in build().full_text


def _weak(i, resolved=False, day=1):
    return Weakness(id=i, concept=f"약점{i}", source="question", count=1, resolved=resolved,
                    updated_at=f"2026-11-{day:02d}T10:00:00")


# T-P4: 미해결 약점 최대 5개, 해결됨 제외, 최근 순
def test_learner_block_max_5_unresolved_recent_first():
    ws = [_weak(i, day=i) for i in range(1, 7)] + [_weak(99, resolved=True, day=30)]
    text = block(build(weaknesses=ws), "learner")
    weak_lines = [ln for ln in text.splitlines() if re.match(r"^- 약점\d+", ln)]
    assert len(weak_lines) == 5
    assert "약점99" not in text
    names = [re.match(r"^- (약점\d+)", ln).group(1) for ln in weak_lines]
    assert names == ["약점6", "약점5", "약점4", "약점3", "약점2"]


def test_learner_block_no_weaknesses():
    text = block(build(weaknesses=[]), "learner")
    assert "- 없음" in text


def test_learner_block_all_resolved_shows_none():
    text = block(build(weaknesses=[_weak(1, resolved=True)]), "learner")
    assert "약점1" not in text
    assert "- 없음" in text


# T-P5
def test_same_request_same_prompt():
    req = MaterialRequest(topic="트랜스포머", scope="셀프 어텐션", length="short")
    assert build(req).full_text == build(req).full_text


# T-P6
def test_request_block():
    text = block(build(MaterialRequest(topic="트랜스포머", scope="셀프 어텐션 위주로")), "request")
    assert "트랜스포머" in text and "셀프 어텐션 위주로" in text
    assert "보통: 섹션 4~5개" in text
    assert "references는 빈 배열" in text

    text2 = block(build(MaterialRequest(topic="B-트리", length="short")), "request")
    assert "지정 없음" in text2
    assert "짧게: 섹션 3개" in text2


def test_request_block_papers_empty_list_same_as_none():
    """논문 API 실패(papers=[]) 시에도 인용 없이 생성 지시 — 4단계 대비 경로."""
    req = MaterialRequest(topic="트랜스포머")
    a = prompts.build_prompt(req, prompts.SAMPLE_PROFILE, [], papers=None).full_text
    b = prompts.build_prompt(req, prompts.SAMPLE_PROFILE, [], papers=[]).full_text
    assert a == b
    assert "[n] 인용 번호를 넣지 말고" in a


# T-P7
def test_output_block_schema_keys():
    text = block(build(), "output")
    assert "JSON" in text
    # 8단계 8.2절: 출력 형식 키가 mindmap_mermaid·diagram_mermaid → overview·visual
    for key in ["title", "intro", "overview", "terms", "sections", "paragraphs",
                "visual", "recall_question", "summary", "quiz", "source_paragraph",
                "references"]:
        assert f'"{key}"' in text, key


# T-P7 (2단계 갱신): diagram_after 키 추가
def test_output_block_has_diagram_after_key():
    assert '"diagram_after"' in block(build(), "output")


# ===========================================================================
# 2단계 추가: T-PP1~T-PP3
# ===========================================================================
from app.schemas import LearnerProfile  # noqa: E402

BIZ = LearnerProfile(role="student", major="경영학과 2학년", level="beginner")
DEV = LearnerProfile(role="worker", major="백엔드 개발자", level="advanced", goal="work")


# T-PP1 (완료 기준 ① 자동 부분)
def test_learner_block_differs_by_profile():
    req = MaterialRequest(topic="트랜스포머")
    a = prompts.build_prompt(req, BIZ, [], papers=None)
    b = prompts.build_prompt(req, DEV, [], papers=None)
    la, lb = block(a, "learner"), block(b, "learner")
    assert la != lb
    assert "입문" in la and "원칙 P2의 입문 규칙" in la and "경영학과 2학년" in la
    assert "심화" in lb and "원칙 P2의 심화 규칙" in lb and "백엔드 개발자" in lb
    pa, pb = block(a, "principles").splitlines(), block(b, "principles").splitlines()
    p1a = next(ln for ln in pa if ln.startswith("P1."))
    p1b = next(ln for ln in pb if ln.startswith("P1."))
    assert "(경영학과 2학년)" in p1a and "(백엔드 개발자)" in p1b
    assert [ln for ln in pa if not ln.startswith("P1.")] == [ln for ln in pb if not ln.startswith("P1.")]
    assert block(a, "request") == block(b, "request")
    assert block(a, "output") == block(b, "output")


# T-PP2
def test_output_block_stage2_rules():
    text = block(build(), "output")
    assert "diagram_after" in text
    assert "sections[].diagram_after에는 그 도식이 설명하는 문단의 id를 넣는다" in text
    assert "quiz[].explanation에는 문단 id(s1p1 같은 기호)를 쓰지 마라" in text
    assert "'~해요'체로 쓴다" in text


# T-PP3
def test_select_weaknesses_public():
    ws = [_weak(i, day=i) for i in range(1, 8)] + [_weak(50, resolved=True, day=28)]
    sel = prompts.select_weaknesses(ws)
    assert [w.id for w in sel] == [7, 6, 5, 4, 3]
    assert prompts._select_weaknesses is prompts.select_weaknesses


def test_select_weaknesses_tie_breaks_by_id():
    ws = [_weak(i, day=1) for i in (3, 9, 5)]
    assert [w.id for w in prompts.select_weaknesses(ws)] == [9, 5, 3]


def test_job_id_not_in_prompt():
    from app.schemas import CreateMaterialRequest
    req = CreateMaterialRequest(topic="트랜스포머", level="beginner", job_id="abcdef-123456")  # 6단계: level 필수
    plain = MaterialRequest(topic="트랜스포머")
    assert (prompts.build_prompt(req, BIZ, []).full_text
            == prompts.build_prompt(plain, BIZ, []).full_text)


# ===========================================================================
# 3단계 추가: T-PP4~T-PP8
# ===========================================================================
import json  # noqa: E402
from dataclasses import dataclass  # noqa: E402

import pytest  # noqa: E402

WORKER = LearnerProfile(role="worker", major="마케터", level="beginner", daily_minutes=15)
STUDENT = LearnerProfile(role="student", major="경영학과 2학년", level="beginner")


def learner_lines(profile):
    return block(prompts.build_prompt(MaterialRequest(topic="트랜스포머"), profile, []), "learner").splitlines()


# T-PP4
def test_role_emphasis_lines():
    w, s = learner_lines(WORKER), learner_lines(STUDENT)
    wl = [ln for ln in w if ln.startswith("신분별 강조:")]
    sl = [ln for ln in s if ln.startswith("신분별 강조:")]
    assert len(wl) == 1 and len(sl) == 1
    assert "원칙 P3" in wl[0] and "직무(마케터)" in wl[0] and "{major}" not in wl[0]
    assert "원칙 P6" in sl[0]
    assert "원칙 P6" not in wl[0] and "원칙 P3" not in sl[0]
    assert "\n".join(w).count(prompts.ROLE_EMPHASIS["student"]) == 0
    assert "\n".join(s).count("직장인은 학습 시간이 짧으므로") == 0


# T-PP5
@pytest.mark.parametrize("minutes, needle", [(20, "300~400자"), (21, "300~600자"), (45, "300~600자"),
                                             (46, "500~600자"), (1, "300~400자"), (600, "500~600자")])
def test_minutes_rule(minutes, needle):
    p = STUDENT.model_copy(update={"daily_minutes": minutes})
    rules = [ln for ln in learner_lines(p) if ln.startswith("분량 규칙:")]
    assert len(rules) == 1
    assert needle in rules[0]
    others = {"300~400자", "300~600자", "500~600자"} - {needle}
    assert not any(o in rules[0] for o in others)


def test_learner_block_line_order_stage3():
    lines = learner_lines(STUDENT)
    prefixes = ["신분:", "전공·직무:", "수준:", "목적:", "선호 형식:", "하루 학습 시간:", "최근 약점",
                "- 없음", "수준 규칙:", "약점 활용:", "선호 형식 반영:", "신분별 강조:", "분량 규칙:"]
    assert len(lines) == len(prefixes)
    for ln, pre in zip(lines, prefixes):
        assert ln.startswith(pre), (ln, pre)


# T-PP6: 직장인 프로필로 미리보기 == 생성 프롬프트 == DB prompt_text
def test_worker_preview_equals_generation(db, material_text):
    from fastapi.testclient import TestClient

    from app import main
    from app.schemas import LLMMeta as _M

    client = TestClient(main.app)
    assert client.put("/api/profile", json=WORKER.model_dump()).status_code == 200
    body = {"topic": "트랜스포머", "scope": "셀프 어텐션", "length": "short", "level": WORKER.level}  # 6단계
    preview = client.post("/api/prompt/preview", json=body).json()["prompt"]
    seen = []

    def gen(prompt, validate, **kw):
        seen.append(prompt)
        return validate(material_text), _M(provider="gemini", model="m")

    main.app.dependency_overrides[main.get_generator] = lambda: gen
    r = client.post("/api/materials", json=body)
    assert r.status_code == 200
    with db.connect() as conn:
        stored = conn.execute("SELECT prompt_text FROM materials WHERE id=?", (r.json()["id"],)).fetchone()[0]
    assert seen == [preview] and stored == preview
    assert "원칙 P3" in preview and "300~400자" in preview and "직무(마케터)" in preview


# T-PP7: 자료 생성 원칙 블록은 2단계와 글자까지 같음
def test_principles_block_unchanged_from_stage2():
    expected = "\n".join(["아래 규칙을 지켜 교재를 써라."] + [P_TEXTS[f"P{i}"] for i in range(1, 9)])
    assert block(build(), "principles") == expected


@dataclass
class Ctx:
    section_index: int = 1
    section_heading: str = "왜 어텐션인가"
    paragraph_index: int = 2
    current_text: str = "어텐션은 모든 단어를 한 번에 비교해요."
    original_text: str = "어텐션은 모든 단어를 한 번에 비교해요."


def _strip_example(text):
    return text.replace("문단 id(s1p1 같은 기호)", "")


# T-PP8
@pytest.mark.parametrize("kind", ["ask", "rewrite"])
def test_stage3_prompts_deterministic_and_no_pid(kind):
    ctxs = [Ctx(), Ctx(current_text="고친 글이에요. 쉽게 바꿨어요.")]
    for ctx in ctxs:
        if kind == "ask":
            make = lambda: prompts.build_ask_prompt("why", "모든 단어", ctx, "트랜스포머", ["토큰"], STUDENT)  # noqa: E731
        else:
            make = lambda: prompts.build_rewrite_prompt("모든 단어", ctx, "트랜스포머", ["토큰"], STUDENT)  # noqa: E731
        a, b = make(), make()
        assert a.full_text == b.full_text
        assert [bl.key for bl in a.blocks] == ["principles", "learner", "request", "output"]
        assert a.full_text == "\n\n".join(f"## [{bl.title}]\n{bl.text}" for bl in a.blocks)
        assert "s1p2" not in a.full_text
        assert not re.search(r"s\d+p\d+", _strip_example(a.full_text))


def test_ask_rewrite_prompts_ignore_role_emphasis():
    for prof in (WORKER, STUDENT):
        ask = prompts.build_ask_prompt("why", "모든 단어", Ctx(), "트랜스포머", [], prof).full_text
        rw = prompts.build_rewrite_prompt("", Ctx(), "트랜스포머", [], prof).full_text
        for p in (ask, rw):
            assert "신분별 강조" not in p and "분량 규칙" not in p
            assert "원칙 P3" not in p and "원칙 P6" not in p
            assert "약점" not in p


# ---------------------------------------------------------------------------
# 4단계: 논문·약점 묶기 (4단계 설계 9.2절 T-PR1~6, T-WK1~3)
# ---------------------------------------------------------------------------
from app.schemas import Paper  # noqa: E402

PAPERS2 = [
    Paper(n=1, openalex_id="https://openalex.org/W1", title="Attention Is All You Need",
          url="https://doi.org/10.48550/arxiv.1706.03762", year=2017, cited_by_count=1, type="preprint",
          abstract="The dominant sequence transduction models."),
    Paper(n=2, openalex_id="https://openalex.org/W2", title="A Survey of Transformers",
          url="https://doi.org/10.1/s", year=2022, type="review", is_review=True,
          abstract="Transformers have achieved great success."),
]


def build_p(papers, weaknesses=None, req=None):
    req = req or MaterialRequest(topic="트랜스포머", scope="셀프 어텐션 위주로")
    return prompts.build_prompt(req, prompts.SAMPLE_PROFILE, weaknesses or [], papers=papers)


# T-PR1
def test_pr1_no_papers_principles_unchanged():
    expected = "\n".join(["아래 규칙을 지켜 교재를 써라."] + [P_TEXTS[f"P{i}"] for i in range(1, 9)])
    assert block(build_p(None), "principles") == expected
    assert block(build_p([]), "principles") == expected


# T-PR2
def test_pr2_citation_rule_last_line():
    text = block(build_p(PAPERS2), "principles")
    assert text.splitlines()[-1] == prompts.CITATION_RULE
    assert "초록에 있는 내용에만 [n] 인용할 것" in prompts.CITATION_RULE
    # P1~P8은 그대로
    for i in range(1, 9):
        assert P_TEXTS[f"P{i}"] in text


# T-PR3
def test_pr3_request_block_with_papers():
    text = block(build_p(PAPERS2), "request")
    assert "[1] Attention Is All You Need (2017)" in text
    assert "[2] A Survey of Transformers (2022, 리뷰)" in text
    assert "초록: The dominant sequence transduction models." in text
    assert "번호는 [1]~[2]" in text and "관련 논문 초록 (2편" in text
    assert prompts.CITE_HOW in text
    assert prompts.NO_PAPERS_LINE not in text
    assert "https://" not in text
    full = build_p(PAPERS2).full_text
    assert "doi.org" not in full


def test_pr3_paper_without_year():
    p = PAPERS2[0].model_copy(update={"year": None})
    assert "[1] Attention Is All You Need\n" in block(build_p([p]), "request")


# T-PR4
def test_pr4_output_block_stage4_rules():
    text = block(build_p(PAPERS2), "output")
    assert '"recall_answer"' in text
    assert "오해" in text
    assert "references는 항상 빈 배열" in text
    # 8단계 8.2절: mindmap_mermaid·diagram_mermaid → overview·visual
    for key in ["title", "intro", "overview", "terms", "sections", "paragraphs",
                "visual", "diagram_after", "recall_question", "summary", "quiz",
                "source_paragraph", "references"]:
        assert f'"{key}"' in text, key
    assert block(build_p(None), "output") == text  # 출력 블록은 논문 유무와 무관


# T-PR5
def test_pr5_deterministic_with_papers():
    ws = [_weak(i, day=i) for i in range(1, 4)]
    assert build_p(PAPERS2, ws).full_text == build_p([p.model_copy() for p in PAPERS2], ws).full_text


# T-PR6
def test_pr6_paper_query_prompt():
    b = prompts.build_paper_query_prompt("트랜스포머", "셀프 어텐션 위주로", "beginner")
    full = b.full_text
    for h in HEADERS:
        assert full.count(h) == 1
    assert "JSON" in full and '{"query": "..."}' in full
    assert "트랜스포머" in full and "셀프 어텐션 위주로" in full and "수준: 입문" in full
    sp = prompts.SAMPLE_PROFILE
    assert sp.major not in full
    for w in prompts.SAMPLE_WEAKNESSES:
        assert w.concept not in full
    assert "지정 없음" in prompts.build_paper_query_prompt("RAG", "", "advanced").full_text


def W(id_, concept, source, count, day, key=None, resolved=False):
    return Weakness(id=id_, concept=concept, source=source, count=count, resolved=resolved,
                    updated_at=f"2026-12-{day:02d}T10:00:00", concept_key=key or "")


# T-WK1
def test_wk1_merge_question_and_quiz():
    ws = [W(3, "소프트맥스", "question", 2, 1, "소프트맥스"), W(9, "Softmax(소프트맥스)", "quiz", 1, 2, "소프트맥스")]
    [line] = prompts.merge_weaknesses(ws)
    assert line.count == 3
    assert line.sources == {"question": 2, "quiz": 1}
    assert sorted(line.ids) == [3, 9] and line.ids[0] == 9  # 최근 순
    assert line.concept == "소프트맥스"  # 작은 id 행 이름
    assert line.id == 9 and line.source == "quiz"  # 최근 행
    text = block(build_p(None, ws), "learner")
    assert "- 소프트맥스 (질문 2회 · 퀴즈 오답 1회)" in text
    assert "Softmax" not in text


def test_wk1_empty_key_falls_back_to_normalized_concept():
    ws = [W(1, "소프트 맥스", "question", 1, 1), W(2, "소프트맥스", "quiz", 1, 2)]
    [line] = prompts.merge_weaknesses(ws)
    assert line.sources == {"question": 1, "quiz": 1}


def test_wk1_resolved_rows_excluded():
    ws = [W(1, "토큰", "question", 2, 1, "토큰", resolved=True), W(2, "토큰", "quiz", 1, 2, "토큰")]
    [line] = prompts.merge_weaknesses(ws)
    assert line.sources == {"quiz": 1} and line.ids == [2]


# T-WK2
def test_wk2_six_concepts_plus_duplicate_gives_five_unique():
    ws = [W(i, f"개념{i}", "question", 1, i, f"개념{i}") for i in range(1, 7)]
    ws.append(W(20, "개념6", "quiz", 1, 7, "개념6"))
    text = block(build_p(None, ws), "learner")
    lines = [ln for ln in text.splitlines() if re.match(r"^- 개념\d+", ln)]
    assert len(lines) == 5
    names = [re.match(r"^- (개념\d+)", ln).group(1) for ln in lines]
    assert len(set(names)) == 5
    assert names == ["개념6", "개념5", "개념4", "개념3", "개념2"]
    assert "- 개념6 (질문 1회 · 퀴즈 오답 1회)" in text


# T-WK3
def test_wk3_line_formats():
    f = prompts._weakness_line
    assert f(W(1, "A", "quiz", 1, 1)) == "- A (퀴즈 오답)"
    assert f(W(1, "A", "quiz", 2, 1)) == "- A (퀴즈 오답 2회)"
    assert f(W(1, "A", "question", 3, 1)) == "- A (질문 3회)"
    merged = prompts.merge_weaknesses([W(1, "A", "quiz", 2, 1, "a")])[0]
    assert f(merged) == "- A (퀴즈 오답 2회)"
