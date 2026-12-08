"""생성 진행 상태 저장소 (2단계 설계 2.6, 5.1, 5.3절 + 3단계 2.5절 kind).

POST /api/materials(3단계: /ask, /rewrite도) 요청 스레드가 llm.generate_json(on_progress=...)으로 상태를 쓰고,
GET /api/jobs/{job_id} 폴링 스레드가 읽는다 → threading.Lock으로 보호한다.
메모리에만 있으므로 서버를 다시 켜면 사라진다(uvicorn 단일 프로세스 전제, --workers 금지).
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Literal

from app.config import PROGRESS_TTL_SEC
from app.schemas import JobStatus, ProgressEvent

PROVIDER_NAMES = {"gemini": "Gemini", "groq": "Groq"}

# fallback_reason 뒷부분 → 문장 (static/app.js describeReason()과 같은 표현).
# {who}는 제공자 이름, {retries}는 재시도 횟수로 바뀐다.
REASON_TEXT: dict[str, str] = {
    "unavailable_after_retries": "{who}가 혼잡해 {retries}회 다시 시도했지만 실패했어요",
    "unavailable": "{who}가 혼잡하거나 연결되지 않았어요",
    "rate_limited": "{who} 사용 한도를 넘었어요(429)",
    "auth_error": "{who} API 키가 맞지 않아요",
    "bad_request": "{who}가 요청 형식을 거절했어요(400)",
    "model_not_found": "{who} 모델 이름을 찾을 수 없어요(404). .env의 모델명을 확인해 주세요",
    "timeout": "{who}가 제시간에 답하지 않았어요",
    "invalid_output": "{who}의 답이 정해진 JSON 형식에 맞지 않았어요",
    "no_key": "{who} API 키가 설정되어 있지 않아요",
}

MSG_STARTING = "생성을 준비하고 있어요"
MSG_SAVING = "만든 자료를 저장하고 있어요"
MSG_DONE = "다 만들었어요"

# 3단계: 용도(kind)별 문구 (3단계 설계 2.5절). material은 위 2단계 문구 그대로.
KIND_TEXT: dict[str, dict[str, str]] = {
    "material": {"starting": MSG_STARTING, "calling": "{who}({model})로 본문을 만들고 있어요",
                 "saving": MSG_SAVING, "done": MSG_DONE,
                 "searching_papers": "관련 논문을 찾고 있어요 (OpenAlex)",  # 4단계
                 "checking_quiz": "퀴즈 정답을 다시 풀어 확인하고 있어요",  # 5단계
                 "demo_cache": "데모 모드: 미리 만든 자료를 불러오고 있어요"},  # 5단계
    "ask": {"starting": "질문을 보내고 있어요", "calling": "{who}({model})로 답을 만들고 있어요",
            "saving": "질문 기록을 저장하고 있어요", "done": "답했어요"},
    "rewrite": {"starting": "고쳐 쓸 준비를 하고 있어요",
                "calling": "{who}({model})로 문단을 쉽게 고쳐 쓰고 있어요",
                "saving": "고친 문단을 저장하고 있어요", "done": "고쳐 썼어요"},
    # 7단계 (7단계 설계 8절)
    "apply_term": {"starting": "용어 뜻을 넣을 준비를 하고 있어요",
                   "calling": "{who}({model})로 문단에 용어 뜻을 넣고 있어요",
                   "saving": "고친 문단을 저장하고 있어요", "done": "용어 뜻을 넣었어요"},
    "restructure": {"starting": "재구성을 준비하고 있어요",
                    "calling": "{who}({model})로 자료를 다시 짜고 있어요",
                    "checking_quiz": "퀴즈 정답을 다시 풀어 확인하고 있어요",
                    "saving": "새 자료를 저장하고 예전 자료를 지우고 있어요", "done": "재구성했어요"},
}


def _kind_text(kind: str, stage: str) -> str:
    texts = KIND_TEXT.get(kind, KIND_TEXT["material"])
    return texts.get(stage) or KIND_TEXT["material"][stage]


class JobConflictError(Exception):
    """같은 job_id가 이미 진행 중."""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _who(provider: str | None) -> str:
    return PROVIDER_NAMES.get(provider or "", provider or "AI")


def _fmt_sec(sec: float) -> str:
    return str(int(sec)) if float(sec).is_integer() else f"{sec:g}"


def reason_text(reason: str | None, retries: int) -> str:
    """'gemini_timeout' → 'Gemini가 제시간에 답하지 않았어요'."""
    if not reason:
        return ""
    provider, _, kind = reason.partition("_")
    who = _who(provider)
    template = REASON_TEXT.get(kind)
    if template:
        return template.format(who=who, retries=retries)
    if kind.startswith("error_") and kind[6:].isdigit():
        return f"{who}에서 오류가 났어요(HTTP {kind[6:]})"
    return f"{who}: {kind}"


def describe(status: JobStatus) -> str:
    """JobStatus → 화면에 보일 한 줄 (설계 2.6절 표)."""
    who = _who(status.provider)
    if status.stage == "starting":
        return _kind_text(status.kind, "starting")
    if status.stage == "searching_papers":
        return _kind_text(status.kind, "searching_papers")
    if status.stage == "demo_cache":
        return _kind_text(status.kind, "demo_cache")
    if status.stage == "checking_quiz":
        return _kind_text(status.kind, "checking_quiz")
    if status.stage == "calling":
        if status.fallback:
            return f"대체 모델({who} · {status.model})로 만들고 있어요"
        if status.attempt <= 1:
            return _kind_text(status.kind, "calling").format(who=who, model=status.model)
        return f"{who}에 다시 요청했어요 (재시도 {status.attempt - 1}/{status.max_retries})"
    if status.stage == "waiting_retry":
        return (f"{who}가 혼잡해서 다시 시도 중 ({status.retry_no}/{status.max_retries})"
                f" · {_fmt_sec(status.wait_sec)}초 후")
    if status.stage == "fallback":
        msg = f"대체 모델({who} · {status.model})로 넘어가요"
        why = reason_text(status.fallback_reason, status.max_retries)
        return f"{msg} · 이유: {why}" if why else msg
    if status.stage == "saving":
        return _kind_text(status.kind, "saving")
    if status.stage == "done":
        return _kind_text(status.kind, "done")
    return status.message  # failed: fail()에 넘긴 문장 그대로


class ProgressStore:
    """작업 id별 진행 상태 (메모리 dict + Lock)."""

    def __init__(self, clock_ms: Callable[[], int] = _now_ms, ttl_sec: float = PROGRESS_TTL_SEC):
        self._clock_ms = clock_ms
        self._ttl_ms = int(ttl_sec * 1000)
        self._lock = threading.Lock()
        self._jobs: dict[str, JobStatus] = {}
        self._history: dict[str, list[JobStatus]] = {}

    # -- 내부 -----------------------------------------------------------------
    def _save(self, status: JobStatus) -> None:
        """잠금 안에서 호출. 현재 상태 갱신 + 기록에 사본 추가."""
        self._jobs[status.job_id] = status
        self._history.setdefault(status.job_id, []).append(status.model_copy(deep=True))

    def _cleanup(self, now_ms: int) -> None:
        old = [jid for jid, st in self._jobs.items()
               if st.state != "running" and now_ms - st.updated_at_ms > self._ttl_ms]
        for jid in old:
            self._jobs.pop(jid, None)
            self._history.pop(jid, None)

    # -- 공개 -----------------------------------------------------------------
    def start(self, job_id: str, now_ms: int | None = None, *,
              kind: Literal["material", "ask", "rewrite", "apply_term", "restructure"] = "material"
              ) -> None:
        now = self._clock_ms() if now_ms is None else now_ms
        with self._lock:
            self._cleanup(now)
            cur = self._jobs.get(job_id)
            if cur is not None and cur.state == "running":
                raise JobConflictError(job_id)
            self._history.pop(job_id, None)  # 끝난 같은 id를 다시 쓰면 새 기록
            st = JobStatus(job_id=job_id, kind=kind, started_at_ms=now, updated_at_ms=now)
            st.message = describe(st)
            self._save(st)

    def update(self, job_id: str, event: ProgressEvent) -> None:
        now = self._clock_ms()
        with self._lock:
            cur = self._jobs.get(job_id)
            if cur is None or cur.state != "running":
                return
            st = cur.model_copy(update={
                "stage": event.stage,
                "provider": event.provider,
                "model": event.model,
                "attempt": event.attempt,
                "retry_no": event.retry_no,
                "max_retries": event.max_retries,
                "wait_sec": event.wait_sec,
                "wait_until_ms": (now + int(event.wait_sec * 1000)
                                  if event.stage == "waiting_retry" else None),
                "fallback": cur.fallback or event.is_fallback or event.stage == "fallback",
                "fallback_reason": event.reason if event.stage == "fallback" else cur.fallback_reason,
                "updated_at_ms": now,
            })
            st.message = describe(st)
            self._save(st)

    def set_stage(self, job_id: str,
                  stage: Literal["saving", "searching_papers", "demo_cache", "checking_quiz"]) -> None:
        now = self._clock_ms()
        with self._lock:
            cur = self._jobs.get(job_id)
            if cur is None or cur.state != "running":
                return
            st = cur.model_copy(update={"stage": stage, "wait_until_ms": None, "updated_at_ms": now})
            st.message = describe(st)
            self._save(st)

    def set_papers(self, job_id: str, status: str, note: str) -> None:
        """4단계: 논문 검색 결과 기록. papers_status·papers_note는 다음 단계에서도 남고, message는 note로."""
        now = self._clock_ms()
        with self._lock:
            cur = self._jobs.get(job_id)
            if cur is None or cur.state != "running":
                return
            st = cur.model_copy(update={"papers_status": status, "papers_note": note,
                                        "message": note, "updated_at_ms": now})
            self._save(st)

    def finish(self, job_id: str, material_id: int) -> None:
        now = self._clock_ms()
        with self._lock:
            cur = self._jobs.get(job_id)
            if cur is None:
                return
            st = cur.model_copy(update={"state": "done", "stage": "done", "material_id": material_id,
                                        "wait_until_ms": None, "updated_at_ms": now,
                                        "message": _kind_text(cur.kind, "done")})
            self._save(st)

    def fail(self, job_id: str, code: str, message: str) -> None:
        now = self._clock_ms()
        with self._lock:
            cur = self._jobs.get(job_id)
            if cur is None:
                return
            st = cur.model_copy(update={"state": "failed", "stage": "failed", "error_code": code,
                                        "wait_until_ms": None, "updated_at_ms": now,
                                        "message": message})
            self._save(st)

    def get(self, job_id: str) -> JobStatus | None:
        with self._lock:
            st = self._jobs.get(job_id)
            return st.model_copy(deep=True) if st else None

    def history(self, job_id: str) -> list[JobStatus]:
        with self._lock:
            return [s.model_copy(deep=True) for s in self._history.get(job_id, [])]
