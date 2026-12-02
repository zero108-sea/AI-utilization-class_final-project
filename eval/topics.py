"""평가 주제 10개·평가용 고정 프로필·항목 40개 (5단계 설계 5.1절, D5-4·D5-5·D5-23).

실제 DB 프로필을 읽지 않는다. 약점은 없음([]) → 학습자 블록 약점 줄이 '- 없음'(재현성).
"""

from __future__ import annotations

from app.schemas import LearnerProfile
from eval.models import EvalItemSpec, EvalTopic

TOPICS: list[EvalTopic] = [
    EvalTopic(id="T01", name="트랜스포머 어텐션", topic="트랜스포머 어텐션", scope="",
              profile_key="student", domain="cs", subdomain="컴퓨터공학"),
    EvalTopic(id="T02", name="TCP 3-way handshake", topic="TCP 연결 수립", scope="3-way handshake",
              profile_key="worker", domain="cs", subdomain="컴퓨터공학"),
    EvalTopic(id="T03", name="해시 테이블", topic="해시 테이블", scope="",
              profile_key="student", domain="cs", subdomain="컴퓨터공학"),
    EvalTopic(id="T04", name="프로세스와 스레드", topic="프로세스와 스레드", scope="",
              profile_key="worker", domain="cs", subdomain="컴퓨터공학"),
    EvalTopic(id="T05", name="동적 계획법", topic="동적 계획법", scope="",
              profile_key="student", domain="cs", subdomain="컴퓨터공학"),
    EvalTopic(id="T06", name="경사 하강법", topic="경사 하강법", scope="",
              profile_key="worker", domain="cs", subdomain="컴퓨터공학"),
    EvalTopic(id="T07", name="칸트의 정언명령", topic="칸트의 정언명령", scope="",
              profile_key="student", domain="liberal", subdomain="철학"),
    EvalTopic(id="T08", name="플라톤의 동굴의 비유", topic="플라톤의 동굴의 비유", scope="",
              profile_key="worker", domain="liberal", subdomain="철학"),
    EvalTopic(id="T09", name="인지 부조화", topic="인지 부조화", scope="",
              profile_key="student", domain="liberal", subdomain="심리학"),
    EvalTopic(id="T10", name="작업 기억", topic="작업 기억", scope="",
              profile_key="worker", domain="liberal", subdomain="심리학"),
]
TOPICS_BY_ID: dict[str, EvalTopic] = {t.id: t for t in TOPICS}

# 수준(level)은 항목마다 바꿔 넣는다. 여기 값(beginner)은 자리 채움.
EVAL_PROFILES: dict[str, LearnerProfile] = {
    "student": LearnerProfile(role="student", major="컴퓨터공학과 2학년", level="beginner",
                              goal="exam", preferred_format="diagram", daily_minutes=30),
    "worker": LearnerProfile(role="worker", major="웹 서비스 기획자 5년차", level="beginner",
                             goal="work", preferred_format="diagram", daily_minutes=20),
}

LEVELS: tuple[str, ...] = ("beginner", "advanced")
VARIANTS: tuple[str, ...] = ("simple", "principled")
LEVEL_KO = {"beginner": "입문", "advanced": "심화"}
DOMAIN_KO = {"cs": "컴퓨터공학", "liberal": "교양"}

# 사실 주장 판정 기본 범위 (D5-8): 컴퓨터공학 3 + 철학 1 + 심리학 1
CLAIMS_DEFAULT_TOPICS: tuple[str, ...] = ("T01", "T02", "T03", "T07", "T09")


def item_id(topic_id: str, level: str, variant: str) -> str:
    return f"{topic_id}_{level}_{variant}"


def build_plan() -> list[EvalItemSpec]:
    """40개: T01 입문 단순 → T01 입문 원칙 → T01 심화 단순 → T01 심화 원칙 → T02 …"""
    plan: list[EvalItemSpec] = []
    for t in TOPICS:
        for level in LEVELS:
            for variant in VARIANTS:
                plan.append(EvalItemSpec(
                    item_id=item_id(t.id, level, variant), topic_id=t.id, topic=t.topic, scope=t.scope,
                    level=level, variant=variant, profile_key=t.profile_key, domain=t.domain,
                ))
    return plan


def profile_for(spec) -> LearnerProfile:
    """항목(EvalItemSpec/EvalItemResult)의 평가용 프로필 + 그 항목 수준."""
    return EVAL_PROFILES[spec.profile_key].model_copy(update={"level": spec.level})
