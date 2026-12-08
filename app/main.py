"""FastAPI 서버 (2단계: 프로필 + 자료 생성·저장 + 내 자료함 + 진행 상태,
3단계: 드래그 질문 /ask, 쉽게 고쳐 쓰기 /rewrite, 되돌리기 /revert,
4단계: 관련 논문(OpenAlex) 검색·인용 마무리, 퀴즈 결과 /quiz-result, 약점 개념 단위 묶기,
5단계: 데모 모드 GET /api/demo, 캐시가 맞으면 미리보기·생성이 LLM·OpenAlex 없이 캐시 자료를 씀,
      생성 뒤 저장 전에 퀴즈 정답 검산 _check_quiz(),
7단계: 나이·성별, 형광펜 /highlights, 북마크 /bookmark, 용어 뜻 반영 /apply-term, 직접 편집 /edit,
      재구성 /restructure).

실행: uvicorn app.main:app --reload  →  http://127.0.0.1:8000/
주의: --workers 옵션을 쓰지 않는다(진행 상태가 프로세스 메모리에 있어 폴링이 다른 프로세스로 가면 404).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.staticfiles import StaticFiles

from app import concepts, demo, export, llm, papers, prompts, quiz, quiz_check
from app.config import DEMO_CACHE_DIR, DEMO_STAGE_DELAY_SEC, STATIC_DIR, get_settings, settings_for
from app.db import AttemptModeMismatch, AttemptNotFound, Database, HighlightStale, MaterialLoadError
from app.demo import DemoCache
from app.papers import PaperFinder
from app.progress import JobConflictError, ProgressStore
from app.schemas import (
    ApplyTermRequest,
    ApplyTermResponse,
    AskRequest,
    AskResponse,
    BookmarkRequest,
    BookmarkResponse,
    BuiltPrompt,
    CreateMaterialRequest,
    CreateMaterialResponse,
    DemoCacheFile,
    DemoInfo,
    ErrorDetail,
    GenerateRequest,
    HighlightCreate,
    HighlightCreateResponse,
    JobStatus,
    LastChoice,
    LearnerProfile,
    LLMMeta,
    ManualEditRequest,
    ManualEditResponse,
    Material,
    MaterialDetail,
    MaterialList,
    MaterialRename,
    MaterialRequest,
    MaterialSummary,
    PaperSearchInfo,
    ProfileResponse,
    ProfileUpdate,
    PromptPreviewResponse,
    QuizCheckInfo,
    QuizResultRequest,
    QuizResultResponse,
    RestructureRequest,
    RestructureResponse,
    RevertRequest,
    RevertResponse,
    RewriteRequest,
    RewriteResponse,
    Weakness,
    WeaknessOut,
    WeaknessPatch,
    make_rewrite_validator,
    make_term_insert_validator,
    parse_ask_answer,
    parse_material,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx INFO 로그는 요청 URL 전체를 찍어 OpenAlex api_key(쿼리 파라미터)가 노출됨 → WARNING 이상만
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("app.main")

# ---------------------------------------------------------------------------
# 화면에 보일 문구
# ---------------------------------------------------------------------------
# LLM_UNAVAILABLE 원인별 문구 (설계 6.2절, app.js describeLlmFailure() 제목과 같은 문장)
MSG_BY_CAUSE: dict[str, str] = {
    "config": "AI 설정을 확인해 주세요. .env의 API 키와 모델명을 확인한 뒤 서버를 다시 켜 주세요.",
    "rate_limit": "AI 무료 사용 한도를 넘었어요. 잠시 뒤 다시 시도해 주세요.",
    "timeout": "AI가 제시간에 답하지 않았어요. 잠시 뒤 다시 시도하거나 분량을 '짧게'로 줄여 주세요.",
    "network": "AI 서버에 연결하지 못했어요. 인터넷 연결을 확인한 뒤 다시 시도해 주세요.",
    "busy": "지금 AI 서버가 혼잡해요. 잠시 뒤 다시 시도해 주세요.",
    "unknown": "AI가 자료를 만들지 못했어요. 잠시 뒤 다시 시도해도 같으면 서버 콘솔 로그를 확인해 주세요.",
}
MSG_LLM_UNAVAILABLE = MSG_BY_CAUSE["busy"]  # 1단계 이름 호환
MSG_INVALID_OUTPUT = "AI가 형식에 맞지 않는 답을 보냈어요. 다시 시도해 주세요."
MSG_PROFILE_REQUIRED = "먼저 프로필을 저장해 주세요. 프로필에 맞춰 교재를 만들어요."
MSG_JOB_CONFLICT = "같은 요청이 이미 진행 중이에요. 잠시만 기다려 주세요."
MSG_JOB_NOT_FOUND = "진행 상태를 찾을 수 없어요."
MSG_NOT_FOUND_MATERIAL = "자료를 찾을 수 없어요. 삭제됐을 수 있어요."
MSG_NOT_FOUND_WEAKNESS = "약점을 찾을 수 없어요."
MSG_UNSUPPORTED_FORMAT = "지금은 Markdown 내보내기만 돼요."
MSG_SAVE_FAILED = "자료는 만들었지만 저장하지 못했어요. 서버 콘솔 로그를 확인한 뒤 다시 시도해 주세요."
MSG_LOAD_FAILED = "저장된 자료를 읽지 못했어요. 서버 콘솔 로그를 확인해 주세요."
MSG_INTERNAL = "서버 오류로 자료를 만들지 못했어요. 서버 콘솔 로그를 확인해 주세요."

# 3단계 문구 (3단계 설계 2.1~2.3, 6.3절)
MSG_PARAGRAPH_NOT_FOUND = "그 문단을 찾을 수 없어요. 화면을 새로 고친 뒤 다시 골라 주세요."
MSG_ASK_BY_CAUSE: dict[str, str] = {
    "config": MSG_BY_CAUSE["config"],
    "rate_limit": "AI 무료 사용 한도를 넘었어요. 잠시 뒤 다시 물어봐 주세요.",
    "timeout": "AI가 제시간에 답하지 않았어요. 다시 물어봐 주세요.",
    "network": MSG_BY_CAUSE["network"],
    "busy": "지금 AI 서버가 혼잡해요. 잠시 뒤 다시 물어봐 주세요.",
    "unknown": "AI가 답을 만들지 못했어요. 같은 일이 반복되면 서버 콘솔 로그를 확인해 주세요.",
}
MSG_REWRITE_BY_CAUSE: dict[str, str] = {
    "config": MSG_BY_CAUSE["config"],
    "rate_limit": "AI 무료 사용 한도를 넘었어요. 잠시 뒤 다시 시도해 주세요.",
    "timeout": "AI가 제시간에 고쳐 쓰지 못했어요. 다시 시도해 주세요.",
    "network": MSG_BY_CAUSE["network"],
    "busy": "지금 AI 서버가 혼잡해요. 잠시 뒤 다시 시도해 주세요.",
    "unknown": "AI가 문단을 고쳐 쓰지 못했어요. 같은 일이 반복되면 서버 콘솔 로그를 확인해 주세요.",
}
MSG_REWRITE_INVALID = "AI가 고친 글이 원문 사실을 지키지 않았거나 형식이 맞지 않아요. 다시 시도해 주세요."
MSG_SAVE_FAILED_ASK = "답은 만들었지만 저장하지 못했어요. 다시 시도해 주세요."
MSG_SAVE_FAILED_REWRITE = "고친 글을 만들었지만 저장하지 못했어요. 다시 시도해 주세요."
MSG_REVERT_FAILED = "되돌리지 못했어요. 다시 시도해 주세요."
MSG_INTERNAL_QA = "서버 오류로 요청을 처리하지 못했어요. 서버 콘솔 로그를 확인해 주세요."

# 4단계 문구 (4단계 설계 2.5, 6.2절). 논문 검색 화면 문구(papers.message)는 app/papers.py에 있다.
MSG_QUIZ_ITEM_NOT_FOUND = "그 문항을 찾을 수 없어요. 퀴즈를 처음부터 다시 열어 주세요."
MSG_INVALID_ANSWER = "답 형식이 문항과 맞지 않아요. 퀴즈를 다시 열어 주세요."
MSG_ATTEMPT_NOT_FOUND = "퀴즈 기록을 찾을 수 없어요. 퀴즈를 처음부터 다시 열어 주세요."
MSG_ATTEMPT_MODE_MISMATCH = "다른 퀴즈 기록에 답을 넣으려고 했어요. 퀴즈를 다시 열어 주세요."
MSG_SAVE_FAILED_QUIZ = "채점은 했지만 결과를 저장하지 못했어요. 다시 시도해 주세요."
PAPERS_NOTE_FAILED = "논문을 찾지 못해 인용 없이 만들어요"

# 7단계 문구 (7단계 설계 3절·8절)
MSG_TERM_BY_CAUSE: dict[str, str] = {
    **MSG_REWRITE_BY_CAUSE,
    "unknown": "AI가 용어 뜻을 넣지 못했어요. 같은 일이 반복되면 서버 콘솔 로그를 확인해 주세요.",
}
MSG_TERM_INVALID = ("AI가 용어 뜻을 넣은 글이 형식에 맞지 않거나 원문 내용을 지키지 않았어요. "
                    "다시 시도해 주세요.")
_KEEP = " 지금 자료는 그대로 있어요."
MSG_RESTRUCTURE_BY_CAUSE: dict[str, str] = {
    **{k: v + _KEEP for k, v in MSG_BY_CAUSE.items()},
    # 재구성에는 분량 선택이 없으므로 '짧게로 줄여' 대신 다시 시도만 안내
    "timeout": "AI가 제시간에 답하지 않았어요. 지금 자료는 그대로 있어요. 잠시 뒤 다시 시도해 주세요.",
}
MSG_RESTRUCTURE_INVALID = "AI가 형식에 맞지 않는 자료를 보냈어요. 지금 자료는 그대로 있어요. 다시 시도해 주세요."
MSG_RESTRUCTURE_RUNNING = "이 자료를 이미 재구성하고 있어요. 끝날 때까지 기다려 주세요."
MSG_INPUT_TOO_LONG = "자료가 너무 길어 재구성할 수 없어요."
MSG_HIGHLIGHT_STALE = "글이 바뀌어 칠하지 못했어요. 화면을 새로 고친 뒤 다시 골라 주세요."
MSG_NOT_FOUND_HIGHLIGHT = "형광펜을 찾을 수 없어요. 이미 지워졌을 수 있어요."
MSG_QUESTION_NOT_FOUND = "그 질문 기록을 찾을 수 없어요."
MSG_QUESTION_NOT_TERM = "용어 뜻 답만 본문에 넣을 수 있어요."
MSG_SAVE_FAILED_EDIT = "고친 글을 저장하지 못했어요. 다시 시도해 주세요."
MSG_SAVE_FAILED_HIGHLIGHT = "형광펜을 저장하지 못했어요. 다시 시도해 주세요."
MSG_SAVE_FAILED_BOOKMARK = "북마크를 저장하지 못했어요. 다시 시도해 주세요."
MSG_SAVE_FAILED_RESTRUCTURE = "새 자료를 저장하지 못했어요. 지금 자료는 그대로 있어요."


def papers_note(info: PaperSearchInfo) -> str:
    """진행 상태 papers_note: "논문 5편 찾음" / "논문을 찾지 못해 인용 없이 만들어요"."""
    return f"논문 {info.count}편 찾음" if info.status == "ok" else PAPERS_NOTE_FAILED

app = FastAPI(title="EduFit")


def _error(status: int, code: str, message: str, *, cause: str | None = None,
           meta: LLMMeta | None = None, raw_output: str | None = None) -> HTTPException:
    detail = ErrorDetail(code=code, message=message, cause=cause, llm=meta, raw_output=raw_output)
    return HTTPException(status_code=status, detail=detail.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# 의존성
# ---------------------------------------------------------------------------
_db: Database | None = None
_db_lock = threading.Lock()
_progress = ProgressStore()


def get_db() -> Database:
    """첫 호출 때 Database를 만든다(import 시점에는 DB 파일을 만들지 않음).

    테스트는 app.dependency_overrides[get_db]로 임시 DB를 넣는다.
    """
    global _db
    if _db is None:
        with _db_lock:
            if _db is None:
                _db = Database(get_settings().db_path)
    return _db


def get_progress() -> ProgressStore:
    """생성 진행 상태 저장소(프로세스에 1개). 테스트는 override."""
    return _progress


def get_generator() -> Callable:
    """LLM 생성 함수. 테스트는 app.dependency_overrides[get_generator]로 가짜를 넣는다."""
    return llm.generate_json


_demo_cache: DemoCache | None = None
_demo_lock = threading.Lock()
# 데모 진행 단계 사이 대기. 테스트는 main._demo_sleep을 가짜로 바꿔 끼운다(D5-20).
_demo_sleep: Callable[[float], None] = time.sleep


def get_demo_cache() -> DemoCache | None:
    """DEMO_MODE=1이면 demo/cache를 첫 호출 때 한 번 읽어 둔 DemoCache, 아니면 None(폴더를 읽지 않음).

    테스트는 app.dependency_overrides[get_demo_cache]로 바꾼다. 캐시를 바꿨으면 서버를 다시 켠다.
    """
    global _demo_cache
    if not get_settings().demo_mode:
        return None
    if _demo_cache is None:
        with _demo_lock:
            if _demo_cache is None:
                cache = DemoCache(DEMO_CACHE_DIR)
                logger.info("DEMO_MODE=1, cache entries=%s, invalid=%s",
                            len(cache.entries), len(cache.invalid_files))
                _demo_cache = cache
    return _demo_cache


def get_paper_finder() -> PaperFinder:
    """논문 검색기(프로세스에 1개, 30분 캐시). 테스트는 app.dependency_overrides[get_paper_finder]로 가짜를."""
    return papers.default_finder


def get_quiz_checker() -> Callable:
    """퀴즈 정답 검산 함수(본문용 get_generator와 별개). 테스트는 app.dependency_overrides[get_quiz_checker]로."""
    return quiz_check.check_quiz


def get_learner_context(db: Database) -> tuple[LearnerProfile, list[Weakness]]:
    """학습자 블록 재료. 미리보기·생성이 이 함수 하나만 거친다. 프로필 없으면 409."""
    found = db.get_profile()
    if found is None:
        raise _error(409, "PROFILE_REQUIRED", MSG_PROFILE_REQUIRED)
    return found[0], db.list_open_weaknesses()


def effective_profile(profile: LearnerProfile, req: GenerateRequest) -> LearnerProfile:
    """6단계 D6-3: 유효 프로필 = DB 프로필 사본에 요청 level·goal을 덮어쓴 것.

    미리보기·생성이 이 함수 하나만 거친다(미리보기 == 생성). DB 프로필은 바꾸지 않는다.
    """
    return profile.model_copy(update={"level": req.level, "goal": req.goal})


def _weakness_out(weaknesses: list[Weakness]) -> list[WeaknessOut]:
    """미해결 약점 → 개념 단위 한 줄씩(D4-6). in_prompt는 학습자 블록에 들어가는 줄이면 True."""
    in_prompt = {w.id for w in prompts.select_weaknesses(weaknesses)}
    return [w.model_copy(update={"in_prompt": w.id in in_prompt})
            for w in prompts.merge_weaknesses(weaknesses)]


def _merged_line(db: Database, weakness: Weakness) -> WeaknessOut:
    """약점 행 하나 → 그 행이 속한 묶인 줄(개념 단위, in_prompt 포함). /ask·/quiz-result·PATCH 응답용."""
    lines = _weakness_out(db.list_open_weaknesses())
    for line in lines:
        if weakness.id in line.ids:
            return line
    # 해결된 개념(PATCH resolved=true) 등: 같은 key 행 전부로 묶고 in_prompt=False
    rows = db.list_weaknesses_by_key(weakness.concept_key) if weakness.concept_key else [weakness]
    merged = prompts.merge_weaknesses(rows or [weakness], include_resolved=True)
    return merged[0] if merged else WeaknessOut(**weakness.model_dump(), in_prompt=False)


def _profile_response(db: Database) -> ProfileResponse:
    found = db.get_profile()
    if found is None:
        return ProfileResponse(exists=False, profile=None, updated_at=None, weaknesses=[],
                               labels=prompts.profile_labels())
    profile, updated_at = found
    # 6단계 D6-5: 자료가 0개면 profile.level은 자리값일 수 있어 S2에 미선택(None)으로 보낸다
    last_choice = LastChoice(level=profile.level if db.has_materials() else None, goal=profile.goal)
    return ProfileResponse(exists=True, profile=profile, updated_at=updated_at,
                           weaknesses=_weakness_out(db.list_open_weaknesses()),
                           labels=prompts.profile_labels(), last_choice=last_choice)


def _load_detail(db: Database, mid: int) -> MaterialDetail:
    try:
        detail = db.get_material_detail(mid)
    except MaterialLoadError:
        logger.exception("저장된 자료를 읽지 못함 id=%s", mid)
        raise _error(500, "LOAD_FAILED", MSG_LOAD_FAILED)
    if detail is None:
        raise _error(404, "NOT_FOUND", MSG_NOT_FOUND_MATERIAL)
    return detail


# ---------------------------------------------------------------------------
# S1 프로필·약점
# ---------------------------------------------------------------------------
@app.get("/api/profile", response_model=ProfileResponse)
def get_profile(db: Database = Depends(get_db)) -> ProfileResponse:
    return _profile_response(db)


@app.put("/api/profile", response_model=ProfileResponse)
def put_profile(p: ProfileUpdate, db: Database = Depends(get_db)) -> ProfileResponse:
    """6단계 D6-8: level·goal은 선택. 빠지면(null 포함) 기존 값 유지, 처음이면 자리값."""
    db.save_profile(p)
    return _profile_response(db)


@app.patch("/api/weaknesses/{wid}", response_model=WeaknessOut)
def patch_weakness(wid: int, body: WeaknessPatch, db: Database = Depends(get_db)) -> WeaknessOut:
    """같은 개념(concept_key)의 행 전부를 함께 해결/되돌림(D4-6). 응답은 묶인 줄."""
    w = db.set_weakness_resolved(wid, body.resolved)
    if w is None:
        raise _error(404, "NOT_FOUND", MSG_NOT_FOUND_WEAKNESS)
    return _merged_line(db, w)


# ---------------------------------------------------------------------------
# S2 미리보기·생성·진행 상태
# ---------------------------------------------------------------------------
def _find_papers(req: MaterialRequest, profile: LearnerProfile,
                 finder: PaperFinder) -> PaperSearchInfo | None:
    """미리보기·생성이 이 함수 하나만 거친다. include_papers가 거짓이면 검색하지 않고 None.

    실패해도 예외 없이 status="failed" → 인용 없이 계속.
    """
    if not req.include_papers:
        return None
    try:
        return finder.find(req.topic, req.scope, profile.level)
    except Exception:  # PaperFinder.find는 예외를 내지 않지만, 가짜·버그 대비
        logger.exception("paper finder raised")
        return PaperSearchInfo(status="failed", reason="internal", message=papers.MSG_OTHER_ERROR)


def _demo_match(req: MaterialRequest, profile: LearnerProfile,
                cache: DemoCache | None) -> tuple[str, DemoCacheFile] | None:
    """미리보기·생성이 이 함수 하나로 캐시 사용 여부를 정한다(미리보기 == 생성, 설계 6.1절)."""
    if cache is None:
        return None
    return cache.match_entry(req, profile.level)


def _check_quiz(material: Material, meta: LLMMeta, checker: Callable,
                on_start: Callable[[], None] | None) -> tuple[Material, QuizCheckInfo]:
    """저장 전 퀴즈 정답 검산. 무슨 일이 있어도 생성을 막지 않는다(실패면 원래 자료 + status="failed")."""
    try:
        return checker(material, meta, on_start)
    except Exception as exc:  # check_quiz는 예외를 내지 않지만, 가짜·버그 대비
        logger.error("quiz checker raised type=%s", type(exc).__name__)
        return material, quiz_check.make_info(status="failed", reason="internal")


@app.get("/api/demo", response_model=DemoInfo)
def demo_info(cache: DemoCache | None = Depends(get_demo_cache)) -> DemoInfo:
    if cache is None:
        return DemoInfo(enabled=False, entries=[], invalid_files=[], message="")
    return cache.info(True)


@app.post("/api/prompt/preview", response_model=PromptPreviewResponse)
def preview_prompt(req: GenerateRequest, db: Database = Depends(get_db),
                   finder: PaperFinder = Depends(get_paper_finder),
                   cache: DemoCache | None = Depends(get_demo_cache)) -> PromptPreviewResponse:
    profile, weaknesses = get_learner_context(db)  # 데모여도 프로필은 필요(D5-11)
    profile = effective_profile(profile, req)  # 6단계: 요청 level·goal (생성과 같은 함수). DB 갱신 없음
    found = _demo_match(req, profile, cache)
    if found is not None:
        slug, hit = found
        return PromptPreviewResponse(
            prompt=hit.prompt_text, blocks=hit.prompt_blocks, papers=hit.papers,
            demo=demo.hit_info(slug, hit, demo.MSG_PREVIEW_HIT.format(date=hit.created_at[:10])))
    info = _find_papers(req, profile, finder)  # 생성과 같은 함수·같은 캐시(D4-10)
    built = prompts.build_prompt(req, profile, weaknesses, papers=info.papers if info else None)
    return PromptPreviewResponse(prompt=built.full_text, blocks=built.blocks, papers=info,
                                 demo=None if cache is None else demo.miss_info())


@app.post("/api/materials", response_model=CreateMaterialResponse)
def create_material(
    req: CreateMaterialRequest,
    gen: Callable = Depends(get_generator),
    db: Database = Depends(get_db),
    store: ProgressStore = Depends(get_progress),
    finder: PaperFinder = Depends(get_paper_finder),
    cache: DemoCache | None = Depends(get_demo_cache),
    checker: Callable = Depends(get_quiz_checker),
) -> CreateMaterialResponse:
    job_id = req.job_id
    if job_id:
        try:
            store.start(job_id)
        except JobConflictError:
            raise _error(409, "JOB_CONFLICT", MSG_JOB_CONFLICT)

    try:
        resp = _generate_and_save(req, gen, db, store, job_id, finder, cache, checker)
    except HTTPException as e:
        if job_id and isinstance(e.detail, dict):
            store.fail(job_id, e.detail.get("code", "ERROR"), e.detail.get("message", ""))
        raise
    except Exception:
        if job_id:
            store.fail(job_id, "INTERNAL_ERROR", MSG_INTERNAL)
        raise

    if job_id:
        store.finish(job_id, resp.id)
    return resp


def _save_demo(req: CreateMaterialRequest, slug: str, hit: DemoCacheFile, db: Database,
               store: ProgressStore, job_id: str | None) -> CreateMaterialResponse:
    """데모 캐시 자료를 새 자료 행으로 저장(LLM·OpenAlex 안 부름). 캐시 파일은 바꾸지 않는다."""
    if job_id:
        store.set_stage(job_id, "demo_cache")
    _demo_sleep(DEMO_STAGE_DELAY_SEC)
    if job_id and req.include_papers:
        store.set_papers(job_id, hit.papers.status if hit.papers else "empty",
                         demo.demo_papers_note(hit.papers))
    if job_id:
        store.set_stage(job_id, "saving")
    _demo_sleep(DEMO_STAGE_DELAY_SEC)
    meta = hit.llm.model_copy(update={"demo_cached": True})
    built = BuiltPrompt(blocks=hit.prompt_blocks, full_text=hit.prompt_text)
    try:
        # 6단계 D6-4·D6-7: 스냅샷·materials.level은 캐시 프로필, 마지막 선택은 요청 값으로 갱신
        mid, created_at = db.save_material(req, hit.profile, hit.material, meta, built,
                                           last_choice=(req.level, req.goal))
    except sqlite3.Error:
        logger.exception("데모 캐시 자료 저장 실패 slug=%s", slug)
        raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED, meta=meta)
    logger.info("material loaded from demo cache slug=%s id=%s", slug, mid)
    return CreateMaterialResponse(id=mid, saved=True, title=hit.material.title, created_at=created_at,
                                  material=hit.material, llm=meta, papers=hit.papers,
                                  demo=demo.hit_info(slug, hit, demo.MSG_CREATE_HIT))


def _generate_and_save(req: CreateMaterialRequest, gen: Callable, db: Database,
                       store: ProgressStore, job_id: str | None,
                       finder: PaperFinder | None = None,
                       cache: DemoCache | None = None,
                       checker: Callable | None = None) -> CreateMaterialResponse:
    profile, weaknesses = get_learner_context(db)  # 미리보기와 같은 함수 (프로필 없으면 409, 검색 전)
    profile = effective_profile(profile, req)  # 6단계: 미리보기와 같은 함수 (요청 level·goal)

    found = _demo_match(req, profile, cache)  # 미리보기와 같은 함수
    if found is not None:
        return _save_demo(req, found[0], found[1], db, store, job_id)

    info: PaperSearchInfo | None = None
    if req.include_papers:
        if job_id:
            store.set_stage(job_id, "searching_papers")
        info = _find_papers(req, profile, finder or papers.default_finder)  # 미리보기와 같은 함수
        if job_id and info is not None:
            store.set_papers(job_id, info.status, papers_note(info))
    paper_list = info.papers if info else []
    built = prompts.build_prompt(req, profile, weaknesses,
                                 papers=info.papers if info else None)  # 미리보기와 같은 함수

    on_progress = (lambda e: store.update(job_id, e)) if job_id else None
    try:
        material, meta = gen(built.full_text, validate=parse_material, on_progress=on_progress)
    except llm.LLMUnavailableError as e:
        cause = llm.failure_cause(e.meta)
        logger.warning("material generation failed cause=%s fallback_reason=%s secondary=%s",
                       cause, e.meta.fallback_reason, e.meta.secondary_failure_reason)
        raise _error(503, "LLM_UNAVAILABLE", MSG_BY_CAUSE[cause], cause=cause, meta=e.meta)
    except llm.LLMInvalidOutputError as e:
        logger.warning("material generation invalid output fallback_reason=%s secondary=%s",
                       e.meta.fallback_reason, e.meta.secondary_failure_reason)
        raise _error(502, "INVALID_OUTPUT", MSG_INVALID_OUTPUT, meta=e.meta, raw_output=e.raw_output)

    logger.info("material generated provider=%s model=%s retries=%s fallback=%s",
                meta.provider, meta.model, meta.retries, meta.fallback)

    # 4단계: references는 서버가 채우고(LLM 값 무시), 범위 밖 [n]은 지운다(논문 0편이면 [n] 전부)
    material, cited, removed = papers.finalize_citations(material, paper_list)
    if info is not None:
        info = info.model_copy(update={"cited": cited, "removed_citations": removed})

    # 5단계 14절: 저장 전에 검산 → 문항 번호가 저장될 때 확정된다. 본문 모델 기록(attempts 등)과 섞지 않음
    on_start = (lambda: store.set_stage(job_id, "checking_quiz")) if job_id else None
    material, check_info = _check_quiz(material, meta, checker or quiz_check.check_quiz, on_start)
    meta = meta.model_copy(update={"quiz_check": check_info})

    if job_id:
        store.set_stage(job_id, "saving")
    try:
        # 6단계 D6-4: 자료 INSERT와 profile.level·goal 갱신을 한 트랜잭션으로
        mid, created_at = db.save_material(req, profile, material, meta, built,
                                           last_choice=(req.level, req.goal))
    except sqlite3.Error:
        # 본문·프롬프트·키는 로그에 남기지 않는다
        logger.exception("자료 저장 실패 title=%r model=%s", material.title, meta.model)
        raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED, meta=meta)

    return CreateMaterialResponse(id=mid, saved=True, title=material.title, created_at=created_at,
                                  material=material, llm=meta, papers=info,
                                  demo=None if cache is None else demo.miss_info())


@app.get("/api/jobs/{job_id}", response_model=JobStatus)
def get_job(job_id: str, store: ProgressStore = Depends(get_progress)) -> JobStatus:
    st = store.get(job_id)
    if st is None:
        raise _error(404, "JOB_NOT_FOUND", MSG_JOB_NOT_FOUND)
    return st


# ---------------------------------------------------------------------------
# S3 자료 읽기 / S5 내 자료함
# ---------------------------------------------------------------------------
@app.get("/api/materials", response_model=MaterialList)
def list_materials(db: Database = Depends(get_db)) -> MaterialList:
    return MaterialList(items=db.list_materials())


@app.get("/api/materials/{mid}", response_model=MaterialDetail)
def get_material(mid: int, db: Database = Depends(get_db)) -> MaterialDetail:
    return _load_detail(db, mid)


@app.patch("/api/materials/{mid}", response_model=MaterialSummary)
def rename_material(mid: int, body: MaterialRename, db: Database = Depends(get_db)) -> MaterialSummary:
    s = db.rename_material(mid, body.title)
    if s is None:
        raise _error(404, "NOT_FOUND", MSG_NOT_FOUND_MATERIAL)
    return s


@app.delete("/api/materials/{mid}", status_code=204)
def delete_material(mid: int, db: Database = Depends(get_db)) -> Response:
    if not db.delete_material(mid):
        raise _error(404, "NOT_FOUND", MSG_NOT_FOUND_MATERIAL)
    return Response(status_code=204)


@app.get("/api/materials/{mid}/export")
def export_material(mid: int, fmt: str = "md", db: Database = Depends(get_db)) -> Response:
    if fmt != "md":  # HTML 내보내기는 2단계에서 400 (설계 D2-6)
        raise _error(400, "UNSUPPORTED_FORMAT", MSG_UNSUPPORTED_FORMAT)
    detail = _load_detail(db, mid)
    body = export.to_markdown(detail, prompts.LABELS)
    return Response(
        content=body.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": export.content_disposition(detail)},
    )


# ---------------------------------------------------------------------------
# S3 드래그 질문·쉽게 고쳐 쓰기·되돌리기 (3단계)
# ---------------------------------------------------------------------------
T = TypeVar("T")


@dataclass(frozen=True)
class ParagraphContext:
    section_index: int  # 1부터
    section_heading: str
    paragraph_index: int  # 1부터
    current_text: str  # 지금 보이는 글(활성 고침 반영)
    original_text: str  # 생성 당시 원문


def _find_paragraph(detail: MaterialDetail, pid: str) -> ParagraphContext:
    for si, sec in enumerate(detail.material.sections, start=1):
        for pi, para in enumerate(sec.paragraphs, start=1):
            if para.id == pid:
                edit = detail.edits.get(pid)
                original = edit.original_text if edit else para.text
                return ParagraphContext(si, sec.heading, pi, para.text, original)
    raise _error(404, "PARAGRAPH_NOT_FOUND", MSG_PARAGRAPH_NOT_FOUND)


def _learner_for(detail: MaterialDetail) -> LearnerProfile:
    """/ask·/rewrite의 학습자 = 자료 생성 당시 프로필 스냅샷 (D3-5). 그래서 409 PROFILE_REQUIRED 없음.

    6단계 D6-6: 수준은 materials.level 칸을 기준으로 한다(예전 자료는 스냅샷과 같은 값).
    """
    return detail.profile.model_copy(update={"level": detail.level})


def _run_job(kind: str, job_id: str | None, store: ProgressStore,
             work: Callable[[], tuple[T, int]]) -> T:
    """진행 상태 start → work() → finish/fail. create_material()과 같은 모양.

    work()는 (응답, material_id)를 돌려준다.
    """
    if job_id:
        try:
            store.start(job_id, kind=kind)
        except JobConflictError:
            raise _error(409, "JOB_CONFLICT", MSG_JOB_CONFLICT)
    try:
        resp, mid = work()
    except HTTPException as e:
        if job_id and isinstance(e.detail, dict):
            store.fail(job_id, e.detail.get("code", "ERROR"), e.detail.get("message", ""))
        raise
    except Exception:
        if job_id:
            store.fail(job_id, "INTERNAL_ERROR", MSG_INTERNAL_QA)
        raise
    if job_id:
        store.finish(job_id, mid)
    return resp


def _call_llm(gen: Callable, prompt: str, *, validate: Callable, prefer: str, purpose: str,
              job_id: str | None, store: ProgressStore, msg_by_cause: dict[str, str],
              msg_invalid: str):
    """LLM 호출 + 실패를 503/502로 바꾸기 (/ask·/rewrite 공통)."""
    on_progress = (lambda e: store.update(job_id, e)) if job_id else None
    try:
        return gen(prompt, validate=validate, prefer=prefer, settings=settings_for(purpose),
                   on_progress=on_progress)
    except llm.LLMUnavailableError as e:
        cause = llm.failure_cause(e.meta)
        logger.warning("%s failed cause=%s fallback_reason=%s secondary=%s",
                       purpose, cause, e.meta.fallback_reason, e.meta.secondary_failure_reason)
        raise _error(503, "LLM_UNAVAILABLE", msg_by_cause[cause], cause=cause, meta=e.meta)
    except llm.LLMInvalidOutputError as e:
        logger.warning("%s invalid output fallback_reason=%s secondary=%s",
                       purpose, e.meta.fallback_reason, e.meta.secondary_failure_reason)
        raise _error(502, "INVALID_OUTPUT", msg_invalid, meta=e.meta, raw_output=e.raw_output)


@app.post("/api/materials/{mid}/ask", response_model=AskResponse)
def ask_question(
    mid: int,
    req: AskRequest,
    gen: Callable = Depends(get_generator),
    db: Database = Depends(get_db),
    store: ProgressStore = Depends(get_progress),
) -> AskResponse:
    """드래그 질문: Groq 우선(10초) → 실패면 Gemini 1회. 성공하면 질문+약점을 한 트랜잭션으로 저장."""

    def work() -> tuple[AskResponse, int]:
        detail = _load_detail(db, mid)
        ctx = _find_paragraph(detail, req.paragraph_id)
        terms = [t.term for t in detail.material.terms]
        built = prompts.build_ask_prompt(req.tag, req.selected_text, ctx, detail.topic, terms,
                                         _learner_for(detail))
        out, meta = _call_llm(gen, built.full_text, validate=parse_ask_answer, prefer="groq",
                              purpose="ask", job_id=req.job_id, store=store,
                              msg_by_cause=MSG_ASK_BY_CAUSE, msg_invalid=MSG_INVALID_OUTPUT)
        logger.info("ask answered material=%s pid=%s provider=%s fallback=%s elapsed_ms=%s",
                    mid, req.paragraph_id, meta.provider, meta.fallback, meta.elapsed_ms)
        concept, key = concepts.resolve_concept(req.tag, req.selected_text, out.concept, terms,
                                                ctx.section_heading)
        if req.job_id:
            store.set_stage(req.job_id, "saving")
        try:
            record, weakness, status = db.add_question(
                mid, req.paragraph_id, req.selected_text, req.tag, out.answer, concept, key,
                meta, built.full_text)
        except sqlite3.Error:
            logger.exception("질문 저장 실패 material=%s pid=%s", mid, req.paragraph_id)
            raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_ASK, meta=meta)
        return AskResponse(question=record, weakness=_merged_line(db, weakness),
                           weakness_status=status, llm=meta), mid

    return _run_job("ask", req.job_id, store, work)


@app.post("/api/materials/{mid}/rewrite", response_model=RewriteResponse)
def rewrite_paragraph(
    mid: int,
    req: RewriteRequest,
    gen: Callable = Depends(get_generator),
    db: Database = Depends(get_db),
    store: ProgressStore = Depends(get_progress),
) -> RewriteResponse:
    """더 쉽게: Gemini 우선(2·4·8초 재시도) → Groq 대체. 지금 글을 고치고, 사실 기준은 처음 원문."""

    def work() -> tuple[RewriteResponse, int]:
        detail = _load_detail(db, mid)
        ctx = _find_paragraph(detail, req.paragraph_id)
        terms = [t.term for t in detail.material.terms]
        built = prompts.build_rewrite_prompt(req.selected_text, ctx, detail.topic, terms,
                                             _learner_for(detail))
        out, meta = _call_llm(gen, built.full_text,
                              validate=make_rewrite_validator(ctx.original_text, ctx.current_text),
                              prefer="gemini", purpose="rewrite", job_id=req.job_id, store=store,
                              msg_by_cause=MSG_REWRITE_BY_CAUSE, msg_invalid=MSG_REWRITE_INVALID)
        logger.info("rewrite done material=%s pid=%s provider=%s retries=%s fallback=%s",
                    mid, req.paragraph_id, meta.provider, meta.retries, meta.fallback)
        if req.job_id:
            store.set_stage(req.job_id, "saving")
        try:
            # 7단계: 고침 INSERT와 형광펜 다시 찾기를 한 트랜잭션으로 (D7-10)
            saved = db.save_paragraph_edit(mid, req.paragraph_id, ctx.current_text, out.text,
                                           req.selected_text, meta, built.full_text,
                                           original_text=ctx.original_text, kind="easier")
        except sqlite3.Error:
            logger.exception("고친 문단 저장 실패 material=%s pid=%s", mid, req.paragraph_id)
            raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_REWRITE, meta=meta)
        return RewriteResponse(paragraph_id=req.paragraph_id, text=out.text,
                               original_text=ctx.original_text, previous_text=ctx.current_text,
                               edit=saved.edit, llm=meta, highlights=saved.highlights,
                               highlights_removed=saved.highlights_removed), mid

    return _run_job("rewrite", req.job_id, store, work)


@app.post("/api/materials/{mid}/revert", response_model=RevertResponse)
def revert_paragraph(mid: int, req: RevertRequest, db: Database = Depends(get_db)) -> RevertResponse:
    """되돌리기: 그 문단의 활성 고침 전부 reverted_at 표시(행은 남김). 고친 적 없으면 0 (멱등)."""
    detail = _load_detail(db, mid)
    ctx = _find_paragraph(detail, req.paragraph_id)
    try:
        # 7단계: 형광펜을 지금 글 → 처음 원문으로 같은 트랜잭션에서 다시 찾는다
        res = db.revert_paragraph_full(mid, req.paragraph_id, current_text=ctx.current_text,
                                       original_text=ctx.original_text)
    except sqlite3.Error:
        logger.exception("되돌리기 실패 material=%s pid=%s", mid, req.paragraph_id)
        raise _error(500, "SAVE_FAILED", MSG_REVERT_FAILED)
    return RevertResponse(paragraph_id=req.paragraph_id, text=ctx.original_text, reverted_count=res.n,
                          highlights=res.highlights, highlights_removed=res.highlights_removed)


# ---------------------------------------------------------------------------
# 7단계: 북마크·형광펜·용어 뜻 반영·직접 편집·재구성 (7단계 설계 3절)
# ---------------------------------------------------------------------------
@app.put("/api/materials/{mid}/bookmark", response_model=BookmarkResponse)
def set_bookmark(mid: int, body: BookmarkRequest, db: Database = Depends(get_db)) -> BookmarkResponse:
    """북마크 켜기/끄기(멱등). updated_at·목록 순서는 바꾸지 않는다(D7-15·D7-18)."""
    try:
        found = db.set_bookmark(mid, body.bookmarked)
    except sqlite3.Error:
        logger.exception("북마크 저장 실패 material=%s", mid)
        raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_BOOKMARK)
    if not found:
        raise _error(404, "NOT_FOUND", MSG_NOT_FOUND_MATERIAL)
    return BookmarkResponse(id=mid, bookmarked=body.bookmarked)


@app.post("/api/materials/{mid}/highlights", response_model=HighlightCreateResponse, status_code=201)
def add_highlight(mid: int, req: HighlightCreate, db: Database = Depends(get_db)) -> HighlightCreateResponse:
    """형광펜 칠하기: 지금 문단 글에서 글을 찾아(start는 힌트) 겹치는 형광펜과 합쳐 저장 (D7-7·D7-9)."""
    detail = _load_detail(db, mid)
    ctx = _find_paragraph(detail, req.paragraph_id)
    try:
        record, items, merged = db.add_highlight(mid, req.paragraph_id, ctx.current_text, req.text, req.start)
    except HighlightStale:
        raise _error(409, "HIGHLIGHT_STALE", MSG_HIGHLIGHT_STALE)
    except sqlite3.Error:
        logger.exception("형광펜 저장 실패 material=%s pid=%s", mid, req.paragraph_id)
        raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_HIGHLIGHT)
    return HighlightCreateResponse(highlight=record, paragraph_id=req.paragraph_id, highlights=items,
                                   merged=merged)


@app.delete("/api/materials/{mid}/highlights/{hid}", status_code=204)
def delete_highlight(mid: int, hid: int, db: Database = Depends(get_db)) -> Response:
    try:
        found = db.delete_highlight(mid, hid)
    except sqlite3.Error:
        logger.exception("형광펜 지우기 실패 material=%s hid=%s", mid, hid)
        raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_HIGHLIGHT)
    if not found:
        raise _error(404, "NOT_FOUND", MSG_NOT_FOUND_HIGHLIGHT)
    return Response(status_code=204)


@app.post("/api/materials/{mid}/apply-term", response_model=ApplyTermResponse)
def apply_term(
    mid: int,
    req: ApplyTermRequest,
    gen: Callable = Depends(get_generator),
    db: Database = Depends(get_db),
    store: ProgressStore = Depends(get_progress),
) -> ApplyTermResponse:
    """용어 뜻 답 카드 → 본문 문단에 반영. "더 쉽게"와 같은 LLM 규칙(Gemini 2·4·8초 → Groq, 30초).

    약점은 기록하지 않는다. 고침은 kind="term", question_id와 함께 저장(D7-20~D7-25).
    """

    def work() -> tuple[ApplyTermResponse, int]:
        detail = _load_detail(db, mid)
        q = db.get_question(mid, req.question_id)
        if q is None:
            raise _error(404, "QUESTION_NOT_FOUND", MSG_QUESTION_NOT_FOUND)
        if q.tag != "term":
            raise _error(409, "QUESTION_NOT_TERM", MSG_QUESTION_NOT_TERM)
        pid = req.paragraph_id or q.paragraph_id
        ctx = _find_paragraph(detail, pid)
        terms = [t.term for t in detail.material.terms]
        built = prompts.build_term_insert_prompt(q.selected_text, q.answer, ctx, detail.topic, terms,
                                                 _learner_for(detail))
        out, meta = _call_llm(gen, built.full_text,
                              validate=make_term_insert_validator(ctx.current_text, q.selected_text),
                              prefer="gemini", purpose="rewrite", job_id=req.job_id, store=store,
                              msg_by_cause=MSG_TERM_BY_CAUSE, msg_invalid=MSG_TERM_INVALID)
        logger.info("apply-term done material=%s pid=%s question=%s provider=%s retries=%s fallback=%s",
                    mid, pid, q.id, meta.provider, meta.retries, meta.fallback)
        if req.job_id:
            store.set_stage(req.job_id, "saving")
        try:
            saved = db.save_paragraph_edit(mid, pid, ctx.current_text, out.text, q.selected_text, meta,
                                           built.full_text, original_text=ctx.original_text,
                                           kind="term", question_id=q.id)
        except sqlite3.Error:
            logger.exception("용어 뜻 반영 저장 실패 material=%s pid=%s", mid, pid)
            raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_REWRITE, meta=meta)
        return ApplyTermResponse(paragraph_id=pid, text=out.text, original_text=ctx.original_text,
                                 previous_text=ctx.current_text, edit=saved.edit, llm=meta,
                                 question_id=q.id, highlights=saved.highlights,
                                 highlights_removed=saved.highlights_removed), mid

    return _run_job("apply_term", req.job_id, store, work)


@app.post("/api/materials/{mid}/edit", response_model=ManualEditResponse)
def edit_paragraph(mid: int, req: ManualEditRequest, db: Database = Depends(get_db)) -> ManualEditResponse:
    """문단 직접 편집 (D7-26~D7-29). AI 호출·약점 기록 없음. 참고문헌에 없는 [n]은 지운다."""
    detail = _load_detail(db, mid)
    ctx = _find_paragraph(detail, req.paragraph_id)
    allowed = {r.n for r in detail.material.references}
    text, removed = papers._clean_citations(req.text, allowed)
    text = " ".join(text.split())
    if not text:  # 정리 후 빈 글(실제로는 _clean_citations가 막지만 대비)
        text, removed = req.text, 0
    if text == ctx.current_text:
        return ManualEditResponse(
            paragraph_id=req.paragraph_id, changed=False, text=ctx.current_text,
            original_text=ctx.original_text, previous_text=ctx.current_text,
            edit=detail.edits.get(req.paragraph_id), removed_citations=removed,
            highlights=[h for h in detail.highlights if h.paragraph_id == req.paragraph_id],
            highlights_removed=0)
    try:
        saved = db.save_paragraph_edit(mid, req.paragraph_id, ctx.current_text, text, "", None, None,
                                       original_text=ctx.original_text, kind="manual")
    except sqlite3.Error:
        logger.exception("직접 편집 저장 실패 material=%s pid=%s", mid, req.paragraph_id)
        raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_EDIT)
    logger.info("manual edit material=%s pid=%s removed_citations=%s", mid, req.paragraph_id, removed)
    return ManualEditResponse(
        paragraph_id=req.paragraph_id, changed=True, text=text, original_text=ctx.original_text,
        previous_text=ctx.current_text, edit=saved.edit, removed_citations=removed,
        highlights=saved.highlights, highlights_removed=saved.highlights_removed)


# 재구성 중인 자료 id (서버 메모리, D7-40). job_id와 별개로 같은 자료의 동시 재구성을 막는다.
_restructuring: set[int] = set()
_restructure_lock = threading.Lock()


def _claim_restructure(mid: int) -> None:
    with _restructure_lock:
        if mid in _restructuring:
            raise _error(409, "RESTRUCTURE_RUNNING", MSG_RESTRUCTURE_RUNNING)
        _restructuring.add(mid)


def _release_restructure(mid: int) -> None:
    with _restructure_lock:
        _restructuring.discard(mid)


@app.post("/api/materials/{mid}/restructure", response_model=RestructureResponse)
def restructure_material(
    mid: int,
    req: RestructureRequest,
    gen: Callable = Depends(get_generator),
    db: Database = Depends(get_db),
    store: ProgressStore = Depends(get_progress),
    checker: Callable = Depends(get_quiz_checker),
) -> RestructureResponse:
    """재구성 (D7-32~D7-43): 지금 본문·질문 답·직접 편집을 넣어 자료 전체를 다시 생성 →
    새 자료 INSERT + 원본 DELETE를 한 트랜잭션으로. 논문 재검색·데모 캐시 없음.

    LLM: Gemini 우선(2·4·8초 재시도) → Groq, 제한 시간 각 120초(settings_for("restructure"), Q7-2).
    """

    def work() -> tuple[RestructureResponse, int]:
        detail = _load_detail(db, mid)
        profile = _learner_for(detail)  # 원본 자료 값(스냅샷 + 자료 수준), D7-35
        weaknesses = db.list_open_weaknesses()  # 지금 미해결 약점
        try:
            rp = prompts.build_restructure_prompt(detail, profile, weaknesses)
        except prompts.RestructureInputTooLong:
            raise _error(413, "INPUT_TOO_LONG", MSG_INPUT_TOO_LONG)
        material, meta = _call_llm(gen, rp.built.full_text, validate=parse_material, prefer="gemini",
                                   purpose="restructure", job_id=req.job_id, store=store,
                                   msg_by_cause=MSG_RESTRUCTURE_BY_CAUSE,
                                   msg_invalid=MSG_RESTRUCTURE_INVALID)
        logger.info("restructure generated material=%s provider=%s model=%s retries=%s fallback=%s",
                    mid, meta.provider, meta.model, meta.retries, meta.fallback)

        # 원본 참고문헌을 그대로 쓰고, 그 번호에 없는 [n]은 지운다(D7-34, OpenAlex 호출 없음)
        material, _, removed = papers.finalize_citations(material, detail.material.references)

        on_start = (lambda: store.set_stage(req.job_id, "checking_quiz")) if req.job_id else None
        material, check_info = _check_quiz(material, meta, checker, on_start)
        meta = meta.model_copy(update={"quiz_check": check_info})

        if req.job_id:
            store.set_stage(req.job_id, "saving")
        # 사용자가 이름을 바꾼 적이 있으면 그 이름 유지, 아니면 AI가 정한 새 제목(D7-37)
        renamed = detail.title != detail.material.title
        title = detail.title if renamed else material.title
        base_req = MaterialRequest(topic=detail.topic, scope=detail.scope, length=detail.length,
                                   include_papers=detail.include_papers)
        try:
            res = db.replace_material(mid, base_req, profile, material, meta, rp.built, title=title,
                                      bookmarked=detail.bookmarked,
                                      expected_updated_at=detail.updated_at)
        except sqlite3.Error:
            logger.exception("재구성 저장 실패 material=%s model=%s", mid, meta.model)
            raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_RESTRUCTURE, meta=meta)
        logger.info("restructure saved old=%s new=%s replaced=%s changed_during=%s",
                    mid, res.new_id, res.replaced, res.changed_during)
        return RestructureResponse(
            id=res.new_id, old_id=mid, replaced=res.replaced, changed_during=res.changed_during,
            title=title, created_at=res.created_at, bookmarked=detail.bookmarked, llm=meta,
            removed_citations=removed, used_questions=rp.used_questions,
            dropped_questions=rp.dropped_questions), res.new_id

    _claim_restructure(mid)
    try:
        return _run_job("restructure", req.job_id, store, work)
    finally:
        _release_restructure(mid)


# ---------------------------------------------------------------------------
# S4 퀴즈 결과 (4단계): 문항마다 1번씩 채점·저장·오답이면 약점 기록. LLM은 부르지 않는다.
# ---------------------------------------------------------------------------
@app.post("/api/materials/{mid}/quiz-result", response_model=QuizResultResponse)
def quiz_result(mid: int, req: QuizResultRequest, db: Database = Depends(get_db)) -> QuizResultResponse:
    detail = _load_detail(db, mid)
    items = detail.material.quiz
    if req.quiz_index >= len(items):
        raise _error(404, "QUIZ_ITEM_NOT_FOUND", MSG_QUIZ_ITEM_NOT_FOUND)
    item = items[req.quiz_index]
    try:
        g = quiz.grade(item, req.answer, req.self_marked)
    except quiz.InvalidAnswer:
        raise _error(422, "INVALID_ANSWER", MSG_INVALID_ANSWER)

    base = dict(mode=req.mode, quiz_index=req.quiz_index, correct_answer=item.answer,
                source_paragraph=item.source_paragraph)
    if g.needs_confirm:  # 단답 불일치: 저장하지 않고 학습자 확인을 받는다
        return QuizResultResponse(status="needs_confirm", attempt_no=req.attempt_no,
                                  is_correct=False, **base)

    concept, key = concepts.resolve_quiz_concept(item, detail.material)
    # D5-28: "정답 확인 필요" 문항은 틀려도 결과만 저장하고 약점은 기록하지 않는다
    check = detail.llm.quiz_check
    flagged = check is not None and any(f.quiz_index == req.quiz_index for f in check.flagged)
    try:
        res = db.add_quiz_result(mid, req.attempt_no, req.mode, req.quiz_index,
                                 quiz.encode_given(req.answer, g.self_marked), g.is_correct,
                                 concept, key, record_weakness=not flagged)
    except AttemptNotFound:
        raise _error(404, "ATTEMPT_NOT_FOUND", MSG_ATTEMPT_NOT_FOUND)
    except AttemptModeMismatch:
        raise _error(409, "ATTEMPT_MODE_MISMATCH", MSG_ATTEMPT_MODE_MISMATCH)
    except sqlite3.Error:
        logger.exception("퀴즈 결과 저장 실패 material=%s quiz_index=%s", mid, req.quiz_index)
        raise _error(500, "SAVE_FAILED", MSG_SAVE_FAILED_QUIZ)

    logger.info("quiz result material=%s attempt=%s index=%s correct=%s already=%s",
                mid, res.attempt_no, req.quiz_index, res.record.is_correct, res.already)
    return QuizResultResponse(
        status="already_answered" if res.already else "saved",
        attempt_no=res.attempt_no, is_correct=res.record.is_correct, result=res.record,
        weakness=_merged_line(db, res.weakness) if res.weakness else None,
        weakness_status=res.weakness_status, attempt=res.attempt,
        review_indices=res.review_indices,
        weakness_skipped=flagged and not res.record.is_correct and res.record.weakness_id is None,
        **base,
    )


# ---------------------------------------------------------------------------
# 정적 파일: API 라우트 등록 "뒤에" 마운트해야 /api/...가 가려지지 않는다.
# ---------------------------------------------------------------------------
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
else:
    logger.warning("static 폴더가 없어 화면 파일을 제공하지 않습니다: %s", STATIC_DIR)
