"""T-HU1~T-HU3, T-RP1~T-RP7: 블라인드·채점표·주장 추출·결과 표·그래프."""

from __future__ import annotations

import json
import re

import pytest

from eval import human, report
from eval.store import ResultStore, read_csv
from tests.conftest import TEST_GEMINI_MODEL
from tests.eval_helpers import (
    PLAN, EvalGen, fill, item, md_table, principled_dict, row_of, run, simple_dict, write_scores, write_verdicts,
)

quiet = {"out": lambda s: None}
MAIN = "지표"


@pytest.fixture
def out(tmp_path):
    return tmp_path / "run"


def summary(store) -> str:
    return (store.dir / "summary.md").read_text(encoding="utf-8")


def build(store) -> dict:
    return report.build_report(store, "t", **quiet)


# T-HU1
def test_hu1_blind_files(out, tmp_path):
    d = principled_dict()
    d["sections"][0]["paragraphs"][0]["text"] += " 근거 [1]."
    d["references"] = [{"n": 1, "title": "Secret Paper", "url": "https://example.org/1"}]
    store = fill(out)
    for s in PLAN:
        if s.variant == "principled":
            store.write(item(s.item_id, material=d))
    assert run(out, cmd="blind") == 0
    files = sorted((out / "blind").iterdir())
    assert [p.name for p in files] == [f"B{i:02d}.md" for i in range(1, 41)]
    bad = re.compile(r"gemini|groq|입문|심화|beginner|advanced|원칙|단순|simple|principled|\[\d+\]|참고문헌"
                     r"|Secret Paper|프롬프트|블록|컴퓨터공학과|기획자|mindmap|flowchart|12000|T\d\d_")
    for p in files:
        text = p.read_text(encoding="utf-8")
        assert not bad.search(text), (p.name, bad.search(text))
        assert "정답:" in text and "해설:" in text
    key = human.read_key(out)
    assert sorted(key.values()) == sorted(s.item_id for s in PLAN)
    other = fill(tmp_path / "again")
    human.write_blind(other)
    assert human.read_key(other.dir) == key
    ids = [s.item_id for s in PLAN]
    assert human.assign_blind_ids(ids, seed=1) != human.assign_blind_ids(ids)


# T-HU2
def test_hu2_scoring_csv_protected(out):
    fill(out)
    run(out, cmd="blind")
    p = out / "human_scoring.csv"
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    lines = raw.decode("utf-8-sig").splitlines()
    assert lines[0] == ("blind_id,level_guess,level_fit,naturalness,translationese_count,"
                        "p1_background_link,p8_misconception,notes")
    assert len(lines) == 41 and lines[1].startswith("B01,")
    p.write_text(raw.decode("utf-8-sig").replace("B01,", "B01,입문"), encoding="utf-8-sig")
    graded = p.read_bytes()
    run(out, cmd="blind")
    assert p.read_bytes() == graded
    run(out, "--force", cmd="blind")
    assert (out / "human_scoring.csv.bak").read_bytes() == graded and p.read_bytes() == raw


# T-HU3
def test_hu3_claims(out, settings, fake_sleep):
    fill(out)
    human.write_blind(ResultStore(out))
    gen = EvalGen()
    assert run(out, cmd="claims", gen=gen, sleep=fake_sleep, settings=settings) == 0
    assert len(gen.calls) == 20 and fake_sleep.calls == [3] * 19
    for c in gen.calls:
        assert c["prefer"] == "groq" and c["allow_fallback"] is True
        assert (c["settings"].groq_timeout_sec, c["settings"].temperature) == (30, 0)
        p = c["prompt"]
        assert re.findall(r"^## \[(\d)\.", p, re.M) == ["1", "2", "3", "4"]
        assert "누가 무엇을 주장했다" in p.split("## [2.")[0]
        assert "어텐션은 모든 단어를 한 번에 비교해요." in p
        assert not re.search(rf"{TEST_GEMINI_MODEL}|입문|심화|beginner|advanced", p)
    rows = read_csv(out / "fact_claims.csv")
    assert len(rows) == 200
    assert list(rows[0]) == ["blind_id", "claim_no", "claim", "verdict", "note"]
    key = human.read_key(out)
    assert {key[r["blind_id"]][:3] for r in rows} == {"T01", "T02", "T03", "T07", "T09"}
    assert len({r["blind_id"] for r in rows}) == 20 and {r["verdict"] for r in rows} == {""}
    before = (out / "fact_claims.csv").read_bytes()
    gen2 = EvalGen()
    assert run(out, cmd="claims", gen=gen2, settings=settings) == 0
    assert gen2.calls == [] and (out / "fact_claims.csv").read_bytes() == before


@pytest.mark.parametrize("n,rows,code", [(9, 9, 0), (11, 10, 0), (7, 0, 2)])
def test_hu3_claim_counts(out, settings, n, rows, code):
    store = fill(out, ["T01_beginner_simple"])
    human.write_blind(store)
    assert run(out, cmd="claims", gen=EvalGen(claims_n=n), settings=settings) == code
    assert len(read_csv(out / "fact_claims.csv")) == rows


def test_hu3_failure_then_resume(out, settings):
    from tests.eval_helpers import unavailable
    store = fill(out, ["T01_beginner_simple", "T01_beginner_principled"])
    human.write_blind(store)
    assert run(out, cmd="claims", gen=EvalGen([unavailable("groq_timeout")]), settings=settings) == 2
    assert len(read_csv(out / "fact_claims.csv")) == 10
    gen = EvalGen()
    assert run(out, cmd="claims", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 1 and len(read_csv(out / "fact_claims.csv")) == 20


def test_claims_without_blind_key(out, settings):
    fill(out, ["T01_beginner_simple"])
    assert run(out, cmd="claims", gen=EvalGen(), settings=settings) == 1


# T-RP1
T12 = [s.item_id for s in PLAN if s.topic_id in ("T01", "T02")]
T12_P = [i for i in T12 if i.endswith("principled")]


def test_rp1_table_values(out):
    store = fill(out, T12)
    human.write_blind(store)
    # 실제 수준: 입문·심화·입문·심화 → 4번째만 틀리게
    scores = {i: {"level_guess": g, "level_fit": f, "naturalness": n}
              for i, g, f, n in zip(T12_P, ("입문", "심화", "입문", "입문"), (5, 4, 4, 2), (5, 5, 4, 4))}
    write_scores(store, scores)
    write_verdicts(store, {T12_P[0]: ["맞음"] * 8 + ["틀림", "확인불가"], T12_P[1]: ["맞음"] * 6 + ["틀림"] * 4})
    build(store)
    text = summary(store)
    assert "| 지표 |" in text
    rows = md_table(text, MAIN)
    assert list(rows[0]) == ["지표", "원칙", "단순·입문", "단순·심화", "원칙·입문", "원칙·심화", "단순 전체",
                             "원칙 전체", "차이", "원칙 우세 쌍"]
    r = row_of(rows, "구조 체크리스트(핵심 5)")
    assert (r["단순 전체"], r["원칙 전체"], r["차이"], r["원칙 우세 쌍"]) == ("0.0%", "80.0%", "+80.0%p", "4/4")
    r = row_of(rows, "퀴즈 근거 일치율(문단)")
    assert (r["단순 전체"], r["원칙 전체"], r["원칙 우세 쌍"]) == ("50.0%", "50.0%", "0/4")
    assert row_of(rows, "문장 평균 글자 수 ↓")["원칙 전체"] == "21.0"
    r = row_of(rows, "수준 맞히기 정답률")
    assert (r["원칙 전체"], r["원칙·입문"], r["원칙·심화"], r["단순 전체"]) == ("75.0%", "100.0%", "50.0%", "(미채점)")
    assert row_of(rows, "수준 적합성(1~5)")["원칙 전체"] == "3.75"
    assert row_of(rows, "자연스러움(1~5)")["원칙 전체"] == "4.50"
    assert row_of(rows, "사실 정확도")["원칙 전체"] == "70.0%"  # (0.8 + 0.6) / 2
    assert row_of(rows, "사실 틀림 비율 ↓")["원칙 전체"] == "25.0%"
    data = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert data["metrics"]["level_guess_acc"]["principled"] == 0.75
    assert (out / "metrics.csv").read_bytes().startswith(b"\xef\xbb\xbf")
    assert len(read_csv(out / "metrics.csv")) == 8


# T-RP2
def test_rp2_not_scored(out):
    store = fill(out, T12)
    human.write_blind(store)
    assert run(out, cmd="report") == 0
    rows = md_table(summary(store), MAIN)
    for label in ("수준 맞히기 정답률", "자연스러움(1~5)", "사실 정확도"):
        r = row_of(rows, label)
        assert {r["단순 전체"], r["원칙 전체"], r["차이"], r["원칙 우세 쌍"]} == {"(미채점)"}


def test_rp2_empty_results(out):
    assert run(out, cmd="report") == 0
    assert (out / "summary.md").is_file() and (out / "chart_main.svg").is_file()


# T-RP3
def test_rp3_bad_values_warn_only(out, capsys):
    store = fill(out, T12)
    human.write_blind(store)
    write_scores(store, {T12_P[0]: {"level_fit": "6", "naturalness": "4"}, T12_P[1]: {"level_fit": "3"}})
    write_verdicts(store, {T12_P[0]: ["맞음", "O", "틀림"]})
    assert run(out, cmd="report") == 0
    printed = [x for x in capsys.readouterr().out.splitlines() if x.startswith("경고:")]
    bid = next(b for b, i in human.read_key(out).items() if i == T12_P[0])
    assert len(printed) == 2
    assert printed[0] == f"경고: {bid} level_fit 값 '6'을 무시했어요" and "verdict 값 'O'" in printed[1]
    rows = md_table(summary(store), MAIN)
    assert row_of(rows, "수준 적합성(1~5)")["원칙 전체"] == "3.00"
    assert row_of(rows, "자연스러움(1~5)")["원칙 전체"] == "4.00"
    assert row_of(rows, "사실 정확도")["원칙 전체"] == "50.0%"


# T-RP4
def test_rp4_pairs_and_direction(out):
    store = ResultStore(out)
    long_simple = simple_dict()
    for s in long_simple["sections"]:
        for p in s["paragraphs"]:
            p["text"] = p["text"].rstrip(".") + " 그리고 아주 길게 덧붙인 설명이 계속 이어져요."
    for i in T12:
        store.write(item(i, material=long_simple if i.endswith("simple") else None))
    store.write(item("T02_advanced_principled", status="failed"))
    build(store)
    text = summary(store)
    rows = md_table(text, MAIN)
    assert row_of(rows, "문장 평균 글자 수 ↓")["원칙 우세 쌍"] == "3/3"  # 원칙이 짧음 = 우세, 실패 쌍 제외
    assert row_of(rows, "문장 평균 글자 수 ↓")["차이"].startswith("-")
    line = next(x for x in text.splitlines() if x.startswith("- 제외된 쌍:"))
    assert "T02 심화(원칙 생성 실패)" in line and "T01" not in line


# ---- 전부 채점된 견본 ----
CLAIM_TOPICS = ("T01", "T02", "T03", "T07", "T09")


def scored(out, *, cs_simple_nat=3) -> ResultStore:
    store = fill(out)
    human.write_blind(store)
    scores, verdicts = {}, {}
    for s in PLAN:
        good = s.variant == "principled"
        nat = 5 if good else (cs_simple_nat if s.domain == "cs" else 3)
        scores[s.item_id] = {"level_guess": ("입문" if s.level == "beginner" else "심화") if good else "입문",
                             "level_fit": 4, "naturalness": nat, "translationese_count": 1,
                             "p1_background_link": "예" if good else "해당없음", "p8_misconception": 2}
        if s.topic_id in CLAIM_TOPICS:
            verdicts[s.item_id] = ["맞음"] * (9 if good else 8) + ["틀림"] * (1 if good else 2)
    write_scores(store, scores)
    write_verdicts(store, verdicts)
    build(store)
    return store


# T-RP6
LIB = ("교양 단순", "교양 원칙", "교양 차이", "교양 우세 쌍 k/8")


def test_rp6_domain_table(out):
    text = summary(scored(out))
    assert "분야별 비교" in text and "표본이 작아 경향만 봄" in text
    rows = md_table(text, MAIN, nth=1)
    assert list(rows[0]) == ["지표", "컴퓨터공학 단순", "컴퓨터공학 원칙", "컴퓨터공학 차이", "컴퓨터공학 우세 쌍 k/12",
                             *LIB]
    r = row_of(rows, "구조 체크리스트(핵심 5)")
    assert (r["컴퓨터공학 우세 쌍 k/12"], r["교양 우세 쌍 k/8"]) == ("12/12", "8/8")
    # 사용자 확정(2026-12-02): n은 칸(단순/원칙)마다 따로 센 자료 수
    r = row_of(rows, "사실 정확도")
    assert (r["교양 단순"], r["교양 원칙"]) == ("80.0% (n=4)", "90.0% (n=4)")
    assert (r["컴퓨터공학 단순"], r["컴퓨터공학 원칙"]) == ("80.0% (n=6)", "90.0% (n=6)")
    assert (r["컴퓨터공학 우세 쌍 k/12"], r["교양 우세 쌍 k/8"]) == ("6/6", "4/4")
    assert re.search(r"방향 일치 15/15\b", text)


def test_rp6_domains_not_mixed(tmp_path):
    a = summary(scored(tmp_path / "a"))
    store = scored(tmp_path / "b", cs_simple_nat=1)
    d = principled_dict()
    d["terms"] = d["terms"] * 2
    d["sections"][0]["diagram_mermaid"] = "깨진 도식"
    d["sections"][0]["paragraphs"][0]["text"] = "Transformer uses attention 입니다."
    for s in PLAN:
        if s.domain == "cs" and s.variant == "principled":
            store.write(item(s.item_id, material=d))
    build(store)
    ra, rb = md_table(a, MAIN, nth=1), md_table(summary(store), MAIN, nth=1)
    assert [[r[c] for c in LIB] for r in ra] == [[r[c] for c in LIB] for r in rb]
    assert [r["컴퓨터공학 원칙"] for r in ra] != [r["컴퓨터공학 원칙"] for r in rb]
    assert row_of(rb, "자연스러움(1~5)")["컴퓨터공학 단순"] == "1.00"


# T-RP5
BAR = re.compile(r'<rect class="bar[^>]*>')


def test_rp5_chart_main(out, monkeypatch):
    svg = (scored(out).dir / "chart_main.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")
    assert len(BAR.findall(svg)) == 12 and ">미채점<" not in svg
    assert "#2f5bd3" in svg and "#9aa3b2" in svg
    agg = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(report, "CHART_METRICS", [("core_score", "a<b & c")])
    esc = report.svg_main(agg)
    assert "a&lt;b &amp; c" in esc and "a<b" not in esc


def test_rp5_chart_main_unscored(out):
    store = fill(out)
    build(store)
    svg = (out / "chart_main.svg").read_text(encoding="utf-8")
    assert len(BAR.findall(svg)) == 6 and svg.count(">미채점<") == 6


def test_chart_readability(out):
    svg = (scored(out).dir / "chart_readability.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg") and len(BAR.findall(svg)) == 4 and "낮을수록 쉬움" in svg


# T-RP7
def _attr(tag, name):
    return float(re.search(rf'\b{name}="([-\d.]+)"', tag).group(1))


def test_rp7_chart_domain_negative(out):
    store = scored(out)
    # 교양 원칙만 '~합니다'체로 → '~해요' 비율 차이가 음수
    d = principled_dict()
    for s in d["sections"]:
        for p in s["paragraphs"]:
            p["text"] = "모든 단어를 비교합니다."
    for s in PLAN:
        if s.domain == "liberal" and s.variant == "principled":
            store.write(item(s.item_id, material=d))
    agg = build(store)["agg"]
    svg = (out / "chart_domain.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")
    bars = BAR.findall(svg)
    assert len(bars) == 12
    assert any("#2f5bd3" in b for b in bars) and any("#e08a2e" in b for b in bars)
    base = _attr(re.search(r'<line class="baseline"[^>]*>', svg).group(0), "y1")
    neg = 0
    diffs = [agg["domain"][k][dom]["diff"] for k, _ in report.CHART_METRICS for dom in ("cs", "liberal")]
    for b, diff in zip(bars, diffs):
        if diff < 0:
            neg += 1
            assert _attr(b, "y") >= base and _attr(b, "height") > 0
        else:
            assert _attr(b, "y") + _attr(b, "height") <= base + 0.11
    assert neg >= 1


def test_render_check_html(out):
    fill(out, T12)
    assert run(out, cmd="render-check") == 0
    page = (out / "render_check.html").read_text(encoding="utf-8")
    data = json.loads(re.search(r'id="diagram-data">(.*?)</script>', page, re.S).group(1))
    assert set(data) == set(T12_P) and set(data[T12_P[0]]) == {"mindmap", "s1"}
    assert "mermaid@11.4.1" in page


# ---------------------------------------------------------------------------
# T-HU1 (추가): 블라인드 제목·소제목의 수준 단어 가리기
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("트랜스포머 어텐션 입문", "트랜스포머 어텐션 ○○"),
    ("입문자를 위한 해시 테이블", "○○자를 위한 해시 테이블"),
    ("해시 테이블(심화)", "해시 테이블(○○)"),
    ("기초부터 심화까지", "○○부터 ○○까지"),
    ("기초 개념: 키와 값", "○○ 개념: 키와 값"),
    ("Hash Table for beginner", "Hash Table for ○○"),
    ("Advanced Hash Table", "○○ Hash Table"),
])
def test_hu1_level_words_masked(text, expected):
    assert human.LEVEL_MASK == "○○"
    assert human.mask_level_words(text) == expected


@pytest.mark.parametrize("text", [
    "기초 대사량", "경험에 기초한 판단", "심화되는 갈등", "탈중심화", "출입문 비유", "고급 언어와 기계어", "최고급 예시",
])
def test_hu1_ordinary_words_not_masked(text):
    assert human.mask_level_words(text) == text


def test_hu1_eval_topics_not_masked():
    from eval.topics import TOPICS
    assert len(TOPICS) == 10
    for t in TOPICS:
        for text in (t.name, t.topic, t.scope):
            assert human.mask_level_words(text) == text


def test_hu1_only_headings_masked_and_items_unchanged(out):
    d = principled_dict()
    d["title"] = "트랜스포머 어텐션 입문"
    d["sections"][0]["heading"] = "기초 개념: 키와 값"
    d["sections"][1]["heading"] = "해시 테이블(심화)"
    keep = {
        "analogy": "입문 단계의 비유예요.", "definition": "심화 과정에서 쓰는 단위예요.",
        "text": "이 문단은 입문 설명과 심화 설명을 나눠요.", "summary": "기초 개념을 요약해요.",
        "recall_question": "입문 때 배운 것은 무엇일까요?", "q": "심화 문항의 질문은?",
        "choice": "advanced 보기", "explanation": "초급 해설이에요.", "short": "중급 정답",
    }
    d["intro"]["analogy"] = keep["analogy"]
    d["terms"][0]["definition"] = keep["definition"]
    d["sections"][0]["paragraphs"][0]["text"] = keep["text"]
    d["sections"][0]["summary"] = keep["summary"]
    d["sections"][0]["recall_question"] = keep["recall_question"]
    d["quiz"][0].update(q=keep["q"], explanation=keep["explanation"])
    d["quiz"][0]["choices"][0] = keep["choice"]
    d["quiz"][1]["answer"] = keep["short"]
    store = ResultStore(out)
    iid = "T01_beginner_principled"
    store.write(item(iid, material=d))
    before = {p.name: p.read_bytes() for p in store.items_dir.iterdir()}

    human.write_blind(store)

    assert {p.name: p.read_bytes() for p in store.items_dir.iterdir()} == before
    lines = (out / "blind" / "B01.md").read_text(encoding="utf-8").splitlines()
    assert [ln for ln in lines if "○○" in ln] == [
        "## 트랜스포머 어텐션 ○○", "### 1. ○○ 개념: 키와 값", "### 2. 해시 테이블(○○)"]
    body = "\n".join(lines)
    for name, text in keep.items():
        assert text in body, name
    assert d["title"] == "트랜스포머 어텐션 입문"  # 넘긴 자료도 그대로


# ---------------------------------------------------------------------------
# T-HU8~T-HU12, T-RP8: 선택 채점 (설계 15절). 점수는 이 파일의 임시 폴더에서만 흉내 낸다.
# ---------------------------------------------------------------------------
def tree(out) -> dict:
    return {str(p.relative_to(out)): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}


def topic_ids(*topics) -> list[str]:
    return [s.item_id for s in PLAN if s.topic_id in topics]


# T-HU8
def test_hu8_only_topics(out):
    store = fill(out, topic_ids("T01", "T02", "T07"))
    store.write(item("T07_advanced_simple", status="failed"))
    assert run(out, "--only", "T01,T07", cmd="blind") == 0
    want = set(topic_ids("T01", "T07")) - {"T07_advanced_simple"}
    key = human.read_key(out)
    assert set(key.values()) == want and sorted(key) == [f"B{i:02d}" for i in range(1, 8)]
    assert sorted(p.name for p in (out / "blind").iterdir()) == [f"B{i:02d}.md" for i in range(1, 8)]
    rows = read_csv(out / "human_scoring.csv")
    assert [r["blind_id"] for r in rows] == sorted(key)
    assert all(v == "" for r in rows for k, v in r.items() if k != "blind_id")


# T-HU9
@pytest.mark.parametrize("only", ["T99", "T01,T99", "T05", ","])
@pytest.mark.parametrize("flags", [[], ["--force"]])
def test_hu9_bad_topics_change_nothing(out, only, flags):
    fill(out, topic_ids("T01", "T02"))
    before = tree(out)
    assert run(out, "--only", only, *flags, cmd="blind") == 1
    assert tree(out) == before and not (out / "blind").exists()
    run(out, cmd="blind")
    (out / "fact_claims.csv").write_text("x", encoding="utf-8")
    before = tree(out)
    assert run(out, "--only", only, *flags, cmd="blind") == 1
    assert tree(out) == before


def test_hu9_partly_missing_topic_continues(out, capsys):
    fill(out, topic_ids("T01"))
    assert run(out, "--only", "T01,T05", cmd="blind") == 0
    assert "T05" in capsys.readouterr().out and set(human.read_key(out).values()) == set(topic_ids("T01"))


# T-HU10
def test_hu10_different_set_needs_force(out, capsys):
    fill(out, topic_ids("T01", "T02"))
    assert run(out, "--only", "T01", cmd="blind") == 0
    before = tree(out)
    capsys.readouterr()
    assert run(out, "--only", "T02", cmd="blind") == 1
    assert human.MSG_OTHER_KEY in capsys.readouterr().out and tree(out) == before
    assert run(out, "--only", "T01,T02", cmd="blind") == 1 and tree(out) == before
    assert run(out, "--only", "T01", cmd="blind") == 0 and tree(out) == before


# T-HU11
@pytest.mark.parametrize("only,n", [(["--only", "T02"], 4), ([], 8)])
def test_hu11_force_backs_up_all(out, settings, only, n):
    fill(out, topic_ids("T01", "T02"))
    run(out, cmd="blind")
    run(out, cmd="claims", gen=EvalGen(), settings=settings)
    names = ("blind_key.csv", "human_scoring.csv", "fact_claims.csv")
    old = {name: (out / name).read_bytes() for name in names}
    items = {k: v for k, v in tree(out).items() if k.startswith("items/")}
    assert run(out, *only, "--force", cmd="blind") == 0
    assert {name: (out / f"{name}.bak").read_bytes() for name in names} == old
    assert not (out / "fact_claims.csv").exists()  # 옛 판정이 다른 자료에 붙지 않음
    assert sorted(p.name for p in (out / "blind").iterdir()) == [f"B{i:02d}.md" for i in range(1, n + 1)]
    assert len(human.read_key(out)) == n == len(read_csv(out / "human_scoring.csv"))
    assert {k: v for k, v in tree(out).items() if k.startswith("items/")} == items


# T-HU12
def test_hu12_guide_text(out, capsys):
    fill(out, topic_ids("T01", "T07"))
    assert run(out, "--only", "T01,T07", cmd="blind") == 0
    text = capsys.readouterr().out
    for part in ("[사람 채점은 선택 사항이에요]", "\n1) ", "\n2) ", "\n3) ", "python -m eval.run_eval report",
                 "이번 8개는 약 24~40분", "점수는 사람이 직접 적어요. AI가 점수를 채우지 않아요.", "따로 복사해 두세요"):
        assert part in text, part
    assert all(re.fullmatch(r"B\d\d\.md", p.name) for p in (out / "blind").iterdir())


# T-RP8
def test_rp8_human_line_and_auto_values(out):
    store = fill(out, T12)
    human.write_blind(store)
    build(store)
    text = summary(store)
    assert "- 사람 채점: 하지 않음(선택 사항)" in text and "채점한 자료" not in text
    before = md_table(text, MAIN)
    assert row_of(before, "자연스러움(1~5)")["원칙 전체"] == "(미채점)"
    write_scores(store, {T12_P[0]: {"naturalness": "4"}, T12_P[1]: {"level_fit": "3"}})
    build(store)
    text = summary(store)
    assert "채점한 자료 2/8개" in text and "하지 않음(선택 사항)" not in text
    after = md_table(text, MAIN)
    changed = {next(iter(a.values())) for a, b in zip(before, after) if a != b}
    assert changed == {"자연스러움(1~5)", "수준 적합성(1~5)"}
