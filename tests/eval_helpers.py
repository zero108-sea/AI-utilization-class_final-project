"""5단계 평가 테스트 도우미: 가짜 생성기, 견본 항목 만들기. 출력 폴더는 항상 tmp_path."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from app import llm
from app.schemas import LLMMeta
from eval import human, run_eval
from eval.models import EvalItemResult, parse_claims, parse_simple_material
from eval.store import ResultStore, read_csv, write_csv
from eval.topics import build_plan

FIXTURES = Path(__file__).resolve().parent / "fixtures"
EVAL_ITEMS = FIXTURES / "eval_items"
PLAN = build_plan()
SPEC = {s.item_id: s for s in PLAN}


def load_fixture_item(item_id: str) -> EvalItemResult:
    return EvalItemResult.model_validate_json((EVAL_ITEMS / f"{item_id}.json").read_text(encoding="utf-8"))


def principled_dict() -> dict:
    return json.loads((FIXTURES / "material_ok.json").read_text(encoding="utf-8"))


def simple_dict() -> dict:
    d = principled_dict()
    return {"title": "어텐션 설명",
            "sections": [{"id": s["id"], "heading": s["heading"], "paragraphs": s["paragraphs"]}
                         for s in d["sections"]],
            "quiz": d["quiz"]}


def unavailable(reason: str, model=None) -> llm.LLMUnavailableError:
    return llm.LLMUnavailableError(LLMMeta(fallback_reason=reason, model=model))


class EvalGen:
    """평가용 가짜 생성기.

    plan: 호출 순서대로 쓸 값. None = 성공, 예외 = 던짐. 목록이 끝나면 성공.
    validate 함수를 보고 원칙/단순/주장 견본을 고른다.
    """

    def __init__(self, plan=None, *, claims_n: int = 10, principled=None, simple=None):
        self.plan = list(plan or [])
        self.claims_n = claims_n
        self.principled = principled or principled_dict()
        self.simple = simple or simple_dict()
        self.calls: list[dict] = []

    def __call__(self, prompt, validate=None, **kw):
        self.calls.append({"prompt": prompt, "validate": validate, **kw})
        item = self.plan.pop(0) if self.plan else None
        if item is not None:
            raise item
        if validate is parse_claims:
            raw = {"claims": [f"트랜스포머에 대한 {i}번째 사실 주장이에요." for i in range(1, self.claims_n + 1)]}
            meta = LLMMeta(provider="groq", model="groq-test-model", elapsed_ms=900)
        else:
            raw = self.simple if validate is parse_simple_material else self.principled
            meta = LLMMeta(provider="gemini", model="gemini-test-model", elapsed_ms=12000)
        try:
            return validate(json.dumps(raw, ensure_ascii=False)), meta
        except ValueError as e:  # 실제 generate_json처럼 검증 실패를 LLMInvalidOutputError로
            raise llm.LLMInvalidOutputError(LLMMeta(fallback_reason="groq_invalid_output"), "raw") from e


def run(out_dir, *argv, gen=None, sleep=None, settings=None, cmd="generate") -> int:
    """run_eval.main을 --out 임시 폴더로 부른다."""
    return run_eval.main([cmd, "--out", str(out_dir), *argv], gen=gen,
                         sleep=sleep or (lambda s: None), settings=settings)


def item(item_id: str, *, status: str = "ok", material: dict | None = None, **llm_kw) -> EvalItemResult:
    spec = SPEC[item_id]
    if material is None:
        material = principled_dict() if spec.variant == "principled" else simple_dict()
    kw: dict = dict(spec.model_dump(), status=status, prompt_text="프롬프트", prompt_sha256="0",
                    started_at="2026-12-02T10:00:00", finished_at="2026-12-02T10:00:20", runs=1)
    if status == "ok":
        meta = {"provider": "gemini", "model": "gemini-test-model", "elapsed_ms": 12000, **llm_kw}
        kw.update(material=copy.deepcopy(material), llm=LLMMeta(**meta))
        if spec.variant == "principled":
            kw["citations"] = {"cited": [], "removed": 0}
    return EvalItemResult(**kw)


def fill(out_dir, ids=None) -> ResultStore:
    """ids(기본 40개 전부)를 ok 견본으로 채운 저장소."""
    store = ResultStore(out_dir)
    for iid in (ids if ids is not None else [s.item_id for s in PLAN]):
        store.write(item(iid))
    return store


def write_scores(store: ResultStore, scores: dict[str, dict]) -> None:
    """item_id → {열: 값}. blind_key.csv는 write_blind가 만든 것을 쓴다."""
    by_item = {iid: bid for bid, iid in human.read_key(store.dir).items()}
    rows = []
    for iid, vals in scores.items():
        rows.append([by_item[iid]] + [vals.get(h, "") for h in human.HUMAN_HEADER[1:]])
    write_csv(human.human_path(store.dir), human.HUMAN_HEADER, rows)


def write_verdicts(store: ResultStore, verdicts: dict[str, list[str]]) -> None:
    by_item = {iid: bid for bid, iid in human.read_key(store.dir).items()}
    rows = [[by_item[iid], i, f"주장 {i}번", v, ""] for iid, vs in verdicts.items()
            for i, v in enumerate(vs, 1)]
    write_csv(human.claims_path(store.dir), human.CLAIMS_HEADER, rows)


def md_table(text: str, first_header: str, *, nth: int = 0) -> list[dict[str, str]]:
    """summary.md에서 머리 첫 칸이 first_header인 nth번째 표 → 행 dict 목록."""
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith(f"| {first_header} |")]
    split = lambda ln: [c.strip() for c in ln.strip().strip("|").split("|")]  # noqa: E731
    i = starts[nth]
    head, out = split(lines[i]), []
    for ln in lines[i + 2:]:
        if not ln.startswith("|"):
            break
        out.append(dict(zip(head, split(ln))))
    return out


def row_of(rows: list[dict], label: str) -> dict:
    return next(r for r in rows if next(iter(r.values())) == label)


__all__ = ["read_csv"]
