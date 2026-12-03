"""평가 실행기 (5단계 설계 5절). 사용자가 실제 키로 직접 실행한다.

  .venv/bin/python -m eval.run_eval generate [--limit N] [--only T01,T03] [--variant simple|principled]
                                             [--level beginner|advanced] [--sleep 15] [--skip-failed]
                                             [--allow-fallback] [--force] [--run-id main]
  .venv/bin/python -m eval.run_eval render-check
  .venv/bin/python -m eval.run_eval blind [--only T01,T07] [--force]
  .venv/bin/python -m eval.run_eval claims [--topics T01,T02 | all] [--force]
  .venv/bin/python -m eval.run_eval quiz-check [--only T01] [--variant principled] [--limit N] [--sleep 15]
                                               [--force | --summary-only]   # 퀴즈 정답 검산(Groq, 이어하기)
  .venv/bin/python -m eval.run_eval report

- 서버·DB를 쓰지 않는다: app.prompts·app.llm·app.papers·app.schemas 함수만 직접 부른다(app.db·app.main import 없음).
- 원칙 = prompts.build_prompt(..., include_papers=False, 약점 [], papers=None) — 앱과 같은 함수, 논문 검색 없음(D5-2).
- 단순 = eval.prompts_eval.build_simple_prompt() — 4블록 규칙의 의도된 예외(비교 기준선).
- 모델: Gemini만(allow_fallback=False, D5-3). 503 등은 2·4·8초 재시도 후 실패로 기록.
- 종료 코드: 0 모두 ok / 1 사용법·설정 오류 / 2 실패 항목 남음 / 3 무료 한도로 멈춤(429 연속 2개)
             / 4 Gemini 혼잡·시간 초과로 멈춤(연속 3개)
             (quiz-check의 3은 Groq 429 연속 2개. 결과는 quiz_check/ 폴더에만 쓴다)
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:  # python eval/run_eval.py 로 불러도 되게
    sys.path.insert(0, str(_ROOT))

import argparse  # noqa: E402
import dataclasses  # noqa: E402
import hashlib  # noqa: E402
import logging  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402
from datetime import datetime  # noqa: E402
from typing import Callable, Sequence  # noqa: E402

from app import config, llm, papers, prompts  # noqa: E402
from app.config import Settings  # noqa: E402
from app.schemas import MaterialRequest, parse_material  # noqa: E402
from eval import human as humanmod  # noqa: E402
from eval import prompts_eval, report  # noqa: E402
from eval import quiz_check as quizmod  # noqa: E402
from eval.models import EvalError, EvalItemResult, EvalItemSpec, Manifest, parse_simple_material  # noqa: E402
from eval.render_check import write_render_check  # noqa: E402
from eval.store import ResultStore  # noqa: E402
from eval.topics import CLAIMS_DEFAULT_TOPICS, EVAL_PROFILES, TOPICS, build_plan, profile_for  # noqa: E402

# httpx INFO 로그는 요청 URL을 그대로 찍는다 → WARNING 이상만 (4단계와 같은 규칙)
logging.getLogger("httpx").setLevel(logging.WARNING)

RESULTS_ROOT = _ROOT / "eval" / "results"
DEFAULT_SLEEP_SEC = 15
# 평가 generate 전용 Gemini 제한 시간(단순·원칙 공통). 앱 본문 생성(config.GEMINI_TIMEOUT_SEC)은 그대로
EVAL_GEMINI_TIMEOUT_SEC = 180
RAW_OUTPUT_MAX = 2000
RATE_LIMIT_STOP = 2  # gemini_rate_limited 실패가 이만큼 연속이면 멈춤
RATE_LIMIT_REASON = "gemini_rate_limited"
BUSY_STOP = 3  # 혼잡·시간 초과 실패가 이만큼 연속이면 멈춤(이유가 섞여도 함께 셈)
BUSY_REASONS = frozenset({"gemini_unavailable_after_retries", "gemini_unavailable", "gemini_timeout"})

EXIT_OK, EXIT_USAGE, EXIT_FAILED_LEFT, EXIT_RATE_LIMIT, EXIT_BUSY = 0, 1, 2, 3, 4
EXIT_CODE_HELP = ("종료 코드: 0 모두 ok / 1 사용법·설정 오류 / 2 실패 항목 남음 / "
                  "3 무료 한도로 멈춤 / 4 Gemini 혼잡·시간 초과로 멈춤")

MSG_NEED_GEMINI = "평가는 Gemini 키가 필요해요. .env의 GEMINI_API_KEY를 채운 뒤 다시 실행해 주세요."
MSG_RATE_LIMIT = "Gemini 무료 한도에 걸렸어요. 내일(또는 잠시 뒤) 같은 명령으로 이어 하세요."
MSG_BUSY = (f"Gemini(구글 서버)가 혼잡하거나 제시간에 답하지 않아 {BUSY_STOP}개 항목이 연속으로 실패해서 멈췄어요. "
            "시간을 두고 같은 명령을 다시 실행하면 이어서 해요.")
MSG_NEED_GROQ = "퀴즈 검산은 Groq 키가 필요해요. .env의 GROQ_API_KEY를 채운 뒤 다시 실행해 주세요."
MSG_GROQ_LIMIT = "Groq 무료 한도에 걸렸어요. 잠시 뒤(또는 내일) 같은 명령으로 이어 하세요."
MSG_BLIND_GUIDE = """[사람 채점은 선택 사항이에요]
1) {folder}의 B01.md부터 읽고 human_scoring.csv에 점수를 적어요. 모두 채우지 않아도 돼요.
2) 채점이 끝날 때까지 blind_key.csv는 열지 마세요(어느 프롬프트로 만든 자료인지 적혀 있어요).
3) 끝나면: .venv/bin/python -m eval.run_eval report
자료 하나에 약 3~5분, 이번 {n}개는 약 {lo}~{hi}분이에요(어림값). 점수 기준은 README의 '사람 채점 (선택)'에 있어요.
점수는 사람이 직접 적어요. AI가 점수를 채우지 않아요.
--force로 다시 만들면 .bak은 한 벌만 남아요. 채점한 파일은 따로 복사해 두세요."""
MSG_MANIFEST_DIFF = ("이미 만든 결과와 템플릿·모델 설정이 달라요. 섞이지 않게 멈췄어요. "
                     "새로 시작하려면 --run-id를 바꾸거나, 그래도 이어 하려면 --force를 붙이세요.")


def _material_version() -> int:
    """app/db.py의 MATERIAL_VERSION을 import 없이 읽는다(eval은 app.db를 import하지 않음, T-EV10)."""
    try:
        text = (_ROOT / "app" / "db.py").read_text(encoding="utf-8")
        m = re.search(r"^MATERIAL_VERSION\s*=\s*(\d+)", text, re.MULTILINE)
        if m:
            return int(m.group(1))
    except OSError:
        pass
    return 0


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def principled_template_text() -> str:
    """원칙 프롬프트의 고정 상수를 이어 붙인 글(manifest 해시용). 지금 모듈 값을 읽는다."""
    parts = [
        prompts.PRINCIPLES_HEADER, "\n".join(prompts.PRINCIPLES), repr(prompts.LEVEL_RULES),
        prompts.WEAKNESS_USAGE, repr(prompts.FORMAT_RULES), repr(prompts.ROLE_EMPHASIS),
        repr(prompts.LENGTH_RULES), prompts.NO_PAPERS_LINE, prompts.OUTPUT_FORMAT_TEXT,
        repr(prompts.BLOCK_TITLES), repr(prompts.LABELS),
        prompts.minutes_rule(EVAL_PROFILES["student"].daily_minutes),
        prompts.minutes_rule(EVAL_PROFILES["worker"].daily_minutes),
    ]
    return "\n".join(parts)


def build_manifest(run_id: str, settings: Settings, *, sleep_sec: float, allow_fallback: bool) -> Manifest:
    return Manifest(
        run_id=run_id,
        created_at=_now(),
        gemini_model=settings.gemini_model,
        gemini_thinking_level=settings.gemini_thinking_level,
        groq_model=settings.groq_model,
        temperature=settings.temperature,
        material_version=_material_version(),
        principled_template_sha256=_sha(principled_template_text()),
        simple_template_sha256=_sha(prompts_eval.simple_template_text()),
        profiles={k: v for k, v in EVAL_PROFILES.items()},
        topics=list(TOPICS),
        options={"papers": False, "allow_fallback": allow_fallback, "sleep_sec": sleep_sec, "length": "normal"},
    )


def eval_settings(base: Settings) -> Settings:
    """앱의 본문 생성 설정에서 Gemini 제한 시간만 평가용으로 바꾼 사본."""
    return dataclasses.replace(config.settings_for("material", base), gemini_timeout_sec=EVAL_GEMINI_TIMEOUT_SEC)


def build_item_prompt(spec: EvalItemSpec):
    """(BuiltPrompt, validate 함수). 원칙은 앱과 같은 build_prompt, 단순은 build_simple_prompt."""
    if spec.variant == "principled":
        req = MaterialRequest(topic=spec.topic, scope=spec.scope, length="normal", include_papers=False)
        return prompts.build_prompt(req, profile_for(spec), [], papers=None), parse_material
    return prompts_eval.build_simple_prompt(spec.topic, spec.scope, spec.level), parse_simple_material


def _scrub_raw(text: str | None, settings: Settings) -> str | None:
    if text is None:
        return None
    for key in (settings.gemini_api_key, settings.groq_api_key):
        if key:
            text = text.replace(key, "***")
    return text[:RAW_OUTPUT_MAX]


def run_item(spec: EvalItemSpec, *, gen: Callable, settings: Settings, allow_fallback: bool,
             sleep: Callable[[float], None], runs: int) -> EvalItemResult:
    """항목 하나 생성 → EvalItemResult(ok/failed). 예외를 밖으로 내지 않는다(KeyboardInterrupt 제외)."""
    started = _now()
    built, validate = build_item_prompt(spec)
    base = dict(spec.model_dump(), prompt_text=built.full_text, prompt_sha256=_sha(built.full_text),
                papers=None, runs=runs, started_at=started,
                gemini_timeout_sec=EVAL_GEMINI_TIMEOUT_SEC)
    try:
        out, meta = gen(built.full_text, validate=validate, prefer="gemini", allow_fallback=allow_fallback,
                        settings=eval_settings(settings), sleep=sleep)
    except llm.LLMUnavailableError as e:
        cause = llm.failure_cause(e.meta)
        msg = llm._scrub(f"LLM 호출 실패(원인 {cause}): {e.meta.fallback_reason or '-'}"
                         + (f" / {e.meta.secondary_failure_reason}" if e.meta.secondary_failure_reason else ""),
                         settings)
        return EvalItemResult(**base, status="failed", llm=e.meta, finished_at=_now(),
                              error=EvalError(code="LLM_UNAVAILABLE", message=msg,
                                              fallback_reason=e.meta.fallback_reason))
    except llm.LLMInvalidOutputError as e:
        msg = llm._scrub(f"출력 형식 오류: {e.meta.fallback_reason or '-'}", settings)
        return EvalItemResult(**base, status="failed", llm=e.meta, finished_at=_now(),
                              raw_output=_scrub_raw(e.raw_output, settings),
                              error=EvalError(code="INVALID_OUTPUT", message=msg,
                                              fallback_reason=e.meta.fallback_reason))
    except Exception as e:  # 그 밖의 오류도 기록하고 다음 항목으로
        return EvalItemResult(**base, status="failed", finished_at=_now(),
                              error=EvalError(code="INTERNAL",
                                              message=llm._scrub(f"{type(e).__name__}: {e}", settings)))

    citations = None
    if spec.variant == "principled":
        # 앱의 '관련 논문 끔'과 같음: 모델이 쓴 [n]은 지우고 references는 [] (D5-2)
        out, cited, removed = papers.finalize_citations(out, [])
        citations = {"cited": cited, "removed": removed}
    return EvalItemResult(**base, status="ok", llm=meta, material=out.model_dump(mode="json"),
                          citations=citations, finished_at=_now())


def _topic_ids(text: str) -> list[str]:
    return [t.strip() for t in text.split(",") if t.strip()]


def _filter_plan(plan: list[EvalItemSpec], args) -> list[EvalItemSpec]:
    if args.only:
        wanted = {t.strip() for t in args.only.split(",") if t.strip()}
        plan = [s for s in plan if s.topic_id in wanted]
    if args.variant:
        plan = [s for s in plan if s.variant == args.variant]
    if args.level:
        plan = [s for s in plan if s.level == args.level]
    return plan


def _out_dir(args) -> Path:
    return Path(args.out) if getattr(args, "out", None) else RESULTS_ROOT / args.run_id


def cmd_generate(args, gen: Callable = llm.generate_json, sleep: Callable[[float], None] = time.sleep,
                 settings: Settings | None = None, out: Callable[[str], None] = print) -> int:
    settings = settings or config.get_settings()  # 키 값은 출력하지 않는다
    if not settings.gemini_api_key and not args.allow_fallback:
        out(MSG_NEED_GEMINI)
        return EXIT_USAGE
    if args.sleep < 0 or (args.limit is not None and args.limit < 0):
        out("--sleep, --limit는 0 이상이어야 해요.")
        return EXIT_USAGE

    store = ResultStore(_out_dir(args))
    manifest = build_manifest(args.run_id, settings, sleep_sec=args.sleep, allow_fallback=args.allow_fallback)
    diffs = store.ensure_manifest(manifest, force=args.force)
    if diffs:
        if not args.force:
            out(MSG_MANIFEST_DIFF)
            for d in diffs:
                out(f"  - {d}")
            return EXIT_USAGE
        out("경고: manifest와 설정이 달랐지만 --force라 새 manifest로 이어 해요.")
        for d in diffs:
            out(f"  - {d}")

    plan = _filter_plan(build_plan(), args)
    total = len(plan)
    called = 0
    rate_limited_streak = 0
    busy_streak = 0
    stopped_by_limit = False
    stopped_by_busy = False
    for idx, spec in enumerate(plan, start=1):
        loaded = store.load(spec.item_id)
        prev = loaded.result
        if prev is not None and prev.status == "ok":
            continue
        if prev is not None and prev.status == "failed" and args.skip_failed:
            out(f"[{idx}/{total}] {spec.item_id}  실패 항목 건너뜀(--skip-failed)")
            continue
        if args.limit is not None and called >= args.limit:
            break
        if loaded.broken:
            out(f"[{idx}/{total}] {spec.item_id}  깨진 파일 다시 만듦")
        if called:
            sleep(args.sleep)  # 실제로 LLM을 부른 항목 사이에만 쉰다
        called += 1
        runs = (prev.runs if prev is not None else loaded.runs) + 1
        result = run_item(spec, gen=gen, settings=settings, allow_fallback=args.allow_fallback,
                          sleep=sleep, runs=runs)
        store.write(result)
        meta = result.llm
        store.append_log({
            "ts": result.finished_at, "item_id": spec.item_id, "status": result.status,
            "provider": meta.provider if meta else None, "model": meta.model if meta else None,
            "retries": meta.retries if meta else 0, "fallback": meta.fallback if meta else False,
            "fallback_reason": meta.fallback_reason if meta else None,
            "elapsed_ms": meta.elapsed_ms if meta else 0,
        })
        model = (meta.model if meta and meta.model else settings.gemini_model)
        secs = (meta.elapsed_ms / 1000) if meta else 0.0
        tail = "ok" if result.status == "ok" else f"failed ({result.error.code if result.error else '-'}"
        if result.status != "ok":
            reason = result.error.fallback_reason if result.error else None
            tail += f", {reason})" if reason else ")"
        if meta and meta.fallback and result.status == "ok":
            tail += " (대체 모델)"
        out(f"[{idx}/{total}] {spec.item_id}  {model}  {secs:.1f}초  {tail}")

        # 성공·다른 이유의 실패면 각 횟수를 0으로
        fail_reason = meta.fallback_reason if result.status == "failed" and meta is not None else None
        rate_limited_streak = rate_limited_streak + 1 if fail_reason == RATE_LIMIT_REASON else 0
        busy_streak = busy_streak + 1 if fail_reason in BUSY_REASONS else 0
        if rate_limited_streak >= RATE_LIMIT_STOP:
            stopped_by_limit = True
            break
        if busy_streak >= BUSY_STOP:
            stopped_by_busy = True
            break

    statuses = {s.item_id: store.load(s.item_id).result for s in plan}
    ok = sum(1 for r in statuses.values() if r is not None and r.status == "ok")
    failed = sum(1 for r in statuses.values() if r is not None and r.status == "failed")
    left = total - ok - failed
    out(f"이번 실행에서 생성 {called}회 · 전체 ok {ok}/{total}, 실패 {failed}, 남음 {left}")
    if stopped_by_limit:
        out(MSG_RATE_LIMIT)
        return EXIT_RATE_LIMIT
    if stopped_by_busy:
        out(MSG_BUSY)
        return EXIT_BUSY
    if failed:
        out("실패 항목은 같은 명령을 다시 실행하면 이어서 다시 시도해요.")
        return EXIT_FAILED_LEFT
    return EXIT_OK


def cmd_render_check(args, out: Callable[[str], None] = print) -> int:
    store = ResultStore(_out_dir(args))
    path = store.dir / "render_check.html"
    n = write_render_check(store.load_all(), path, run_id=args.run_id)
    out(f"도식 {n}개를 담은 {path} 를 만들었어요. 브라우저로 열어 [결과 내려받기] → "
        f"render_results.json을 {store.dir} 에 넣으세요.")
    return EXIT_OK


def cmd_blind(args, out: Callable[[str], None] = print) -> int:
    store = ResultStore(_out_dir(args))
    try:
        res = humanmod.write_blind(store, force=args.force,
                                   topics=_topic_ids(args.only) if args.only else None)
    except humanmod.BlindError as exc:
        out(str(exc))
        return EXIT_USAGE
    if res["blind_count"] == 0:
        out("생성에 성공한 항목이 없어 블라인드 자료를 만들지 못했어요. 먼저 generate를 실행하세요.")
        return EXIT_USAGE
    for n in res["notes"]:
        out(n)
    out(f"블라인드 자료 {res['blind_count']}개를 {store.dir / 'blind'} 에 만들었어요. "
        "blind_key.csv는 채점이 끝날 때까지 열지 마세요.")
    n = res["blind_count"]
    out(MSG_BLIND_GUIDE.format(folder=store.dir / "blind", n=n, lo=3 * n, hi=5 * n))
    return EXIT_OK


def cmd_quiz_check(args, gen: Callable = llm.generate_json, sleep: Callable[[float], None] = time.sleep,
                   settings: Settings | None = None, out: Callable[[str], None] = print) -> int:
    """이미 만든 자료의 퀴즈를 검산(14.8절). 기존 결과 파일은 읽기만, quiz_check/ 폴더에만 쓴다."""
    if args.sleep < 0 or (args.limit is not None and args.limit < 0):
        out("--sleep, --limit는 0 이상이어야 해요.")
        return EXIT_USAGE
    store = ResultStore(_out_dir(args))
    everything = quizmod.ok_items(store)
    items = everything
    if args.only:
        wanted = _topic_ids(args.only)
        unknown = sorted(set(wanted) - {t.id for t in TOPICS})
        if unknown or not wanted:
            out(f"없는 주제 id예요: {', '.join(unknown) or '(빈 값)'}")
            return EXIT_USAGE
        items = [i for i in items if i.topic_id in wanted]
    if args.variant:
        items = [i for i in items if i.variant == args.variant]
    if not items:
        out("검산할 자료가 없어요(생성에 성공한 항목이 없음).")
        return EXIT_USAGE
    if not args.summary_only:
        settings = settings or config.get_settings()  # 키 값은 출력하지 않는다
        if not settings.groq_api_key:
            out(MSG_NEED_GROQ)
            return EXIT_USAGE

    summary_path = quizmod.check_dir(store) / "summary.md"
    try:
        quizmod.read_csv(quizmod.review_path(store))  # 못 읽는 표면 AI를 부르기 전에 멈춘다
    except UnicodeDecodeError:
        out("review.csv를 읽지 못했어요. 'CSV UTF-8' 형식으로 다시 저장해 주세요.")
        return EXIT_USAGE
    res = None
    if not args.summary_only:
        res = quizmod.run_quiz_check(store, items, gen=gen, settings=settings, sleep=sleep,
                                     sleep_sec=args.sleep, limit=args.limit, force=args.force, out=out)
    for w in quizmod.write_summary(store, everything, args.run_id):  # 집계는 고른 일부가 아니라 전체
        out(f"경고: {w}")
    if res is None:
        out(f"{summary_path} 를 다시 썼어요(AI 호출 없음).")
        return EXIT_OK
    left = len(items) - res["ok"] - res["failed"]
    out(f"이번 실행에서 검산 {res['called']}회 · 대상 {len(items)}개 중 ok {res['ok']}, "
        f"실패 {res['failed']}, 남음 {left}")
    out(f"{quizmod.review_path(store)} 의 verdict 칸을 사람이 채운 뒤 quiz-check --summary-only를 실행하면 "
        f"{summary_path} 에 반영돼요. 판정은 AI가 채우지 않아요.")
    if res["stopped"]:
        out(MSG_GROQ_LIMIT)
        return EXIT_RATE_LIMIT
    if res["failed"]:
        out("실패 항목은 같은 명령을 다시 실행하면 이어서 다시 시도해요.")
        return EXIT_FAILED_LEFT
    return EXIT_OK


def cmd_claims(args, gen: Callable = llm.generate_json, sleep: Callable[[float], None] = time.sleep,
               settings: Settings | None = None, out: Callable[[str], None] = print) -> int:
    settings = settings or config.get_settings()
    if not settings.groq_api_key and not settings.gemini_api_key:
        out("주장 추출은 Groq(또는 Gemini) 키가 필요해요. .env를 확인해 주세요.")
        return EXIT_USAGE
    if args.topics == "all":
        topics = [t.id for t in TOPICS]
    elif args.topics:
        topics = [t.strip() for t in args.topics.split(",") if t.strip()]
    else:
        topics = list(CLAIMS_DEFAULT_TOPICS)
    store = ResultStore(_out_dir(args))
    try:
        res = humanmod.run_claims(store, gen=gen, settings=settings, topics=topics, sleep=sleep,
                                  force=args.force, out=out)
    except FileNotFoundError:
        out("blind_key.csv가 없어요. 먼저 blind를 실행하세요.")
        return EXIT_USAGE
    out(f"대상 {res['targets']}개 · 이번에 추출 {res['ok']} · 이미 있음 {res['skipped']} · 실패 {res['failed']}")
    return EXIT_FAILED_LEFT if res["failed"] else EXIT_OK


def cmd_report(args, out: Callable[[str], None] = print) -> int:
    store = ResultStore(_out_dir(args))
    res = report.build_report(store, args.run_id, out=out)
    if res["rows"] == 0:
        out("생성에 성공한 항목이 없어요. 표는 비어 있어요.")
    out(f"{store.dir} 에 metrics.csv, summary.md, summary.json, chart_main.svg, chart_domain.svg, "
        "chart_readability.svg를 만들었어요.")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m eval.run_eval", description="단순 vs 원칙 프롬프트 평가",
                                     epilog=EXIT_CODE_HELP)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--run-id", default="main", help="결과 폴더 eval/results/{run-id} (기본 main)")
    common.add_argument("--out", default=None, help="결과 폴더를 직접 지정(테스트용)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", parents=[common], help="40개 생성(이어하기)", epilog=EXIT_CODE_HELP)
    g.add_argument("--limit", type=int, default=None, help="이번 실행에서 새로 만들 항목 최대 수")
    g.add_argument("--only", default="", help="주제 id, 쉼표 구분 (예: T01,T03)")
    g.add_argument("--variant", choices=["simple", "principled"], default=None)
    g.add_argument("--level", choices=["beginner", "advanced"], default=None)
    g.add_argument("--sleep", type=float, default=DEFAULT_SLEEP_SEC, help="요청 사이 대기(초), 기본 15")
    fail = g.add_mutually_exclusive_group()
    fail.add_argument("--retry-failed", dest="skip_failed", action="store_false",
                      help="실패 항목 다시 시도(기본)")
    fail.add_argument("--skip-failed", dest="skip_failed", action="store_true", help="실패 항목 건너뛰기")
    g.set_defaults(skip_failed=False)
    g.add_argument("--allow-fallback", action="store_true", help="Gemini 실패 시 Groq 대체 허용(기본 끔)")
    g.add_argument("--force", action="store_true", help="manifest가 달라도 진행")

    sub.add_parser("render-check", parents=[common], help="도식 브라우저 검사 페이지 만들기")
    b = sub.add_parser("blind", parents=[common], help="블라인드 자료·채점표 만들기")
    b.add_argument("--only", default="", help="이 주제만, 쉼표 구분 (예: T01,T07)")
    b.add_argument("--force", action="store_true",
                   help="키·채점표·fact_claims.csv를 .bak으로 옮기고 새로 만들기")
    c = sub.add_parser("claims", parents=[common], help="사실 주장 추출(Groq)")
    c.add_argument("--topics", default="", help="주제 id 쉼표 구분 또는 all (기본 T01,T02,T03,T07,T09)")
    c.add_argument("--force", action="store_true", help="fact_claims.csv를 .bak으로 옮기고 새로 만들기")
    q = sub.add_parser("quiz-check", parents=[common], help="퀴즈 정답 검산(Groq, 이어하기)",
                       epilog="종료 코드: 0 모두 됨 / 1 Groq 키·자료 없음·사용법 오류 / 2 실패 남음 / 3 Groq 429 연속 2개")
    q.add_argument("--only", default="", help="주제 id, 쉼표 구분 (예: T01,T03)")
    q.add_argument("--variant", choices=["simple", "principled"], default=None)
    q.add_argument("--limit", type=int, default=None, help="이번 실행에서 검산할 자료 최대 수")
    q.add_argument("--sleep", type=float, default=quizmod.DEFAULT_SLEEP_SEC, help="요청 사이 대기(초), 기본 15")
    mode = q.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="옛 검산 결과·review.csv를 .bak으로 옮기고 새로")
    mode.add_argument("--summary-only", action="store_true", help="AI 호출 없이 summary.md만 다시")
    sub.add_parser("report", parents=[common], help="표·그래프 만들기")
    return parser


def main(argv: Sequence[str] | None = None, *, gen: Callable | None = None,
         sleep: Callable[[float], None] | None = None, settings: Settings | None = None) -> int:
    args = build_parser().parse_args(argv)
    gen = gen or llm.generate_json
    sleep = sleep or time.sleep
    if args.cmd == "generate":
        return cmd_generate(args, gen=gen, sleep=sleep, settings=settings)
    if args.cmd == "render-check":
        return cmd_render_check(args)
    if args.cmd == "blind":
        return cmd_blind(args)
    if args.cmd == "claims":
        return cmd_claims(args, gen=gen, sleep=sleep, settings=settings)
    if args.cmd == "quiz-check":
        return cmd_quiz_check(args, gen=gen, sleep=sleep, settings=settings)
    if args.cmd == "report":
        return cmd_report(args)
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
