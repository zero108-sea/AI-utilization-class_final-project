"""T-MT1~T-MT11: 자동 지표 계산 (손으로 센 값과 비교)."""

from __future__ import annotations

import pytest

from eval import metrics as M
from eval.report import METRICS_CSV_HEADER, build_report
from eval.store import ResultStore, read_csv
from tests.eval_helpers import item, load_fixture_item, principled_dict


# T-MT1
def test_mt1_split_sentences():
    assert len(M.split_sentences("첫 문장이에요. 둘째예요!\n셋째죠?")) == 3
    assert M.avg_sentence_chars(M.split_sentences("값이에요 [1].")) == 5  # "값이에요." = 5자


# T-MT2
def test_mt2_sentence_length():
    sents = M.split_sentences("가나 다라. 마바사 아자차카요.")  # 5자, 9자
    assert M.avg_sentence_chars(sents) == 7
    assert M.long_sentence_ratio(["가" * 50, "가" * 51]) == 0.5
    assert M.long_sentence_ratio(["가 " * 50]) == 0  # 공백 제외 50자


# T-MT3
@pytest.mark.parametrize("s,ok", [("정렬해요.", True), ("그렇죠?", True), ('예요"', True), ("맞아요!)", True),
                                  ("정렬합니다.", False), ("구조이다.", False)])
def test_mt3_yo(s, ok):
    assert M.ends_with_yo(s) is ok


def test_mt3_ratio():
    assert M.yo_ending_ratio(["해요.", "합니다."]) == 0.5


# T-MT4
def test_mt4_latin():
    assert M.latin_token_ratio("B-트리는 key를 정렬해요") == pytest.approx(2 / 3)


# T-MT5
def test_mt5_structure_principled():
    r = M.compute_item(load_fixture_item("T01_beginner_principled"))
    assert [r[k] for k in M.K_ITEMS] == [True, False, True, True, True]  # 용어 2개뿐이라 K2만 실패
    assert r["core_score"] == 0.8
    assert [r[k] for k in ("E1", "E2", "E3", "E4", "E7", "E8")] == [True, False, False, False, False, True]
    assert r["E5"] == 0 and r["E6"] == pytest.approx(2 / 5)  # 라벨 5개 중 RNN·어텐션
    assert r["sentences"] == 3 and r["avg_sentence_chars"] == 21  # (25+17+21)/3
    assert (r["quiz_para_rate"], r["quiz_section_rate"]) == (0.5, 0.5)
    assert (r["diagram_count"], r["diagram_ok_count"], r["render_method"]) == (2, 2, "heuristic")


def test_mt5_structure_simple():
    r = M.compute_item(load_fixture_item("T01_beginner_simple"))
    assert [r[k] for k in M.K_ITEMS] == [False] * 5
    assert r["core_score"] == 0 and r["diagram_count"] == 0


# T-MT6
def test_mt6_section_lengths():
    secs = [{"id": f"s{i}", "paragraphs": [{"id": f"s{i}p1", "text": "가" * n + " [1]"}]}
            for i, n in enumerate((300, 600, 299, 601), 1)]
    r = M.structure("x", {"sections": secs})
    assert r["section_lengths"] == [300, 600, 299, 601]
    assert r["section_len_in_range_ratio"] == 0.5 and r["E4"] is False
    assert M.structure("x", {"sections": secs[:2]})["E4"] is True


# T-MT7
@pytest.mark.parametrize("code,ok", [
    ("graph TD\nA[토큰] --> B[어텐션]", True),
    ("graph TD\nA[토큰 --> B[어텐션]", False),
    ("graph TD\nA[점수(QK)]", False),
    ("\nmindmap\n  root((주제))\n    가지", True),
    ("```mermaid\ngraph TD\nA[가]\n```", False),
    ("그림 TD\nA[가]", False),
    ("", False),
])
def test_mt7_heuristic(code, ok):
    assert M.mermaid_heuristic(code) is ok


# T-MT8
def _with_diagram(code, text):
    return {"sections": [{"id": "s1", "diagram_mermaid": code, "paragraphs": [{"id": "s1p1", "text": text}]}]}


def test_mt8_diagram_terms():
    assert M.diagram_term_rate(_with_diagram("graph TD\nA[토큰] --> B[감마선]", "토큰을 나눠요.")) == 0.5
    assert M.diagram_term_rate(_with_diagram("graph TD\nA[Q·K·V]", "여기서 QKV를 써요.")) == 1
    assert M.diagram_term_rate({"sections": []}) is None


# T-MT9
def _quiz(answer, text, choices=()):
    return M.quiz_grounding({
        "sections": [{"id": "s1", "paragraphs": [{"id": "s1p1", "text": text},
                                                 {"id": "s1p2", "text": "나머지 설명이에요."}]}],
        "quiz": [{"q": "?", "choices": list(choices), "answer": answer, "source_paragraph": "s1p1"}]})


def test_mt9_quiz_grounding():
    r = _quiz(1, "확률은 소프트맥스로 만들어요.", ["시그모이드", "소프트맥스"])
    assert r["quiz_para_rate"] == 1 and r["quiz_items"][0]["flag"] == "exact"
    r = _quiz("쿼리와 키의 내적", "쿼리와 키를 내적해서 점수를 구해요.")
    assert r["quiz_para_rate"] == 1 and r["quiz_items"][0]["flag"] == "coverage"
    r = _quiz("역전파 알고리즘", "쿼리와 키를 내적해서 점수를 구해요.")
    assert r["quiz_para_rate"] == 0 and r["quiz_items"][0]["flag"] == "low_coverage"
    r = _quiz("①", "쿼리와 키를 내적해요.")
    assert r["quiz_para_rate"] == 0 and r["quiz_items"][0]["flag"] == "no_tokens"
    r = _quiz("나머지 설명", "쿼리와 키를 내적해요.")  # 다른 문단에만 있음
    assert (r["quiz_para_rate"], r["quiz_section_rate"]) == (0, 1)


# T-MT10
def test_mt10_render_results_override():
    res = item("T01_beginner_principled", material=principled_dict())
    assert M.compute_item(res)["K5"] is True
    r = M.compute_item(res, {"T01_beginner_principled": {"mindmap": True, "s1": False}})
    assert r["K5"] is False and r["render_method"] == "browser" and r["diagram_ok_count"] == 1
    assert M.compute_item(res, {"T02_beginner_principled": {"s1": False}})["K5"] is True


def test_mt10_render_results_file_used_by_report(tmp_path):
    store = ResultStore(tmp_path / "r")
    store.write(load_fixture_item("T01_beginner_principled"))
    (store.dir / "render_results.json").write_text(
        '{"T01_beginner_principled": {"mindmap": true, "s1": false}}', encoding="utf-8")
    build_report(store, "t", out=lambda s: None)
    row = read_csv(store.dir / "metrics.csv")[0]
    assert row["K5"] == "0" and row["render_method"] == "browser"
    assert "브라우저" in (store.dir / "summary.md").read_text(encoding="utf-8")


# T-MT11
def test_mt11_long_label_coverage_and_domain_column(tmp_path):
    assert M.diagram_term_rate(_with_diagram("graph TD\nA[보편화 가능성 정식]",
                                             "보편화 가능성을 묻는 정식이에요.")) == 1
    assert M.text_match("보편화 가능성 정식", "보편화 가능성을 묻는 정식이에요.")[1] == "coverage"
    assert "domain" in METRICS_CSV_HEADER
    store = ResultStore(tmp_path / "r")
    store.write(item("T07_beginner_principled"))
    build_report(store, "t", out=lambda s: None)
    assert read_csv(store.dir / "metrics.csv")[0]["domain"] == "liberal"
