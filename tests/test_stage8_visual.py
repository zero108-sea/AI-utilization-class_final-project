"""8단계 완료 기준 T8-1~T8-17, T8-23, T8-24 (시각화 블록). 실제 LLM 호출 없음, DB는 임시 파일.

정적 검사(T8-18~T8-20, T8-26, T8-27)는 test_stage678_static.py.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import export, main, prompts
from app.schemas import (VISUAL_LIMITS, VISUAL_TYPES, LearnerProfile, Material, MaterialRequest, Section,
                         parse_material)
from tests.conftest import (FIXTURES, S3_PROFILE_KW, FakeLLMServer, Stage3Gen, gemini_ok, groq_ok,
                            insert_question, use_gen)
from tests.stage7_helpers import GMETA, FakeChecker, RealGen, detail

ROOT = Path(__file__).resolve().parent.parent
BODY = {"topic": "TCP", "level": "intermediate"}


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def vis_dict() -> dict:
    return json.loads((FIXTURES / "material_visual_ok.json").read_text(encoding="utf-8"))


@pytest.fixture
def vis_text(vis_dict) -> str:
    return json.dumps(vis_dict, ensure_ascii=False)


@pytest.fixture
def checker():
    c = FakeChecker()
    main.app.dependency_overrides[main.get_quiz_checker] = lambda: c
    return c


def _save(db, d: dict, profile=None) -> int:
    profile = profile or LearnerProfile(**S3_PROFILE_KW)
    req = MaterialRequest(topic="TCP")
    m = Material.model_validate(d)
    mid, _ = db.save_material(req, profile, m, GMETA, prompts.build_prompt(req, profile, [], papers=None))
    return mid


def _row(db, mid):
    with db.connect() as conn:
        return conn.execute("SELECT material_version, material_json FROM materials WHERE id=?", (mid,)).fetchone()


def _section(**kw) -> Section:
    base = {"id": "s1", "heading": "h", "paragraphs": [{"id": "s1p1", "text": "a"}, {"id": "s1p2", "text": "b"}],
            "recall_question": "q", "summary": "s"}
    return Section.model_validate({**base, **kw})


# ---------------------------------------------------------------- T8-1
def test_t8_1_fixture_roundtrip(db, vis_dict, vis_text):
    m = parse_material(vis_text)
    assert m.intro.overview is not None and m.intro.overview.type == "tree"
    types = [s.visual.type for s in m.sections]
    assert types == ["sequence", "steps", "steps", "compare", "cycle", "tree", "sequence"]
    assert set(types) == set(VISUAL_TYPES)
    mid = _save(db, vis_dict)
    version, mj = _row(db, mid)
    assert '"from"' in mj and '"from_"' not in mj
    back = db.get_material_detail(mid).material
    assert back.model_dump() == m.model_dump()
    assert back.sections[0].visual.messages[2].from_ == 0 and back.sections[0].visual.messages[2].to == 1


def test_t8_1_api_json_uses_from(client, db, vis_dict):
    mid = _save(db, vis_dict)
    msgs = detail(client, mid)["material"]["sections"][0]["visual"]["messages"]
    assert msgs[0] == {"from": 0, "to": 1, "label": "SYN"}


# ---------------------------------------------------------------- T8-2
BAD_BLOCKS = {
    "unknown_type": {"type": "pie", "items": ["가", "나"]},
    "steps_one": {"type": "steps", "items": ["하나"]},
    "seq_self": {"type": "sequence", "actors": ["A", "B"], "messages": [{"from": 0, "to": 0, "label": "x"}]},
    "seq_out_of_range": {"type": "sequence", "actors": ["A", "B"], "messages": [{"from": 0, "to": 2, "label": "x"}]},
    "compare_row_len": {"type": "compare", "columns": ["A", "B"], "rows": [["기준", "1", "2"], ["기준2", "1"]]},
    "label_41": {"type": "steps", "items": ["가" * 41, "나"]},
    "string": "graph TD; A-->B",
}


@pytest.mark.parametrize("case", list(BAD_BLOCKS))
def test_t8_2_bad_block_dropped(vis_dict, caplog, case):
    d = copy.deepcopy(vis_dict)
    d["sections"][1]["visual"] = BAD_BLOCKS[case]
    caplog.set_level(logging.WARNING, logger="app.schemas")
    m = parse_material(json.dumps(d, ensure_ascii=False))
    assert m.sections[1].visual is None
    assert m.sections[1].diagram_after == ""  # D8-7: 도식이 없어졌으니
    good = parse_material(json.dumps(vis_dict, ensure_ascii=False))
    for i, s in enumerate(m.sections):
        if i != 1:
            assert s.visual == good.sections[i].visual
    assert m.intro.overview == good.intro.overview
    recs = [r for r in caplog.records if r.name == "app.schemas" and r.levelno == logging.WARNING]
    assert len(recs) == 1
    # 로그에 본문 글은 남기지 않음
    assert "세그먼트" not in recs[0].getMessage()


def test_t8_2_bad_overview_dropped(vis_dict, caplog):
    d = copy.deepcopy(vis_dict)
    d["intro"]["overview"] = {"type": "tree", "root": "주제", "children": ["하나뿐"]}
    caplog.set_level(logging.WARNING, logger="app.schemas")
    m = parse_material(json.dumps(d, ensure_ascii=False))
    assert m.intro.overview is None
    assert all(s.visual is not None for s in m.sections)
    assert len([r for r in caplog.records if r.name == "app.schemas"]) == 1


# ---------------------------------------------------------------- T8-3
def test_t8_3_truncate_over_limits():
    s = _section(visual={"type": "steps", "items": [f"단계{i}" for i in range(9)]})
    assert s.visual.items == [f"단계{i}" for i in range(7)]
    s = _section(visual={"type": "tree", "root": "뿌리",
                         "children": [{"label": f"가지{i}", "children": [f"잎{j}" for j in range(6)]}
                                      for i in range(8)]})
    assert [c.label for c in s.visual.children] == [f"가지{i}" for i in range(6)]
    assert all(c.children == [f"잎{j}" for j in range(4)] for c in s.visual.children)
    s = _section(visual={"type": "sequence", "actors": ["A", "B"],
                         "messages": [{"from": i % 2, "to": (i + 1) % 2, "label": f"m{i}"} for i in range(10)]})
    assert [x.label for x in s.visual.messages] == [f"m{i}" for i in range(8)]
    s = _section(visual={"type": "compare", "columns": ["A", "B"],
                         "rows": [[f"기준{i}", "1", "2"] for i in range(7)]})
    assert len(s.visual.rows) == 6
    s = _section(visual={"type": "cycle", "items": [f"c{i}" for i in range(7)]})
    assert s.visual.items == [f"c{i}" for i in range(6)]


@pytest.mark.parametrize("visual", [
    {"type": "sequence", "actors": ["A", "B", "C", "D"], "messages": [{"from": 0, "to": 1, "label": "x"}]},
    {"type": "compare", "columns": ["A", "B", "C", "D"], "rows": [["k", "1", "2", "3", "4"], ["k2", "1", "2", "3", "4"]]},
])
def test_t8_3_actors_columns_over_dropped(visual):
    assert _section(visual=visual, diagram_after="s1p1").visual is None


@pytest.mark.parametrize("visual", [
    {"type": "steps", "items": ["가" * 40, "나"]},
    {"type": "cycle", "items": ["a", "b", "c"]},
    {"type": "sequence", "actors": ["A", "B", "C"], "messages": [{"from": 2, "to": 0, "label": "x"}]},
])
def test_t8_3_at_limit_kept(visual):
    assert _section(visual=visual).visual is not None


# ---------------------------------------------------------------- T8-4
def test_t8_4_tree_string_branch_and_label_clean():
    s = _section(visual={"type": "tree", "root": "주제 [1]",
                         "children": ["가지A", {"label": "가지\nB  [2]", "children": ["잎1", {"label": "잎2", "children": ["깊음"]}]}]})
    v = s.visual
    assert v.root == "주제"
    assert v.children[0].model_dump() == {"label": "가지A", "children": []}
    assert v.children[1].label == "가지 B"
    assert v.children[1].children == ["잎1", "잎2"]


def test_t8_4_steps_label_clean():
    s = _section(visual={"type": "steps", "items": ["  첫\n단계 [1] ", "둘째[3]"]})
    assert s.visual.items == ["첫 단계", "둘째"]


# ---------------------------------------------------------------- T8-5
def test_t8_5_diagram_after_kept_with_visual():
    s = _section(visual={"type": "steps", "items": ["a", "b"]}, diagram_mermaid="", diagram_after="s1p1")
    assert s.diagram_after == "s1p1"
    s = _section(visual={"type": "steps", "items": ["a"]}, diagram_mermaid="", diagram_after="s1p1")
    assert s.visual is None and s.diagram_after == ""
    s = _section(visual={"type": "steps", "items": ["a", "b"]}, diagram_after="s9p9")  # 없는 문단
    assert s.diagram_after == ""


# ---------------------------------------------------------------- T8-6
def test_t8_6_old_fixture_compatible(material_dict):
    m = parse_material(json.dumps(material_dict, ensure_ascii=False))
    assert m.intro.overview is None and all(s.visual is None for s in m.sections)
    assert m.intro.mindmap_mermaid == material_dict["intro"]["mindmap_mermaid"]
    assert [s.diagram_mermaid for s in m.sections] == [s["diagram_mermaid"] for s in material_dict["sections"]]
    assert m.intro.mindmap_mermaid.strip() and any(s.diagram_mermaid.strip() for s in m.sections)


# ---------------------------------------------------------------- T8-7
def test_t8_7_both_saved_visual_first(db, vis_dict):
    d = copy.deepcopy(vis_dict)
    d["sections"][1]["diagram_mermaid"] = "graph TD\nA-->B"
    mid = _save(db, d)
    back = db.get_material_detail(mid).material
    assert back.sections[1].diagram_mermaid == "graph TD\nA-->B"
    assert back.sections[1].visual is not None
    assert export.section_figure(back.sections[1]) is back.sections[1].visual
    s = _section(diagram_mermaid="graph TD\nA-->B")
    assert export.section_figure(s) == "graph TD\nA-->B"
    assert export.section_figure(_section()) is None


# ---------------------------------------------------------------- T8-8
DIAGRAM_AFTER_RULE = ('- sections[].diagram_after에는 그 도식이 설명하는 문단의 id를 넣는다(예: "s1p2"). '
                      '도식이 없으면 빈 문자열 "".')


def test_t8_8_prompt_blocks(client, profile_saved):
    j = client.post("/api/prompt/preview", json=BODY).json()
    blocks = {b["key"]: b["text"] for b in j["blocks"]}
    pr, out = blocks["principles"], blocks["output"]
    assert "개요 도식(tree)으로" in pr and "Mermaid" not in pr
    assert '"visual"' in out and '"overview"' in out
    for t in VISUAL_TYPES:
        assert f'"type": "{t}"' in out, t
    assert "칸 두 개짜리 도식은 만들지 말고 null" in out
    assert "Mermaid 코드만 넣는다" not in out
    assert "mindmap_mermaid" not in out and "diagram_mermaid" not in out
    assert DIAGRAM_AFTER_RULE in out
    assert out == prompts.OUTPUT_FORMAT_TEXT


# ---------------------------------------------------------------- T8-10
def test_t8_10_short_prompts_unaffected(client, db, material_saved):
    mid = material_saved
    qid = insert_question(db, mid, paragraph_id="s1p2", selected_text="소프트맥스", tag="term", answer="확률 함수")
    from app import llm
    from app.schemas import LLMMeta
    gen = use_gen(Stage3Gen(exc=llm.LLMUnavailableError(LLMMeta(fallback_reason="gemini_timeout"))))
    client.post(f"/api/materials/{mid}/ask", json={"paragraph_id": "s1p2", "selected_text": "토큰", "tag": "why"})
    client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2"})
    client.post(f"/api/materials/{mid}/apply-term", json={"question_id": qid})
    ask, rw, term = gen.prompts
    for p in (ask, rw, term):
        for s in ("개요 도식", "visual", "overview", "steps", "Mermaid", "P1."):
            assert s not in p, s
    assert ask.endswith(prompts.ASK_OUTPUT_FORMAT_TEXT)
    assert rw.endswith(prompts.REWRITE_OUTPUT_FORMAT_TEXT) and term.endswith(prompts.REWRITE_OUTPUT_FORMAT_TEXT)
    assert prompts.REWRITE_RULE in rw and "도식 라벨" in prompts.REWRITE_RULE  # D8-16 유지


# ---------------------------------------------------------------- T8-11
def test_t8_11_prompt_numbers_match_limits():
    out = prompts.OUTPUT_FORMAT_TEXT
    L = VISUAL_LIMITS
    expect = [
        f"steps(순서·절차·계산 과정, {L['steps'][0]}~{L['steps'][1]}칸)",
        f"주체 {L['sequence_actors'][0]}~{L['sequence_actors'][1]}·메시지 "
        f"{L['sequence_messages'][0]}~{L['sequence_messages'][1]}개",
        f"compare({L['compare_columns'][0]}~{L['compare_columns'][1]}개 대상의 차이, 행 "
        f"{L['compare_rows'][0]}~{L['compare_rows'][1]}개",
        f"가지 {L['tree_children'][0]}~{L['tree_children'][1]}개·가지마다 잎 "
        f"{L['tree_leaves'][0]}~{L['tree_leaves'][1]}개",
        f"cycle(끝이 처음으로 돌아가는 반복, {L['cycle'][0]}~{L['cycle'][1]}칸)",
        f"도식 글자는 {L['label_prompt_max']}자 이내",
    ]
    for e in expect:
        assert e in out, e
    assert (L["steps"], L["sequence_actors"], L["sequence_messages"], L["compare_rows"],
            L["tree_children"], L["tree_leaves"], L["cycle"], L["label_prompt_max"]) == \
        ((2, 7), (2, 3), (1, 8), (2, 6), (2, 6), (0, 4), (3, 6), 20)


# ---------------------------------------------------------------- T8-12
def test_t8_12_bad_block_saved_without_extra_call(client, db, profile_saved, vis_dict, settings, fake_sleep):
    d = copy.deepcopy(vis_dict)
    d["sections"][0]["visual"] = {"type": "pie", "items": []}
    server = FakeLLMServer(gemini=[gemini_ok(json.dumps(d, ensure_ascii=False))], groq=[groq_ok("{}")])
    use_gen(RealGen(server, fake_sleep, base_settings=settings))
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 200, r.text
    assert server.count("gemini") == 1 and server.count("groq") == 0
    j = r.json()
    assert j["llm"]["fallback"] is False
    assert not any("drop" in k or "visual" in k for k in j["llm"])
    m = j["material"]
    assert m["sections"][0]["visual"] is None and m["sections"][0]["diagram_after"] == ""
    assert m["sections"][1]["visual"]["type"] == "steps"
    with db.connect() as conn:
        meta = json.loads(conn.execute("SELECT llm_meta_json FROM materials").fetchone()[0])
    assert not any("drop" in k for k in meta)


# ---------------------------------------------------------------- T8-13
def test_t8_13_broken_json_falls_back_then_502(client, db, profile_saved, settings, fake_sleep):
    server = FakeLLMServer(gemini=[gemini_ok('{"title": "깨진')], groq=[groq_ok("not json at all")])
    use_gen(RealGen(server, fake_sleep, base_settings=settings))
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 502 and r.json()["detail"]["code"] == "INVALID_OUTPUT"
    assert server.count("gemini") == 1 and server.count("groq") == 1
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0] == 0


# ---------------------------------------------------------------- T8-14
def test_t8_14_material_version_3(client, db, profile_saved, vis_text):
    use_gen(Stage3Gen([vis_text], meta=GMETA))
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 200
    assert _row(db, r.json()["id"])[0] == 3


# ---------------------------------------------------------------- T8-15, T8-17
def test_t8_15_export_visual(client, db, vis_dict):
    mid = _save(db, vis_dict)
    md = client.get(f"/api/materials/{mid}/export?fmt=md").text
    assert "```mermaid" not in md
    # overview
    assert "*도식: 구성*\n\n- **TCP 연결과 데이터 전송**\n  - 3-way handshake\n    - SYN" in md
    assert "  - 흐름 제어\n" in md
    s = vis_dict["sections"]
    # 각 블록이 diagram_after 문단 바로 뒤, 다음 문단 앞
    seq = ("*도식: 주고받는 순서 (클라이언트 · 서버)*\n\n1. 클라이언트 → 서버: SYN\n"
           "2. 서버 → 클라이언트: SYN-ACK\n3. 클라이언트 → 서버: ACK")
    assert s[0]["paragraphs"][0]["text"] + "\n\n" + seq + "\n\n" + s[0]["paragraphs"][1]["text"] in md
    steps = "*도식: 순서*\n\n1. 데이터를 세그먼트로 나누기\n2. 순서 번호 붙이기\n3. 세그먼트 보내기\n4. ACK 기다리기"
    assert s[1]["paragraphs"][0]["text"] + "\n\n" + steps + "\n\n" + s[1]["paragraphs"][1]["text"] in md
    table = ("*도식: 비교*\n\n| 구분 | TCP | UDP |\n| --- | --- | --- |\n"
             "| 연결 | 먼저 연결을 열어요 | 연결 없이 바로 보내요 |")
    assert s[3]["paragraphs"][0]["text"] + "\n\n" + table in md
    assert "| 쓰임 | 파일 전송 \\| 웹 | 영상 통화 |" in md  # T8-17
    cyc = "*도식: 되풀이*\n\n1. 세그먼트 보내기\n2. 타이머 시작\n3. 시간 초과\n4. 다시 보내기\n\n→ 다시 1번으로"
    assert s[4]["paragraphs"][0]["text"] + "\n\n" + cyc + "\n\n**잠깐 떠올려 보기:**" in md
    tree = "*도식: 구성*\n\n- **흐름 제어**\n  - 수신 윈도\n    - 버퍼 크기"
    assert s[5]["paragraphs"][0]["text"] + "\n\n" + tree in md
    assert "3. 브라우저 → 웹 서버: SYN" in md


def test_t8_17_pipe_escaped_in_all_cells():
    v = _section(visual={"type": "compare", "columns": ["A|1", "B"],
                         "rows": [["기|준", "x|y", "z"], ["k", "1", "2"]]}).visual
    lines = export.visual_markdown(v)
    assert "| 구분 | A\\|1 | B |" in lines and "| 기\\|준 | x\\|y | z |" in lines


# ---------------------------------------------------------------- T8-16
def _old_export_ns():
    """8단계 전 to_markdown(Mermaid만 보던 세 곳)을 현재 export.py 소스에서 되살린다."""
    src = (ROOT / "app" / "export.py").read_text(encoding="utf-8")
    reps = [
        ('    intro_fig = intro_figure_lines(m.intro)\n    if intro_fig:\n        out += intro_fig + [""]',
         '    if m.intro.mindmap_mermaid.strip():\n        out += _fence(m.intro.mindmap_mermaid) + [""]'),
        ("anchor = diagram_anchor(sec) if section_figure(sec) is not None else None",
         "anchor = diagram_anchor(sec) if sec.diagram_mermaid.strip() else None"),
        ('out += figure_lines(sec) + [""]', 'out += _fence(sec.diagram_mermaid) + [""]'),
    ]
    for a, b in reps:
        assert src.count(a) == 1, a  # 바꿀 곳이 정확히 하나씩 있어야 비교가 의미 있음
        src = src.replace(a, b)
    ns = {"__name__": "old_export_for_test"}
    exec(compile(src, "old_export_for_test", "exec"), ns)
    return ns


def test_t8_16_mermaid_export_unchanged(client, db, material_dict):
    ns = _old_export_ns()
    variants = [material_dict]
    v = copy.deepcopy(material_dict)
    v["sections"][0]["diagram_mermaid"] = "graph TD\nA-->B\n```x"
    variants.append(v)
    v = copy.deepcopy(material_dict)
    v["intro"]["mindmap_mermaid"] = ""
    v["sections"][1]["diagram_mermaid"] = ""
    variants.append(v)
    v = copy.deepcopy(material_dict)
    v["sections"][0]["diagram_after"] = "s1p1"
    variants.append(v)
    for var in variants:
        mid = _save(db, var)
        d = db.get_material_detail(mid)
        labels = prompts.profile_labels()
        new = export.to_markdown(d, labels)
        assert ns["to_markdown"](d, labels) == new
        assert client.get(f"/api/materials/{mid}/export?fmt=md").text == new
    assert "```mermaid" in export.to_markdown(db.get_material_detail(1), prompts.profile_labels())


# ---------------------------------------------------------------- T8-23, T8-24
def test_t8_23_restructure_old_mermaid_material(client, db, material_dict, vis_text, checker):
    prof = LearnerProfile(**S3_PROFILE_KW)
    db.save_profile(prof)
    old_id = _save(db, material_dict)
    assert _row(db, old_id)[0] == 3  # 저장은 3이지만 내용은 Mermaid 자료
    gen = use_gen(Stage3Gen([vis_text], meta=GMETA))
    r = client.post(f"/api/materials/{old_id}/restructure", json={})
    assert r.status_code == 200, r.text
    nid = r.json()["id"]
    m = detail(client, nid)["material"]
    assert m["intro"]["overview"] is not None and all(s["visual"] for s in m["sections"])
    assert _row(db, nid)[0] == 3
    # 요청 블록 JSON에 Mermaid 키 없음(옛 자료라 overview·visual은 null)
    cur = json.loads(gen.prompts[0].split("퀴즈·참고문헌 제외):\n")[1].split("\n")[0])
    assert "mindmap_mermaid" not in cur["intro"]
    assert all("diagram_mermaid" not in s for s in cur["sections"])
    head = gen.prompts[0].split("## [4.")[0]
    assert material_dict["intro"]["mindmap_mermaid"] not in head
    assert all(sec["diagram_mermaid"] not in head for sec in material_dict["sections"] if sec["diagram_mermaid"])


def test_t8_24_restructure_request_keeps_visual(client, db, vis_dict, vis_text, checker):
    prof = LearnerProfile(**S3_PROFILE_KW)
    db.save_profile(prof)
    d = copy.deepcopy(vis_dict)
    d["intro"]["mindmap_mermaid"] = "mindmap\n  root((TCP))"
    d["sections"][0]["diagram_mermaid"] = "sequenceDiagram\nA->>B: SYN"
    mid = _save(db, d)
    det = db.get_material_detail(mid)
    rp = prompts.build_restructure_prompt(det, main._learner_for(det), [])
    # 사본에서 지움 → 원본 detail은 그대로
    assert det.material.intro.mindmap_mermaid.startswith("mindmap")
    assert det.material.sections[0].diagram_mermaid.startswith("sequenceDiagram")
    req = rp.built.blocks[2].text
    cur = json.loads(req.split("퀴즈·참고문헌 제외):\n")[1].split("\n")[0])
    assert "mindmap_mermaid" not in cur["intro"] and cur["intro"]["overview"]["type"] == "tree"
    assert all("diagram_mermaid" not in s for s in cur["sections"])
    assert [s["visual"]["type"] for s in cur["sections"]] == [s["visual"]["type"] for s in vis_dict["sections"]]
    assert cur["sections"][0]["visual"]["messages"][0] == {"from": 0, "to": 1, "label": "SYN"}
    assert "mindmap" not in req and "sequenceDiagram" not in req
    gen = use_gen(Stage3Gen([vis_text], meta=GMETA))
    assert client.post(f"/api/materials/{mid}/restructure", json={}).status_code == 200
    assert gen.prompts[0] == rp.built.full_text


def test_t8_x_regex_guard():
    # 출력 형식 블록에 Mermaid 코드 펜스 지시가 남아 있지 않음
    assert not re.search(r"```mermaid", prompts.OUTPUT_FORMAT_TEXT)
