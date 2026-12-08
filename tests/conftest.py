"""공통 장치: 가짜 LLM 서버(httpx.MockTransport), 가짜 sleep, 테스트용 Settings.

실제 Gemini/Groq 호출과 실제 대기는 하지 않는다.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"

TEST_GEMINI_KEY = "TEST-GEMINI-KEY-abc123xyz"
TEST_GROQ_KEY = "TEST-GROQ-KEY-qwe789rty"
TEST_GEMINI_MODEL = "gemini-test-model"
TEST_GROQ_MODEL = "groq-test-model"


@pytest.fixture(autouse=True)
def _no_real_keys(monkeypatch):
    """.env나 셸 환경변수의 실제 키가 테스트에 섞이지 않게 비운다."""
    for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "GEMINI_MODEL", "GROQ_MODEL", "DEMO_MODE",
              "OPENALEX_API_KEY"):
        monkeypatch.setenv(k, "")


class RealNetworkBlocked(AssertionError):
    """테스트 중 실제 네트워크(httpx 기본 transport)로 나가려 했음."""


@pytest.fixture(autouse=True)
def _block_real_network(monkeypatch):
    """안전망: httpx 실제 transport를 막는다(MockTransport·TestClient transport는 영향 없음).

    실제 Gemini/Groq/OpenAlex 호출이 하나라도 생기면 즉시 실패한다.
    """
    def _sync(self, request):
        raise RealNetworkBlocked(f"실제 네트워크 호출 시도: {request.url.host}")

    async def _async(self, request):
        raise RealNetworkBlocked(f"실제 네트워크 호출 시도: {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _sync)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _async)


@pytest.fixture
def material_dict() -> dict:
    return json.loads((FIXTURES / "material_ok.json").read_text(encoding="utf-8"))


@pytest.fixture
def material_text(material_dict) -> str:
    return json.dumps(material_dict, ensure_ascii=False)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        gemini_api_key=TEST_GEMINI_KEY,
        gemini_model=TEST_GEMINI_MODEL,
        groq_api_key=TEST_GROQ_KEY,
        groq_model=TEST_GROQ_MODEL,
    )


class FakeSleep:
    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, sec: float) -> None:
        self.calls.append(sec)


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


def gemini_ok(text: str) -> httpx.Response:
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]
    })


def groq_ok(text: str) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]
    })


def error_resp(status: int, status_text: str = "ERROR", message: str = "error") -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": status, "status": status_text, "message": message}})


class FakeLLMServer:
    """URL 호스트별로 미리 정한 응답을 순서대로 돌려준다.

    응답 목록의 원소는 httpx.Response 또는 예외 '클래스'(예: httpx.ReadTimeout).
    목록이 끝나면 마지막 원소를 반복한다.
    """

    def __init__(self, gemini=None, groq=None):
        self.plan = {"gemini": list(gemini or []), "groq": list(groq or [])}
        self.requests: dict[str, list[httpx.Request]] = {"gemini": [], "groq": []}

    def _provider(self, request: httpx.Request) -> str:
        host = request.url.host
        if "googleapis" in host:
            return "gemini"
        if "groq" in host:
            return "groq"
        raise AssertionError(f"예상 밖 URL 호출: {request.url}")

    def handler(self, request: httpx.Request) -> httpx.Response:
        p = self._provider(request)
        self.requests[p].append(request)
        queue = self.plan[p]
        if not queue:
            raise AssertionError(f"{p} 호출이 예상되지 않았음")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, type) and issubclass(item, Exception):
            raise item("mock transport error", request=request)
        return copy.copy(item)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    def count(self, p: str) -> int:
        return len(self.requests[p])


# ---------------------------------------------------------------------------
# 2단계: 임시 DB 격리 (설계 9.1절)
# 실제 data/app.db는 절대 열거나 만들지 않는다.
# ---------------------------------------------------------------------------
from datetime import datetime, timedelta  # noqa: E402

REAL_DB_PATH = ROOT / "data" / "app.db"


class FakeClock:
    """Database(now=...)용. 호출할 때마다 step초씩 앞으로 간다."""

    def __init__(self, start: datetime = datetime(2026, 12, 2, 10, 0, 0), step: int = 1):
        self.t = start
        self.step = timedelta(seconds=step)

    def __call__(self) -> datetime:
        cur = self.t
        self.t = self.t + self.step
        return cur


@pytest.fixture
def db_path(tmp_path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture
def db(db_path):
    from app.db import Database
    return Database(db_path, now=FakeClock())


@pytest.fixture
def store():
    from app.progress import ProgressStore
    return ProgressStore()


@pytest.fixture(autouse=True)
def _isolated_db(monkeypatch, tmp_path, db, store):
    """매 테스트: DB_PATH를 임시 경로로, get_db/get_progress를 임시 객체로 교체."""
    from app import main

    monkeypatch.setenv("DB_PATH", str(tmp_path / "unused.db"))
    # 혹시 get_db()가 직접 불려도 실제 파일이 아니라 임시 DB를 돌려주도록
    monkeypatch.setattr(main, "_db", db, raising=False)
    main.app.dependency_overrides[main.get_db] = lambda: db
    main.app.dependency_overrides[main.get_progress] = lambda: store
    yield
    main.app.dependency_overrides.clear()


def _is_real_db_path(p) -> bool:
    try:
        return Path(p).resolve() == REAL_DB_PATH.resolve()
    except OSError:
        return False


@pytest.fixture(autouse=True)
def _guard_real_db(_isolated_db, db, tmp_path):
    """6~8단계 추가 안전망: 매 테스트 시작·끝에 get_db가 실제 data/app.db를 가리키지 않는지 확인.

    _isolated_db에 의존하므로 격리가 먼저 켜진다. 테스트 중 get_db를 '서버 재시작' 흉내로
    새 Database로 바꿔도 끝날 때 그 경로가 실제 DB가 아닌지 다시 본다.
    """
    from app import main
    from app.config import get_settings

    got = main.app.dependency_overrides[main.get_db]()
    assert got is db and main._db is db
    assert not _is_real_db_path(got.path)
    assert not _is_real_db_path(get_settings().db_path)
    yield
    f = main.app.dependency_overrides.get(main.get_db)
    if f is not None:
        cur = f()
        assert not _is_real_db_path(getattr(cur, "path", tmp_path)), "테스트가 실제 data/app.db를 열었음"
    cur = getattr(main, "_db", None)
    if cur is not None:
        assert not _is_real_db_path(getattr(cur, "path", tmp_path)), "main._db가 실제 data/app.db"


# ---------------------------------------------------------------------------
# 4단계: 가짜 논문 검색기 (4단계 설계 9.1절). 실제 OpenAlex를 절대 부르지 않는다.
# ---------------------------------------------------------------------------
class FakeFinder:
    """main.get_paper_finder override용. 정해진 PaperSearchInfo를 돌려주고 호출 인자를 기록."""

    def __init__(self, info=None):
        from app.schemas import PaperSearchInfo
        self.info = info or PaperSearchInfo(status="empty", message="가짜: 논문 없음")
        self.calls: list[tuple] = []

    def find(self, topic, scope, level):
        self.calls.append((topic, scope, level))
        return self.info.model_copy(deep=True)


def fake_papers(k: int = 3) -> list:
    from app.schemas import Paper
    return [Paper(n=i, openalex_id=f"https://openalex.org/W{1000 + i}", title=f"Paper Title {i}",
                  url=f"https://doi.org/10.1234/fake.{i}", year=2020 + i, cited_by_count=100 * i,
                  type="article", is_review=False, abstract=f"Abstract number {i} about attention.")
            for i in range(1, k + 1)]


def fake_ok_info(k: int = 3):
    from app.schemas import PaperSearchInfo
    ps = fake_papers(k)
    return PaperSearchInfo(status="ok", query="transformer attention", query_source="llm",
                           papers=ps, count=len(ps), message=f"관련 논문 {len(ps)}편을 찾았어요")


@pytest.fixture(autouse=True)
def fake_finder(monkeypatch):
    """매 테스트: get_paper_finder를 가짜(기본: 0편 empty)로, default_finder도 네트워크 없는 것으로."""
    from app import main, papers

    def _no_http():
        raise RealNetworkBlocked("default_finder가 실제 OpenAlex를 부르려 함")

    def _no_gen(*a, **kw):
        raise RealNetworkBlocked("default_finder가 실제 LLM을 부르려 함")

    monkeypatch.setattr(papers, "default_finder",
                        papers.PaperFinder(http_factory=_no_http, gen=_no_gen, api_key=lambda: ""))
    f = FakeFinder()
    main.app.dependency_overrides[main.get_paper_finder] = lambda: f
    yield f
    main.app.dependency_overrides.pop(main.get_paper_finder, None)


def use_finder(finder):
    from app import main
    main.app.dependency_overrides[main.get_paper_finder] = lambda: finder
    return finder


@pytest.fixture
def profile_saved(db):
    from app.prompts import SAMPLE_PROFILE
    db.save_profile(SAMPLE_PROFILE)
    return SAMPLE_PROFILE


# ---- SQL 직접 INSERT 도우미 (3·4단계 기록 흉내) ----
def insert_weakness(db, concept, *, source="question", count=1, resolved=False,
                    updated_at="2026-12-01T10:00:00", material_id=None) -> int:
    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO weaknesses (concept, concept_key, source, count, resolved, material_id,
                                       created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (concept, concept.lower().replace(" ", ""), source, count, 1 if resolved else 0,
             material_id, updated_at, updated_at))
        return int(cur.lastrowid)


def insert_edit(db, material_id, paragraph_id, original_text, new_text, *,
                created_at="2026-12-03T10:00:00", reverted_at=None) -> int:
    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO paragraph_edits (material_id, paragraph_id, original_text, new_text,
                                            created_at, reverted_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (material_id, paragraph_id, original_text, new_text, created_at, reverted_at))
        return int(cur.lastrowid)


def insert_question(db, material_id, *, paragraph_id="s1p1", selected_text="RNN", tag="why",
                    answer="답이에요", created_at="2026-12-03T10:00:00") -> int:
    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO questions (material_id, paragraph_id, selected_text, tag, answer, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (material_id, paragraph_id, selected_text, tag, answer, created_at))
        return int(cur.lastrowid)


def insert_quiz(db, material_id, attempt_no, results, *, mode="full",
                created_at="2026-12-03T11:00:00") -> None:
    """results: [(quiz_index, is_correct)]"""
    with db.connect() as conn:
        for qi, ok in results:
            conn.execute(
                """INSERT INTO quiz_results (material_id, attempt_no, mode, quiz_index, given_answer,
                                             is_correct, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (material_id, attempt_no, mode, qi, "0", 1 if ok else 0, created_at))


# ---------------------------------------------------------------------------
# 3단계: 자료 1개 저장 픽스처 + /ask·/rewrite용 가짜 생성기 (3단계 설계 9.1절)
# ---------------------------------------------------------------------------
S3_TERMS = ["토큰", "소프트맥스", "어텐션 가중치"]
S3_ORIG = {
    "s1p1": "RNN은 단어를 순서대로 처리해서 먼 단어를 잊기 쉬워요 [1].",
    "s1p2": "어텐션 가중치는 소프트맥스로 만든 확률이에요. 모든 토큰을 한 번에 비교해요.",
    "s2p1": "Query와 Key의 내적으로 점수를 구해요.",
}
S3_HEADINGS = {"s1": "왜 어텐션인가", "s2": "Q·K·V 계산"}
S3_TOPIC = "트랜스포머"


def s3_material_dict() -> dict:
    return {
        "title": "트랜스포머 입문",
        "intro": {"analogy": "엑셀에서 찾기와 비슷해요.", "mindmap_mermaid": ""},
        "terms": [{"term": t, "definition": f"{t}의 뜻이에요."} for t in S3_TERMS],
        "sections": [
            {"id": "s1", "heading": S3_HEADINGS["s1"],
             "paragraphs": [{"id": "s1p1", "text": S3_ORIG["s1p1"]},
                            {"id": "s1p2", "text": S3_ORIG["s1p2"]}],
             "diagram_mermaid": "", "recall_question": "왜 어텐션이 필요할까요?", "summary": "요약이에요."},
            {"id": "s2", "heading": S3_HEADINGS["s2"],
             "paragraphs": [{"id": "s2p1", "text": S3_ORIG["s2p1"]}],
             "diagram_mermaid": "", "recall_question": "점수는 무엇으로 구할까요?", "summary": "요약이에요."},
        ],
        "quiz": [{"q": "점수는?", "choices": ["QK", "KV"], "answer": 0, "explanation": "QK예요.",
                  "source_paragraph": "s2p1"}],
        "references": [{"n": 1, "title": "RNN 논문", "url": "https://example.org/1"}],
    }


S3_PROFILE_KW = dict(role="student", major="경영학과 2학년", level="beginner")


@pytest.fixture
def material_saved(db) -> int:
    """입문 학생 스냅샷으로 저장된 자료 1개의 id. 현재 프로필도 같은 값으로 저장."""
    from app import prompts
    from app.schemas import LearnerProfile, LLMMeta, Material, MaterialRequest

    profile = LearnerProfile(**S3_PROFILE_KW)
    db.save_profile(profile)
    req = MaterialRequest(topic=S3_TOPIC)
    material = Material.model_validate(s3_material_dict())
    built = prompts.build_prompt(req, profile, [], papers=None)
    mid, _ = db.save_material(req, profile, material,
                              LLMMeta(provider="gemini", model="gemini-test-model"), built)
    return mid


class Stage3Gen:
    """/ask·/rewrite용 가짜 생성기.

    raws: LLM 원문(문자열) 목록. 호출마다 하나씩 꺼내(마지막은 반복) 넘겨받은 validate에 통과시킨다.
    exc: 있으면 validate 전에 그 예외를 던진다.
    events: on_progress로 보낼 ProgressEvent 목록.
    """

    def __init__(self, raws=None, meta=None, exc=None, events=None):
        self.raws = list(raws or [])
        self.meta = meta
        self.exc = exc
        self.events = events or []
        self.calls: list[dict] = []

    @property
    def prompts(self) -> list[str]:
        return [c["prompt"] for c in self.calls]

    def __call__(self, prompt, validate=None, **kw):
        from app.schemas import LLMMeta
        self.calls.append({"prompt": prompt, "validate": validate, **kw})
        cb = kw.get("on_progress")
        if cb:
            for e in self.events:
                cb(e)
        if self.exc:
            raise self.exc
        raw = self.raws.pop(0) if len(self.raws) > 1 else self.raws[0]
        meta = self.meta or LLMMeta(provider="groq", model="groq-test-model", elapsed_ms=1234)
        return validate(raw), meta.model_copy(deep=True)


def use_gen(gen):
    from app import main
    main.app.dependency_overrides[main.get_generator] = lambda: gen
    return gen


def count_rows(db, table: str) -> int:
    with db.connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# ---------------------------------------------------------------------------
# 5단계: 실제 eval/results·demo/cache를 읽거나 쓰지 않게 기본 경로를 임시 폴더로 (5단계 설계 9.1절)
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _isolated_eval_demo(monkeypatch, tmp_path):
    from app import main
    from eval import run_eval

    monkeypatch.setattr(run_eval, "RESULTS_ROOT", tmp_path / "unused_eval_results")
    monkeypatch.setattr(main, "DEMO_CACHE_DIR", tmp_path / "unused_demo_cache")
    monkeypatch.setattr(main, "_demo_cache", None)
    monkeypatch.setattr(main, "_demo_sleep", lambda sec: None)
