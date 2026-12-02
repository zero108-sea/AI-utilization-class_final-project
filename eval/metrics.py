"""자동 지표 (5단계 설계 5.7절): 읽기 난이도, 구조 체크리스트, 도식 검사, 퀴즈 근거 일치율.

모든 함수는 자료 dict(원칙: Material dump / 단순: SimpleMaterial dump)를 받는다.
단순 자료에는 intro·terms·summary 등이 없으므로 없는 칸은 실패로 센다.
"""

from __future__ import annotations

import re
from typing import Any

from app.concepts import normalize_key

LONG_SENTENCE_CHARS = 50
QUIZ_COVERAGE_MIN = 0.6
SECTION_LEN_MIN = 300
SECTION_LEN_MAX = 600
SECTION_LEN_PASS = 0.8
YO_PASS = 0.9
JOSA_SUFFIXES: tuple[str, ...] = (
    "은", "는", "이", "가", "을", "를", "의", "에", "에서", "으로", "로", "와", "과", "도", "만",
    "까지", "부터", "이다", "예요", "이에요", "해요", "한다", "된다",
)
_SUFFIXES_LONGEST_FIRST = tuple(sorted(JOSA_SUFFIXES, key=len, reverse=True))
STOPWORDS: frozenset[str] = frozenset({"것", "수", "때", "등", "및", "하는", "있는", "없는", "모두", "경우"})

_CITE_RE = re.compile(r"\s*\[\d+\]")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_TOKEN_RE = re.compile(r"[가-힣A-Za-z0-9]+")
_LATIN_RE = re.compile(r"[A-Za-z]")
_EOJEOL_STRIP = ".,!?;:\"'()[]{}「」『』<>“”‘’…·~"
_YO_STRIP = ".!?\"')」]”’ \t"

DIAGRAM_KINDS_RE = re.compile(
    r"^(graph|flowchart|mindmap|sequenceDiagram|classDiagram|stateDiagram(-v2)?|erDiagram|timeline|pie|journey|gantt)\b"
)

K_ITEMS = ("K1", "K2", "K3", "K4", "K5")
E_ITEMS = ("E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8")
K_LABELS = {
    "K1": "도입 비유", "K2": "용어 미리보기", "K3": "섹션 요약", "K4": "회상 질문", "K5": "도식 렌더링 성공",
}
E_LABELS = {
    "E1": "마인드맵", "E2": "용어 5~8개", "E3": "섹션 3~6개", "E4": "섹션 길이 300~600자(80% 이상)",
    "E5": "도식 위치(diagram_after)", "E6": "도식-본문 용어 일치율", "E7": "퀴즈 5문항·단답 1개 이상",
    "E8": "대화체('~해요' 90% 이상)",
}
K_PRINCIPLES = {"K1": "P1", "K2": "P3", "K3": "P3", "K4": "P6", "K5": "P4"}
E_PRINCIPLES = {"E1": "P1", "E2": "P3", "E3": "P3", "E4": "P3", "E5": "P4", "E6": "P4", "E7": "P6", "E8": "P5"}


# ---------------------------------------------------------------------------
# 본문·문장·어절
# ---------------------------------------------------------------------------
def strip_citations(text: str) -> str:
    return _CITE_RE.sub("", text or "")


def _sections(material: dict) -> list[dict]:
    return [s for s in (material.get("sections") or []) if isinstance(s, dict)]


def _paragraphs(section: dict) -> list[dict]:
    return [p for p in (section.get("paragraphs") or []) if isinstance(p, dict)]


def body_text(material: dict) -> str:
    """모든 문단 글을 줄바꿈으로 잇고 [n] 인용(앞 공백 포함)을 지운다. Mermaid는 넣지 않는다."""
    texts = [str(p.get("text", "")) for s in _sections(material) for p in _paragraphs(s)]
    return strip_citations("\n".join(texts))


def _nospace_len(s: str) -> int:
    return len("".join(s.split()))


def split_sentences(text: str) -> list[str]:
    text = strip_citations(text)
    parts = [p.strip() for p in _SENT_SPLIT_RE.split(text or "")]
    return [p for p in parts if p and _nospace_len(p) >= 2]


def avg_sentence_chars(sentences: list[str]) -> float | None:
    if not sentences:
        return None
    return sum(_nospace_len(s) for s in sentences) / len(sentences)


def long_sentence_ratio(sentences: list[str]) -> float | None:
    if not sentences:
        return None
    return sum(1 for s in sentences if _nospace_len(s) > LONG_SENTENCE_CHARS) / len(sentences)


def eojeols(text: str) -> list[str]:
    out = []
    for tok in strip_citations(text).split():
        t = tok.strip(_EOJEOL_STRIP)
        if t:
            out.append(t)
    return out


def avg_eojeol_chars(text: str) -> float | None:
    toks = eojeols(text)
    return sum(len(t) for t in toks) / len(toks) if toks else None


def latin_token_ratio(text: str) -> float | None:
    toks = eojeols(text)
    return sum(1 for t in toks if _LATIN_RE.search(t)) / len(toks) if toks else None


def ends_with_yo(sentence: str) -> bool:
    s = sentence.rstrip(_YO_STRIP)
    return s.endswith("요") or s.endswith("죠")


def yo_ending_ratio(sentences: list[str]) -> float | None:
    if not sentences:
        return None
    return sum(1 for s in sentences if ends_with_yo(s)) / len(sentences)


def readability(material: dict) -> dict[str, Any]:
    body = body_text(material)
    sents = split_sentences(body)
    return {
        "sentences": len(sents),
        "avg_sentence_chars": avg_sentence_chars(sents),
        "long_sentence_ratio": long_sentence_ratio(sents),
        "avg_eojeol_chars": avg_eojeol_chars(body),
        "latin_token_ratio": latin_token_ratio(body),
        "yo_ending_ratio": yo_ending_ratio(sents),
    }


# ---------------------------------------------------------------------------
# 낱말 덮기 (퀴즈 근거·도식 라벨 공통)
# ---------------------------------------------------------------------------
def _strip_suffix(tok: str) -> str:
    for suf in _SUFFIXES_LONGEST_FIRST:
        if tok.endswith(suf) and len(tok) > len(suf):
            return tok[: -len(suf)]
    return tok


def content_tokens(text: str) -> list[str]:
    """[가-힣A-Za-z0-9]+ 토큰 → 끝 조사·어미 한 번 떼기 → 2자 미만·불용어 빼기."""
    out = []
    for tok in _TOKEN_RE.findall(text or ""):
        t = _strip_suffix(tok)
        if len(t) < 2 or t in STOPWORDS:
            continue
        out.append(t)
    return out


def text_match(needle: str, haystack: str) -> tuple[bool, str, float | None]:
    """(일치, flag, coverage). flag: exact | coverage | low_coverage | no_tokens."""
    hk = normalize_key(strip_citations(haystack))
    nk = normalize_key(needle)
    if nk and nk in hk:
        return True, "exact", 1.0
    toks = content_tokens(needle)
    if not toks:
        return False, "no_tokens", None
    hit = sum(1 for t in toks if normalize_key(t) and normalize_key(t) in hk)
    cov = hit / len(toks)
    return (cov >= QUIZ_COVERAGE_MIN), ("coverage" if cov >= QUIZ_COVERAGE_MIN else "low_coverage"), cov


# ---------------------------------------------------------------------------
# 도식
# ---------------------------------------------------------------------------
_SQUARE_LABEL_RE = re.compile(r"\[([^\[\]]*)\]")


def mermaid_heuristic(code: str) -> bool:
    """근사 렌더링 판정(D5-7). 정확한 판정은 render-check(브라우저)."""
    if not code or not code.strip():
        return False
    if "```" in code:
        return False
    lines = [ln for ln in code.strip().splitlines() if ln.strip()]
    first = lines[0].strip()
    m = DIAGRAM_KINDS_RE.match(first)
    if not m:
        return False
    # 따옴표 밖 괄호 짝
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    in_quote = False
    for ch in code:
        if ch == '"':
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if ch in "([{":
            stack.append(ch)
        elif ch in ")]}":
            if not stack or stack[-1] != pairs[ch]:
                return False
            stack.pop()
    if stack or in_quote:
        return False
    # flowchart/graph 대괄호 라벨 안에 ( ) " : 금지(앱 출력 형식 규칙과 같은 기준)
    if m.group(1) in ("graph", "flowchart"):
        for label in _SQUARE_LABEL_RE.findall(code):
            if any(c in label for c in '()":'):
                return False
    return True


_LABEL_RE = re.compile(r"\[([^\[\]]+)\]|\(([^()]+)\)|\{([^{}]+)\}")


def _clean_label(s: str) -> str:
    s = s.strip().strip('"').strip("'").strip()
    return s


def diagram_labels(code: str) -> list[str]:
    """노드 라벨: [..]·(..)·{..} 안 글. mindmap은 둘째 줄부터 줄 글(괄호가 있으면 괄호 안)."""
    if not code or not code.strip():
        return []
    lines = [ln for ln in code.strip().splitlines() if ln.strip()]
    first = lines[0].strip()
    labels: list[str] = []
    if first.startswith("mindmap"):
        for ln in lines[1:]:
            t = ln.strip()
            if t.startswith("::") or t.startswith("%%"):
                continue
            found = [next(g for g in m.groups() if g is not None) for m in _LABEL_RE.finditer(t)]
            if found:
                labels.extend(found)
            else:
                labels.append(t)
    else:
        for ln in lines[1:]:
            for m in _LABEL_RE.finditer(ln):
                labels.append(next(g for g in m.groups() if g is not None))
    out = []
    for lab in labels:
        lab = _clean_label(lab)
        # 겹괄호((x))의 바깥 짝이 남은 경우 정리
        lab = lab.strip("()[]{}").strip()
        if normalize_key(lab):
            out.append(lab)
    return out


def section_text(section: dict) -> str:
    return strip_citations("\n".join(str(p.get("text", "")) for p in _paragraphs(section)))


def diagrams_of(material: dict) -> dict[str, str]:
    """{"mindmap": code, "s1": code, ...} 비어 있지 않은 도식만."""
    out: dict[str, str] = {}
    intro = material.get("intro") or {}
    mm = str(intro.get("mindmap_mermaid") or "") if isinstance(intro, dict) else ""
    if mm.strip():
        out["mindmap"] = mm
    for s in _sections(material):
        code = str(s.get("diagram_mermaid") or "")
        if code.strip():
            out[str(s.get("id"))] = code
    return out


def diagram_term_rate(material: dict) -> float | None:
    """E6: 라벨 중 그 섹션 글(마인드맵은 본문 전체)에 있는(전체 포함 또는 낱말 덮기 ≥ 0.6) 비율."""
    total = hit = 0
    body = body_text(material)
    by_id = {str(s.get("id")): s for s in _sections(material)}
    for name, code in diagrams_of(material).items():
        text = body if name == "mindmap" else section_text(by_id.get(name, {}))
        for lab in diagram_labels(code):
            total += 1
            if text_match(lab, text)[0]:
                hit += 1
    return hit / total if total else None


# ---------------------------------------------------------------------------
# 구조 체크리스트
# ---------------------------------------------------------------------------
def _nonempty(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def section_lengths(material: dict) -> list[int]:
    return [sum(len(strip_citations(str(p.get("text", "")))) for p in _paragraphs(s))
            for s in _sections(material)]


def render_status(item_id: str, material: dict,
                  render_results: dict | None) -> tuple[dict[str, bool], str]:
    """도식별 렌더링 성공 여부와 판정 방법("browser"/"heuristic")."""
    diagrams = diagrams_of(material)
    browser = (render_results or {}).get(item_id)
    if isinstance(browser, dict) and browser:
        out = {}
        for name, code in diagrams.items():
            v = browser.get(name)
            out[name] = bool(v) if isinstance(v, bool) else mermaid_heuristic(code)
        return out, "browser"
    return {name: mermaid_heuristic(code) for name, code in diagrams.items()}, "heuristic"


def structure(item_id: str, material: dict, render_results: dict | None = None) -> dict[str, Any]:
    sections = _sections(material)
    intro = material.get("intro") if isinstance(material.get("intro"), dict) else {}
    terms = material.get("terms") if isinstance(material.get("terms"), list) else []
    quiz = material.get("quiz") if isinstance(material.get("quiz"), list) else []
    rendered, method = render_status(item_id, material, render_results)

    k = {
        "K1": _nospace_len(str(intro.get("analogy") or "")) >= 20,
        "K2": len(terms) >= 3,
        "K3": bool(sections) and all(_nonempty(s.get("summary")) for s in sections),
        "K4": bool(sections) and all(_nonempty(s.get("recall_question")) for s in sections),
        "K5": len(rendered) >= 1 and all(rendered.values()),
    }
    lengths = section_lengths(material)
    in_range = [SECTION_LEN_MIN <= n <= SECTION_LEN_MAX for n in lengths]
    len_ratio = sum(in_range) / len(in_range) if in_range else None
    with_diagram = [s for s in sections if _nonempty(s.get("diagram_mermaid"))]
    placed = (sum(1 for s in with_diagram if _nonempty(s.get("diagram_after"))) / len(with_diagram)
              if with_diagram else None)
    term_rate = diagram_term_rate(material)
    yo = yo_ending_ratio(split_sentences(body_text(material)))
    short_count = sum(1 for q in quiz if isinstance(q, dict) and not q.get("choices"))
    e = {
        "E1": _nonempty(intro.get("mindmap_mermaid")),
        "E2": 5 <= len(terms) <= 8,
        "E3": 3 <= len(sections) <= 6,
        "E4": len_ratio is not None and len_ratio >= SECTION_LEN_PASS,
        "E5": placed,  # 비율(도식 없으면 None)
        "E6": term_rate,  # 비율(라벨 없으면 None)
        "E7": len(quiz) == 5 and short_count >= 1,
        "E8": yo is not None and yo >= YO_PASS,
    }
    return {
        **k,
        "core_score": sum(1 for x in k.values() if x) / len(K_ITEMS),
        **e,
        "section_lengths": lengths,
        "section_len_in_range_ratio": len_ratio,
        "diagram_count": len(rendered),
        "diagram_ok_count": sum(1 for v in rendered.values() if v),
        "render_method": method,
    }


# ---------------------------------------------------------------------------
# 퀴즈 근거 일치율
# ---------------------------------------------------------------------------
def answer_text(item: dict) -> str:
    choices = item.get("choices") or []
    ans = item.get("answer")
    if choices and isinstance(ans, int) and not isinstance(ans, bool) and 0 <= ans < len(choices):
        return str(choices[ans])
    return str(ans if ans is not None else "")


def quiz_grounding(material: dict) -> dict[str, Any]:
    para_by_id: dict[str, str] = {}
    sec_by_para: dict[str, str] = {}
    for s in _sections(material):
        stext = section_text(s)
        for p in _paragraphs(s):
            pid = str(p.get("id"))
            para_by_id[pid] = strip_citations(str(p.get("text", "")))
            sec_by_para[pid] = stext
    rows = []
    for i, item in enumerate(material.get("quiz") or []):
        if not isinstance(item, dict):
            continue
        ans = answer_text(item)
        src_id = str(item.get("source_paragraph") or "")
        if src_id not in para_by_id:
            rows.append({"index": i, "para": False, "section": False, "flag": "no_source", "coverage": None})
            continue
        p_ok, p_flag, cov = text_match(ans, para_by_id[src_id])
        s_ok, _s_flag, _ = text_match(ans, sec_by_para[src_id])
        rows.append({"index": i, "para": p_ok, "section": s_ok, "flag": p_flag, "coverage": cov})
    n = len(rows)
    return {
        "quiz_count": n,
        "quiz_para_rate": (sum(1 for r in rows if r["para"]) / n) if n else None,
        "quiz_section_rate": (sum(1 for r in rows if r["section"]) / n) if n else None,
        "quiz_items": rows,
    }


# ---------------------------------------------------------------------------
# 항목 하나
# ---------------------------------------------------------------------------
def compute_item(result, render_results: dict | None = None) -> dict[str, Any]:
    """EvalItemResult(status ok) → 자동 지표 dict."""
    material = result.material or {}
    llm = result.llm
    out: dict[str, Any] = {
        "item_id": result.item_id, "topic_id": result.topic_id, "domain": result.domain,
        "level": result.level, "variant": result.variant, "profile_key": result.profile_key,
    }
    out.update(readability(material))
    out.update(structure(result.item_id, material, render_results))
    out.update(quiz_grounding(material))
    out["citations_removed"] = (result.citations or {}).get("removed") if result.citations else None
    out["elapsed_ms"] = llm.elapsed_ms if llm else None
    out["retries"] = llm.retries if llm else None
    out["model"] = llm.model if llm else None
    out["fallback"] = bool(llm.fallback) if llm else False
    return out
