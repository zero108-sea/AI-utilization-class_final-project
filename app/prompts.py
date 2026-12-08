"""프롬프트 4블록 조립 (설계 7절).

생성(POST /api/materials)과 미리보기(POST /api/prompt/preview)는
모두 build_prompt() 하나만 거친다. 다른 곳에서 문자열을 덧붙이지 않는다.
3단계: /ask는 build_ask_prompt(), /rewrite는 build_rewrite_prompt()가 각각 유일한 조립 함수.
7단계: 용어 뜻 반영은 build_term_insert_prompt(), 재구성은 build_restructure_prompt()가 유일한 조립 함수.
       학습자 블록에 나이·성별 줄(값이 있을 때만, D7-4·D7-5).
4단계: 논문 초록·인용 규칙(papers가 1편 이상일 때만), 검색어 변환은 build_paper_query_prompt(),
       약점은 merge_weaknesses()로 개념 단위 한 줄(D4-6).
"""

from __future__ import annotations

import json
from typing import NamedTuple, Protocol, Sequence

from app.concepts import normalize_key
from app.config import RESTRUCTURE_INPUT_MAX_CHARS, RESTRUCTURE_MAX_QUESTIONS
from app.schemas import (BuiltPrompt, LearnerProfile, MaterialDetail, MaterialRequest, Paper, PromptBlock,
                         Weakness, WeaknessOut)

# ---------------------------------------------------------------------------
# 영어 코드값 → 한국어 표기 (설계 D9)
# ---------------------------------------------------------------------------
LABELS: dict[str, dict[str, str]] = {
    "role": {"student": "학생", "worker": "직장인"},
    "level": {"beginner": "입문", "intermediate": "중급", "advanced": "심화"},
    "goal": {"exam": "시험", "work": "실무", "general": "교양"},
    "preferred_format": {"diagram": "도식 많이", "text": "글 위주"},
    "weakness_source": {"question": "질문", "quiz": "퀴즈 오답"},
}
# 7단계 D7-1: 성별 표기. LABELS에 넣지 않는 이유: eval/run_eval.py가 repr(LABELS)로 원칙 프롬프트 해시를
# 만들어 평가 결과(manifest)와 비교한다 → LABELS를 바꾸면 평가 해시가 달라진다. 화면용은 profile_labels().
GENDER_LABELS: dict[str, str] = {"female": "여성", "male": "남성", "other": "기타"}


def profile_labels() -> dict[str, dict[str, str]]:
    """GET/PUT /api/profile 응답 labels = LABELS + gender."""
    return {**LABELS, "gender": GENDER_LABELS}

# ---------------------------------------------------------------------------
# ① 원칙 블록: 계획서 2절 "프롬프트 규칙" 원문 (P1의 {major}만 치환, 설계 D8)
# ---------------------------------------------------------------------------
PRINCIPLES_HEADER = "아래 규칙을 지켜 교재를 써라."
PRINCIPLES: list[str] = [
    "P1. 본문 전에 학습자의 배경({major})에서 익숙한 개념 하나와 연결하는 도입 문단을 쓰고, 전체 구조를 개요 도식(tree)으로 먼저 제시하라",
    "P2. 입문: 용어마다 정의, 풀이 예제 2개 이상, 단계별 설명. 심화: 정의 생략, 예제 대신 응용 문제·반례·한계 중심",
    "P3. 섹션은 3~6개, 섹션당 300자~600자, 각 섹션 끝에 한 줄 요약. 핵심 용어 5~8개를 본문 전에 정의하라. 본문과 무관한 역사·일화는 넣지 마라",
    "P4. 도식은 설명하는 문단 바로 뒤에 넣고, 노드 라벨은 본문 용어와 똑같이 써라",
    "P5. '~해요'체로, 독자에게 말을 걸듯 써라",
    "P6. 각 섹션 끝에 답을 바로 보여주지 않는 회상 질문 1개, 마지막에 객관식+단답 퀴즈 5문항(정답 문단 id 포함)",
    "P7. 학습자가 고른 문장에 대해 '왜 그런가'를 2~3문장으로, 학습자 수준에 맞춰 설명하라. 원문 사실은 바꾸지 마라",
    "P8. 오답 해설은 학습자가 고른 보기의 오해를 짚고, 다시 읽을 문단을 지정하라. 칭찬만 하지 마라",
]

# ---------------------------------------------------------------------------
# ② 학습자 블록 문장 (설계 7.2절, D2)
# ---------------------------------------------------------------------------
LEVEL_RULES: dict[str, str] = {
    "beginner": "원칙 P2의 입문 규칙을 따른다",
    "intermediate": "입문과 심화의 중간: 핵심 용어만 짧게 정의하고, 풀이 예제 1개와 응용 문제 1개를 넣어라",
    "advanced": "원칙 P2의 심화 규칙을 따른다",
}
WEAKNESS_USAGE = (
    "위 약점 중 이번 주제와 관련된 개념이 있으면 더 자세히 풀어 설명하고 퀴즈에 포함하라. 관련 없으면 무시하라."
)
FORMAT_RULES: dict[str, str] = {
    "diagram": "섹션마다 도식을 넣어라",
    "text": "도식은 꼭 필요한 섹션에만 넣어라",
}
MAX_WEAKNESSES = 5

# 7단계 D7-4·D7-5: 나이·성별 (값이 있을 때만 줄이 생긴다 → 둘 다 비면 6단계와 글자까지 같다)
AGE_GENDER_RULE = ("나이는 도입 비유와 예시 소재를 고를 때만 참고하라(그 나이대에 익숙한 소재). "
                   "성별에 따라 내용·난이도·예시를 바꾸지 말고, 성별 고정관념이 담긴 예시나 표현을 쓰지 마라.")
SHORT_AGE_NOTE = "비유·예시를 고를 때만 참고"

# 3단계 신분별 강조 (3단계 설계 7.1절, 승인 A). {major}는 프로필 전공·직무로 치환
ROLE_EMPHASIS: dict[str, str] = {
    "worker": (
        "직장인은 학습 시간이 짧으므로 원칙 P3(분할·요약)를 더 강조하라. 문단은 결론부터 짧게 쓰고, "
        "섹션 한 줄 요약은 업무에 바로 쓸 수 있는 문장으로 써라. 예시는 학습자의 직무({major}) 맥락에서 골라라."
    ),
    "student": (
        "학생은 시험이 목표이므로 원칙 P6(인출 연습)을 더 강조하라. 회상 질문은 시험에 나올 핵심 개념을 "
        "스스로 설명하게 묻고, 퀴즈 오답 보기는 학생이 자주 하는 오해로 만들어라."
    ),
}


def minutes_rule(n: int) -> str:
    """하루 학습 시간 → 섹션당 글자 수 규칙 (P3 범위 300~600자 안에서만 조정, D3-13)."""
    if n <= 20:
        return f"하루 {n}분 안에 읽을 수 있게 섹션당 300~400자로 짧게 써라(원칙 P3 범위의 아래쪽)."
    if n <= 45:
        return "섹션당 원칙 P3 범위(300~600자) 안에서 써라."
    return "섹션당 원칙 P3 범위의 위쪽(500~600자)까지 써도 된다. 범위를 넘기지는 마라."

# ---------------------------------------------------------------------------
# ③ 요청 블록 (설계 7.3절)
# ---------------------------------------------------------------------------
LENGTH_RULES: dict[str, str] = {
    "short": "짧게: 섹션 3개",
    "normal": "보통: 섹션 4~5개",
}
NO_PAPERS_LINE = "관련 논문: 없음. 본문에 [n] 인용 번호를 넣지 말고 references는 빈 배열 []로 둬라."

# 4단계: 논문이 1편 이상일 때만 (4단계 설계 7.1~7.3절)
CITATION_RULE = (
    "신뢰성 규칙: 요청 블록에 있는 논문 초록에 있는 내용에만 [n] 인용할 것. "
    "초록에 없는 내용에는 번호를 붙이지 말고, 없는 번호를 만들지 마라."
)
PAPERS_HEADER = "관련 논문 초록 ({k}편, 번호는 [1]~[{k}]):"
CITE_HOW = (
    "인용 방법: 위 초록에 있는 내용을 본문에 쓸 때만 그 문장 끝에 [번호]를 붙여라"
    "(예: \"…처리해요 [1].\"). 한 문장에 여러 논문이면 [1][3]처럼 따로 써라. "
    "초록 문장을 그대로 번역해 붙이지 말고 학습자 수준에 맞게 풀어 써라. "
    "논문 제목·링크는 본문에 쓰지 말고 references는 빈 배열 []로 둬라(참고문헌은 서버가 채운다)."
)

# ---------------------------------------------------------------------------
# ④ 출력 형식 블록 (설계 7.4절, 계획서 4절 JSON 예시 원문)
# ---------------------------------------------------------------------------
OUTPUT_FORMAT_TEXT = """반드시 아래 JSON 스키마를 따르는 JSON 객체 하나만 출력하라. JSON 앞뒤에 설명 문장이나 ``` 코드블록을 붙이지 마라.
{"title": "...", "intro": {"analogy": "...", "overview": {"type": "tree", "root": "...", "children": ["...", {"label": "...", "children": ["..."]}]}},
 "terms": [{"term": "...", "definition": "..."}],
 "sections": [{"id": "s1", "heading": "...",
   "paragraphs": [{"id": "s1p1", "text": "... [1]"}],
   "visual": {"type": "steps", "items": ["...", "..."]}, "diagram_after": "s1p1", "recall_question": "...", "recall_answer": "...", "summary": "..."}],
 "quiz": [{"q": "...", "choices": ["..."], "answer": 0, "explanation": "...", "source_paragraph": "s1p1"}],
 "references": [{"n": 1, "title": "...", "url": "..."}]}
규칙:
- sections[].id는 "s1", "s2"… 순서대로, paragraphs[].id는 "s{섹션번호}p{문단번호}" (예: s2p3).
- 도식은 Mermaid 코드가 아니라 JSON 데이터로 쓴다. intro.overview는 주제 전체 구조를 보여 주는 tree 하나다(root는 주제, children은 섹션의 핵심 개념).
- sections[].visual에는 그 섹션 도식 하나를 아래 다섯 모양 중 하나로 쓴다. 도식이 필요 없는 섹션은 null.
  steps(순서·절차·계산 과정, 2~7칸): {"type": "steps", "items": ["...", "..."]}
  sequence(둘·셋이 주고받는 순서, 주체 2~3·메시지 1~8개, from·to는 actors 번호 0부터): {"type": "sequence", "actors": ["A", "B"], "messages": [{"from": 0, "to": 1, "label": "..."}]}
  compare(2~3개 대상의 차이, 행 2~6개, 행 = [기준, 대상별 값]): {"type": "compare", "columns": ["A", "B"], "rows": [["기준", "A 값", "B 값"]]}
  tree(종류·구성, 가지 2~6개·가지마다 잎 0~4개, 잎이 없으면 가지를 문자열로): {"type": "tree", "root": "...", "children": [{"label": "...", "children": ["..."]}]}
  cycle(끝이 처음으로 돌아가는 반복, 3~6칸): {"type": "cycle", "items": ["...", "...", "..."]}
- 모양 고르기: 시간·계산 순서면 steps, 두 주체가 메시지를 주고받으면 sequence, 차이·장단점이면 compare, 종류·구성 요소면 tree, 되풀이되면 cycle. 칸 두 개짜리 도식은 만들지 말고 null로 둔다.
- 도식 글자는 20자 이내 명사구로, 본문에 나온 용어를 글자 그대로 쓴다(원칙 P4). [n] 인용 번호와 문단 id는 넣지 않는다.
- quiz는 5문항: 객관식 4문항(choices 4개, answer는 0부터 시작하는 정답 번호) + 단답 1문항(choices는 빈 배열 [], answer는 정답 문자열).
- quiz[].source_paragraph는 정답 근거가 있는 문단 id.
- 모든 문자열은 한국어로 쓴다.
- sections[].diagram_after에는 그 도식이 설명하는 문단의 id를 넣는다(예: "s1p2"). 도식이 없으면 빈 문자열 "".
- quiz[].explanation에는 문단 id(s1p1 같은 기호)를 쓰지 마라. 다시 읽을 곳은 섹션 제목으로 말하고(예: "'Q·K·V 계산' 부분을 다시 읽어 보세요"), 정확한 문단은 source_paragraph에만 적는다.
- 본문·용어 정의·요약·회상 질문·퀴즈 문제와 해설을 모두 '~해요'체로 쓴다. '~합니다', '~이다'로 끝내지 않는다.
- sections[].recall_answer에는 recall_question의 모범 답을 1~2문장으로 쓴다. 화면은 학습자가 [답 보기]를 눌러야 보여 준다.
- quiz[].explanation은 정답의 근거와 함께, 오답 보기들이 어떤 오해에서 나오는지 짧게 짚는다(원칙 P8). 칭찬 문장은 쓰지 않는다.
- references는 항상 빈 배열 []로 둔다. 참고문헌 목록은 서버가 요청 블록의 논문으로 채운다."""

BLOCK_TITLES: dict[str, str] = {
    "principles": "1. 원칙 블록",
    "learner": "2. 학습자 블록",
    "request": "3. 요청 블록",
    "output": "4. 출력 형식 블록",
}

# ---------------------------------------------------------------------------
# 고정 샘플 (화면설계서 S1 예시). 2단계부터는 테스트용 — main.py는 DB 프로필을 쓴다.
# ---------------------------------------------------------------------------
SAMPLE_PROFILE = LearnerProfile(
    role="student",
    major="컴퓨터공학과 3학년",
    level="intermediate",
    goal="exam",
    preferred_format="diagram",
    daily_minutes=30,
)
SAMPLE_WEAKNESSES: list[Weakness] = [
    Weakness(id=1, concept="어텐션의 Q·K·V 역할", source="quiz", count=1,
             resolved=False, updated_at="2026-11-30T21:00:00"),
    Weakness(id=2, concept="LSTM 게이트", source="question", count=2,
             resolved=False, updated_at="2026-11-29T20:00:00"),
    Weakness(id=3, concept="인덱스와 B-트리", source="question", count=1,
             resolved=False, updated_at="2026-11-28T19:00:00"),
]


# ---------------------------------------------------------------------------
# 블록 조립
# ---------------------------------------------------------------------------
def _principles_block(profile: LearnerProfile, papers: Sequence[Paper] | None = None) -> str:
    lines = [PRINCIPLES_HEADER]
    lines += [p.replace("{major}", profile.major) for p in PRINCIPLES]
    if papers:  # 논문 0편·None이면 3단계와 글자까지 같다
        lines.append(CITATION_RULE)
    return "\n".join(lines)


def _weakness_line(w: Weakness) -> str:
    """약점 한 줄. 묶인 줄(sources 있음)이면 출처별 횟수 (4단계 설계 5.1절 표)."""
    sources = getattr(w, "sources", None) or {w.source: w.count}
    q = sources.get("question", 0)
    z = sources.get("quiz", 0)
    qlabel = LABELS["weakness_source"]["question"]
    zlabel = LABELS["weakness_source"]["quiz"]
    if q and z:
        return f"- {w.concept} ({qlabel} {q}회 · {zlabel} {z}회)"
    if z:
        return f"- {w.concept} ({zlabel})" if z == 1 else f"- {w.concept} ({zlabel} {z}회)"
    return f"- {w.concept} ({qlabel} {q}회)"


def _recent_key(w: Weakness) -> tuple[str, int]:
    return (w.updated_at, w.id)


def merge_weaknesses(weaknesses: Sequence[Weakness], *,
                     include_resolved: bool = False) -> list[WeaknessOut]:
    """같은 개념(concept_key, 비었으면 normalize_key(concept))의 행을 한 줄로 묶는다 (D4-6).

    - id·source·updated_at: 가장 최근에 바뀐 행 / concept: 가장 작은 id 행의 표시 이름
    - count: 합계, sources: 출처별 횟수, ids: 묶인 행 id(최근 순)
    - 기본은 미해결만. include_resolved=True면 해결된 행도 묶는다(PATCH 응답용), resolved는 전부 해결일 때만 True.
    결과는 updated_at·id 최근 순. in_prompt는 False로 두고 호출자가 채운다.
    """
    groups: dict[str, list[Weakness]] = {}
    for w in weaknesses:
        if w.resolved and not include_resolved:
            continue
        key = w.concept_key or normalize_key(w.concept) or f"#{w.id}"
        groups.setdefault(key, []).append(w)

    out: list[WeaknessOut] = []
    for key, rows in groups.items():
        rows_recent = sorted(rows, key=_recent_key, reverse=True)
        latest = rows_recent[0]
        first = min(rows, key=lambda w: w.id)
        sources: dict[str, int] = {}
        for w in rows:
            sources[w.source] = sources.get(w.source, 0) + w.count
        out.append(WeaknessOut(
            id=latest.id, concept=first.concept, source=latest.source,
            count=sum(w.count for w in rows), resolved=all(w.resolved for w in rows),
            updated_at=latest.updated_at, concept_key=key, sources=sources,
            ids=[w.id for w in rows_recent], in_prompt=False,
        ))
    out.sort(key=_recent_key, reverse=True)
    return out


def select_weaknesses(weaknesses: Sequence[Weakness]) -> list[WeaknessOut]:
    """학습자 블록에 넣을 약점: 미해결만 개념 단위로 묶은 뒤 updated_at 최근 순(같으면 id 큰 순), 최대 5개.

    GET /api/profile의 in_prompt 표시도 이 함수로 계산한다(화면과 프롬프트가 어긋나지 않게).
    """
    return merge_weaknesses(weaknesses)[:MAX_WEAKNESSES]


_select_weaknesses = select_weaknesses  # 1단계 이름 호환


def _learner_block(profile: LearnerProfile, weaknesses: list[Weakness]) -> str:
    selected = select_weaknesses(weaknesses)
    weak_lines = [_weakness_line(w) for w in selected] or ["- 없음"]
    age = getattr(profile, "age", None)
    gender = getattr(profile, "gender", None)
    lines = [
        f"신분: {LABELS['role'][profile.role]}",
        f"전공·직무: {profile.major}",
        *([f"나이: {age}세"] if age is not None else []),
        *([f"성별: {GENDER_LABELS[gender]}"] if gender else []),
        f"수준: {LABELS['level'][profile.level]}",
        f"목적: {LABELS['goal'][profile.goal]}",
        f"선호 형식: {LABELS['preferred_format'][profile.preferred_format]}",
        f"하루 학습 시간: {profile.daily_minutes}분",
        f"최근 약점(최근 순, 최대 {MAX_WEAKNESSES}개):",
        *weak_lines,
        f"수준 규칙: {LEVEL_RULES[profile.level]}",
        f"약점 활용: {WEAKNESS_USAGE}",
        f"선호 형식 반영: {FORMAT_RULES[profile.preferred_format]}",
        f"신분별 강조: {ROLE_EMPHASIS[profile.role].replace('{major}', profile.major)}",
        f"분량 규칙: {minutes_rule(profile.daily_minutes)}",
    ]
    if age is not None or gender:
        lines.append(f"나이·성별 반영: {AGE_GENDER_RULE}")
    return "\n".join(lines)


def _paper_title_line(p: Paper) -> str:
    """'[1] 제목 (2017, 리뷰)'. 연도·리뷰가 모두 없으면 괄호를 뺀다. URL은 넣지 않는다(D4-8)."""
    extra = [str(p.year)] if p.year else []
    if p.is_review:
        extra.append("리뷰")
    return f"[{p.n}] {p.title}" + (f" ({', '.join(extra)})" if extra else "")


def _papers_lines(papers: Sequence[Paper]) -> list[str]:
    lines = [PAPERS_HEADER.format(k=len(papers))]
    for p in papers:
        lines += [_paper_title_line(p), f"초록: {p.abstract}"]
    lines.append(CITE_HOW)
    return lines


def _request_block(req: MaterialRequest, papers: Sequence[Paper] | None) -> str:
    # papers가 None 또는 [] → "논문 없음" 문장(1단계 그대로). 1편 이상 → 초록 [1]~[k] + 인용 방법
    lines = [
        f"주제: {req.topic}",
        f"세부 범위: {req.scope or '지정 없음'}",
        f"분량: {LENGTH_RULES[req.length]}",
    ]
    lines += _papers_lines(papers) if papers else [NO_PAPERS_LINE]
    return "\n".join(lines)


def _output_block() -> str:
    return OUTPUT_FORMAT_TEXT


def _join(blocks: list[PromptBlock]) -> str:
    return "\n\n".join(f"## [{b.title}]\n{b.text}" for b in blocks)


def build_prompt(
    req: MaterialRequest,
    profile: LearnerProfile,
    weaknesses: list[Weakness],
    papers: Sequence[Paper] | None = None,
) -> BuiltPrompt:
    """생성·미리보기 공통의 유일한 조립 함수. papers는 PaperFinder가 고른 논문(없으면 None/[])."""
    texts = {
        "principles": _principles_block(profile, papers),
        "learner": _learner_block(profile, weaknesses),
        "request": _request_block(req, papers),
        "output": _output_block(),
    }
    blocks = [PromptBlock(key=k, title=BLOCK_TITLES[k], text=texts[k]) for k in BLOCK_TITLES]
    return BuiltPrompt(blocks=blocks, full_text=_join(blocks))



# ---------------------------------------------------------------------------
# 3단계: /ask·/rewrite 프롬프트 (3단계 설계 7.2·7.3절)
# ---------------------------------------------------------------------------
class ParagraphContextLike(Protocol):
    """main.ParagraphContext와 같은 모양(순환 import 방지용)."""

    section_index: int
    section_heading: str
    paragraph_index: int
    current_text: str
    original_text: str


def _principle(code: str) -> str:
    """PRINCIPLES 리스트에서 'P7.' 같은 항목을 그대로 꺼낸다(문자열 복사 금지 규칙)."""
    for p in PRINCIPLES:
        if p.startswith(code + "."):
            return p
    raise KeyError(code)


ASK_PRINCIPLES_HEADER = "아래 규칙을 지켜 학습자의 질문에 답하라."
REWRITE_PRINCIPLES_HEADER = "아래 규칙을 지켜 문단을 다시 써라."
FACT_RULE = (
    "사실 규칙: 원문의 사실은 바꾸지 말 것. 문단 내용과 어긋나게 설명하지 말고, 문단에 없는 내용은 "
    "널리 알려진 사실만 짧게 덧붙여라. 확실하지 않으면 확실하지 않다고 말하라."
)
REWRITE_RULE = (
    "고쳐 쓰기 규칙: '처음 원문'에 없는 새 사실·수치를 더하지 마라. 숫자·고유명사·인용 번호 [n]은 그대로 둬라. "
    "핵심 용어 이름은 바꾸지 마라(도식 라벨과 같아야 한다, 원칙 P4)."
)

ASK_LEVEL_RULES: dict[str, str] = {
    "beginner": "전문 용어는 쉬운 말로 풀고, 학습자 배경에서 익숙한 비유를 들어도 좋다",
    "intermediate": "핵심 용어는 그대로 쓰되 처음 나오면 짧게 풀어라",
    "advanced": "정의는 생략하고 원리·조건·한계 중심으로 답하라",
}
REWRITE_LEVEL_RULES: dict[str, str] = {
    "beginner": "전문 용어는 쉬운 말로 풀어 쓰고, 한 문장에 한 가지 내용만 담아 짧게 써라",
    "intermediate": "핵심 용어는 그대로 두고, 긴 문장을 나누고 군더더기를 빼라",
    "advanced": "용어와 정확성은 그대로 두고 문장 구조만 단순하게 써라",
}

TAG_LABELS: dict[str, str] = {"why": "왜?", "example": "예를 들면?", "term": "용어 뜻"}
TAG_REQUESTS: dict[str, str] = {
    "why": "학습자가 고른 부분에 대해 '왜 그런가'를 2~3문장으로, 학습자 수준에 맞춰 설명하라.",
    "example": (
        "학습자가 고른 부분을 보여 주는 구체적인 예를 하나 들어 2~3문장으로, 학습자 수준에 맞춰 설명하라. "
        "예는 학습자의 전공·직무({major})에서 익숙한 상황으로 골라라."
    ),
    "term": (
        "학습자가 고른 용어(또는 표현)의 뜻을 2~3문장으로, 학습자 수준에 맞춰 설명하라. "
        "이 문단에서 어떤 뜻으로 쓰였는지를 중심으로 설명하라."
    ),
}
REWRITE_REQUEST = "'고칠 글'을 지금보다 더 쉽게 다시 써라. 문단 하나로, 길이는 '고칠 글'의 0.7~1.5배로."

ASK_OUTPUT_FORMAT_TEXT = """반드시 아래 JSON 객체 하나만 출력하라. JSON 앞뒤에 설명 문장이나 ``` 코드블록을 붙이지 마라.
{"answer": "...", "concept": "..."}
규칙:
- answer는 2~3문장, '~해요'체로 쓴다. 문단 id(s1p1 같은 기호)와 Markdown 기호(**, #)를 쓰지 않는다.
- concept에는 학습자가 이해하지 못한 핵심 개념 이름 하나를 2~20자 명사구로 쓴다. 위 '핵심 용어'에 같은 개념이 있으면 그 이름을 글자 그대로 쓴다. 문장이나 질문 형태로 쓰지 마라.
- 모든 문자열은 한국어로 쓴다."""

REWRITE_OUTPUT_FORMAT_TEXT = """반드시 아래 JSON 객체 하나만 출력하라. JSON 앞뒤에 설명 문장이나 ``` 코드블록을 붙이지 마라.
{"text": "..."}
규칙:
- text는 줄바꿈 없는 문단 하나, '~해요'체로 쓴다.
- 문단 id(s1p1 같은 기호)와 Markdown 기호(**, #)를 쓰지 않는다.
- 모든 문자열은 한국어로 쓴다."""


def _short_learner_block(profile: LearnerProfile, rule_label: str, level_rules: dict[str, str]) -> str:
    """질문·고쳐 쓰기 공용 학습자 블록(약점·신분별 강조 없음 — 짧은 프롬프트 = 빠른 응답).

    7단계 D7-5: 나이 줄만(있을 때). 성별은 넣지 않는다.
    """
    age = getattr(profile, "age", None)
    return "\n".join([
        f"신분: {LABELS['role'][profile.role]}",
        f"전공·직무: {profile.major}",
        *([f"나이: {age}세 ({SHORT_AGE_NOTE})"] if age is not None else []),
        f"수준: {LABELS['level'][profile.level]}",
        f"{rule_label}: {level_rules[profile.level]}",
    ])


def _terms_line(terms: list[str]) -> str:
    return f"이 자료의 핵심 용어: {', '.join(terms) if terms else '없음'}"


def _built(texts: dict[str, str]) -> BuiltPrompt:
    blocks = [PromptBlock(key=k, title=BLOCK_TITLES[k], text=texts[k]) for k in BLOCK_TITLES]
    return BuiltPrompt(blocks=blocks, full_text=_join(blocks))


def build_ask_prompt(tag: str, selected_text: str, ctx: ParagraphContextLike, topic: str,
                     terms: list[str], profile: LearnerProfile) -> BuiltPrompt:
    """/ask의 유일한 조립 함수. profile은 자료 생성 당시 스냅샷(D3-5)."""
    principles = "\n".join([ASK_PRINCIPLES_HEADER, _principle("P7"), _principle("P5"), FACT_RULE])
    learner = _short_learner_block(profile, "답변 수준 규칙", ASK_LEVEL_RULES)
    request = "\n".join([
        f"주제: {topic}",
        f"섹션: {ctx.section_heading}",
        f"문단: {ctx.current_text}",
        f"학습자가 고른 부분: «{selected_text}»",
        f"질문 종류: {TAG_LABELS[tag]}",
        f"요청: {TAG_REQUESTS[tag].replace('{major}', profile.major)}",
        _terms_line(terms),
    ])
    return _built({"principles": principles, "learner": learner, "request": request,
                   "output": ASK_OUTPUT_FORMAT_TEXT})


def _target_lines(ctx: ParagraphContextLike) -> list[str]:
    """고칠 글 줄: 처음 원문과 같으면 한 줄, 다르면 원문(사실 기준) + 지금 글 두 줄 (/rewrite·용어 뜻 공용)."""
    if ctx.current_text == ctx.original_text:
        return [f"고칠 글(처음 원문, 사실 기준): {ctx.original_text}"]
    return [f"처음 원문(사실 기준): {ctx.original_text}",
            f"고칠 글(지금 보이는 글): {ctx.current_text}"]


def build_rewrite_prompt(selected_text: str, ctx: ParagraphContextLike, topic: str,
                         terms: list[str], profile: LearnerProfile) -> BuiltPrompt:
    """/rewrite의 유일한 조립 함수. 사실 기준은 처음 원문, 고치는 대상은 지금 글(D3-3)."""
    principles = "\n".join([REWRITE_PRINCIPLES_HEADER, _principle("P7"), _principle("P5"),
                            FACT_RULE, REWRITE_RULE])
    learner = _short_learner_block(profile, "고쳐 쓰기 수준 규칙", REWRITE_LEVEL_RULES)
    lines = [f"주제: {topic}", f"섹션: {ctx.section_heading}", *_target_lines(ctx)]
    if selected_text:
        lines.append(f"학습자가 특히 어려워한 부분: «{selected_text}»")
    lines.append(f"요청: {REWRITE_REQUEST}")
    lines.append(_terms_line(terms))
    return _built({"principles": principles, "learner": learner, "request": "\n".join(lines),
                   "output": REWRITE_OUTPUT_FORMAT_TEXT})


# ---------------------------------------------------------------------------
# 4단계: 논문 검색어 변환 프롬프트 (4단계 설계 7.5절)
# 학습자 블록에는 수준만 — 전공·약점 같은 사용자 정보는 외부 검색과 무관하므로 넣지 않는다.
# ---------------------------------------------------------------------------
PAPER_QUERY_PRINCIPLES = """아래 규칙을 지켜 학술 논문 검색어를 만들어라.
- 학술 데이터베이스(OpenAlex)에서 영어 논문 제목·초록과 잘 맞는 영어 검색어를 2~6단어로 만든다.
- 주제의 표준 영어 용어를 쓴다(예: 트랜스포머 → transformer, 해시 테이블 → hash table).
- 세부 범위가 있으면 핵심어 1~2개를 더한다. 따옴표·AND/OR·기호는 쓰지 않는다."""

PAPER_QUERY_OUTPUT_FORMAT_TEXT = """반드시 아래 JSON 객체 하나만 출력하라. JSON 앞뒤에 설명 문장이나 ``` 코드블록을 붙이지 마라.
{"query": "..."}
- query는 영어 소문자 2~6단어."""


def build_paper_query_prompt(topic: str, scope: str, level: str) -> BuiltPrompt:
    """검색어 변환의 유일한 조립 함수. DB에 저장하지 않는다."""
    request = "\n".join([f"주제: {topic}", f"세부 범위: {scope or '지정 없음'}"])
    return _built({"principles": PAPER_QUERY_PRINCIPLES,
                   "learner": f"수준: {LABELS['level'].get(level, level)}",
                   "request": request,
                   "output": PAPER_QUERY_OUTPUT_FORMAT_TEXT})


# ---------------------------------------------------------------------------
# 7단계: 용어 뜻 반영 (7단계 설계 7.2절). 미리보기 없음(/rewrite와 같은 정책), 전문은 DB에 저장.
# ---------------------------------------------------------------------------
TERM_INSERT_PRINCIPLES_HEADER = "아래 규칙을 지켜 문단에 용어 뜻을 녹여 다시 써라."
TERM_INSERT_RULE = ("고쳐 쓰기 규칙: '고칠 글'의 내용·순서·숫자·고유명사·인용 번호 [n]은 그대로 두고, "
                    "'용어 뜻'을 한두 문장이나 괄호 풀이로 자연스럽게 넣어라. 용어 뜻에 없는 새 사실을 더하지 마라. "
                    "용어 이름은 글자 그대로 써라.")
TERM_INSERT_REQUEST = "'고칠 글'에 위 용어 뜻을 녹여 문단 하나로 다시 써라. 길이는 '고칠 글'의 2배를 넘기지 마라."


def build_term_insert_prompt(term: str, answer: str, ctx: ParagraphContextLike, topic: str,
                             terms: list[str], profile: LearnerProfile) -> BuiltPrompt:
    """용어 뜻 반영의 유일한 조립 함수. profile은 자료 생성 당시 스냅샷(D7-6)."""
    principles = "\n".join([TERM_INSERT_PRINCIPLES_HEADER, _principle("P4"), _principle("P5"),
                            FACT_RULE, TERM_INSERT_RULE])
    learner = _short_learner_block(profile, "고쳐 쓰기 수준 규칙", REWRITE_LEVEL_RULES)
    lines = [f"주제: {topic}", f"섹션: {ctx.section_heading}", *_target_lines(ctx),
             f"넣을 용어: «{term}»",
             f"용어 뜻(학습자가 받은 설명): {answer}",
             f"요청: {TERM_INSERT_REQUEST}",
             _terms_line(terms)]
    return _built({"principles": principles, "learner": learner, "request": "\n".join(lines),
                   "output": REWRITE_OUTPUT_FORMAT_TEXT})


# ---------------------------------------------------------------------------
# 7단계: 재구성 (7단계 설계 7.3절). ①·②·④는 생성과 같은 함수를 그대로 쓴다.
# ---------------------------------------------------------------------------
RESTRUCTURE_REQUEST_HEAD = "요청: 아래 '지금 자료'를 학습자가 공부하며 남긴 기록을 반영해 처음부터 다시 짜라."
RESTRUCTURE_RULES = [
    "재구성 규칙:",
    "- 지금 자료의 사실과 핵심 용어 이름은 유지하라. 새 사실·수치를 지어내지 마라.",
    "- '학습자가 직접 고친 문단'의 내용은 빠짐없이 살려라. 학습자가 쓴 표현을 되도록 그대로 써라.",
    "- '학습자가 물어본 것'의 답 내용을 관련 문단에 자연스럽게 녹여라. 질문과 답 형식으로 따로 붙이지 마라.",
    "- '용어 뜻' 질문의 용어는 핵심 용어(terms)에도 넣어라. 이미 있으면 정의를 보강하라.",
    "- 섹션 id·문단 id는 출력 형식 규칙대로 처음부터 다시 매겨라. 퀴즈는 새 본문으로 새로 만들어라.",
]
RESTRUCTURE_CITE_RULE = ("인용: 지금 자료에 붙어 있는 [n] 번호만, 그 번호가 붙어 있던 내용을 쓸 때 그대로 붙여라. "
                         "새 번호를 만들지 말고 references는 빈 배열 []로 둬라(참고문헌은 서버가 채운다).")


class RestructureInputTooLong(Exception):
    """질문을 모두 빼도 요청 블록이 RESTRUCTURE_INPUT_MAX_CHARS를 넘음 (→ 413 INPUT_TOO_LONG)."""


class RestructurePrompt(NamedTuple):
    built: BuiltPrompt
    used_questions: int
    dropped_questions: int


def _restructure_request(detail: MaterialDetail, questions: list) -> str:
    """요청 블록. questions는 오래된 것부터."""
    mat = detail.material
    # 8단계 D8-21: Mermaid 필드는 빼고 overview·visual은 남긴다(model_dump 사본에서 지움 → 원본 불변)
    data = mat.model_dump(mode="json", exclude={"quiz", "references"})
    data["intro"].pop("mindmap_mermaid", None)
    for sec in data["sections"]:
        sec.pop("diagram_mermaid", None)
    current = json.dumps(data, ensure_ascii=False)
    lines = [
        RESTRUCTURE_REQUEST_HEAD,
        f"주제: {detail.topic}",
        f"세부 범위: {detail.scope or '지정 없음'}",
        f"분량: {LENGTH_RULES[detail.length]}",
        *RESTRUCTURE_RULES,
        RESTRUCTURE_CITE_RULE if mat.references else NO_PAPERS_LINE,
        "지금 자료(JSON, 고친 문단 반영, 퀴즈·참고문헌 제외):",
        current,
    ]
    paras = {p.id: p.text for sec in mat.sections for p in sec.paragraphs}
    manual = [pid for pid in paras if (e := detail.edits.get(pid)) is not None and e.kind == "manual"]
    if manual:
        lines.append(f"학습자가 직접 고친 문단 ({len(manual)}개):")
        lines += [f"- {pid} {paras[pid]}" for pid in manual]
    if questions:
        lines.append(f"학습자가 물어본 것 ({len(questions)}개, 오래된 것부터):")
        lines += [f"- [{TAG_LABELS.get(q.tag, q.tag)}] «{q.selected_text}» → {q.answer}" for q in questions]
    return "\n".join(lines)


def build_restructure_prompt(detail: MaterialDetail, profile: LearnerProfile,
                             weaknesses: list[Weakness]) -> RestructurePrompt:
    """재구성의 유일한 조립 함수. profile = 자료 스냅샷 + 자료 수준, weaknesses = 지금 미해결 약점.

    질문은 최근 RESTRUCTURE_MAX_QUESTIONS개만, 오래된 것부터. 요청 블록이 상한을 넘으면 가장 오래된
    질문부터 하나씩 뺀다. 다 빼도 넘으면 RestructureInputTooLong.
    """
    # detail.questions는 최근 순 → 최근 N개를 고른 뒤 오래된 것부터로 뒤집는다
    recent = list(detail.questions[:RESTRUCTURE_MAX_QUESTIONS])
    chosen = list(reversed(recent))
    dropped = len(detail.questions) - len(chosen)
    request = _restructure_request(detail, chosen)
    while len(request) > RESTRUCTURE_INPUT_MAX_CHARS:
        if not chosen:
            raise RestructureInputTooLong(len(request))
        chosen.pop(0)
        dropped += 1
        request = _restructure_request(detail, chosen)
    texts = {
        "principles": _principles_block(profile, None),
        "learner": _learner_block(profile, weaknesses),
        "request": request,
        "output": _output_block(),
    }
    return RestructurePrompt(built=_built(texts), used_questions=len(chosen), dropped_questions=dropped)
