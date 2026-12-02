"""T-QZ1~T-QZ5: 퀴즈 채점·복습 대상·오답 개념 이름 (app/quiz.py, concepts.resolve_quiz_concept)."""

from __future__ import annotations

import pytest

from app import concepts, quiz
from app.db import _REVIEW_SQL
from app.schemas import Material, QuizItem
from tests.conftest import insert_quiz, s3_material_dict

MC = QuizItem(q="점수는?", choices=["QV", "KV", "QK"], answer=2, explanation="e", source_paragraph="s2p1")


def short(answer):
    return QuizItem(q="무엇?", choices=[], answer=answer, explanation="e", source_paragraph="s1p1")


# T-QZ1
def test_multiple_choice():
    assert quiz.grade(MC, 2, None) == quiz.GradeResult(True, False, False)
    assert quiz.grade(MC, 0, None).is_correct is False
    assert quiz.grade(MC, 0, True).is_correct is False  # 객관식은 self_marked 무시
    for bad in (3, -1, "2", True, False):
        with pytest.raises(quiz.InvalidAnswer):
            quiz.grade(MC, bad, None)


def test_short_answer_rejects_number():
    with pytest.raises(quiz.InvalidAnswer):
        quiz.grade(short("Query와 Key"), 1, None)


# T-QZ2
@pytest.mark.parametrize("given,ok", [
    ("query와 key", True), ("Query와Key", True), ("query와 key.", True), ("  QUERY와 KEY  ", True),
    ("Query", False), ("Key", False), ("Query와 Key와 Value", False),
])
def test_grade_short_query_key(given, ok):
    assert quiz.grade_short(given, "Query와 Key") is ok


@pytest.mark.parametrize("given,ok", [
    ("key", True), ("키", True), ("키를", True), ("Key", True), ("키(Key)", True), ("열쇠", False),
])
def test_grade_short_parenthesis(given, ok):
    assert quiz.grade_short(given, "키(Key)") is ok


def test_grade_short_slash_comma_and_partial():
    assert quiz.grade_short("해시", "해시 / hash") and quiz.grade_short("hash", "해시 / hash")
    assert quiz.grade_short("b", "a, b")
    assert quiz.grade_short("Query와 Key", "Key") is False  # 부분 포함은 참이 아님
    assert quiz.grade_short("", "Key") is False
    assert quiz.grade_short("...", "Key") is False


# T-QZ3
def test_grade_short_self_mark():
    item = short("Query와 Key")
    assert quiz.grade(item, "쿼리, 키", None) == quiz.GradeResult(False, True, False)
    assert quiz.grade(item, "쿼리, 키", True) == quiz.GradeResult(True, False, True)
    assert quiz.grade(item, "쿼리, 키", False) == quiz.GradeResult(False, False, False)
    # 정규화로 맞으면 self_marked는 무시하고 False
    assert quiz.grade(item, "query와 key", False) == quiz.GradeResult(True, False, False)
    assert quiz.grade(item, "query와 key", True) == quiz.GradeResult(True, False, False)


def test_encode_decode_given():
    assert quiz.encode_given(2, False) == "2"
    assert quiz.decode_given("2") == (2, False)
    s = quiz.encode_given("쿼리와 키", False)
    assert quiz.decode_given(s) == ("쿼리와 키", False)
    s = quiz.encode_given("쿼리, 키", True)
    assert quiz.decode_given(s) == ("쿼리, 키", True)
    assert quiz.decode_given("not json{") == ("not json{", False)
    assert quiz.decode_given("true") == ("true", False)
    assert quiz.decode_given("[1,2]") == ("[1,2]", False)


# T-QZ4
def rows(*items):
    """(id, attempt_no, quiz_index, is_correct)"""
    return [{"id": i, "attempt_no": a, "quiz_index": q, "is_correct": int(ok)} for i, a, q, ok in items]


def test_review_indices_python():
    r = rows((1, 1, 0, True), (2, 1, 1, False), (3, 1, 2, False), (4, 2, 1, True), (5, 2, 2, False))
    assert quiz.review_indices(r) == [2]
    assert quiz.review_indices([]) == []
    # 같은 attempt면 id 큰 것이 최신
    assert quiz.review_indices(rows((1, 3, 0, True), (2, 3, 0, False))) == [0]


def test_review_indices_python_equals_sql(db, material_saved):
    insert_quiz(db, material_saved, 1, [(0, True), (1, False), (2, False)])
    insert_quiz(db, material_saved, 2, [(1, True), (2, False)], mode="review")
    insert_quiz(db, material_saved, 3, [(0, False)])
    with db.connect() as conn:
        allrows = [dict(r) for r in conn.execute(
            "SELECT id, attempt_no, quiz_index, is_correct FROM quiz_results WHERE material_id=?",
            (material_saved,)).fetchall()]
        sql = [r["quiz_index"] for r in conn.execute(_REVIEW_SQL, (material_saved,)).fetchall()]
    assert quiz.review_indices(allrows) == sql == [0, 2]


# T-QZ5
def test_resolve_quiz_concept_term_then_heading():
    m = Material.model_validate(s3_material_dict())  # 용어: 토큰, 소프트맥스, 어텐션 가중치
    item = QuizItem(q="확률을 만드는 함수는?", choices=["시그모이드", "소프트맥스"], answer=1,
                    explanation="e", source_paragraph="s1p2")
    assert concepts.resolve_quiz_concept(item, m) == ("소프트맥스", "소프트맥스")
    # 가장 긴 용어
    item2 = QuizItem(q="어텐션 가중치는 무엇으로 만드나?", choices=["소프트맥스", "ReLU"], answer=0,
                     explanation="e", source_paragraph="s1p2")
    assert concepts.resolve_quiz_concept(item2, m)[0] == "어텐션 가중치"
    # 용어 없음 → source_paragraph 섹션 제목
    item3 = QuizItem(q="점수는?", choices=["QK", "KV"], answer=0, explanation="e", source_paragraph="s2p1")
    assert concepts.resolve_quiz_concept(item3, m) == ("Q·K·V 계산", concepts.normalize_key("Q·K·V 계산"))
    # 단답 정답 글도 본다
    item4 = QuizItem(q="이것은?", choices=[], answer="토큰", explanation="e", source_paragraph="s2p1")
    assert concepts.resolve_quiz_concept(item4, m)[0] == "토큰"


def test_strip_particle_public_alias():
    assert concepts.strip_particle("키를", 1) == "키"
    assert concepts.strip_particle("키를") is None  # 기본 min_len=2
    assert concepts._strip_particle("소프트맥스를") == "소프트맥스"
