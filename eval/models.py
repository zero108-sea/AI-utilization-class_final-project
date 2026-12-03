"""평가 전용 pydantic 모델과 파싱 함수 (5단계 설계 4.3절)."""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas import (
    LearnerProfile,
    LLMMeta,
    Paragraph,
    PaperSearchInfo,
    QuizItem,
    _PID_RE,
    strip_code_fence,
)

_IGNORE = ConfigDict(extra="ignore")

Level = Literal["beginner", "advanced"]
Variant = Literal["simple", "principled"]
ProfileKey = Literal["student", "worker"]
Domain = Literal["cs", "liberal"]


class EvalTopic(BaseModel):
    id: str = Field(..., pattern=r"^T\d{2}$")
    name: str
    topic: str
    scope: str = ""
    profile_key: ProfileKey
    domain: Domain
    subdomain: str


class EvalItemSpec(BaseModel):
    item_id: str
    topic_id: str
    topic: str
    scope: str = ""
    level: Level
    variant: Variant
    profile_key: ProfileKey
    domain: Domain


class EvalError(BaseModel):
    code: Literal["LLM_UNAVAILABLE", "INVALID_OUTPUT", "INTERNAL"]
    message: str
    fallback_reason: str | None = None


class EvalItemResult(EvalItemSpec):
    status: Literal["ok", "failed"]
    prompt_text: str
    prompt_sha256: str
    papers: PaperSearchInfo | None = None  # D5-2: 항상 None(논문 검색 안 함). 형식 호환용
    llm: LLMMeta | None = None
    material: dict | None = None
    citations: dict | None = None
    error: EvalError | None = None
    raw_output: str | None = Field(None, max_length=2000)
    runs: int = 1
    gemini_timeout_sec: float | None = None  # 이 항목에 쓴 Gemini 제한 시간. 옛 파일은 None(당시 60초)
    started_at: str
    finished_at: str


# ---------------------------------------------------------------------------
# 단순 프롬프트 출력 (원칙 쪽 Material과 같은 id 규칙)
# ---------------------------------------------------------------------------
class SimpleSection(BaseModel):
    model_config = _IGNORE
    id: str = Field(..., pattern=r"^s\d+$")
    heading: str = Field(..., min_length=1)
    paragraphs: list[Paragraph] = Field(..., min_length=1)


class SimpleMaterial(BaseModel):
    model_config = _IGNORE
    title: str = Field(..., min_length=1)
    sections: list[SimpleSection] = Field(..., min_length=1)
    quiz: list[QuizItem] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _check_ids(self) -> "SimpleMaterial":
        # schemas.Material._check_ids와 같은 규칙(공정성)
        section_ids = [s.id for s in self.sections]
        if len(section_ids) != len(set(section_ids)):
            raise ValueError("섹션 id가 중복됩니다")
        para_ids: set[str] = set()
        for s in self.sections:
            for p in s.paragraphs:
                if p.id in para_ids:
                    raise ValueError(f"문단 id가 중복됩니다: {p.id}")
                para_ids.add(p.id)
                prefix = re.match(r"^(s\d+)p\d+$", p.id).group(1)
                if prefix != s.id:
                    raise ValueError(f"문단 {p.id}가 섹션 {s.id} 안에 있습니다")
        for i, item in enumerate(self.quiz):
            if item.source_paragraph not in para_ids:
                raise ValueError(
                    f"quiz[{i}].source_paragraph '{item.source_paragraph}'는 없는 문단 id입니다"
                )
        return self


CLAIMS_MIN = 8
CLAIMS_MAX = 12


class ClaimsOutput(BaseModel):
    model_config = _IGNORE
    claims: list[str] = Field(..., min_length=CLAIMS_MIN, max_length=CLAIMS_MAX)

    @field_validator("claims", mode="before")
    @classmethod
    def _strip(cls, v):
        if isinstance(v, list):
            return [" ".join(c.split()) if isinstance(c, str) else c for c in v]
        return v

    @field_validator("claims")
    @classmethod
    def _check(cls, v: list[str]) -> list[str]:
        for i, c in enumerate(v):
            if not 5 <= len(c) <= 200:
                raise ValueError(f"claims[{i}] 길이({len(c)}자)가 5~200자가 아님")
            if _PID_RE.search(c):
                raise ValueError(f"claims[{i}]에 문단 id가 들어 있음")
        return v


class QuizCheckEvalRow(BaseModel):
    """검산한 객관식 1개 (5단계 설계 14.8절)."""

    quiz_index: int  # 원래 번호(0부터)
    marked: int
    solved: int | None = None
    outcome: Literal["match", "mismatch", "unsure"]
    negative: bool = False  # 부정형 질문인지(집계용 근사값)


class QuizCheckEvalResult(BaseModel):
    """quiz_check/items/{item_id}.json."""

    item_id: str
    variant: Variant
    status: Literal["ok", "failed"]
    reason: str | None = None
    model: str | None = None
    reasoning_effort: str = ""
    prompt_sha256: str = ""
    rows: list[QuizCheckEvalRow] = Field(default_factory=list)
    # 항상 drop=True 규칙으로 계산(앱의 QUIZ_CHECK_DROP과 무관). 원래 번호
    would_drop: list[int] = Field(default_factory=list)
    would_flag: list[int] = Field(default_factory=list)
    elapsed_ms: int = 0
    checked_at: str


class Manifest(BaseModel):
    run_id: str
    created_at: str
    gemini_model: str
    gemini_thinking_level: str
    groq_model: str
    temperature: float
    material_version: int
    principled_template_sha256: str
    simple_template_sha256: str
    profiles: dict[str, LearnerProfile]
    topics: list[EvalTopic]
    options: dict


def _load(text: str) -> dict:
    data = json.loads(strip_code_fence(text), strict=False)
    if not isinstance(data, dict):
        raise ValueError("JSON 객체가 아님")
    return data


def parse_simple_material(text: str) -> SimpleMaterial:
    """LLM 원문 → SimpleMaterial (schemas.parse_material과 같은 전처리)."""
    return SimpleMaterial.model_validate(_load(text))


def parse_claims(text: str) -> ClaimsOutput:
    return ClaimsOutput.model_validate(_load(text))
