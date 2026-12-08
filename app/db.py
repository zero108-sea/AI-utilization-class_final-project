"""SQLite 저장소 (2단계 설계 3절).

- 파일: Settings.db_path (기본 data/app.db). 폴더가 없으면 만든다.
- 함수 호출마다 연결을 짧게 열고 닫는다(FastAPI 일반 def 라우트는 스레드풀에서 돌아
  스레드가 바뀌므로 연결을 공유하지 않음). 연결마다 foreign_keys=ON(CASCADE용).
- materials.material_json(생성 원본)은 절대 수정하지 않는다. 고친 문단은 paragraph_edits에
  쌓고, 읽을 때 _apply_edits()로 덮어써서 보여 준다.
- 4단계: 퀴즈 답은 문항마다 add_quiz_result()로 1행씩(스키마 변경 없음, user_version 1 유지).
  약점은 출처별(question/quiz) 행 그대로 저장하고, 해결 표시는 같은 concept_key 전체에 적용(D4-6).
- 7단계: user_version 2. 기존 테이블은 다시 만들지 않고 MIGRATIONS의 칸을 "없을 때만" ADD COLUMN
  (한 트랜잭션, 몇 번 실행해도 안전). 새 테이블 highlights(형광펜). 문단 글이 바뀌는 모든 경로는
  같은 트랜잭션에서 _reanchor_highlights()로 형광펜 위치를 다시 찾는다(D7-10).
"""

from __future__ import annotations

import json
import sqlite3
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, Literal, NamedTuple

from pydantic import ValidationError

from app import quiz as quizlib
from app.schemas import (
    BuiltPrompt,
    HighlightRecord,
    LearnerProfile,
    LLMMeta,
    Material,
    MaterialDetail,
    MaterialRequest,
    MaterialSummary,
    ParagraphEditState,
    ProfileUpdate,
    QuestionRecord,
    QuizAnswerRecord,
    QuizAttemptSummary,
    QuizScore,
    Weakness,
)

SCHEMA_VERSION = 2  # 7단계: 1 → 2 (칸 추가 + highlights 테이블)
MATERIAL_VERSION = 3  # 자료 JSON 스키마 버전 (1 = diagram_after, 2 = recall_answer·서버 references(D4-19), 3 = visual·overview 시각화 블록(D8-9))

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS profile (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    role             TEXT    NOT NULL CHECK (role IN ('student', 'worker')),
    major            TEXT    NOT NULL,
    level            TEXT    NOT NULL CHECK (level IN ('beginner', 'intermediate', 'advanced')),
    goal             TEXT    NOT NULL DEFAULT 'exam'    CHECK (goal IN ('exam', 'work', 'general')),
    preferred_format TEXT    NOT NULL DEFAULT 'diagram' CHECK (preferred_format IN ('diagram', 'text')),
    daily_minutes    INTEGER NOT NULL DEFAULT 30        CHECK (daily_minutes BETWEEN 1 AND 600),
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS materials (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    title             TEXT    NOT NULL,
    topic             TEXT    NOT NULL,
    scope             TEXT    NOT NULL DEFAULT '',
    length            TEXT    NOT NULL CHECK (length IN ('short', 'normal')),
    level             TEXT    NOT NULL CHECK (level IN ('beginner', 'intermediate', 'advanced')),
    category          TEXT,
    include_papers    INTEGER NOT NULL DEFAULT 0 CHECK (include_papers IN (0, 1)),
    profile_json      TEXT    NOT NULL,
    material_json     TEXT    NOT NULL,
    material_version  INTEGER NOT NULL DEFAULT 1,
    llm_provider      TEXT    NOT NULL CHECK (llm_provider IN ('gemini', 'groq')),
    llm_model         TEXT    NOT NULL,
    llm_fallback      INTEGER NOT NULL CHECK (llm_fallback IN (0, 1)),
    llm_meta_json     TEXT    NOT NULL,
    prompt_text       TEXT    NOT NULL,
    prompt_blocks_json TEXT   NOT NULL,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_materials_created ON materials (created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS weaknesses (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    concept      TEXT    NOT NULL,
    concept_key  TEXT    NOT NULL,
    source       TEXT    NOT NULL CHECK (source IN ('question', 'quiz')),
    count        INTEGER NOT NULL DEFAULT 1 CHECK (count >= 1),
    resolved     INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1)),
    material_id  INTEGER REFERENCES materials(id) ON DELETE SET NULL,
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL,
    resolved_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_weaknesses_open ON weaknesses (resolved, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_weaknesses_key  ON weaknesses (concept_key, source, resolved);

CREATE TABLE IF NOT EXISTS paragraph_edits (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    material_id    INTEGER NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    paragraph_id   TEXT    NOT NULL,
    original_text  TEXT    NOT NULL,
    new_text       TEXT    NOT NULL,
    selected_text  TEXT    NOT NULL DEFAULT '',
    llm_provider   TEXT,
    llm_model      TEXT,
    llm_meta_json  TEXT,
    prompt_text    TEXT,
    created_at     TEXT    NOT NULL,
    reverted_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_edits_material ON paragraph_edits (material_id, paragraph_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS questions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    material_id    INTEGER NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    paragraph_id   TEXT    NOT NULL,
    selected_text  TEXT    NOT NULL,
    tag            TEXT    NOT NULL CHECK (tag IN ('why', 'example', 'term')),
    answer         TEXT    NOT NULL,
    concept        TEXT,
    weakness_id    INTEGER REFERENCES weaknesses(id) ON DELETE SET NULL,
    llm_provider   TEXT,
    llm_model      TEXT,
    llm_meta_json  TEXT,
    prompt_text    TEXT,
    created_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_questions_material ON questions (material_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS quiz_results (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    material_id    INTEGER NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    attempt_no     INTEGER NOT NULL,
    mode           TEXT    NOT NULL DEFAULT 'full' CHECK (mode IN ('full', 'review')),
    quiz_index     INTEGER NOT NULL CHECK (quiz_index >= 0),
    given_answer   TEXT    NOT NULL,
    is_correct     INTEGER NOT NULL CHECK (is_correct IN (0, 1)),
    weakness_id    INTEGER REFERENCES weaknesses(id) ON DELETE SET NULL,
    created_at     TEXT    NOT NULL,
    UNIQUE (material_id, attempt_no, quiz_index)
);
CREATE INDEX IF NOT EXISTS idx_quiz_material ON quiz_results (material_id, attempt_no DESC);

CREATE TABLE IF NOT EXISTS highlights (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    material_id    INTEGER NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    paragraph_id   TEXT    NOT NULL,
    text           TEXT    NOT NULL CHECK (length(text) BETWEEN 1 AND 2000),
    start_offset   INTEGER NOT NULL CHECK (start_offset >= 0),
    end_offset     INTEGER NOT NULL CHECK (end_offset > start_offset),
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_highlights_material ON highlights (material_id, paragraph_id, start_offset);
"""

# 7단계 마이그레이션 (설계 4.1절): (테이블, 칸 이름, ADD COLUMN 정의). 칸이 없을 때만 실행.
# 새 DB·옛 DB 모두 이 경로를 거치므로 칸 순서가 같다. 테이블을 다시 만들지 않는다.
MIGRATIONS: list[tuple[str, str, str]] = [
    ("profile", "age",
     "age INTEGER CHECK (age IS NULL OR age BETWEEN 10 AND 100)"),
    ("profile", "gender",
     "gender TEXT CHECK (gender IS NULL OR gender IN ('female', 'male', 'other'))"),
    ("materials", "bookmarked",
     "bookmarked INTEGER NOT NULL DEFAULT 0 CHECK (bookmarked IN (0, 1))"),
    ("materials", "restructured_from",
     "restructured_from INTEGER"),  # 원본 id(원본은 지워지므로 FK 없음)
    ("paragraph_edits", "kind",
     "kind TEXT NOT NULL DEFAULT 'easier' CHECK (kind IN ('easier', 'term', 'manual'))"),
    ("paragraph_edits", "question_id",
     "question_id INTEGER REFERENCES questions(id) ON DELETE SET NULL"),
]

# 목록(S5) 한 줄 = materials 컬럼 + 집계 4개. last_quiz는 _last_quizzes()로 따로 계산.
_SUMMARY_SQL = """
SELECT m.id, m.title, m.topic, m.level, m.created_at, m.updated_at,
       m.llm_provider, m.llm_model, m.llm_fallback, m.bookmarked, m.restructured_from,
       (SELECT COUNT(*) FROM questions q WHERE q.material_id = m.id) AS question_count,
       (SELECT COUNT(DISTINCT e.paragraph_id) FROM paragraph_edits e
         WHERE e.material_id = m.id AND e.reverted_at IS NULL) AS edit_count,
       (SELECT COUNT(DISTINCT r.attempt_no) FROM quiz_results r WHERE r.material_id = m.id)
         AS quiz_attempt_count,
       (SELECT COUNT(*) FROM (
          SELECT r.is_correct,
                 ROW_NUMBER() OVER (PARTITION BY r.quiz_index ORDER BY r.attempt_no DESC, r.id DESC) AS rn
            FROM quiz_results r WHERE r.material_id = m.id) x
         WHERE x.rn = 1 AND x.is_correct = 0) AS review_count
FROM materials m
"""

# 복습 대상: 문항마다 가장 최근 답(attempt_no 큰 것, 같으면 id 큰 것)이 오답인 quiz_index (4단계 3.3절)
_REVIEW_SQL = """
SELECT quiz_index FROM (
  SELECT quiz_index, is_correct,
         ROW_NUMBER() OVER (PARTITION BY quiz_index ORDER BY attempt_no DESC, id DESC) AS rn
    FROM quiz_results WHERE material_id = ?)
 WHERE rn = 1 AND is_correct = 0 ORDER BY quiz_index
"""

_QUIZ_ROWS_SQL = """
SELECT id, attempt_no, mode, quiz_index, given_answer, is_correct, weakness_id, created_at
  FROM quiz_results WHERE material_id = ? ORDER BY attempt_no DESC, quiz_index
"""


class MaterialLoadError(Exception):
    """저장된 JSON이 현재 스키마로 읽히지 않음 (→ 500 LOAD_FAILED)."""


class AttemptNotFound(Exception):
    """attempt_no를 보냈는데 그 자료에 그 시도 행이 없음 (→ 404 ATTEMPT_NOT_FOUND)."""


class AttemptModeMismatch(Exception):
    """그 시도의 기존 mode와 요청 mode가 다름 (→ 409 ATTEMPT_MODE_MISMATCH)."""


class HighlightStale(Exception):
    """칠하려는 글이 지금 문단 글에 없음 (→ 409 HIGHLIGHT_STALE)."""


WeaknessStatus = Literal["created", "incremented", "reopened"]


def _col(row, name: str):
    """sqlite3.Row·dict 어느 쪽이든 컬럼이 없으면 None."""
    try:
        return row[name] if name in row.keys() else None
    except (IndexError, KeyError):
        return None


def _meta_fields(meta_json: str | None) -> tuple[bool, int | None]:
    """llm_meta_json → (fallback, elapsed_ms). NULL·깨진 값이면 (False, None) — 복원을 실패시키지 않음."""
    if not meta_json:
        return False, None
    try:
        data = json.loads(meta_json)
    except (TypeError, ValueError):
        return False, None
    if not isinstance(data, dict):
        return False, None
    elapsed = data.get("elapsed_ms")
    return bool(data.get("fallback", False)), elapsed if isinstance(elapsed, int) else None


def _quiz_record(r) -> QuizAnswerRecord:
    given, self_marked = quizlib.decode_given(r["given_answer"])
    return QuizAnswerRecord(quiz_index=r["quiz_index"], given_answer=given, self_marked=self_marked,
                            is_correct=bool(r["is_correct"]), weakness_id=r["weakness_id"],
                            created_at=r["created_at"])


def _attempt_summaries(rows, quiz_len: int) -> list[QuizAttemptSummary]:
    """quiz_results 행(attempt_no DESC, quiz_index 순) → 시도별 요약. 시도 번호 큰 것부터."""
    attempts: "OrderedDict[int, dict]" = OrderedDict()
    for r in rows:
        a = attempts.setdefault(r["attempt_no"], {
            "attempt_no": r["attempt_no"], "mode": r["mode"], "score": 0, "total": 0,
            "wrong_indices": [], "taken_at": r["created_at"], "items": []})
        a["total"] += 1
        if r["is_correct"]:
            a["score"] += 1
        else:
            a["wrong_indices"].append(r["quiz_index"])
        a["taken_at"] = max(a["taken_at"], r["created_at"])
        a["items"].append(_quiz_record(r))
    out = []
    for a in attempts.values():
        a["items"].sort(key=lambda it: it.quiz_index)
        a["wrong_indices"].sort()
        a["complete"] = a["total"] == quiz_len if a["mode"] == "full" else True
        out.append(QuizAttemptSummary(**a))
    return out


class QuizSaveResult(NamedTuple):
    record: QuizAnswerRecord
    attempt_no: int
    weakness: Weakness | None
    weakness_status: "WeaknessStatus | None"
    already: bool
    attempt: QuizAttemptSummary
    review_indices: list[int]


class EditSaveResult(NamedTuple):
    """7단계: 고침 저장 결과 + 그 문단 형광펜(다시 찾은 뒤)·지운 개수."""

    edit: ParagraphEditState
    highlights: list[HighlightRecord]
    highlights_removed: int


class RevertResult(NamedTuple):
    n: int
    highlights: list[HighlightRecord]
    highlights_removed: int


class ReplaceResult(NamedTuple):
    """7단계 재구성: 새 자료 id, 만든 시각, 원본을 지웠는지, 진행 중 원본이 바뀌었는지."""

    new_id: int
    created_at: str
    replaced: bool
    changed_during: bool


def _highlight_record(r) -> HighlightRecord:
    return HighlightRecord(id=r["id"], paragraph_id=r["paragraph_id"], text=r["text"],
                           start=r["start_offset"], end=r["end_offset"], created_at=r["created_at"])


def _occurrences(haystack: str, needle: str) -> list[int]:
    """needle이 나오는 모든 시작 위치(겹치는 등장 포함)."""
    out: list[int] = []
    if not needle:
        return out
    i = haystack.find(needle)
    while i != -1:
        out.append(i)
        i = haystack.find(needle, i + 1)
    return out


def _nearest(positions: list[int], target: float) -> int:
    """target에 가장 가까운 위치(같으면 앞쪽)."""
    return min(positions, key=lambda x: (abs(x - target), x))


def _question_record(r) -> QuestionRecord:
    fallback, elapsed = _meta_fields(_col(r, "llm_meta_json"))
    provider = _col(r, "llm_provider")
    return QuestionRecord(
        id=r["id"], paragraph_id=r["paragraph_id"], selected_text=r["selected_text"],
        tag=r["tag"], answer=r["answer"], concept=r["concept"], llm_model=r["llm_model"],
        created_at=r["created_at"], weakness_id=_col(r, "weakness_id"),
        llm_provider=provider if provider in ("gemini", "groq") else None,
        llm_fallback=fallback, elapsed_ms=elapsed,
    )


class Database:
    def __init__(self, path: Path | str, now: Callable[[], datetime] = datetime.now):
        self.path = Path(path)
        self._now = now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    # ------------------------------------------------------------------ 기본
    def _ts(self) -> str:
        return self._now().isoformat(timespec="seconds")

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """with db.connect() as conn: ... → 성공하면 커밋, 예외면 롤백, 항상 닫기."""
        conn = self._open()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        conn = self._open()
        try:
            conn.executescript(SCHEMA_SQL)  # CREATE ... IF NOT EXISTS만 (기존 테이블은 그대로)
            self._migrate(conn)
            conn.execute("PRAGMA journal_mode = WAL")
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """7단계: MIGRATIONS의 칸이 없을 때만 ADD COLUMN + user_version, 한 트랜잭션(멱등).

        BEGIN IMMEDIATE로 쓰기 잠금을 먼저 잡고 칸 목록을 읽으므로, 두 프로세스가 동시에 열어도
        같은 칸을 두 번 더하지 않는다. 중간에 실패하면 전부 롤백 → 옛 스키마 그대로.
        """
        conn.execute("BEGIN IMMEDIATE")
        try:
            for table, column, ddl in MIGRATIONS:
                cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if column not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    # ------------------------------------------------------------------ 프로필
    def get_profile(self) -> tuple[LearnerProfile, str] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM profile WHERE id = 1").fetchone()
        if row is None:
            return None
        profile = LearnerProfile(
            role=row["role"], major=row["major"], level=row["level"], goal=row["goal"],
            preferred_format=row["preferred_format"], daily_minutes=row["daily_minutes"],
            age=_col(row, "age"), gender=_col(row, "gender"),
        )
        return profile, row["updated_at"]

    def save_profile(self, p: LearnerProfile | ProfileUpdate) -> str:
        """프로필 저장(행 1개). updated_at 반환. 처음이면 created_at도 기록.

        6단계 D6-5·D6-8: level·goal이 None이면 처음(INSERT)은 자리값 intermediate·general,
        갱신(UPDATE)은 기존 값 유지. 나머지 칸은 전체 교체. LearnerProfile도 그대로 받는다.
        """
        ts = self._ts()
        level = p.level
        goal = p.goal
        # 7단계 D7-3: age·gender는 키가 있을 때만 바꾼다(null이면 지움). 키가 없으면 기존 값 유지.
        fields = getattr(p, "model_fields_set", set())
        set_age = "age" in fields
        set_gender = "gender" in fields
        age = getattr(p, "age", None) if set_age else None
        gender = getattr(p, "gender", None) if set_gender else None
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO profile (id, role, major, level, goal, preferred_format,
                                        daily_minutes, created_at, updated_at, age, gender)
                   VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       role = excluded.role, major = excluded.major,
                       level = COALESCE(?, profile.level),
                       goal = COALESCE(?, profile.goal),
                       preferred_format = excluded.preferred_format,
                       daily_minutes = excluded.daily_minutes, updated_at = excluded.updated_at,
                       age = CASE WHEN ? THEN excluded.age ELSE profile.age END,
                       gender = CASE WHEN ? THEN excluded.gender ELSE profile.gender END""",
                (p.role, p.major, level or "intermediate", goal or "general",
                 p.preferred_format, p.daily_minutes, ts, ts, age, gender, level, goal,
                 1 if set_age else 0, 1 if set_gender else 0),
            )
        return ts

    def has_materials(self) -> bool:
        """자료가 1개 이상인지 (6단계 D6-5: last_choice.level을 보여 줄지 정할 때)."""
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM materials LIMIT 1").fetchone()
        return row is not None

    # ------------------------------------------------------------------ 약점
    @staticmethod
    def _weakness(row: sqlite3.Row) -> Weakness:
        return Weakness(id=row["id"], concept=row["concept"], source=row["source"],
                        count=row["count"], resolved=bool(row["resolved"]),
                        updated_at=row["updated_at"], concept_key=row["concept_key"] or "")

    def list_open_weaknesses(self) -> list[Weakness]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM weaknesses WHERE resolved = 0 ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        return [self._weakness(r) for r in rows]

    def list_weaknesses_by_key(self, concept_key: str) -> list[Weakness]:
        """같은 개념(concept_key)의 행 전부(해결 여부 무관). PATCH 응답의 묶인 줄용."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM weaknesses WHERE concept_key = ? ORDER BY updated_at DESC, id DESC",
                (concept_key,)).fetchall()
        return [self._weakness(r) for r in rows]

    def set_weakness_resolved(self, wid: int, resolved: bool) -> Weakness | None:
        """해결 표시/되돌리기 — 4단계부터 그 행과 concept_key가 같은 모든 행(질문·퀴즈)에 적용(D4-6).

        updated_at(최근 순 기준)은 바꾸지 않고 resolved_at만 기록. 반환은 wid 행.
        """
        with self.connect() as conn:
            cur = conn.execute(
                """UPDATE weaknesses SET resolved = ?, resolved_at = ?
                    WHERE concept_key = (SELECT concept_key FROM weaknesses WHERE id = ?)""",
                (1 if resolved else 0, self._ts() if resolved else None, wid),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM weaknesses WHERE id = ?", (wid,)).fetchone()
        return self._weakness(row)

    # ------------------------------------------------------------------ 자료 저장
    def save_material(self, req: MaterialRequest, profile: LearnerProfile, material: Material,
                      meta: LLMMeta, built: BuiltPrompt, *,
                      last_choice: tuple[str, str] | None = None) -> tuple[int, str]:
        """검증 통과한 자료 + 프롬프트 로그를 한 트랜잭션으로 저장. (id, created_at) 반환.

        6단계 D6-4: last_choice=(level, goal)이 있으면 같은 트랜잭션에서 profile의
        level·goal을 갱신한다(S2 "마지막 선택"). profile.updated_at은 바꾸지 않는다.
        """
        ts = self._ts()
        with self.connect() as conn:
            cur = conn.execute(
                """INSERT INTO materials (title, topic, scope, length, level, category, include_papers,
                       profile_json, material_json, material_version,
                       llm_provider, llm_model, llm_fallback, llm_meta_json,
                       prompt_text, prompt_blocks_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    material.title, req.topic, req.scope, req.length, profile.level,
                    1 if req.include_papers else 0,
                    profile.model_dump_json(), material.model_dump_json(), MATERIAL_VERSION,
                    meta.provider, meta.model, 1 if meta.fallback else 0, meta.model_dump_json(),
                    built.full_text,
                    json.dumps([b.model_dump() for b in built.blocks], ensure_ascii=False),
                    ts, ts,
                ),
            )
            mid = int(cur.lastrowid)
            if last_choice is not None:
                conn.execute("UPDATE profile SET level = ?, goal = ? WHERE id = 1",
                             (last_choice[0], last_choice[1]))
        return mid, ts

    # ------------------------------------------------------------------ 목록
    @staticmethod
    def _last_quizzes(conn: sqlite3.Connection, mid: int | None = None) -> dict[int, QuizScore]:
        """자료별 가장 최근 "끝까지 푼" mode='full' 시도 점수 (D4-4: 중간에 그만둔 시도는 제외)."""
        sql = """SELECT r.material_id, r.attempt_no, SUM(r.is_correct) AS score, COUNT(*) AS total,
                        MAX(r.created_at) AS taken_at
                 FROM quiz_results r JOIN materials m ON m.id = r.material_id
                 WHERE r.mode = 'full' {where}
                 GROUP BY r.material_id, r.attempt_no
                 HAVING COUNT(*) = json_array_length(m.material_json, '$.quiz')
                 ORDER BY r.material_id, r.attempt_no"""
        if mid is None:
            rows = conn.execute(sql.format(where="")).fetchall()
        else:
            rows = conn.execute(sql.format(where="AND r.material_id = ?"), (mid,)).fetchall()
        out: dict[int, QuizScore] = {}
        for r in rows:  # attempt_no 오름차순 → 마지막 것이 최신
            out[r["material_id"]] = QuizScore(attempt_no=r["attempt_no"], score=r["score"] or 0,
                                              total=r["total"], taken_at=r["taken_at"])
        return out

    @staticmethod
    def _summary(row: sqlite3.Row, last_quiz: QuizScore | None) -> MaterialSummary:
        return MaterialSummary(
            id=row["id"], title=row["title"], topic=row["topic"], level=row["level"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            llm_provider=row["llm_provider"], llm_model=row["llm_model"],
            llm_fallback=bool(row["llm_fallback"]),
            question_count=row["question_count"], edit_count=row["edit_count"],
            last_quiz=last_quiz,
            review_count=row["review_count"] or 0, quiz_attempt_count=row["quiz_attempt_count"] or 0,
            bookmarked=bool(_col(row, "bookmarked")), restructured_from=_col(row, "restructured_from"),
        )

    def list_materials(self) -> list[MaterialSummary]:
        with self.connect() as conn:
            rows = conn.execute(_SUMMARY_SQL + " ORDER BY m.created_at DESC, m.id DESC").fetchall()
            quizzes = self._last_quizzes(conn)
        return [self._summary(r, quizzes.get(r["id"])) for r in rows]

    def _get_summary(self, conn: sqlite3.Connection, mid: int) -> MaterialSummary | None:
        row = conn.execute(_SUMMARY_SQL + " WHERE m.id = ?", (mid,)).fetchone()
        if row is None:
            return None
        return self._summary(row, self._last_quizzes(conn, mid).get(mid))

    # ------------------------------------------------------------------ 상세
    @staticmethod
    def _apply_edits(material: Material, rows) -> tuple[Material, dict[str, ParagraphEditState]]:
        """원본을 깊은 복사해 활성 고침(문단별 최신 1개)의 new_text로 덮어쓴다.

        rows: reverted_at IS NULL인 paragraph_edits 행(created_at, id 오름차순).
        original_text는 항상 생성 원문(material_json의 글).
        """
        current = material.model_copy(deep=True)
        paras = {p.id: p for s in current.sections for p in s.paragraphs}
        originals = {p.id: p.text for s in material.sections for p in s.paragraphs}

        grouped: "OrderedDict[str, list]" = OrderedDict()
        for r in rows:
            grouped.setdefault(r["paragraph_id"], []).append(r)

        edits: dict[str, ParagraphEditState] = {}
        for pid, items in grouped.items():
            if pid not in paras:  # 자료에 없는 문단 id면 무시
                continue
            latest = max(items, key=lambda r: (r["created_at"], r["id"]))
            paras[pid].text = latest["new_text"]
            fallback, _ = _meta_fields(_col(latest, "llm_meta_json"))
            edits[pid] = ParagraphEditState(
                original_text=originals[pid], edit_count=len(items),
                last_edited_at=latest["created_at"], edit_id=latest["id"],
                llm_model=_col(latest, "llm_model"), llm_fallback=fallback,
                kind=_col(latest, "kind") or "easier", question_id=_col(latest, "question_id"),
            )
        return current, edits

    def get_material_detail(self, mid: int) -> MaterialDetail | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM materials WHERE id = ?", (mid,)).fetchone()
            if row is None:
                return None
            edit_rows = conn.execute(
                """SELECT id, paragraph_id, new_text, created_at, llm_model, llm_meta_json,
                          kind, question_id
                   FROM paragraph_edits
                   WHERE material_id = ? AND reverted_at IS NULL
                   ORDER BY created_at, id""", (mid,)).fetchall()
            hl_rows = conn.execute(
                "SELECT * FROM highlights WHERE material_id = ? ORDER BY start_offset, id",
                (mid,)).fetchall()
            q_rows = conn.execute(
                """SELECT * FROM questions WHERE material_id = ?
                   ORDER BY created_at DESC, id DESC""", (mid,)).fetchall()
            quiz_rows = conn.execute(_QUIZ_ROWS_SQL, (mid,)).fetchall()
            review = [r["quiz_index"] for r in conn.execute(_REVIEW_SQL, (mid,)).fetchall()]

        try:
            original = Material.model_validate_json(row["material_json"])
            profile = LearnerProfile.model_validate_json(row["profile_json"])
            meta = LLMMeta.model_validate_json(row["llm_meta_json"])
            material, edits = self._apply_edits(original, edit_rows)
            questions = [_question_record(r) for r in q_rows]
            highlights = [_highlight_record(r) for r in hl_rows]
        except (ValidationError, ValueError) as exc:
            raise MaterialLoadError(f"material id={mid}: {type(exc).__name__}") from exc

        # 7단계: 질문별로 반영한 활성 고침의 문단 id (되돌리면 빠짐)
        applied: dict[int, list[str]] = {}
        for r in edit_rows:
            qid = _col(r, "question_id")
            if qid is not None and r["paragraph_id"] not in applied.setdefault(qid, []):
                applied[qid].append(r["paragraph_id"])
        for q in questions:
            q.applied_pids = applied.get(q.id, [])
        # 형광펜: 문단 순서(자료 안 순서), 위치 순
        order = {p.id: i for i, p in enumerate(p for s in original.sections for p in s.paragraphs)}
        highlights.sort(key=lambda h: (order.get(h.paragraph_id, len(order)), h.start, h.id))

        return MaterialDetail(
            id=row["id"], title=row["title"], topic=row["topic"], scope=row["scope"],
            length=row["length"], level=row["level"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            profile=profile, llm=meta, material=material, edits=edits, questions=questions,
            quiz_attempts=_attempt_summaries(quiz_rows, len(original.quiz)),
            include_papers=bool(row["include_papers"]), review_indices=review,
            bookmarked=bool(_col(row, "bookmarked")), restructured_from=_col(row, "restructured_from"),
            highlights=highlights,
        )

    # ------------------------------------------------------------------ 이름 바꾸기·삭제
    def rename_material(self, mid: int, title: str) -> MaterialSummary | None:
        """materials.title·updated_at만 바꾼다(material_json 안의 title은 그대로)."""
        with self.connect() as conn:
            cur = conn.execute("UPDATE materials SET title = ?, updated_at = ? WHERE id = ?",
                               (title, self._ts(), mid))
            if cur.rowcount == 0:
                return None
            return self._get_summary(conn, mid)

    def set_bookmark(self, mid: int, on: bool) -> bool:
        """7단계 D7-14·D7-15: 북마크 켜기/끄기(멱등). updated_at은 바꾸지 않는다. 자료가 없으면 False."""
        with self.connect() as conn:
            cur = conn.execute("UPDATE materials SET bookmarked = ? WHERE id = ?", (1 if on else 0, mid))
            return cur.rowcount > 0

    def delete_material(self, mid: int) -> bool:
        """하위 기록(질문·고친 문단·퀴즈 결과·형광펜)은 CASCADE로 삭제, 약점은 material_id만 NULL."""
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM materials WHERE id = ?", (mid,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ 3단계: 질문·약점
    def upsert_weakness(self, conn: sqlite3.Connection, concept: str, concept_key: str,
                        source: Literal["question", "quiz"], material_id: int,
                        now: str | None = None) -> tuple[Weakness, WeaknessStatus]:
        """같은 (concept_key, source)는 1행: 있으면 횟수 +1(해결됨이면 다시 미해결), 없으면 새 행.

        호출자의 연결·트랜잭션 안에서 돈다(4단계 /quiz-result도 source="quiz"로 재사용).
        표시 이름(concept)은 처음 만들 때 값을 유지한다.
        """
        ts = now or self._ts()
        row = conn.execute(
            """SELECT id, resolved FROM weaknesses
               WHERE concept_key = ? AND source = ?
               ORDER BY resolved ASC, updated_at DESC, id DESC LIMIT 1""",
            (concept_key, source)).fetchone()
        if row is None:
            cur = conn.execute(
                """INSERT INTO weaknesses (concept, concept_key, source, count, resolved, material_id,
                                           created_at, updated_at)
                   VALUES (?, ?, ?, 1, 0, ?, ?, ?)""",
                (concept, concept_key, source, material_id, ts, ts))
            wid, status = int(cur.lastrowid), "created"
        else:
            wid = row["id"]
            status = "reopened" if row["resolved"] else "incremented"
            conn.execute(
                """UPDATE weaknesses
                      SET count = count + 1, resolved = 0, resolved_at = NULL, updated_at = ?,
                          material_id = ?
                    WHERE id = ?""", (ts, material_id, wid))
        w = conn.execute("SELECT * FROM weaknesses WHERE id = ?", (wid,)).fetchone()
        return self._weakness(w), status  # type: ignore[return-value]

    def add_question(self, mid: int, pid: str, selected_text: str, tag: str, answer: str,
                     concept: str, concept_key: str, meta: LLMMeta,
                     prompt_text: str) -> tuple[QuestionRecord, Weakness, WeaknessStatus]:
        """질문 행 + 약점 upsert + materials.updated_at을 한 트랜잭션으로 (3단계 설계 3.3절).

        BEGIN IMMEDIATE로 쓰기 잠금을 먼저 잡아, 같은 개념을 동시에 물어도 약점 행이 둘로 갈라지지 않게 한다.
        실패하면(예: 자료가 그새 삭제돼 외래키 오류) 전부 롤백 → sqlite3.Error를 그대로 올린다.
        """
        ts = self._ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            weakness, status = self.upsert_weakness(conn, concept, concept_key, "question", mid, ts)
            cur = conn.execute(
                """INSERT INTO questions (material_id, paragraph_id, selected_text, tag, answer, concept,
                                         weakness_id, llm_provider, llm_model, llm_meta_json,
                                         prompt_text, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (mid, pid, selected_text, tag, answer, concept, weakness.id, meta.provider, meta.model,
                 meta.model_dump_json(), prompt_text, ts))
            qid = int(cur.lastrowid)
            conn.execute("UPDATE materials SET updated_at = ? WHERE id = ?", (ts, mid))
            q = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
            record = _question_record(q)
        return record, weakness, status

    # ------------------------------------------------------------------ 3단계: 고친 문단
    def save_paragraph_edit(self, mid: int, pid: str, previous_text: str, new_text: str,
                            selected_text: str, meta: LLMMeta | None, prompt_text: str | None,
                            original_text: str, *, kind: str = "easier",
                            question_id: int | None = None) -> EditSaveResult:
        """고침 1번 = 1행 (7단계: 더 쉽게·용어 뜻·직접 편집 공용). 한 트랜잭션으로
        INSERT + 형광펜 다시 찾기(previous_text → new_text) + materials.updated_at.

        original_text 컬럼에는 이번 고침 직전 글(previous_text)을 저장.
        인자 original_text(생성 원문)는 반환값 채우기용(화면 "원문 비교" 왼쪽).
        meta·prompt_text는 직접 편집(kind="manual")이면 None → llm_* 칸 NULL.
        """
        ts = self._ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """INSERT INTO paragraph_edits (material_id, paragraph_id, original_text, new_text,
                                               selected_text, llm_provider, llm_model, llm_meta_json,
                                               prompt_text, created_at, kind, question_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (mid, pid, previous_text, new_text, selected_text or "",
                 meta.provider if meta else None, meta.model if meta else None,
                 meta.model_dump_json() if meta else None, prompt_text, ts, kind, question_id))
            eid = int(cur.lastrowid)
            highlights, removed = self._reanchor_highlights(conn, mid, pid, previous_text, new_text, ts)
            conn.execute("UPDATE materials SET updated_at = ? WHERE id = ?", (ts, mid))
            count = conn.execute(
                """SELECT COUNT(*) FROM paragraph_edits
                   WHERE material_id = ? AND paragraph_id = ? AND reverted_at IS NULL""",
                (mid, pid)).fetchone()[0]
        edit = ParagraphEditState(original_text=original_text, edit_count=int(count),
                                  last_edited_at=ts, edit_id=eid,
                                  llm_model=meta.model if meta else None,
                                  llm_fallback=bool(meta.fallback) if meta else False,
                                  kind=kind, question_id=question_id)  # type: ignore[arg-type]
        return EditSaveResult(edit, highlights, removed)

    def add_paragraph_edit(self, mid: int, pid: str, previous_text: str, new_text: str,
                           selected_text: str, meta: LLMMeta, prompt_text: str,
                           original_text: str) -> ParagraphEditState:
        """"더 쉽게" 1번 = 1행 (3단계 이름 호환). save_paragraph_edit(kind="easier")의 .edit."""
        return self.save_paragraph_edit(mid, pid, previous_text, new_text, selected_text, meta,
                                        prompt_text, original_text, kind="easier").edit

    def revert_paragraph_full(self, mid: int, pid: str, *, current_text: str | None = None,
                              original_text: str | None = None) -> RevertResult:
        """그 문단의 활성 고침 전부에 reverted_at을 찍는다(행은 지우지 않음).

        7단계: 두 글이 주어지면 같은 트랜잭션에서 형광펜을 지금 글 → 처음 원문으로 다시 찾는다.
        """
        ts = self._ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """UPDATE paragraph_edits SET reverted_at = ?
                   WHERE material_id = ? AND paragraph_id = ? AND reverted_at IS NULL""",
                (ts, mid, pid))
            n = cur.rowcount
            removed = 0
            if n > 0:
                if current_text is not None and original_text is not None:
                    _, removed = self._reanchor_highlights(conn, mid, pid, current_text, original_text, ts)
                conn.execute("UPDATE materials SET updated_at = ? WHERE id = ?", (ts, mid))
            highlights = self._list_highlights(conn, mid, pid)
        return RevertResult(n, highlights, removed)

    def revert_paragraph(self, mid: int, pid: str, *, current_text: str | None = None,
                         original_text: str | None = None) -> int:
        """되돌린 행 수만 돌려준다(3단계 이름 호환)."""
        return self.revert_paragraph_full(mid, pid, current_text=current_text,
                                          original_text=original_text).n

    # ------------------------------------------------------------------ 7단계: 형광펜
    @staticmethod
    def _list_highlights(conn: sqlite3.Connection, mid: int, pid: str | None = None) -> list[HighlightRecord]:
        if pid is None:
            rows = conn.execute(
                "SELECT * FROM highlights WHERE material_id = ? ORDER BY paragraph_id, start_offset, id",
                (mid,)).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM highlights WHERE material_id = ? AND paragraph_id = ?
                   ORDER BY start_offset, id""", (mid, pid)).fetchall()
        return [_highlight_record(r) for r in rows]

    def list_highlights(self, mid: int, pid: str | None = None) -> list[HighlightRecord]:
        with self.connect() as conn:
            return self._list_highlights(conn, mid, pid)

    @staticmethod
    def _merge_into(conn: sqlite3.Connection, mid: int, pid: str, text_now: str,
                    start: int, end: int, ts: str, created_at: str | None = None) -> tuple[int, int]:
        """[start, end)와 겹치거나 맞닿은 그 문단 형광펜을 지우고 합친 범위 1행을 넣는다.

        (새 행 id, 지운 기존 행 수). 호출자 트랜잭션 안.
        """
        rows = conn.execute(
            """SELECT id, start_offset, end_offset, created_at FROM highlights
               WHERE material_id = ? AND paragraph_id = ? ORDER BY start_offset, id""",
            (mid, pid)).fetchall()
        s, e = start, end
        absorbed: list[int] = []
        changed = True
        while changed:  # 합친 범위가 넓어지면 새로 맞닿는 것도 함께
            changed = False
            for r in rows:
                if r["id"] in absorbed:
                    continue
                if r["start_offset"] <= e and r["end_offset"] >= s:
                    absorbed.append(r["id"])
                    s, e = min(s, r["start_offset"]), max(e, r["end_offset"])
                    changed = True
        if absorbed:
            conn.execute(f"DELETE FROM highlights WHERE id IN ({','.join('?' * len(absorbed))})", absorbed)
        s, e = max(0, s), min(len(text_now), e)
        cur = conn.execute(
            """INSERT INTO highlights (material_id, paragraph_id, text, start_offset, end_offset,
                                       created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (mid, pid, text_now[s:e], s, e, created_at or ts, ts))
        return int(cur.lastrowid), len(absorbed)

    def add_highlight(self, mid: int, pid: str, current_text: str, text: str,
                      start_hint: int) -> tuple[HighlightRecord, list[HighlightRecord], int]:
        """형광펜 칠하기 (설계 3.5절). 지금 문단 글에서 text를 start_hint 근처로 찾고(정확히 맞으면 그 자리,
        아니면 가장 가까운 등장), 겹치거나 맞닿은 기존 형광펜과 합쳐 1행으로 저장.

        반환 (새 행, 그 문단 형광펜 목록, 합쳐서 지운 기존 행 수). 글이 없으면 HighlightStale.
        """
        positions = _occurrences(current_text, text)
        if not positions:
            raise HighlightStale(pid)
        start = start_hint if start_hint in positions else _nearest(positions, start_hint)
        ts = self._ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            hid, merged = self._merge_into(conn, mid, pid, current_text, start, start + len(text), ts)
            conn.execute("UPDATE materials SET updated_at = ? WHERE id = ?", (ts, mid))
            row = conn.execute("SELECT * FROM highlights WHERE id = ?", (hid,)).fetchone()
            items = self._list_highlights(conn, mid, pid)
        return _highlight_record(row), items, merged

    def delete_highlight(self, mid: int, hid: int) -> bool:
        """그 자료의 형광펜이면 지우고 True. 없거나 다른 자료 것이면 False."""
        ts = self._ts()
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM highlights WHERE id = ? AND material_id = ?", (hid, mid))
            if cur.rowcount == 0:
                return False
            conn.execute("UPDATE materials SET updated_at = ? WHERE id = ?", (ts, mid))
        return True

    def _reanchor_highlights(self, conn: sqlite3.Connection, mid: int, pid: str, old_text: str,
                             new_text: str, ts: str | None = None) -> tuple[list[HighlightRecord], int]:
        """문단 글이 old_text → new_text로 바뀔 때 형광펜 다시 찾기 (D7-10, 호출자 트랜잭션 안).

        ① 같은 위치에 같은 글이면 그대로 ② 아니면 새 글에서 같은 글이 나오는 곳 중
        옛 위치 비율(start/옛 길이 × 새 길이)에 가장 가까운 곳 ③ 없으면 삭제.
        옮긴 뒤 겹치거나 맞닿은 것은 하나로 합친다(지운 개수에는 넣지 않음).
        반환 (그 문단 형광펜 목록, 글이 없어 지운 개수).
        """
        ts = ts or self._ts()
        rows = conn.execute(
            """SELECT id, text, start_offset, end_offset, created_at FROM highlights
               WHERE material_id = ? AND paragraph_id = ? ORDER BY start_offset, id""",
            (mid, pid)).fetchall()
        if not rows:
            return [], 0
        removed = 0
        kept: list[tuple[int, int, int, str]] = []  # (id, start, end, created_at)
        old_len = max(len(old_text), 1)
        for r in rows:
            text, start = r["text"], r["start_offset"]
            if new_text[start:start + len(text)] == text:
                kept.append((r["id"], start, start + len(text), r["created_at"]))
                continue
            positions = _occurrences(new_text, text)
            if not positions:
                conn.execute("DELETE FROM highlights WHERE id = ?", (r["id"],))
                removed += 1
                continue
            pos = _nearest(positions, start / old_len * len(new_text))
            conn.execute("UPDATE highlights SET start_offset = ?, end_offset = ?, updated_at = ? WHERE id = ?",
                         (pos, pos + len(text), ts, r["id"]))
            kept.append((r["id"], pos, pos + len(text), r["created_at"]))

        # 옮긴 결과가 겹치거나 맞닿으면 합친다
        kept.sort(key=lambda k: (k[1], k[0]))
        groups: list[list[tuple[int, int, int, str]]] = []
        for k in kept:
            if groups and k[1] <= max(g[2] for g in groups[-1]):
                groups[-1].append(k)
            else:
                groups.append([k])
        for g in groups:
            if len(g) == 1:
                continue
            ids = [k[0] for k in g]
            s, e = min(k[1] for k in g), max(k[2] for k in g)
            first = min(g, key=lambda k: k[0])
            conn.execute(f"DELETE FROM highlights WHERE id IN ({','.join('?' * len(ids))})", ids)
            conn.execute(
                """INSERT INTO highlights (material_id, paragraph_id, text, start_offset, end_offset,
                                           created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (mid, pid, new_text[s:e], s, e, first[3], ts))
        return self._list_highlights(conn, mid, pid), removed

    # ------------------------------------------------------------------ 7단계: 질문 1개·재구성
    def get_question(self, mid: int, qid: int) -> QuestionRecord | None:
        """그 자료의 질문 1개. 없거나 다른 자료 질문이면 None."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM questions WHERE id = ? AND material_id = ?",
                               (qid, mid)).fetchone()
        return _question_record(row) if row is not None else None

    def replace_material(self, old_id: int, req: MaterialRequest, profile: LearnerProfile,
                         material: Material, meta: LLMMeta, built: BuiltPrompt, *, title: str,
                         bookmarked: bool, expected_updated_at: str) -> ReplaceResult:
        """재구성 저장 (D7-33): 새 자료 INSERT + 약점 연결 옮기기 + 원본 DELETE를 한 트랜잭션으로.

        원본이 이미 없으면 새 자료만 저장(replaced=False, D7-41). 원본 updated_at이 시작 때와 다르면
        changed_during=True(D7-40, 그래도 교체). 예외면 전부 롤백 → 원본 그대로.
        """
        ts = self._ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT updated_at FROM materials WHERE id = ?", (old_id,)).fetchone()
            cur = conn.execute(
                """INSERT INTO materials (title, topic, scope, length, level, category, include_papers,
                       profile_json, material_json, material_version,
                       llm_provider, llm_model, llm_fallback, llm_meta_json,
                       prompt_text, prompt_blocks_json, created_at, updated_at,
                       bookmarked, restructured_from)
                   VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    title, req.topic, req.scope, req.length, profile.level,
                    1 if req.include_papers else 0,
                    profile.model_dump_json(), material.model_dump_json(), MATERIAL_VERSION,
                    meta.provider, meta.model, 1 if meta.fallback else 0, meta.model_dump_json(),
                    built.full_text,
                    json.dumps([b.model_dump() for b in built.blocks], ensure_ascii=False),
                    ts, ts, 1 if bookmarked else 0, old_id,
                ),
            )
            new_id = int(cur.lastrowid)
            replaced = old is not None
            changed = replaced and old["updated_at"] != expected_updated_at
            if replaced:
                conn.execute("UPDATE weaknesses SET material_id = ? WHERE material_id = ?", (new_id, old_id))
                conn.execute("DELETE FROM materials WHERE id = ?", (old_id,))
        return ReplaceResult(new_id, ts, replaced, bool(changed))

    # ------------------------------------------------------------------ 4단계: 퀴즈 결과
    def add_quiz_result(self, mid: int, attempt_no: int | None, mode: Literal["full", "review"],
                        quiz_index: int, given_json: str, is_correct: bool, concept: str,
                        concept_key: str, *, record_weakness: bool = True) -> QuizSaveResult:
        """문항 답 1개 저장 (4단계 설계 3.3절). 한 연결·한 트랜잭션, 첫 문장 BEGIN IMMEDIATE.

        - attempt_no=None → 새 시도 번호 MAX+1. 있으면 그 시도가 있는지(AttemptNotFound)·mode가 같은지
          (AttemptModeMismatch) 확인.
        - 같은 (attempt_no, quiz_index)가 이미 있으면 그 행을 돌려준다(already=True, 약점 변화 없음).
        - 오답이면 upsert_weakness(source="quiz"). record_weakness=False("정답 확인 필요" 문항, D5-28)면
          약점만 건너뛰고 결과는 저장. INSERT + materials.updated_at 갱신.
        예외가 나면 전부 롤백(sqlite3.Error는 그대로 올림).
        """
        ts = self._ts()
        weakness: Weakness | None = None
        status: WeaknessStatus | None = None
        already = False
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = None
            if attempt_no is None:
                attempt_no = int(conn.execute(
                    "SELECT COALESCE(MAX(attempt_no), 0) + 1 FROM quiz_results WHERE material_id = ?",
                    (mid,)).fetchone()[0])
            else:
                modes = {r[0] for r in conn.execute(
                    "SELECT DISTINCT mode FROM quiz_results WHERE material_id = ? AND attempt_no = ?",
                    (mid, attempt_no)).fetchall()}
                if not modes:
                    raise AttemptNotFound(attempt_no)
                if mode not in modes:
                    raise AttemptModeMismatch(attempt_no)
                existing = conn.execute(
                    """SELECT * FROM quiz_results
                        WHERE material_id = ? AND attempt_no = ? AND quiz_index = ?""",
                    (mid, attempt_no, quiz_index)).fetchone()

            if existing is not None:
                already = True
                row = existing
            else:
                if not is_correct and record_weakness:
                    weakness, status = self.upsert_weakness(conn, concept, concept_key, "quiz", mid, ts)
                cur = conn.execute(
                    """INSERT INTO quiz_results (material_id, attempt_no, mode, quiz_index, given_answer,
                                                is_correct, weakness_id, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (mid, attempt_no, mode, quiz_index, given_json, 1 if is_correct else 0,
                     weakness.id if weakness else None, ts))
                conn.execute("UPDATE materials SET updated_at = ? WHERE id = ?", (ts, mid))
                row = conn.execute("SELECT * FROM quiz_results WHERE id = ?",
                                   (int(cur.lastrowid),)).fetchone()

            quiz_len = conn.execute(
                "SELECT json_array_length(material_json, '$.quiz') FROM materials WHERE id = ?",
                (mid,)).fetchone()
            rows = conn.execute(
                """SELECT id, attempt_no, mode, quiz_index, given_answer, is_correct, weakness_id,
                          created_at
                     FROM quiz_results WHERE material_id = ? AND attempt_no = ?
                    ORDER BY attempt_no DESC, quiz_index""", (mid, attempt_no)).fetchall()
            review = [r["quiz_index"] for r in conn.execute(_REVIEW_SQL, (mid,)).fetchall()]

        attempt = _attempt_summaries(rows, int(quiz_len[0] or 0) if quiz_len else 0)[0]
        return QuizSaveResult(record=_quiz_record(row), attempt_no=attempt_no, weakness=weakness,
                              weakness_status=status, already=already, attempt=attempt,
                              review_indices=review)
