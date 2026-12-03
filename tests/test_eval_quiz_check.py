"""T-QE1~T-QE9: run_eval quiz-check (5단계 설계 14.8절). 가짜 gen, 결과는 tmp_path만."""

from __future__ import annotations

import json
import re
from functools import partial

import pytest

from app import config, llm, quiz_check as appqc
from app.config import Settings
from app.schemas import LLMMeta, Material
from eval import quiz_check as evalqc, run_eval
from eval.store import ResultStore, read_csv, write_csv
from tests.conftest import TEST_GEMINI_KEY, TEST_GROQ_KEY, FakeLLMServer, error_resp
from tests.eval_helpers import EvalGen, fill, item, md_table, principled_dict, row_of, run, unavailable

A, B, C = "T01_beginner_simple", "T01_beginner_principled", "T02_beginner_simple"
KNOWN = "T01_advanced_principled"


class CheckGen:
    """검산용 가짜 생성기. plan: 호출마다 None(letters로 답) 또는 예외. letters: 문항 번호 → 글자(기본 정답 C)."""

    def __init__(self, plan=None, **letters):
        self.plan = list(plan or [])
        self.letters = {int(k[1:]): v for k, v in letters.items()}
        self.calls: list[dict] = []

    def __call__(self, prompt, validate=None, **kw):
        self.calls.append({"prompt": prompt, **kw})
        exc = self.plan.pop(0) if self.plan else None
        if exc is not None:
            raise exc
        nos = [int(n) for n in re.findall(r"^문항 (\d+)$", prompt, re.M)]
        raw = json.dumps({"answers": [{"no": n, "choice": self.letters.get(n, "C")} for n in nos]})
        return validate(raw), LLMMeta(provider="groq", model="groq-test-model", elapsed_ms=2000)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "run"


def qrun(out, *argv, **kw):
    return run(out, *argv, cmd="quiz-check", **kw)


def snapshot(out, *, skip="quiz_check") -> dict:
    return {str(p.relative_to(out)): p.read_bytes() for p in sorted(out.rglob("*"))
            if p.is_file() and p.relative_to(out).parts[0] != skip}


def review(out) -> list[dict]:
    return read_csv(out / "quiz_check" / "review.csv")


def set_verdicts(out, verdicts: list[str]):
    rows = review(out)
    for r, v in zip(rows, verdicts):
        r["verdict"] = v
    write_csv(out / "quiz_check" / "review.csv", evalqc.REVIEW_HEADER,
              [[r[h] for h in evalqc.REVIEW_HEADER] for r in rows])


def mc_quiz(n: int) -> list[dict]:
    """정답이 모두 C인 객관식 n개(2번은 부정형)."""
    return [{"q": "알맞지 않은 것은?" if i == 2 else f"질문{i}?", "choices": [f"보기{i}{x}" for x in "abcd"],
             "answer": 2, "explanation": f"해설{i}", "source_paragraph": "s2p1"} for i in range(1, n + 1)]


def with_quiz(item_id, quiz):
    return item(item_id, material={**item(item_id).material, "quiz": quiz})


def summary_rows(out) -> list[dict]:
    return md_table((out / "quiz_check" / "summary.md").read_text(encoding="utf-8"), "항목")


# T-QE1
def test_qe1_writes_only_quiz_check_folder(out, settings):
    run(out, "--only", "T01", gen=EvalGen(), settings=settings)
    ResultStore(out).write(item(C, status="failed"))
    run(out, cmd="report")
    before = snapshot(out)
    assert {"manifest.json", "run_log.jsonl", "metrics.csv", "summary.md", "summary.json"} <= set(before)
    gen = CheckGen()
    assert qrun(out, gen=gen, settings=settings) == 0
    assert len(gen.calls) == 4  # ok 4개만, failed 제외
    assert snapshot(out) == before
    qdir = out / "quiz_check"
    assert {p.name for p in qdir.iterdir()} == {"items", "review.csv", "summary.md"}
    assert {p.stem for p in (qdir / "items").iterdir()} == {
        f"T01_{lv}_{v}" for lv in ("beginner", "advanced") for v in ("simple", "principled")}


def test_qe1_filters(out, settings):
    fill(out, [A, B, C])
    gen = CheckGen()
    assert qrun(out, "--only", "T01", "--variant", "principled", gen=gen, settings=settings) == 0
    assert [p.stem for p in (out / "quiz_check" / "items").iterdir()] == [B]
    assert qrun(out, "--limit", "1", gen=gen, settings=settings) == 0 and len(gen.calls) == 2
    assert qrun(out, "--only", "T99", gen=gen, settings=settings) == 1 and len(gen.calls) == 2


def test_qe1_no_ok_items(out, settings):
    gen = CheckGen()
    assert qrun(out, gen=gen, settings=settings) == 1
    assert gen.calls == [] and not (out / "quiz_check").exists()


# T-QE2
def test_qe2_resume_and_sleep(out, settings, fake_sleep):
    fill(out, [A, B, C])
    gen = CheckGen([None, unavailable("groq_timeout"), None])
    assert qrun(out, gen=gen, sleep=fake_sleep, settings=settings) == 2
    assert len(gen.calls) == 3 and fake_sleep.calls == [15, 15]
    qdir = out / "quiz_check" / "items"
    assert json.loads((qdir / f"{B}.json").read_text(encoding="utf-8"))["reason"] == "groq_timeout"
    (qdir / f"{C}.json").write_text('{"item_id": "T0', encoding="utf-8")
    kept = (qdir / f"{A}.json").read_bytes()
    gen, fake_sleep.calls = CheckGen(), []
    assert qrun(out, gen=gen, sleep=fake_sleep, settings=settings) == 0
    assert len(gen.calls) == 2 and fake_sleep.calls == [15]
    assert (qdir / f"{A}.json").read_bytes() == kept
    gen, fake_sleep.calls = CheckGen(), []
    assert qrun(out, gen=gen, sleep=fake_sleep, settings=settings) == 0
    assert gen.calls == [] and fake_sleep.calls == []


# T-QE3
def test_qe3_review_csv_and_human_verdict_kept(out, settings):
    store = ResultStore(out)
    store.write(with_quiz(A, mc_quiz(5)))
    store.write(with_quiz(B, mc_quiz(5)))
    gen = CheckGen(n1="B", n2="?")
    assert qrun(out, "--limit", "1", gen=gen, settings=settings) == 0
    p = out / "quiz_check" / "review.csv"
    assert p.read_bytes().startswith(b"\xef\xbb\xbf")
    rows = review(out)
    assert list(rows[0]) == ["item_id", "variant", "quiz_no", "outcome", "negative", "question", "choices",
                             "marked_answer", "checker_answer", "explanation", "source_text", "verdict", "note"]
    assert [(r["item_id"], r["quiz_no"], r["outcome"], r["negative"], r["checker_answer"]) for r in rows] == [
        (A, "1", "불일치", "아니오", "B. 보기1b"), (A, "2", "판단못함", "예", "?")]
    assert rows[0]["marked_answer"] == "C. 보기1c" and rows[0]["explanation"] == "해설1"
    assert rows[0]["choices"] == "A. 보기1a / B. 보기1b / C. 보기1c / D. 보기1d"
    assert rows[0]["source_text"] == "Query와 Key의 내적으로 점수를 구해요."
    assert {r["verdict"] + r["note"] for r in rows} == {""}  # 판정은 사람이 채움
    set_verdicts(out, ["오류맞음", "애매함"])
    graded = p.read_bytes()
    assert qrun(out, gen=gen, settings=settings) == 0
    assert p.read_bytes().startswith(graded)  # 있던 행은 그대로, 새 행만 뒤에
    rows = review(out)
    assert [(r["item_id"], r["verdict"]) for r in rows] == [(A, "오류맞음"), (A, "애매함"), (B, ""), (B, "")]
    final = p.read_bytes()
    assert qrun(out, gen=gen, settings=settings) == 0 and p.read_bytes() == final
    # 표 편집기가 끝 줄바꿈을 뺀 파일이어도 행이 붙어 버리지 않음
    p.write_bytes(graded.rstrip(b"\r\n"))
    qrun(out, "--summary-only", settings=Settings())
    assert qrun(out, gen=CheckGen(), settings=settings) == 0
    assert [(r["item_id"], r["verdict"]) for r in review(out)] == [(A, "오류맞음"), (A, "애매함"), (B, ""), (B, "")]


def test_qe3_force_backs_up_and_keeps_other_verdicts(out, settings):
    fill(out, [A, C])
    gen = CheckGen(n1="B")
    assert qrun(out, gen=gen, settings=settings) == 0
    set_verdicts(out, ["오류맞음", "잘못의심"])
    graded = (out / "quiz_check" / "review.csv").read_bytes()
    assert qrun(out, "--only", "T01", "--force", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 3
    assert (out / "quiz_check" / "review.csv.bak").read_bytes() == graded
    assert (out / "quiz_check" / "items" / f"{A}.json.bak").is_file()
    assert {r["item_id"]: r["verdict"] for r in review(out)} == {A: "", C: "잘못의심"}


# T-QE4
def test_qe4_summary_counts(out, settings, capsys):
    store = ResultStore(out)
    store.write(with_quiz(A, mc_quiz(5)))
    store.write(with_quiz(B, mc_quiz(5)))
    assert qrun(out, gen=CheckGen(n1="B", n2="?"), settings=settings) == 0
    rows = summary_rows(out)
    cell = lambda label: tuple(row_of(rows, label)[k] for k in ("단순", "원칙", "합계"))  # noqa: E731
    assert cell("검산한 객관식 문항") == ("5", "5", "10")
    assert cell("일치") == ("3", "3", "6") and cell("불일치") == ("1", "1", "2")
    assert cell("판단못함(?)") == ("1", "1", "2") and cell("사람 판정: (미판정)") == ("2", "2", "4")
    assert cell("불일치·판단못함 중 부정형(근사값)") == ("1", "1", "2")
    text = (out / "quiz_check" / "summary.md").read_text(encoding="utf-8")
    assert evalqc.MISSED_NOTE in text and "검산 안 함" in text
    set_verdicts(out, ["오류맞음", "애매함", "잘못의심", "O"])
    capsys.readouterr()
    assert qrun(out, "--summary-only", gen=CheckGen(), settings=Settings()) == 0
    warn = [x for x in capsys.readouterr().out.splitlines() if x.startswith("경고:")]
    assert len(warn) == 1 and "'O'" in warn[0]
    rows = summary_rows(out)
    assert cell("사람 판정: 오류맞음") == ("1", "0", "1") and cell("사람 판정: 잘못의심") == ("0", "1", "1")
    assert cell("사람 판정: 애매함") == ("1", "0", "1") and cell("사람 판정: (미판정)") == ("0", "1", "1")


@pytest.mark.parametrize("on", [True, False])
def test_qe4_would_drop_independent_of_app_constant(out, settings, monkeypatch, on):
    monkeypatch.setattr(config, "QUIZ_CHECK_DROP", on)
    ResultStore(out).write(with_quiz(A, mc_quiz(5)))
    ResultStore(out).write(with_quiz(B, mc_quiz(3)))
    assert qrun(out, gen=CheckGen(n1="B", n2="?"), settings=settings) == 0
    load = lambda i: json.loads((out / "quiz_check" / "items" / f"{i}.json").read_text(encoding="utf-8"))  # noqa: E731
    assert (load(A)["would_drop"], load(A)["would_flag"]) == ([0], [1])
    assert (load(B)["would_drop"], load(B)["would_flag"]) == ([], [0, 1])  # 3문항이라 빼지 않고 표시


# T-QE5
def test_qe5_groq_only(out, settings):
    fill(out, [A])
    gen = CheckGen()
    qrun(out, gen=gen, settings=settings)
    [c] = gen.calls
    assert c["prefer"] == "groq" and c["allow_fallback"] is False
    assert (c["settings"].groq_timeout_sec, c["settings"].temperature) == (15, 0)


def test_qe5_no_groq_key(out, capsys):
    fill(out, [A])
    gen = CheckGen()
    assert qrun(out, gen=gen, settings=Settings(gemini_api_key=TEST_GEMINI_KEY)) == 1
    assert gen.calls == [] and run_eval.MSG_NEED_GROQ in capsys.readouterr().out
    assert not (out / "quiz_check").exists()


def test_qe5_rate_limit_two_in_a_row_stops(out, settings, capsys):
    fill(out, [A, B, C, KNOWN])
    rl = "groq_rate_limited"
    gen = CheckGen([None, unavailable(rl), unavailable(rl)])
    assert qrun(out, gen=gen, settings=settings) == 3
    assert len(gen.calls) == 3 and run_eval.MSG_GROQ_LIMIT in capsys.readouterr().out
    gen = CheckGen()
    assert qrun(out, gen=gen, settings=settings) == 0 and len(gen.calls) == 3  # 이어하기


def test_qe5_rate_limit_not_consecutive_continues(out, settings):
    fill(out, [A, B, C, KNOWN])
    rl = "groq_rate_limited"
    gen = CheckGen([unavailable(rl), None, unavailable(rl), unavailable("groq_timeout")])
    assert qrun(out, gen=gen, settings=settings) == 2 and len(gen.calls) == 4


def test_qe5_real_generate_json_429(out, settings, capsys):
    fill(out, [A, B, C])
    server = FakeLLMServer(groq=[error_resp(429, message=TEST_GROQ_KEY)])
    assert qrun(out, gen=partial(llm.generate_json, http=server.client()), settings=settings) == 3
    assert (server.count("groq"), server.count("gemini")) == (2, 0)
    text = "\n".join(p.read_text(encoding="utf-8-sig") for p in (out / "quiz_check").rglob("*") if p.is_file())
    assert TEST_GROQ_KEY not in text + capsys.readouterr().out


# T-QE6
def test_qe6_summary_only(out, settings):
    fill(out, [A])
    qrun(out, gen=CheckGen(n1="B"), settings=settings)
    qdir = out / "quiz_check"
    (qdir / "summary.md").unlink()
    before = {p: p.read_bytes() for p in qdir.rglob("*") if p.is_file()}
    gen = CheckGen()
    assert qrun(out, "--summary-only", gen=gen, settings=Settings()) == 0
    assert gen.calls == [] and (qdir / "summary.md").is_file()
    assert {p: p.read_bytes() for p in before} == before
    with pytest.raises(SystemExit):
        qrun(out, "--summary-only", "--force", gen=gen, settings=Settings())


# T-QE7
def test_qe7_same_prompt_as_app(out, settings):
    fill(out, [B])
    gen = CheckGen()
    qrun(out, gen=gen, settings=settings)
    m = Material.model_validate(principled_dict())
    paras = {p.id: p.text for s in m.sections for p in s.paragraphs}
    want = appqc.build_quiz_check_prompt(m.quiz, paras).full_text
    app_gen = CheckGen()
    appqc.check_quiz(m, LLMMeta(provider="gemini", model="g"), gen=app_gen, settings=settings)
    assert gen.calls[0]["prompt"] == want == app_gen.calls[0]["prompt"]
    assert m.quiz[0].explanation not in want


# T-QE8
def test_qe8_report_ignores_quiz_check(out, settings):
    fill(out, [A, B])
    names = ("metrics.csv", "summary.json", "summary.md")
    run(out, cmd="report")
    before = {n: (out / n).read_bytes() for n in names}
    assert qrun(out, gen=CheckGen(n1="B"), settings=settings) == 0
    run(out, cmd="report")
    assert {n: (out / n).read_bytes() for n in names} == before


# T-QE9 (실제 Groq가 잡는지는 M5-8에서 사람이 확인)
def test_qe9_known_error(out, settings):
    d = principled_dict()
    d["quiz"][0].update(q="어텐션은 어떻게 비교할까요?", choices=["차례로 비교", "한 번에 비교", "안 함", "무작위"],
                        answer=0, explanation="한 번에 비교해요.", source_paragraph="s1p2")
    ResultStore(out).write(item(KNOWN, material=d))
    assert qrun(out, gen=CheckGen(n1="B"), settings=settings) == 0
    [r] = review(out)
    assert (r["item_id"], r["quiz_no"], r["marked_answer"], r["checker_answer"], r["verdict"]) == (
        KNOWN, "1", "A. 차례로 비교", "B. 한 번에 비교", "")
    text = (out / "quiz_check" / "summary.md").read_text(encoding="utf-8")
    assert f"알려진 오류({KNOWN} 1번): 불일치로 나왔어요(잡음)" in text
