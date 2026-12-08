"""T-DM1~T-DM11: 데모 모드. 캐시는 tests/fixtures/demo_cache 또는 tmp_path만 쓴다(실제 demo/cache 안 씀)."""

from __future__ import annotations

import json
import shutil

import pytest
from fastapi.testclient import TestClient

from app import demo, main, progress
from app.config import DEMO_STAGE_DELAY_SEC
from app.db import Database
from app.demo import DemoCache
from app.schemas import DemoCacheFile, JobStatus, LearnerProfile, LLMMeta, Material, MaterialRequest
from tests.conftest import FIXTURES, FakeClock, FakeFinder, Stage3Gen, count_rows, insert_edit, use_finder, use_gen
from tests.eval_helpers import EVAL_ITEMS

CACHE = FIXTURES / "demo_cache"
CACHED = json.loads((CACHE / "db-1.json").read_text(encoding="utf-8"))
# 6단계: level 필수. profile_saved(SAMPLE_PROFILE)와 같은 intermediate → 캐시(beginner) 1개면 그대로 적중
BODY = {"topic": "트랜스포머 어텐션", "scope": "", "length": "normal", "include_papers": True,
        "level": "intermediate"}
JOB = "demojob1-0001"


class NoGen:
    def __call__(self, *a, **kw):
        raise AssertionError("데모 캐시가 맞는데 LLM을 불렀음")


def use_cache(directory):
    cache = DemoCache(directory)
    main.app.dependency_overrides[main.get_demo_cache] = lambda: cache
    return cache


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def demo_on(profile_saved):
    """데모 켜짐 + LLM을 부르면 실패."""
    use_gen(NoGen())
    return use_cache(CACHE)


@pytest.fixture
def eval_cache(tmp_path):
    d = tmp_path / "cache_eval"
    demo.export_from_eval(_eval_dir(tmp_path), ["T01_beginner_principled"], d)
    return d


def _eval_dir(tmp_path):
    d = tmp_path / "evalrun"
    if not d.exists():
        shutil.copytree(EVAL_ITEMS, d / "items")
    return d


def variant(directory, slug, **key):
    """db-1.json을 바꿔 새 캐시 파일로."""
    created = key.pop("created_at", CACHED["created_at"])
    c = json.loads(json.dumps(CACHED))
    c["key"].update(key)
    c["profile"]["level"] = c["key"]["level"]
    c["created_at"] = created
    c["material"]["title"] = slug
    directory.mkdir(exist_ok=True)
    (directory / f"{slug}.json").write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")


def stored(db, mid):
    with db.connect() as conn:
        return dict(conn.execute("SELECT * FROM materials WHERE id=?", (mid,)).fetchone())


# T-DM1
@pytest.mark.parametrize("override", [True, False])
def test_dm1_off(client, profile_saved, material_text, override):
    if override:
        main.app.dependency_overrides[main.get_demo_cache] = lambda: None
    assert client.get("/api/demo").json() == {"enabled": False, "entries": [], "invalid_files": [], "message": ""}
    gen = use_gen(Stage3Gen([material_text]))
    assert client.post("/api/prompt/preview", json=BODY).json()["demo"] is None
    d = client.post("/api/materials", json=BODY).json()
    assert len(gen.calls) == 1 and d["demo"] is None and d["llm"]["demo_cached"] is False


def test_dm1_off_does_not_read_folder(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("데모가 꺼졌는데 캐시 폴더를 읽음")
    monkeypatch.setattr(main, "DemoCache", boom)
    assert main.get_demo_cache() is None


def test_demo_env_on_reads_cache_dir(monkeypatch, client):
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.setattr(main, "DEMO_CACHE_DIR", CACHE)
    d = client.get("/api/demo").json()
    assert d["enabled"] is True and [e["slug"] for e in d["entries"]] == ["db-1"]


def test_demo_on_without_folder(client, profile_saved, material_text, tmp_path):
    use_cache(tmp_path / "없는폴더")
    d = client.get("/api/demo").json()
    assert d == {"enabled": True, "entries": [], "invalid_files": [], "message": demo.MSG_DEMO_EMPTY}
    gen = use_gen(Stage3Gen([material_text]))
    assert client.post("/api/materials", json=BODY).json()["demo"]["hit"] is False
    assert len(gen.calls) == 1


# T-DM2
def test_dm2_hit_no_llm_no_papers(client, db, demo_on, profile_saved):
    finder = use_finder(FakeFinder())
    r = client.post("/api/materials", json=BODY)
    assert r.status_code == 200, r.text
    d = r.json()
    assert finder.calls == []
    assert d["demo"] == {"hit": True, "slug": "db-1", "level": "beginner", "message": demo.MSG_CREATE_HIT}
    assert d["llm"]["demo_cached"] is True and d["llm"]["model"] == "gemini-cache-model"
    # 8단계: 응답 material에 새 필드(overview·visual = None)가 더해짐 → 같은 모델로 검증한 캐시와 비교
    cached_material = Material.model_validate(CACHED["material"]).model_dump(mode="json")
    assert d["material"] == cached_material and d["saved"] is True
    got = client.get(f"/api/materials/{d['id']}").json()
    assert got["material"] == cached_material
    assert got["llm"]["demo_cached"] is True and got["llm"]["model"] == "gemini-cache-model"
    row = stored(db, d["id"])
    assert row["prompt_text"] == CACHED["prompt_text"]
    # 7단계: 스냅샷에 age·gender(None) 칸이 더해짐 → 같은 모델로 검증한 캐시 프로필과 비교
    cached_profile = LearnerProfile.model_validate(CACHED["profile"]).model_dump(mode="json")
    assert json.loads(row["profile_json"]) == cached_profile != profile_saved.model_dump(mode="json")
    assert client.post("/api/materials", json=BODY).json()["id"] != d["id"]  # 매번 새 행


# T-DM3
def test_dm3_progress_with_papers(client, store, demo_on, monkeypatch):
    slept = []
    monkeypatch.setattr(main, "_demo_sleep", slept.append)
    mid = client.post("/api/materials", json={**BODY, "job_id": JOB}).json()["id"]
    stages = [h.stage for h in store.history(JOB)]
    order = [s for i, s in enumerate(stages) if i == 0 or stages[i - 1] != s]
    assert order == ["starting", "demo_cache", "saving", "done"]
    assert slept == [DEMO_STAGE_DELAY_SEC] * 2
    job = client.get(f"/api/jobs/{JOB}").json()
    assert (job["state"], job["material_id"], job["papers_note"]) == ("done", mid, "논문 5편 (데모 캐시)")


def test_dm3_progress_eval_source(client, store, profile_saved, eval_cache):
    use_gen(NoGen())
    use_cache(eval_cache)
    r = client.post("/api/materials", json={**BODY, "include_papers": False, "job_id": JOB}).json()
    assert r["demo"]["hit"] is True and r["papers"] is None
    hist = store.history(JOB)
    assert not {"calling", "searching_papers"} & {h.stage for h in hist}
    assert all(not h.papers_note for h in hist)


# T-DM4
def test_dm4_preview_equals_create(client, db, demo_on):
    finder = use_finder(FakeFinder())
    p = client.post("/api/prompt/preview", json=BODY).json()
    assert p["demo"]["hit"] is True and "2026-12-01" in p["demo"]["message"]
    assert len(p["blocks"]) == 4 and p["papers"]["count"] == 5 and finder.calls == []
    mid = client.post("/api/materials", json=BODY).json()["id"]
    assert p["prompt"] == stored(db, mid)["prompt_text"] == CACHED["prompt_text"]


def test_dm4_miss_preview_equals_create(client, db, profile_saved, material_text):
    use_cache(CACHE)
    body = {**BODY, "topic": "캐시에 없는 주제"}
    p = client.post("/api/prompt/preview", json=body).json()
    assert p["demo"] == {"hit": False, "slug": None, "level": None, "message": demo.MSG_MISS}
    gen = use_gen(Stage3Gen([material_text]))
    mid = client.post("/api/materials", json=body).json()["id"]
    assert p["prompt"] == gen.prompts[0] == stored(db, mid)["prompt_text"]


# T-DM5
@pytest.mark.parametrize("topic", ["트랜스포머어텐션", " 트랜스포머  어텐션 "])
def test_dm5_topic_spacing_matches(client, demo_on, topic):
    assert client.post("/api/materials", json={**BODY, "topic": topic}).json()["demo"]["hit"] is True


def test_dm5_topic_and_scope_case(tmp_path):
    d = tmp_path / "c"
    variant(d, "tcp", topic="TCP 연결 수립", scope="3-way Handshake")
    cache = DemoCache(d)
    req = MaterialRequest(topic="tcp 연결수립", scope="3-WAY handshake", length="normal", include_papers=True)
    assert cache.match(req, "beginner") is not None
    assert cache.match(req.model_copy(update={"scope": ""}), "beginner") is None


@pytest.mark.parametrize("change", [{"include_papers": False}, {"length": "short"}, {"scope": "다른 범위"},
                                    {"topic": "해시 테이블"}])
def test_dm5_miss_calls_llm(client, profile_saved, material_text, change):
    use_cache(CACHE)
    gen = use_gen(Stage3Gen([material_text]))
    d = client.post("/api/materials", json={**BODY, **change}).json()
    assert len(gen.calls) == 1
    assert d["demo"]["hit"] is False and d["llm"]["demo_cached"] is False


@pytest.mark.parametrize("level,slug", [("beginner", "cache-beg"), ("advanced", "cache-adv"),
                                        ("intermediate", "cache-adv")])
def test_dm5_level_first_then_recent(client, db, profile_saved, tmp_path, level, slug):
    """수준이 같은 캐시가 먼저(더 오래됐어도), 없으면 최근 것.

    6단계 D6-7: 프로필 수준이 아니라 **요청 level**로 고른다(프로필은 SAMPLE_PROFILE 그대로).
    """
    d = tmp_path / "two"
    variant(d, "cache-beg", level="beginner", created_at="2026-12-01T00:00:00")
    variant(d, "cache-adv", level="advanced", created_at="2026-12-05T00:00:00")
    use_cache(d)
    use_gen(NoGen())
    body = {**BODY, "level": level}
    assert client.post("/api/prompt/preview", json=body).json()["demo"]["slug"] == slug
    r = client.post("/api/materials", json=body).json()
    assert (r["demo"]["slug"], r["title"]) == (slug, slug)
    # T6-14: 데모 저장 성공도 생성 성공 → last_choice가 요청 값으로 갱신
    assert client.get("/api/profile").json()["last_choice"] == {"level": level, "goal": "general"}


def test_dm5_advanced_level_beats_more_recent_beginner(tmp_path):
    d = tmp_path / "two"
    variant(d, "adv", level="advanced", created_at="2026-12-01T00:00:00")
    variant(d, "beg", level="beginner", created_at="2026-12-05T00:00:00")
    req = MaterialRequest(**BODY)
    cache = DemoCache(d)
    assert cache.match_entry(req, "advanced")[0] == "adv" and cache.match_entry(req, "beginner")[0] == "beg"


# T-DM6
def test_dm6_profile_required(client, db):
    use_cache(CACHE)
    use_gen(NoGen())
    for path in ("/api/prompt/preview", "/api/materials"):
        r = client.post(path, json=BODY)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "PROFILE_REQUIRED"
    assert count_rows(db, "materials") == 0


# T-DM7
def test_dm7_broken_file(client, demo_on):
    d = client.get("/api/demo").json()
    assert d["invalid_files"] == ["broken.json"]
    assert d["message"] == demo.MSG_DEMO_ON
    assert d["entries"] == [{"slug": "db-1", "topic": "트랜스포머 어텐션", "scope": "", "length": "normal",
                             "level": "beginner", "include_papers": True, "title": "데모: 트랜스포머 어텐션",
                             "model": "gemini-cache-model", "created_at": "2026-12-01T10:12:30"}]


# T-DM8
def test_dm8_state_restored(client, db, db_path, demo_on):
    before = (CACHE / "db-1.json").read_bytes()
    mid = client.post("/api/materials", json=BODY).json()["id"]
    orig = CACHED["material"]["sections"][0]["paragraphs"][1]["text"]
    new = "어텐션은 문장 속 모든 단어를 한꺼번에 서로 비교하는 방법이에요."
    gen = use_gen(Stage3Gen([json.dumps({"text": new}, ensure_ascii=False)],
                            meta=LLMMeta(provider="gemini", model="gemini-test-model")))
    r = client.post(f"/api/materials/{mid}/rewrite", json={"paragraph_id": "s1p2", "selected_text": ""})
    assert r.status_code == 200, r.text
    assert "데모학과 1학년" in gen.prompts[0]  # 캐시를 만든 프로필 스냅샷
    q = client.post(f"/api/materials/{mid}/quiz-result",
                    json={"attempt_no": None, "mode": "full", "quiz_index": 0, "answer": 2})
    assert q.status_code == 200, q.text
    no = q.json()["attempt_no"]
    q = client.post(f"/api/materials/{mid}/quiz-result", json={
        "attempt_no": no, "mode": "full", "quiz_index": 1, "answer": "모름", "self_marked": False})
    assert q.status_code == 200, q.text
    main.app.dependency_overrides[main.get_db] = lambda: Database(db_path, now=FakeClock())  # 서버 재시작 흉내
    det = client.get(f"/api/materials/{mid}").json()
    assert det["edits"]["s1p2"]["original_text"] == orig
    assert det["material"]["sections"][0]["paragraphs"][1]["text"] == new
    assert len(det["quiz_attempts"]) == 1
    assert [i["is_correct"] for i in det["quiz_attempts"][0]["items"]] == [True, False]
    assert (CACHE / "db-1.json").read_bytes() == before


# T-DM9
def test_dm9_export_from_db(client, db, db_path, material_text, tmp_path, capsys):
    from app import prompts
    profile = LearnerProfile(**CACHED["profile"])
    req = MaterialRequest(topic="트랜스포머", include_papers=False)
    material = Material.model_validate_json(material_text)
    mid, _ = db.save_material(req, profile, material, LLMMeta(provider="gemini", model="g"),
                              prompts.build_prompt(req, profile, []))
    insert_edit(db, mid, "s1p2", material.sections[0].paragraphs[1].text, "고친 글이에요 고친 글이에요.")
    folder = {p.name for p in db_path.parent.iterdir()}
    st = db_path.stat()
    out = tmp_path / "exported"
    paths = demo.export_from_db(db_path, [999, mid], out)
    assert "id 999를 찾지 못했어요" in capsys.readouterr().out
    assert [p.name for p in paths] == [f"db-{mid}.json"] == [p.name for p in out.iterdir()]
    now = db_path.stat()
    assert (now.st_size, now.st_mtime_ns) == (st.st_size, st.st_mtime_ns)
    # WAL 모드 DB는 mode=ro로 열어도 SQLite가 빈 -wal과 -shm을 남길 수 있음(내용 변경은 아님)
    extra = {p.name for p in db_path.parent.iterdir()} - {"exported"} - folder
    assert extra <= {"test.db-wal", "test.db-shm"}
    wal = db_path.with_name("test.db-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    c = DemoCacheFile.model_validate_json(paths[0].read_text(encoding="utf-8"))
    assert c.material == material and c.papers is None and c.source.ref == str(mid)
    assert demo.export_from_db(db_path, [mid], out) == []  # 덮어쓰지 않음
    assert len(demo.export_from_db(db_path, [mid], out, force=True)) == 1


def test_dm9_missing_db_file(tmp_path):
    p = tmp_path / "none.db"
    assert demo.main(["export", "--ids", "1", "--db", str(p), "--out", str(tmp_path / "o")]) == 1
    assert not p.exists()


# T-DM10
def test_dm10_export_from_eval(tmp_path, capsys):
    out = tmp_path / "o"
    ids = ["T01_beginner_principled", "T01_beginner_simple", "T02_beginner_principled", "T09_advanced_principled"]
    paths = demo.export_from_eval(_eval_dir(tmp_path), ids, out)
    assert [p.name for p in paths] == ["eval-T01_beginner_principled.json"] == [p.name for p in out.iterdir()]
    printed = capsys.readouterr().out
    assert all(i in printed for i in ids[1:])
    c = DemoCacheFile.model_validate_json(paths[0].read_text(encoding="utf-8"))
    assert c.key.include_papers is False and c.papers is None and c.source.type == "eval"
    assert c.profile.major == "컴퓨터공학과 2학년" and c.profile.level == "beginner"
    src = json.loads((EVAL_ITEMS / "T01_beginner_principled.json").read_text(encoding="utf-8"))
    assert c.prompt_text == src["prompt_text"] and len(c.prompt_blocks) == 4


def test_dm10_cli_from_eval_then_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(demo, "PROJECT_ROOT", tmp_path)
    shutil.copytree(EVAL_ITEMS, tmp_path / "eval" / "results" / "t" / "items")
    out = tmp_path / "o"
    argv = ["from-eval", "--run", "t", "--out", str(out), "--items"]
    assert demo.main([*argv, "T01_beginner_simple"]) == 2
    assert demo.main([*argv, "T01_beginner_principled"]) == 0
    assert demo.main(["list", "--dir", str(out)]) == 0
    assert "eval-T01_beginner_principled" in capsys.readouterr().out


# T-DM11
def test_dm11_stage_text():
    st = JobStatus(job_id=JOB, kind="material", stage="demo_cache", started_at_ms=0, updated_at_ms=0)
    assert progress.describe(st) == "데모 모드: 미리 만든 자료를 불러오고 있어요"


# T-DM12: 데모 캐시 경로는 검산하지 않고, 캐시의 quiz_check를 그대로 저장
CHECK = {"status": "checked", "reason": None, "model": "groq-cache-model", "same_model": False, "asked": 1,
         "dropped": [], "flagged": [{"quiz_index": 0, "kind": "unsure", "solved": None}], "elapsed_ms": 7,
         "message": "캐시 안내"}


@pytest.mark.parametrize("saved", [CHECK, None])
def test_dm12_no_check_and_cached_value_kept(client, db, store, profile_saved, tmp_path, saved):
    def boom(*a, **kw):
        raise AssertionError("데모 캐시가 맞는데 검산기를 불렀음")
    main.app.dependency_overrides[main.get_quiz_checker] = lambda: boom
    use_gen(NoGen())
    c = json.loads(json.dumps(CACHED))
    if saved:
        c["llm"]["quiz_check"] = saved
    d = tmp_path / "qc_cache"
    d.mkdir()
    (d / "one.json").write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    use_cache(d)
    r = client.post("/api/materials", json={**BODY, "job_id": JOB})
    assert r.status_code == 200 and r.json()["llm"]["quiz_check"] == saved
    assert "checking_quiz" not in {h.stage for h in store.history(JOB)}
    mid = r.json()["id"]
    assert client.get(f"/api/materials/{mid}").json()["llm"]["quiz_check"] == saved
    assert json.loads(stored(db, mid)["llm_meta_json"])["quiz_check"] == saved
    q = client.post(f"/api/materials/{mid}/quiz-result",
                    json={"attempt_no": None, "mode": "full", "quiz_index": 0, "answer": 0}).json()
    assert q["is_correct"] is False and q["weakness_skipped"] is bool(saved)
    assert count_rows(db, "weaknesses") == (0 if saved else 1)


def test_dm12_export_from_db_keeps_quiz_check(db, db_path, profile_saved, material_text, tmp_path):
    from app import prompts
    req = MaterialRequest(topic="트랜스포머", include_papers=False)
    mid, _ = db.save_material(req, profile_saved, Material.model_validate_json(material_text),
                              LLMMeta(provider="gemini", model="g", quiz_check=CHECK),
                              prompts.build_prompt(req, profile_saved, []))
    [p] = demo.export_from_db(db_path, [mid], tmp_path / "qc_out")
    assert DemoCacheFile.model_validate_json(p.read_text(encoding="utf-8")).llm.quiz_check.model_dump() == CHECK
