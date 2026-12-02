"""LLM 호출: Gemini(503 등은 2·4·8초 재시도) → Groq 대체 (설계 5.3~5.5, 6.1절).

- 공식 SDK 없이 httpx REST로 부른다.
- 키는 헤더로만 보낸다(URL·로그·오류 메시지에 넣지 않음).
- 결과 검증은 호출자가 넘긴 validate 콜백(예: schemas.parse_material)으로 한다.
- 테스트는 http(httpx.Client + MockTransport), sleep(가짜 함수), settings를 주입한다.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Literal, TypeVar

import httpx

from app.config import Settings, get_settings
from app.schemas import FailureCause, LLMAttempt, LLMMeta, ProgressEvent

logger = logging.getLogger("app.llm")

T = TypeVar("T")
Provider = Literal["gemini", "groq"]

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

RETRYABLE_STATUS = {500, 502, 503, 504}
MESSAGE_MAX = 200
RAW_OUTPUT_MAX = 2000


# ---------------------------------------------------------------------------
# 예외
# ---------------------------------------------------------------------------
class ProviderError(Exception):
    """한 제공자 1회 호출 실패."""

    def __init__(self, status_code: int | None, outcome: str, message: str, body: str = "",
                 raw: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.outcome = outcome  # retryable_error | fatal_error | timeout | invalid_output
        self.message = message
        self.body = body  # 오류 응답 본문 일부(400의 API_KEY_INVALID 판별용)
        self.raw = raw  # invalid_output일 때 모델이 만든 원문(Groq failed_generation 등)


class LLMUnavailableError(Exception):
    def __init__(self, meta: LLMMeta):
        super().__init__("LLM unavailable")
        self.meta = meta


class LLMInvalidOutputError(Exception):
    def __init__(self, meta: LLMMeta, raw_output: str):
        super().__init__("LLM invalid output")
        self.meta = meta
        self.raw_output = raw_output


class ProviderReply(str):
    """성공 응답 텍스트. finish_reason(잘림 등)을 함께 들고 다닌다."""

    finish_reason: str | None = None


# ---------------------------------------------------------------------------
# 도우미
# ---------------------------------------------------------------------------
def _classify(status_code: int | None, exc: Exception | None) -> Literal["retryable_error", "fatal_error", "timeout"]:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if exc is not None:  # 연결 실패 등 타임아웃 아닌 전송 오류
        return "retryable_error"
    if status_code in RETRYABLE_STATUS:
        return "retryable_error"
    return "fatal_error"


def _scrub(text: str, settings: Settings) -> str:
    """혹시 모를 키 노출 방지 + 길이 제한."""
    for key in (settings.gemini_api_key, settings.groq_api_key):
        if key:
            text = text.replace(key, "***")
    text = " ".join(text.split())
    return text[:MESSAGE_MAX]


def _error_message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            parts = [str(err.get("status") or err.get("type") or ""), str(err.get("message") or "")]
            return " ".join(p for p in parts if p).strip() or resp.text
        if isinstance(err, str):
            return err
    except ValueError:
        pass
    return resp.text


def _json_validate_failed(resp: httpx.Response) -> str | None:
    """Groq JSON 모드에서 모델이 JSON을 못 만든 400인지 확인.

    맞으면 failed_generation(모델이 만든 원문, 없으면 "")을, 아니면 None을 돌려준다.
    예상 본문: {"error": {"code": "json_validate_failed", "failed_generation": "...", ...}}
    (2단계 설계 6.3절. 실제 Groq 응답으로는 아직 확인하지 못함)
    """
    if resp.status_code != 400:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict) or err.get("code") != "json_validate_failed":
        return None
    gen = err.get("failed_generation")
    return gen if isinstance(gen, str) else ""


def _post(http: httpx.Client, url: str, *, headers: dict, json: dict, timeout: float,
          settings: Settings) -> dict:
    try:
        resp = http.post(url, headers=headers, json=json, timeout=timeout)
    except httpx.HTTPError as exc:
        outcome = _classify(None, exc)
        raise ProviderError(None, outcome, _scrub(f"{type(exc).__name__}: {exc}", settings)) from None
    failed_generation = _json_validate_failed(resp)
    if failed_generation is not None:
        # 상태는 400이지만 원인은 형식 오류 → invalid_output (요청 거절 bad_request 아님)
        raise ProviderError(
            resp.status_code, "invalid_output", _scrub(_error_message(resp), settings),
            body=resp.text[:2000], raw=failed_generation[:RAW_OUTPUT_MAX],
        )
    if resp.status_code != 200:
        outcome = _classify(resp.status_code, None)
        raise ProviderError(
            resp.status_code, outcome, _scrub(_error_message(resp), settings),
            body=resp.text[:2000],
        )
    try:
        return resp.json()
    except ValueError:
        raise ProviderError(200, "invalid_output", "응답 본문이 JSON이 아님") from None


# ---------------------------------------------------------------------------
# 제공자별 호출
# ---------------------------------------------------------------------------
def _call_gemini(http: httpx.Client, settings: Settings, prompt: str) -> str:
    generation_config: dict = {
        "responseMimeType": "application/json",
        "temperature": settings.temperature,
        "maxOutputTokens": settings.gemini_max_output_tokens,
    }
    if settings.gemini_thinking_level:  # 빈 값이면 생략 → 모델 기본 thinking
        generation_config["thinkingConfig"] = {"thinkingLevel": settings.gemini_thinking_level}
    data = _post(
        http,
        GEMINI_URL.format(model=settings.gemini_model),
        headers={"x-goog-api-key": settings.gemini_api_key, "Content-Type": "application/json"},
        json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        },
        timeout=settings.gemini_timeout_sec,
        settings=settings,
    )
    candidates = data.get("candidates") or []
    if not candidates:
        block = (data.get("promptFeedback") or {}).get("blockReason")
        raise ProviderError(200, "invalid_output", f"후보 없음(blockReason={block})")
    cand = candidates[0] or {}
    finish = cand.get("finishReason")
    parts = ((cand.get("content") or {}).get("parts")) or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    if not text.strip():
        raise ProviderError(200, "invalid_output", f"빈 응답(finishReason={finish})")
    reply = ProviderReply(text)
    reply.finish_reason = finish
    return reply


def _call_groq(http: httpx.Client, settings: Settings, prompt: str) -> str:
    body: dict = {
        "model": settings.groq_model,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "temperature": settings.temperature,
        "max_tokens": settings.groq_max_tokens,
    }
    if settings.groq_reasoning_effort:  # 3단계 /ask만 "low". 빈 값이면 생략(본문 생성 불변)
        body["reasoning_effort"] = settings.groq_reasoning_effort
    data = _post(
        http,
        GROQ_URL,
        headers={"Authorization": f"Bearer {settings.groq_api_key}", "Content-Type": "application/json"},
        json=body,
        timeout=settings.groq_timeout_sec,
        settings=settings,
    )
    try:
        choice = data["choices"][0]
        text = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise ProviderError(200, "invalid_output", "choices[0].message.content 없음") from None
    if not text.strip():
        raise ProviderError(200, "invalid_output", f"빈 응답(finish_reason={choice.get('finish_reason')})")
    reply = ProviderReply(text)
    reply.finish_reason = choice.get("finish_reason")
    return reply


_CALLERS: dict[str, Callable[[httpx.Client, Settings, str], str]] = {
    "gemini": _call_gemini,
    "groq": _call_groq,
}


def _model_of(provider: str, settings: Settings) -> str:
    return settings.gemini_model if provider == "gemini" else settings.groq_model


def _key_of(provider: str, settings: Settings) -> str:
    return settings.gemini_api_key if provider == "gemini" else settings.groq_api_key


def _reason(provider: str, err: ProviderError, retried: bool) -> str:
    """제공자 실패 사유 (1단계 설계 6.1절 표 + 2단계 6.3절).

    retried: 재시도(2·4·8초)를 거친 뒤 실패했는지. 재시도가 없던 경로(prefer="groq"의 Groq,
    대체 제공자)의 5xx·연결 실패는 "_unavailable", 재시도 후면 "_unavailable_after_retries".
    """
    if err.outcome == "timeout":
        return f"{provider}_timeout"
    if err.outcome == "invalid_output":
        return f"{provider}_invalid_output"
    if err.outcome == "retryable_error":
        return f"{provider}_unavailable_after_retries" if retried else f"{provider}_unavailable"
    code = err.status_code
    if code == 429:
        return f"{provider}_rate_limited"
    if code in (401, 403):
        return f"{provider}_auth_error"
    if code == 400:
        body = err.body + " " + err.message
        if "API_KEY_INVALID" in body or "PERMISSION_DENIED" in body or "invalid_api_key" in body:
            return f"{provider}_auth_error"
        return f"{provider}_bad_request"
    if code == 404:
        return f"{provider}_model_not_found"
    return f"{provider}_error_{code}"


# ---------------------------------------------------------------------------
# 공개 함수
# ---------------------------------------------------------------------------
def generate_json(
    prompt: str,
    validate: Callable[[str], T],
    *,
    settings: Settings | None = None,
    http: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    prefer: Provider = "gemini",
    on_progress: Callable[[ProgressEvent], None] | None = None,
    allow_fallback: bool = True,
) -> tuple[T, LLMMeta]:
    """prompt를 LLM에 보내 validate(text)를 통과한 결과와 LLMMeta를 돌려준다.

    prefer="gemini" (본문 생성): Gemini → 503/5xx/연결 실패면 2·4·8초 재시도 → Groq 1회.
    prefer="groq"   (3단계 /ask): Groq 1회 → 실패면 Gemini 1회 (재시도 없음).
    on_progress: 호출 직전(calling)·재시도 대기 직전(waiting_retry)·대체 전환 직전(fallback)에
                 ProgressEvent를 받는 콜백. 콜백 예외는 경고 로그만 남기고 무시한다.
    allow_fallback=False (4단계 검색어 변환): 우선 제공자만 쓰고, 실패하면 대체 없이 바로 예외.
                 meta.fallback=False, fallback_reason에 우선 제공자 실패 사유. 기본 True = 1~3단계 동작.
    실패: LLMUnavailableError(호출 불가) / LLMInvalidOutputError(마지막 응답 검증 실패).
    """
    settings = settings or get_settings()
    own_client = http is None
    if own_client:
        http = httpx.Client()

    started = time.monotonic()
    meta = LLMMeta()
    primary: Provider = prefer
    secondary: Provider = "groq" if prefer == "gemini" else "gemini"
    # 재시도 간격은 Gemini 우선 경로에서만 적용
    delays: tuple[float, ...] = tuple(settings.retry_delays) if primary == "gemini" else ()

    def record(provider: str, status: int | None, outcome: str, message: str, wait: float) -> None:
        meta.attempts.append(LLMAttempt(
            provider=provider, model=_model_of(provider, settings), status_code=status,
            outcome=outcome, message=message, wait_before_sec=wait,
        ))
        logger.info("LLM attempt provider=%s model=%s status=%s outcome=%s wait=%ss",
                    provider, _model_of(provider, settings), status, outcome, wait)

    def finish() -> None:
        meta.elapsed_ms = int((time.monotonic() - started) * 1000)

    max_retries = len(settings.retry_delays)

    def emit(stage: str, provider: str, **kw) -> None:
        if on_progress is None:
            return
        try:
            on_progress(ProgressEvent(stage=stage, provider=provider,
                                      model=_model_of(provider, settings),
                                      max_retries=max_retries, **kw))
        except Exception:  # 진행 표시 오류로 생성이 실패하면 안 됨
            logger.warning("on_progress 콜백 오류 (무시하고 계속) stage=%s", stage, exc_info=True)

    def try_once(provider: str, wait: float) -> tuple[str, object | None, ProviderError | None, str | None]:
        """1회 호출 + 검증. 반환: (상태, 검증결과, 오류, 원문). 상태는 ok|error|invalid."""
        try:
            text = _CALLERS[provider](http, settings, prompt)
        except ProviderError as err:
            record(provider, err.status_code, err.outcome, err.message, wait)
            return ("invalid" if err.outcome == "invalid_output" else "error"), None, err, err.raw
        try:
            result = validate(text)
        except Exception as exc:  # json 파싱 오류 / pydantic ValidationError
            fin = getattr(text, "finish_reason", None)
            msg = f"검증 실패(finishReason={fin}): {type(exc).__name__}: {exc}"
            record(provider, 200, "invalid_output", _scrub(msg, settings), wait)
            return "invalid", None, ProviderError(200, "invalid_output", msg), text
        record(provider, 200, "ok", "", wait)
        return "ok", result, None, text

    try:
        last_raw: str | None = None
        last_state = "error"

        # ---- 1) 우선 제공자 ----
        if not _key_of(primary, settings):
            record(primary, None, "skipped", "API 키 없음", 0)
            meta.fallback_reason = f"{primary}_no_key"
        else:
            wait = 0.0
            for attempt_no in range(len(delays) + 1):
                if attempt_no > 0:
                    wait = delays[attempt_no - 1]
                    emit("waiting_retry", primary, attempt=attempt_no,
                         retry_no=attempt_no, wait_sec=wait)
                    sleep(wait)
                    meta.retries += 1
                emit("calling", primary, attempt=attempt_no + 1)
                state, result, err, raw = try_once(primary, wait)
                if state == "ok":
                    meta.provider, meta.model = primary, _model_of(primary, settings)
                    finish()
                    return result, meta  # type: ignore[return-value]
                last_state, last_raw = state, raw
                if err.outcome == "retryable_error" and attempt_no < len(delays):
                    continue
                meta.fallback_reason = _reason(primary, err, retried=attempt_no > 0)
                break

        if not allow_fallback:  # 4단계 D4-13: 대체 없이 바로 실패
            finish()
            if last_state == "invalid":
                raise LLMInvalidOutputError(meta, (last_raw or "")[:RAW_OUTPUT_MAX])
            raise LLMUnavailableError(meta)

        # ---- 2) 대체 제공자 (재시도 없음) ----
        meta.fallback = True
        emit("fallback", secondary, is_fallback=True, reason=meta.fallback_reason)
        if not _key_of(secondary, settings):
            record(secondary, None, "skipped", "API 키 없음", 0)
            meta.secondary_failure_reason = f"{secondary}_no_key"
            last_state = "error"
        else:
            emit("calling", secondary, attempt=1, is_fallback=True)
            state, result, err, raw = try_once(secondary, 0)
            if state == "ok":
                meta.provider, meta.model = secondary, _model_of(secondary, settings)
                finish()
                return result, meta  # type: ignore[return-value]
            meta.secondary_failure_reason = _reason(secondary, err, retried=False)
            last_state, last_raw = state, raw

        finish()
        if last_state == "invalid":
            raise LLMInvalidOutputError(meta, (last_raw or "")[:RAW_OUTPUT_MAX])
        raise LLMUnavailableError(meta)
    finally:
        if own_client:
            http.close()


# ---------------------------------------------------------------------------
# 실패 원인 분류 (2단계 설계 6.2절) → main.MSG_BY_CAUSE 문구 선택
# ---------------------------------------------------------------------------
_CONFIG_KINDS = {"no_key", "auth_error", "model_not_found"}


def _kind(reason: str) -> str:
    """'gemini_unavailable_after_retries' → 'unavailable_after_retries'."""
    return reason.split("_", 1)[1] if "_" in reason else reason


def _last_attempt_status(meta: LLMMeta, provider: str) -> tuple[bool, int | None]:
    """(그 제공자 시도가 있었는지, 마지막 시도의 status_code)."""
    for a in reversed(meta.attempts):
        if a.provider == provider:
            return True, a.status_code
    return False, None


def failure_cause(meta: LLMMeta) -> FailureCause:
    """LLMUnavailableError의 meta → 원인 하나. 표 위에서부터 먼저 맞는 것."""
    reasons = [r for r in (meta.fallback_reason, meta.secondary_failure_reason) if r]
    if not reasons:
        return "unknown"
    kinds = [_kind(r) for r in reasons]
    # 1) 설정 문제가 하나라도 있으면
    if any(k in _CONFIG_KINDS for k in kinds):
        return "config"
    # 2) 둘 다 한도 초과
    if all(k == "rate_limited" for k in kinds):
        return "rate_limit"
    # 3) 둘 다 시간 초과
    if all(k == "timeout" for k in kinds):
        return "timeout"
    # 4) 둘 다 연결 실패(status_code 없음)
    if all(k.startswith("unavailable") for k in kinds):
        providers = [r.split("_", 1)[0] for r in reasons]
        if all(_last_attempt_status(meta, p) == (True, None) for p in providers):
            return "network"
    # 5) 혼잡·한도·시간 초과가 섞임
    if all(k.startswith("unavailable") or k in ("rate_limited", "timeout") for k in kinds):
        return "busy"
    return "unknown"
