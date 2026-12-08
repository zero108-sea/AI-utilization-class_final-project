"""T-EV1~T-EV5: 평가 항목 40개, 원칙·단순 프롬프트, 단순 자료 파싱 (5단계 설계 9.2절)."""

from __future__ import annotations

import json
from collections import Counter

import pytest

from app import prompts
from app.schemas import MaterialRequest, parse_material
from eval.models import parse_simple_material
from eval.prompts_eval import build_simple_prompt
from eval.run_eval import build_item_prompt
from eval.topics import EVAL_PROFILES, TOPICS, build_plan, profile_for
from tests.eval_helpers import PLAN, simple_dict


# T-EV1
def test_ev1_plan_40_items_order():
    plan = build_plan()
    assert len(plan) == 40 and len({s.item_id for s in plan}) == 40
    combos = {(s.topic_id, s.level, s.variant) for s in plan}
    assert combos == {(f"T{i:02d}", lv, v) for i in range(1, 11)
                      for lv in ("beginner", "advanced") for v in ("simple", "principled")}
    assert [s.item_id for s in plan[:5]] == [
        "T01_beginner_simple", "T01_beginner_principled", "T01_advanced_simple", "T01_advanced_principled",
        "T02_beginner_simple"]


# T-EV2
def test_ev2_profiles_and_domains():
    for t in TOPICS:
        n = int(t.id[1:])
        assert t.profile_key == ("student" if n % 2 else "worker")
        assert t.domain == ("cs" if n <= 6 else "liberal")
    assert Counter((t.domain, t.profile_key) for t in TOPICS) == {
        ("cs", "student"): 3, ("cs", "worker"): 3, ("liberal", "student"): 2, ("liberal", "worker"): 2}
    for s in PLAN:
        p = profile_for(s)
        assert p.level == s.level
        assert p.model_dump(exclude={"level"}) == EVAL_PROFILES[s.profile_key].model_dump(exclude={"level"})
    for tid in {s.topic_id for s in PLAN}:
        assert len({s.profile_key for s in PLAN if s.topic_id == tid}) == 1
    names = " ".join(t.name + t.topic + t.scope for t in TOPICS)
    assert "DB 인덱스" not in names and "REST API" not in names


# T-EV3
@pytest.mark.parametrize("spec", [s for s in PLAN if s.variant == "principled"], ids=lambda s: s.item_id)
def test_ev3_principled_prompt_same_as_app(spec):
    built, validate = build_item_prompt(spec)
    req = MaterialRequest(topic=spec.topic, scope=spec.scope, length="normal", include_papers=False)
    assert built.full_text == prompts.build_prompt(req, profile_for(spec), [], None).full_text
    assert validate is parse_material
    blocks = {b.key: b.text for b in built.blocks}
    assert "- 없음" in blocks["learner"].splitlines()
    assert prompts.NO_PAPERS_LINE in blocks["request"]
    assert "관련 논문 초록" not in built.full_text and "신뢰성 규칙" not in built.full_text


# T-EV4
@pytest.mark.parametrize("spec", [s for s in PLAN if s.variant == "simple"], ids=lambda s: s.item_id)
def test_ev4_simple_prompt_has_no_principles(spec):
    built, validate = build_item_prompt(spec)
    text = built.full_text
    assert validate is parse_simple_material
    for bad in ("원칙 블록", "학습자 블록", "P1.", "'~해요'체", EVAL_PROFILES[spec.profile_key].major):
        assert bad not in text
    assert spec.topic in text and "퀴즈 5문항" in text and "source_paragraph" in text
    word, other = ("입문", "심화") if spec.level == "beginner" else ("심화", "입문")
    assert word in text and other not in text
    if spec.scope:
        assert f"{spec.topic} ({spec.scope})에 대해" in text
    else:
        assert f"{spec.topic}에 대해" in text


def test_ev4_simple_prompt_blocks():
    assert [b.key for b in build_simple_prompt("주제", "", "beginner").blocks] == ["request", "output"]


# T-EV5
def test_ev5_parse_simple_ok_without_intro_terms():
    d = simple_dict()
    assert "intro" not in d and "terms" not in d
    assert parse_simple_material(json.dumps(d, ensure_ascii=False)).title == d["title"]
    assert parse_simple_material("```json\n" + json.dumps(d, ensure_ascii=False) + "\n```").quiz


def _no_source(d):
    d["quiz"][0]["source_paragraph"] = "s9p9"


def _bad_prefix(d):
    d["sections"][0]["paragraphs"][0]["id"] = "s2p9"


def _dup_para(d):
    d["sections"][0]["paragraphs"][1]["id"] = "s1p1"
    d["quiz"][1]["source_paragraph"] = "s1p1"


@pytest.mark.parametrize("breaker", [_no_source, _bad_prefix, _dup_para])
def test_ev5_parse_simple_rejects(breaker):
    d = simple_dict()
    breaker(d)
    with pytest.raises(ValueError):
        parse_simple_material(json.dumps(d, ensure_ascii=False))


# T-EV20: 평가 이어하기 보호. 실제 eval/results/main/manifest.json은 읽지 않는다.
# 2026-12-04 코드 값으로 계산(원칙 값은 설계 9.2.1절에 적힌 값과 같음). 프롬프트·스키마를 **일부러** 바꿀 때만
# 이 값을 새로 고친다. 그러면 이미 만든 평가 결과와 이어서 할 수 없다(run_eval이 종료 코드 1로 멈춤).
# 8단계(2026-12-08): P1 "개요 도식(tree)으로"·출력 형식 블록(시각화 블록) 변경으로 일부러 갱신(D8-15, 8.2절)
PRINCIPLED_SHA256 = "8522aa52a8038495b7178d5eba343d9c0f53462b43d59682225c4b02411280a4"
SIMPLE_SHA256 = "d9ce2d68d6024f2bb5585d38a1ff63f5b1866de87cf1ed98015ad988e064599d"


def test_ev20_prompt_templates_unchanged(settings):
    from eval.run_eval import build_manifest
    m = build_manifest("t", settings, sleep_sec=15, allow_fallback=False)
    assert m.principled_template_sha256 == PRINCIPLED_SHA256
    assert m.simple_template_sha256 == SIMPLE_SHA256
    assert m.material_version == 3  # 8단계 D8-9
