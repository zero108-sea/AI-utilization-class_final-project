"""요청·응답·자료 JSON의 pydantic 모델 + 자료 JSON 검증 함수 (설계 4절)."""

from __future__ import annotations

import json
import logging
import re
from typing import Annotated, Any, Callable, Literal

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictInt, StringConstraints,
                      ValidationError, field_validator, model_validator)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 4.1 요청·화면용
# ---------------------------------------------------------------------------


class MaterialRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=100)
    scope: str = Field("", max_length=300)
    length: Literal["short", "normal"] = "normal"
    include_papers: bool = False

    @field_validator("topic", "scope", mode="before")
    @classmethod
    def _strip(cls, v):
        # 앞뒤 공백 제거 후 길이 검사 → 공백만 있는 topic은 422
        return v.strip() if isinstance(v, str) else v


class GenerateRequest(MaterialRequest):
    """6단계 D6-1: 미리보기·생성 요청. 수준(필수)·목적을 S2에서 주제마다 고른다.

    MaterialRequest는 그대로 둔다(eval·demo·테스트가 level 없이 만들기 때문).
    """

    level: Literal["beginner", "intermediate", "advanced"]
    goal: Literal["exam", "work", "general"] = "general"


class PromptBlock(BaseModel):
    key: Literal["principles", "learner", "request", "output"]
    title: str
    text: str


class BuiltPrompt(BaseModel):
    blocks: list[PromptBlock]
    full_text: str


class PromptPreviewResponse(BaseModel):
    prompt: str
    blocks: list[PromptBlock]
    papers: "PaperSearchInfo | None" = None  # 4단계: include_papers=true일 때만
    demo: "DemoHit | None" = None  # 5단계: 데모 모드 꺼짐이면 None


Gender = Literal["female", "male", "other"]


class LearnerProfile(BaseModel):
    role: Literal["student", "worker"]
    major: str = Field(..., min_length=1, max_length=50)
    level: Literal["beginner", "intermediate", "advanced"]
    goal: Literal["exam", "work", "general"] = "exam"
    preferred_format: Literal["diagram", "text"] = "diagram"
    daily_minutes: int = Field(30, ge=1, le=600)
    # 7단계 D7-1: 선택 항목. 옛 profile_json(두 키 없음)은 None으로 읽힌다(D7-6)
    age: int | None = Field(None, ge=10, le=100)
    gender: Gender | None = None

    @field_validator("major", mode="before")
    @classmethod
    def _strip_major(cls, v):
        # 앞뒤 공백 제거 후 1~50자 검사 → 공백만 있으면 422 (2단계 설계 4.1절)
        return v.strip() if isinstance(v, str) else v


class ProfileUpdate(BaseModel):
    """6단계 D6-8: PUT /api/profile 본문. level·goal은 선택(빠지면 기존 값 유지)."""

    role: Literal["student", "worker"]
    major: str = Field(..., min_length=1, max_length=50)
    level: Literal["beginner", "intermediate", "advanced"] | None = None
    goal: Literal["exam", "work", "general"] | None = None
    preferred_format: Literal["diagram", "text"] = "diagram"
    daily_minutes: int = Field(30, ge=1, le=600)
    # 7단계 D7-3: 키가 없으면 기존 값 유지, null이면 지움 → db.save_profile()이 model_fields_set으로 구분
    age: StrictInt | None = Field(None, ge=10, le=100)
    gender: Gender | None = None

    @field_validator("major", mode="before")
    @classmethod
    def _strip_major(cls, v):
        return v.strip() if isinstance(v, str) else v


class LastChoice(BaseModel):
    """6단계 D6-5: S2 첫 선택값. 자료가 0개면 level은 None(자리값을 선택으로 오인하지 않게)."""

    level: Literal["beginner", "intermediate", "advanced"] | None = None
    goal: Literal["exam", "work", "general"] = "general"


class Weakness(BaseModel):
    id: int
    concept: str
    source: Literal["question", "quiz"]
    count: int = 1
    resolved: bool = False
    updated_at: str
    concept_key: str = ""  # 4단계: weaknesses.concept_key (개념 단위 묶기, D4-6)


# ---------------------------------------------------------------------------
# 4.2 자료 JSON (계획서 4절 스키마)
# ---------------------------------------------------------------------------

_IGNORE = ConfigDict(extra="ignore")
NonEmpty = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# 8단계: 시각화 블록 (8단계 설계 5·6절). LLM은 Mermaid 대신 이 JSON만 내고 화면이 직접 그린다.
# 틀린 블록은 그 블록만 None으로 버린다(D8-4). 목록이 상한보다 길면 앞에서 잘라 살린다(D8-3).
# ---------------------------------------------------------------------------

# 개수·길이 상한 한곳 (프롬프트 OUTPUT_FORMAT_TEXT 숫자·테스트가 같은 값을 씀, T8-11)
VISUAL_LIMITS: dict[str, Any] = {
    "label_max": 40,          # 서버 허용 (D8-3)
    "label_prompt_max": 20,   # 프롬프트 문구 "20자 이내"
    "steps": (2, 7),
    "sequence_actors": (2, 3),     # 초과하면 블록을 버림 (자르면 메시지 번호가 어긋남)
    "sequence_messages": (1, 8),
    "compare_columns": (2, 3),     # 초과하면 블록을 버림
    "compare_rows": (2, 6),
    "tree_children": (2, 6),
    "tree_leaves": (0, 4),
    "cycle": (3, 6),
}
VISUAL_TYPES = ("steps", "sequence", "compare", "tree", "cycle")
_VISUAL_CITE_RE = re.compile(r"\[\d+\]")


def _clean_visual_label(v):
    """D8-8: [n] 인용 번호 삭제 + 줄바꿈·연속 공백을 공백 하나로 + 앞뒤 공백 자르기. 문자열이 아니면 그대로."""
    if not isinstance(v, str):
        return v
    return " ".join(_VISUAL_CITE_RE.sub("", v).split())


VisualLabel = Annotated[
    str,
    BeforeValidator(_clean_visual_label),
    StringConstraints(min_length=1, max_length=VISUAL_LIMITS["label_max"]),
]


def _head(v, limit_key: str):
    """목록이면 앞에서 상한까지 자른다. 목록이 아니면 그대로(타입 검사에서 걸림)."""
    return v[: VISUAL_LIMITS[limit_key][1]] if isinstance(v, list) else v


class StepsVisual(BaseModel):
    model_config = _IGNORE
    type: Literal["steps"]
    items: list[VisualLabel] = Field(..., min_length=VISUAL_LIMITS["steps"][0])

    @field_validator("items", mode="before")
    @classmethod
    def _cut(cls, v):
        return _head(v, "steps")


class SequenceMessage(BaseModel):
    # from은 파이썬 예약어 → from_ + 별칭. DB 저장(model_dump_json)과 API 응답도 "from"으로 나간다
    model_config = ConfigDict(extra="ignore", populate_by_name=True, serialize_by_alias=True)
    from_: int = Field(..., alias="from", ge=0)
    to: int = Field(..., ge=0)
    label: VisualLabel


class SequenceVisual(BaseModel):
    model_config = _IGNORE
    type: Literal["sequence"]
    actors: list[VisualLabel] = Field(..., min_length=VISUAL_LIMITS["sequence_actors"][0],
                                      max_length=VISUAL_LIMITS["sequence_actors"][1])
    messages: list[SequenceMessage] = Field(..., min_length=VISUAL_LIMITS["sequence_messages"][0])

    @field_validator("messages", mode="before")
    @classmethod
    def _cut(cls, v):
        return _head(v, "sequence_messages")

    @model_validator(mode="after")
    def _check_ends(self) -> "SequenceVisual":
        n = len(self.actors)
        for m in self.messages:
            if m.from_ >= n or m.to >= n:
                raise ValueError("sequence 메시지의 from/to가 actors 범위를 벗어났습니다")
            if m.from_ == m.to:
                raise ValueError("sequence 메시지의 from과 to가 같습니다")
        return self


class CompareVisual(BaseModel):
    model_config = _IGNORE
    type: Literal["compare"]
    columns: list[VisualLabel] = Field(..., min_length=VISUAL_LIMITS["compare_columns"][0],
                                       max_length=VISUAL_LIMITS["compare_columns"][1])
    rows: list[list[VisualLabel]] = Field(..., min_length=VISUAL_LIMITS["compare_rows"][0])

    @field_validator("rows", mode="before")
    @classmethod
    def _cut(cls, v):
        return _head(v, "compare_rows")

    @model_validator(mode="after")
    def _check_rows(self) -> "CompareVisual":
        width = len(self.columns) + 1
        if any(len(r) != width for r in self.rows):
            raise ValueError("compare 행 길이가 columns 수 + 1과 다릅니다")
        return self


class TreeNode(BaseModel):
    model_config = _IGNORE
    label: VisualLabel
    children: list[VisualLabel] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _from_str(cls, v):
        # 문자열 가지 → {"label": s, "children": []}
        return {"label": v, "children": []} if isinstance(v, str) else v

    @field_validator("children", mode="before")
    @classmethod
    def _leaves(cls, v):
        if v is None:
            return []
        if not isinstance(v, list):
            return v
        # 잎이 객체면 label만 쓰고 더 깊은 것은 버린다(깊이 2단까지)
        leaves = [x.get("label") if isinstance(x, dict) else x for x in v]
        return _head(leaves, "tree_leaves")


class TreeVisual(BaseModel):
    model_config = _IGNORE
    type: Literal["tree"]
    root: VisualLabel
    children: list[TreeNode] = Field(..., min_length=VISUAL_LIMITS["tree_children"][0])

    @field_validator("children", mode="before")
    @classmethod
    def _cut(cls, v):
        return _head(v, "tree_children")


class CycleVisual(BaseModel):
    model_config = _IGNORE
    type: Literal["cycle"]
    items: list[VisualLabel] = Field(..., min_length=VISUAL_LIMITS["cycle"][0])

    @field_validator("items", mode="before")
    @classmethod
    def _cut(cls, v):
        return _head(v, "cycle")


Visual = Annotated[
    StepsVisual | SequenceVisual | CompareVisual | TreeVisual | CycleVisual,
    Field(discriminator="type"),
]


def _drop_bad_block(v, handler, where: str):
    """wrap 검증기 공통: 비었으면 None, 틀리면 None + 경고 로그(type과 오류 종류만, 본문 글은 안 남김)."""
    if v is None or v == "" or v == {}:
        return None
    try:
        return handler(v)
    except ValidationError as e:
        kind = v.get("type") if isinstance(v, dict) else type(v).__name__
        errors = e.errors()
        reason = errors[0]["type"] if errors else "unknown"
        logger.warning("%s dropped type=%r reason=%s", where, kind, reason)
        return None


class Intro(BaseModel):
    model_config = _IGNORE
    analogy: str = NonEmpty
    mindmap_mermaid: str = ""  # 예전 자료용 (8단계부터 새 프롬프트는 요구하지 않음, D8-5)
    overview: TreeVisual | None = None  # 8단계: 마인드맵 대신 개요 tree

    @field_validator("overview", mode="wrap")
    @classmethod
    def _drop_bad_overview(cls, v, handler):
        return _drop_bad_block(v, handler, "overview")


class Term(BaseModel):
    model_config = _IGNORE
    term: str = NonEmpty
    definition: str = NonEmpty


class Paragraph(BaseModel):
    model_config = _IGNORE
    id: str = Field(..., pattern=r"^s\d+p\d+$")
    text: str = NonEmpty


class Section(BaseModel):
    model_config = _IGNORE
    id: str = Field(..., pattern=r"^s\d+$")
    heading: str = NonEmpty
    paragraphs: list[Paragraph] = Field(..., min_length=1)
    diagram_mermaid: str = ""  # 예전 자료용 (D8-5)
    visual: Visual | None = None  # 8단계: 시각화 블록. 둘 다 있으면 visual이 먼저(D8-6)
    # D12: 도식이 설명하는 문단 id. 비었거나 틀리면 ""(= 섹션 마지막 문단 뒤)로 정규화
    diagram_after: str = ""
    recall_question: str = NonEmpty
    # 4단계 D4-1: 회상 질문 모범 답(선택). 옛 자료·누락이면 "" → 화면은 요약을 힌트로
    recall_answer: str = ""
    summary: str = NonEmpty

    @field_validator("recall_answer", mode="before")
    @classmethod
    def _recall_answer_str(cls, v):
        return "" if v is None else v

    @field_validator("visual", mode="wrap")
    @classmethod
    def _drop_bad_visual(cls, v, handler):
        return _drop_bad_block(v, handler, "visual")

    @model_validator(mode="after")
    def _normalize_diagram_after(self) -> "Section":
        # 실패시키지 않고 고친다: 도식 위치 하나 때문에 생성 전체를 버리지 않으려고
        # D8-7: visual도 없고 Mermaid도 비어야 "그림 없음"
        has_figure = self.visual is not None or bool(self.diagram_mermaid.strip())
        if not has_figure:
            self.diagram_after = ""
        elif self.diagram_after not in {p.id for p in self.paragraphs}:
            self.diagram_after = ""
        return self


class QuizItem(BaseModel):
    model_config = _IGNORE
    q: str = NonEmpty
    choices: list[str] = Field(default_factory=list)
    # 객관식: 정수, 단답: 문자열. (pydantic smart 모드: JSON 정수는 int, 문자열은 str 그대로)
    answer: int | str
    explanation: str = NonEmpty
    source_paragraph: str = NonEmpty

    @model_validator(mode="after")
    def _check_answer(self) -> "QuizItem":
        if self.choices:
            if len(self.choices) < 2:
                raise ValueError("객관식 choices는 2개 이상이어야 합니다")
            if isinstance(self.answer, bool) or not isinstance(self.answer, int):
                raise ValueError("객관식 answer는 정수(보기 번호)여야 합니다")
            if not 0 <= self.answer < len(self.choices):
                raise ValueError("객관식 answer가 choices 범위를 벗어났습니다")
        else:
            if not isinstance(self.answer, str) or not self.answer.strip():
                raise ValueError("단답(choices=[]) answer는 빈 아닌 문자열이어야 합니다")
        return self


class Reference(BaseModel):
    model_config = _IGNORE
    n: int = Field(..., ge=1)
    title: str
    url: str


class Material(BaseModel):
    model_config = _IGNORE
    title: str = NonEmpty
    intro: Intro
    terms: list[Term] = Field(..., min_length=1)
    sections: list[Section] = Field(..., min_length=1)
    quiz: list[QuizItem] = Field(..., min_length=1)
    references: list[Reference] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_ids(self) -> "Material":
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


# ---------------------------------------------------------------------------
# 4.3 LLM 결과 메타
# ---------------------------------------------------------------------------


class LLMAttempt(BaseModel):
    provider: Literal["gemini", "groq"]
    model: str
    status_code: int | None = None
    outcome: Literal["ok", "retryable_error", "fatal_error", "timeout", "invalid_output", "skipped"]
    message: str = ""
    wait_before_sec: float = 0


class QuizCheckDropped(BaseModel):
    """5단계 14.6절: 검산 답이 달라 뺀 문항 (QUIZ_CHECK_DROP=True일 때만 생김)."""

    original_index: int  # 빼기 전 번호(0부터)
    item: QuizItem
    solved: int  # 검산이 고른 보기(0부터)


class QuizCheckFlag(BaseModel):
    """"정답 확인 필요" 문항."""

    quiz_index: int  # 저장된 자료 기준 번호(0부터)
    kind: Literal["mismatch", "unsure"]
    solved: int | None = None  # unsure면 None


class QuizCheckInfo(BaseModel):
    """퀴즈 정답 검산 결과. LLMMeta.quiz_check → llm_meta_json에 저장(D5-29)."""

    status: Literal["checked", "failed", "skipped"]
    reason: str | None = None
    model: str | None = None
    same_model: bool = False  # 본문과 검산의 제공자·모델이 같음
    asked: int = 0  # 검산에 보낸 객관식 수
    dropped: list[QuizCheckDropped] = Field(default_factory=list)
    flagged: list[QuizCheckFlag] = Field(default_factory=list)
    elapsed_ms: int = 0
    message: str = ""


class LLMMeta(BaseModel):
    provider: Literal["gemini", "groq"] | None = None
    model: str | None = None
    retries: int = 0
    fallback: bool = False
    fallback_reason: str | None = None
    # 대체 제공자도 실패했을 때 그 사유 (예: "groq_auth_error"). 대체 성공·미시도면 None
    secondary_failure_reason: str | None = None
    elapsed_ms: int = 0
    attempts: list[LLMAttempt] = Field(default_factory=list)
    # 5단계: 데모 캐시에서 불러온 자료면 True (S3 상단 "데모 캐시에서 불러옴")
    demo_cached: bool = False
    # 5단계: 퀴즈 정답 검산. 옛 자료·/ask·/rewrite·평가 항목은 None. attempts·elapsed_ms에는 검산을 섞지 않음
    quiz_check: QuizCheckInfo | None = None


class CreateMaterialResponse(BaseModel):
    id: int | None = None
    saved: bool = False
    title: str | None = None
    created_at: str | None = None
    material: Material
    llm: LLMMeta
    papers: "PaperSearchInfo | None" = None  # 4단계: include_papers=true일 때만
    demo: "DemoHit | None" = None  # 5단계: 데모 모드 꺼짐이면 None


FailureCause = Literal["config", "rate_limit", "timeout", "network", "busy", "unknown"]


class ErrorDetail(BaseModel):
    code: Literal[
        "LLM_UNAVAILABLE", "INVALID_OUTPUT",
        "PROFILE_REQUIRED", "JOB_CONFLICT", "JOB_NOT_FOUND", "NOT_FOUND",
        "UNSUPPORTED_FORMAT", "SAVE_FAILED", "LOAD_FAILED",
        "PARAGRAPH_NOT_FOUND",
        "QUIZ_ITEM_NOT_FOUND", "INVALID_ANSWER", "ATTEMPT_NOT_FOUND", "ATTEMPT_MODE_MISMATCH",
        # 7단계
        "HIGHLIGHT_STALE", "QUESTION_NOT_FOUND", "QUESTION_NOT_TERM", "RESTRUCTURE_RUNNING",
        "INPUT_TOO_LONG",
    ]
    message: str
    cause: FailureCause | None = None
    llm: LLMMeta | None = None
    raw_output: str | None = None


# ---------------------------------------------------------------------------
# 2단계: 프로필·자료 저장·진행 상태 (2단계 설계 4.2절)
# ---------------------------------------------------------------------------


class CreateMaterialRequest(GenerateRequest):
    job_id: str | None = Field(None, pattern=r"^[A-Za-z0-9-]{8,64}$")


class WeaknessOut(Weakness):
    in_prompt: bool = False
    # 4단계 D4-6: 같은 개념(concept_key)의 행을 한 줄로 묶은 결과
    sources: dict[str, int] = Field(default_factory=dict)  # {"question": 2, "quiz": 1}
    ids: list[int] = Field(default_factory=list)  # 묶인 행 id (최근 순)


class ProfileResponse(BaseModel):
    exists: bool
    profile: LearnerProfile | None = None
    updated_at: str | None = None
    weaknesses: list[WeaknessOut] = Field(default_factory=list)
    labels: dict[str, dict[str, str]]
    last_choice: LastChoice | None = None  # 6단계: S2 수준·목적 미리 선택값


class WeaknessPatch(BaseModel):
    resolved: bool


class MaterialRename(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class QuizScore(BaseModel):
    attempt_no: int
    score: int
    total: int
    taken_at: str


class MaterialSummary(BaseModel):
    id: int
    title: str
    topic: str
    level: Literal["beginner", "intermediate", "advanced"]
    created_at: str
    updated_at: str
    llm_provider: Literal["gemini", "groq"]
    llm_model: str
    llm_fallback: bool
    question_count: int = 0
    edit_count: int = 0
    last_quiz: QuizScore | None = None
    review_count: int = 0  # 4단계: 문항별 최근 답이 오답인 문항 수
    quiz_attempt_count: int = 0  # 4단계: 서로 다른 attempt_no 수(모드 무관)
    bookmarked: bool = False  # 7단계 D7-14
    restructured_from: int | None = None  # 7단계 D7-37: 재구성 원본 id(원본은 지워짐)


class MaterialList(BaseModel):
    items: list[MaterialSummary]


EditKind = Literal["easier", "term", "manual"]


class HighlightRecord(BaseModel):
    """7단계 형광펜 1개. text == 지금 문단 글[start:end] (서버가 유지, D7-10)."""

    id: int
    paragraph_id: str
    text: str
    start: int
    end: int
    created_at: str


class ParagraphEditState(BaseModel):
    original_text: str  # 항상 생성 당시 원문
    edit_count: int
    last_edited_at: str
    edit_id: int
    llm_model: str | None = None  # 3단계: 지금 보이는 고침을 만든 모델
    llm_fallback: bool = False
    # 7단계 D7-25: 지금 보이는 고침의 종류, kind=term이면 그 질문 id
    kind: EditKind = "easier"
    question_id: int | None = None


class QuestionRecord(BaseModel):
    id: int
    paragraph_id: str
    selected_text: str
    tag: Literal["why", "example", "term"]
    answer: str
    concept: str | None = None
    llm_model: str | None = None
    created_at: str
    # 3단계 추가 필드 (questions.weakness_id·llm_provider·llm_meta_json에서 읽음)
    weakness_id: int | None = None
    llm_provider: Literal["gemini", "groq"] | None = None
    llm_fallback: bool = False
    elapsed_ms: int | None = None
    # 7단계: 이 질문(용어 뜻)으로 반영한 고침이 활성 상태로 남아 있는 문단 id
    applied_pids: list[str] = Field(default_factory=list)


class QuizAnswerRecord(BaseModel):
    """quiz_results 1행 (4단계 설계 4.1절)."""

    quiz_index: int
    given_answer: int | str
    self_marked: bool = False
    is_correct: bool
    weakness_id: int | None = None
    created_at: str


class QuizAttemptSummary(BaseModel):
    attempt_no: int
    mode: Literal["full", "review"]
    score: int
    total: int
    wrong_indices: list[int] = Field(default_factory=list)
    taken_at: str
    # 4단계: full이면 answered == len(quiz), review면 항상 True
    complete: bool = True
    items: list[QuizAnswerRecord] = Field(default_factory=list)


class MaterialDetail(BaseModel):
    id: int
    title: str
    topic: str
    scope: str
    length: Literal["short", "normal"]
    level: Literal["beginner", "intermediate", "advanced"]
    created_at: str
    updated_at: str
    profile: LearnerProfile
    llm: LLMMeta
    material: Material
    edits: dict[str, ParagraphEditState] = Field(default_factory=dict)
    questions: list[QuestionRecord] = Field(default_factory=list)
    quiz_attempts: list[QuizAttemptSummary] = Field(default_factory=list)
    include_papers: bool = False  # 4단계: materials.include_papers
    review_indices: list[int] = Field(default_factory=list)  # 4단계: 최근 답이 오답인 문항
    bookmarked: bool = False  # 7단계
    restructured_from: int | None = None  # 7단계
    highlights: list["HighlightRecord"] = Field(default_factory=list)  # 7단계: 문단 순서·위치 순


class ProgressEvent(BaseModel):
    """llm.generate_json이 on_progress 콜백으로 보내는 사건."""

    stage: Literal["calling", "waiting_retry", "fallback"]
    provider: Literal["gemini", "groq"]
    model: str
    attempt: int = 0  # 이 제공자 몇 번째 호출(1부터)
    retry_no: int = 0  # waiting_retry일 때 1~3, 그 외 0
    max_retries: int = 0
    wait_sec: float = 0
    is_fallback: bool = False
    reason: str | None = None  # fallback일 때 fallback_reason


JobKind = Literal["material", "ask", "rewrite", "apply_term", "restructure"]


class JobStatus(BaseModel):
    job_id: str
    kind: JobKind = "material"  # 3단계: 진행 상태 용도 (7단계: apply_term·restructure)
    state: Literal["running", "done", "failed"] = "running"
    stage: Literal["starting", "searching_papers", "demo_cache", "calling", "waiting_retry", "fallback",
                   "checking_quiz", "saving", "done", "failed"] = "starting"
    provider: Literal["gemini", "groq"] | None = None
    model: str | None = None
    attempt: int = 0
    retry_no: int = 0
    max_retries: int = 0
    wait_sec: float = 0
    wait_until_ms: int | None = None
    fallback: bool = False
    fallback_reason: str | None = None
    message: str = ""
    material_id: int | None = None
    error_code: str | None = None
    started_at_ms: int
    updated_at_ms: int
    # 4단계: 논문 검색 결과(검색이 끝나면 채워지고 다음 단계에서도 남음)
    papers_status: Literal["ok", "empty", "failed", "skipped"] | None = None
    papers_note: str = ""


# ---------------------------------------------------------------------------
# 4.4 검증 함수
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?\s*```$", re.DOTALL)


def strip_code_fence(text: str) -> str:
    t = text.strip()
    m = _FENCE_RE.match(t)
    return m.group(1).strip() if m else t


def parse_material(text: str) -> Material:
    """LLM 원문 → Material. 실패 시 ValueError(json) 또는 pydantic.ValidationError."""
    # strict=False: Gemini가 가끔 문자열 안에 줄바꿈·탭을 이스케이프 없이 넣음(Mermaid 등)
    data = json.loads(strip_code_fence(text), strict=False)
    return Material.model_validate(data)



# ---------------------------------------------------------------------------
# 3단계: 드래그 질문·쉽게 고쳐 쓰기 (3단계 설계 4절)
# ---------------------------------------------------------------------------

AskTag = Literal["why", "example", "term"]
_PID_PATTERN = r"^s\d+p\d+$"
_JOB_ID_PATTERN = r"^[A-Za-z0-9-]{8,64}$"
SELECTED_MAX = 300


def _squash(v):
    """앞뒤 공백 제거 + 연속 공백·줄바꿈을 공백 하나로."""
    return " ".join(v.split()) if isinstance(v, str) else v


class AskRequest(BaseModel):
    paragraph_id: str = Field(..., pattern=_PID_PATTERN)
    selected_text: str = Field(..., min_length=2, max_length=SELECTED_MAX)
    tag: AskTag
    job_id: str | None = Field(None, pattern=_JOB_ID_PATTERN)

    @field_validator("selected_text", mode="before")
    @classmethod
    def _clean(cls, v):
        return _squash(v)


class RewriteRequest(BaseModel):
    paragraph_id: str = Field(..., pattern=_PID_PATTERN)
    selected_text: str = Field("", max_length=SELECTED_MAX)
    job_id: str | None = Field(None, pattern=_JOB_ID_PATTERN)

    @field_validator("selected_text", mode="before")
    @classmethod
    def _clean(cls, v):
        return _squash(v)


class RevertRequest(BaseModel):
    paragraph_id: str = Field(..., pattern=_PID_PATTERN)


class AskAnswer(BaseModel):
    """/ask LLM 출력."""

    model_config = _IGNORE
    answer: str = Field(..., min_length=1, max_length=1000)
    concept: str = ""  # 길이 제한 없음: 정리는 concepts.resolve_concept()가 함

    @field_validator("answer", mode="before")
    @classmethod
    def _strip_answer(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("concept", mode="before")
    @classmethod
    def _concept_str(cls, v):
        return "" if v is None else v


class RewriteOutput(BaseModel):
    """/rewrite LLM 출력."""

    model_config = _IGNORE
    text: str = Field(..., min_length=1)

    @field_validator("text", mode="before")
    @classmethod
    def _strip_text(cls, v):
        return v.strip() if isinstance(v, str) else v


class AskResponse(BaseModel):
    question: QuestionRecord
    weakness: WeaknessOut | None = None
    weakness_status: Literal["created", "incremented", "reopened"] | None = None
    llm: LLMMeta


class RewriteResponse(BaseModel):
    paragraph_id: str
    text: str
    original_text: str
    previous_text: str
    edit: ParagraphEditState
    llm: LLMMeta
    # 7단계 D7-10: 그 문단의 형광펜(다시 찾은 뒤)과 글이 바뀌어 지운 개수
    highlights: list[HighlightRecord] = Field(default_factory=list)
    highlights_removed: int = 0


class RevertResponse(BaseModel):
    paragraph_id: str
    text: str
    reverted_count: int = Field(..., ge=0)
    highlights: list[HighlightRecord] = Field(default_factory=list)  # 7단계
    highlights_removed: int = 0  # 7단계


# ---------------------------------------------------------------------------
# 7단계: 형광펜·북마크·용어 뜻 반영·직접 편집·재구성 (7단계 설계 5절)
# ---------------------------------------------------------------------------
HIGHLIGHT_MAX = 2000
MANUAL_EDIT_MAX = 2000


class HighlightCreate(BaseModel):
    paragraph_id: str = Field(..., pattern=_PID_PATTERN)
    text: str = Field(..., min_length=1, max_length=HIGHLIGHT_MAX)
    start: int = Field(0, ge=0)  # 화면이 잰 문단 textContent 안 시작 위치(힌트)

    @field_validator("text", mode="before")
    @classmethod
    def _strip_text(cls, v):
        # 앞뒤 공백만 자른다(문단 글 안 공백은 그대로 비교)
        return v.strip() if isinstance(v, str) else v


class HighlightCreateResponse(BaseModel):
    highlight: HighlightRecord
    paragraph_id: str
    highlights: list[HighlightRecord]
    merged: int = 0


class BookmarkRequest(BaseModel):
    bookmarked: StrictBool


class BookmarkResponse(BaseModel):
    id: int
    bookmarked: bool


class ApplyTermRequest(BaseModel):
    question_id: int = Field(..., ge=1)
    paragraph_id: str | None = Field(None, pattern=_PID_PATTERN)
    job_id: str | None = Field(None, pattern=_JOB_ID_PATTERN)


class ApplyTermResponse(RewriteResponse):
    question_id: int


class ManualEditRequest(BaseModel):
    paragraph_id: str = Field(..., pattern=_PID_PATTERN)
    text: str = Field(..., min_length=1, max_length=MANUAL_EDIT_MAX)

    @field_validator("text", mode="before")
    @classmethod
    def _clean(cls, v):
        # 문단은 한 줄: 줄바꿈·연속 공백을 공백 하나로 (D7-28)
        return _squash(v)


class ManualEditResponse(BaseModel):
    paragraph_id: str
    changed: bool
    text: str
    original_text: str
    previous_text: str
    edit: ParagraphEditState | None = None
    removed_citations: int = 0
    highlights: list[HighlightRecord] = Field(default_factory=list)
    highlights_removed: int = 0


class RestructureRequest(BaseModel):
    job_id: str | None = Field(None, pattern=_JOB_ID_PATTERN)


class RestructureResponse(BaseModel):
    id: int
    old_id: int
    replaced: bool
    changed_during: bool
    title: str
    created_at: str
    bookmarked: bool
    llm: LLMMeta
    removed_citations: int = 0
    used_questions: int = 0
    dropped_questions: int = 0


def _load_json_object(text: str) -> dict:
    data = json.loads(strip_code_fence(text), strict=False)
    if not isinstance(data, dict):
        raise ValueError("JSON 객체가 아님")
    return data


_CITE_RE = re.compile(r"\[\d+\]")
_PID_RE = re.compile(r"(?<![A-Za-z0-9])s\d+p\d+(?![0-9])")  # 한글 조사가 붙어도 잡도록 ASCII 경계


def parse_ask_answer(text: str) -> AskAnswer:
    """LLM 원문 → AskAnswer. 실패 시 ValueError 또는 ValidationError.

    답변에 내부 문단 id(s1p2 등)가 있으면 ValueError → 다른 모델로 넘어감.
    concept 필드는 검사하지 않는다(concepts.resolve_concept가 정리).
    """
    out = AskAnswer.model_validate(_load_json_object(text))
    if _PID_RE.search(out.answer):
        raise ValueError("답변에 문단 id가 들어 있음")
    return out


def make_rewrite_validator(original_text: str, current_text: str) -> Callable[[str], RewriteOutput]:
    """/rewrite 결과 검사 함수를 만든다 (설계 4.3절). 하나라도 걸리면 ValueError.

    7단계 D7-30: 인용 유지 기준은 "지금 글"의 [n] (직접 편집으로 지운 번호는 요구하지 않음).
    original_text 인자는 호출 호환을 위해 그대로 받는다.
    """
    cites = set(_CITE_RE.findall(current_text))
    max_len = max(3 * len(current_text), len(current_text) + 300)

    def validate(text: str) -> RewriteOutput:
        out = RewriteOutput.model_validate(_load_json_object(text))
        new = " ".join(out.text.replace("\r", " ").replace("\n", " ").split())
        if len(new) < 10:
            raise ValueError(f"고친 글이 너무 짧음({len(new)}자)")
        if len(new) > max_len:
            raise ValueError(f"고친 글이 너무 김({len(new)}자 > {max_len}자)")
        missing = cites - set(_CITE_RE.findall(new))
        if missing:
            raise ValueError(f"인용 번호가 사라짐: {sorted(missing)}")
        if _PID_RE.search(new):
            raise ValueError("고친 글에 문단 id가 들어 있음")
        if new == current_text:
            raise ValueError("고친 글이 지금 글과 같음")
        return RewriteOutput(text=new)

    return validate


def make_term_insert_validator(current_text: str, term: str) -> Callable[[str], RewriteOutput]:
    """7단계 D7-24: 용어 뜻 반영 결과 검사. 하나라도 걸리면 ValueError → 다른 모델로.

    - 줄바꿈 정리 후 10자 이상, 길이 <= max(2×지금 글, 지금 글+400)
    - 지금 글의 인용 번호 유지, 문단 id 금지, 지금 글과 달라야 함
    - 지금 글에 그 용어가 있으면 새 글에도 있어야 함(공백을 정리해 비교)
    """
    cites = set(_CITE_RE.findall(current_text))
    max_len = max(2 * len(current_text), len(current_text) + 400)
    term_sq = _squash(term or "")
    need_term = bool(term_sq) and term_sq in _squash(current_text)

    def validate(text: str) -> RewriteOutput:
        out = RewriteOutput.model_validate(_load_json_object(text))
        new = " ".join(out.text.replace("\r", " ").replace("\n", " ").split())
        if len(new) < 10:
            raise ValueError(f"고친 글이 너무 짧음({len(new)}자)")
        if len(new) > max_len:
            raise ValueError(f"고친 글이 너무 김({len(new)}자 > {max_len}자)")
        missing = cites - set(_CITE_RE.findall(new))
        if missing:
            raise ValueError(f"인용 번호가 사라짐: {sorted(missing)}")
        if _PID_RE.search(new):
            raise ValueError("고친 글에 문단 id가 들어 있음")
        if new == current_text:
            raise ValueError("고친 글이 지금 글과 같음")
        if need_term and term_sq not in new:
            raise ValueError("고친 글에 용어가 빠짐")
        return RewriteOutput(text=new)

    return validate


# ---------------------------------------------------------------------------
# 4단계: 논문·퀴즈 (4단계 설계 4절)
# ---------------------------------------------------------------------------


class Paper(BaseModel):
    """OpenAlex에서 고른 논문 1편 (n은 프롬프트 [n] 번호)."""

    n: int = Field(..., ge=1)
    openalex_id: str
    title: str = Field(..., min_length=1, max_length=300)
    url: str = Field(..., pattern=r"^https?://")
    year: int | None = None
    cited_by_count: int = 0
    type: str = ""
    is_review: bool = False
    abstract: str = Field(..., min_length=1)


PaperStatus = Literal["ok", "empty", "failed", "skipped"]


class PaperSearchInfo(BaseModel):
    status: PaperStatus
    query: str = ""
    query_source: Literal["llm", "ascii", "original"] | None = None
    papers: list[Paper] = Field(default_factory=list, max_length=5)
    count: int = 0
    reason: str | None = None
    message: str = ""
    cached: bool = False
    elapsed_ms: int = 0
    cited: list[int] = Field(default_factory=list)  # 생성 응답에서만: 본문 문단에서 쓰인 번호
    removed_citations: int = 0  # 생성 응답에서만: 지운 잘못된 [n] 개수


class PaperQuery(BaseModel):
    """검색어 변환 LLM 출력."""

    model_config = _IGNORE
    query: str


_QUERY_ALLOWED_RE = re.compile(r"^[A-Za-z0-9 \-+.'/]+$")


def parse_paper_query(text: str) -> PaperQuery:
    """LLM 원문 → PaperQuery. 하나라도 걸리면 ValueError (4단계 설계 4.3절).

    2~80자, 허용 문자 [A-Za-z0-9 -+.'/]만, 단어 1~8개, 따옴표·AND/OR 연산자 없음.
    """
    out = PaperQuery.model_validate(_load_json_object(text))
    q = " ".join(str(out.query).split())
    if not 2 <= len(q) <= 80:
        raise ValueError(f"검색어 길이({len(q)}자)가 2~80자가 아님")
    if not _QUERY_ALLOWED_RE.match(q):
        raise ValueError("검색어에 허용되지 않은 문자가 있음")
    if '"' in q:  # 허용 문자에 없어 위에서 걸리지만 의도를 분명히(아포스트로피 ' 는 허용: Bayes' theorem)
        raise ValueError("검색어에 따옴표가 있음")
    words = q.split(" ")
    if not 1 <= len(words) <= 8:
        raise ValueError(f"검색어 단어 수({len(words)})가 1~8개가 아님")
    if any(w in ("AND", "OR", "NOT") for w in words):
        raise ValueError("검색어에 연산자(AND/OR/NOT)가 있음")
    return PaperQuery(query=q)


class QuizResultRequest(BaseModel):
    attempt_no: int | None = Field(None, ge=1)
    mode: Literal["full", "review"]
    quiz_index: int = Field(..., ge=0)
    answer: StrictInt | str
    self_marked: bool | None = None

    @field_validator("answer")
    @classmethod
    def _check_answer(cls, v):
        if isinstance(v, str):
            v = v.strip()
            if not 1 <= len(v) <= 100:
                raise ValueError("단답은 1~100자여야 합니다")
        return v


class QuizResultResponse(BaseModel):
    status: Literal["saved", "already_answered", "needs_confirm"]
    attempt_no: int | None = None
    mode: Literal["full", "review"]
    quiz_index: int
    is_correct: bool
    correct_answer: int | str
    source_paragraph: str
    result: QuizAnswerRecord | None = None
    weakness: WeaknessOut | None = None
    weakness_status: Literal["created", "incremented", "reopened"] | None = None
    attempt: QuizAttemptSummary | None = None
    review_indices: list[int] | None = None
    weakness_skipped: bool = False  # 5단계: "정답 확인 필요" 문항을 틀려 약점을 기록하지 않았음


# ---------------------------------------------------------------------------
# 5단계: 데모 모드 (5단계 설계 4.1·4.2절)
# ---------------------------------------------------------------------------


class DemoKey(BaseModel):
    """캐시 맞추기 키. level은 캐시를 만든 프로필 수준(맞추기에서는 '우선'으로만 씀)."""

    topic: str = Field(..., min_length=1, max_length=100)
    scope: str = ""
    length: Literal["short", "normal"]
    level: Literal["beginner", "intermediate", "advanced"]
    include_papers: bool


class DemoSource(BaseModel):
    type: Literal["db", "eval"]
    ref: str  # "12"(materials.id) 또는 "T01_beginner_principled"


class DemoCacheFile(BaseModel):
    """demo/cache/*.json 파일 하나 = 미리 만든 자료 하나."""

    version: int = 1
    key: DemoKey
    created_at: str
    source: DemoSource
    profile: LearnerProfile
    prompt_text: str = Field(..., min_length=1)
    prompt_blocks: list[PromptBlock] = Field(..., min_length=4, max_length=4)
    papers: PaperSearchInfo | None = None
    material: Material
    llm: LLMMeta


class DemoEntryInfo(BaseModel):
    slug: str
    topic: str
    scope: str = ""
    length: Literal["short", "normal"]
    level: Literal["beginner", "intermediate", "advanced"]
    include_papers: bool
    title: str
    model: str | None = None
    created_at: str


class DemoInfo(BaseModel):
    enabled: bool
    entries: list[DemoEntryInfo] = Field(default_factory=list)
    invalid_files: list[str] = Field(default_factory=list)
    message: str = ""


class DemoHit(BaseModel):
    hit: bool
    slug: str | None = None
    level: str | None = None
    message: str = ""


PromptPreviewResponse.model_rebuild()
CreateMaterialResponse.model_rebuild()
MaterialDetail.model_rebuild()
