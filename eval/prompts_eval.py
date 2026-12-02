"""평가 전용 프롬프트 (5단계 설계 5.2절, 6.3절).

build_simple_prompt(): "단순 프롬프트" = 비교 기준선. CLAUDE.md "프롬프트 4블록" 규칙의 **의도된 예외**다.
  원칙 블록·학습자 블록·앱 출력 형식 블록을 일부러 빼고, 자동 지표 계산에 필요한 최소 JSON 형식만 붙인다.
  앱(app/)에서는 쓰지 않는다.
build_claims_prompt(): 사실 주장 추출(채점용). 4블록 구조.
"""

from __future__ import annotations

from app.prompts import BLOCK_TITLES
from app.schemas import BuiltPrompt, PromptBlock

LEVEL_WORDS = {"beginner": "입문", "advanced": "심화"}

SIMPLE_TITLES = {"request": "요청", "output": "출력 형식"}
SIMPLE_REQUEST_TEMPLATE = "{subject}에 대해 {level} 수준으로 설명해 줘. 마지막에 이해도 퀴즈 5문항을 내 줘."
SIMPLE_OUTPUT_TEXT = """반드시 아래 JSON 객체 하나만 출력하라. JSON 앞뒤에 설명 문장이나 ``` 코드블록을 붙이지 마라.
{"title": "...",
 "sections": [{"id": "s1", "heading": "...", "paragraphs": [{"id": "s1p1", "text": "..."}]}],
 "quiz": [{"q": "...", "choices": ["..."], "answer": 0, "explanation": "...", "source_paragraph": "s1p1"}]}
규칙:
- sections[].id는 "s1", "s2"… 순서대로, paragraphs[].id는 "s{섹션번호}p{문단번호}" (예: s2p3).
- 객관식은 choices에 보기를 넣고 answer는 0부터 시작하는 정답 번호. 단답은 choices를 빈 배열 [], answer는 정답 문자열.
- quiz[].source_paragraph는 정답 근거가 있는 문단 id.
- 모든 문자열은 한국어로 쓴다."""


def _join(blocks: list[PromptBlock]) -> str:
    # app.prompts._join과 같은 모양: "## [제목]\n본문"을 빈 줄로 잇는다
    return "\n\n".join(f"## [{b.title}]\n{b.text}" for b in blocks)


def build_simple_prompt(topic: str, scope: str, level: str) -> BuiltPrompt:
    subject = f"{topic} ({scope})" if scope else topic
    texts = {
        "request": SIMPLE_REQUEST_TEMPLATE.format(subject=subject, level=LEVEL_WORDS[level]),
        "output": SIMPLE_OUTPUT_TEXT,
    }
    blocks = [PromptBlock(key=k, title=SIMPLE_TITLES[k], text=texts[k]) for k in ("request", "output")]
    return BuiltPrompt(blocks=blocks, full_text=_join(blocks))


def simple_template_text() -> str:
    """manifest 해시용: 단순 프롬프트 상수를 이어 붙인 글."""
    return "\n".join([SIMPLE_REQUEST_TEMPLATE, SIMPLE_OUTPUT_TEXT, repr(SIMPLE_TITLES), repr(LEVEL_WORDS)])


# ---------------------------------------------------------------------------
# 사실 주장 추출 (설계 6.3절)
# ---------------------------------------------------------------------------
CLAIMS_PRINCIPLES = """아래 규칙을 지켜 교재 본문에서 사실 주장을 뽑아라.
- 참·거짓을 확인할 수 있는 사실 주장(정의, 동작 원리, 수치, 비교)만 고른다. 비유·권유·요약·질문 문장은 고르지 않는다.
- 본문 문장을 거의 그대로 옮기고, 본문에 없는 내용을 더하지 마라.
- 주장 하나에는 사실 하나만 담는다.
- 학자의 주장이나 이론을 소개하는 문장은 "누가 무엇을 주장했다(제안했다)"는 형태의 사실 주장으로 뽑는다."""
CLAIMS_LEARNER = "없음 (채점용 추출이라 학습자 정보를 쓰지 않는다)"
CLAIMS_REQUEST_TEMPLATE = "교재 본문:\n{body}\n핵심 사실 주장 10개를 본문 앞부분부터 뒷부분까지 고르게 뽑아라."
CLAIMS_OUTPUT_TEXT = """반드시 아래 JSON 객체 하나만 출력하라. JSON 앞뒤에 설명 문장이나 ``` 코드블록을 붙이지 마라.
{"claims": ["...", "..."]}
- claims는 정확히 10개, 각 10~150자, 한국어. 문단 id(s1p1 같은 기호)를 쓰지 않는다."""


def build_claims_prompt(body_text: str) -> BuiltPrompt:
    texts = {
        "principles": CLAIMS_PRINCIPLES,
        "learner": CLAIMS_LEARNER,
        "request": CLAIMS_REQUEST_TEMPLATE.format(body=body_text),
        "output": CLAIMS_OUTPUT_TEXT,
    }
    blocks = [PromptBlock(key=k, title=BLOCK_TITLES[k], text=texts[k]) for k in BLOCK_TITLES]
    return BuiltPrompt(blocks=blocks, full_text=_join(blocks))
