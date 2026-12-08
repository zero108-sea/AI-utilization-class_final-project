"""설정 읽기: 프로젝트 루트의 .env → Settings.

- API 키·모델명은 .env(또는 이미 있는 환경변수)에서만 읽는다.
- 타임아웃·재시도 간격 같은 상수는 .env가 아니라 이 파일에 둔다(설계 5.1절).
- 테스트는 get_settings()를 쓰지 않고 Settings(...)를 직접 만들어 넘긴다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"
ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "app.db"
# 5단계: 데모 캐시 폴더 (D5-11). .env 키는 없다(DEMO_MODE만).
DEMO_CACHE_DIR = PROJECT_ROOT / "demo" / "cache"

# 상수 (설계 5.1절)
RETRY_DELAYS: tuple[float, ...] = (2, 4, 8)
GEMINI_TIMEOUT_SEC = 60
GROQ_TIMEOUT_SEC = 60
GEMINI_MAX_OUTPUT_TOKENS = 16384
GROQ_MAX_TOKENS = 8000
TEMPERATURE = 0.7

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
# Gemini thinkingConfig.thinkingLevel. 빈 문자열이면 thinkingConfig를 보내지 않음(모델 기본값).
DEFAULT_GEMINI_THINKING_LEVEL = "low"

# 3단계: 용도별 LLM 설정 (3단계 설계 5.1절, D3-16) → settings_for()
ASK_GROQ_TIMEOUT_SEC = 10  # 5초 목표. 10초 안에 못 받으면 Gemini로
ASK_GEMINI_TIMEOUT_SEC = 20  # 대체 경로
ASK_GROQ_MAX_TOKENS = 2048  # gpt-oss는 추론 토큰도 여기에 포함
ASK_GEMINI_MAX_OUTPUT_TOKENS = 4096  # thinking 토큰 포함 여유
ASK_GROQ_REASONING_EFFORT = "low"  # 짧은 답에 긴 추론 불필요 → 지연 감소 (실제 키로 200 확인함)
ASK_TEMPERATURE = 0.5
REWRITE_GEMINI_TIMEOUT_SEC = 30
REWRITE_GROQ_TIMEOUT_SEC = 30
REWRITE_GEMINI_MAX_OUTPUT_TOKENS = 8192
REWRITE_GROQ_MAX_TOKENS = 4096
REWRITE_TEMPERATURE = 0.3  # 사실 보존 쪽으로 낮게

# 4단계: 논문 검색어 변환 (4단계 설계 5.1절, D4-13). Groq 1회만, 실패하면 원문 주제로 검색
PAPER_QUERY_GROQ_TIMEOUT_SEC = 6
PAPER_QUERY_GROQ_MAX_TOKENS = 512  # gpt-oss는 추론 토큰 포함
PAPER_QUERY_TEMPERATURE = 0
PAPER_QUERY_GROQ_REASONING_EFFORT = "low"

# 5단계: 퀴즈 정답 검산 (5단계 설계 14.3절, D5-25). Groq 1회만, 실패하면 검산 없이 저장
QUIZ_CHECK_GROQ_TIMEOUT_SEC = 15
QUIZ_CHECK_GROQ_MAX_TOKENS = 2048  # gpt-oss는 추론 토큰 포함
QUIZ_CHECK_TEMPERATURE = 0
QUIZ_CHECK_GROQ_REASONING_EFFORT = "low"
# D5-37: 효과를 잰 뒤 2026-12-03에 True로 켬. False = 답이 다른 문항도 빼지 않고 "정답 확인 필요" 표시만.
# True = 빼고 저장(남는 문항이 3개보다 적어지면 빼지 않고 표시).
QUIZ_CHECK_DROP = True

# 7단계: 재구성 (7단계 설계 D7-39·D7-43, 사용자 결정 Q7-2). 입력이 생성보다 길어 제한 시간을 120초로.
RESTRUCTURE_GEMINI_TIMEOUT_SEC = 120
RESTRUCTURE_GROQ_TIMEOUT_SEC = 120
RESTRUCTURE_MAX_QUESTIONS = 40  # 질문은 최근 40개까지
RESTRUCTURE_INPUT_MAX_CHARS = 50000  # 요청 블록 전체 상한. 넘으면 오래된 질문부터 뺀다

# 생성 진행 상태 (2단계 설계 5.1절)
PROGRESS_POLL_HINT_MS = 1000  # 화면이 GET /api/jobs/{id}를 부르는 간격(참고값)
PROGRESS_TTL_SEC = 600  # 끝난 작업 상태를 메모리에 남겨 두는 시간

# 5단계: 데모 캐시에서 불러올 때 진행 단계마다 쉬는 시간(D5-20). 진행 표시가 보이게
DEMO_STAGE_DELAY_SEC = 0.6


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = ""
    gemini_model: str = DEFAULT_GEMINI_MODEL
    gemini_thinking_level: str = DEFAULT_GEMINI_THINKING_LEVEL
    groq_api_key: str = ""
    groq_model: str = DEFAULT_GROQ_MODEL
    demo_mode: bool = False
    retry_delays: tuple[float, ...] = RETRY_DELAYS
    gemini_timeout_sec: float = GEMINI_TIMEOUT_SEC
    groq_timeout_sec: float = GROQ_TIMEOUT_SEC
    gemini_max_output_tokens: int = GEMINI_MAX_OUTPUT_TOKENS
    groq_max_tokens: int = GROQ_MAX_TOKENS
    temperature: float = TEMPERATURE
    # Groq reasoning_effort. 빈 값이면 요청에 넣지 않음(본문 생성은 2단계와 똑같이 동작)
    groq_reasoning_effort: str = ""
    db_path: Path = DEFAULT_DB_PATH
    # 4단계 D4-21: OpenAlex API 키(선택). 비면 키 없이 호출(IP 공유 하루 예산).
    # 있으면 api_key 쿼리 파라미터로만 보낸다(로그·응답에 넣지 않음).
    openalex_api_key: str = ""

    def __repr__(self) -> str:  # 키가 로그·디버그 출력에 찍히지 않게
        return (
            f"Settings(gemini_model={self.gemini_model!r}, "
            f"gemini_api_key={'set' if self.gemini_api_key else 'empty'}, "
            f"groq_model={self.groq_model!r}, "
            f"groq_api_key={'set' if self.groq_api_key else 'empty'}, "
            f"groq_reasoning_effort={self.groq_reasoning_effort!r}, "
            f"openalex_api_key={'set' if self.openalex_api_key else 'empty'}, "
            f"demo_mode={self.demo_mode}, db_path={str(self.db_path)!r})"
        )


def _db_path_from_env() -> Path:
    """DB_PATH 환경변수. 비면 data/app.db, 상대 경로면 프로젝트 루트 기준."""
    raw = os.getenv("DB_PATH", "").strip()
    if not raw:
        return DEFAULT_DB_PATH
    path = Path(raw).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def get_settings() -> Settings:
    """프로젝트 루트 .env를 읽어 Settings를 만든다. 이미 있는 환경변수가 우선."""
    load_dotenv(ENV_FILE, override=False)
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL,
        # 변수가 없으면 기본값 low, 있으면 값 그대로(빈 값 = thinkingConfig 생략). 허용값 검증 안 함.
        gemini_thinking_level=os.getenv("GEMINI_THINKING_LEVEL", DEFAULT_GEMINI_THINKING_LEVEL).strip(),
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL,
        demo_mode=os.getenv("DEMO_MODE", "0").strip() == "1",
        db_path=_db_path_from_env(),
        openalex_api_key=os.getenv("OPENALEX_API_KEY", "").strip(),
    )


Purpose = Literal["material", "ask", "rewrite", "paper_query", "quiz_check", "restructure"]


def settings_for(purpose: Purpose, base: Settings | None = None) -> Settings:
    """용도별 LLM 설정 사본 (3단계 설계 5.1절).

    material: base 그대로. ask/rewrite: 타임아웃·토큰·온도(+ask는 Groq reasoning_effort)만 덮는다.
    paper_query(4단계): 검색어 변환용 Groq 6초·512토큰·온도 0·reasoning_effort=low.
    quiz_check(5단계): 퀴즈 정답 검산용 Groq 15초·2048토큰·온도 0·reasoning_effort=low.
    restructure(7단계): 재구성용. material과 같되 Gemini·Groq 제한 시간만 120초(Q7-2).
    키·모델명·재시도 간격(retry_delays)은 바꾸지 않는다.
    """
    base = base or get_settings()
    if purpose == "ask":
        return replace(
            base,
            groq_timeout_sec=ASK_GROQ_TIMEOUT_SEC,
            gemini_timeout_sec=ASK_GEMINI_TIMEOUT_SEC,
            groq_max_tokens=ASK_GROQ_MAX_TOKENS,
            gemini_max_output_tokens=ASK_GEMINI_MAX_OUTPUT_TOKENS,
            groq_reasoning_effort=ASK_GROQ_REASONING_EFFORT,
            temperature=ASK_TEMPERATURE,
        )
    if purpose == "rewrite":
        return replace(
            base,
            gemini_timeout_sec=REWRITE_GEMINI_TIMEOUT_SEC,
            groq_timeout_sec=REWRITE_GROQ_TIMEOUT_SEC,
            gemini_max_output_tokens=REWRITE_GEMINI_MAX_OUTPUT_TOKENS,
            groq_max_tokens=REWRITE_GROQ_MAX_TOKENS,
            temperature=REWRITE_TEMPERATURE,
        )
    if purpose == "paper_query":
        return replace(
            base,
            groq_timeout_sec=PAPER_QUERY_GROQ_TIMEOUT_SEC,
            groq_max_tokens=PAPER_QUERY_GROQ_MAX_TOKENS,
            groq_reasoning_effort=PAPER_QUERY_GROQ_REASONING_EFFORT,
            temperature=PAPER_QUERY_TEMPERATURE,
        )
    if purpose == "quiz_check":
        return replace(
            base,
            groq_timeout_sec=QUIZ_CHECK_GROQ_TIMEOUT_SEC,
            groq_max_tokens=QUIZ_CHECK_GROQ_MAX_TOKENS,
            groq_reasoning_effort=QUIZ_CHECK_GROQ_REASONING_EFFORT,
            temperature=QUIZ_CHECK_TEMPERATURE,
        )
    if purpose == "restructure":
        return replace(
            base,
            gemini_timeout_sec=RESTRUCTURE_GEMINI_TIMEOUT_SEC,
            groq_timeout_sec=RESTRUCTURE_GROQ_TIMEOUT_SEC,
        )
    return base
