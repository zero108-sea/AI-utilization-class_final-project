"""퀴즈 채점·복습 대상 계산 (4단계 설계 4.3, 5.1절). LLM을 쓰지 않는다.

- grade(): 객관식은 번호 비교, 단답은 정규화 일치 → 불일치면 학습자 자기 채점 확인(D4-2).
- review_indices(): 문항마다 가장 최근 답(attempt_no 큰 것, 같으면 id 큰 것)이 오답인 문항 (D4-5).
- encode_given()/decode_given(): quiz_results.given_answer JSON 문자열 형태 (3.2절).
"""

from __future__ import annotations

import json
import re
from typing import Iterable, NamedTuple

from app.concepts import normalize_key, quiz_correct_text, strip_particle
from app.schemas import QuizItem


class InvalidAnswer(ValueError):
    """답 형식이 문항과 맞지 않음 (→ 422 INVALID_ANSWER)."""


class GradeResult(NamedTuple):
    is_correct: bool
    needs_confirm: bool
    self_marked: bool


def correct_text(item: QuizItem) -> str:
    """화면·개념용 정답 글."""
    return quiz_correct_text(item)


_PAREN_RE = re.compile(r"[(（]([^)）]*)[)）]")


def _candidate_keys(answer: str) -> set[str]:
    """정답 후보 키 = {정답 전체, 괄호 부분 뺀 글, 괄호 안 글, '/'·','로 나눈 각 조각}."""
    texts = [answer, _PAREN_RE.sub(" ", answer), *_PAREN_RE.findall(answer)]
    for base in list(texts):
        texts += re.split(r"[/,，]", base)
    return {k for k in (normalize_key(t) for t in texts) if k}


def grade_short(given: str, answer: str) -> bool:
    """정규화 일치(또는 끝 조사 하나 뗀 키 일치)면 참. 부분 포함은 참이 아님."""
    cands = _candidate_keys(answer)
    key = normalize_key(given)
    if not key:
        return False
    if key in cands:
        return True
    stripped = strip_particle(key, 1)
    return bool(stripped and stripped in cands)


def grade(item: QuizItem, answer: int | str, self_marked: bool | None) -> GradeResult:
    """2.5절 채점 규칙. 형식이 맞지 않으면 InvalidAnswer."""
    if item.choices:
        if isinstance(answer, bool) or not isinstance(answer, int):
            raise InvalidAnswer("객관식인데 답이 보기 번호가 아님")
        if not 0 <= answer < len(item.choices):
            raise InvalidAnswer("보기 번호가 범위를 벗어남")
        return GradeResult(answer == item.answer, False, False)

    if not isinstance(answer, str):
        raise InvalidAnswer("단답인데 답이 숫자임")
    if grade_short(answer, str(item.answer)):
        return GradeResult(True, False, False)  # 정규화 일치면 self_marked 무시
    if self_marked is None:
        return GradeResult(False, True, False)
    if self_marked:
        return GradeResult(True, False, True)  # 자기 채점으로 정답
    return GradeResult(False, False, False)


def review_indices(rows: Iterable) -> list[int]:
    """rows: quiz_index, attempt_no, id, is_correct를 가진 행(dict·sqlite3.Row). 3.3절 SQL과 같은 규칙."""
    latest: dict[int, tuple[tuple[int, int], bool]] = {}
    for r in rows:
        qi = int(r["quiz_index"])
        order = (int(r["attempt_no"]), int(r["id"]))
        if qi not in latest or order > latest[qi][0]:
            latest[qi] = (order, bool(r["is_correct"]))
    return sorted(qi for qi, (_, ok) in latest.items() if not ok)


def encode_given(answer: int | str, self_marked: bool) -> str:
    """객관식 2 → '2', 단답 → '"쿼리와 키"', 자기 채점 → '{"text": "...", "self_marked": true}'."""
    if isinstance(answer, str) and self_marked:
        return json.dumps({"text": answer, "self_marked": True}, ensure_ascii=False)
    return json.dumps(answer, ensure_ascii=False)


def decode_given(text: str) -> tuple[int | str, bool]:
    """encode_given의 반대. 깨진 값은 원문 문자열·self_marked=False (복원을 실패시키지 않음)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return ("" if text is None else str(text)), False
    if isinstance(data, bool):
        return str(text), False
    if isinstance(data, (int, str)):
        return data, False
    if isinstance(data, dict) and isinstance(data.get("text"), str):
        return data["text"], bool(data.get("self_marked", False))
    return str(text), False
