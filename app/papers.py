"""관련 논문 검색 (4단계 설계 5.1절): 검색어 변환(Groq) → OpenAlex /works → 고르기·초록 복원 → 캐시.

- PaperFinder.find()는 예외를 밖으로 내지 않는다. 실패해도 PaperSearchInfo(status="failed") →
  호출자는 인용 없이 생성을 계속한다(CLAUDE.md "논문: API 실패해도 인용 없이 생성 계속").
- OpenAlex로 나가는 정보는 영어 검색어(또는 원문 주제)·필터뿐이다. 사용자 프로필·이메일(mailto)은 보내지 않는다.
- .env의 OPENALEX_API_KEY(선택, D4-21)가 있으면 api_key 쿼리 파라미터로만 보낸다.
  키는 로그·응답·PaperSearchInfo 어디에도 넣지 않는다. 비면 키 없이 호출(IP 공유 하루 예산, 429면 실패 처리).
- finalize_citations(): references를 서버가 채우고(LLM 값 무시, D4-8), 범위 밖 [n]은 지운다(D4-9).
"""

from __future__ import annotations

import html
import logging
import re
import threading
import time
from collections import OrderedDict
from datetime import date
from typing import Callable, Literal, Sequence

import httpx
from pydantic import ValidationError

from app import config, llm, prompts
from app.concepts import normalize_key
from app.schemas import Material, Paper, PaperSearchInfo, Reference, parse_paper_query

logger = logging.getLogger("app.papers")

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
SELECT_FIELDS = ("id,doi,display_name,publication_year,publication_date,cited_by_count,type,"
                 "abstract_inverted_index,primary_location")
BASE_FILTER = "has_abstract:true,is_retracted:false,language:en"
PER_PAGE = 25
MAX_PAPERS = 5
RECENT_YEARS = 3
ABSTRACT_MAX_CHARS = 600
HTTP_TIMEOUT = httpx.Timeout(8.0, connect=3.0)
TOTAL_BUDGET_SEC = 15  # 넘으면 심화 보충 검색 생략
CACHE_TTL_SEC = 1800
CACHE_MAX = 50
USER_AGENT = "custom-textbook-local/0.4"  # 일반 이름만 (이메일·사용자 이름 없음)
QUERY_MAX_CHARS = 80

QuerySource = Literal["llm", "ascii", "original"]

# 화면 문구 (4단계 설계 6.2절)
MSG_EMPTY = "이 주제로 초록이 있는 논문을 찾지 못했어요. 인용 없이 만들어요."
MSG_BY_REASON: dict[str, str] = {
    "timeout": "논문 검색이 제시간에 끝나지 않았어요. 인용 없이 만들어요.",
    "network": "논문 검색 서버(OpenAlex)에 연결하지 못했어요. 인용 없이 만들어요.",
    "rate_limited": "논문 검색 사용 한도를 넘었어요. 인용 없이 만들어요.",
    "auth_required": "논문 검색 서버가 접근을 거절했어요(API 키 필요 여부 확인). 인용 없이 만들어요.",
}
MSG_OTHER_ERROR = "논문 검색 중 오류가 났어요. 인용 없이 만들어요."


def ok_message(count: int, query: str) -> str:
    return f"관련 논문 {count}편을 찾았어요 (OpenAlex · 검색어 \"{query}\")"


def failure_message(reason: str | None) -> str:
    return MSG_BY_REASON.get(reason or "", MSG_OTHER_ERROR)


class PaperSearchError(Exception):
    """OpenAlex 1회 호출 실패. reason: timeout|network|rate_limited|auth_required|http_<code>|invalid_response."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------------
# 응답 정리
# ---------------------------------------------------------------------------
def rebuild_abstract(inv: dict | None) -> str:
    """OpenAlex abstract_inverted_index {"word": [pos..]} → 위치 순 문장. None·빈 값이면 ""."""
    if not isinstance(inv, dict) or not inv:
        return ""
    placed: list[tuple[int, str]] = []
    for word, positions in inv.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and not isinstance(pos, bool):
                placed.append((pos, str(word)))
    placed.sort(key=lambda x: x[0])
    return " ".join(" ".join(w for _, w in placed).split())


def clip_abstract(text: str, limit: int = ABSTRACT_MAX_CHARS) -> str:
    """limit 안에서 마지막 '. ' 위치까지 자르고 '…'. 문장 끝이 앞쪽 200자 안이면 limit에서 바로 자른다."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    idx = cut.rfind(". ")
    if idx >= 200:
        return cut[: idx + 1] + "…"
    return cut.rstrip() + "…"


_TAG_RE = re.compile(r"<[^>]+>")


def clean_title(s: str | None) -> str:
    """HTML 태그 제거 → 엔티티 풀기 → 공백 정리."""
    if not isinstance(s, str):
        return ""
    return " ".join(html.unescape(_TAG_RE.sub("", s)).split())


_HTTP_RE = re.compile(r"^https?://", re.IGNORECASE)


def work_url(work: dict) -> str | None:
    """doi(https://doi.org/…) → primary_location.landing_page_url(http(s)) → OpenAlex id."""
    doi = work.get("doi")
    if isinstance(doi, str) and doi.strip():
        doi = doi.strip()
        return doi if _HTTP_RE.match(doi) else "https://doi.org/" + doi
    loc = work.get("primary_location")
    if isinstance(loc, dict):
        landing = loc.get("landing_page_url")
        if isinstance(landing, str) and _HTTP_RE.match(landing.strip()):
            return landing.strip()
    wid = work.get("id")
    if isinstance(wid, str) and _HTTP_RE.match(wid):
        return wid
    return None


_REVIEW_TITLE_RE = re.compile(r"\b(survey|review|overview|tutorial|introduction|primer)\b", re.IGNORECASE)


def to_paper(work: dict, n: int) -> Paper | None:
    """OpenAlex work → Paper. 제목·URL·초록 중 하나라도 없으면 None(초록 없는 논문은 인용 근거가 못 됨)."""
    if not isinstance(work, dict):
        return None
    title = clean_title(work.get("display_name") or work.get("title"))[:300].strip()
    url = work_url(work)
    abstract = clip_abstract(rebuild_abstract(work.get("abstract_inverted_index")))
    if not title or not url or not abstract:
        return None
    wtype = work.get("type") if isinstance(work.get("type"), str) else ""
    year = work.get("publication_year")
    cited = work.get("cited_by_count")
    try:
        return Paper(
            n=n, openalex_id=str(work.get("id") or ""), title=title, url=url,
            year=year if isinstance(year, int) and not isinstance(year, bool) else None,
            cited_by_count=cited if isinstance(cited, int) and not isinstance(cited, bool) else 0,
            type=wtype, is_review=(wtype == "review" or bool(_REVIEW_TITLE_RE.search(title))),
            abstract=abstract,
        )
    except ValidationError:
        return None


def _years_ago(today: date, years: int) -> date:
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # 2월 29일
        return today.replace(year=today.year - years, day=28)


def build_params(query: str, level: str, today: date, *, recent: bool = True) -> dict:
    """OpenAlex /works 쿼리 파라미터. mailto·api_key는 넣지 않는다(키는 fetch 직전에만 붙임)."""
    flt = BASE_FILTER
    if level == "advanced" and recent:
        flt += f",from_publication_date:{_years_ago(today, RECENT_YEARS).isoformat()}"
    return {"search": query, "filter": flt, "per_page": PER_PAGE, "select": SELECT_FIELDS}


def fetch_works(http: httpx.Client, params: dict, *, api_key: str = "") -> list[dict]:
    """GET 한 번(재시도 없음, D4-12). 실패는 PaperSearchError(reason).

    api_key가 있으면 이 함수 안에서만 파라미터에 붙인다. 로그에는 URL을 남기지 않는다.
    """
    send = dict(params)
    if api_key:
        send["api_key"] = api_key
    try:
        resp = http.get(OPENALEX_WORKS_URL, params=send, headers={"User-Agent": USER_AGENT},
                        timeout=HTTP_TIMEOUT)
    except httpx.TimeoutException:
        raise PaperSearchError("timeout") from None
    except httpx.HTTPError:
        raise PaperSearchError("network") from None

    limits = {k: v for k, v in resp.headers.items()
              if k.lower().startswith("x-ratelimit") or k.lower() == "retry-after"}
    if limits:
        logger.debug("openalex rate headers status=%s %s", resp.status_code, limits)

    code = resp.status_code
    if code in (401, 403):
        raise PaperSearchError("auth_required")
    if code == 429:
        raise PaperSearchError("rate_limited")
    if code != 200:
        raise PaperSearchError(f"http_{code}")
    try:
        data = resp.json()
    except ValueError:
        raise PaperSearchError("invalid_response") from None
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise PaperSearchError("invalid_response")
    return results


def _dedupe(works: Sequence) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for w in works:
        if not isinstance(w, dict):
            continue
        wid = str(w.get("id") or "")
        if wid and wid in seen:
            continue
        if wid:
            seen.add(wid)
        out.append(w)
    return out


def _renumber(papers: Sequence[Paper]) -> list[Paper]:
    return [p.model_copy(update={"n": i}) for i, p in enumerate(papers, start=1)]


def _candidates(works: Sequence) -> list[Paper]:
    """중복 id 제거(첫 것 유지) + to_paper 실패 버림. 순서 = OpenAlex 관련도 순."""
    out = []
    for w in _dedupe(works):
        p = to_paper(w, 1)
        if p is not None:
            out.append(p)
    return out


def _sort(papers: list[Paper], level: str) -> list[Paper]:
    idx = {id(p): i for i, p in enumerate(papers)}
    if level == "beginner":  # 리뷰 먼저 → 피인용 많은 순 → 관련도 순
        return sorted(papers, key=lambda p: (not p.is_review, -p.cited_by_count, idx[id(p)]))
    if level == "advanced":  # 최근 연도 → 피인용
        return sorted(papers, key=lambda p: (-(p.year or 0), -p.cited_by_count, idx[id(p)]))
    return list(papers)  # intermediate: 관련도 순 그대로


def pick(works: Sequence, level: str, today: date | None = None) -> list[Paper]:
    """수준별로 정렬해 최대 5편, n을 1부터 다시 매긴다. today는 시그니처 호환용(날짜 필터는 요청에서 이미 걸림)."""
    return _renumber(_sort(_candidates(works), level)[:MAX_PAPERS])


def _append_more(base: list[Paper], more_works: Sequence, limit: int = MAX_PAPERS) -> list[Paper]:
    """심화 보충: 최근 논문(base, 정렬됨) 뒤에 새 논문을 관련도 순 그대로 붙인다(중복 id 제외)."""
    seen = {p.openalex_id for p in base if p.openalex_id}
    out = list(base)
    for p in _candidates(more_works):
        if len(out) >= limit:
            break
        if p.openalex_id and p.openalex_id in seen:
            continue
        seen.add(p.openalex_id)
        out.append(p)
    return _renumber(out[:limit])


# ---------------------------------------------------------------------------
# 검색어 변환 (D4-13: Groq 1회만, 실패하면 원문 주제)
# ---------------------------------------------------------------------------
def _ascii_query(topic: str, scope: str) -> str:
    q = " ".join(f"{topic} {scope}".split())
    if len(q) > QUERY_MAX_CHARS:
        q = q[:QUERY_MAX_CHARS].rsplit(" ", 1)[0] or q[:QUERY_MAX_CHARS]
    return q


def translate_query(topic: str, scope: str, level: str, gen: Callable) -> tuple[str, QuerySource]:
    """(검색어, 출처). 주제+범위가 모두 ASCII면 변환 없이. 그 밖이면 Groq로 영어 검색어."""
    if (topic + scope).isascii():
        return _ascii_query(topic, scope), "ascii"
    built = prompts.build_paper_query_prompt(topic, scope, level)
    try:
        out, meta = gen(built.full_text, validate=parse_paper_query, prefer="groq",
                        allow_fallback=False, settings=config.settings_for("paper_query"))
    except (llm.LLMUnavailableError, llm.LLMInvalidOutputError) as e:
        logger.info("paper query translation failed reason=%s → original topic",
                    getattr(e.meta, "fallback_reason", None))
        return topic, "original"
    return out.query, "llm"


# ---------------------------------------------------------------------------
# PaperFinder
# ---------------------------------------------------------------------------
def _default_api_key() -> str:
    return config.get_settings().openalex_api_key


class PaperFinder:
    """논문 검색 + 30분 캐시(미리보기·생성 공유 → 두 프롬프트가 글자까지 같음, D4-10)."""

    def __init__(self, *, http_factory: Callable[[], httpx.Client] = httpx.Client,
                 gen: Callable = llm.generate_json, today: Callable[[], date] = date.today,
                 clock: Callable[[], float] = time.monotonic, ttl: float = CACHE_TTL_SEC,
                 api_key: Callable[[], str] = _default_api_key, cache_max: int = CACHE_MAX):
        self._http_factory = http_factory
        self._gen = gen
        self._today = today
        self._clock = clock
        self._ttl = ttl
        self._api_key = api_key
        self._cache_max = cache_max
        self._lock = threading.Lock()
        self._cache: "OrderedDict[tuple, tuple[float, PaperSearchInfo]]" = OrderedDict()

    # -- 캐시 ---------------------------------------------------------------
    @staticmethod
    def cache_key(topic: str, scope: str, level: str) -> tuple:
        return (normalize_key(topic), normalize_key(scope), level)

    def _cache_get(self, key: tuple) -> PaperSearchInfo | None:
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
            if hit is None:
                return None
            stored_at, info = hit
            if now - stored_at > self._ttl:
                self._cache.pop(key, None)
                return None
            self._cache.move_to_end(key)
            return info.model_copy(deep=True)

    def _cache_put(self, key: tuple, info: PaperSearchInfo) -> None:
        with self._lock:
            self._cache[key] = (self._clock(), info.model_copy(deep=True))
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_max:
                self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    # -- 검색 ---------------------------------------------------------------
    def find(self, topic: str, scope: str, level: str) -> PaperSearchInfo:
        """예외를 내지 않는다. ok·empty만 캐시(failed는 다음에 다시 시도)."""
        started = self._clock()
        key = self.cache_key(topic, scope, level)
        cached = self._cache_get(key)
        if cached is not None:
            elapsed = int((self._clock() - started) * 1000)
            return cached.model_copy(update={"cached": True, "elapsed_ms": max(elapsed, 0)})

        query, source = "", None
        try:
            query, source = translate_query(topic, scope, level, self._gen)
            info = self._search(query, source, level, started)
        except PaperSearchError as e:
            info = PaperSearchInfo(status="failed", query=query, query_source=source, reason=e.reason,
                                   message=failure_message(e.reason))
        except Exception:  # 버그여도 생성은 계속(인용 없이)
            logger.exception("paper search internal error")
            info = PaperSearchInfo(status="failed", query=query, query_source=source,
                                   reason="internal", message=MSG_OTHER_ERROR)

        info.elapsed_ms = max(int((self._clock() - started) * 1000), 0)
        # 원문 주제(한국어)일 수 있는 검색어는 로그에 남기지 않는다(영어 변환·ASCII 검색어만)
        logger.info("paper search status=%s reason=%s count=%s source=%s query=%r elapsed_ms=%s",
                    info.status, info.reason, info.count, source,
                    query if source in ("llm", "ascii") else "(original topic)", info.elapsed_ms)
        if info.status in ("ok", "empty"):
            self._cache_put(key, info)
        return info

    def _search(self, query: str, source: QuerySource, level: str, started: float) -> PaperSearchInfo:
        today = self._today()
        api_key = self._api_key() or ""
        http = self._http_factory()
        try:
            works = fetch_works(http, build_params(query, level, today, recent=True), api_key=api_key)
            papers = pick(works, level, today)
            if (level == "advanced" and len(papers) < MAX_PAPERS
                    and self._clock() - started <= TOTAL_BUDGET_SEC):
                try:
                    more = fetch_works(http, build_params(query, level, today, recent=False),
                                       api_key=api_key)
                    papers = _append_more(papers, more)
                except PaperSearchError as e:  # 보충 실패면 첫 결과만 쓴다
                    logger.info("paper search supplement failed reason=%s", e.reason)
        finally:
            http.close()

        if not papers:
            return PaperSearchInfo(status="empty", query=query, query_source=source, message=MSG_EMPTY)
        return PaperSearchInfo(status="ok", query=query, query_source=source, papers=papers,
                               count=len(papers), message=ok_message(len(papers), query))


default_finder = PaperFinder()  # 서버 프로세스에 1개 (main.get_paper_finder 기본값)


# ---------------------------------------------------------------------------
# 인용 마무리 (4단계 설계 4.3절, D4-8·D4-9)
# ---------------------------------------------------------------------------
# 인용으로 보는 것: 영문자·숫자·밑줄·닫는 괄호 바로 뒤가 아닌 [숫자] 묶음.
# (코드 인덱스 arr[3]·f(x)[0] 같은 것은 건드리지 않음)
_CITE_GUARD = r"(?<![A-Za-z0-9_)\]])"
_GROUP_RE = re.compile(_CITE_GUARD + r"\[(\s*\d+\s*(?:(?:,|-|–|—|~)\s*\d+\s*)+)\]")
_RUN_RE = re.compile(r"(\s*)" + _CITE_GUARD + r"((?:\[\d+\])+)")
_ONE_RE = re.compile(r"\[(\d+)\]")
_MAX_RANGE = 20


def _expand_groups(text: str) -> str:
    """[1, 3] → [1][3], [1-3]·[1–3] → [1][2][3]."""

    def repl(m: re.Match) -> str:
        nums: list[int] = []
        for part in m.group(1).split(","):
            bounds = [int(x) for x in re.split(r"[-–—~]", part) if x.strip()]
            if len(bounds) == 2 and 0 <= bounds[1] - bounds[0] <= _MAX_RANGE:
                nums += list(range(bounds[0], bounds[1] + 1))
            else:
                nums += bounds
        return "".join(f"[{n}]" for n in nums)

    return _GROUP_RE.sub(repl, text)


def _clean_citations(text: str, allowed: set[int]) -> tuple[str, int]:
    """허용 번호 밖 [n]을 지운다(묶음 전체가 지워지면 앞 공백까지). (새 글, 지운 개수)."""
    if not text or "[" not in text:
        return text, 0
    text = _expand_groups(text)
    removed = 0

    def repl(m: re.Match) -> str:
        nonlocal removed
        space, run = m.group(1), m.group(2)
        nums = [int(x) for x in _ONE_RE.findall(run)]
        keep = [n for n in nums if n in allowed]
        removed += len(nums) - len(keep)
        if not keep:
            return ""
        return space + "".join(f"[{n}]" for n in keep)

    new = _RUN_RE.sub(repl, text)
    if not new.strip():  # 글 전체가 인용뿐이었으면 원문 유지(빈 문자열 방지)
        return text, 0
    return new, removed


def cited_numbers(texts: Sequence[str], k: int | None = None) -> list[int]:
    """글들에서 인용 번호(오름차순, 중복 없음). k가 있으면 1..k만."""
    nums: set[int] = set()
    for t in texts:
        for m in _RUN_RE.finditer(t or ""):
            nums.update(int(x) for x in _ONE_RE.findall(m.group(2)))
    return sorted(n for n in nums if k is None or 1 <= n <= k)


def finalize_citations(material: Material, papers: Sequence[Paper]) -> tuple[Material, list[int], int]:
    """(새 Material, 본문 문단에서 쓰인 번호, 지운 개수). 원본은 바꾸지 않는다. Mermaid 코드는 건드리지 않는다."""
    m = material.model_copy(deep=True)
    m.references = [Reference(n=p.n, title=p.title, url=p.url) for p in papers]
    allowed = {p.n for p in papers}
    removed = 0

    def fix(text: str) -> str:
        nonlocal removed
        new, n = _clean_citations(text, allowed)
        removed += n
        return new

    m.intro.analogy = fix(m.intro.analogy)
    for t in m.terms:
        t.definition = fix(t.definition)
    for sec in m.sections:
        for p in sec.paragraphs:
            p.text = fix(p.text)
        sec.summary = fix(sec.summary)
        sec.recall_question = fix(sec.recall_question)
        sec.recall_answer = fix(sec.recall_answer)
    for item in m.quiz:
        item.q = fix(item.q)
        item.choices = [fix(c) for c in item.choices]
        item.explanation = fix(item.explanation)

    cited = cited_numbers([p.text for s in m.sections for p in s.paragraphs], len(papers))
    if removed:
        logger.info("citations removed count=%s allowed=1..%s", removed, len(papers))
    return m, cited, removed
