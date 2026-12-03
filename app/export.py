"""Markdown 내보내기 (2단계 설계 7.3절).

- 고친 문단이 있으면 현재 글(MaterialDetail.material)로 쓴다.
- 문단 id(s1p1)는 어디에도 쓰지 않는다. "다시 읽기"는 섹션 번호·제목으로.
- 도식 위치 규칙은 diagram_anchor() 하나로 — 화면(app.js diagramAnchor)과 같은 규칙.
- 4단계: 해설 속 문단 id는 clean_pids()로 섹션 이름으로 바꾼다(화면 App.cleanPids와 같은 규칙, 원본 불변).
  "떠올려 보기 답"은 섹션 뒤가 아니라 "정답과 해설" 앞 절에 모은다(인출 연습).
  5단계: 검산에서 표시된 문항의 정답 줄 끝에 "(정답 확인 필요)".
  참고문헌은 본문 문단에서 인용된 번호면 " — 본문 인용"을 붙인다.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from app.papers import cited_numbers
from app.schemas import _PID_RE, MaterialDetail, Section

CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩"
_UNSAFE_FILENAME = re.compile(r'[/\\:*?"<>|\r\n]')
_NUMBERED_HEADING = re.compile(r"^\s*\d+\.")
FILENAME_MAX = 60


def diagram_anchor(section: Section) -> str:
    """도식을 붙일 문단 id: diagram_after가 있으면 그것, 없으면 섹션 마지막 문단."""
    return section.diagram_after or section.paragraphs[-1].id


def section_label(index: int, section: Section) -> str:
    """'1. 왜 어텐션인가'. heading이 이미 '숫자.'로 시작하면 번호를 붙이지 않는다."""
    if _NUMBERED_HEADING.match(section.heading):
        return section.heading
    return f"{index}. {section.heading}"


def _circled(i: int) -> str:
    return CIRCLED[i] if 0 <= i < len(CIRCLED) else f"({i + 1})"


def clean_pids(text: str, where: dict) -> str:
    """문단 id → "'2. Q·K·V 계산' 부분". 자료에 없는 id면 "이 자료의 관련 부분".

    where: 문단 id → (섹션 번호, Section, 섹션 안 문단 번호).
    """

    def repl(m) -> str:
        loc = where.get(m.group(0))
        if loc:
            return f"'{section_label(loc[0], loc[1])}' 부분"
        return "이 자료의 관련 부분"

    return _PID_RE.sub(repl, text or "")


def paragraph_map(detail: MaterialDetail) -> dict:
    return {p.id: (si, sec, pi)
            for si, sec in enumerate(detail.material.sections, start=1)
            for pi, p in enumerate(sec.paragraphs, start=1)}


def _fence(code: str) -> list[str]:
    ticks = "````" if "```" in code else "```"
    return [f"{ticks}mermaid", code.rstrip("\n"), ticks]


def to_markdown(detail: MaterialDetail, labels: dict) -> str:
    m = detail.material
    level_label = labels.get("level", {}).get(detail.level, detail.level)
    model_line = f"> 생성 모델: {detail.llm.model or '알 수 없음'}"
    if detail.llm.fallback:
        model_line += " (대체 모델)"

    out: list[str] = [
        f"# {detail.title}",
        "",
        f"> 주제: {detail.topic} · 세부 범위: {detail.scope or '지정 없음'} · "
        f"수준: {level_label} · 만든 날짜: {detail.created_at[:10]}",
        model_line,
        "",
        "## 시작하기 전에",
        "",
        m.intro.analogy,
        "",
    ]
    if m.intro.mindmap_mermaid.strip():
        out += _fence(m.intro.mindmap_mermaid) + [""]

    if m.terms:
        out += ["## 핵심 용어", ""]
        out += [f"- **{t.term}**: {t.definition}" for t in m.terms]
        out.append("")

    # 문단 id → (섹션 번호, 섹션, 섹션 안 몇 번째 문단)
    where: dict[str, tuple[int, Section, int]] = {}
    for si, sec in enumerate(m.sections, start=1):
        out += [f"## {section_label(si, sec)}", ""]
        anchor = diagram_anchor(sec) if sec.diagram_mermaid.strip() else None
        for pi, p in enumerate(sec.paragraphs, start=1):
            where[p.id] = (si, sec, pi)
            out += [p.text, ""]
            if p.id == anchor:
                out += _fence(sec.diagram_mermaid) + [""]
        out += [f"**잠깐 떠올려 보기:** {sec.recall_question}", "",
                f"**한 줄 요약:** {sec.summary}", ""]

    if m.quiz:
        out += ["## 퀴즈", ""]
        for qi, item in enumerate(m.quiz, start=1):
            if item.choices:
                out.append(f"{qi}. {item.q}")
                out += [f"   - {_circled(ci)} {c}" for ci, c in enumerate(item.choices)]
            else:
                out.append(f"{qi}. {item.q} (단답형)")
        out.append("")

        recall = [(si, sec) for si, sec in enumerate(m.sections, start=1) if sec.recall_answer.strip()]
        if recall:
            out += ["## 떠올려 보기 답", ""]
            for si, sec in recall:
                out += [f"{section_label(si, sec)}: {sec.recall_answer}", ""]

        out += ["## 정답과 해설", ""]
        check = detail.llm.quiz_check
        flagged = {f.quiz_index for f in check.flagged} if check else set()
        for qi, item in enumerate(m.quiz, start=1):
            if item.choices and isinstance(item.answer, int):
                answer = f"{_circled(item.answer)} {item.choices[item.answer]}"
            else:
                answer = str(item.answer)
            line = f"{qi}. 정답: {answer} — {clean_pids(item.explanation, where)}"
            loc = where.get(item.source_paragraph)
            if loc:
                line += f" (다시 읽기: {section_label(loc[0], loc[1])})"
            if qi - 1 in flagged:
                line += " (정답 확인 필요)"
            out.append(line)
        out.append("")

    if m.references:
        out += ["## 참고문헌", ""]
        cited = set(cited_numbers([p.text for s in m.sections for p in s.paragraphs]))
        out += [f"{r.n}. [{r.title}]({r.url})" + (" — 본문 인용" if r.n in cited else "")
                for r in m.references]
        out.append("")

    if detail.edits:
        out += ["## 고쳐 쓴 문단의 원문", ""]
        for pid, state in detail.edits.items():
            loc = where.get(pid)
            if not loc:
                continue
            si, sec, pi = loc
            out.append(f"- {section_label(si, sec)}의 {pi}번째 문단 원문: {state.original_text}")
        out.append("")

    return "\n".join(out).rstrip("\n") + "\n"


def export_filename(detail: MaterialDetail) -> tuple[str, str]:
    """(ASCII 대체 이름 'material-12.md', UTF-8 이름 '<제목>.md')."""
    ascii_name = f"material-{detail.id}.md"
    safe = _UNSAFE_FILENAME.sub("_", detail.title).strip()[:FILENAME_MAX].strip()
    return ascii_name, (f"{safe}.md" if safe else ascii_name)


def content_disposition(detail: MaterialDetail) -> str:
    ascii_name, utf8_name = export_filename(detail)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(utf8_name, safe='')}"
