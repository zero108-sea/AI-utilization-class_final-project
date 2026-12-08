"""6~8단계 테스트 공용 도우미 (pytest 픽스처 아님). 실제 LLM·OpenAlex·data/app.db를 쓰지 않는다."""

from __future__ import annotations

import dataclasses
import json

from app import llm
from app.schemas import LLMMeta
from tests.conftest import TEST_GEMINI_KEY, TEST_GEMINI_MODEL, TEST_GROQ_KEY, TEST_GROQ_MODEL, s3_material_dict

GMETA = LLMMeta(provider="gemini", model="gemini-test-model")


def raw(text: str) -> str:
    return json.dumps({"text": text}, ensure_ascii=False)


def hl(client, mid, pid, text, start=0):
    return client.post(f"/api/materials/{mid}/highlights", json={"paragraph_id": pid, "text": text, "start": start})


def detail(client, mid) -> dict:
    return client.get(f"/api/materials/{mid}").json()


def para(d: dict, pid: str) -> str:
    return next(p["text"] for s in d["material"]["sections"] for p in s["paragraphs"] if p["id"] == pid)


class RealGen:
    """실제 llm.generate_json + httpx.MockTransport(FakeLLMServer). sleep은 가짜.

    main이 넘긴 settings(용도별 제한 시간)를 그대로 쓰고 키·모델만 테스트 값으로 바꾼다.
    """

    def __init__(self, server, sleep, base_settings=None):
        self.server, self.sleep, self.base = server, sleep, base_settings
        self.settings_seen = []

    def __call__(self, prompt, validate, *, prefer="gemini", settings=None, on_progress=None):
        s = settings or self.base
        s = dataclasses.replace(s, gemini_api_key=TEST_GEMINI_KEY, groq_api_key=TEST_GROQ_KEY,
                                gemini_model=TEST_GEMINI_MODEL, groq_model=TEST_GROQ_MODEL)
        self.settings_seen.append(s)
        return llm.generate_json(prompt, validate, settings=s, http=self.server.client(),
                                 sleep=self.sleep, prefer=prefer, on_progress=on_progress)


class FakeChecker:
    """main.get_quiz_checker override. 호출 수를 세고 status=checked 를 돌려준다."""

    def __init__(self):
        self.calls = 0

    def __call__(self, material, meta, on_start=None):
        from app import quiz_check
        self.calls += 1
        if on_start:
            on_start()
        return material, quiz_check.make_info(status="checked")


def restructured_material(title: str = "새 제목", first_text: str = "RNN은 순서대로 읽어요 [1] [3].") -> str:
    """재구성 결과로 쓸 자료 JSON (s3 자료 모양, 첫 문단에 없는 인용 [3])."""
    d = s3_material_dict()
    d["title"] = title
    d["sections"][0]["paragraphs"][0]["text"] = first_text
    return json.dumps(d, ensure_ascii=False)
