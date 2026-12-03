"""결과 표·그래프 (5단계 설계 5.9절).

report 흐름: items/*.json → metrics.compute_item() (+ render_results.json) → human.load_scores()
→ aggregate() → metrics.csv, summary.json, summary.md, chart_main.svg, chart_domain.svg, chart_readability.svg

- 통계 검정은 하지 않는다(n이 작고 평가자 1명). 판정 문장은 자동으로 쓰지 않고 숫자만 낸다.
- 그래프는 SVG 문자열로 직접 만든다(새 의존성 없음, D5-9). 글자는 html.escape.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any, Sequence

from eval import human as humanmod
from eval import metrics as M
from eval.models import EvalItemResult
from eval.render_check import load_render_results
from eval.store import ResultStore, atomic_write_text, write_csv
from eval.topics import DOMAIN_KO, LEVEL_KO, TOPICS, TOPICS_BY_ID, build_plan

COLOR_SIMPLE = "#9aa3b2"
COLOR_PRINCIPLED = "#2f5bd3"
COLOR_CS = "#2f5bd3"
COLOR_LIBERAL = "#e08a2e"
FONT = '-apple-system, "Apple SD Gothic Neo", sans-serif'
NOT_SCORED = "(미채점)"
SMALL_SAMPLE_NOTE = "교양은 4주제(8쌍)라 표본이 작아 경향만 봄."


@dataclass(frozen=True)
class MetricDef:
    key: str
    label: str
    principle: str
    higher_better: bool
    unit: str  # "pct" | "num"
    human: bool
    digits: int = 2


METRICS: list[MetricDef] = [
    MetricDef("core_score", "구조 체크리스트(핵심 5)", "P1·P3·P4·P6", True, "pct", False),
    MetricDef("quiz_para_rate", "퀴즈 근거 일치율(문단)", "P6·P8", True, "pct", False),
    MetricDef("avg_sentence_chars", "문장 평균 글자 수 ↓", "P3", False, "num", False, 1),
    MetricDef("long_sentence_ratio", "긴 문장 비율 ↓", "P3", False, "pct", False),
    MetricDef("latin_token_ratio", "영문 어절 비율 ↓", "P3", False, "pct", False),
    MetricDef("avg_eojeol_chars", "어절 평균 글자 수 ↓", "P3", False, "num", False),
    MetricDef("yo_ending_ratio", "'~해요' 비율(보조)", "P5", True, "pct", False),
    MetricDef("level_guess_acc", "수준 맞히기 정답률", "P2", True, "pct", True),
    MetricDef("level_fit", "수준 적합성(1~5)", "P2", True, "num", True),
    MetricDef("naturalness", "자연스러움(1~5)", "P5", True, "num", True),
    MetricDef("translationese_count", "번역투 개수 ↓", "P5", False, "num", True),
    MetricDef("p1_yes", "배경 연결 '예' 비율", "P1", True, "pct", True),
    MetricDef("p8_misconception", "오해 짚기(0~4)", "P8", True, "num", True),
    MetricDef("fact_accuracy", "사실 정확도", "(신뢰성)", True, "pct", True),
    MetricDef("fact_wrong_ratio", "사실 틀림 비율 ↓", "(신뢰성)", False, "pct", True),
]
METRIC_BY_KEY = {m.key: m for m in METRICS}

# 그래프 지표 6개 (설계 5.9절). 자연스러움은 1~5 × 20 → %
CHART_METRICS: list[tuple[str, str]] = [
    ("core_score", "구조 체크리스트"),
    ("quiz_para_rate", "퀴즈 근거 일치율"),
    ("yo_ending_ratio", "'~해요' 비율"),
    ("level_guess_acc", "수준 맞히기"),
    ("fact_accuracy", "사실 정확도"),
    ("naturalness", "자연스러움(×20)"),
]

LIMITS_TEXT = (
    "평가자 1명·부분 블라인드(단순 자료는 도입·용어 칸이 없어 구조로 짐작될 수 있음)·쌍 20개(교양 8쌍)라 "
    "통계 검정은 하지 않았어요. 단순 프롬프트는 구조 칸을 요구하지 않으므로 구조 체크리스트 차이는 "
    "'원칙 프롬프트가 요구한 구조를 지켰는가(준수율)'로 읽어야 해요. 읽기 난이도는 문장·어절 길이와 영문 어절 "
    "비율로 대신 쟀고 한자어 비율은 재지 않았어요. 퀴즈 근거 일치율은 글자 기반이라 바꿔 말한 정답을 놓칠 수 "
    "있어요. 원칙 자료도 논문 없이 만들었으므로(앱 기본값 '관련 논문 켬'과 다름) 논문 연결이 사실 정확도에 주는 "
    "효과는 재지 않았어요. 생성은 Gemini만 썼어요(대체 모델로 만든 항목은 따로 셈)."
)


# ---------------------------------------------------------------------------
# 항목별 값
# ---------------------------------------------------------------------------
def item_rows(results: Sequence[EvalItemResult], render_results: dict | None,
              human: dict[str, dict], facts: dict[str, dict]) -> list[dict[str, Any]]:
    """ok 항목마다 자동 지표 + 사람 지표 한 줄."""
    rows = []
    for r in results:
        if r.status != "ok":
            continue
        row = M.compute_item(r, render_results)
        row.update(humanmod.human_values(r, human.get(r.item_id), facts.get(r.item_id)))
        rows.append(row)
    return rows


def _mean(values: list) -> float | None:
    vals = [v for v in values if v is not None]
    return mean(vals) if vals else None


def _cell(rows: list[dict], key: str, **filters) -> tuple[float | None, int]:
    sel = [r for r in rows if all(r.get(k) == v for k, v in filters.items())]
    vals = [r.get(key) for r in sel if r.get(key) is not None]
    return (mean(vals) if vals else None), len(vals)


def _pairs(rows: list[dict], key: str, higher_better: bool, domain: str | None = None) -> tuple[int, int]:
    """(원칙 우세 쌍 수, 비교한 쌍 수). 같은 (주제, 수준)에서 두 값이 다 있는 쌍만."""
    by = {(r["topic_id"], r["level"], r["variant"]): r for r in rows
          if domain is None or r.get("domain") == domain}
    wins = n = 0
    for (tid, level, variant), p in by.items():
        if variant != "principled":
            continue
        s = by.get((tid, level, "simple"))
        if s is None or p.get(key) is None or s.get(key) is None:
            continue
        n += 1
        d = p[key] - s[key]
        if (d > 0 and higher_better) or (d < 0 and not higher_better):
            wins += 1
    return wins, n


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def excluded_pairs(results: Sequence[EvalItemResult]) -> list[str]:
    status = {r.item_id: r.status for r in results}
    out = []
    for t in TOPICS:
        for level in ("beginner", "advanced"):
            s = status.get(f"{t.id}_{level}_simple")
            p = status.get(f"{t.id}_{level}_principled")
            if s == "ok" and p == "ok":
                continue
            if s is None and p is None:
                why = "아직 생성 안 함"
            else:
                bad = []
                for name, st in (("단순", s), ("원칙", p)):
                    if st == "failed":
                        bad.append(f"{name} 생성 실패")
                    elif st is None:
                        bad.append(f"{name} 결과 없음")
                why = ", ".join(bad)
            out.append(f"{t.id} {LEVEL_KO[level]}({why})")
    return out


def aggregate(rows: list[dict], results: Sequence[EvalItemResult]) -> dict[str, Any]:
    metrics_out: dict[str, Any] = {}
    domain_out: dict[str, Any] = {}
    for m in METRICS:
        c: dict[str, Any] = {}
        for variant in ("simple", "principled"):
            for level in ("beginner", "advanced"):
                c[f"{variant}_{level}"] = _cell(rows, m.key, variant=variant, level=level)[0]
            c[variant], c[f"n_{variant}"] = _cell(rows, m.key, variant=variant)
        c["diff"] = (c["principled"] - c["simple"]) if None not in (c["principled"], c["simple"]) else None
        c["wins"], c["pairs"] = _pairs(rows, m.key, m.higher_better)
        metrics_out[m.key] = c
        d_all = {}
        for dom in ("cs", "liberal"):
            d: dict[str, Any] = {}
            d["simple"], d["n_simple"] = _cell(rows, m.key, variant="simple", domain=dom)
            d["principled"], d["n_principled"] = _cell(rows, m.key, variant="principled", domain=dom)
            d["diff"] = (d["principled"] - d["simple"]) if None not in (d["principled"], d["simple"]) else None
            d["wins"], d["pairs"] = _pairs(rows, m.key, m.higher_better, dom)
            d_all[dom] = d
        domain_out[m.key] = d_all

    same = total = 0
    for m in METRICS:
        a, b = domain_out[m.key]["cs"]["diff"], domain_out[m.key]["liberal"]["diff"]
        if a is None or b is None:
            continue
        total += 1
        if _sign(a) == _sign(b):
            same += 1

    checklist: dict[str, Any] = {}
    for k in (*M.K_ITEMS, *M.E_ITEMS):
        cells = {}
        for variant in ("simple", "principled"):
            cells[variant] = _cell(rows, k, variant=variant)[0]
            for dom in ("cs", "liberal"):
                cells[f"{dom}_{variant}"] = _cell(rows, k, variant=variant, domain=dom)[0]
        checklist[k] = cells

    gen: dict[str, Any] = {}
    planned = build_plan()
    for dom in ("cs", "liberal", "all"):
        for variant in ("simple", "principled"):
            spec_ids = {s.item_id for s in planned if s.variant == variant and (dom == "all" or s.domain == dom)}
            rs = [r for r in results if r.item_id in spec_ids]
            ok_rs = [r for r in rs if r.status == "ok"]
            sel_rows = [r for r in rows if r["item_id"] in spec_ids]
            gen[f"{dom}_{variant}"] = {
                "planned": len(spec_ids),
                "ok": len(ok_rs),
                "failed": sum(1 for r in rs if r.status == "failed"),
                "retries": sum((r.llm.retries if r.llm else 0) for r in rs),
                "fallback_used": sum(1 for r in ok_rs if r.llm and r.llm.fallback),
                "models": sorted({r.llm.model for r in ok_rs if r.llm and r.llm.model}),
                "diagrams_per_material": _mean([r.get("diagram_count") for r in sel_rows]),
                "avg_elapsed_sec": _mean([(r.llm.elapsed_ms / 1000) for r in ok_rs if r.llm]),
                "citations_removed": sum(((r.citations or {}).get("removed") or 0) for r in ok_rs),
            }

    methods = sorted({r.get("render_method") for r in rows if r.get("diagram_count")})
    return {
        "metrics": metrics_out,
        "domain": domain_out,
        "direction_agreement": {"same": same, "total": total},
        "checklist": checklist,
        "generation": gen,
        "excluded_pairs": excluded_pairs(results),
        "render_method": methods,
        "counts": {"ok": sum(1 for r in results if r.status == "ok"),
                   "failed": sum(1 for r in results if r.status == "failed"),
                   "planned": len(planned)},
    }


# ---------------------------------------------------------------------------
# 글자 만들기
# ---------------------------------------------------------------------------
def fmt_value(v: float | None, m: MetricDef) -> str:
    if v is None:
        return NOT_SCORED if m.human else "-"
    if m.unit == "pct":
        return f"{v * 100:.1f}%"
    return f"{v:.{m.digits}f}"


def fmt_diff(v: float | None, m: MetricDef) -> str:
    if v is None:
        return NOT_SCORED if m.human else "-"
    if m.unit == "pct":
        return f"{v * 100:+.1f}%p"
    return f"{v:+.{m.digits}f}"


def fmt_pairs(wins: int, pairs: int, m: MetricDef) -> str:
    if pairs == 0:
        return NOT_SCORED if m.human else "-"
    return f"{wins}/{pairs}"


def _md_row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |"


def _pairs_total(domain: str) -> int:
    return sum(1 for t in TOPICS if t.domain == domain) * 2


def _human_line(scored: int, ok: int) -> str:
    """판정 방법의 사람 채점 줄 (설계 15.5절)."""
    if not scored:
        return "- 사람 채점: 하지 않음(선택 사항). 해 보려면 README '사람 채점 (선택)'"
    return ("- 사람 채점: 블라인드 자료(B01~)로 채점, 채점이 끝난 뒤 blind_key.csv로 항목을 맞춤. "
            f"채점한 자료 {scored}/{ok}개(빈칸은 평균에서 빠짐)")


def summary_markdown(agg: dict[str, Any], run_id: str, warnings: list[str], scored: int = 0) -> str:
    L: list[str] = []
    c = agg["counts"]
    L += [f"# 평가 결과 요약 (run: {run_id})", "",
          f"- 생성 성공 {c['ok']}/{c['planned']}개, 실패 기록 {c['failed']}개",
          f"- 도식 렌더링 판정 방법: {_method_text(agg['render_method'])}", ""]

    L += ["## 1. 단순 vs 원칙 비교", ""]
    L.append(_md_row(["지표", "원칙", "단순·입문", "단순·심화", "원칙·입문", "원칙·심화",
                      "단순 전체", "원칙 전체", "차이", "원칙 우세 쌍"]))
    L.append(_md_row(["---"] * 10))
    for m in METRICS:
        x = agg["metrics"][m.key]
        L.append(_md_row([m.label, m.principle,
                          fmt_value(x["simple_beginner"], m), fmt_value(x["simple_advanced"], m),
                          fmt_value(x["principled_beginner"], m), fmt_value(x["principled_advanced"], m),
                          fmt_value(x["simple"], m), fmt_value(x["principled"], m),
                          fmt_diff(x["diff"], m), fmt_pairs(x["wins"], x["pairs"], m)]))
    L += ["",
          "- 차이 = 원칙 − 단순(백분율 지표는 %p). ↓ 표시 지표는 낮을수록 쉬움/좋음.",
          "- 원칙 우세 쌍 = 같은 (주제, 수준) 쌍 중 원칙이 더 좋은 쌍 수 / 두 값이 다 있는 쌍 수. 통계 검정은 하지 않음.",
          "- 영문 어절 비율의 전체 평균은 분야 구성에 따라 달라져요(분야 안에서 비교하세요).",
          "- 사실 정확도 = 맞음 / (맞음+틀림+확인불가)의 자료별 평균. 판정한 자료만 들어가요.",
          f"- 제외된 쌍: {', '.join(agg['excluded_pairs']) if agg['excluded_pairs'] else '없음'}",
          "", "![단순 vs 원칙](chart_main.svg)", "",
          "![문장 평균 글자 수](chart_readability.svg)", ""]

    cs_total, lib_total = _pairs_total("cs"), _pairs_total("liberal")
    L += ["## 2. 분야별 비교 (컴퓨터공학 / 교양)", ""]
    L.append(_md_row(["지표", "컴퓨터공학 단순", "컴퓨터공학 원칙", "컴퓨터공학 차이",
                      f"컴퓨터공학 우세 쌍 k/{cs_total}", "교양 단순", "교양 원칙", "교양 차이",
                      f"교양 우세 쌍 k/{lib_total}"]))
    L.append(_md_row(["---"] * 9))
    for m in METRICS:
        cells = [m.label]
        for dom in ("cs", "liberal"):
            d = agg["domain"][m.key][dom]
            s_txt, p_txt = fmt_value(d["simple"], m), fmt_value(d["principled"], m)
            if m.key.startswith("fact_"):
                if d["simple"] is not None:
                    s_txt += f" (n={d['n_simple']})"
                if d["principled"] is not None:
                    p_txt += f" (n={d['n_principled']})"
            cells += [s_txt, p_txt, fmt_diff(d["diff"], m), fmt_pairs(d["wins"], d["pairs"], m)]
        L.append(_md_row(cells))
    da = agg["direction_agreement"]
    L += ["",
          f"- 방향 일치 {da['same']}/{da['total']} (두 분야에서 차이(원칙−단순)의 부호가 같은 지표 수 / 두 분야 모두 값이 있는 지표 수)",
          f"- {SMALL_SAMPLE_NOTE}",
          "", "![분야별 차이](chart_domain.svg)", ""]

    L += ["## 3. 체크리스트 항목별 (통과 비율, E5·E6은 평균 비율)", ""]
    L.append(_md_row(["항목", "원칙", "구분", "단순 전체", "원칙 전체", "컴퓨터공학 단순", "컴퓨터공학 원칙",
                      "교양 단순", "교양 원칙"]))
    L.append(_md_row(["---"] * 9))
    for k in (*M.K_ITEMS, *M.E_ITEMS):
        label = M.K_LABELS.get(k) or M.E_LABELS.get(k)
        principle = M.K_PRINCIPLES.get(k) or M.E_PRINCIPLES.get(k)
        kind = "핵심" if k.startswith("K") else "확장"
        x = agg["checklist"][k]
        pct = MetricDef(k, label, principle, True, "pct", False)
        L.append(_md_row([f"{k} {label}", principle, kind,
                          fmt_value(x["simple"], pct), fmt_value(x["principled"], pct),
                          fmt_value(x["cs_simple"], pct), fmt_value(x["cs_principled"], pct),
                          fmt_value(x["liberal_simple"], pct), fmt_value(x["liberal_principled"], pct)]))
    L.append("")

    L += ["## 4. 생성 기록", ""]
    cols = [("cs_simple", "컴퓨터공학 단순"), ("cs_principled", "컴퓨터공학 원칙"),
            ("liberal_simple", "교양 단순"), ("liberal_principled", "교양 원칙"),
            ("all_simple", "전체 단순"), ("all_principled", "전체 원칙")]
    L.append(_md_row(["항목"] + [n for _, n in cols]))
    L.append(_md_row(["---"] * (len(cols) + 1)))
    g = agg["generation"]

    def num(v, digits=1):
        return "-" if v is None else f"{v:.{digits}f}"

    for label, fn in (
        ("생성 성공", lambda x: f"{x['ok']}/{x['planned']}"),
        ("실패 기록", lambda x: str(x["failed"])),
        ("재시도 합계", lambda x: str(x["retries"])),
        ("대체 모델 사용", lambda x: str(x["fallback_used"])),
        ("모델", lambda x: ", ".join(x["models"]) or "-"),
        ("자료당 도식 수", lambda x: num(x["diagrams_per_material"])),
        ("평균 생성 시간(초)", lambda x: num(x["avg_elapsed_sec"])),
        ("지운 [n] 인용 수", lambda x: str(x["citations_removed"])),
    ):
        L.append(_md_row([label] + [fn(g[k]) for k, _ in cols]))
    L.append("")

    L += ["## 5. 판정 방법", "",
          f"- 도식 렌더링: {_method_text(agg['render_method'])} (브라우저 = render_results.json, Mermaid 11.4.1)",
          "- 퀴즈 근거: 정답 글이 근거 문단에 그대로 있거나, 정답 낱말의 60% 이상이 문단에 있으면 일치",
          _human_line(scored, c["ok"]),
          "", "## 6. 한계", "", LIMITS_TEXT, ""]
    if warnings:
        L += ["## 채점 경고", ""] + [f"- {w}" for w in warnings] + [""]
    return "\n".join(L)


def _method_text(methods: list[str]) -> str:
    if not methods:
        return "도식 없음"
    names = {"browser": "브라우저", "heuristic": "휴리스틱"}
    return " / ".join(names.get(x, x) for x in methods)


# ---------------------------------------------------------------------------
# SVG
# ---------------------------------------------------------------------------
def _esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def _chart_pct(agg_metrics: dict, key: str, variant: str) -> float | None:
    v = agg_metrics[key][variant]
    if v is None:
        return None
    return v * 20 if key == "naturalness" else v * 100


def svg_main(agg: dict[str, Any], *, width: int = 760, height: int = 420) -> str:
    left, right, top, bottom = 60, 20, 70, 340
    plot_h = bottom - top
    group_w = (width - left - right) / len(CHART_METRICS)
    bar_w = 34
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family=\'{FONT}\'>',
           f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
           f'<text x="{left}" y="30" font-size="18" font-weight="600" fill="#222">'
           f'{_esc("단순 vs 원칙 프롬프트 (항목 평균, %)")}</text>']
    for tick in (0, 25, 50, 75, 100):
        y = bottom - plot_h * tick / 100
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e3e6ec"/>')
        out.append(f'<text x="{left - 8}" y="{y + 4:.1f}" font-size="11" text-anchor="end" fill="#666">{tick}</text>')
    # 범례(막대 class가 아님)
    lx = width - right - 230
    out.append(f'<rect class="legend" x="{lx}" y="18" width="14" height="14" fill="{COLOR_SIMPLE}"/>')
    out.append(f'<text x="{lx + 20}" y="30" font-size="13" fill="#333">{_esc("단순 프롬프트")}</text>')
    out.append(f'<rect class="legend" x="{lx + 115}" y="18" width="14" height="14" fill="{COLOR_PRINCIPLED}"/>')
    out.append(f'<text x="{lx + 135}" y="30" font-size="13" fill="#333">{_esc("원칙 프롬프트")}</text>')
    for i, (key, label) in enumerate(CHART_METRICS):
        cx = left + group_w * i + group_w / 2
        for j, (variant, color) in enumerate((("simple", COLOR_SIMPLE), ("principled", COLOR_PRINCIPLED))):
            x = cx - bar_w - 3 if j == 0 else cx + 3
            v = _chart_pct(agg["metrics"], key, variant)
            if v is None:
                out.append(f'<text x="{x + bar_w / 2:.1f}" y="{bottom - 6}" font-size="11" '
                           f'text-anchor="middle" fill="#999">미채점</text>')
                continue
            vv = max(0.0, min(100.0, v))
            h = plot_h * vv / 100
            out.append(f'<rect class="bar {variant}" x="{x:.1f}" y="{bottom - h:.1f}" width="{bar_w}" '
                       f'height="{h:.1f}" fill="{color}"/>')
            out.append(f'<text x="{x + bar_w / 2:.1f}" y="{bottom - h - 5:.1f}" font-size="11" '
                       f'text-anchor="middle" fill="#333">{v:.0f}</text>')
        out.append(f'<text x="{cx:.1f}" y="{bottom + 22}" font-size="12" text-anchor="middle" '
                   f'fill="#222">{_esc(label)}</text>')
    out.append(f'<line x1="{left}" y1="{bottom}" x2="{width - right}" y2="{bottom}" stroke="#888"/>')
    out.append(f'<text x="{left}" y="{height - 20}" font-size="11" fill="#666">'
               f'{_esc("자연스러움은 1~5점을 ×20 해서 %로 표시. 미채점 지표는 막대 없음.")}</text>')
    out.append("</svg>")
    return "\n".join(out)


def svg_readability(agg: dict[str, Any], *, width: int = 560, height: int = 360) -> str:
    x = agg["metrics"]["avg_sentence_chars"]
    bars = [("입문 단순", x["simple_beginner"], COLOR_SIMPLE, "simple"),
            ("입문 원칙", x["principled_beginner"], COLOR_PRINCIPLED, "principled"),
            ("심화 단순", x["simple_advanced"], COLOR_SIMPLE, "simple"),
            ("심화 원칙", x["principled_advanced"], COLOR_PRINCIPLED, "principled")]
    vals = [b[1] for b in bars if b[1] is not None]
    vmax = max(vals) * 1.2 if vals else 1.0
    left, right, top, bottom = 50, 20, 60, 290
    plot_h = bottom - top
    group_w = (width - left - right) / len(bars)
    bar_w = 50
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family=\'{FONT}\'>',
           f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
           f'<text x="{left}" y="30" font-size="17" font-weight="600" fill="#222">'
           f'{_esc("문장 평균 글자 수 (낮을수록 쉬움)")}</text>']
    for i, (label, v, color, cls) in enumerate(bars):
        cx = left + group_w * i + group_w / 2
        if v is None:
            out.append(f'<text x="{cx:.1f}" y="{bottom - 6}" font-size="11" text-anchor="middle" fill="#999">-</text>')
        else:
            h = plot_h * v / vmax
            out.append(f'<rect class="bar {cls}" x="{cx - bar_w / 2:.1f}" y="{bottom - h:.1f}" width="{bar_w}" '
                       f'height="{h:.1f}" fill="{color}"/>')
            out.append(f'<text x="{cx:.1f}" y="{bottom - h - 5:.1f}" font-size="12" text-anchor="middle" '
                       f'fill="#333">{v:.1f}</text>')
        out.append(f'<text x="{cx:.1f}" y="{bottom + 22}" font-size="12" text-anchor="middle" fill="#222">'
                   f'{_esc(label)}</text>')
    out.append(f'<line x1="{left}" y1="{bottom}" x2="{width - right}" y2="{bottom}" stroke="#888"/>')
    out.append("</svg>")
    return "\n".join(out)


def _domain_diff_pct(agg: dict[str, Any], key: str, dom: str) -> float | None:
    d = agg["domain"][key][dom]["diff"]
    if d is None:
        return None
    return d * 20 if key == "naturalness" else d * 100


def svg_domain(agg: dict[str, Any], *, width: int = 760, height: int = 420) -> str:
    left, right, top, bottom = 60, 20, 70, 340
    y0 = (top + bottom) / 2
    half = (bottom - top) / 2
    diffs = [_domain_diff_pct(agg, k, d) for k, _ in CHART_METRICS for d in ("cs", "liberal")]
    scale = max([10.0] + [abs(v) for v in diffs if v is not None])
    group_w = (width - left - right) / len(CHART_METRICS)
    bar_w = 34
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family=\'{FONT}\'>',
           f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
           f'<text x="{left}" y="30" font-size="18" font-weight="600" fill="#222">'
           f'{_esc("분야별 차이: 원칙 − 단순 (%p)")}</text>']
    lx = width - right - 220
    out.append(f'<rect class="legend" x="{lx}" y="18" width="14" height="14" fill="{COLOR_CS}"/>')
    out.append(f'<text x="{lx + 20}" y="30" font-size="13" fill="#333">{_esc("컴퓨터공학")}</text>')
    out.append(f'<rect class="legend" x="{lx + 110}" y="18" width="14" height="14" fill="{COLOR_LIBERAL}"/>')
    out.append(f'<text x="{lx + 130}" y="30" font-size="13" fill="#333">{_esc("교양")}</text>')
    out.append(f'<text x="{left - 8}" y="{top + 4}" font-size="11" text-anchor="end" fill="#666">+{scale:.0f}</text>')
    out.append(f'<text x="{left - 8}" y="{bottom + 4}" font-size="11" text-anchor="end" fill="#666">-{scale:.0f}</text>')
    out.append(f'<text x="{left - 8}" y="{y0 + 4:.1f}" font-size="11" text-anchor="end" fill="#666">0</text>')
    for i, (key, label) in enumerate(CHART_METRICS):
        cx = left + group_w * i + group_w / 2
        for j, (dom, color) in enumerate((("cs", COLOR_CS), ("liberal", COLOR_LIBERAL))):
            x = cx - bar_w - 3 if j == 0 else cx + 3
            v = _domain_diff_pct(agg, key, dom)
            if v is None:
                out.append(f'<text x="{x + bar_w / 2:.1f}" y="{y0 - 6:.1f}" font-size="11" '
                           f'text-anchor="middle" fill="#999">미채점</text>')
                continue
            h = half * abs(v) / scale
            y = y0 - h if v >= 0 else y0
            out.append(f'<rect class="bar {dom}" x="{x:.1f}" y="{y:.1f}" width="{bar_w}" height="{h:.1f}" '
                       f'fill="{color}"/>')
            ty = (y - 5) if v >= 0 else (y0 + h + 14)
            out.append(f'<text x="{x + bar_w / 2:.1f}" y="{ty:.1f}" font-size="11" text-anchor="middle" '
                       f'fill="#333">{v:+.0f}</text>')
        out.append(f'<text x="{cx:.1f}" y="{bottom + 30}" font-size="12" text-anchor="middle" '
                   f'fill="#222">{_esc(label)}</text>')
    out.append(f'<line class="baseline" x1="{left}" y1="{y0:.1f}" x2="{width - right}" y2="{y0:.1f}" '
               f'stroke="#555"/>')
    out.append(f'<text x="{left}" y="{height - 20}" font-size="11" fill="#666">'
               f'{_esc("두 분야 막대가 같은 쪽이면 원칙의 효과가 분야를 넘어 같은 방향. " + SMALL_SAMPLE_NOTE)}</text>')
    out.append("</svg>")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 파일 쓰기
# ---------------------------------------------------------------------------
METRICS_CSV_HEADER = (
    "item_id", "topic_id", "topic_name", "domain", "level", "variant", "profile_key",
    "core_score", "K1", "K2", "K3", "K4", "K5", "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8",
    "sentences", "avg_sentence_chars", "long_sentence_ratio", "avg_eojeol_chars", "latin_token_ratio",
    "yo_ending_ratio", "quiz_count", "quiz_para_rate", "quiz_section_rate", "quiz_flags",
    "section_lengths", "section_len_in_range_ratio", "diagram_count", "diagram_ok_count", "render_method",
    "citations_removed", "elapsed_ms", "retries", "model", "fallback",
    "level_guess", "level_guess_acc", "level_fit", "naturalness", "translationese_count", "p1_yes",
    "p8_misconception", "fact_accuracy", "fact_wrong_ratio", "fact_unknown_ratio",
)


def _csv_val(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


def write_metrics_csv(rows: list[dict], path: Path) -> None:
    out = []
    for r in rows:
        r = dict(r)
        r["topic_name"] = TOPICS_BY_ID[r["topic_id"]].name if r["topic_id"] in TOPICS_BY_ID else ""
        r["quiz_flags"] = ";".join(f"{q['index'] + 1}:{q['flag']}" for q in r.get("quiz_items", []))
        r["section_lengths"] = ";".join(str(n) for n in r.get("section_lengths", []))
        out.append([_csv_val(r.get(h)) for h in METRICS_CSV_HEADER])
    write_csv(path, METRICS_CSV_HEADER, out)


def build_report(store: ResultStore, run_id: str, out: callable = print) -> dict[str, Any]:
    """report 명령 본체. 쓴 파일 목록과 경고를 돌려준다."""
    out_dir = store.dir
    results = store.load_all()
    render_results = load_render_results(out_dir / "render_results.json")
    human, facts, warnings = humanmod.load_scores(out_dir)
    rows = item_rows(results, render_results, human, facts)
    agg = aggregate(rows, results)
    agg["warnings"] = warnings
    agg["run_id"] = run_id

    write_metrics_csv(rows, out_dir / "metrics.csv")
    atomic_write_text(out_dir / "summary.json", json.dumps(agg, ensure_ascii=False, indent=2))
    atomic_write_text(out_dir / "summary.md", summary_markdown(agg, run_id, warnings, len(human)))
    atomic_write_text(out_dir / "chart_main.svg", svg_main(agg))
    atomic_write_text(out_dir / "chart_domain.svg", svg_domain(agg))
    atomic_write_text(out_dir / "chart_readability.svg", svg_readability(agg))
    for w in warnings:
        out(f"경고: {w}")
    return {"rows": len(rows), "warnings": warnings, "agg": agg}


__all__ = [
    "METRICS", "aggregate", "build_report", "item_rows", "summary_markdown", "svg_domain", "svg_main",
    "svg_readability", "write_metrics_csv", "DOMAIN_KO",
]
