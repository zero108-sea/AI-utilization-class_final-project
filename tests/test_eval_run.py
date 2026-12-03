"""T-EV6~T-EV19: 평가 실행기 generate (가짜 gen, 출력은 tmp_path)."""

from __future__ import annotations

import builtins
import json
import os
import subprocess
import sys
from functools import partial

import httpx
import pytest

from app import llm, papers, prompts
from app.config import Settings
from app.schemas import LLMMeta
from eval import run_eval
from eval.store import ResultStore
from tests.conftest import (
    REAL_DB_PATH, ROOT, TEST_GEMINI_KEY, TEST_GROQ_KEY, FakeLLMServer, error_resp, gemini_ok,
)
from tests.eval_helpers import PLAN, EvalGen, item, principled_dict, run, unavailable

IDS = [s.item_id for s in PLAN]


@pytest.fixture
def out(tmp_path):
    return tmp_path / "run"


def ok_count(out) -> int:
    return sum(1 for r in ResultStore(out).load_all() if r.status == "ok")


def log_lines(out) -> list[dict]:
    return [json.loads(x) for x in (out / "run_log.jsonl").read_text(encoding="utf-8").splitlines()]


def all_text(out) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in out.rglob("*") if p.is_file())


def server_gen(server):
    """실제 llm.generate_json을 가짜 HTTP 서버에 연결."""
    return partial(llm.generate_json, http=server.client())


# T-EV6
def test_ev6_generate_limit4(out, settings, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("평가가 논문 검색을 불렀음")
    monkeypatch.setattr(papers.PaperFinder, "find", boom)
    monkeypatch.setattr(papers, "translate_query", boom)
    d = principled_dict()
    d["sections"][0]["paragraphs"][0]["text"] += " 근거예요 [1]."
    d["sections"][1]["paragraphs"][0]["text"] += " 둘째 근거예요 [2]."
    d["references"] = [{"n": 1, "title": "지어낸 논문", "url": "https://example.org/x"}]
    gen = EvalGen(principled=d)
    assert run(out, "--limit", "4", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 4
    assert sorted(p.name for p in (out / "items").iterdir()) == sorted(f"{i}.json" for i in IDS[:4])
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["options"]["papers"] is False and manifest["options"]["allow_fallback"] is False
    logs = log_lines(out)
    assert [x["item_id"] for x in logs] == IDS[:4] and {x["status"] for x in logs} == {"ok"}
    assert set(logs[0]) == {"ts", "item_id", "status", "provider", "model", "retries", "fallback",
                            "fallback_reason", "elapsed_ms"}
    for r, call in zip([ResultStore(out).load(i).result for i in IDS[:4]], gen.calls):
        assert r.status == "ok" and r.papers is None and r.runs == 1
        assert r.prompt_text == call["prompt"]
        if r.variant == "principled":
            assert r.citations == {"cited": [], "removed": 2}
            assert r.material["references"] == []
            assert "[1]" not in json.dumps(r.material) and "[2]" not in json.dumps(r.material)
        else:
            assert r.citations is None


# T-EV7
def test_ev7_resume(out, settings):
    store = ResultStore(out)
    store.write(item(IDS[0]))
    store.write(item(IDS[1], status="failed"))
    store.item_path(IDS[2]).write_text('{"item_id": "T01', encoding="utf-8")
    broken_schema = item(IDS[3]).model_dump(mode="json")
    broken_schema.update(status="이상한값", runs=3)
    store.item_path(IDS[3]).write_text(json.dumps(broken_schema), encoding="utf-8")
    before = store.item_path(IDS[0]).read_bytes()
    gen = EvalGen()
    assert run(out, "--only", "T01", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 3  # ok 항목은 안 부름
    assert store.item_path(IDS[0]).read_bytes() == before
    assert [store.load(i).result.runs for i in IDS[:4]] == [1, 2, 1, 4]  # 읽을 수 없으면 시도 수를 알 수 없어 1
    gen2 = EvalGen()
    assert run(out, "--only", "T01", gen=gen2, settings=settings) == 0 and gen2.calls == []


def test_ev7_skip_failed(out, settings):
    ResultStore(out).write(item(IDS[0], status="failed"))
    gen = EvalGen()
    assert run(out, "--only", "T01", "--skip-failed", gen=gen, settings=settings) == 2
    assert len(gen.calls) == 3


def test_filters(out, settings):
    gen = EvalGen()
    assert run(out, "--only", "T02,T07", "--variant", "simple", "--level", "advanced",
               gen=gen, settings=settings) == 0
    assert {p.stem for p in (out / "items").iterdir()} == {"T02_advanced_simple", "T07_advanced_simple"}


# T-EV8
@pytest.mark.parametrize("flags,expected", [([], False), (["--allow-fallback"], True)])
def test_ev8_gen_args(out, settings, flags, expected):
    gen = EvalGen()
    run(out, "--limit", "2", *flags, gen=gen, settings=settings)
    for c in gen.calls:
        assert c["prefer"] == "gemini" and c["allow_fallback"] is expected
        assert tuple(c["settings"].retry_delays) == (2, 4, 8)


# T-EV9
def test_ev9_sleep_only_between_calls(out, settings, fake_sleep):
    store = ResultStore(out)
    store.write(item(IDS[0]))
    store.write(item(IDS[2]))
    store.write(item(IDS[7]))
    gen = EvalGen()
    assert run(out, "--only", "T01,T02", gen=gen, sleep=fake_sleep, settings=settings) == 0
    assert len(gen.calls) == 5
    assert fake_sleep.calls == [15, 15, 15, 15]


def test_ev9_sleep_limit_and_zero(tmp_path, settings, fake_sleep):
    run(tmp_path / "a", "--limit", "1", gen=EvalGen(), sleep=fake_sleep, settings=settings)
    assert fake_sleep.calls == []
    run(tmp_path / "b", "--limit", "3", "--sleep", "0", gen=EvalGen(), sleep=fake_sleep, settings=settings)
    assert fake_sleep.calls == [0, 0]


# T-EV10
def test_ev10_no_db(out, settings, monkeypatch):
    from app.db import Database

    def boom(self, *a, **kw):
        raise AssertionError("평가가 DB를 열었음")
    monkeypatch.setattr(Database, "__init__", boom)
    st = REAL_DB_PATH.stat() if REAL_DB_PATH.exists() else None
    assert run(out, "--limit", "2", gen=EvalGen(), settings=settings) == 0
    if st:
        now = REAL_DB_PATH.stat()
        assert (now.st_mtime_ns, now.st_size) == (st.st_mtime_ns, st.st_size)


def test_ev10_import_does_not_load_db_or_main(tmp_path):
    code = "import sys, eval.run_eval; print('app.db' in sys.modules, 'app.main' in sys.modules)"
    env = {**os.environ, "DB_PATH": str(tmp_path / "x.db")}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "False False"
    assert not (tmp_path / "x.db").exists()


# T-EV11
def test_ev11_rate_limit_twice_stops(out, settings, capsys):
    gen = EvalGen([None, unavailable("gemini_rate_limited"), unavailable("gemini_rate_limited")])
    assert run(out, gen=gen, settings=settings) == 3 == run_eval.EXIT_RATE_LIMIT
    assert len(gen.calls) == 3
    assert run_eval.MSG_RATE_LIMIT in capsys.readouterr().out
    assert len(list((out / "items").iterdir())) == 3 == len(log_lines(out))


def test_ev11_rate_limit_not_consecutive_continues(out, settings):
    rl = "gemini_rate_limited"
    gen = EvalGen([unavailable(rl), None, unavailable(rl), unavailable("gemini_timeout"), unavailable(rl)])
    assert run(out, "--only", "T01,T02", gen=gen, settings=settings) == 2
    assert len(gen.calls) == 8


# T-EV12
def assert_no_key(text: str):
    for key in (TEST_GEMINI_KEY, TEST_GROQ_KEY):
        assert key not in text


def test_ev12_invalid_output_record(out, settings, capsys):
    raw = f"{TEST_GEMINI_KEY} 앞 " + "가" * 1960 + TEST_GROQ_KEY + "나" * 3000
    exc = llm.LLMInvalidOutputError(LLMMeta(fallback_reason="gemini_invalid_output"), raw)
    assert run(out, "--limit", "1", gen=EvalGen([exc]), settings=settings) == 2
    r = ResultStore(out).load(IDS[0]).result
    assert r.status == "failed" and r.error.code == "INVALID_OUTPUT" and r.material is None
    assert r.raw_output and len(r.raw_output) <= 2000
    assert_no_key(all_text(out) + capsys.readouterr().out)


def test_ev12_internal_and_unavailable_no_key(out, settings, capsys):
    gen = EvalGen([RuntimeError(f"url?key={TEST_GEMINI_KEY} {TEST_GROQ_KEY}"), unavailable("gemini_auth_error")])
    assert run(out, "--limit", "2", gen=gen, settings=settings) == 2
    a, b = (ResultStore(out).load(i).result for i in IDS[:2])
    assert a.error.code == "INTERNAL" and "***" in a.error.message
    assert b.error.code == "LLM_UNAVAILABLE" and b.error.fallback_reason == "gemini_auth_error"
    assert_no_key(all_text(out) + capsys.readouterr().out)


@pytest.mark.parametrize("resp,code", [
    (error_resp(400, "INVALID", f"bad key {TEST_GEMINI_KEY}"), "LLM_UNAVAILABLE"),
    (gemini_ok(f"JSON이 아닌 글 {TEST_GEMINI_KEY} 끝"), "INVALID_OUTPUT"),
])
def test_ev12_real_generate_json_no_key(out, settings, capsys, caplog, resp, code):
    """서버가 키를 되돌려 보내도 파일·로그·화면 어디에도 키가 없다(실제 llm.generate_json 경로)."""
    caplog.set_level("DEBUG")
    server = FakeLLMServer(gemini=[resp])
    run(out, "--limit", "1", gen=server_gen(server), settings=settings)
    r = ResultStore(out).load(IDS[0]).result
    assert r.error.code == code and r.llm.attempts
    assert_no_key(all_text(out) + capsys.readouterr().out + caplog.text)


# T-EV13
def test_ev13_replace_fails_keeps_old_file(out, settings, monkeypatch):
    store = ResultStore(out)
    store.write(item(IDS[0], status="failed"))
    before = store.item_path(IDS[0]).read_bytes()

    def boom(*a, **kw):
        raise OSError("디스크 오류 흉내")
    with monkeypatch.context() as m:
        m.setattr("eval.store.os.replace", boom)
        with pytest.raises(OSError):
            store.write(item(IDS[0]))
        with pytest.raises(OSError):
            store.write(item(IDS[1]))
    assert store.item_path(IDS[0]).read_bytes() == before
    assert [p.name for p in store.items_dir.iterdir()] == [f"{IDS[0]}.json"]


@pytest.mark.parametrize("exc", [OSError, KeyboardInterrupt])
def test_ev13_error_in_middle_of_write(out, settings, monkeypatch, exc):
    """2번째 항목을 절반만 쓴 시점에 멈춰도 반쪽 JSON이 없고, 다시 실행하면 이어진다."""
    real_open = builtins.open

    class HalfWriter:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def write(self, text):
            self.f.write(text[: len(text) // 2])
            self.f.flush()
            raise exc("쓰기 도중 멈춤")

    def fake_open(path, mode="r", *a, **kw):
        f = real_open(path, mode, *a, **kw)
        return HalfWriter(f) if "w" in mode and IDS[1] in str(path) else f

    with monkeypatch.context() as m:
        m.setattr("eval.store.open", fake_open, raising=False)
        with pytest.raises(exc):
            run(out, "--only", "T01", gen=EvalGen(), settings=settings)
    for p in (out / "items").glob("*.json"):
        json.loads(p.read_text(encoding="utf-8"))
    assert [p.name for p in (out / "items").glob("*.json")] == [f"{IDS[0]}.json"]
    gen = EvalGen()
    assert run(out, "--only", "T01", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 3 and ok_count(out) == 4


def test_ev13_ctrl_c_during_generation(out, settings):
    with pytest.raises(KeyboardInterrupt):
        run(out, "--only", "T01", gen=EvalGen([None, KeyboardInterrupt()]), settings=settings)
    assert [p.name for p in (out / "items").iterdir()] == [f"{IDS[0]}.json"]


# T-EV14
def test_ev14_no_groq_fallback(out, settings, fake_sleep):
    server = FakeLLMServer(gemini=[error_resp(503)])  # groq가 불리면 AssertionError
    assert run(out, "--limit", "1", gen=server_gen(server), sleep=fake_sleep, settings=settings) == 2
    assert (server.count("gemini"), server.count("groq")) == (4, 0)
    assert fake_sleep.calls == [2, 4, 8]
    r = ResultStore(out).load(IDS[0]).result
    assert r.status == "failed" and r.material is None and r.llm.fallback is False
    assert r.llm.retries == 3 and r.error.fallback_reason == "gemini_unavailable_after_retries"
    assert all(x.provider == "gemini" for x in r.llm.attempts)


# T-EV15
def test_ev15_manifest_diff(out, settings, monkeypatch, capsys):
    run(out, "--limit", "1", gen=EvalGen(), settings=settings)
    old = (out / "manifest.json").read_text(encoding="utf-8")
    monkeypatch.setattr(prompts, "NO_PAPERS_LINE", prompts.NO_PAPERS_LINE + " 바뀐 템플릿")
    gen = EvalGen()
    assert run(out, "--limit", "1", gen=gen, settings=settings) == 1
    assert gen.calls == [] and (out / "manifest.json").read_text(encoding="utf-8") == old
    assert "principled_template_sha256" in capsys.readouterr().out
    assert run(out, "--limit", "1", "--force", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 1 and (out / "manifest.json").read_text(encoding="utf-8") != old


def test_ev15_model_change_stops_but_sleep_change_ok(out, settings):
    from dataclasses import replace
    run(out, "--limit", "1", gen=EvalGen(), settings=settings)
    assert run(out, "--limit", "1", "--sleep", "3", gen=EvalGen(), settings=settings) == 0
    assert run(out, "--limit", "1", gen=EvalGen(), settings=replace(settings, gemini_model="other")) == 1


def test_manifest_has_no_key(out, settings):
    run(out, "--limit", "1", gen=EvalGen(), settings=settings)
    assert_no_key((out / "manifest.json").read_text(encoding="utf-8"))


# T-EV16
def test_ev16_no_gemini_key(out, capsys):
    gen = EvalGen()
    assert run(out, gen=gen, settings=Settings(groq_api_key=TEST_GROQ_KEY)) == 1
    assert gen.calls == [] and run_eval.MSG_NEED_GEMINI in capsys.readouterr().out
    assert not out.exists()


# ---------------------------------------------------------------------------
# T-EV17~T-EV19 혼잡·시간 초과 중단: BUSY_STOP=3 → 종료 코드 4
# ---------------------------------------------------------------------------
def busy(*reasons):
    return [unavailable(r) if r else None for r in reasons]


# T-EV17
def test_ev17_busy_constants():
    assert run_eval.BUSY_STOP == 3 and run_eval.EXIT_BUSY == 4
    assert run_eval.BUSY_REASONS == {"gemini_unavailable_after_retries", "gemini_unavailable", "gemini_timeout"}


def test_ev17_busy_three_in_a_row_stops_and_saves(out, settings, fake_sleep, capsys):
    gen = EvalGen(busy(None, "gemini_timeout", "gemini_unavailable_after_retries", "gemini_unavailable"))
    assert run(out, gen=gen, sleep=fake_sleep, settings=settings) == 4
    assert len(gen.calls) == 4 and fake_sleep.calls == [15, 15, 15]
    assert run_eval.MSG_BUSY in capsys.readouterr().out
    store = ResultStore(out)
    assert [store.load(i).result.status for i in IDS[:4]] == ["ok", "failed", "failed", "failed"]
    assert len(list((out / "items").iterdir())) == 4
    assert [x["fallback_reason"] for x in log_lines(out)] == [
        None, "gemini_timeout", "gemini_unavailable_after_retries", "gemini_unavailable"]


# T-EV18
@pytest.mark.parametrize("between", [None, "gemini_rate_limited", "gemini_auth_error", "INVALID", "INTERNAL"])
def test_ev18_busy_streak_resets(out, settings, between):
    mid = {"INVALID": llm.LLMInvalidOutputError(LLMMeta(fallback_reason="gemini_invalid_output"), "x"),
           "INTERNAL": RuntimeError("x")}.get(between) or (unavailable(between) if between else None)
    t = "gemini_timeout"
    gen = EvalGen([*busy(t, t), mid, *busy(t, t)])
    assert run(out, "--only", "T01,T02", gen=gen, settings=settings) == 2
    assert len(gen.calls) == 8


# T-EV17 (이어하기)
def test_ev17_busy_resume_after_stop(out, settings):
    t = "gemini_timeout"
    assert run(out, "--only", "T01,T02", gen=EvalGen(busy(None, t, t, t)), settings=settings) == 4
    gen = EvalGen()
    assert run(out, "--only", "T01,T02", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 7 and ok_count(out) == 8
    store = ResultStore(out)
    assert [store.load(i).result.runs for i in IDS[:5]] == [1, 2, 2, 2, 1]


@pytest.mark.parametrize("resp,calls,code", [
    (error_resp(503), 12, 4), (httpx.ReadTimeout, 3, 4), (httpx.ConnectError, 12, 4), (error_resp(429), 2, 3),
])
def test_ev17_ev11_stop_rules_with_real_generate_json(out, settings, fake_sleep, resp, calls, code):
    """실제 llm.generate_json이 만드는 실패 사유 이름이 중단 규칙과 맞는지."""
    server = FakeLLMServer(gemini=[resp])
    assert run(out, gen=server_gen(server), sleep=fake_sleep, settings=settings) == code
    assert (server.count("gemini"), server.count("groq")) == (calls, 0)


# T-EV19
def test_ev19_busy_and_rate_limit_alternate(out, settings):
    b, r = "gemini_unavailable_after_retries", "gemini_rate_limited"
    gen = EvalGen(busy(b, r) * 20)
    assert run(out, gen=gen, settings=settings) == 2
    assert len(gen.calls) == 40 and len(log_lines(out)) == 40
    assert ok_count(out) == 0


# T-EV21: generate는 검산하지 않는다
def test_ev21_generate_does_not_check_quiz(out, settings, monkeypatch):
    from app import quiz_check as appqc
    from eval import quiz_check as evalqc

    def boom(*a, **kw):
        raise AssertionError("generate가 퀴즈 검산을 불렀음")
    for name in ("check_quiz", "solve_items", "build_quiz_check_prompt", "apply_policy"):
        monkeypatch.setattr(appqc, name, boom)
    monkeypatch.setattr(evalqc, "check_item", boom)
    gen = EvalGen()
    assert run(out, "--only", "T01", gen=gen, settings=settings) == 0
    assert len(gen.calls) == 4 and not (out / "quiz_check").exists()
    for r in ResultStore(out).load_all():
        assert [q["q"] for q in r.material["quiz"]] == [q["q"] for q in principled_dict()["quiz"]]
        assert r.llm.quiz_check is None
