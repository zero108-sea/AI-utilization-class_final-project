"""약점 개념 이름 정하기 (3단계 설계 5.1절, D3-6).

드래그 질문 1번 → 약점 목록에 넣을 "개념 이름"과 묶음용 키를 정한다.
- normalize_key(): 표기가 조금 달라도 같은 약점으로 묶이게 하는 키("Q·K·V 역할" == "qkv 역할").
- resolve_concept(): 용어 뜻이면 선택 글, 왜?/예시는 LLM이 준 이름 → 용어 목록 표기에 맞춤 → 대체 규칙.
"""

from __future__ import annotations

import unicodedata

from typing import TYPE_CHECKING

from app.schemas import _PID_RE  # 문단 id 모양(s1p2)은 개념명으로 쓰지 않음

if TYPE_CHECKING:
    from app.schemas import Material, QuizItem

MAX_CONCEPT_LEN = 30
_STRIP_CHARS = ".,!?:;\"'()[]{}「」『』<>“”‘’ \t\r\n"
PARTICLES = ("으로", "에서", "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "로", "도")


def normalize_key(text: str) -> str:
    """NFKC → 소문자 → 글자(유니코드 문자·숫자)만 남김."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in t if ch.isalnum())


def clean_concept(text: str) -> str:
    """앞뒤 공백·따옴표·괄호·문장부호 제거, 연속 공백 하나로."""
    t = " ".join((text or "").split())
    return t.strip(_STRIP_CHARS).strip()


def strip_particle(key: str, min_len: int = 2) -> str | None:
    """끝 조사 하나를 뗀 키(남은 키가 min_len자 이상일 때만). 없으면 None.

    4단계: 퀴즈 단답 채점(quiz.grade_short)은 min_len=1로 부른다("키를" → "키").
    """
    for p in PARTICLES:
        if key.endswith(p) and len(key) - len(p) >= min_len:
            return key[: -len(p)]
    return None


def _strip_particle(key: str) -> str | None:
    """3단계 이름 호환 (남은 키 2자 이상)."""
    return strip_particle(key, 2)


def match_term(text: str, terms: list[str]) -> str | None:
    """text가 용어 목록의 어떤 용어와 같은 개념이면 그 용어 표기, 아니면 None.

    조사 떼기는 여기(용어와 맞출 때)에서만 쓴다 — 표시 이름을 깎지 않게.
    """
    key = normalize_key(text)
    if not key:
        return None
    by_key = {}
    for t in terms:
        k = normalize_key(t)
        if k and k not in by_key:
            by_key[k] = t
    if key in by_key:
        return by_key[key]
    stripped = _strip_particle(key)
    if stripped and stripped in by_key:
        return by_key[stripped]
    return None


def _shorten(text: str) -> str:
    return text if len(text) <= MAX_CONCEPT_LEN else text[: MAX_CONCEPT_LEN - 1] + "…"


def resolve_concept(tag: str, selected_text: str, llm_concept: str, terms: list[str],
                    heading: str) -> tuple[str, str]:
    """(표시 이름, 키). 아래 순서로 처음 성공한 규칙 (설계 5.1절 표)."""
    # 1) 용어 뜻: 선택 글 자체가 개념
    if tag == "term":
        sel = clean_concept(selected_text)
        if 1 <= len(sel) <= MAX_CONCEPT_LEN:
            name = match_term(sel, terms) or sel
            if normalize_key(name):
                return name, normalize_key(name)

    # 2) LLM이 준 이름
    llm_name = clean_concept(llm_concept)
    raw_llm = " ".join((llm_concept or "").split())
    if (2 <= len(llm_name) <= MAX_CONCEPT_LEN and not raw_llm.endswith("?")
            and not _PID_RE.search(llm_name)):
        name = match_term(llm_name, terms) or llm_name
        if normalize_key(name):
            return name, normalize_key(name)

    # 3) 선택 글 안에 들어 있는 용어 중 가장 긴 것
    sel_key = normalize_key(selected_text)
    found = [t for t in terms if normalize_key(t) and normalize_key(t) in sel_key]
    if found:
        name = max(found, key=lambda t: len(normalize_key(t)))
        return name, normalize_key(name)

    # 4) 섹션 제목
    name = _shorten(clean_concept(heading)) or "이 자료의 내용"
    return name, normalize_key(name) or "unknown"


# ---------------------------------------------------------------------------
# 4단계: 퀴즈 오답 개념 이름 (4단계 설계 4.3절, D4-7)
# ---------------------------------------------------------------------------
def quiz_correct_text(item: "QuizItem") -> str:
    """정답 글: 객관식이면 choices[answer], 단답이면 answer."""
    if item.choices and isinstance(item.answer, int) and 0 <= item.answer < len(item.choices):
        return item.choices[item.answer]
    return str(item.answer)


def resolve_quiz_concept(item: "QuizItem", material: "Material") -> tuple[str, str]:
    """(표시 이름, 키). 질문 + 정답 글 안의 가장 긴 용어 → 없으면 source_paragraph 섹션 제목.

    resolve_concept()를 tag="quiz", LLM 이름 ""로 그대로 부른다(3단계 규칙 3·4만 해당).
    """
    heading = ""
    for sec in material.sections:
        if any(p.id == item.source_paragraph for p in sec.paragraphs):
            heading = sec.heading
            break
    text = f"{item.q} {quiz_correct_text(item)}"
    return resolve_concept("quiz", text, "", [t.term for t in material.terms], heading)
