"""퀴즈 정답 검산의 효과 측정: run_eval quiz-check (5단계 설계 14.8절).

이미 만든 평가 자료(items/*.json, 읽기만)의 객관식을 앱과 같은 함수(app.quiz_check.solve_items)로 풀고,
불일치·판단못함 문항을 사람이 판정할 review.csv로 모은다.

- 쓰는 곳은 eval/results/{run_id}/quiz_check/ 뿐이다(items/{id}.json, review.csv, summary.md).
- verdict·note는 사람이 채운다. 프로그램은 빈칸으로 만들고, 다시 실행해도 없는 행만 뒤에 붙인다.
- would_drop·would_flag는 config.QUIZ_CHECK_DROP과 무관하게 항상 drop=True로 계산한다(빼기를 켤지 정하는 근거).
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

from pydantic import ValidationError

from app import quiz_check as qc
from app.config import Settings, settings_for
from app.schemas import QuizItem
from eval.models import EvalItemResult, QuizCheckEvalResult, QuizCheckEvalRow
from eval.store import ResultStore, append_csv_rows, atomic_write_text, backup, read_csv, write_csv
from eval.topics import build_plan

DEFAULT_SLEEP_SEC = 15
RATE_LIMIT_REASON = "groq_rate_limited"
RATE_LIMIT_STOP = 2

REVIEW_HEADER = ("item_id", "variant", "quiz_no", "outcome", "negative", "question", "choices",
                 "marked_answer", "checker_answer", "explanation", "source_text", "verdict", "note")
OUTCOME_KO = {"mismatch": "불일치", "unsure": "판단못함"}
VERDICTS = ("오류맞음", "잘못의심", "애매함")
NOT_JUDGED = "(미판정)"
KNOWN_ERROR = ("T01_advanced_principled", 0)  # 14.1절에서 사람이 찾은 정답 번호 오류(1번 문항)
MISSED_NOTE = "검산과 일치한 문항은 사람이 보지 않으므로, 못 잡은 오류의 수는 알 수 없어요."

# 집계용 근사값: 부정형 질문("알맞지 않은 것은?" 등). 판정에는 쓰지 않는다.
_NEGATIVE_RE = re.compile(r"(?:않은|아닌|틀린|잘못된|거리가\s*먼)\s*(?:것|설명|내용|보기|진술)")


def check_dir(store: ResultStore) -> Path:
    return store.dir / "quiz_check"


def result_path(store: ResultStore, item_id: str) -> Path:
    return check_dir(store) / "items" / f"{item_id}.json"


def review_path(store: ResultStore) -> Path:
    return check_dir(store) / "review.csv"


def load_result(store: ResultStore, item_id: str) -> QuizCheckEvalResult | None:
    """없거나 깨진 파일이면 None(다시 검산)."""
    try:
        return QuizCheckEvalResult.model_validate_json(result_path(store, item_id).read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError):
        return None


def quiz_of(item: EvalItemResult) -> tuple[list[QuizItem], dict[str, str]]:
    """(문항 목록, 문단 id → 글). 단순·원칙 자료 공통."""
    m = item.material or {}
    quiz = [QuizItem.model_validate(q) for q in m.get("quiz") or []]
    return quiz, {p["id"]: p["text"] for s in m.get("sections") or [] for p in s["paragraphs"]}


def check_item(item: EvalItemResult, *, gen: Callable, settings: Settings) -> QuizCheckEvalResult:
    """자료 하나 검산(Groq 1회). 예외를 내지 않는다(KeyboardInterrupt 제외)."""
    base = dict(item_id=item.item_id, variant=item.variant, reasoning_effort=settings.groq_reasoning_effort)
    sha = ""
    try:
        quiz, paragraphs = quiz_of(item)
        sha = hashlib.sha256(
            qc.build_quiz_check_prompt(quiz, paragraphs).full_text.encode("utf-8")).hexdigest()
        res = qc.solve_items(quiz, paragraphs, gen=gen, settings=settings)
        would_drop, would_flag = qc.plan_policy(len(quiz), res.outcomes, drop=True)
        rows = [QuizCheckEvalRow(**r._asdict(), negative=bool(_NEGATIVE_RE.search(quiz[r.quiz_index].q)))
                for r in res.outcomes]
        return QuizCheckEvalResult(**base, status="ok", model=res.model, prompt_sha256=sha, rows=rows,
                                   would_drop=[r.quiz_index for r in would_drop],
                                   would_flag=[r.quiz_index for r in would_flag],
                                   elapsed_ms=res.elapsed_ms, checked_at=_now())
    except Exception as exc:
        meta = getattr(exc, "meta", None)
        return QuizCheckEvalResult(**base, status="failed", reason=qc.failure_reason(exc),
                                   model=settings.groq_model, prompt_sha256=sha,
                                   elapsed_ms=meta.elapsed_ms if meta else 0, checked_at=_now())


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# review.csv
# ---------------------------------------------------------------------------
def _answer_text(q: QuizItem, index: int | None) -> str:
    return "?" if index is None else f"{qc.LETTERS[index]}. {q.choices[index]}"


def _review_rows(item: EvalItemResult, result: QuizCheckEvalResult) -> list[list]:
    quiz, paragraphs = quiz_of(item)
    out = []
    for r in result.rows:
        if r.outcome == "match":
            continue
        q = quiz[r.quiz_index]
        out.append([item.item_id, item.variant, r.quiz_index + 1, OUTCOME_KO[r.outcome],
                    "예" if r.negative else "아니오", q.q,
                    " / ".join(_answer_text(q, i) for i in range(len(q.choices))),
                    _answer_text(q, r.marked), _answer_text(q, r.solved), q.explanation,
                    paragraphs.get(q.source_paragraph, ""), "", ""])
    return out


def _row_key(row: dict) -> tuple[str, str]:
    return (row.get("item_id") or "").strip(), (row.get("quiz_no") or "").strip()


def sync_review(store: ResultStore, items: Sequence[EvalItemResult]) -> int:
    """ok 검산 결과 중 review.csv에 없는 (item_id, quiz_no)만 뒤에 붙인다. 있는 행은 건드리지 않는다."""
    path = review_path(store)
    seen = {_row_key(r) for r in read_csv(path)}
    new = []
    for item in items:
        result = load_result(store, item.item_id)
        if result is not None and result.status == "ok":
            new += [r for r in _review_rows(item, result) if (r[0], str(r[2])) not in seen]
    if path.is_file():
        if new and not path.read_bytes().endswith(b"\n"):  # 표 편집기가 끝 줄바꿈을 뺀 경우
            with open(path, "a", encoding="utf-8", newline="") as f:
                f.write("\r\n")
        if new:
            append_csv_rows(path, REVIEW_HEADER, new)
    else:
        write_csv(path, REVIEW_HEADER, new)
    return len(new)


def reset_results(store: ResultStore, item_ids: Sequence[str]) -> None:
    """--force: 고른 항목의 옛 결과와 review.csv를 .bak으로. 다른 항목의 판정 행은 새 review.csv에 남긴다."""
    ids = set(item_ids)
    for iid in item_ids:
        backup(result_path(store, iid))
    rows = read_csv(review_path(store))
    if backup(review_path(store)):
        keep = [[r.get(h) or "" for h in REVIEW_HEADER] for r in rows if _row_key(r)[0] not in ids]
        if keep:
            write_csv(review_path(store), REVIEW_HEADER, keep)


# ---------------------------------------------------------------------------
# summary.md
# ---------------------------------------------------------------------------
def write_summary(store: ResultStore, items: Sequence[EvalItemResult], run_id: str) -> list[str]:
    """지금 있는 검산 결과 전부 + review.csv의 사람 판정 → summary.md. 경고 목록을 돌려준다."""
    results = [r for r in (load_result(store, i.item_id) for i in items) if r is not None]
    warnings: list[str] = []
    verdicts: dict[tuple[str, str], str] = {}
    for row in read_csv(review_path(store)):
        v = (row.get("verdict") or "").strip()
        if v in VERDICTS:
            verdicts[_row_key(row)] = v
        elif v:
            warnings.append(f"{row.get('item_id')} {row.get('quiz_no')}번 verdict 값 '{v}'을 무시했어요")

    def column(variant: str | None) -> list[int]:
        ok_items = [i for i in items if variant in (None, i.variant)]
        rs = [r for r in results if variant in (None, r.variant)]
        done = [r for r in rs if r.status == "ok"]
        rows = [(r.item_id, row) for r in done for row in r.rows]
        doubt = [(iid, row) for iid, row in rows if row.outcome != "match"]
        judged = [verdicts.get((iid, str(row.quiz_index + 1)), NOT_JUDGED) for iid, row in doubt]
        return [
            len(ok_items), len(done), len(rs) - len(done), len(ok_items) - len(rs), len(rows),
            sum(1 for _, x in rows if x.outcome == "match"),
            sum(1 for _, x in rows if x.outcome == "mismatch"),
            sum(1 for _, x in rows if x.outcome == "unsure"),
            sum(1 for _, x in rows if x.negative), sum(1 for _, x in doubt if x.negative),
            sum(len(r.would_drop) for r in done),
            sum(1 for r in done if r.would_flag and not r.would_drop),
            *[judged.count(v) for v in (*VERDICTS, NOT_JUDGED)],
        ]

    labels = ["평가 자료(생성 ok)", "검산한 자료", "검산 실패한 자료", "아직 검산 안 한 자료", "검산한 객관식 문항",
              "일치", "불일치", "판단못함(?)", "부정형 문항(근사값)", "불일치·판단못함 중 부정형(근사값)",
              "빼기를 켰다면 빠질 문항", "빼기를 켰어도 표시만 할 자료",
              *[f"사람 판정: {v}" for v in (*VERDICTS, NOT_JUDGED)]]
    cols = [column("simple"), column("principled"), column(None)]
    models = sorted({f"{r.model} (reasoning_effort={r.reasoning_effort})"
                     for r in results if r.status == "ok" and r.model})
    lines = [f"# 퀴즈 정답 검산 결과 (run: {run_id})", "",
             f"- 검산 모델: {', '.join(models) or '-'}",
             "- '빼기를 켰다면'은 앱 설정(QUIZ_CHECK_DROP)과 상관없이 빼기를 켠 규칙으로 계산한 값이에요.", "",
             "| 항목 | 단순 | 원칙 | 합계 |", "| --- | --- | --- | --- |"]
    lines += [f"| {label} | {c[0]} | {c[1]} | {c[2]} |" for label, c in zip(labels, zip(*cols))]
    lines += ["", f"- 알려진 오류({KNOWN_ERROR[0]} {KNOWN_ERROR[1] + 1}번): {_known_error(results)}",
              f"- {MISSED_NOTE}"]
    failed = [r for r in results if r.status == "failed"]
    if failed:
        lines += ["", "## 검산 실패", ""] + [f"- {r.item_id}: {r.reason}" for r in failed]
    if warnings:
        lines += ["", "## 판정 경고", ""] + [f"- {w}" for w in warnings]
    atomic_write_text(check_dir(store) / "summary.md", "\n".join(lines) + "\n")
    return warnings


def _known_error(results: Sequence[QuizCheckEvalResult]) -> str:
    for r in results:
        if r.item_id == KNOWN_ERROR[0] and r.status == "ok":
            for row in r.rows:
                if row.quiz_index == KNOWN_ERROR[1]:
                    return {"mismatch": "불일치로 나왔어요(잡음)", "unsure": "판단못함으로 나왔어요",
                            "match": "일치로 나왔어요(못 잡음)"}[row.outcome]
    return "검산 안 함"


# ---------------------------------------------------------------------------
# 명령 본체
# ---------------------------------------------------------------------------
def ok_items(store: ResultStore) -> list[EvalItemResult]:
    """생성 ok 항목(계획 순서)."""
    found = {r.item_id: r for r in store.load_all() if r.status == "ok"}
    return [found[s.item_id] for s in build_plan() if s.item_id in found]


def run_quiz_check(store: ResultStore, items: Sequence[EvalItemResult], *, gen: Callable, settings: Settings,
                   sleep: Callable[[float], None], sleep_sec: float, limit: int | None,
                   force: bool, out: Callable[[str], None]) -> dict:
    """items를 차례로 검산. ok 결과가 있으면 건너뛰고(이어하기), 실패·깨진 결과는 다시 한다."""
    st = settings_for("quiz_check", settings)
    if force:
        todo = list(items)[:limit]
        reset_results(store, [i.item_id for i in todo])
    else:
        todo = []
        for item in items:
            prev = load_result(store, item.item_id)
            if prev is None or prev.status != "ok":
                todo.append(item)
        todo = todo[:limit]
    streak = called = 0
    stopped = False
    for n, item in enumerate(todo, start=1):
        if called:
            sleep(sleep_sec)
        called += 1
        result = check_item(item, gen=gen, settings=st)
        atomic_write_text(result_path(store, item.item_id), result.model_dump_json(indent=2))
        sync_review(store, [item])
        if result.status == "ok":
            doubt = sum(1 for r in result.rows if r.outcome != "match")
            tail = f"객관식 {len(result.rows)}개 중 의심 {doubt}개"
        else:
            tail = f"failed ({result.reason})"
        out(f"[{n}/{len(todo)}] {item.item_id}  {result.model or '-'}  {result.elapsed_ms / 1000:.1f}초  {tail}")
        streak = streak + 1 if result.reason == RATE_LIMIT_REASON else 0
        if streak >= RATE_LIMIT_STOP:
            stopped = True
            break
    sync_review(store, items)  # 지난 실행이 결과 저장 직후 멈췄으면 빠진 행을 채운다
    final = [load_result(store, i.item_id) for i in items]
    return {"called": called, "stopped": stopped,
            "ok": sum(1 for r in final if r is not None and r.status == "ok"),
            "failed": sum(1 for r in final if r is not None and r.status == "failed")}
