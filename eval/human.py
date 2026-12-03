"""사람 채점 (5단계 설계 5.8절): 블라인드 Markdown, human_scoring.csv, blind_key.csv,
AI 주장 추출 → fact_claims.csv, 채점 CSV 읽기.

- 블라인드 자료에는 수준·변형·모델·프롬프트·프로필·생성 시간·[n] 인용·참고문헌·Mermaid를 넣지 않는다.
- 단순 자료는 도입·용어 칸이 없어 구조로 짐작될 수 있다 → "부분 블라인드"(D5-8).
- 사용자 채점 CSV는 덮어쓰지 않는다. --force일 때만 *.bak으로 옮긴 뒤 새로 쓴다.
"""

from __future__ import annotations

import dataclasses
import random
import re
import time
from pathlib import Path
from typing import Callable, Sequence

from app import llm
from app.config import Settings
from eval.metrics import strip_citations
from eval.models import EvalItemResult, parse_claims
from eval.prompts_eval import build_claims_prompt
from eval.store import ResultStore, append_csv_rows, backup, read_csv, write_csv
from eval.topics import CLAIMS_DEFAULT_TOPICS, LEVEL_KO, build_plan

BLIND_SEED = 20261202
HUMAN_HEADER = ("blind_id", "level_guess", "level_fit", "naturalness", "translationese_count",
                "p1_background_link", "p8_misconception", "notes")
KEY_HEADER = ("blind_id", "item_id")
CLAIMS_HEADER = ("blind_id", "claim_no", "claim", "verdict", "note")
CLAIMS_PER_ITEM = 10
CLAIMS_SLEEP_SEC = 3
CLAIMS_TIMEOUT_SEC = 30

LEVEL_GUESS_VALUES = {"입문": "beginner", "심화": "advanced"}
P1_VALUES = ("예", "아니오", "해당없음")
VERDICT_VALUES = ("맞음", "틀림", "확인불가")


def blind_dir(out_dir: Path) -> Path:
    return out_dir / "blind"


def human_path(out_dir: Path) -> Path:
    return out_dir / "human_scoring.csv"


def key_path(out_dir: Path) -> Path:
    return out_dir / "blind_key.csv"


def claims_path(out_dir: Path) -> Path:
    return out_dir / "fact_claims.csv"


# ---------------------------------------------------------------------------
# 블라인드 Markdown
# ---------------------------------------------------------------------------
def _clean(text) -> str:
    return strip_citations(str(text or "")).strip()


# 제목·소제목에서 가릴 수준 단어(정규식 조각). 본문·퀴즈 글에는 쓰지 않는다(뜻이 깨질 수 있음).
LEVEL_MASK = "○○"
LEVEL_WORD_PATTERNS: tuple[str, ...] = (
    r"(?<!출)입문",  # 출입문 제외
    r"초급", r"초보", r"초심자", r"중급", r"상급",
    r"(?<!최)고급(?!\s*(?:프로그래밍\s*)?언어)",  # 최고급, 고급 언어(컴퓨터공학 용어) 제외
    r"(?<![중핵])심화(?!되|된|될|됨|됩|돼|하|한|할|함|합|해|시)",  # 중심화·핵심화, 심화되는·심화하는 제외
    # 기초: 수준 표시로 쓰인 자리만(끝, 문장부호 앞, '기초 개념' 등). 기초 대사량·기초한 제외
    r"(?<![가-힣])기초(?=\s*(?:$|[^\s가-힣A-Za-z0-9]|(?:편|반|과정|개념|이론|원리|지식|학습|다지기|잡기|부터|와\s)))",
    r"(?<![A-Za-z])(?:beginner|intermediate|advanced)(?![A-Za-z])",
)
_LEVEL_WORD_RE = re.compile("|".join(LEVEL_WORD_PATTERNS), re.IGNORECASE)


def mask_level_words(text: str) -> str:
    """블라인드 제목·소제목용: 수준을 드러내는 말을 ○○로 바꾼다. 원본 자료는 바꾸지 않는다."""
    return _LEVEL_WORD_RE.sub(LEVEL_MASK, text)


def blind_markdown(blind_id: str, material: dict) -> str:
    """수준·변형·모델·인용·참고문헌·도식 없이 읽을거리만. 제목·소제목의 수준 단어는 ○○로 가린다."""
    lines = [f"# {blind_id}", "", f"## {mask_level_words(_clean(material.get('title')))}", ""]
    intro = material.get("intro") if isinstance(material.get("intro"), dict) else None
    if intro and _clean(intro.get("analogy")):
        lines += ["### 시작하기 전에", "", _clean(intro.get("analogy")), ""]
    terms = material.get("terms") if isinstance(material.get("terms"), list) else []
    if terms:
        lines += ["### 핵심 용어", ""]
        for t in terms:
            if isinstance(t, dict):
                lines.append(f"- **{_clean(t.get('term'))}**: {_clean(t.get('definition'))}")
        lines.append("")
    for i, s in enumerate(material.get("sections") or [], start=1):
        if not isinstance(s, dict):
            continue
        lines += [f"### {i}. {mask_level_words(_clean(s.get('heading')))}", ""]
        for p in s.get("paragraphs") or []:
            if isinstance(p, dict) and _clean(p.get("text")):
                lines += [_clean(p.get("text")), ""]
        if _clean(s.get("summary")):
            lines += [f"> 요약: {_clean(s.get('summary'))}", ""]
        if _clean(s.get("recall_question")):
            lines += [f"**떠올려 보기:** {_clean(s.get('recall_question'))}", ""]
    quiz = material.get("quiz") if isinstance(material.get("quiz"), list) else []
    if quiz:
        lines += ["## 퀴즈", ""]
        for qi, q in enumerate(quiz, start=1):
            if not isinstance(q, dict):
                continue
            lines.append(f"{qi}. {_clean(q.get('q'))}")
            choices = q.get("choices") or []
            for ci, c in enumerate(choices, start=1):
                lines.append(f"   {ci}) {_clean(c)}")
            ans = q.get("answer")
            if choices and isinstance(ans, int) and not isinstance(ans, bool) and 0 <= ans < len(choices):
                ans_text = f"{ans + 1}) {_clean(choices[ans])}"
            else:
                ans_text = _clean(ans)
            lines.append(f"   - 정답: {ans_text}")
            lines.append(f"   - 해설: {_clean(q.get('explanation'))}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def blind_body(material: dict) -> str:
    """주장 추출용 본문: 문단 글만(인용 제거)."""
    texts = []
    for s in material.get("sections") or []:
        if isinstance(s, dict):
            for p in s.get("paragraphs") or []:
                if isinstance(p, dict) and _clean(p.get("text")):
                    texts.append(_clean(p.get("text")))
    return "\n".join(texts)


def read_key(out_dir: Path) -> dict[str, str]:
    """blind_id → item_id."""
    return {r["blind_id"]: r["item_id"] for r in read_csv(key_path(out_dir))
            if r.get("blind_id") and r.get("item_id")}


def assign_blind_ids(item_ids: Sequence[str], seed: int = BLIND_SEED) -> dict[str, str]:
    """계획 순서의 item_id를 seed로 섞어 B01~ 를 붙인다. blind_id → item_id."""
    ids = list(item_ids)
    random.Random(seed).shuffle(ids)
    return {f"B{i:02d}": iid for i, iid in enumerate(ids, start=1)}


class BlindError(ValueError):
    """blind를 할 수 없음(파일은 바꾸지 않음). 글은 그대로 화면에 보인다."""


MSG_OTHER_KEY = ("이미 다른 자료로 만든 채점표가 있어요. 새로 만들려면 --force를 붙이세요"
                 "(기존 채점표는 .bak으로 옮겨요).")


def write_blind(store: ResultStore, *, force: bool = False, seed: int = BLIND_SEED,
                topics: Sequence[str] | None = None) -> dict:
    """blind/Bxx.md + blind_key.csv + human_scoring.csv(없을 때만). 결과 요약 dict.

    topics(--only): 그 주제의 ok 항목만. 안 되는 경우는 아무것도 쓰기 전에 BlindError(15.2절 표).
    점수 칸은 늘 빈칸으로 만든다(점수는 사람이 적는다).
    """
    out_dir = store.dir
    plan = build_plan()
    if topics is not None:
        unknown = sorted(set(topics) - {s.topic_id for s in plan})
        if unknown or not topics:
            raise BlindError(f"없는 주제 id예요: {', '.join(unknown) or '(빈 값)'} (예: --only T01,T07)")
        plan = [s for s in plan if s.topic_id in set(topics)]
    plan_order = [s.item_id for s in plan]
    results = {r.item_id: r for r in store.load_all() if r.status == "ok"}
    ok_ids = [i for i in plan_order if i in results]
    notes: list[str] = []

    existing_key = read_key(out_dir)
    if topics is not None:
        if not ok_ids:
            raise BlindError("고른 주제에 생성에 성공한 항목이 없어요. 먼저 generate를 실행하세요.")
        if existing_key and not force and set(existing_key.values()) != set(ok_ids):
            raise BlindError(MSG_OTHER_KEY)
        with_ok = {results[i].topic_id for i in ok_ids}
        empty = sorted(set(topics) - with_ok)
        if empty:
            notes.append(f"생성에 성공한 항목이 없는 주제는 빼고 만들었어요: {', '.join(empty)}")
    if force and not ok_ids:  # 새로 만들 것이 없으면 기존 채점표를 옮기지 않는다
        return {"blind_count": 0, "notes": notes}
    if existing_key and not force:
        mapping = existing_key
        missing = [i for i in ok_ids if i not in mapping.values()]
        if missing:
            notes.append(f"블라인드 키에 없는 ok 항목 {len(missing)}개는 이번에 넣지 않았어요"
                         f"(--force로 다시 만들면 들어가요; 채점표는 .bak으로 옮겨져요).")
    else:
        if force:
            # fact_claims.csv도: B01이 다른 자료를 가리키게 되어 옛 판정이 엉뚱한 자료에 붙는다
            for p in (key_path(out_dir), human_path(out_dir), claims_path(out_dir)):
                if backup(p):
                    notes.append(f"{p.name}을 {p.name}.bak으로 옮겼어요.")
        mapping = assign_blind_ids(ok_ids, seed)
        if force:
            for old in blind_dir(out_dir).glob("B*.md"):
                if re.fullmatch(r"B\d{2}", old.stem) and old.stem not in mapping:
                    old.unlink()
        write_csv(key_path(out_dir), KEY_HEADER, sorted(mapping.items()))
    if len(ok_ids) < len(plan_order):
        notes.append(f"생성에 성공한 항목 {len(ok_ids)}/{len(plan_order)}개만 블라인드로 만들었어요.")

    bdir = blind_dir(out_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    written = 0
    for bid, iid in sorted(mapping.items()):
        r = results.get(iid)
        if r is None:
            continue
        (bdir / f"{bid}.md").write_text(blind_markdown(bid, r.material or {}), encoding="utf-8")
        written += 1

    hp = human_path(out_dir)
    if hp.exists():
        notes.append("human_scoring.csv가 이미 있어서 그대로 뒀어요(채점 보호).")
    else:
        write_csv(hp, HUMAN_HEADER, [[bid] + [""] * (len(HUMAN_HEADER) - 1) for bid in sorted(mapping)])
    return {"blind_count": written, "notes": notes}


# ---------------------------------------------------------------------------
# AI 주장 추출 (계획서 5절: 추출은 AI, 판정은 사람)
# ---------------------------------------------------------------------------
def claims_settings(base: Settings) -> Settings:
    return dataclasses.replace(base, groq_timeout_sec=CLAIMS_TIMEOUT_SEC,
                               gemini_timeout_sec=CLAIMS_TIMEOUT_SEC, temperature=0)


def run_claims(store: ResultStore, *, gen: Callable, settings: Settings,
               topics: Sequence[str] = CLAIMS_DEFAULT_TOPICS, sleep: Callable[[float], None] = time.sleep,
               force: bool = False, sleep_sec: float = CLAIMS_SLEEP_SEC,
               out: Callable[[str], None] = print) -> dict:
    """blind_key의 자료 중 topics 주제만 Groq로 주장 10개 추출 → fact_claims.csv에 이어 붙인다."""
    out_dir = store.dir
    key = read_key(out_dir)
    if not key:
        raise FileNotFoundError("blind_key.csv")
    cp = claims_path(out_dir)
    if force and backup(cp):
        out(f"{cp.name}을 {cp.name}.bak으로 옮겼어요.")
    done = {r.get("blind_id") for r in read_csv(cp)}
    results = {r.item_id: r for r in store.load_all() if r.status == "ok"}
    topic_set = set(topics)
    targets = []
    for bid, iid in sorted(key.items()):
        r = results.get(iid)
        if r is None or r.topic_id not in topic_set:
            continue
        targets.append((bid, r))

    st = claims_settings(settings)
    called = 0
    ok = failed = skipped = 0
    for bid, r in targets:
        if bid in done:
            skipped += 1
            continue
        if called:
            sleep(sleep_sec)
        called += 1
        built = build_claims_prompt(blind_body(r.material or {}))
        try:
            parsed, meta = gen(built.full_text, validate=parse_claims, prefer="groq",
                               allow_fallback=True, settings=st, sleep=sleep)
        except (llm.LLMUnavailableError, llm.LLMInvalidOutputError) as exc:
            failed += 1
            out(f"{bid}  주장 추출 실패 ({type(exc).__name__})")
            continue
        claims = parsed.claims[:CLAIMS_PER_ITEM]
        append_csv_rows(cp, CLAIMS_HEADER, [[bid, i, c, "", ""] for i, c in enumerate(claims, start=1)])
        ok += 1
        out(f"{bid}  {meta.model}  주장 {len(claims)}개")
    if failed:
        out(f"주장 추출 실패 {failed}개, 다시 실행하면 이어서 해요.")
    return {"targets": len(targets), "ok": ok, "failed": failed, "skipped": skipped}


# ---------------------------------------------------------------------------
# 채점 CSV 읽기
# ---------------------------------------------------------------------------
def _int_in(value: str, lo: int, hi: int | None) -> int | None:
    try:
        n = int(value.strip())
    except ValueError:
        return None
    if n < lo or (hi is not None and n > hi):
        return None
    return n


def load_scores(out_dir: Path) -> tuple[dict[str, dict], dict[str, dict], list[str]]:
    """(item_id → 사람 채점, item_id → 사실 판정 집계, 경고 목록). 형식 밖 값은 그 칸만 무시."""
    key = read_key(out_dir)
    warnings: list[str] = []
    human: dict[str, dict] = {}
    for row in read_csv(human_path(out_dir)):
        bid = (row.get("blind_id") or "").strip()
        iid = key.get(bid)
        if not iid:
            continue
        h: dict = {}

        def bad(col: str, val: str) -> None:
            warnings.append(f"{bid} {col} 값 '{val}'을 무시했어요")

        v = (row.get("level_guess") or "").strip()
        if v:
            if v in LEVEL_GUESS_VALUES:
                h["level_guess"] = LEVEL_GUESS_VALUES[v]
            else:
                bad("level_guess", v)
        for col, lo, hi in (("level_fit", 1, 5), ("naturalness", 1, 5),
                            ("translationese_count", 0, None), ("p8_misconception", 0, 4)):
            v = (row.get(col) or "").strip()
            if v:
                n = _int_in(v, lo, hi)
                if n is None:
                    bad(col, v)
                else:
                    h[col] = n
        v = (row.get("p1_background_link") or "").strip()
        if v:
            if v in P1_VALUES:
                h["p1_background_link"] = v
            else:
                bad("p1_background_link", v)
        if h:
            human[iid] = h

    facts: dict[str, dict] = {}
    for row in read_csv(claims_path(out_dir)):
        bid = (row.get("blind_id") or "").strip()
        iid = key.get(bid)
        if not iid:
            continue
        v = (row.get("verdict") or "").strip()
        if not v:
            continue
        if v not in VERDICT_VALUES:
            warnings.append(f"{bid} verdict 값 '{v}'을 무시했어요 (claim_no {row.get('claim_no', '')})")
            continue
        f = facts.setdefault(iid, {"맞음": 0, "틀림": 0, "확인불가": 0})
        f[v] += 1
    for f in facts.values():
        total = f["맞음"] + f["틀림"] + f["확인불가"]
        f["total"] = total
        f["accuracy"] = f["맞음"] / total if total else None
        f["wrong_ratio"] = f["틀림"] / total if total else None
        f["unknown_ratio"] = f["확인불가"] / total if total else None
    return human, facts, warnings


def human_values(item: EvalItemResult, human: dict | None, fact: dict | None) -> dict:
    """항목 하나의 사람 지표(없으면 None)."""
    h = human or {}
    guess = h.get("level_guess")
    p1 = h.get("p1_background_link")
    return {
        "level_guess": LEVEL_KO.get(guess, "") if guess else None,
        "level_guess_acc": (1.0 if guess == item.level else 0.0) if guess else None,
        "level_fit": h.get("level_fit"),
        "naturalness": h.get("naturalness"),
        "translationese_count": h.get("translationese_count"),
        "p1_yes": (1.0 if p1 == "예" else 0.0) if p1 else None,
        "p8_misconception": h.get("p8_misconception"),
        "fact_accuracy": (fact or {}).get("accuracy"),
        "fact_wrong_ratio": (fact or {}).get("wrong_ratio"),
        "fact_unknown_ratio": (fact or {}).get("unknown_ratio"),
    }
