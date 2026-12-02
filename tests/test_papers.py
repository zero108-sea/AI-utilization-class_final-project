"""T-PA1~T-PA12, T-CI1~T-CI5: 논문 검색(app/papers.py)·인용 마무리 (4단계 설계 9.2절).

OpenAlex는 httpx.MockTransport로 가로챈다. 실제 OpenAlex·LLM 호출은 0회
(conftest._block_real_network가 실제 transport를 막아 둠).
"""

from __future__ import annotations

import copy
import json
import logging
import re
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app import config, llm, papers
from app.schemas import (
    LLMMeta,
    Material,
    PaperQuery,
    PaperSearchInfo,
    parse_paper_query,
)
from tests.conftest import fake_papers

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "openalex_works.json").read_text("utf-8"))
TODAY = date(2026, 12, 2)
SECRET_KEY = "OA-SECRET-KEY-zz9911"


def works():
    return copy.deepcopy(FIXTURE["results"])


class FakeOpenAlex:
    """api.openalex.org 요청을 가로채 계획한 응답을 순서대로 돌려준다(마지막은 반복)."""

    def __init__(self, plan=None):
        self.plan = list(plan) if plan is not None else [httpx.Response(200, json=FIXTURE)]
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.openalex.org", f"예상 밖 호스트 {request.url}"
        self.requests.append(request)
        item = self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]
        if isinstance(item, type) and issubclass(item, Exception):
            raise item("mock openalex error", request=request)
        return copy.copy(item)

    def factory(self):
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    def params(self, i=0) -> dict:
        return {k: v[0] for k, v in parse_qs(urlsplit(str(self.requests[i].url)).query).items()}


class QGen:
    """검색어 변환용 가짜 gen. kwargs를 기록하고 validate를 통과시킨다."""

    def __init__(self, raw='{"query": "transformer self attention"}', exc=None):
        self.raw, self.exc = raw, exc
        self.calls: list[dict] = []

    def __call__(self, prompt, validate=None, **kw):
        self.calls.append({"prompt": prompt, "validate": validate, **kw})
        if self.exc:
            raise self.exc
        return validate(self.raw), LLMMeta(provider="groq", model="groq-test-model")


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def finder(oa=None, gen=None, clock=None, api_key=""):
    oa = oa or FakeOpenAlex()
    return papers.PaperFinder(http_factory=oa.factory, gen=gen or QGen(), today=lambda: TODAY,
                              clock=clock or Clock(), api_key=lambda: api_key), oa


# ---------------------------------------------------------------------------
# T-PA1 초록 복원
# ---------------------------------------------------------------------------
def test_rebuild_abstract():
    assert papers.rebuild_abstract({"Attention": [0], "is": [1], "all": [2]}) == "Attention is all"
    assert papers.rebuild_abstract({"all": [2], "Attention": [0], "is": [1, 3]}) == "Attention is all is"
    assert papers.rebuild_abstract(None) == ""
    assert papers.rebuild_abstract({}) == ""
    assert papers.rebuild_abstract({"a\n": [0], "b": [1]}) == "a b"


# T-PA2
def test_clip_abstract():
    short = "Short abstract. Done."
    assert papers.clip_abstract(short) == short
    sent = "This is one sentence about attention models. "  # 45자
    long = sent * 20
    out = papers.clip_abstract(long)
    assert len(out) <= 601 and out.endswith("…")
    assert out[:-1].endswith(".")  # 문장 끝에서 자름
    # 앞쪽 200자 안에만 문장 끝이 있으면 limit에서 바로 자름
    nodot = "A. " + "x" * 700
    out2 = papers.clip_abstract(nodot)
    assert out2.endswith("…") and len(out2) == 601


# T-PA3
def test_work_url():
    assert papers.work_url({"doi": "https://doi.org/10.1/x"}) == "https://doi.org/10.1/x"
    assert papers.work_url({"doi": "10.1/x"}) == "https://doi.org/10.1/x"
    assert papers.work_url({"doi": None, "primary_location": {"landing_page_url": "https://arxiv.org/abs/1"},
                            "id": "https://openalex.org/W1"}) == "https://arxiv.org/abs/1"
    assert papers.work_url({"doi": None, "primary_location": {"landing_page_url": "ftp://x"},
                            "id": "https://openalex.org/W1"}) == "https://openalex.org/W1"
    assert papers.work_url({"id": "https://openalex.org/W2"}) == "https://openalex.org/W2"
    for w in works():
        u = papers.work_url(w)
        assert u is None or re.match(r"^https?://", u)


# T-PA4
def test_build_params():
    adv = papers.build_params("rag", "advanced", TODAY)
    assert "from_publication_date:2023-12-02" in adv["filter"]
    for lv in ("beginner", "intermediate"):
        p = papers.build_params("rag", lv, TODAY)
        assert "from_publication_date" not in p["filter"]
    assert "from_publication_date" not in papers.build_params("rag", "advanced", TODAY, recent=False)["filter"]
    for lv in ("beginner", "intermediate", "advanced"):
        p = papers.build_params("rag", lv, TODAY)
        assert "has_abstract:true" in p["filter"]
        assert "is_retracted:false" in p["filter"]
        assert p["per_page"] == 25
        assert p["select"] == papers.SELECT_FIELDS
        assert "mailto" not in p and "api_key" not in p
        assert p["search"] == "rag"


# T-PA5 요청 내용: 호스트·경로·User-Agent·mailto 없음·api_key 없음(키 비었을 때)
def test_request_shape_no_personal_info():
    f, oa = finder()
    info = f.find("RAG", "", "intermediate")
    assert info.status == "ok"
    assert len(oa.requests) == 1
    req = oa.requests[0]
    assert req.url.host == "api.openalex.org" and req.url.path == "/works"
    url = str(req.url)
    assert "mailto" not in url and "api_key" not in url and "@" not in url
    ua = req.headers.get("user-agent", "")
    assert ua == papers.USER_AGENT and "@" not in ua
    assert oa.params()["search"] == "RAG"


def test_api_key_sent_only_as_param_and_never_leaks(caplog):
    """OPENALEX_API_KEY가 있으면 api_key 파라미터로만 나가고, 결과·로그·메시지에는 없다."""
    caplog.set_level(logging.DEBUG)
    for plan in ([httpx.Response(200, json=FIXTURE)],
                 [httpx.Response(429, json={"error": "limit"}, headers={"x-ratelimit-limit": "1000"})],
                 [httpx.ConnectError], [httpx.ReadTimeout], [httpx.Response(500, text="err")]):
        oa = FakeOpenAlex(plan)
        f, _ = finder(oa=oa, api_key=SECRET_KEY)
        info = f.find("RAG", "", "intermediate")
        assert oa.params()["api_key"] == SECRET_KEY
        dumped = info.model_dump_json()
        assert SECRET_KEY not in dumped
        assert SECRET_KEY not in info.message
    app_logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app"))
    assert SECRET_KEY not in app_logs


def test_api_key_not_in_any_log_including_httpx(caplog):
    """서버는 logging.basicConfig(level=INFO)라 httpx 로거의 INFO 'HTTP Request: GET <URL>'도 콘솔에 찍힌다.
    api_key가 쿼리 파라미터면 그 URL에 키가 그대로 남는다 → 서버 콘솔 로그 키 노출 여부 확인."""
    caplog.set_level(logging.INFO)
    f, _ = finder(api_key=SECRET_KEY)
    f.find("RAG", "", "intermediate")
    leaked = [r.name for r in caplog.records if SECRET_KEY in r.getMessage()]
    assert leaked == [], f"OpenAlex 키가 로그에 찍힘: logger={leaked}"


def test_settings_repr_hides_openalex_key():
    s = config.Settings(openalex_api_key=SECRET_KEY)
    assert SECRET_KEY not in repr(s)


def test_get_settings_reads_openalex_key(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", SECRET_KEY)
    assert config.get_settings().openalex_api_key == SECRET_KEY
    monkeypatch.setenv("OPENALEX_API_KEY", "")
    assert config.get_settings().openalex_api_key == ""


# T-PA6 고르기
def test_pick_beginner_reviews_then_cited():
    ps = papers.pick(works(), "beginner", TODAY)
    assert [p.openalex_id.rsplit("/", 1)[1] for p in ps] == ["W2", "W3", "W1", "W7", "W9"]
    assert ps[0].is_review and ps[1].is_review  # type=review / 제목에 Survey
    assert ps[1].title == "Efficient Transformers: A Survey"  # HTML 태그 제거
    assert [p.n for p in ps] == [1, 2, 3, 4, 5]


def test_pick_advanced_recent_first():
    ps = papers.pick(works(), "advanced", TODAY)
    years = [p.year for p in ps]
    assert years == sorted(years, reverse=True)
    assert [p.openalex_id.rsplit("/", 1)[1] for p in ps] == ["W8", "W9", "W2", "W3", "W7"]
    assert [p.n for p in ps] == [1, 2, 3, 4, 5]


def test_pick_intermediate_relevance_order_and_max5():
    ps = papers.pick(works(), "intermediate", TODAY)
    assert [p.openalex_id.rsplit("/", 1)[1] for p in ps] == ["W1", "W2", "W3", "W7", "W8"]
    assert len(ps) == papers.MAX_PAPERS


# T-PA7 초록 없음·제목 없음·중복 제외, URL 규칙
def test_pick_excludes_bad_and_duplicates():
    ps = papers.pick(works(), "intermediate", TODAY)
    ids = [p.openalex_id for p in ps]
    assert "https://openalex.org/W4" not in ids  # 초록 없음
    assert "https://openalex.org/W5" not in ids  # 제목 없음
    assert len(ids) == len(set(ids))
    w1 = next(p for p in ps if p.openalex_id.endswith("W1"))
    assert w1.title == "Attention Is All You Need"  # 중복 중 첫 것 유지
    by = {p.openalex_id.rsplit("/", 1)[1]: p for p in papers.pick(works(), "beginner")}
    assert by["W7"].url == "https://arxiv.org/abs/1810.04805"
    assert by["W9"].url == "https://doi.org/10.5555/lra.2024"
    w8 = next(p for p in papers.pick(works(), "advanced", TODAY) if p.openalex_id.endswith("W8"))
    assert w8.url == "https://openalex.org/W8"
    for p in ps:
        assert re.match(r"^https?://", p.url)
        assert p.abstract and len(p.abstract) <= papers.ABSTRACT_MAX_CHARS + 1


def test_to_paper_none_cases():
    assert papers.to_paper({"id": "https://openalex.org/W1", "display_name": "T",
                            "abstract_inverted_index": None, "doi": "10.1/x"}, 1) is None
    assert papers.to_paper("not a dict", 1) is None


# T-PA8 실패 매핑 — find()는 예외를 내지 않는다
@pytest.mark.parametrize("item,reason", [
    (httpx.ReadTimeout, "timeout"),
    (httpx.ConnectTimeout, "timeout"),
    (httpx.ConnectError, "network"),
    (httpx.Response(429, json={}), "rate_limited"),
    (httpx.Response(401, json={}), "auth_required"),
    (httpx.Response(403, json={}), "auth_required"),
    (httpx.Response(500, text="oops"), "http_500"),
    (httpx.Response(503, text="oops"), "http_503"),
    (httpx.Response(400, json={}), "http_400"),
    (httpx.Response(200, text="<html>not json</html>"), "invalid_response"),
    (httpx.Response(200, json={"results": "nope"}), "invalid_response"),
    (httpx.Response(200, json=[1, 2]), "invalid_response"),
])
def test_failure_mapping_never_raises(item, reason):
    f, oa = finder(oa=FakeOpenAlex([item]))
    info = f.find("RAG", "", "beginner")
    assert info.status == "failed"
    assert info.reason == reason
    assert info.papers == [] and info.count == 0
    assert info.message.endswith("인용 없이 만들어요.")
    assert len(oa.requests) == 1  # 재시도 없음(D4-12)


def test_failure_messages_match_design():
    assert papers.failure_message("rate_limited") == "논문 검색 사용 한도를 넘었어요. 인용 없이 만들어요."
    assert papers.failure_message("timeout") == "논문 검색이 제시간에 끝나지 않았어요. 인용 없이 만들어요."
    assert papers.failure_message("http_500") == "논문 검색 중 오류가 났어요. 인용 없이 만들어요."


def test_internal_bug_is_caught():
    def boom():
        raise RuntimeError("bug")

    f = papers.PaperFinder(http_factory=boom, gen=QGen(), today=lambda: TODAY, clock=Clock(),
                           api_key=lambda: "")
    info = f.find("RAG", "", "beginner")
    assert info.status == "failed" and info.reason == "internal"


def test_empty_when_no_usable_papers():
    only_bad = {"results": [w for w in works() if w["id"].endswith(("W4", "W5"))]}
    f, _ = finder(oa=FakeOpenAlex([httpx.Response(200, json=only_bad)]))
    info = f.find("RAG", "", "beginner")
    assert info.status == "empty" and info.papers == []
    assert info.message == papers.MSG_EMPTY


def test_ok_message_and_count():
    f, _ = finder()
    info = f.find("RAG", "", "beginner")
    assert info.status == "ok" and info.count == 5 == len(info.papers)
    assert info.query == "RAG" and info.query_source == "ascii"
    assert info.message == papers.ok_message(5, "RAG")


# T-PA9 심화 보충 검색
def test_advanced_supplement_when_few_recent():
    recent2 = {"results": [w for w in works() if w["id"].endswith(("W8", "W9"))]}
    oa = FakeOpenAlex([httpx.Response(200, json=recent2), httpx.Response(200, json=FIXTURE)])
    f, _ = finder(oa=oa)
    info = f.find("RAG", "", "advanced")
    assert len(oa.requests) == 2
    assert "from_publication_date:2023-12-02" in oa.params(0)["filter"]
    assert "from_publication_date" not in oa.params(1)["filter"]
    assert info.count == 5
    ids = [p.openalex_id.rsplit("/", 1)[1] for p in info.papers]
    assert ids[:2] == ["W8", "W9"]
    assert len(set(ids)) == 5
    assert [p.n for p in info.papers] == [1, 2, 3, 4, 5]


def test_advanced_no_supplement_when_five():
    oa = FakeOpenAlex()
    f, _ = finder(oa=oa)
    info = f.find("RAG", "", "advanced")
    assert info.count == 5 and len(oa.requests) == 1


def test_advanced_supplement_failure_keeps_first():
    recent2 = {"results": [w for w in works() if w["id"].endswith(("W8", "W9"))]}
    oa = FakeOpenAlex([httpx.Response(200, json=recent2), httpx.Response(429, json={})])
    f, _ = finder(oa=oa)
    info = f.find("RAG", "", "advanced")
    assert info.status == "ok" and info.count == 2


def test_beginner_never_supplements():
    few = {"results": [w for w in works() if w["id"].endswith(("W8", "W9"))]}
    oa = FakeOpenAlex([httpx.Response(200, json=few)])
    f, _ = finder(oa=oa)
    assert f.find("RAG", "", "beginner").count == 2
    assert len(oa.requests) == 1


# T-PA10 캐시
def test_cache_hit_and_ttl():
    clock = Clock()
    oa = FakeOpenAlex()
    f, _ = finder(oa=oa, clock=clock)
    a = f.find("RAG", "", "beginner")
    b = f.find(" rag ", "", "beginner")  # normalize_key 같음
    assert len(oa.requests) == 1
    assert a.cached is False and b.cached is True
    assert [p.model_dump() for p in a.papers] == [p.model_dump() for p in b.papers]
    # 다른 수준은 다른 키
    f.find("RAG", "", "advanced")
    assert len(oa.requests) == 2
    clock.t += papers.CACHE_TTL_SEC + 1
    c = f.find("RAG", "", "beginner")
    assert c.cached is False and len(oa.requests) == 3


def test_failed_not_cached():
    oa = FakeOpenAlex([httpx.Response(429, json={}), httpx.Response(200, json=FIXTURE)])
    f, _ = finder(oa=oa)
    assert f.find("RAG", "", "beginner").status == "failed"
    second = f.find("RAG", "", "beginner")
    assert second.status == "ok" and second.cached is False
    assert len(oa.requests) == 2


def test_empty_is_cached():
    oa = FakeOpenAlex([httpx.Response(200, json={"results": []})])
    f, _ = finder(oa=oa)
    f.find("RAG", "", "beginner")
    assert f.find("RAG", "", "beginner").cached is True
    assert len(oa.requests) == 1


def test_cache_returns_copies():
    f, _ = finder()
    a = f.find("RAG", "", "beginner")
    a.papers[0].title = "변조"
    assert f.find("RAG", "", "beginner").papers[0].title != "변조"


# T-PA11 검색어 변환
def test_translate_ascii_skips_llm():
    gen = QGen()
    q, src = papers.translate_query("RAG", "retrieval", "advanced", gen)
    assert (q, src) == ("RAG retrieval", "ascii")
    assert gen.calls == []


def test_translate_korean_uses_groq_only():
    gen = QGen('{"query": "transformer self-attention"}')
    q, src = papers.translate_query("트랜스포머", "셀프 어텐션 위주로", "beginner", gen)
    assert (q, src) == ("transformer self-attention", "llm")
    [c] = gen.calls
    assert c["prefer"] == "groq"
    assert c["allow_fallback"] is False
    assert c["settings"].groq_timeout_sec == 6
    assert c["settings"].groq_reasoning_effort == "low"
    assert c["validate"] is parse_paper_query
    assert "on_progress" not in c or c["on_progress"] is None
    assert "트랜스포머" in c["prompt"] and "셀프 어텐션 위주로" in c["prompt"] and "입문" in c["prompt"]


@pytest.mark.parametrize("exc", [
    llm.LLMUnavailableError(LLMMeta(fallback_reason="groq_rate_limited")),
    llm.LLMInvalidOutputError(LLMMeta(), '{"query": "트랜스포머"}'),
])
def test_translate_failure_returns_original(exc):
    q, src = papers.translate_query("트랜스포머", "", "beginner", QGen(exc=exc))
    assert (q, src) == ("트랜스포머", "original")


def test_find_with_failed_translation_searches_original():
    gen = QGen(exc=llm.LLMUnavailableError(LLMMeta()))
    f, oa = finder(gen=gen)
    info = f.find("트랜스포머", "", "beginner")
    assert info.status == "ok" and info.query_source == "original"
    assert oa.params()["search"] == "트랜스포머"


def test_paper_query_settings():
    s = config.settings_for("paper_query", config.Settings(groq_api_key="k"))
    assert s.groq_timeout_sec == 6 and s.groq_max_tokens == 512
    assert s.temperature == 0 and s.groq_reasoning_effort == "low"
    assert s.retry_delays == config.RETRY_DELAYS


# T-PA12 검색어 검증
def test_parse_paper_query():
    assert parse_paper_query('{"query":"transformer self-attention"}') == PaperQuery(
        query="transformer self-attention")
    assert parse_paper_query('{"query":"  hash   table "}').query == "hash table"
    bad = ['{"query":"트랜스포머"}', '{"query":""}', '{"query":"' + "a" * 81 + '"}',
           '{"query":"a AND b"}', '{"query":"a OR b"}',
           '{"query":"one two three four five six seven eight nine"}',
           '{"query":"\\"quoted\\" term"}', 'not json']
    for raw in bad:
        with pytest.raises(ValueError):
            parse_paper_query(raw)


# ---------------------------------------------------------------------------
# 인용 마무리 T-CI1~T-CI5
# ---------------------------------------------------------------------------
def make_material(texts=None, refs=None, mermaid="", extra=None) -> Material:
    texts = texts or ["트랜스포머는 어텐션만 써요 [1]."]
    d = {
        "title": "t", "intro": {"analogy": "비유예요.", "mindmap_mermaid": ""},
        "terms": [{"term": "어텐션", "definition": "뜻이에요."}],
        "sections": [{"id": "s1", "heading": "h",
                      "paragraphs": [{"id": f"s1p{i}", "text": t} for i, t in enumerate(texts, 1)],
                      "diagram_mermaid": mermaid, "recall_question": "왜요?", "summary": "요약이에요."}],
        "quiz": [{"q": "q", "choices": ["a", "b"], "answer": 0, "explanation": "e", "source_paragraph": "s1p1"}],
        "references": refs or [],
    }
    if extra:
        extra(d)
    return Material.model_validate(d)


def test_ci1_references_overwritten_by_server():
    ps = fake_papers(3)
    m = make_material(refs=[{"n": 1, "title": "가짜", "url": "https://evil.example/fake"},
                            {"n": 9, "title": "가짜2", "url": "https://evil.example/2"}])
    out, cited, removed = papers.finalize_citations(m, ps)
    assert [(r.n, r.title, r.url) for r in out.references] == [(p.n, p.title, p.url) for p in ps]
    assert "evil.example" not in out.model_dump_json()


def test_ci2_remove_out_of_range():
    m = make_material(["어텐션을 써요 [1]. 정말 그래요 [7]."])
    out, cited, removed = papers.finalize_citations(m, fake_papers(3))
    assert out.sections[0].paragraphs[0].text == "어텐션을 써요 [1]. 정말 그래요."
    assert removed == 1 and cited == [1]


def test_ci3_expand_groups():
    m = make_material(["A [1, 3]. B [1-3]. C [1–3]. D [2,5]."])
    out, cited, removed = papers.finalize_citations(m, fake_papers(3))
    assert out.sections[0].paragraphs[0].text == "A [1][3]. B [1][2][3]. C [1][2][3]. D [2]."
    assert removed == 1 and cited == [1, 2, 3]


def test_ci4_no_papers_removes_all_keeps_mermaid():
    mer = "flowchart LR\n  A[1단계] --> B[2]"
    m = make_material(["어텐션이에요 [1][2]. 끝이에요 [3]."], mermaid=mer,
                      extra=lambda d: d["intro"].update(analogy="비유예요 [4]."))
    out, cited, removed = papers.finalize_citations(m, [])
    assert out.references == []
    assert out.sections[0].paragraphs[0].text == "어텐션이에요. 끝이에요."
    assert out.intro.analogy == "비유예요."
    assert out.sections[0].diagram_mermaid == mer
    assert removed == 4 and cited == []


def test_ci_code_index_preserved():
    m = make_material(["배열 arr[0]과 f(x)[1], d[\"k\"][2]는 코드예요 [1]."])
    out, _, removed = papers.finalize_citations(m, [])
    t = out.sections[0].paragraphs[0].text
    assert "arr[0]" in t and "f(x)[1]" in t and "[2]" in t
    assert t.endswith("코드예요.") and removed == 1


def test_ci_text_only_citation_keeps_original():
    """지워서 글이 비면 원문 유지(빈 문자열 방지)."""
    m = make_material(["본문이에요."], extra=lambda d: d["sections"][0].update(summary="[9]"))
    out, _, _ = papers.finalize_citations(m, [])
    assert out.sections[0].summary == "[9]"


def test_ci_all_fields_cleaned():
    def extra(d):
        d["terms"][0]["definition"] = "뜻 [8]."
        d["sections"][0]["summary"] = "요약 [8]."
        d["sections"][0]["recall_question"] = "왜요 [8]?"
        d["sections"][0]["recall_answer"] = "답 [8]."
        d["quiz"][0].update(q="문제 [8]", choices=["가 [8]", "나"], explanation="해설 [8].")
    m = make_material(["본문 [1]."], extra=extra)
    out, cited, removed = papers.finalize_citations(m, fake_papers(1))
    dumped = out.model_dump_json()
    assert "[8]" not in dumped
    assert removed == 7 and cited == [1]


def test_ci5_input_not_mutated():
    m = make_material(["어텐션 [1]. 없는 번호 [7]."], refs=[{"n": 1, "title": "x", "url": "https://x"}])
    before = m.model_dump()
    papers.finalize_citations(m, fake_papers(2))
    assert m.model_dump() == before


def test_cited_numbers_only_paragraphs():
    m = make_material(["문단 [2]."], extra=lambda d: d["intro"].update(analogy="비유 [1]."))
    _, cited, _ = papers.finalize_citations(m, fake_papers(3))
    assert cited == [2]


# 안전망 확인: 테스트 중 실제 네트워크·실제 OpenAlex는 막혀 있다
def test_safety_net_blocks_real_network():
    from app import main
    from tests.conftest import FakeFinder, RealNetworkBlocked
    with pytest.raises(RealNetworkBlocked):
        httpx.Client().get("https://api.openalex.org/works")
    assert isinstance(main.app.dependency_overrides[main.get_paper_finder](), FakeFinder)
    info = papers.default_finder.find("RAG", "", "beginner")  # 막힌 default_finder → 예외 없이 failed
    assert info.status == "failed"
    assert config.get_settings().openalex_api_key == ""
